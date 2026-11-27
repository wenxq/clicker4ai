"""A remote node: `c4ai node join|leave|run`.

The node opens the connection (no port to open on its host, works behind
NAT) to the hub's /node/ws and keeps it: the channel (channel.py) carries
rpc calls, session commands and pushes, True View bytes and the control of
file transfers (the files themselves go by HTTP, xfer.py). When it drops,
the node connects again at once and then backs off; runners keep running
meanwhile, viewers and terminals end (the hub opens the viewers again and
attaches from the last seq it saw; a terminal is reopened by hand).

Nothing here imports main, auth or passkey: a node has no devices.

DATA_DIR/node.json (0600), written by `join`:
    {"hub": base URL, "hub_key": hex, "key": the node's private key (hex),
     "node_id", "name", "joined_at"}
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import getpass
import http.client
import json
import logging
import os
import signal
import socket
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import websockets

from . import VERSION, channel, codeupdate, node_boot, noise, xfer
from .config import DATA_DIR, Config, write_private
from .node import NodeService
from .node_rpc import RpcError

log = logging.getLogger("clicker4ai.node")

STATE_PATH = DATA_DIR / "node.json"
RETRY_FIRST = 0.5
RETRY_MAX = 30.0
# new code installed while sessions were busy: the restart waits for them
# at most this long, then interrupts what is left
DRAIN_MAX = 2 * 3600


class NodeFailure(Exception):
    """A setup problem: printed alone, without a traceback."""


# TLS carries nothing the channel relies on (the Noise keys from `join`
# do), so its certificate is not checked: a self-signed or expired one
# changes nothing. https is still the default, http only when asked.
def _tls() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def base_url(where: str, http: bool = False) -> str:
    """`host[:port]` (or a URL) → the hub's base URL."""
    where = where.strip().rstrip("/")
    if "://" in where:
        u = urlsplit(where)
        if u.scheme not in ("http", "https") or not u.netloc:
            raise NodeFailure(f"not a hub address: {where}")
        return f"{u.scheme}://{u.netloc}"
    if not where or "/" in where:
        raise NodeFailure(f"not a hub address: {where!r} (host or host:port)")
    return f"{'http' if http else 'https'}://{where}"


def _ws_url(base: str) -> str:
    u = urlsplit(base)
    return f"{'wss' if u.scheme == 'https' else 'ws'}://{u.netloc}/node/ws"


def default_name() -> str:
    host = socket.gethostname().split(".")[0] or "localhost"
    try:
        user = getpass.getuser()
    except Exception:
        user = str(os.getuid())
    return f"{host}/{user}"


def load_state() -> dict | None:
    try:
        data = json.loads(STATE_PATH.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise NodeFailure(f"{STATE_PATH} unreadable ({e})") from None
    return data if isinstance(data, dict) else None


def _fetch_key(base: str) -> bytes:
    try:
        with urllib.request.urlopen(f"{base}/node/key", timeout=15,
                                    context=_tls() if base.startswith("https") else None) as r:
            data = json.loads(r.read())
        return bytes.fromhex(data["key"])
    except Exception as e:
        raise NodeFailure(f"no hub at {base} ({e})") from None


async def _open(base: str):
    return await websockets.connect(_ws_url(base), open_timeout=15, proxy=None,
                                    compression=None, max_size=2 * 1024 * 1024,
                                    ssl=_tls() if base.startswith("https") else None)


def _frames(ws):
    async def send_raw(data: bytes) -> None:
        await ws.send(data)

    async def recv_raw() -> bytes | None:
        try:
            data = await ws.recv()
        except websockets.ConnectionClosed:
            return None
        if isinstance(data, str):
            raise channel.ChannelError("expected a binary frame")
        return data

    return send_raw, recv_raw


def _hello(op: str, **extra) -> dict:
    return {"op": op, "stamp": codeupdate.stamp(), "version": VERSION, **extra}


# ---------------- join / leave ----------------

def _hub_devices() -> bool:
    """Whether this data directory has paired devices, i.e. serves as a hub
    (read here, not through auth: a node imports none of the hub's side)."""
    try:
        data = json.loads((DATA_DIR / "devices.json").read_text())
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("devices"))


