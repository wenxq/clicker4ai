"""FastAPI app — the hub: auth, REST wrappers over rpc, WebSockets, static
frontend. Sessions, terminals and files live on a node (node.py), reached
through its link (link.py): the local node in this process, remote ones
over their own connection (remote.py, routes under /node/)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import VERSION, files, passkey, quiet, remote, rpc
from .auth import (DeviceStore, DevicesUnreadable, device_name_from_ua, local_node,
                   migrate_roots, needs_passkey, redeem_pairing_code)
from .config import Config
from .link import Hub, LocalLink
from .node import INCOGNITO_DENIED, STEPUP_DENIED, TERMINAL_DENIED, NodeService  # noqa: F401
from .rpc import RpcContext, RpcError, device_view
from .sessions import REWIND_MAX

log = logging.getLogger("clicker4ai.hub")

WEB_DIR = Path(__file__).resolve().parent / "web"

# Files whose change means the running page is out of date. The phone keeps
# app.js in memory, so a restart alone changes nothing there — only a page
# load does. Stamping them on every hello and pong lets the app notice by
# itself, whether it just connected or has been open for hours.
# The translations (web/i18n/*.json) count too: a language added or edited
# is a new frontend as well.
ASSET_FILES = ("index.html", "app.js", "transport.js", "i18n.js", "style.css")


def asset_stamp() -> str:
    """Short digest of the frontend's size+mtime. Computed per call, so a
    frontend-only edit (which needs no restart) is picked up too. VERSION
    stays out: it is read once at start, so a bump made while the server
    ran changed the stamp on the next restart with the frontend unchanged."""
    h = hashlib.sha256()
    langs = sorted("i18n/" + p.name for p in (WEB_DIR / "i18n").glob("*.json"))
    for name in (*ASSET_FILES, *langs):
        try:
            st = (WEB_DIR / name).stat()
            h.update(f"{name}:{st.st_size}:{st.st_mtime_ns}".encode())
        except OSError:
            h.update(f"{name}:-".encode())
    return h.hexdigest()[:12]

# Every `claude` this server starts (SDK sessions and True View) inherits
# this environment: no telemetry, error reporting, auto-updater or other
# non-essential traffic — only the API itself. An explicit value in the
# server's environment wins.
os.environ.setdefault("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
# A server started or restarted from a Claude Code tool call (pm2 included)
# carries CLAUDE_CODE_CHILD_SESSION=1; `claude` then treats itself as a
# child and turns transcript saving off ("Transcript saving is off" in True
# View). The sessions this server starts are top-level, so drop the marker.
os.environ.pop("CLAUDE_CODE_CHILD_SESSION", None)

config = Config.load()
devices = DeviceStore()
# the local node: the same code a remote one runs, reached in memory
node = NodeService(config.node())
_local = local_node()
local = LocalLink(_local["id"], _local["name"], node)
hub = Hub(_local["id"])
hub.add(local)
hub.sync()   # remote nodes from nodes.json, offline until they connect
# every open browser connection, for the node list when a node comes or goes
CONNS: set["WSConn"] = set()


def _nodes_changed() -> None:
    nodes = hub.nodes()
    for conn in list(CONNS):
        conn.push({"type": "nodes", "nodes": nodes})


def _known_devices() -> list[str] | None:
    # an unreadable devices.json lists nobody: every chat would go
    devs = devices.list()
    return None if devices.read_error is not None else [d["id"] for d in devs]


hub.on_change = _nodes_changed
hub.known_devices = _known_devices


# How often incognito chats are checked for idleness and for a device that
# is gone. A revoke from the CLI happens in another process, so this is also
# how quickly its incognito chat disappears.
INCOGNITO_SWEEP_SECS = 60


async def _incognito_sweeper() -> None:
    while True:
        with contextlib.suppress(Exception):
            known = [d["id"] for d in devices.list()]
            # an unreadable devices.json lists nobody: every chat would go
            if devices.read_error is None:
                for link in hub.online():
                    await link.incognito_sweep(known)
        await asyncio.sleep(INCOGNITO_SWEEP_SECS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # roots written before nodes → per node (devices.json copied first)
    with contextlib.suppress(Exception):
        if (n := migrate_roots()):
            log.warning("roots of %d device(s) or code(s) moved to node %s", n, hub.local_id)
    await node.start()
    tasks = [asyncio.create_task(_incognito_sweeper()),
             asyncio.create_task(remote.syncer(hub))]
    yield
    for t in tasks:
        t.cancel()
    await node.stop()


app = FastAPI(title="Clicker4AI", lifespan=lifespan)
app.include_router(remote.router)
# (host, port) of the socket that serves only the node routes, when there
# is one (serve --node-listen / config node_listen); then the main socket
# does not serve them
NODE_SOCKET: tuple[str, int] | None = None


class _NodeSocketApart:
    """With a node socket: the node routes only there, everything else only
    on the main one (HTTP and WebSocket alike). The server address of the
    connection tells the sockets apart."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if NODE_SOCKET is not None and scope["type"] in ("http", "websocket"):
            on_node_socket = (scope.get("server") or (None, None))[1] == NODE_SOCKET[1]
            if on_node_socket != scope.get("path", "").startswith("/node/"):
                if scope["type"] == "http":
                    await JSONResponse({"detail": "not found"}, status_code=404)(
                        scope, receive, send)
                else:
                    await send({"type": "websocket.close", "code": 4404})
                return
        await self.app(scope, receive, send)


