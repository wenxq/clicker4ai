"""The hub-node seam. The hub (main.py, rpc.py) reaches every node through
a NodeLink; only JSON crosses it, apart from the file and terminal bytes
of a transfer. LocalLink is the node in this process (calls in memory);
a remote node's is remote.RemoteLink, over its own WebSocket.

Session ids: a node knows its sessions by their own id (`sid`); the app
and the hub by `node:sid` (Hub.split_sid / qualify_*), so one list can hold
sessions of several nodes. An id without a node prefix (links and Tabs
saved before nodes, curl) means the local node.

With C4AI_LINK_JSON=1 (the tests) LocalLink passes every message both
ways through json.dumps/loads, so an object that would not survive a real
wire (a Path, a runner) fails here first.
"""

from __future__ import annotations

import json
import os
from typing import Any, AsyncIterator, Awaitable, Callable, Protocol

from .node_rpc import RpcError

Push = Callable[[dict], None]


class NodeLink(Protocol):
    node_id: str
    name: str

    @property
    def online(self) -> bool: ...
    async def call(self, method: str, params: dict, view: dict) -> dict: ...
    async def open_viewer(self, vid: str, view: dict, on_push: Push) -> None: ...
    async def update_viewer(self, vid: str, view: dict) -> None: ...
    async def close_viewer(self, vid: str) -> None: ...
    async def push_sessions(self, vid: str) -> None: ...
    async def command(self, vid: str, msg: dict, view: dict) -> None: ...
    async def terminal(self, sid: str, view: dict, relay: Any) -> None: ...
    async def download(self, view: dict, path: str) -> dict: ...
    async def upload(self, view: dict, dir: str, name: str,
                     chunks: AsyncIterator[bytes]) -> dict: ...
    async def session_image(self, view: dict, sid: str, image_id: str,
                            seq: int, i: int) -> tuple[str, bytes]: ...
    async def session_text(self, view: dict, sid: str, seq: int) -> str: ...
    async def device_gone(self, device_id: str) -> None: ...
    async def incognito_sweep(self, known: list[str]) -> None: ...


def _error_dict(e: RpcError) -> dict:
    return {"code": e.code, "message": e.message, "data": e.data}


class _JsonRelay:
    """The hub's terminal relay as the node sees it through LocalLink:
    control messages round-trip through JSON, bytes go as they are."""

    def __init__(self, relay, rt):
        self.relay = relay
        self.rt = rt

    async def send_bytes(self, data: bytes) -> None:
        assert isinstance(data, bytes), type(data)
        await self.relay.send_bytes(data)

    async def send_json(self, obj: dict) -> None:
        await self.relay.send_json(self.rt(obj))

    async def close(self, code: int = 1000) -> None:
        await self.relay.close(code)

    async def recv_json(self) -> dict | None:
        return self.rt(await self.relay.recv_json())


class LocalLink:
    """The node in this process (NodeService). Errors cross as data, as
    they will over a wire: an RpcError is rebuilt on the hub's side, any
    other exception becomes an "internal" one."""

    status = "online"
    since = 0.0

    def __init__(self, node_id: str, name: str, service, roundtrip: bool | None = None):
        self.node_id = node_id
        self.name = name
        self.service = service
        self.roundtrip = (os.environ.get("C4AI_LINK_JSON") == "1"
                          if roundtrip is None else roundtrip)
        self._pushes: dict[str, Push] = {}
        service.emit = self._emit

    @property
    def online(self) -> bool:
        return self.service.manager is not None

    @property
    def locks(self) -> list[str]:
        return list(self.service.config.locks)

    def last_list(self, device_id: str | None, roots: list | None) -> list:
        return []

    def _rt(self, obj):
        return json.loads(json.dumps(obj)) if self.roundtrip else obj

    def _emit(self, vid: str, payload: dict) -> None:
        on_push = self._pushes.get(vid)
        if on_push is not None:
            on_push(self._rt(payload))

    async def _guard(self, fn: Callable[[], Awaitable[Any]]):
        try:
            return await fn()
        except RpcError as e:
            err = self._rt(_error_dict(e))
            raise RpcError(err["code"], err["message"], err["data"]) from None

    async def call(self, method: str, params: dict, view: dict) -> dict:
        params, view = self._rt(params), self._rt(view)
        try:
            result = await self._guard(lambda: self.service.rpc(method, params, view))
        except RpcError:
            raise
        except Exception as e:
            raise RpcError("internal", str(e)) from None
        return self._rt(result)

    async def open_viewer(self, vid: str, view: dict, on_push: Push) -> None:
        self._pushes[vid] = on_push
        self.service.open_viewer(vid, self._rt(view))

    async def update_viewer(self, vid: str, view: dict) -> None:
        self.service.update_viewer(vid, self._rt(view))

    async def close_viewer(self, vid: str) -> None:
        self._pushes.pop(vid, None)
        self.service.close_viewer(vid)

    async def push_sessions(self, vid: str) -> None:
        self.service.push_sessions(vid)

    async def command(self, vid: str, msg: dict, view: dict) -> None:
        await self.service.command(vid, self._rt(msg), self._rt(view))

    async def terminal(self, sid: str, view: dict, relay) -> None:
        if self.roundtrip:
            relay = _JsonRelay(relay, self._rt)
        await self.service.terminal(sid, self._rt(view), relay)

    async def download(self, view: dict, path: str) -> dict:
        view = self._rt(view)
        return self._rt(await self._guard(
            lambda: _sync(self.service.download, view, path)))

    async def upload(self, view: dict, dir: str, name: str, chunks) -> dict:
        view = self._rt(view)
        return self._rt(await self._guard(
            lambda: self.service.upload(view, dir, name, chunks)))

    async def session_image(self, view: dict, sid: str, image_id: str,
                            seq: int, i: int) -> tuple[str, bytes]:
        view = self._rt(view)
        media_type, data = await self._guard(
            lambda: self.service.session_image(view, sid, image_id, seq, i))
        return self._rt(media_type), data

    async def session_text(self, view: dict, sid: str, seq: int) -> str:
        view = self._rt(view)
        return self._rt(await self._guard(
            lambda: self.service.session_text(view, sid, seq)))

    async def device_gone(self, device_id: str) -> None:
        await self.service.device_gone(device_id)

    async def incognito_sweep(self, known: list[str]) -> None:
        await self.service.incognito_sweep(self._rt(known))