async def join(where: str, code: str, http: bool = False, name: str | None = None) -> dict:
    if load_state() is not None:
        raise NodeFailure(f"already joined ({STATE_PATH}); `c4ai node leave` first")
    if _hub_devices():
        raise NodeFailure(f"this account runs a hub ({DATA_DIR} has paired devices): "
                          "a hub and a node cannot share one account")
    fp, token = _split_code(code)
    if len(fp) != 26 or not token:
        raise NodeFailure("that is not a node code (`c4ai nodes pair` on the hub)")
    base = base_url(where, http)
    hub_key = await asyncio.to_thread(_fetch_key, base)
    if channel.fingerprint(hub_key) != fp:
        raise NodeFailure(f"{base} is not the hub that issued this code "
                          "(its key does not match)")
    priv, _ = noise.generate_keypair()
    name = name or default_name()
    async with await _open(base) as ws:
        ch, answer = await channel.initiate(priv, hub_key,
                                            _hello("join", token=token, name=name),
                                            *_frames(ws))
        if not answer.get("ok"):
            raise NodeFailure(f"the hub refused: {answer.get('error')}")
        reply = await ch.recv()
    if not reply or reply.get("t") != "joined":
        raise NodeFailure(f"the hub refused: {(reply or {}).get('error') or 'no answer'}")
    state = {"hub": base, "hub_key": hub_key.hex(), "key": priv.hex(),
             "node_id": reply["node_id"], "name": reply["name"], "joined_at": time.time()}
    write_private(STATE_PATH, state)
    return {**state, "devices_all": reply.get("devices_all", 0)}


def _split_code(raw: str) -> tuple[str, str]:
    import re
    parts = [p for p in re.split(r"[\s-]+", (raw or "").strip()) if p]
    if len(parts) < 2:
        return "", ""
    return parts[0].lower(), re.sub(r"[^0-9A-Z]", "", "".join(parts[1:]).upper())


async def leave(force: bool = False) -> str:
    state = load_state()
    if state is None:
        raise NodeFailure("this account has not joined a hub")
    try:
        async with await _open(state["hub"]) as ws:
            ch, answer = await channel.initiate(
                bytes.fromhex(state["key"]), bytes.fromhex(state["hub_key"]),
                _hello("leave"), *_frames(ws))
            if not answer.get("ok"):
                raise NodeFailure(f"the hub refused: {answer.get('error')}")
            reply = await ch.recv()
            if not reply or reply.get("t") != "left":
                raise NodeFailure("the hub did not confirm")
        msg = f"Left the hub at {state['hub']}."
    except NodeFailure:
        if not force:
            raise
        msg = f"Could not reach the hub; forgotten here only ({state['hub']})."
    except Exception as e:
        if not force:
            raise NodeFailure(f"cannot reach the hub at {state['hub']} ({e}); "
                              "--force forgets it here only") from None
        msg = f"Could not reach the hub; forgotten here only ({state['hub']})."
    STATE_PATH.unlink(missing_ok=True)
    return msg


# ---------------- run ----------------

class _Relay:
    """The hub's end of one True View terminal, as node.NodeService.terminal
    sees it (TermTransport)."""

    def __init__(self, tid: str, out):
        self.tid = tid
        self._out = out
        self.queue: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def send_bytes(self, data: bytes) -> None:
        # until it is on the wire: the terminal counts what its client has
        # not taken yet (terminal.CLIENT_BACKLOG_MAX), and output the link
        # cannot carry would otherwise pile up here without a limit
        sent = asyncio.Event()
        self._out({"t": "term_out", "tid": self.tid, "b": base64.b64encode(data).decode()},
                  sent)
        await sent.wait()

    async def send_json(self, obj: dict) -> None:
        self._out({"t": "term_out", "tid": self.tid, "j": obj})

    async def close(self, code: int = 1000) -> None:
        if not self.closed:
            self.closed = True
            self._out({"t": "term_end", "tid": self.tid, "code": code})
            self.queue.put_nowait(None)

    async def recv_json(self) -> dict | None:
        if self.closed and self.queue.empty():
            return None
        return await self.queue.get()


