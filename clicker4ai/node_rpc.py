"""The node's rpc methods: everything that touches sessions, transcripts,
folders and files on this node. The hub (rpc.py) routes a call here with
the calling device's view (NodeCtx) and answers `devices.*` and its part
of `state` itself. Nothing here imports the hub's modules (main, auth,
passkey): a node runs without them.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from claude_agent_sdk import rename_session

from . import files, library, login_watch, projects, projtrash, sdk_update, search, trust
from .backends import codex as cx
from .backends import opencode as oc
from .config import BACKENDS, INCOGNITO_DIR, NodeConfig, OPENCODE_DEFAULT_MODEL
from .scope import Scope, incognito_home
from .sessions import (
    INCOGNITO_MODES,
    REMOTE_MODES,
    FolderBusy,
    RunnerLimit,
    SessionManager,
    valid_model,
)
from .watch import valid_session_id

# same cut as the automatic title (sessions.py), so a renamed session cannot
# grow a label the cards refuse to fit
TITLE_MAX = 64


class RpcError(Exception):
    """An rpc refusal; crosses the hub-node seam as {code, message, data}."""
    def __init__(self, code: str, message: str, data: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data or None


@dataclass
class NodeCtx:
    """Who is calling, as the hub tells the node (node.py): the device's
    view (id, its share of this node's folders, its grants, whether its
    passkey has confirmed lately) and the scope resolved from it here."""
    view: dict
    scope: Scope

    @property
    def device(self) -> dict:
        return self.view

    @property
    def device_id(self) -> str | None:
        return self.view.get("id")

    @property
    def manages_devices(self) -> bool:
        return bool(self.view.get("manage"))

    @property
    def can_terminal(self) -> bool:
        return bool(self.view.get("terminal"))

    @property
    def manages_projects(self) -> bool:
        return bool(self.view.get("manage_projects"))

    def require_stepup(self, what: str) -> None:
        """A passkey device that has not confirmed recently (passkey.py,
        judged by the hub): the few methods that widen access refuse."""
        if not self.view.get("stepup_ok"):
            raise RpcError("stepup_required", f"Confirm with your passkey to {what}")

    def require_confirmation(self, what: str) -> None:
        """A fresh passkey confirmation from ANY device, not only one that
        carries a passkey: a key synced to a desktop confirms there too.
        Without a key on the hub (or off https) the action stays CLI-only.
        `confirmed` (from the hub): None = no key could confirm, else
        whether this device has just done so."""
        confirmed = self.view.get("confirmed")
        if confirmed is None:
            raise RpcError("forbidden", f"To {what} from the app, open it at its "
                                        "https address with a key registered; "
                                        "otherwise use the server's CLI")
        if not confirmed:
            raise RpcError("stepup_required", f"Confirm with your passkey to {what}")


# rpc error code -> HTTP status, for the REST wrappers
HTTP_STATUS = {
    "bad_request": 400,
    "forbidden": 403,
    "not_found": 404,
    "unknown_method": 404,
    "stepup_required": 403,
    "runner_limit": 409,
    "untrusted": 409,
    "blocked": 409,
    "folder_busy": 409,
    "internal": 500,
    "node_offline": 503,
    "node_draining": 503,
}


def _require_str(params: dict, key: str) -> str:
    val = params.get(key)
    if not isinstance(val, str) or not val:
        raise RpcError("bad_request", f"missing required param: {key}")
    return val


def _jailed_path(raw: str, scope: Scope) -> Path:
    """Resolve a user-supplied path and require it inside the caller's scope."""
    p = scope.resolve(raw)
    if p is None:
        raise RpcError("forbidden", "outside allowed folders")
    return p


def _jailed_opt(params: dict, key: str, scope: Scope) -> str | None:
    """Optional path param: None when absent, else jailed to the scope."""
    raw = params.get(key)
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise RpcError("bad_request", f"{key} must be a string")
    return str(_jailed_path(raw, scope))


async def _require_project_session(session_id: str, cwd: str, scope: Scope,
                                   backend: str = "claude") -> None:
    """The past session must belong to project `cwd` and stay in scope."""
    if backend == "opencode":
        found = await oc.session_cwd(session_id, cwd)
    elif backend == "codex":
        found = await cx.session_cwd(session_id, cwd)
    else:
        found = await asyncio.to_thread(projects.session_cwd, session_id, cwd)
    if found is None or not scope.contains(found):
        raise RpcError("not_found", "no such session in this project")


def _holding_runner(m: SessionManager, session_id: str, scope: Scope):
    """The runner (in scope, most recently active) whose conversation
    includes claude session `session_id`, else None."""
    held = [r for r in m.runners.values()
            if session_id in r.claude_ids and scope.contains(r.cwd)]
    return max(held, key=lambda r: r.last_active) if held else None


def _session_id(params: dict, key: str) -> str:
    val = _require_str(params, key)
    if not valid_session_id(val):
        raise RpcError("bad_request", f"invalid {key}")
    return val


def _runner(m: SessionManager, params: dict, scope: Scope):
    sid = _require_str(params, "sid")
    runner = m.get(sid)
    if runner is None or not scope.contains(runner.cwd):
        raise RpcError("not_found", "no such session")
    return runner