async def _sync(fn, *args):
    return fn(*args)


class Hub:
    """The hub's nodes by id, and the `node:sid` routing."""

    def __init__(self, local_id: str):
        self.local_id = local_id
        self.links: dict[str, NodeLink] = {}
        # set by main: called when a node comes, goes or changes (the app
        # gets the node list again); the ids of the devices that exist (a
        # node coming back drops the incognito chats of the others)
        self.on_change: Callable[[], None] = lambda: None
        self.known_devices: Callable[[], list[str] | None] | None = None

    def add(self, link: NodeLink) -> None:
        self.links[link.node_id] = link

    def changed(self) -> None:
        self.on_change()

    def sync(self) -> None:
        """Links against nodes.json (remote.sync_links)."""
        from .remote import sync_links
        sync_links(self)

    def nodes(self) -> list[dict]:
        """For the app: every node, its state ("online", "offline" or
        "update": connected with other code; "draining": true while one
        online waits to restart into the hub's code) and what its owner switched
        off there."""
        out = []
        for n, link in self.links.items():
            item = {"id": n, "name": link.name, "local": n == self.local_id,
                    "online": link.online, "status": link.status,
                    "since": getattr(link, "since", 0) or 0,
                    "locks": list(getattr(link, "locks", []) or [])}
            info = getattr(link, "update_info", None)
            if link.status == "update" and info:
                item["update"] = info
            if link.online and getattr(link, "draining", False):
                item["draining"] = True
            out.append(item)
        return out

    def link(self, node_id: str | None) -> NodeLink:
        """The node's link; refuses an unknown or offline node."""
        link = self.links.get(node_id or self.local_id)
        if link is None:
            raise RpcError("not_found", "no such node")
        if not link.online:
            raise RpcError("node_offline", f"{link.name} is offline")
        return link

    def online(self) -> list[NodeLink]:
        return [link for link in self.links.values() if link.online]

    def split_sid(self, sid: str) -> tuple[str, str]:
        """`node:sid` → (node id, the node's sid); a bare one is local."""
        node, sep, bare = sid.partition(":")
        return (node, bare) if sep else (self.local_id, sid)

    # ---------- the node prefix on the way out ----------
    # Copies, never in place: without the JSON round trip a node hands the
    # same snapshot dicts to every viewer.

    def qualify_sid(self, node_id: str, sid: str | None) -> str | None:
        return f"{node_id}:{sid}" if sid else sid

    def qualify_snapshot(self, node_id: str, snap: dict) -> dict:
        link = self.links.get(node_id)
        return {**snap, "sid": self.qualify_sid(node_id, snap.get("sid")),
                "node": node_id, "node_name": link.name if link else node_id}

    def _qualify_data(self, node_id: str, data):
        """The runner limit's "stop one of these" list names sessions."""
        cands = data.get("candidates") if isinstance(data, dict) else None
        if not isinstance(cands, list):
            return data
        return {**data, "candidates": [
            {**c, "sid": self.qualify_sid(node_id, c.get("sid"))} for c in cands]}

    def qualify_error(self, node_id: str, e: RpcError) -> RpcError:
        return RpcError(e.code, e.message, self._qualify_data(node_id, e.data))

    def qualify_result(self, node_id: str, method: str, result: dict) -> dict:
        if method in ("sessions.create", "sessions.incognito", "sessions.stop",
                      "sessions.rename", "sessions.handoff"):
            return self.qualify_snapshot(node_id, result)
        if method == "state":
            return {**result, "sessions": [self.qualify_snapshot(node_id, s)
                                           for s in result.get("sessions") or []]}
        if method in ("projects.sessions", "projects.search"):
            return {**result, "sessions": [
                {**s, "runner_sid": self.qualify_sid(node_id, s.get("runner_sid"))}
                for s in result.get("sessions") or []]}
        return result

    def qualify_push(self, node_id: str, payload: dict) -> dict:
        kind = payload.get("type")
        if kind == "sessions":
            return {**payload, "sessions": [self.qualify_snapshot(node_id, s)
                                            for s in payload.get("sessions") or []]}
        if kind == "event":
            return {**payload,
                    "session_id": self.qualify_sid(node_id, payload.get("session_id"))}
        if kind == "attached":
            out = {**payload,
                   "session_id": self.qualify_sid(node_id, payload.get("session_id"))}
            if payload.get("snapshot"):
                out["snapshot"] = self.qualify_snapshot(node_id, payload["snapshot"])
            return out
        if kind == "error":
            out = {k: v for k, v in payload.items() if k != "ref_sid"}
            if payload.get("ref_sid"):
                out["ref"] = self.qualify_sid(node_id, payload.get("ref"))
            if "data" in payload:
                out["data"] = self._qualify_data(node_id, payload["data"])
            return out
        return payload
