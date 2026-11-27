"""Remote nodes on the hub: the routes a node connects to and RemoteLink,
the NodeLink (link.py) over its channel (channel.py).

    GET  /node/key          the hub's public key (`node join` checks it
                            against the fingerprint in its code)
    WS   /node/ws           the channel: join, leave or connect
    POST /node/xfer/<id>    a file from the node (download, xfer.py)
    GET  /node/xfer/<id>    a file for the node (upload)

A node is offline between connections; the hub keeps its viewers (each
browser connection's view) and their attached sessions with the last
event seq seen, and on the next connection opens them again and attaches
from that seq, so a browser that stayed connected misses nothing. Each
device's last session list from the node stays too, shown greyed while the
node is away.

A node whose code differs from the hub's (codeupdate.stamp) gets the hub's
code over the channel and is "update" until it comes back with it; nothing
is routed to it meanwhile. One that installed it but has busy sessions
comes back on its old code to drain them (codeupdate.py) and is served.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import logging
import time
from collections import deque
from typing import Any, Callable
from urllib.parse import quote

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import auth, channel, codeupdate, noise, xfer
from .link import Hub, Push
from .node_rpc import RpcError

log = logging.getLogger("clicker4ai.hub")

router = APIRouter()

# after the hub starts, how long a node that has not connected yet shows as
# "connecting" rather than offline (it retries within 30 s)
CONNECTING_SECS = 60

# Failed joins across all clients, as for device logins (main.py): a node
# token is ~50 bits and lives 10 minutes; this caps guessing
JOIN_FAIL_LIMIT = 10
JOIN_FAIL_WINDOW = 60.0
_join_failures: deque = deque()


def _join_throttled(now: float) -> bool:
    while _join_failures and now - _join_failures[0] > JOIN_FAIL_WINDOW:
        _join_failures.popleft()
    return len(_join_failures) >= JOIN_FAIL_LIMIT


# a terminal's output waiting for a slow browser: past this the browser leg
# is closed with 4413 (too slow, reopen), as the node does for a local one
TERM_BACKLOG = 4 * 1024 * 1024

# a node that is connected but does not answer a request: past this the
# caller gets an error instead of holding its browser's connection (below
# the app's own "connection is stale" threshold). Not for an upload, whose
# answer comes when the whole file is there.
NODE_CALL_SECS = 30

# what a node may push to a viewer (node.py); nothing else reaches a browser
NODE_PUSH_TYPES = frozenset({"sessions", "attached", "event", "error"})


class _Xfer:
    def __init__(self, kind: str, source=None):
        self.kind = kind            # "get" (node → hub) or "put" (hub → node)
        self.key = xfer.new_key()
        self.id = xfer.new_id()
        self.source = source        # put: the browser's body
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=16)   # get: plain chunks
        self.abandoned = False
        self.claimed = False
        self.started = False        # get: the browser's response began


_XFERS: dict[str, _Xfer] = {}


class _TermLeg:
    """The browser side of one remote True View: output queued per terminal,
    so a slow browser holds up only itself."""

    def __init__(self, relay):
        self.relay = relay
        self.queue: asyncio.Queue = asyncio.Queue()
        self.backlog = 0
        self.task = asyncio.create_task(self._pump())
        self.closed = False
        self.ended = asyncio.Event()

    async def _pump(self) -> None:
        while True:
            kind, data = await self.queue.get()
            if kind == "b":
                self.backlog -= len(data)
                await self.relay.send_bytes(data)
            elif kind == "j":
                await self.relay.send_json(data)
            else:
                await self.relay.close(data)
                return

    def put(self, kind: str, data) -> None:
        if self.closed:
            return
        if kind == "b":
            self.backlog += len(data)
            if self.backlog > TERM_BACKLOG:
                self.end(4413)
                return
        self.queue.put_nowait((kind, data))

    def end(self, code: int = 1000) -> None:
        if not self.closed:
            self.closed = True
            self.ended.set()
            self.queue.put_nowait(("close", code))


class RemoteLink:
    """A node in another process, reached over its channel."""

    def __init__(self, hub: Hub, record: dict):
        self.hub = hub
        self.node_id = record["id"]
        self.name = record.get("name") or self.node_id
        self.key = record.get("key") or ""
        self.ch: channel.Channel | None = None
        # online | offline | update | connecting (from the hub's start until
        # the node's first connection, at most CONNECTING_SECS)
        self.status = "connecting"
        self.since = time.time()     # when the status last changed
        self.locks: list[str] = []
        self.info: dict = {}
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._viewers: dict[str, tuple[dict, Push]] = {}
        self._subs: dict[str, dict[str, int]] = {}      # vid -> sid -> last seq
        self._vid_device: dict[str, str | None] = {}
        # device id -> (its folders here then, its last list)
        self._lists: dict[str | None, tuple[list | None, list]] = {}
        self._terms: dict[str, _TermLeg] = {}
        self.update_info: dict = {}
        # our code is installed there, the node restarts into it when its
        # sessions are done (node_client.DRAIN_MAX)
        self.draining = False
        self._close = None

    # ---------- state ----------

    @property
    def online(self) -> bool:
        return self.ch is not None and self.status == "online"

    def _set_status(self, status: str) -> None:
        if status != self.status:
            self.status = status
            self.since = time.time()
            self.hub.changed()

    def last_list(self, device_id: str | None, roots: list | None) -> list:
        """The list the node last sent this device, while its folders here
        are still those (a list from wider ones would show what it lost)."""
        then = self._lists.get(device_id)
        if then is None or then[0] != roots:
            return []
        return list(then[1])

    # ---------- the connection ----------

    async def serve(self, ch: channel.Channel, hello: dict, close=None) -> None:
        """Run one connection until it ends. A newer connection of the
        same node replaces this one (the node reconnected). `close` ends
        the underlying socket (disconnect())."""
        if self.ch is not None:
            self.disconnect()
            self._drop()
        self.ch = ch
        self._close = close
        self.locks = [x for x in hello.get("locks") or [] if isinstance(x, str)]
        self.info = {k: hello.get(k) for k in ("version", "host", "user") if k in hello}
        self.draining = bool(hello.get("staged"))
        self._set_status("online")
        self.hub.changed()   # locks may differ even when the status does not
        log.warning("node %s (%s) connected", self.name, self.node_id)
        try:
            for vid, (view, _) in list(self._viewers.items()):
                await ch.send({"t": "viewer_open", "vid": vid, "view": view})
                for sid, seq in list(self._subs.get(vid, {}).items()):
                    await ch.send({"t": "command", "vid": vid, "view": view,
                                   "msg": {"type": "attach", "session_id": sid,
                                           "since_seq": seq}})
            if self.hub.known_devices is not None:
                known = self.hub.known_devices()
                if known is not None:
                    await ch.send({"t": "sweep", "known": known})
            while True:
                msg = await ch.recv()
                if msg is None:
                    break
                await self._on_message(msg)
        except (noise.NoiseError, channel.ChannelError, WebSocketDisconnect,
                RuntimeError) as e:
            log.warning("node %s: connection ended (%s)", self.name, e)
        except (ValueError, TypeError) as e:
            # a message of the wrong shape (bad base64, a number that is none)
            log.warning("node %s: bad message, closing (%r)", self.name, e)
        finally:
            if self.ch is ch:
                self._drop()
                log.warning("node %s (%s) disconnected", self.name, self.node_id)

    def disconnect(self) -> None:
        """Close the socket; the node connects again by itself."""
        close, self._close = self._close, None
        if close is not None:
            asyncio.get_running_loop().create_task(_quietly(close))

    def _drop(self) -> None:
        self.ch = None
        self.draining = False
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RpcError("node_offline", f"{self.name} is offline"))
        self._pending.clear()
        for leg in self._terms.values():
            leg.put("j", {"type": "exit", "reason": f"Node {self.name} went offline"})
            leg.end()
        self._terms.clear()
        self._set_status("offline")

    async def _send(self, msg: dict) -> None:
        ch = self.ch
        if ch is None:
            raise RpcError("node_offline", f"{self.name} is offline")
        try:
            await ch.send(msg)
        except Exception as e:
            raise RpcError("node_offline", f"{self.name}: {e}") from None

    async def _request(self, msg: dict, timeout: float | None = NODE_CALL_SECS) -> dict:
        if not self.online:
            raise RpcError("node_offline", f"{self.name} is offline")
        rid = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._send({**msg, "id": rid})
            resp = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise RpcError("node_offline",
                           f"{self.name} did not answer in {timeout:g} s") from None
        finally:
            self._pending.pop(rid, None)
        if resp.get("ok"):
            return resp.get("result") or {}
        err = resp.get("error") or {}
        raise RpcError(str(err.get("code") or "internal"), str(err.get("message") or ""),
                       err.get("data") if isinstance(err.get("data"), dict) else None)

    async def _on_message(self, msg: dict) -> None:
        t = msg.get("t")
        if t == "result":
            fut = self._pending.get(msg.get("id"))
            if fut is not None and not fut.done():
                fut.set_result(msg)
        elif t == "push":
            self._on_push(str(msg.get("vid") or ""), msg.get("payload") or {})
        elif t == "term_out":
            leg = self._terms.get(str(msg.get("tid") or ""))
            if leg is not None:
                if "b" in msg:
                    leg.put("b", base64.b64decode(msg["b"]))
                else:
                    leg.put("j", msg.get("j") or {})
        elif t == "term_end":
            leg = self._terms.pop(str(msg.get("tid") or ""), None)
            if leg is not None:
                leg.end(int(msg.get("code") or 1000))

    def _on_push(self, vid: str, payload: dict) -> None:
        entry = self._viewers.get(vid)
        if entry is None:
            return
        kind = payload.get("type") if isinstance(payload, dict) else None
        if kind not in NODE_PUSH_TYPES:
            # the browser gets it as the hub's own word: an "rpc_result" or
            # a "hello" from a node would pass for the hub's
            log.warning("node %s: dropped a push of type %r", self.name, kind)
            return
        subs = self._subs.setdefault(vid, {})
        if kind == "sessions":
            # the folders the node made it for: a list on its way while the
            # device's folders changed is not kept for the new ones
            self._lists[self._vid_device.get(vid)] = (payload.get("roots"),
                                                      payload.get("sessions") or [])
        elif kind == "event":
            sid = payload.get("session_id")
            seq = (payload.get("ev") or {}).get("seq")
            if sid in subs and isinstance(seq, int):
                subs[sid] = max(subs[sid], seq)
        elif kind == "attached":
            sid = payload.get("session_id")
            seqs = [e.get("seq") for e in payload.get("events") or []
                    if isinstance(e, dict) and isinstance(e.get("seq"), int)]
            if sid in subs and seqs:
                subs[sid] = max(subs[sid], *seqs)
        entry[1](payload)

    # ---------- NodeLink ----------

    async def call(self, method: str, params: dict, view: dict) -> dict:
        return await self._request({"t": "call", "method": method,
                                    "params": params, "view": view})

    async def open_viewer(self, vid: str, view: dict, on_push: Push) -> None:
        self._viewers[vid] = (view, on_push)
        self._vid_device[vid] = view.get("id")
        if self.online:
            with contextlib.suppress(RpcError):
                await self._send({"t": "viewer_open", "vid": vid, "view": view})

    async def update_viewer(self, vid: str, view: dict) -> None:
        if vid in self._viewers:
            self._viewers[vid] = (view, self._viewers[vid][1])
        if self.online:
            with contextlib.suppress(RpcError):
                await self._send({"t": "viewer_update", "vid": vid, "view": view})

    async def close_viewer(self, vid: str) -> None:
        self._viewers.pop(vid, None)
        self._subs.pop(vid, None)
        self._vid_device.pop(vid, None)
        if self.online:
            with contextlib.suppress(RpcError):
                await self._send({"t": "viewer_close", "vid": vid})

    async def push_sessions(self, vid: str) -> None:
        if self.online:
            await self._send({"t": "push_sessions", "vid": vid})

    async def command(self, vid: str, msg: dict, view: dict) -> None:
        sid = msg.get("session_id")
        if msg.get("type") == "attach" and isinstance(sid, str):
            self._subs.setdefault(vid, {})[sid] = int(msg.get("since_seq") or 0)
        elif msg.get("type") == "detach":
            self._subs.get(vid, {}).pop(sid, None)
        await self._send({"t": "command", "vid": vid, "msg": msg, "view": view})

    async def terminal(self, sid: str, view: dict, relay) -> None:
        tid = xfer.new_id()
        leg = self._terms[tid] = _TermLeg(relay)
        try:
            await self._send({"t": "term_open", "tid": tid, "sid": sid, "view": view})
            while not leg.closed:
                recv = asyncio.create_task(relay.recv_json())
                closed = asyncio.create_task(leg.ended.wait())
                done, _ = await asyncio.wait({recv, closed},
                                             return_when=asyncio.FIRST_COMPLETED)
                closed.cancel()
                if recv not in done:
                    recv.cancel()
                    break
                item = recv.result()
                if item is None:
                    break
                await self._send({"t": "term_in", "tid": tid, "item": item})
        except RpcError as e:
            leg.put("j", {"type": "exit", "reason": e.message})
        finally:
            if self._terms.pop(tid, None) is not None:
                with contextlib.suppress(RpcError):
                    await self._send({"t": "term_close", "tid": tid})
            leg.end()
            with contextlib.suppress(Exception):
                await leg.task

    async def download(self, view: dict, path: str) -> dict:
        x = _Xfer("get")
        _XFERS[x.id] = x
        try:
            meta = await self._request({"t": "xfer_get", "xid": x.id, "key": x.key.hex(),
                                        "path": path, "view": view})
        except BaseException:
            _XFERS.pop(x.id, None)
            raise
        # a browser gone before its response started never runs
        # _download_body, whose finally would clean up
        asyncio.get_running_loop().call_later(XFER_IDLE_SECS, _unread, x)
        return {**meta, "stream": _download_body(x)}

    async def upload(self, view: dict, dir: str, name: str, chunks) -> dict:
        x = _Xfer("put", source=chunks)
        _XFERS[x.id] = x
        try:
            return await self._request({"t": "xfer_put", "xid": x.id, "key": x.key.hex(),
                                        "dir": dir, "name": name, "view": view},
                                       timeout=None)
        finally:
            _XFERS.pop(x.id, None)

    async def session_image(self, view: dict, sid: str, image_id: str,
                            seq: int, i: int) -> tuple[str, bytes]:
        r = await self._request({"t": "image", "view": view, "sid": sid,
                                 "image_id": image_id, "seq": seq, "i": i})
        return str(r.get("media_type") or "application/octet-stream"), \
            base64.b64decode(r.get("data") or "")

    async def session_text(self, view: dict, sid: str, seq: int) -> str:
        r = await self._request({"t": "text", "view": view, "sid": sid, "seq": seq})
        return str(r.get("text") or "")

    async def device_gone(self, device_id: str) -> None:
        for lst_device in [d for d in self._lists if d == device_id]:
            self._lists.pop(lst_device, None)
        if self.online:
            await self._send({"t": "device_gone", "id": device_id})

    async def incognito_sweep(self, known: list[str]) -> None:
        if self.online:
            await self._send({"t": "sweep", "known": known})


async def _download_body(x: _Xfer):
    """The browser's response body: the node's POST, decrypted on the way
    (xfer.Opener). If the browser goes, the node's request is turned away."""
    x.started = True
    try:
        while True:
            item = await asyncio.wait_for(x.queue.get(), XFER_IDLE_SECS)
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        x.abandoned = True
        _XFERS.pop(x.id, None)