def runner_limit_error(e: RunnerLimit, scope: Scope) -> RpcError:
    """Turn the limit into an rpc error the app can act on: the message
    explains it, the data offers what may be stopped to make room —
    narrowed to the folders this device may see, so the refusal never
    reveals a session outside them."""
    e.candidates = [c for c in e.candidates if scope.contains(c["cwd"])]
    if e.candidates:
        message = (f"{e.limit} sessions are already running — "
                   "stop one to start another")
    else:
        message = (f"{e.limit} sessions are already running, and they are "
                   "all busy or outside this device's folders")
    return RpcError("runner_limit", message,
                    {"limit": e.limit, "candidates": e.candidates})


def untrusted_error(e: trust.Untrusted) -> RpcError:
    """The folder has project settings that would run on their own: the
    data lists them, so the app can ask the device to trust it first."""
    return RpcError("untrusted", "This folder has project settings Claude Code "
                                 "runs on its own — trust it first",
                    {"cwd": e.cwd, "items": e.items, "trusted_parent": e.parent})


async def check_trust(cwd: str) -> None:
    """Raise the rpc error unless a `claude` process may start in cwd."""
    try:
        await asyncio.to_thread(trust.check, cwd)
    except trust.Untrusted as e:
        raise untrusted_error(e) from None


def _snapshots(m: SessionManager, scope: Scope) -> list[dict]:
    return [s for s in m.snapshots() if scope.contains(s["cwd"])]


# What the app may offer per engine. True View needs a server a TUI can attach
# to; Codex's app-server runs on stdio here, so it has no terminal view yet.
BACKEND_CAPABILITIES = {
    # library: the Library screens (skills, commands, agents, MCP) read
    # Claude Code's own files, so they only describe a Claude session
    "claude": {"terminal": True, "effort": True, "btw": True,
               "cost": True, "incognito": True, "library": True},
    "opencode": {"terminal": True, "effort": False, "btw": False,
                 "cost": False, "incognito": False, "library": False},
    "codex": {"terminal": False, "effort": True, "btw": False,
              "cost": False, "incognito": False, "library": False},
}


def _available_backends() -> list[str]:
    """The engines this node can start now. Claude is the base install;
    opencode and codex are optional and must be found on PATH (codex also
    needs a version with the app-server thread/turn API)."""
    available = []
    for backend in BACKENDS:
        if backend == "claude" or (backend == "opencode" and oc.available()) \
                or (backend == "codex" and cx.available()):
            available.append(backend)
    return available


def _default_backend(config: NodeConfig) -> str:
    available = _available_backends()
    if config.backend in available:
        return config.backend
    return available[0] if available else "claude"


log = logging.getLogger("clicker4ai.node_rpc")

# How long a list waits for an optional engine (opencode, codex) before it
# answers without it; one that hangs must not hold up Claude's own lists.
BACKEND_LIST_TIMEOUT = 8.0


async def _bounded(name: str, job: Any, default: Any) -> Any:
    """Await an optional backend's answer, or `default` if it fails or is
    slower than BACKEND_LIST_TIMEOUT."""
    try:
        return await asyncio.wait_for(job, BACKEND_LIST_TIMEOUT)
    except Exception as e:
        log.warning("%s: no answer in time, left out (%s)", name,
                    str(e) or type(e).__name__)
        return default


# ---------------- methods ----------------

async def _state(m: SessionManager, config: NodeConfig, params: dict,
                 ctx: NodeCtx) -> dict:
    """This node's part of `state`; the hub adds the device's own (rpc.py)."""
    available = _available_backends()
    backend = _default_backend(config)
    if backend == "opencode":
        models = await _bounded("opencode models", oc.available_models(), [])
        if models:
            m.note_models(models, "opencode")
    elif backend == "codex":
        models = await _bounded("codex models", cx.available_models(), [])
        if models:
            m.note_models(models, "codex")
    by_backend = {b: m.model_defaults(b) for b in available}
    return {
        "home": str(Path.home()),
        "sessions": _snapshots(m, ctx.scope),
        "defaults": {**m.model_defaults(backend), "modes": REMOTE_MODES,
                     "incognito_modes": INCOGNITO_MODES,
                     "backends": available,
                     "available_backends": available,
                     "backend": backend,
                     "default_backend": backend,
                     "models_by_backend": by_backend,
                     "backend_capabilities": {
                         b: BACKEND_CAPABILITIES[b] for b in available},
                     "opencode_model": OPENCODE_DEFAULT_MODEL},
        # a device signed in with a passkey starts with no folders at all
        # until the CLI gives it some; the app says so instead of looking broken
        "has_roots": bool(ctx.scope.roots),
        # any device with a folder may open one incognito chat
        "can_incognito": bool(ctx.scope.private),
        # a dot on the menu: a newer SDK or a restart to finish one
        # (`claude -v` behind it, cached 60 s: off the event loop)
        "sdk_attention": (ctx.manages_devices
                          and await asyncio.to_thread(sdk_update.WATCH.attention)),
        # the `claude` sign-in ending or gone (login_watch.py): only to a
        # device that can sign in again (True View) and looks after the host
        "login_warning": (await asyncio.to_thread(login_watch.warning)
                          if ctx.can_terminal and ctx.manages_devices else None),
    }