app.add_middleware(_NodeSocketApart)

# Device-session cookie. Behind an https public URL it is Secure with the
# __Host- prefix (no Domain, Path=/, https only); on plain http a plain name.
COOKIE_PLAIN = "c4ai_session"
COOKIE_HOST = "__Host-c4ai_session"
# The server enforces the 30-day sliding idle expiry; the cookie itself just
# has to outlive it (browsers cap Max-Age at 400 days).
COOKIE_MAX_AGE = 365 * 24 * 3600
_cookie_secure = False
# Cookies are keyed by name/domain/path, not port, so two instances on the
# same host (dev + prod on different ports) would overwrite each other's
# cookie and log one out. The served port is part of the name to keep them
# apart; None means configure() was never called (tests, in-process use).
_cookie_port: int | None = None

# Global throttle on failed logins (pairing codes are single use and live
# 2 minutes; this caps guessing across all clients).
LOGIN_FAIL_LIMIT = 10
LOGIN_FAIL_WINDOW = 60.0
_login_failures: deque[float] = deque()

# Per-client cap on passkey login/begin: each call leaves a pending challenge,
# and a flood must not push other clients' challenges out of the pool.
LOGIN_BEGIN_LIMIT = 20
LOGIN_BEGIN_WINDOW = 60.0
BEGIN_CLIENTS_MAX = 1024   # addresses remembered before idle ones are dropped
_begin_hits: dict[str, deque[float]] = {}


def configure(public_url: str | None, port: int) -> None:
    """Called by the CLI before serving: an https public URL switches the
    cookie to Secure + __Host- prefix, and pins the passkey RP ID. `port`
    is the one actually served (`serve --port` wins over config.json)."""
    global _cookie_secure, _cookie_port
    _cookie_secure = bool(public_url) and public_url.startswith("https://")
    _cookie_port = int(port) if port else None
    passkey.configure(public_url, port)
    # only where a passkey can wake it again
    devices.idle_lock_secs = config.lock_idle_minutes * 60 if passkey.available() else 0


def _cookie_name() -> str:
    base = COOKIE_HOST if _cookie_secure else COOKIE_PLAIN
    return f"{base}_{_cookie_port}" if _cookie_port else base


def _login_throttled(now: float) -> bool:
    while _login_failures and now - _login_failures[0] > LOGIN_FAIL_WINDOW:
        _login_failures.popleft()
    return len(_login_failures) >= LOGIN_FAIL_LIMIT


def _begin_throttled(client: str, now: float) -> bool:
    """True when `client` already started LOGIN_BEGIN_LIMIT logins within
    the window; otherwise this call is counted."""
    hits = _begin_hits.setdefault(client, deque())
    while hits and now - hits[0] > LOGIN_BEGIN_WINDOW:
        hits.popleft()
    if len(hits) >= LOGIN_BEGIN_LIMIT:
        return True
    hits.append(now)
    if len(_begin_hits) > BEGIN_CLIENTS_MAX:
        for key in [k for k, h in _begin_hits.items()
                    if not h or now - h[-1] > LOGIN_BEGIN_WINDOW]:
            del _begin_hits[key]
    return False


LOCKED_STATUS = 423   # "Locked": the cookie is fine, the session is asleep
# "Precondition Required": the device must register a passkey first
PASSKEY_REQUIRED_STATUS = 428


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="expected a JSON object")
    return body


def _passkey_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except passkey.PasskeyError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _refused_ws_code() -> int:
    """Close code for a cookie verify() refused: 4503 while devices.json
    is unreadable (the cookie may be fine; the app shows a server error
    and retries), else 4401 (sign in again)."""
    return 4503 if devices.read_error is not None else 4401


async def require_device(request: Request) -> dict:
    """The device behind the cookie, locked or not. Only the lock/unlock
    routes use this; everything else goes through require_unlocked or
    require_auth."""
    device = devices.verify(request.cookies.get(_cookie_name()))
    if device is None:
        if devices.read_error is not None:
            raise HTTPException(status_code=503, detail="devices.json unreadable")
        raise HTTPException(status_code=401, detail="unauthorized")
    return device


async def require_unlocked(request: Request) -> dict:
    """An awake device, even one that still owes a passkey: only the
    passkey registration routes use this."""
    device = await require_device(request)
    if device.get("locked"):
        raise HTTPException(status_code=LOCKED_STATUS, detail="locked")
    return device


async def require_auth(request: Request) -> dict:
    device = await require_unlocked(request)
    if needs_passkey(device):
        raise HTTPException(status_code=PASSKEY_REQUIRED_STATUS, detail="passkey_required")
    return device


def _ctx(device: dict | None) -> RpcContext:
    """Per-request rpc context. Built on every request/message so CLI
    changes (revoke, set-roots, set-manage) and a step-up that has just
    expired apply immediately."""
    return RpcContext(devices, device,
                      needs_stepup=bool(device) and passkey.needs_stepup(device))


def _view(ctx: RpcContext, node_id: str) -> dict:
    return device_view(hub, ctx.device, node_id, ctx.needs_stepup)