# a transfer that stops moving for this long is given up
XFER_IDLE_SECS = 120


def _unread(x: _Xfer) -> None:
    if not x.started:
        x.abandoned = True
        _XFERS.pop(x.id, None)


async def _offer(x: _Xfer, item) -> bool:
    """Into the browser's queue; False once nobody reads it."""
    waited = 0
    while not x.abandoned:
        try:
            await asyncio.wait_for(x.queue.put(item), 1)
            return True
        except asyncio.TimeoutError:
            waited += 1
            if waited >= XFER_IDLE_SECS:
                x.abandoned = True
                _XFERS.pop(x.id, None)
    return False


async def _quietly(close) -> None:
    with contextlib.suppress(Exception):
        await close()


def content_disposition(kind: str, name: str) -> str:
    """As Starlette's FileResponse writes it."""
    quoted = quote(name)
    if quoted != name:
        return f"{kind}; filename*=utf-8''{quoted}"
    return f'{kind}; filename="{name}"'


# ---------------- routes ----------------

def _hub() -> tuple[Hub, Callable[[], Any]]:
    from . import main
    return main.hub, main.devices


@router.get("/node/key")
async def node_key():
    return {"key": auth.hub_keypair()[1].hex()}


@router.post("/node/xfer/{xid}")
async def node_xfer_post(xid: str, request: Request):
    x = _XFERS.get(xid)
    if x is None or x.kind != "get" or x.claimed:
        return Response(status_code=404)
    x.claimed = True
    try:
        async for chunk in xfer.open_aiter(x.key, x.id, request.stream()):
            if not await _offer(x, chunk):
                return Response(status_code=410)
        if not await _offer(x, None):
            return Response(status_code=410)
    except Exception as e:
        with contextlib.suppress(asyncio.QueueFull):
            x.queue.put_nowait(e if isinstance(e, xfer.XferError) else xfer.XferError(str(e)))
        return Response(status_code=400)
    return Response(status_code=204)