async def _backends_models(m: SessionManager, config: NodeConfig, params: dict,
                           ctx: NodeCtx) -> dict:
    """The model list for one backend, fetched on demand by the picker.
    `state` only carries what is already cached, so a Claude-only user does
    not pay for an opencode server at boot."""
    backend = params.get("backend") or _default_backend(config)
    if backend not in BACKENDS:
        raise RpcError("bad_request", f"unknown backend {backend}")
    if backend not in _available_backends():
        raise RpcError("bad_request", f"backend {backend} is not available")
    if backend == "opencode":
        models = await _bounded("opencode models", oc.available_models(), [])
        if models:
            m.note_models(models, "opencode")
    elif backend == "codex":
        models = await _bounded("codex models", cx.available_models(), [])
        if models:
            m.note_models(models, "codex")
    return {"backend": backend, **m.model_defaults(backend)}


async def _sessions_create(m: SessionManager, config: NodeConfig, params: dict,
                           ctx: NodeCtx) -> dict:
    cwd = _jailed_path(_require_str(params, "cwd"), ctx.scope)
    if cwd.is_relative_to(INCOGNITO_DIR):
        # only sessions.incognito opens these, never a second runner or a
        # resume that would outlive the erase
        raise RpcError("forbidden", "an incognito folder opens only as its incognito chat")
    if not cwd.is_dir():
        raise RpcError("bad_request", "cwd is not a directory")
    backend = params.get("backend") or _default_backend(config)
    if backend not in BACKENDS:
        raise RpcError("bad_request", f"unknown backend {backend}")
    if backend not in _available_backends():
        raise RpcError("bad_request", f"backend {backend} is not available")

    model = params.get("model") or "default"
    if model != "default" and not valid_model(model, backend):
        raise RpcError("bad_request", "invalid model")
    mode = params.get("mode") or "default"
    if mode not in REMOTE_MODES:
        raise RpcError("bad_request", f"permission mode {mode} is not available "
                                      "in remote control")
    resume = params.get("resume") or None
    if resume is not None:
        if not valid_session_id(resume):
            raise RpcError("bad_request", "invalid resume id")
        await _require_project_session(resume, str(cwd), ctx.scope, backend)
        if not params.get("fork"):
            # a second runner on the same claude session would only
            # duplicate the list entry: open the one that exists
            held = _holding_runner(m, resume, ctx.scope)
            if held:
                return held.snapshot()
    elif backend == "claude":
        # a new session starts its process right away (a resumed one with
        # its first message, checked on the send path)
        await check_trust(str(cwd))
    title = params.get("title") or ""
    if not isinstance(title, str):
        raise RpcError("bad_request", "title must be a string")
    try:
        runner = await m.create(
            cwd=str(cwd),
            model=model,
            mode=mode,
            resume=resume,
            fork=bool(params.get("fork")),
            title=" ".join(title.split())[:TITLE_MAX],   # as a rename would
            backend=backend,
        )
    except RunnerLimit as e:
        raise runner_limit_error(e, ctx.scope)
    except FolderBusy as e:
        raise RpcError("folder_busy", str(e))
    return runner.snapshot()


async def _sessions_incognito(m: SessionManager, config: NodeConfig, params: dict,
                              ctx: NodeCtx) -> dict:
    """Open this device's incognito chat, starting one if it has none."""
    home = incognito_home(ctx.device_id or "")
    if home is None or home not in ctx.scope.private:
        raise RpcError("forbidden", "an incognito chat needs a device with "
                                    "at least one folder")
    model = params.get("model") or "default"
    if not valid_model(model):
        raise RpcError("bad_request", "invalid model")
    mode = params.get("mode") or "default"
    if mode not in INCOGNITO_MODES:
        raise RpcError("bad_request", f"permission mode {mode} is not available "
                                      "in an incognito chat")
    try:
        runner = await m.create_incognito(ctx.device_id, home, model, mode)
    except RunnerLimit as e:
        raise runner_limit_error(e, ctx.scope)
    return runner.snapshot()


async def _sessions_handoff(m: SessionManager, config: NodeConfig, params: dict,
                            ctx: NodeCtx) -> dict:
    """Continue a session on another engine: {"sid", "backend", "model"?,
    "mode"?}. Opens a new session (the old one stays) and returns its
    snapshot."""
    src = _runner(m, params, ctx.scope)
    backend = params.get("backend")
    if backend not in BACKENDS:
        raise RpcError("bad_request", f"unknown backend {backend}")
    if backend not in _available_backends():
        raise RpcError("bad_request", f"backend {backend} is not available")
    model = params.get("model") or "default"
    if model != "default" and not valid_model(model, backend):
        raise RpcError("bad_request", "invalid model")
    mode = params.get("mode") or None
    if mode is not None and mode not in REMOTE_MODES:
        raise RpcError("bad_request", f"permission mode {mode} is not available "
                                      "in remote control")
    if backend == "claude":
        await check_trust(src.cwd)
    try:
        runner = await m.handoff(src.sid, backend, model, mode,
                                 budget=config.handoff_budget)
    except ValueError as e:
        raise RpcError("bad_request", str(e)) from None
    except RunnerLimit as e:
        raise runner_limit_error(e, ctx.scope)
    except FolderBusy as e:
        raise RpcError("folder_busy", str(e))
    return runner.snapshot()


async def _sessions_stop(m: SessionManager, config: NodeConfig, params: dict,
                         ctx: NodeCtx) -> dict:
    runner = _runner(m, params, ctx.scope)
    await runner.stop()
    return runner.snapshot()