# ---------------- CSRF guard ----------------

# An upload is a raw body, not JSON. It carries a custom header instead,
# which a cross-site page cannot send without a CORS preflight either.
UPLOAD_PATH = "/api/files/upload"
UPLOAD_HEADER = "x-c4ai-upload"

@app.middleware("http")
async def same_origin_api(request: Request, call_next):
    """No /api/ request from another site, before the cookie is even looked
    at. SameSite=Lax still sends it from a sibling-subdomain page (an
    <img> or a fetch — CORS hides the answer, not the request), and
    verify() counts every request as device activity: such a page could
    hold off the idle lock. Sec-Fetch-Site where the browser sends it
    (none = typed URL), else the Origin check the WebSockets use; without
    either (CLI, curl) it passes."""
    if request.url.path.startswith("/api/"):
        site = request.headers.get("sec-fetch-site")
        bad = site in ("same-site", "cross-site") if site else not _origin_ok(request)
        if bad:
            return JSONResponse({"detail": "cross-site request"}, status_code=403)
    return await call_next(request)


@app.middleware("http")
async def require_json_body(request: Request, call_next):
    """State-changing /api/ requests must be application/json. A cross-site
    form or no-cors fetch cannot send that without a CORS preflight, and
    request.json() alone ignores the Content-Type."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE") \
            and request.url.path.startswith("/api/") \
            and not (request.url.path == UPLOAD_PATH
                     and request.headers.get(UPLOAD_HEADER) == "1"):
        ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return JSONResponse({"detail": "Content-Type must be application/json"},
                                status_code=415)
    return await call_next(request)


# ---------------- auth ----------------

@app.post("/api/login")
async def login(request: Request, response: Response):
    """Redeem a one-time pairing code → new device session cookie."""
    now = time.monotonic()
    if _login_throttled(now):
        raise HTTPException(status_code=429,
                            detail="too many failed logins, try again in a minute")
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="expected a JSON object")
    code = body.get("code")
    devices.check_readable()   # before the one-time code is used up
    grants = redeem_pairing_code(code) if isinstance(code, str) else None
    if grants is None:
        _login_failures.append(now)
        raise HTTPException(status_code=401, detail="invalid or expired pairing code")
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        name = device_name_from_ua(request.headers.get("user-agent", ""))
    # grants (roots, manage_devices, terminal, files, …) come from the code
    # (set by the CLI), never from the request body
    token, _device = devices.create(name, **grants)
    response.set_cookie(
        _cookie_name(), token, max_age=COOKIE_MAX_AGE, path="/",
        httponly=True, samesite="lax", secure=_cookie_secure,
    )
    return {"ok": True}


@app.post("/api/logout")
async def logout(request: Request, response: Response):
    device = devices.verify(request.cookies.get(_cookie_name()))
    if device is not None:
        passkey.drop_elevation(device["id"])
        devices.revoke(device["id"])
        await rpc.device_gone(hub, device["id"])
    response.delete_cookie(_cookie_name(), path="/", httponly=True,
                           samesite="lax", secure=_cookie_secure)
    return {"ok": True}


@app.post("/api/lock")
async def lock(device: dict = Depends(require_auth)):
    """Put this device session to sleep without giving up its grants. The
    cookie stays in the browser; a passkey wakes it (see /api/unlock)."""
    if not device.get("passkey"):
        raise HTTPException(status_code=400,
                            detail="add a passkey first — nothing could unlock this")
    passkey.drop_elevation(device["id"])
    devices.set_locked(device["id"], True)
    return {"ok": True}


@app.post("/api/unlock/begin")
async def unlock_begin(device: dict = Depends(require_device)):
    return _passkey_call(passkey.unlock_options, device)


@app.post("/api/unlock/finish")
async def unlock_finish(request: Request, device: dict = Depends(require_device)):
    """A passkey wakes the session the cookie already points at, so this
    hands out nothing the browser did not already hold."""
    body = await _json_body(request)
    _passkey_call(passkey.unlock_verify, device, body.get("credential"))
    devices.set_locked(device["id"], False)
    return {"ok": True}


# ---------------- passkeys ----------------
# Login (a passkey creates a new, empty device session) and step-up (a
# fresh confirmation for risky actions). See passkey.py: a credential
# carries no grants, so signing in with one can never widen access —
# folders and grants come from the CLI.

@app.get("/api/passkey")
async def passkey_status(request: Request):
    """Whether this origin can use passkeys and whether any is registered
    — the login screen asks before it is authenticated."""
    device = devices.verify(request.cookies.get(_cookie_name()))
    return passkey.status(device)


@app.post("/api/passkey/register/begin")
async def passkey_register_begin(device: dict = Depends(require_unlocked)):
    if passkey.needs_stepup(device):
        raise HTTPException(status_code=403, detail="stepup_required")
    return _passkey_call(passkey.registration_options, device)


@app.post("/api/passkey/register/finish")
async def passkey_register_finish(request: Request,
                                  device: dict = Depends(require_unlocked)):
    if passkey.needs_stepup(device):
        raise HTTPException(status_code=403, detail="stepup_required")
    body = await _json_body(request)
    name = body.get("name") if isinstance(body.get("name"), str) else ""
    cred = _passkey_call(passkey.register_finish, device,
                         body.get("credential"), name)
    # from now on this device session confirms risky actions with the passkey
    devices.set_passkey(device["id"], True)
    passkey.stepup_finish(device)
    return {"ok": True, "id": cred["id"], "name": cred["name"]}


@app.post("/api/passkey/login/begin")
async def passkey_login_begin(request: Request):
    client = request.client.host if request.client else "unknown"
    if _begin_throttled(client, time.monotonic()):
        raise HTTPException(status_code=429,
                            detail="too many sign-in attempts, try again in a minute")
    return _passkey_call(passkey.login_options, client)


@app.post("/api/passkey/login/finish")
async def passkey_login_finish(request: Request, response: Response):
    """A verified passkey creates an *empty* device session: no folders,
    no True View, no device management. The passkey proves who you are;
    what the device may reach is then granted from the CLI."""
    now = time.monotonic()
    if _login_throttled(now):
        raise HTTPException(status_code=429,
                            detail="too many failed logins, try again in a minute")
    body = await _json_body(request)
    try:
        cred = passkey.login_finish(body.get("credential"))
    except passkey.PasskeyError as e:
        _login_failures.append(now)
        raise HTTPException(status_code=401, detail=str(e))
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        name = device_name_from_ua(request.headers.get("user-agent", ""))
    # [] = no folders yet; a passkey device keeps needing one
    token, device = devices.create(name, roots=[], require_passkey=True)
    devices.set_passkey(device["id"], True)
    passkey.record_use(cred["id"], device["id"])
    passkey.stepup_finish(device)   # the login itself was a confirmation
    response.set_cookie(
        _cookie_name(), token, max_age=COOKIE_MAX_AGE, path="/",
        httponly=True, samesite="lax", secure=_cookie_secure,
    )
    return {"ok": True}


@app.post("/api/passkey/require")
async def passkey_require(device: dict = Depends(require_auth)):
    """Turn the passkey requirement on for this device. Only on: turning
    it off is a CLI decision (`devices set <id> --no-passkey`), or a stolen
    cookie could shed it."""
    devices.set_require_passkey(device["id"], True)
    return {"ok": True, "passkey_required": needs_passkey(
        {**device, "require_passkey": True})}


@app.post("/api/passkey/stepup/begin")
async def passkey_stepup_begin(device: dict = Depends(require_auth)):
    return _passkey_call(passkey.stepup_options, device)


@app.post("/api/passkey/stepup/finish")
async def passkey_stepup_finish(request: Request,
                                device: dict = Depends(require_auth)):
    body = await _json_body(request)
    until = _passkey_call(passkey.stepup_verify, device, body.get("credential"))
    return {"ok": True, "until": until}


@app.get("/api/passkeys")
async def passkey_list(device: dict = Depends(require_auth)):
    """The passkeys this device may see: the ones it has signed in with,
    or all of them when it may manage devices."""
    keys = [k for k in passkey.list_public() if passkey.may_touch(k, device)]
    for k in keys:
        k["current_device"] = device["id"] in k["used_by"]
    return {"passkeys": keys, "can_manage": bool(device.get("manage_devices"))}


@app.get("/api/passkeys/signal")
async def passkey_signal(device: dict = Depends(require_auth)):
    """The credential ids this server still accepts, for the browser to
    prune the keychain with (see passkey.signal_payload)."""
    return passkey.signal_payload()


@app.delete("/api/passkeys/{cred_id:path}")
async def passkey_delete(cred_id: str, device: dict = Depends(require_auth)):
    keys = {k["id"]: k for k in passkey.list_public()}
    key = keys.get(cred_id)
    if key is None:
        raise HTTPException(status_code=404, detail="no such passkey")
    if not passkey.may_touch(key, device):
        raise HTTPException(
            status_code=403,
            detail="only a device that signed in with this passkey may remove it")
    if passkey.needs_stepup(device):
        raise HTTPException(status_code=403, detail="stepup_required")
    passkey.remove(cred_id)
    # every device that used it and has no other key: nothing left to
    # confirm or unlock with (a require_passkey device then has to add one)
    devices.clear_passkey(key["used_by"], passkey.devices_with_keys())
    return {"ok": True}


@app.patch("/api/passkeys/{cred_id:path}")
async def passkey_rename(cred_id: str, request: Request,
                         device: dict = Depends(require_auth)):
    """Rename a passkey: freely one this device has signed in with; any
    other only with the manage grant and a fresh passkey confirmation, as
    for renaming another device."""
    key = next((k for k in passkey.list_public() if k["id"] == cred_id), None)
    if key is None:
        raise HTTPException(status_code=404, detail="no such passkey")
    if not passkey.may_touch(key, device):
        raise HTTPException(
            status_code=403,
            detail="only a device that signed in with this passkey may rename it")
    if device["id"] not in key["used_by"] and passkey.needs_stepup(device):
        raise HTTPException(status_code=403, detail="stepup_required")
    body = await _json_body(request)
    name = body.get("name") if isinstance(body.get("name"), str) else ""
    return {"ok": True, "name": _passkey_call(passkey.rename, cred_id, name)}


# ---------------- REST wrappers over the rpc method table ----------------
# Kept for curl and local debugging; the PWA talks rpc over /ws.

async def _rest(device: dict, method: str, params: dict):
    try:
        return await rpc.dispatch(hub, _ctx(device), method, params)
    except RpcError as e:
        raise HTTPException(status_code=rpc.HTTP_STATUS.get(e.code, 500),
                            detail=e.message)


@app.get("/api/state")
async def state(device: dict = Depends(require_auth)):
    return await _rest(device, "state", {})


@app.post("/api/sessions")
async def create_session(request: Request, device: dict = Depends(require_auth)):
    return await _rest(device, "sessions.create", await _json_body(request))


@app.post("/api/sessions/{sid}/stop")
async def stop_session(sid: str, device: dict = Depends(require_auth)):
    return await _rest(device, "sessions.stop", {"sid": sid})


@app.delete("/api/sessions/{sid}")
async def delete_session(sid: str, device: dict = Depends(require_auth)):
    return await _rest(device, "sessions.delete", {"sid": sid})


@app.get("/api/projects")
async def api_projects(device: dict = Depends(require_auth)):
    return await _rest(device, "projects.recent", {})


@app.get("/api/projects/sessions")
async def api_project_sessions(cwd: str, device: dict = Depends(require_auth)):
    return await _rest(device, "projects.sessions", {"cwd": cwd})


@app.get("/api/projects/preview")
async def api_session_preview(session_id: str, cwd: str,
                              device: dict = Depends(require_auth)):
    return await _rest(device, "projects.preview", {"session_id": session_id, "cwd": cwd})


@app.get("/api/browse")
async def api_browse(path: str | None = None, device: dict = Depends(require_auth)):
    return await _rest(device, "browse", {"path": path})


@app.get("/api/library")
async def api_library(cwd: str | None = None, device: dict = Depends(require_auth)):
    return await _rest(device, "library", {"cwd": cwd})


# ---------------- project files (files.py) ----------------

# a file straight from a project: never run as a page on this origin
FILE_HEADERS = {"Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin", "Cache-Control": "no-store"}
FILES_DENIED = "this device may not browse files (devices set --files on the server)"


# a node's refusal (files.FilesError codes) -> HTTP status
FILES_STATUS = {"forbidden": 403, "not_found": 404, "exists": 409, "too_large": 413,
                "node_offline": 503, "node_draining": 503}


def _node_http(e: RpcError) -> HTTPException:
    return HTTPException(status_code=FILES_STATUS.get(e.code, 400), detail=e.message)


def _for_sid(ctx: RpcContext, sid: str):
    """(link, the node's sid, device view) for a `node:sid`, or 404."""
    node_id, bare = hub.split_sid(sid)
    try:
        link = hub.link(node_id)
    except RpcError:
        raise HTTPException(status_code=404, detail="no such session")
    return link, bare, _view(ctx, node_id)


@app.get("/api/files/raw")
async def files_raw(path: str, download: int = 0, node: str | None = None,
                    device: dict = Depends(require_auth)):
    """One file: images inline (the app's <img>), everything else, and
    anything with ?download=1, as an attachment."""
    if not files.can_view(device):
        raise HTTPException(status_code=403, detail=FILES_DENIED)
    ctx = _ctx(device)
    try:
        link = hub.link(node)
        # a local node's file is sent straight from its path
        info = await link.download(_view(ctx, link.node_id), path)
    except RpcError as e:
        raise _node_http(e)
    kind = info["media_type"]
    inline = bool(kind) and not download
    if "stream" in info:   # a remote node's file, as it arrives (remote.py)
        return remote.file_response_stream(info, inline, FILE_HEADERS)
    return FileResponse(info["path"], media_type=kind or "application/octet-stream",
                        filename=info["name"],
                        content_disposition_type="inline" if inline else "attachment",
                        headers=FILE_HEADERS)


@app.get("/api/sessions/image")
async def session_image(sid: str, id: str, seq: int = 0, i: int = 0,
                        device: dict = Depends(require_auth)):
    """An image sent in one of the session's messages (the 🖼 in a bubble),
    read back from its transcripts (node.session_image). No files grant
    needed: it is part of the conversation, which the device may already
    read."""
    link, bare, view = _for_sid(_ctx(device), sid)
    try:
        media_type, data = await link.session_image(view, bare, id, seq, i)
    except RpcError as e:
        raise HTTPException(status_code=404, detail=e.message)
    return Response(data, media_type=media_type, headers=FILE_HEADERS)


@app.get("/api/sessions/text")
async def session_text(sid: str, seq: int, device: dict = Depends(require_auth)):
    """The whole text of a user message the chat shows clipped ("Show
    all"), read back from the transcripts (node.session_text). Same grant
    as session_image: the device may already read the conversation."""
    link, bare, view = _for_sid(_ctx(device), sid)
    try:
        return {"text": await link.session_text(view, bare, seq)}
    except RpcError as e:
        raise HTTPException(status_code=404, detail=e.message)


@app.put(UPLOAD_PATH)
async def files_upload(request: Request, dir: str, name: str, node: str | None = None,
                       device: dict = Depends(require_auth)):
    """Raw request body → dir/name. An existing name is a 409 before any
    byte is read; the app then asks for another name."""
    if request.headers.get(UPLOAD_HEADER) != "1":
        raise HTTPException(status_code=400, detail="missing upload header")
    if not files.can_upload(device):
        raise HTTPException(status_code=403, detail="this device may not upload "
                            "(devices set --files-upload on the server)")
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > files.UPLOAD_MAX:
        raise HTTPException(status_code=413, detail="file too large")
    ctx = _ctx(device)
    try:
        link = hub.link(node)
        return await link.upload(_view(ctx, link.node_id), dir, name, request.stream())
    except RpcError as e:
        raise _node_http(e)


# ---------------- websocket ----------------

class WSConn:
    """One browser connection: a viewer on every node (node.Viewer), whose
    pushes come back here with the node prefix added. The app gets one
    session list, so each node's latest list is kept and sent together."""

    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.vid = uuid.uuid4().hex
        self.queue: asyncio.Queue = asyncio.Queue()
        self._sender: asyncio.Task | None = None
        self.views: dict[str, dict] = {}       # node id -> last view sent
        self.lists: dict[str, list] = {}       # node id -> its session list

    def push(self, payload: dict) -> None:
        self.queue.put_nowait(payload)

    def from_node(self, node_id: str, payload: dict) -> None:
        payload = hub.qualify_push(node_id, payload)
        if payload.get("type") == "sessions":
            self.lists[node_id] = payload.get("sessions") or []
            for gone in [n for n in self.lists if n not in hub.links]:
                self.lists.pop(gone)   # a node removed meanwhile
            merged = [s for lst in self.lists.values() for s in lst]
            merged.sort(key=lambda s: s.get("last_active") or 0, reverse=True)
            payload = {**payload, "sessions": merged}
        self.push(payload)

    async def open(self, ctx: RpcContext) -> None:
        """A viewer on every node; an offline one keeps it for when it is
        back, and its last session list for this device shows meanwhile."""
        for link in list(hub.links.values()):
            view = self.views[link.node_id] = _view(ctx, link.node_id)
            if not link.online:
                last = link.last_list(ctx.device_id, view.get("roots"))
                if last:
                    self.from_node(link.node_id, {"type": "sessions", "sessions": last})
            await link.open_viewer(self.vid, view,
                                   lambda p, n=link.node_id: self.from_node(n, p))

    async def refresh(self, ctx: RpcContext) -> None:
        """The device's view of each node, sent again where it changed (CLI
        `devices set`, a step-up that started or ran out)."""
        for link in list(hub.links.values()):
            if link.node_id not in self.views:   # a node that joined meanwhile
                self.views[link.node_id] = _view(ctx, link.node_id)
                await link.open_viewer(self.vid, self.views[link.node_id],
                                       lambda p, n=link.node_id: self.from_node(n, p))
                continue
            view = _view(ctx, link.node_id)
            if self.views.get(link.node_id) != view:
                self.views[link.node_id] = view
                await link.update_viewer(self.vid, view)

    async def _send_loop(self) -> None:
        while True:
            payload = await self.queue.get()
            await self.ws.send_text(json.dumps(payload, default=str))

    def start(self) -> None:
        self._sender = asyncio.create_task(self._send_loop())

    async def close(self) -> None:
        for link in list(hub.links.values()):
            with contextlib.suppress(Exception):
                await link.close_viewer(self.vid)
        if self._sender:
            self._sender.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._sender


def _origin_ok(ws: WebSocket | Request) -> bool:
    """Same-origin allowlist for browser WS upgrades (and /api/ requests
    from a browser without Sec-Fetch-Site). Non-browser clients
    (no Origin header) pass — cross-site WebSocket hijacking is a browser
    attack, and browsers always send Origin on WS upgrades."""
    origin = ws.headers.get("origin")
    if origin is None:
        return True
    try:
        o = urlparse(origin)
    except ValueError:
        return False
    if o.scheme not in ("http", "https") or not o.netloc:
        return False
    host = ws.headers.get("host", "")

    def norm(netloc: str, scheme: str) -> str:
        if ":" in netloc:
            return netloc
        return f"{netloc}:{443 if scheme == 'https' else 80}"

    return norm(o.netloc, o.scheme) == norm(host, o.scheme)


async def _ws_auth(ws: WebSocket) -> tuple[str, dict] | None:
    """Cookie-only WS auth (no tokens in query strings) + Origin allowlist.
    Accepts the socket first so the browser can observe the close code.
    Returns (device token, device); callers re-verify the token on every
    incoming message so a revoked device is dropped (close 4401) within
    one ping and scope changes apply immediately."""
    await ws.accept()
    # Origin first: verify() counts as device activity, which a same-site
    # page must not be able to refresh (it would defeat the idle lock)
    if not _origin_ok(ws):
        await ws.close(code=4403)
        return None
    token = ws.cookies.get(_cookie_name())
    device = devices.verify(token)
    if device is None:
        await ws.close(code=_refused_ws_code())
        return None
    if device.get("locked"):
        await ws.close(code=4423)   # cookie fine, session asleep
        return None
    if needs_passkey(device):
        await ws.close(code=4428)   # register a passkey first (REST)
        return None
    # the app's own time zone (?tz=Europe/Warsaw): quiet hours follow it,
    # kept on the device for checks made without this socket (quiet.py)
    tz = quiet.device_zone(ws.query_params.get("tz"))
    if tz and tz != device.get("tz") and devices.set_tz(device["id"], tz):
        device = {**device, "tz": tz}
    return token, device


# How often an open socket is checked against the device store without
# waiting for the client to send something: a revoked, locked or narrowed
# device must not go on receiving pushes from a client that stays silent.
WS_RECHECK_SECS = 10


def _refusal_code(device: dict | None) -> int | None:
    """The close code for a device that may no longer use a socket, else None."""
    if device is None:
        return _refused_ws_code()
    if device.get("locked"):
        return 4423
    if needs_passkey(device):
        return 4428
    return None


async def _watch_device(ws: WebSocket, conn: "WSConn", token: str) -> None:
    """Close the socket when its device is revoked, locked or needs a passkey,
    and send the nodes the device's current view (a narrowed scope applies
    now). peek, not verify: this check is not device activity."""
    while True:
        await asyncio.sleep(WS_RECHECK_SECS)
        device = devices.peek(token)
        code = _refusal_code(device)
        if code is not None:
            with contextlib.suppress(Exception):
                await ws.close(code=code)
            return
        with contextlib.suppress(Exception):
            await conn.refresh(_ctx(device))


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    auth = await _ws_auth(ws)
    if auth is None:
        return
    token, device = auth
    conn = WSConn(ws)
    conn.start()
    CONNS.add(conn)
    watcher = asyncio.create_task(_watch_device(ws, conn, token))
    conn.push({"type": "hello", "version": VERSION, "assets": asset_stamp(),
               "rewind_max": REWIND_MAX, "node": hub.local_id, "nodes": hub.nodes()})
    try:
        await conn.open(_ctx(device))   # each node sends its session list
        while True:
            raw = await ws.receive_text()
            device = devices.verify(token)
            code = _refusal_code(device)
            if code is not None:
                await ws.close(code=code)
                break
            ctx = _ctx(device)
            # scope may have shrunk (CLI set-roots): the nodes drop what is outside it
            await conn.refresh(ctx)
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            try:
                await handle_ws(conn, ctx, msg)
            except Exception as e:
                conn.push({"type": "error", "message": str(e),
                           "ref": msg.get("type")})
    except WebSocketDisconnect:
        pass
    finally:
        watcher.cancel()
        CONNS.discard(conn)
        await conn.close()


async def handle_ws(conn: WSConn, ctx: RpcContext, msg: dict) -> None:
    mtype = msg.get("type")
    if mtype == "ping":
        # The stamp also travels here, not just in hello: a page that stays
        # connected would otherwise never learn the frontend changed.
        conn.push({"type": "pong", "assets": asset_stamp()})
        return
    if mtype == "rpc":
        rid = msg.get("id")
        try:
            result = await rpc.dispatch(hub, ctx, str(msg.get("method") or ""),
                                        msg.get("params") or {})
            conn.push({"type": "rpc_result", "id": rid, "ok": True,
                       "result": result})
        except RpcError as e:
            err = {"code": e.code, "message": e.message}
            if e.data:
                err["data"] = e.data
            conn.push({"type": "rpc_result", "id": rid, "ok": False,
                       "error": err})
        except Exception as e:
            conn.push({"type": "rpc_result", "id": rid, "ok": False,
                       "error": {"code": "internal", "message": str(e)}})
        return
    if mtype == "sessions":
        for link in hub.online():
            await link.push_sessions(conn.vid)
        return

    # a session command: the node of `node:sid` acts on it
    sid = str(msg.get("session_id") or "")
    node_id, bare = hub.split_sid(sid)
    link = hub.links.get(node_id)
    if link is None:
        conn.push({"type": "error", "code": "no_session",
                   "message": "no such session", "ref": sid})
        return
    if not link.online:
        conn.push({"type": "error", "code": "node_offline", "ref": sid,
                   "message": f"{link.name} is offline"})
        return

    if mtype in ("send", "btw"):
        # each asks Claude something new (compact only condenses what is
        # there, a cheap last step while the cache is warm, so it passes);
        # checked before the node closes a True View for it, so a refused
        # prompt leaves the terminal alone
        refused = quiet.refusal(ctx.device)
        if refused:
            conn.push({"type": "error", "code": "quiet_hours", "message": refused,
                       "ref": sid})
            return

    if mtype == "permission" and msg.get("apply_suggestions") and ctx.needs_stepup:
        # "Always allow" widens what the session may do without asking
        # again, so on a passkey device it needs a fresh confirmation.
        # The plain one-off Allow/Deny never does.
        conn.push({"type": "error", "code": "stepup_required",
                   "message": "Confirm with your passkey to always allow",
                   "ref": msg.get("request_id", "")})
        return

    await link.command(conn.vid, {**msg, "session_id": bare},
                       conn.views.get(node_id) or _view(ctx, node_id))


# ---------------- true view (real claude TUI over a PTY) ----------------

# how often an open True View checks whether quiet hours began or ended
QUIET_POLL_SECS = 20


class _TermRelay:
    """The hub's leg of a True View terminal: the browser's WebSocket on
    one side, the node's attach (node.NodeService.terminal) on the other.
    Binary frames are raw terminal output, text frames JSON control
    messages. Every client message re-verifies the device (revoked or
    locked → close 4401) and goes to the node with the device's current
    view, which ends the terminal if its grant or folder is gone."""

    def __init__(self, ws: WebSocket, token: str, node_id: str, device: dict):
        self.ws = ws
        self.token = token
        self.node_id = node_id
        self._device = device
        self._quiet = quiet.refusal(device)
        self._last_view: dict | None = None   # what the node was last sent
        self._pending: asyncio.Future | None = None

    def discard(self) -> None:
        """The terminal is over: drop a receive still waiting."""
        if self._pending is not None and not self._pending.done():
            self._pending.cancel()

    def view(self, device: dict) -> dict:
        """The device's view of the node, with the quiet-hours answer for
        it ("quiet": why a prompt is refused now, or None)."""
        self._device = device
        self._quiet = quiet.refusal(device)
        self._last_view = {**_view(_ctx(device), self.node_id), "quiet": self._quiet}
        return self._last_view

    async def send_bytes(self, data: bytes) -> None:
        await self.ws.send_bytes(data)

    async def send_json(self, obj: dict) -> None:
        await self.ws.send_json(obj)

    async def close(self, code: int = 1000) -> None:
        with contextlib.suppress(Exception):
            await self.ws.close(code=code)

    async def recv_json(self) -> dict | None:
        """{"msg": client message, "view": device view}, or None once the
        client is gone (or its device). {"msg": None, "view"} when only the
        quiet-hours answer changed (the window opened or closed): checked
        every QUIET_POLL_SECS against the device as of its last message, so
        the check is no device activity."""
        while True:
            if self._pending is None:
                self._pending = asyncio.ensure_future(self.ws.receive())
            done, _ = await asyncio.wait(
                {self._pending}, timeout=min(QUIET_POLL_SECS, WS_RECHECK_SECS))
            if not done:
                # no client message: the device is looked at without counting
                # as activity (peek). Revoked, locked → close like a lost
                # session; a changed grant or quiet answer goes to the node,
                # which ends the terminal when the grant or folder is gone.
                device = devices.peek(self.token)
                if _refusal_code(device) is not None:
                    await self.close(_refused_ws_code())
                    return None
                view = {**_view(_ctx(device), self.node_id),
                        "quiet": quiet.refusal(device)}
                if view != self._last_view:
                    return {"msg": None, "view": self.view(device)}
                continue
            fut, self._pending = self._pending, None
            try:
                msg = fut.result()
            except (WebSocketDisconnect, RuntimeError):
                return None
            if msg["type"] == "websocket.disconnect":
                return None
            device = devices.verify(self.token)
            if _refusal_code(device) is not None:
                # treat like a lost session: close 4401
                await self.close(_refused_ws_code())
                return None
            text = msg.get("text")
            if not text:
                continue
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):   # anything else is not a message
                return {"msg": data, "view": self.view(device)}