@router.get("/node/xfer/{xid}")
async def node_xfer_get(xid: str):
    x = _XFERS.get(xid)
    if x is None or x.kind != "put" or x.claimed:
        return Response(status_code=404)
    x.claimed = True
    return StreamingResponse(xfer.seal_aiter(x.key, x.id, x.source),
                             media_type="application/octet-stream")


async def _ws_frames(ws: WebSocket):
    async def send_raw(data: bytes) -> None:
        await ws.send_bytes(data)

    async def recv_raw() -> bytes | None:
        msg = await ws.receive()
        if msg["type"] == "websocket.disconnect":
            return None
        data = msg.get("bytes")
        if data is None:
            raise channel.ChannelError("expected a binary frame")
        return data

    return send_raw, recv_raw


@router.websocket("/node/ws")
async def node_ws(ws: WebSocket):
    hub, devices = _hub()
    await ws.accept()
    send_raw, recv_raw = await _ws_frames(ws)
    peer = ws.client.host if ws.client else "?"
    hub_stamp = codeupdate.stamp()

    async def decide(key: bytes, hello: dict) -> dict:
        op = hello.get("op")
        rec = auth.node_by_key(key.hex())
        if op == "join":
            now = time.monotonic()
            if _join_throttled(now):
                return {"ok": False, "error": "too many failed joins; try again in a minute"}
            token = str(hello.get("token") or "")
            if not await asyncio.to_thread(auth.redeem_node_code, token, False):
                _join_failures.append(now)
                return {"ok": False, "error": "the code is wrong, used or expired "
                                              "(`c4ai nodes pair` gives a new one)"}
            return {"ok": True}
        if rec is None or rec.get("local"):
            return {"ok": False, "error": "this node is not known to the hub "
                                          "(removed? `c4ai node join` again)"}
        if op == "leave":
            return {"ok": True}
        if op == "connect":
            # a node that installed code of ours but waits for its busy
            # sessions (node_client) runs on its old code meanwhile; any
            # newer code of ours it gets after the restart
            return {"ok": True, "node_id": rec["id"], "name": rec.get("name"),
                    "stamp": hub_stamp,
                    "update": hello.get("stamp") != hub_stamp and not hello.get("staged")}
        return {"ok": False, "error": f"unknown op {op!r}"}

    try:
        done = await asyncio.wait_for(
            channel.respond(auth.hub_keypair()[0], send_raw, recv_raw, decide), 30)
    except (noise.NoiseError, channel.ChannelError, asyncio.TimeoutError,
            WebSocketDisconnect, RuntimeError) as e:
        log.warning("node connection from %s refused: %s", peer, e or type(e).__name__)
        with contextlib.suppress(Exception):
            await ws.close(code=4401)
        return
    if done is None:
        log.warning("node connection from %s refused", peer)
        with contextlib.suppress(Exception):
            await ws.close(code=4401)
        return
    ch, hello, answer = done
    key_hex = ch.remote_static.hex()
    op = hello.get("op")
    try:
        if op == "join":
            # used up only now: message 1 alone may be a replay
            if not await asyncio.to_thread(auth.redeem_node_code,
                                           str(hello.get("token") or "")):
                await ch.send({"t": "error", "error": "the code was used meanwhile"})
                return
            rec = await asyncio.to_thread(auth.add_remote_node, key_hex,
                                          str(hello.get("name") or "node"))
            hub.sync()
            everywhere = sum(1 for d in devices.list() if d.get("roots") is None)
            log.warning("node %s (%s) joined from %s", rec["name"], rec["id"], peer)
            await ch.send({"t": "joined", "node_id": rec["id"], "name": rec["name"],
                           "devices_all": everywhere})
            return
        rec = auth.node_by_key(key_hex)
        if rec is None:
            return
        if op == "leave":
            await asyncio.to_thread(auth.remove_node, rec["id"])
            hub.sync()
            log.warning("node %s (%s) left", rec.get("name"), rec["id"])
            await ch.send({"t": "left"})
            return
        link = hub.links.get(rec["id"])
        if not isinstance(link, RemoteLink):
            hub.sync()
            link = hub.links.get(rec["id"])
        if not isinstance(link, RemoteLink):
            return
        if answer.get("update"):
            await codeupdate.serve_update(link, ch, hello)
            return
        await link.serve(ch, hello, close=ws.close)
    finally:
        with contextlib.suppress(Exception):
            await ws.close()