class _Session:
    """One connection's worth of node state: what goes out, the viewers the
    hub opened, the terminals and the per-viewer command order."""

    def __init__(self, service: NodeService, ch: channel.Channel, base: str):
        self.service = service
        self.ch = ch
        self.base = base
        self.outbox: asyncio.Queue = asyncio.Queue()
        self.relays: dict[str, _Relay] = {}
        self.cmd_queues: dict[str, asyncio.Queue] = {}
        self.tasks: set[asyncio.Task] = set()
        self.removed = False

    def out(self, msg: dict, sent: asyncio.Event | None = None) -> None:
        """Queue a message for the hub; `sent` is set once it went out (or
        was dropped)."""
        self.outbox.put_nowait((msg, sent))

    def spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self._done)

    def _done(self, t: asyncio.Task) -> None:
        self.tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.warning("node task failed: %r", t.exception(), exc_info=t.exception())

    async def _writer(self) -> None:
        while True:
            msg, sent = await self.outbox.get()
            try:
                await self.ch.send(msg)
            except (TypeError, ValueError) as e:
                log.warning("dropped a message the hub cannot read: %s", e)
            finally:
                if sent is not None:
                    sent.set()

    async def run(self) -> None:
        svc = self.service
        svc.emit = lambda vid, payload: self.out({"t": "push", "vid": vid, "payload": payload})
        writer = asyncio.create_task(self._writer())
        try:
            while True:
                msg = await self.ch.recv()
                if msg is None:
                    return
                self._dispatch(msg)
        finally:
            svc.emit = lambda vid, payload: None
            for vid in list(svc.viewers):
                svc.close_viewer(vid)
            for r in self.relays.values():
                r.closed = True
                r.queue.put_nowait(None)
            self.relays.clear()
            for t in list(self.tasks):
                t.cancel()
            writer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await writer

    def _dispatch(self, msg: dict) -> None:
        svc, t = self.service, msg.get("t")
        vid = str(msg.get("vid") or "")
        if t == "call":
            self.spawn(self._call(msg))
        elif t == "viewer_open":
            svc.open_viewer(vid, msg.get("view") or {})
        elif t == "viewer_update":
            svc.update_viewer(vid, msg.get("view") or {})
        elif t == "viewer_close":
            svc.close_viewer(vid)
            q = self.cmd_queues.pop(vid, None)
            if q is not None:
                q.put_nowait(None)
        elif t == "push_sessions":
            svc.push_sessions(vid)
        elif t == "command":
            q = self.cmd_queues.get(vid)
            if q is None:
                q = self.cmd_queues[vid] = asyncio.Queue()
                self.spawn(self._commands(q))
            q.put_nowait(msg)
        elif t == "term_open":
            self._term_open(msg)
        elif t == "term_in":
            r = self.relays.get(str(msg.get("tid") or ""))
            if r is not None and not r.closed:
                r.queue.put_nowait(msg.get("item"))
        elif t == "term_close":
            r = self.relays.pop(str(msg.get("tid") or ""), None)
            if r is not None:
                r.closed = True
                r.queue.put_nowait(None)
        elif t == "xfer_get":
            self.spawn(self._xfer_get(msg))
        elif t == "xfer_put":
            self.spawn(self._xfer_put(msg))
        elif t == "image":
            self.spawn(self._image(msg))
        elif t == "text":
            self.spawn(self._text(msg))
        elif t == "device_gone":
            self.spawn(svc.device_gone(str(msg.get("id") or "")))
        elif t == "sweep":
            known = msg.get("known")
            if isinstance(known, list):
                self.spawn(svc.incognito_sweep([k for k in known if isinstance(k, str)]))
        elif t == "removed":
            log.warning("the hub removed this node")
            self.removed = True

    def _reply(self, msg: dict, result=None, error: Exception | None = None) -> None:
        out = {"t": "result", "id": msg.get("id")}
        if error is None:
            out.update(ok=True, result=result)
        elif isinstance(error, RpcError):
            out.update(ok=False, error={"code": error.code, "message": error.message,
                                        "data": error.data})
        else:
            out.update(ok=False, error={"code": "internal", "message": str(error)})
        self.out(out)

    async def _call(self, msg: dict) -> None:
        try:
            result = await self.service.rpc(str(msg.get("method") or ""),
                                            msg.get("params") or {}, msg.get("view") or {})
        except Exception as e:
            self._reply(msg, error=e)
        else:
            self._reply(msg, result)

    async def _commands(self, q: asyncio.Queue) -> None:
        """One viewer's commands in order, as a local node takes them."""
        while True:
            msg = await q.get()
            if msg is None:
                return
            with contextlib.suppress(Exception):
                await self.service.command(str(msg.get("vid") or ""),
                                           msg.get("msg") or {}, msg.get("view") or {})

    def _term_open(self, msg: dict) -> None:
        tid = str(msg.get("tid") or "")
        r = self.relays[tid] = _Relay(tid, self.out)

        async def run():
            try:
                await self.service.terminal(str(msg.get("sid") or ""), msg.get("view") or {}, r)
            finally:
                self.relays.pop(tid, None)
                await r.close()

        self.spawn(run())

    async def _image(self, msg: dict) -> None:
        try:
            media_type, data = await self.service.session_image(
                msg.get("view") or {}, str(msg.get("sid") or ""),
                str(msg.get("image_id") or ""), int(msg.get("seq") or 0), int(msg.get("i") or 0))
        except Exception as e:
            self._reply(msg, error=e)
        else:
            self._reply(msg, {"media_type": media_type,
                              "data": base64.b64encode(data).decode()})

    async def _text(self, msg: dict) -> None:
        try:
            text = await self.service.session_text(
                msg.get("view") or {}, str(msg.get("sid") or ""), int(msg.get("seq") or 0))
        except Exception as e:
            self._reply(msg, error=e)
        else:
            self._reply(msg, {"text": text})

    def _http(self):
        u = urlsplit(self.base)
        if u.scheme == "https":
            return http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=120,
                                               context=_tls())
        return http.client.HTTPConnection(u.hostname, u.port or 80, timeout=120)

    async def _xfer_get(self, msg: dict) -> None:
        """A file for the hub: check, answer with its name and size, then
        POST it (xfer.py)."""
        try:
            info = self.service.download(msg.get("view") or {}, str(msg.get("path") or ""))
            path = Path(info["path"])
            size = path.stat().st_size
            fh = open(path, "rb")
        except Exception as e:
            self._reply(msg, error=e if isinstance(e, RpcError)
                        else RpcError("not_found", "cannot read that file"))
            return
        self._reply(msg, {"name": info["name"], "media_type": info["media_type"],
                          "size": size})
        key, xid = bytes.fromhex(msg["key"]), str(msg["xid"])

        def post():
            with fh:
                body = xfer.seal_iter(key, xid, iter(lambda: fh.read(xfer.CHUNK), b""))
                conn = self._http()
                try:
                    conn.request("POST", f"/node/xfer/{xid}", body=body,
                                 headers={"Content-Type": "application/octet-stream"},
                                 encode_chunked=True)
                    conn.getresponse().read()
                finally:
                    conn.close()

        try:
            await asyncio.to_thread(post)
        except Exception as e:
            log.warning("download %s: %s", path, e)

    async def _xfer_put(self, msg: dict) -> None:
        """A file from the hub: the node checks the target first, then
        fetches the body (xfer.py)."""
        key, xid = bytes.fromhex(msg["key"]), str(msg["xid"])
        conn_box: list = []

        async def chunks():
            conn = self._http()
            conn_box.append(conn)
            await asyncio.to_thread(conn.request, "GET", f"/node/xfer/{xid}")
            resp = await asyncio.to_thread(conn.getresponse)
            if resp.status != 200:
                raise xfer.XferError(f"hub answered {resp.status}")
            opener = xfer.Opener(key, xid)
            while True:
                piece = await asyncio.to_thread(resp.read1, xfer.CHUNK)
                if not piece:
                    break
                for chunk in opener.feed(piece):
                    yield chunk
            opener.finish()

        try:
            result = await self.service.upload(msg.get("view") or {}, str(msg.get("dir") or ""),
                                               str(msg.get("name") or ""), chunks())
        except xfer.XferError as e:
            self._reply(msg, error=RpcError("bad_request", f"upload failed: {e}"))
        except Exception as e:
            self._reply(msg, error=e)
        else:
            self._reply(msg, result)
        finally:
            for conn in conn_box:
                conn.close()