async def _sessions_rename(m: SessionManager, config: NodeConfig, params: dict,
                           ctx: NodeCtx) -> dict:
    """Rename a session. Titles are not unique — they are a label, not an id."""
    runner = _runner(m, params, ctx.scope)
    if runner.incognito:
        raise RpcError("forbidden", "an incognito chat keeps its name")
    title = " ".join(_require_str(params, "title").split())
    if not title:
        raise RpcError("bad_request", "title must not be empty")
    await runner.rename(title[:TITLE_MAX])
    return runner.snapshot()


async def _sessions_rewind(m: SessionManager, config: NodeConfig, params: dict,
                           ctx: NodeCtx) -> dict:
    """"Edit from here" on one of the latest prompts: {"text", "prompts",
    "files"}. With "dry" it only reports what would go (the confirmation)."""
    runner = _runner(m, params, ctx.scope)
    seq = params.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool):
        raise RpcError("bad_request", "seq must be an integer")
    try:
        return await runner.rewind(seq, m.terminal_open(runner.sid),
                                   dry=bool(params.get("dry")))
    except ValueError as e:
        raise RpcError("bad_request", str(e)) from None


async def _sessions_delete(m: SessionManager, config: NodeConfig, params: dict,
                           ctx: NodeCtx) -> dict:
    sid = _require_str(params, "sid")
    runner = m.get(sid)
    if runner is not None and not ctx.scope.contains(runner.cwd):
        raise RpcError("not_found", "no such session")
    await m.delete(sid)
    return {"ok": True}


async def _projects_recent(m: SessionManager, config: NodeConfig, params: dict,
                           ctx: NodeCtx) -> dict:
    available = _available_backends()
    # side by side: the slowest engine, not the sum of them, sets the wait
    jobs: list[tuple[str, Any]] = []
    if "claude" in available:
        jobs.append(("claude", asyncio.to_thread(projects.recent_projects, 200)))
    if "opencode" in available:
        jobs.append(("opencode", _bounded(
            "opencode projects", oc.recent_projects(200), [])))
    if "codex" in available:
        jobs.append(("codex", _bounded(
            "codex projects", cx.recent_projects(200), [])))
    results = await asyncio.gather(*(job for _, job in jobs)) if jobs else []
    pages: list[tuple[str, list[dict]]] = [
        (backend, items) for (backend, _), items in zip(jobs, results)]

    merged: dict[str, dict] = {}
    for backend, items in pages:
        for item in items:
            path = item.get("path")
            if not path:
                continue
            cur = merged.get(path)
            if cur is None:
                cur = merged[path] = {
                    **item,
                    "session_count": 0,
                    "backend_counts": {},
                }
            cur["session_count"] += int(item.get("session_count") or 0)
            cur["backend_counts"][backend] = (
                cur["backend_counts"].get(backend, 0)
                + int(item.get("session_count") or 0))
            cur["last_active_ms"] = max(int(cur.get("last_active_ms") or 0),
                                        int(item.get("last_active_ms") or 0))
            cur["exists"] = bool(cur.get("exists") or item.get("exists"))
    items = [p for p in merged.values() if ctx.scope.contains(p["path"])]
    items.sort(key=lambda p: p.get("last_active_ms") or 0, reverse=True)
    return {"projects": items}


PINNED_MAX = 50   # pinned past sessions looked up per project list
PAST_PAGE = 25    # past sessions per page ("Show more" loads the next)


def _merge_past(pages: list[tuple[str, list[dict], bool]], offset: int,
                limit: int) -> tuple[list[dict], bool]:
    """Merge backend pages on one timeline. Each backend was asked for
    `offset + limit + 1` rows, so slicing here leaves the next page intact;
    the over-fetch costs a little when both backends have long histories."""
    merged: list[dict] = []
    seen: set[str] = set()
    more = False
    for backend, rows, backend_more in pages:
        more = more or backend_more
        for row in rows:
            sid = row.get("session_id") or ""
            if sid and sid in seen:
                continue
            seen.add(sid)
            merged.append({**row, "backend": row.get("backend") or backend})
    merged.sort(key=lambda s: s.get("last_modified_ms") or 0, reverse=True)
    return merged[offset:offset + limit], more or len(merged) > offset + limit


async def _projects_sessions(m: SessionManager, config: NodeConfig, params: dict,
                             ctx: NodeCtx) -> dict:
    cwd = str(_jailed_path(_require_str(params, "cwd"), ctx.scope))
    # ids the app has pinned in this project (optional); a bounded list of
    # well-formed ids, anything else is ignored rather than refused
    pinned = params.get("pinned")
    pinned = [p for p in pinned if isinstance(p, str) and valid_session_id(p)][:PINNED_MAX] \
        if isinstance(pinned, list) else []
    offset = params.get("offset", 0)
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise RpcError("bad_request", "invalid offset")
    available = _available_backends()
    fetch = offset + PAST_PAGE + 1   # +1 tells whether this page is the last
    jobs: list[tuple[str, Any]] = []
    if "claude" in available:
        jobs.append(("claude", asyncio.to_thread(
            projects.past_sessions, cwd, fetch, offset=0, pinned=pinned)))
    if "opencode" in available:
        jobs.append(("opencode", _bounded(
            "opencode sessions", oc.past_sessions(cwd, fetch, 0, pinned),
            ([], False))))
    if "codex" in available:
        jobs.append(("codex", _bounded(
            "codex sessions", cx.past_sessions(cwd, fetch, 0, pinned),
            ([], False))))
    results = await asyncio.gather(*(job for _, job in jobs)) if jobs else []
    pages = [(backend, past, more)
             for (backend, _), (past, more) in zip(jobs, results)]
    page, more = _merge_past(pages, offset, PAST_PAGE)
    # worktree sessions carry their own cwd; keep only those in scope
    page = [s for s in page if ctx.scope.contains(s["cwd"] or cwd)]
    # a transcript some runner already holds opens as that runner, as
    # from the session list, instead of offering to resume it again
    for s in page:
        held = _holding_runner(m, s["session_id"], ctx.scope)
        s["runner_sid"] = held.sid if held else None
    # the offset of the next page, counted before the scope filter above
    return {"sessions": page, "next": offset + PAST_PAGE if more else None}