def sync_links(hub: Hub) -> None:
    """Hub.links against nodes.json: `nodes remove` (another process) and
    a join both change it."""
    try:
        records = auth.list_nodes()
    except Exception:
        return
    remote = {r["id"]: r for r in records if not r.get("local") and r.get("key")}
    for node_id in [n for n, link in hub.links.items()
                    if isinstance(link, RemoteLink) and n not in remote]:
        link = hub.links.pop(node_id)
        if link.ch is not None:
            ch = link.ch
            link._drop()

            async def tell_and_close(ch=ch, link=link):
                with contextlib.suppress(Exception):
                    await ch.send({"t": "removed"})
                link.disconnect()

            asyncio.get_running_loop().create_task(tell_and_close())
        hub.changed()
    for node_id, rec in remote.items():
        link = hub.links.get(node_id)
        if link is None:
            hub.add(RemoteLink(hub, rec))
            hub.changed()
        elif isinstance(link, RemoteLink) and link.name != rec.get("name"):
            link.name = rec.get("name") or node_id
            hub.changed()


async def syncer(hub: Hub, every: float = 5.0) -> None:
    while True:
        await asyncio.sleep(every)
        with contextlib.suppress(Exception):
            hub.sync()
        for link in list(hub.links.values()):
            if isinstance(link, RemoteLink) and link.status == "connecting" \
                    and time.time() - link.since > CONNECTING_SECS:
                link._set_status("offline")


def file_response_stream(info: dict, inline: bool, extra: dict) -> StreamingResponse:
    kind = info.get("media_type")
    headers = {**extra, "Content-Disposition": content_disposition(
        "inline" if inline else "attachment", str(info.get("name") or "file"))}
    if isinstance(info.get("size"), int):
        headers["Content-Length"] = str(info["size"])
    return StreamingResponse(info["stream"], media_type=kind or "application/octet-stream",
                             headers=headers)

