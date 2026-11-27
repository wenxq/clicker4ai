"""RPC on the hub — the single entry behind WS and REST.

The browser calls these over the /ws control channel:
    {type:"rpc", id, method, params}
        -> {type:"rpc_result", id, ok:true,  result}
        -> {type:"rpc_result", id, ok:false, error:{code, message}}

The hub answers `devices.*` and its part of `state` (the device's own
grants and passkey) itself; every other method runs on a node
(node_rpc.py), reached through its link with the device's view of that
node. The node is the one in the `sid` param (`node:sid`), else the one
in a `node` param, else the local one.

The REST routes in main.py are thin wrappers over the same dispatch (kept
for curl and local debugging).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from . import VERSION, files, node_rpc, passkey, projtrash
from .auth import NAME_MAX, DeviceStore
from .link import Hub
from .node_rpc import HTTP_STATUS, RpcError, _require_str  # noqa: F401  (HTTP_STATUS: tests)
from .scope import node_roots

log = logging.getLogger("clicker4ai.rpc")
# how long the app's state waits for one node before showing its last list
STATE_NODE_SECS = 10


@dataclass
class RpcContext:
    """Who is calling: the device session behind the request and the store
    it came from. What it may reach on a node goes there as its view."""
    devices: DeviceStore
    device: dict | None = None
    # a passkey device that has not confirmed recently (passkey.py); the
    # few methods that widen access refuse until it does
    needs_stepup: bool = False

    @property
    def device_id(self) -> str | None:
        return self.device.get("id") if self.device else None

    @property
    def manages_devices(self) -> bool:
        return bool(self.device and self.device.get("manage_devices"))

    @property
    def can_terminal(self) -> bool:
        return bool(self.device and self.device.get("terminal"))

    def require_stepup(self, what: str) -> None:
        if self.needs_stepup:
            raise RpcError("stepup_required", f"Confirm with your passkey to {what}")


def device_view(hub: Hub, device: dict | None, node_id: str,
                needs_stepup: bool = False, confirm: bool = False) -> dict:
    """What a node is told about the calling device (node.py): its share
    of that node's folders and its grants; passkeys are judged here.
    `confirm` (rpc calls only: it reads passkeys.json, and a terminal sends
    a message per key): whether the device has just confirmed with a
    passkey. That can be any device's key (one synced to a desktop confirms
    there too), so `confirmed` is None when no key could give one (none
    registered, or not on https) — and without `confirm`."""
    device = device or {}
    roots = node_roots(device.get("roots"), node_id, hub.local_id) if device else []
    confirmed = (passkey.is_elevated(device)
                 if confirm and passkey.available() and passkey.has_credentials()
                 else None)
    return {
        "id": device.get("id"),
        "roots": roots,
        "terminal": bool(device.get("terminal")),
        "files": bool(device.get("files") or device.get("files_upload")),
        "files_upload": bool(device.get("files_upload")),
        "manage": bool(device.get("manage_devices")),
        # only where it has every folder (None): a device with a few may
        # not see what it would move or what stands in the way
        "manage_projects": bool(device.get("manage_projects")) and roots is None,
        "quiet_exempt": bool(device.get("quiet_exempt")),
        "stepup_ok": not needs_stepup,
        "confirmed": confirmed,
    }


def manage_projects_nodes(hub: Hub, device: dict | None) -> list[str]:
    """The nodes where the device has the grant: those where it has every
    folder (device_view)."""
    if not device or not device.get("manage_projects"):
        return []
    return [n["id"] for n in hub.nodes()
            if node_roots(device.get("roots"), n["id"], hub.local_id) is None]


def manages_projects_somewhere(hub: Hub, device: dict | None) -> bool:
    """The grant, on at least one node where the device has every folder."""
    return bool(manage_projects_nodes(hub, device))


def _roots_by_node(hub: Hub, raw) -> list[dict] | None:
    """A device's folders for the app: None = everything everywhere, else
    one entry per node it reaches ({node, name, paths}; paths None = the
    whole node)."""
    if raw is None:
        return None
    out = []
    for n in hub.nodes():
        paths = node_roots(raw, n["id"], hub.local_id)
        if paths is None or paths:
            out.append({"node": n["id"], "name": n["name"], "paths": paths})
    return out


async def device_gone(hub: Hub, device_id: str) -> None:
    """A device signed out or was revoked: every node online drops its
    incognito chat now (one offline sweeps it when it comes back)."""
    for link in hub.online():
        try:
            await link.device_gone(device_id)
        except Exception:
            pass


# ---------------- methods on the hub ----------------

async def _state(hub: Hub, params: dict, ctx: RpcContext) -> dict:
    out = {
        "ok": True,
        "version": VERSION,
        # the local node: a session id saved without a node prefix is its
        "node": hub.local_id,
        "home": "",
        "sessions": [],
        "defaults": None,
        # each node's own (its account, its CLI): the model pickers
        "node_defaults": {},
        "can_terminal": ctx.can_terminal,   # True View grant (pair --terminal)
        "passkey_device": bool(ctx.device and ctx.device.get("passkey")),
        "require_passkey": bool(ctx.device and ctx.device.get("require_passkey")),
        "has_roots": False,
        "can_incognito": False,
        "can_manage": ctx.manages_devices,
        # project files without Claude (files.py; devices set --files)
        "can_files": files.can_view(ctx.device),
        "can_upload": files.can_upload(ctx.device),
        # move project folders, the trash (projtrash.py; devices set --manage-projects)
        # (only on a node where it has every folder: device_view)
        "can_manage_projects": manages_projects_somewhere(hub, ctx.device),
        # ...and where: the folder actions offer move and trash only there
        "manage_projects_nodes": manage_projects_nodes(hub, ctx.device),
        "trash_days": projtrash.TRASH_DAYS,
        "sdk_attention": False,
        # nodes whose `claude` sign-in ends soon or has ended (login_watch.py)
        "login_warnings": [],
        "nodes": hub.nodes(),
        # where this device may open its incognito chat (app.js asks which)
        "incognito_nodes": [],
    }
    links = list(hub.links.values())
    views = [device_view(hub, ctx.device, link.node_id, ctx.needs_stepup) for link in links]

    async def ask(link, view) -> dict | None:
        if link.node_id == hub.local_id:
            return await link.call("state", {}, view)   # its error is the answer
        if not link.online:
            return None
        try:
            return await asyncio.wait_for(link.call("state", {}, view), STATE_NODE_SECS)
        except (RpcError, asyncio.TimeoutError) as e:
            # one node going or hanging does not take the others' lists
            log.warning("state from node %s: %s", link.node_id,
                        getattr(e, "message", "") or type(e).__name__)
            return None

    # all at once: a hanging node costs STATE_NODE_SECS once, not per node
    parts = await asyncio.gather(*(ask(link, view) for link, view in zip(links, views)))
    for link, view, part in zip(links, views, parts):
        if part is None:
            # what it showed this device last, greyed in the app meanwhile
            out["sessions"] += [hub.qualify_snapshot(link.node_id, s)
                                for s in link.last_list(ctx.device_id, view["roots"])]
            continue
        part = hub.qualify_result(link.node_id, "state", part)
        out["sessions"] += part["sessions"]
        for key in ("has_roots", "can_incognito", "sdk_attention"):
            out[key] = out[key] or bool(part.get(key))
        if part.get("can_incognito"):
            out["incognito_nodes"].append(link.node_id)
        if isinstance(part.get("login_warning"), dict):
            out["login_warnings"].append({**part["login_warning"], "node": link.node_id})
        if isinstance(part.get("defaults"), dict):
            out["node_defaults"][link.node_id] = part["defaults"]
        if link.node_id == hub.local_id or out["defaults"] is None:
            out["home"], out["defaults"] = part["home"], part["defaults"]
    out["sessions"].sort(key=lambda s: s.get("last_active") or 0, reverse=True)
    return out


async def _devices_list(hub: Hub, params: dict, ctx: RpcContext) -> dict:
    # sync on purpose: DeviceStore is also used from the event loop (verify)
    devs = ctx.devices.list()
    if not ctx.manages_devices:   # without the pairing grant: only itself
        devs = [d for d in devs if d["id"] == ctx.device_id]
    for d in devs:
        d["current"] = d["id"] == ctx.device_id
        d["roots"] = _roots_by_node(hub, d.get("roots"))
    return {"devices": devs, "can_manage": ctx.manages_devices}


async def _devices_rename(hub: Hub, params: dict, ctx: RpcContext) -> dict:
    """Rename a device: its own name always, another device's only with the
    manage grant (and a fresh passkey confirmation, like revoking one)."""
    device_id = _require_str(params, "id")
    name = _require_str(params, "name")
    if device_id != ctx.device_id:
        if not ctx.manages_devices:
            raise RpcError("forbidden", "this device may only rename itself")
        ctx.require_stepup("rename another device")
    name = " ".join(name.split())
    if not name:
        raise RpcError("bad_request", "name must not be empty")
    if len(name) > NAME_MAX:
        raise RpcError("bad_request", f"name is longer than {NAME_MAX} characters")
    if ctx.devices.name_taken(name, except_id=device_id):
        raise RpcError("bad_request", "another device already has that name or id")
    if not ctx.devices.set_name(device_id, name):
        raise RpcError("not_found", "no such device")
    return {"ok": True, "id": device_id}


async def _devices_revoke(hub: Hub, params: dict, ctx: RpcContext) -> dict:
    device_id = _require_str(params, "id")
    if device_id != ctx.device_id and not ctx.manages_devices:
        raise RpcError("forbidden", "this device may only sign itself out")
    if device_id != ctx.device_id:
        ctx.require_stepup("sign out another device")
    if not ctx.devices.revoke(device_id):
        raise RpcError("not_found", "no such device")
    # the credential itself stays: it grants nothing on its own
    passkey.drop_device(device_id)
    passkey.drop_elevation(device_id)
    await device_gone(hub, device_id)
    return {"ok": True, "current": device_id == ctx.device_id}


# ---------------- methods on a node ----------------

# node methods that must leave every device's folders alone: the node knows
# only the caller's, so the hub adds all of them (projtrash.py)
ROOTS_METHODS = {"projects.check", "projects.trash", "projects.move"}


def _device_roots(ctx: RpcContext, node_id: str, local_id: str) -> list[str]:
    out: set[str] = set()
    for d in ctx.devices.list():
        own = node_roots(d.get("roots"), node_id, local_id)
        out.update(own or ())   # None = the whole ceiling, protected anyway
    return sorted(out)


async def _on_node(hub: Hub, method: str, params: dict, ctx: RpcContext) -> dict:
    """Run a node method on the node the params point at."""
    params = dict(params)
    params.pop("_device_roots", None)   # only the hub fills it in
    sid = params.get("sid")
    if isinstance(sid, str) and sid:
        node_id, params["sid"] = hub.split_sid(sid)
        if node_id not in hub.links:
            raise RpcError("not_found", "no such session")
    else:
        node_id = params.pop("node", None) or hub.local_id
        if not isinstance(node_id, str):
            raise RpcError("bad_request", "node must be a string")
    link = hub.link(node_id)
    if method in ROOTS_METHODS:
        params["_device_roots"] = _device_roots(ctx, node_id, hub.local_id)
    try:
        result = await link.call(method, params, device_view(
            hub, ctx.device, node_id, ctx.needs_stepup, confirm=True))
    except RpcError as e:
        raise hub.qualify_error(node_id, e) from None
    return hub.qualify_result(node_id, method, result)


HUB_METHODS = {
    "state": _state,
    "devices.list": _devices_list,
    "devices.rename": _devices_rename,
    "devices.revoke": _devices_revoke,
}
# every method the app may call; those not on the hub run on a node
METHODS = {**{name: None for name in node_rpc.METHODS}, **HUB_METHODS}


async def dispatch(hub: Hub, ctx: RpcContext, method: str, params: dict) -> dict:
    if method not in METHODS:
        raise RpcError("unknown_method", f"unknown method: {method}")
    if not isinstance(params, dict):
        raise RpcError("bad_request", "params must be an object")
    handler = HUB_METHODS.get(method)
    if handler is not None:
        return await handler(hub, params, ctx)
    return await _on_node(hub, method, params, ctx)