def _backend_param(params: dict, config: NodeConfig) -> str:
    backend = params.get("backend") or _default_backend(config)
    if not isinstance(backend, str) or backend not in BACKENDS:
        raise RpcError("bad_request", f"unknown backend {backend}")
    return backend


async def _projects_preview(m: SessionManager, config: NodeConfig, params: dict,
                            ctx: NodeCtx) -> dict:
    session_id = _session_id(params, "session_id")
    cwd = str(_jailed_path(_require_str(params, "cwd"), ctx.scope))
    backend = _backend_param(params, config)
    await _require_project_session(session_id, cwd, ctx.scope, backend)
    if backend == "opencode":
        return {"messages": await oc.session_preview(session_id, cwd)}
    if backend == "codex":
        return {"messages": await cx.session_preview(session_id, cwd)}
    return {"messages": await asyncio.to_thread(
        projects.session_preview, session_id, cwd)}


async def _projects_rename(m: SessionManager, config: NodeConfig, params: dict,
                           ctx: NodeCtx) -> dict:
    """Rename a past session without resuming it: a custom-title line goes
    into its transcript, as /rename in the terminal does. A runner whose
    current claude session this is takes the name too, so the two labels
    never disagree."""
    session_id = _session_id(params, "session_id")
    cwd = str(_jailed_path(_require_str(params, "cwd"), ctx.scope))
    backend = _backend_param(params, config)
    await _require_project_session(session_id, cwd, ctx.scope, backend)
    title = " ".join(_require_str(params, "title").split())[:TITLE_MAX]
    if not title:
        raise RpcError("bad_request", "title must not be empty")
    runners = [r for r in m.runners.values()
               if r.claude_ids and r.claude_ids[-1] == session_id]
    if backend in ("opencode", "codex"):
        # a detached runner keeps no client, so update the engine too and
        # then the runner's local title; the past list reads the former
        try:
            if backend == "opencode":
                await oc.rename_session(session_id, title, cwd)
            else:
                await cx.rename_session(session_id, title, cwd)
        except Exception as e:  # server gone, no such session, wrong folder
            raise RpcError("not_found", f"could not rename: {e}")
        for r in runners:
            r.title = title
            r.title_sync = False
            r.save_meta()
        m.schedule_sessions_update()
        return {"ok": True, "title": title}
    for r in runners:
        await r.rename(title)   # writes the transcript line itself
    if not runners:
        try:
            await asyncio.to_thread(rename_session, session_id, title, cwd)
        except (OSError, ValueError) as e:
            raise RpcError("not_found", f"could not rename: {e}")
    return {"ok": True, "title": title}


SEARCH_PAGE = 50   # search results per page ("Show more" loads the next)
# one search at a time: each reads every transcript, and a second one
# running alongside would only slow both
_search_lock = asyncio.Lock()


async def _projects_search(m: SessionManager, config: NodeConfig, params: dict,
                           ctx: NodeCtx) -> dict:
    query = _require_str(params, "q")
    # optional: one project's sessions only
    cwd = _jailed_opt(params, "cwd", ctx.scope)
    offset = params.get("offset", 0)
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise RpcError("bad_request", "invalid offset")
    # opencode and Codex sessions are matched by name only: their rows come
    # from the engines' own lists, side by side and outside the search lock
    # (a slow engine is left out, as in the project lists)
    available = _available_backends()
    jobs = []
    if "opencode" in available:
        jobs.append(_bounded("opencode titles", oc.title_rows(cwd), []))
    if "codex" in available:
        jobs.append(_bounded("codex titles", cx.title_rows(cwd), []))
    extra, seen = [], set()
    for rows in (await asyncio.gather(*jobs) if jobs else []):
        for row in rows:
            key = (row.get("backend"), row.get("session_id"))
            if key in seen or not row.get("cwd") or not ctx.scope.contains(row["cwd"]):
                continue
            seen.add(key)
            extra.append(row)
    async with _search_lock:
        try:
            found, more = await asyncio.to_thread(
                search.search, query, ctx.scope.contains, SEARCH_PAGE, offset, cwd, extra)
        except search.QueryError as e:
            raise RpcError("bad_request", str(e))
    for s in found:   # a session some runner holds opens as that runner
        held = _holding_runner(m, s["session_id"], ctx.scope)
        s["runner_sid"] = held.sid if held else None
    return {"sessions": found, "next": offset + SEARCH_PAGE if more else None}


async def _browse(m: SessionManager, config: NodeConfig, params: dict,
                  ctx: NodeCtx) -> dict:
    path = params.get("path")
    if path is not None and not isinstance(path, str):
        raise RpcError("bad_request", "path must be a string")
    return await asyncio.to_thread(projects.browse, path, list(ctx.scope.roots))