async def _update(ch: channel.Channel, service: NodeService, locks: list[str]) -> str:
    """The hub has other code: take it unless updates are blocked here or
    this very code failed before. Returns "restart", "wait" or "drain"
    (installed, but sessions are busy: run on until they are done)."""
    async def status(state: str, message: str = "") -> None:
        with contextlib.suppress(Exception):
            await ch.send({"t": "update_status", "state": state, "message": message})

    msg = await ch.recv()
    if msg is None or msg.get("t") != "update":
        return "wait"
    hub_stamp = str(msg.get("stamp") or "")
    if "updates" in locks:
        await status("refused", "updates are blocked on this node (config locks); "
                                "update it by hand")
        return "wait"
    if hub_stamp in node_boot.failed_stamps():
        await status("refused", f"code {hub_stamp} failed its first start here; "
                                "update this node by hand")
        return "wait"
    if node_boot.on_trial():
        # the hub has moved on from the copy on trial: back to the one
        # before, which takes the hub's code after the restart
        node_boot.abandon()
        await status("failed", "the hub has other code now; rolling back")
        return "restart"
    data = base64.b64decode(msg.get("bundle") or "")
    need = codeupdate.missing([r for r in msg.get("requires") or [] if isinstance(r, dict)])
    copy_from = node_boot.running_copy()

    def prepare(target: Path) -> None:
        got = codeupdate.extract(data, target)
        if got != hub_stamp:
            raise ValueError(f"bundle is {got}, the hub says {hub_stamp}")
        if copy_from is not None and (copy_from / "deps").is_dir():
            import shutil
            shutil.copytree(copy_from / "deps", target / "deps")
        for r in need:
            pin = f"{r['name']}=={r['version']}" if r.get("version") else r["name"] + r["spec"]
            res = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet",
                                  "--target", str(target / "deps"), "--upgrade", pin],
                                 capture_output=True, text=True, timeout=600)
            if res.returncode != 0:
                raise RuntimeError(f"pip {pin}: {(res.stderr or res.stdout)[-400:]}")

    await status("installing", ", ".join(r["name"] for r in need))
    try:
        await asyncio.to_thread(node_boot.install, hub_stamp, prepare)
    except Exception as e:
        log.warning("update failed: %s", e)
        await status("failed", str(e)[:300])
        return "wait"
    busy = service.busy()
    if busy:
        await status("waiting", f"{busy} session(s) busy")
        return "drain"
    await status("restarting")
    return "restart"