@app.websocket("/ws/term/{sid}")
async def ws_terminal(ws: WebSocket, sid: str):
    """Attach an xterm.js client to the session's PTY terminal; the node's
    side lives in node.NodeService.terminal and term_attach.
    Server→client: binary frames are raw terminal output; text frames are
    JSON control messages ({"type": "exit"|"pong"}). Client→server: JSON
    text frames ({"type": "input"|"resize"|"ping"|"kill"})."""
    auth = await _ws_auth(ws)
    if auth is None:
        return
    token, device = auth
    node_id, bare = hub.split_sid(sid)
    link = hub.links.get(node_id)
    if link is None or not link.online:
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "exit", "reason": "No such session"})
            await ws.close()
        return
    relay = _TermRelay(ws, token, node_id, device)
    try:
        await link.terminal(bare, relay.view(device), relay)
    finally:
        relay.discard()


# ---------------- static frontend ----------------

# "no-cache" means revalidate, not "do not store": the browser still keeps
# the file and the ETag turns the next request into a cheap 304. Without it
# the iOS home-screen app may serve a stale app.js after a frontend change.
NO_CACHE = {"Cache-Control": "no-cache"}
# the app's own page: scripts only from this server's files (no inline
# script, no eval), and never inside another page's frame. SameSite=Lax
# sends the cookie to a frame on a sibling subdomain, whose page could
# then place a tap on "Allow".
PAGE_HEADERS = {**NO_CACHE,
                "Content-Security-Policy": "script-src 'self'; object-src 'none'; "
                                           "base-uri 'none'; frame-ancestors 'none'",
                "X-Frame-Options": "DENY"}


class RevalidatingStatic(StaticFiles):
    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers.update(PAGE_HEADERS)
        return resp


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html", headers=PAGE_HEADERS)


@app.exception_handler(DevicesUnreadable)
async def devices_unreadable(request: Request, exc: DevicesUnreadable):
    return JSONResponse({"detail": str(exc)}, status_code=503)


@app.exception_handler(404)
async def not_found(request: Request, exc):
    if request.url.path.startswith(("/api/", "/ws")):
        return JSONResponse({"detail": "not found"}, status_code=404)
    return FileResponse(WEB_DIR / "index.html", headers=PAGE_HEADERS)


app.mount("/", RevalidatingStatic(directory=str(WEB_DIR)), name="static")