async def _mkdir(m: SessionManager, config: NodeConfig, params: dict,
                 ctx: NodeCtx) -> dict:
    parent = _jailed_path(_require_str(params, "parent"), ctx.scope)
    name = _require_str(params, "name")
    try:
        child = await asyncio.to_thread(projects.make_dir, parent, name)
    except FileExistsError:
        raise RpcError("exists", "a folder with that name already exists")
    except PermissionError:
        raise RpcError("forbidden", "cannot create a folder here")
    except FileNotFoundError:
        raise RpcError("not_found", "parent folder is gone")
    except (ValueError, OSError) as e:
        raise RpcError("bad_request", str(e) or "could not create the folder")
    return {"path": str(child)}

async def _trust_add(m: SessionManager, config: NodeConfig, params: dict,
                     ctx: NodeCtx) -> dict:
    """Trust a folder, as the terminal's first-run question does: its
    hooks, allow rules and commands may then run without asking."""
    cwd = _jailed_path(_require_str(params, "cwd"), ctx.scope)
    if not cwd.is_dir():
        raise RpcError("bad_request", "not a directory")
    ctx.require_stepup("trust this folder")
    await asyncio.to_thread(trust.add, str(cwd))
    return {"ok": True}


# ---------------- moving projects and the trash (projtrash.py) ----------------

PROJECT_ACTIONS = ("trash", "move", "clear")


def _require_projects(ctx: NodeCtx) -> None:
    # the hub grants it only on a node where the device has every folder
    # (rpc.device_view)
    if not ctx.manages_projects:
        raise RpcError("forbidden", "this device may not move or delete projects "
                                    "(devices set --manage-projects --all-roots "
                                    "on the server)")


def _runners_in(m: SessionManager, path: Path, action: str) -> list:
    return [r for r in m.runners.values() if not r.incognito
            and (r.cwd == str(path)
                 or (action != "clear" and Path(r.cwd).is_relative_to(path)))]


def _recheck(m: SessionManager, a: dict, action: str) -> list:
    """The sessions in the folder again, right before the move: one may
    have started (or been made) while the checks ran off the event loop.
    Nothing awaits between this and the caller's unload or move."""
    runners = _runners_in(m, a["path"], action)
    live = [r.title or Path(r.cwd).name for r in runners if m.is_live(r)]
    if live:
        raise _blocked([{"code": "live", "titles": live}])
    return runners


def _project_args(m: SessionManager, config: NodeConfig, params: dict, ctx: NodeCtx,
                  action: str) -> dict:
    """The folder, the sessions in it and what the checks need. `clear`
    (only the Claude data) concerns the folder's own sessions, the others
    every session below it too."""
    if action not in PROJECT_ACTIONS:
        raise RpcError("bad_request", "action must be trash, move or clear")
    if action != "clear":
        _require_projects(ctx)
    path = _jailed_path(_require_str(params, "path"), ctx.scope)
    if path.is_relative_to(INCOGNITO_DIR):
        raise RpcError("forbidden", "an incognito folder goes with its chat")
    dest = None
    if action == "move":
        dest = _jailed_path(_require_str(params, "dest"), ctx.scope)
    runners = _runners_in(m, path, action)
    # the hub's list of every device's folders on this node (rpc._on_node)
    roots = params.get("_device_roots")
    roots = [r for r in roots if isinstance(r, str)] if isinstance(roots, list) else []
    roots += [str(r) for r in ctx.scope.roots]   # the caller's own, whatever the hub sent
    return {"path": path, "dest": dest, "runners": runners, "device_roots": roots,
            "live": [r.title or Path(r.cwd).name for r in runners if m.is_live(r)]}


def _check(a: dict, action: str, config: NodeConfig, known: set[str]) -> list[dict]:
    return projtrash.blockers(a["path"], action, known=known,
                              device_roots=a["device_roots"],
                              allowed_roots=list(config.allowed_roots),
                              live=a["live"], dest=a["dest"])


async def _engine_blocker(module, backend: str, path: Path,
                          action: str) -> list[dict]:
    """Moving or trashing a folder would leave this engine's sessions
    pointing at their old directory, and neither supports a session move.
    Refuse until that history is gone; a failed check blocks too, since
    acting blindly could orphan it."""
    if action not in ("trash", "move") or backend not in _available_backends():
        return []
    try:
        found = await module.has_sessions_under(str(path))
    except Exception:
        return [{"code": f"{backend}_unknown"}]
    return [{"code": f"{backend}_sessions"}] if found else []


async def _opencode_blocker(path: Path, action: str) -> list[dict]:
    return await _engine_blocker(oc, "opencode", path, action)


async def _codex_blocker(path: Path, action: str) -> list[dict]:
    return await _engine_blocker(cx, "codex", path, action)


def _blocked(blocked: list[dict]) -> RpcError:
    return RpcError("blocked", "this cannot be done now", {"blockers": blocked})


async def _known(m: SessionManager) -> set[str]:
    cwds = [r.cwd for r in m.runners.values() if not r.incognito]
    return await asyncio.to_thread(projtrash.known_paths, cwds)


async def _projects_check(m: SessionManager, config: NodeConfig, params: dict,
                          ctx: NodeCtx) -> dict:
    """What trash / move / clear would do, and what stands in the way:
    the confirmation shows it before anything happens."""
    action = params.get("action")
    a = _project_args(m, config, params, ctx, action)
    known = await _known(m)
    blocked = await asyncio.to_thread(_check, a, action, config, known)
    blocked += await _opencode_blocker(a["path"], action)
    blocked += await _codex_blocker(a["path"], action)
    return await asyncio.to_thread(projtrash.summary, a["path"], action, known=known,
                                   sessions=len(a["runners"]), blocked=blocked)