async def _drained(service: NodeService) -> None:
    """Returns once nothing is busy, or when the drain runs out of time."""
    until = time.monotonic() + DRAIN_MAX
    while service.busy() > 0 and time.monotonic() < until:
        await asyncio.sleep(2)
    busy = service.busy()
    if busy:
        log.warning("update: %s session(s) still busy after %d min; restarting anyway",
                    busy, DRAIN_MAX // 60)
    else:
        log.warning("update: sessions done; restarting into the new code")


class _Drain:
    """New code installed while sessions were busy (_update): the node runs
    on its old code until they are done, and tells the hub so in hello
    ("staged"; the hub then serves it and offers no other code)."""

    def __init__(self, service: NodeService):
        service.draining = True
        self.task = asyncio.create_task(_drained(service))

    def hello(self) -> dict:
        staged = node_boot.current()
        return {"staged": staged.name if staged else None}


async def run(argv: list[str]) -> int:
    state = load_state()
    if state is None:
        raise NodeFailure("not joined to a hub: `c4ai node join <hub> <code>` first")
    cfg = Config.load()
    if not cfg.allowed_roots:
        print("clicker4ai: allowed_roots is empty: devices reach no folder here "
              f"({DATA_DIR / 'config.json'})", file=sys.stderr)
    node_cfg = cfg.node()
    service = NodeService(node_cfg)
    await service.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    priv, hub_key = bytes.fromhex(state["key"]), bytes.fromhex(state["hub_key"])
    hello = _hello("connect", name=state.get("name"), locks=node_cfg.locks,
                   host=socket.gethostname(), user=default_name().split("/")[-1])
    delay, outcome = RETRY_FIRST, ""
    drain: _Drain | None = None
    while not stop.is_set():
        session_task = asyncio.create_task(_connect_once(
            state["hub"], priv, hub_key, {**hello, **drain.hello()} if drain else hello,
            service, node_cfg.locks))
        stopper = asyncio.create_task(stop.wait())
        done, _ = await asyncio.wait(
            {session_task, stopper} | ({drain.task} if drain else set()),
            return_when=asyncio.FIRST_COMPLETED)
        stopper.cancel()
        if session_task not in done:
            session_task.cancel()
            with contextlib.suppress(BaseException):
                await session_task
            if stopper not in done:   # the drain is over; a stop stays a stop
                outcome = "restart"
            break
        try:
            outcome, connected = session_task.result()
        except Exception as e:
            log.warning("hub %s: %s", state["hub"], e)
            outcome, connected = "", False
            if isinstance(e, (OSError, websockets.InvalidHandshake)):
                node_boot.still_starting()   # the hub is out of reach
        if outcome in ("restart", "removed"):
            break
        if outcome == "drain" and drain is None:
            # back at once on the old code: the hub serves it meanwhile
            drain = _Drain(service)
        delay = RETRY_FIRST if connected else min(delay * 2, RETRY_MAX)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), delay)
    if drain is not None:
        drain.task.cancel()
    await service.stop()
    if outcome == "restart":
        node_boot.restart(argv)
    if outcome == "removed":
        print("clicker4ai: the hub removed this node; `c4ai node leave --force`, "
              "then join again", file=sys.stderr)
        return 2
    return 0


async def _connect_once(base: str, priv: bytes, hub_key: bytes, hello: dict,
                        service: NodeService, locks: list[str]) -> tuple[str, bool]:
    """One connection: ("restart" | "drain" | "removed" | "", whether it got
    in)."""
    async with await _open(base) as ws:
        ch, answer = await channel.initiate(priv, hub_key, hello, *_frames(ws))
        if not answer.get("ok"):
            # not a verdict on the code (an unknown node, say): a copy on
            # trial stays on trial
            log.warning("the hub refused: %s", answer.get("error"))
            await asyncio.sleep(RETRY_MAX)
            return "", False
        if answer.get("update"):
            outcome = await _update(ch, service, locks)
            if outcome == "wait":
                while await ch.recv() is not None:
                    pass
            return outcome, True
        node_boot.confirm()   # this code reached the hub and was understood
        log.warning("connected to the hub at %s as %s", base, answer.get("name"))
        s = _Session(service, ch, base)
        await s.run()
        return ("removed" if s.removed else ""), True