async def _projects_trash(m: SessionManager, config: NodeConfig, params: dict,
                          ctx: NodeCtx) -> dict:
    """kind "folder": the folder and everything Claude kept for it to the
    trash; kind "data": only the transcripts and sessions, the folder
    stays."""
    kind = params.get("kind")
    if kind not in ("folder", "data"):
        raise RpcError("bad_request", "kind must be folder or data")
    action = "trash" if kind == "folder" else "clear"
    a = _project_args(m, config, params, ctx, action)
    known = await _known(m)
    blocked = await asyncio.to_thread(_check, a, action, config, known)
    blocked += await _opencode_blocker(a["path"], action)
    blocked += await _codex_blocker(a["path"], action)
    if blocked:
        raise _blocked(blocked)
    ctx.require_confirmation("move this to the trash")
    sids = [r.sid for r in _recheck(m, a, action)]
    # no `claude` starts and no session is made in it meanwhile
    busy = str(a["path"])
    m.busy_paths.add(busy)
    try:
        for sid in sids:
            await m.unload(sid)
        try:
            entry = await asyncio.to_thread(projtrash.trash, a["path"], kind, known=known,
                                            sessions=sids, by=ctx.device_id)
        except OSError as e:
            m.load(sids)
            raise RpcError("bad_request", f"could not move to the trash: {e.strerror or e}")
    finally:
        m.busy_paths.discard(busy)
    return {"ok": True, "id": entry["id"]}


async def _projects_move(m: SessionManager, config: NodeConfig, params: dict,
                         ctx: NodeCtx) -> dict:
    """Move or rename a folder within the device's folders, with the
    projects inside, their transcripts and sessions."""
    a = _project_args(m, config, params, ctx, "move")
    known = await _known(m)
    blocked = await asyncio.to_thread(_check, a, "move", config, known)
    blocked += await _opencode_blocker(a["path"], "move")
    blocked += await _codex_blocker(a["path"], "move")
    if blocked:
        raise _blocked(blocked)
    ctx.require_confirmation("move this folder")
    a["runners"] = _recheck(m, a, "move")
    src, dst = a["path"], a["dest"]
    # the sessions in it keep the old cwd until the move ends: none may
    # start meanwhile, nor a new one be made there
    m.busy_paths.add(str(src))
    try:
        try:
            result = await asyncio.to_thread(projtrash.move, src, dst, known=known)
        except OSError as e:
            raise RpcError("bad_request", f"could not move: {e.strerror or e}")
        for r in a["runners"]:
            r.cwd = str(dst) + r.cwd[len(str(src)):]
            r._tail_ff = True   # the watcher finds the transcript again there
            r.save_meta()
    finally:
        m.busy_paths.discard(str(src))
    m.schedule_sessions_update()
    return {"ok": True, **result}


async def _trash_list(m: SessionManager, config: NodeConfig, params: dict,
                      ctx: NodeCtx) -> dict:
    _require_projects(ctx)
    return {"entries": await asyncio.to_thread(projtrash.entries, ctx.scope.contains),
            "days": projtrash.TRASH_DAYS}


async def _trash_restore(m: SessionManager, config: NodeConfig, params: dict,
                         ctx: NodeCtx) -> dict:
    _require_projects(ctx)
    entry = projtrash.get(_require_str(params, "id"))
    if entry is None or not ctx.scope.contains(entry.get("path")):
        raise RpcError("not_found", "no such trash entry")
    blocked = await asyncio.to_thread(projtrash.restore_blockers, entry)
    if blocked:
        raise _blocked(blocked)
    ctx.require_confirmation("restore this from the trash")
    try:
        entry = await asyncio.to_thread(projtrash.restore, entry["id"])
    except projtrash.ProjectError as e:
        raise _blocked(e.data.get("blockers") or [{"code": e.code}])
    except OSError as e:
        raise RpcError("bad_request", f"could not restore: {e.strerror or e}")
    m.load(entry.get("sessions") or [])
    return {"ok": True, "path": entry["path"], "kind": entry["kind"]}


async def _files_call(ctx: NodeCtx, fn, *args):
    if not files.can_view(ctx.device):
        raise RpcError("forbidden", "this device may not browse files "
                                    "(devices set --files on the server)")
    try:
        return await asyncio.to_thread(fn, *args, ctx.scope)
    except files.FilesError as e:
        raise RpcError(e.code if e.code in HTTP_STATUS else "bad_request", e.message)
    except OSError as e:
        raise RpcError("bad_request", e.strerror or str(e))


async def _files_list(m: SessionManager, config: NodeConfig, params: dict,
                      ctx: NodeCtx) -> dict:
    path = params.get("path")
    if path is not None and not isinstance(path, str):
        raise RpcError("bad_request", "path must be a string")
    return await _files_call(ctx, files.list_dir, path)


async def _files_text(m: SessionManager, config: NodeConfig, params: dict,
                      ctx: NodeCtx) -> dict:
    return await _files_call(ctx, files.read_text, _require_str(params, "path"))


async def _library(m: SessionManager, config: NodeConfig, params: dict,
                   ctx: NodeCtx) -> dict:
    cwd = _jailed_opt(params, "cwd", ctx.scope)
    if not ctx.scope.roots:
        # no folders granted yet: user-level config (MCP URLs/commands,
        # skill paths) is not its to see either
        return {"skills": [], "commands": [], "agents": [],
                "mcp_servers": [], "cwd": cwd}
    return await asyncio.to_thread(library.get_library, cwd)


def _require_manager(ctx: NodeCtx) -> None:
    if not ctx.manages_devices:
        raise RpcError("forbidden", "needs the manage grant")


async def _sdk_status(m: SessionManager, config: NodeConfig, params: dict,
                      ctx: NodeCtx) -> dict:
    _require_manager(ctx)
    w = sdk_update.WATCH
    if params.get("check"):
        await w.check()
    return await asyncio.to_thread(w.status, w.busy())


async def _sdk_install(m: SessionManager, config: NodeConfig, params: dict,
                       ctx: NodeCtx) -> dict:
    """Start installing the version the last check offered; the app polls
    sdk.status. Only that exact version: the app never names an arbitrary
    one. `cli` (optional, "Update both"): the CLI version on offer, updated
    right after the SDK installs."""
    _require_manager(ctx)
    ctx.require_confirmation("update the Agent SDK")
    w = sdk_update.WATCH
    version = _require_str(params, "version")
    if not w.update_available() or version != w.latest:
        raise RpcError("bad_request", "that is not the update on offer")
    cli = params.get("cli")
    if cli is not None and (cli != w.cli_latest
                            or not await asyncio.to_thread(w.cli_update_available)):
        raise RpcError("bad_request", "that is not the CLI update on offer")
    if not sdk_update.can_install():
        raise RpcError("forbidden", "no pip here; run: " + sdk_update.hint_command(version))
    if w.installing or w.cli_updating:
        raise RpcError("bad_request", "another update is running")
    asyncio.create_task(w.install(version, and_cli=cli is not None))
    return {"ok": True, "installing": version}


async def _sdk_cli_update(m: SessionManager, config: NodeConfig, params: dict,
                          ctx: NodeCtx) -> dict:
    """Start `claude update` when the last check found a newer CLI; the app
    polls sdk.status. `version` must be the one on offer, as in sdk.install."""
    _require_manager(ctx)
    ctx.require_confirmation("update the claude CLI")
    w = sdk_update.WATCH
    version = _require_str(params, "version")
    if not await asyncio.to_thread(w.cli_update_available) or version != w.cli_latest:
        raise RpcError("bad_request", "that is not the update on offer")
    if w.installing or w.cli_updating:
        raise RpcError("bad_request", "another update is running")
    asyncio.create_task(w.update_cli())
    return {"ok": True, "updating": version}


async def _sdk_restart(m: SessionManager, config: NodeConfig, params: dict,
                       ctx: NodeCtx) -> dict:
    """when: "now" (stops every session), "idle" (once no turn is running
    and no True View is open) or "cancel" (drop a pending "idle")."""
    _require_manager(ctx)
    w = sdk_update.WATCH
    when = params.get("when")
    if when == "cancel":
        w.restart_when_idle = False
        return {"ok": True}
    if when not in ("now", "idle"):
        raise RpcError("bad_request", "when must be now, idle or cancel")
    ctx.require_confirmation("restart the server")
    if not sdk_update.supervised():
        raise RpcError("forbidden", "no supervisor (pm2/systemd) would start the "
                                    "server again; restart it on the host")
    if w.installing or w.cli_updating:
        raise RpcError("bad_request", "wait for the install to finish")
    if when == "idle":
        # armed with nothing pending, it would fire unasked after a later install
        if not w.restart_pending():
            raise RpcError("bad_request", "nothing to restart for")
        w.restart_when_idle = True
        return {"ok": True, "when": "idle"}
    asyncio.get_running_loop().call_later(0.5, sdk_update.restart_now)
    return {"ok": True, "when": "now"}


METHODS = {
    "state": _state,
    "backends.models": _backends_models,
    "sessions.create": _sessions_create,
    "sessions.incognito": _sessions_incognito,
    "sessions.handoff": _sessions_handoff,
    "sessions.stop": _sessions_stop,
    "sessions.rename": _sessions_rename,
    "sessions.rewind": _sessions_rewind,
    "sessions.delete": _sessions_delete,
    "projects.recent": _projects_recent,
    "projects.sessions": _projects_sessions,
    "projects.preview": _projects_preview,
    "projects.rename": _projects_rename,
    "projects.search": _projects_search,
    "browse": _browse,
    "mkdir": _mkdir,
    "trust.add": _trust_add,
    "projects.check": _projects_check,
    "projects.trash": _projects_trash,
    "projects.move": _projects_move,
    "trash.list": _trash_list,
    "trash.restore": _trash_restore,
    "files.list": _files_list,
    "files.text": _files_text,
    "library": _library,
    "sdk.status": _sdk_status,
    "sdk.install": _sdk_install,
    "sdk.cli_update": _sdk_cli_update,
    "sdk.restart": _sdk_restart,
}


async def dispatch(m: SessionManager, config: NodeConfig, ctx: NodeCtx,
                   method: str, params: dict) -> dict:
    handler = METHODS.get(method)
    if handler is None:
        raise RpcError("unknown_method", f"unknown method: {method}")
    if not isinstance(params, dict):
        raise RpcError("bad_request", "params must be an object")
    return await handler(m, config, params, ctx)
