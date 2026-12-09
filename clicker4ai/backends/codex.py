"""Codex backend: one app-server per node, JSON-RPC over stdio.

Codex's app-server is the same harness its IDE extension uses: a thread has
a stable id, a turn streams item notifications, and tool approvals arrive as
server requests. That maps onto the runner model better than `codex exec`
(which has no interactive approvals or thread API).

True View is intentionally not wired yet: app-server currently runs on stdio
here, so a TUI cannot attach to the same server. The app hides the button
through state.defaults.backend_capabilities.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..config import CODEX_BIN, CODEX_MIN_VERSION, write_private
from ..events import clip, clip_input, tool_summary
from ..history import image_id
from ..sessions import (
    BUSY_STATES,
    EDIT_TOOLS,
    EFFORT_LEVELS,
    REMOTE_MODES,
    REWIND_MAX,
    SessionRunner,
    now_ms,
    valid_model,
)
from ..transcript import short_path

log = logging.getLogger("clicker4ai.codex")

# Codex model ids are provider-specific labels (the local router exposes names
# such as "Sonnet"), so unlike opencode they need no slash and may contain a
# provider prefix.
CODEX_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,159}")
CODEX_MODELS_MAX = 100
CODEX_DEFAULT_MODEL = "default"

_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_available_cache: tuple[str, bool] | None = None


def _binary() -> str | None:
    """The codex executable, if this node can run the backend at all."""
    return shutil.which(CODEX_BIN)


def _version_tuple(text: str) -> tuple[int, int, int] | None:
    m = _VERSION_RE.search(text or "")
    return tuple(int(x) for x in m.groups()) if m else None


def available() -> bool:
    """Whether the installed codex is new enough for the protocol we use."""
    global _available_cache
    exe = _binary()
    if not exe:
        return False
    if _available_cache is not None and _available_cache[0] == exe:
        return _available_cache[1]
    try:
        out = subprocess.run([exe, "--version"], capture_output=True,
                             text=True, timeout=8).stdout
        got = _version_tuple(out)
        want = _version_tuple(CODEX_MIN_VERSION)
        ok = bool(got and want and got >= want)
    except (OSError, subprocess.SubprocessError):
        ok = False
    _available_cache = (exe, ok)
    return ok


def valid_codex_model(model: Any) -> bool:
    return isinstance(model, str) and CODEX_MODEL_RE.fullmatch(model) is not None


def policy_for_mode(mode: str) -> tuple[str, str]:
    """clicker mode -> (approvalPolicy, sandbox)."""
    if mode == "auto" or mode == "bypassPermissions":
        return "never", "danger-full-access"
    if mode == "plan":
        return "never", "read-only"
    if mode == "acceptEdits":
        return "on-request", "workspace-write"
    return "untrusted", "workspace-write"


def sandbox_policy(mode: str) -> dict:
    sandbox = policy_for_mode(mode)[1]
    return {
        "read-only": {"type": "readOnly"},
        "danger-full-access": {"type": "dangerFullAccess"},
    }.get(sandbox, {"type": "workspaceWrite"})


def thread_options(mode: str, model: str = "default") -> dict:
    """Options for thread/start, resume and fork. Effort is not part of these
    params (only settings/update and turn/start take it), so the runner applies
    it once the thread exists."""
    approval, sandbox = policy_for_mode(mode)
    out: dict[str, Any] = {
        "approvalPolicy": approval,
        "approvalsReviewer": "user",
        "sandbox": sandbox,
    }
    if model and model != "default":
        out["model"] = model
    return out


def settings_options(mode: str, model: str = "default",
                     effort: str = "") -> dict:
    approval, _ = policy_for_mode(mode)
    return {
        "approvalPolicy": approval,
        "approvalsReviewer": "user",
        "sandboxPolicy": sandbox_policy(mode),
        "model": None if model in ("", "default") else model,
        "effort": effort or None,
    }


class CodexClient:
    """One JSON-RPC connection to `codex app-server`, shared by runners."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self.closed = False
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._listeners: dict[str, Callable[[str, dict], None]] = {}
        self._request_handlers: dict[str, Callable[[str, dict], Awaitable[Any]]] = {}
        self._write_lock = asyncio.Lock()
        self._reader: asyncio.Task | None = None
        self._stderr: asyncio.Task | None = None
        self._tail: list[str] = []
        self.on_close: Callable[["CodexClient"], None] | None = None

    @property
    def alive(self) -> bool:
        return (not self.closed and self.proc.returncode is None)

    async def start(self) -> None:
        self._reader = asyncio.create_task(self._read_loop())
        self._stderr = asyncio.create_task(self._stderr_loop())
        try:
            await self.request("initialize", {
                "clientInfo": {"name": "clicker4ai", "title": "Clicker4AI",
                               "version": "1.0"},
                "capabilities": {"experimentalApi": True},
            }, timeout=20)
            await self.notify("initialized", {})
        except Exception:
            await self.close()
            raise

    def subscribe(self, thread_id: str,
                  callback: Callable[[str, dict], None]) -> None:
        self._listeners[thread_id] = callback

    def unsubscribe(self, thread_id: str) -> None:
        self._listeners.pop(thread_id, None)
        self._request_handlers.pop(thread_id, None)

    def set_request_handler(self, thread_id: str,
                            handler: Callable[[str, dict], Awaitable[Any]]) -> None:
        self._request_handlers[thread_id] = handler

    async def request(self, method: str, params: dict | None = None,
                      timeout: float = 30) -> Any:
        if self.closed:
            raise RuntimeError("codex app-server connection is closed")
        loop = asyncio.get_running_loop()
        self._next_id += 1
        rid = self._next_id
        fut: asyncio.Future = loop.create_future()
        self._pending[rid] = fut
        try:
            await self._write({"id": rid, "method": method,
                               **({"params": params} if params is not None else {})})
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise RuntimeError(f"codex app-server did not answer {method} "
                               f"in {timeout:.0f}s") from None
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: dict | None = None) -> None:
        await self._write({"method": method,
                           **({"params": params} if params is not None else {})})

    async def _write(self, msg: dict) -> None:
        assert self.proc.stdin is not None
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode()
        async with self._write_lock:
            self.proc.stdin.write(data)
            await self.proc.stdin.drain()

    async def _read_loop(self) -> None:
        assert self.proc.stdout is not None
        try:
            while True:
                line = await self.proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    log.debug("codex app-server: unreadable line %r", line[:200])
                    continue
                if "id" in msg and "method" in msg:
                    asyncio.create_task(self._serve_request(msg))
                elif "id" in msg:
                    fut = self._pending.get(msg["id"])
                    if fut is not None and not fut.done():
                        if "error" in msg:
                            err = msg.get("error") or {}
                            fut.set_exception(RuntimeError(
                                err.get("message") or str(err)))
                        else:
                            fut.set_result(msg.get("result"))
                elif "method" in msg:
                    self._notify(msg["method"], msg.get("params") or {})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if not self.closed:
                log.warning("codex app-server read loop: %s", e)
        finally:
            await self._mark_closed()

    async def _serve_request(self, msg: dict) -> None:
        rid = msg["id"]
        method = msg.get("method") or ""
        params = msg.get("params") or {}
        thread_id = params.get("threadId") or ""
        handler = self._request_handlers.get(thread_id)
        result: Any = None
        error: dict | None = None
        try:
            if handler is not None:
                result = await handler(method, params)
            else:
                result = _default_request_result(method, params)
        except Exception as e:
            log.warning("codex request %s failed: %s", method, e)
            error = {"code": -32603, "message": str(e)}
        with contextlib.suppress(Exception):
            await self._write({"id": rid, **({"error": error} if error else
                                               {"result": result})})

    def _notify(self, method: str, params: dict) -> None:
        thread_id = params.get("threadId") or ""
        cb = self._listeners.get(thread_id)
        if cb is None:
            if method in ("configWarning", "deprecationNotice", "warning"):
                text = (params.get("summary") or params.get("message")
                        or params.get("text") or "")
                if text:
                    log.warning("codex: %s", text)
            return
        try:
            cb(method, params)
        except Exception:
            log.exception("codex notification %s failed", method)

    async def _stderr_loop(self) -> None:
        assert self.proc.stderr is not None
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                return
            text = line.decode("utf-8", errors="replace").rstrip()
            self._tail.append(text)
            del self._tail[:-80]
            log.debug("codex app-server: %s", text)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._reader is not None:
            self._reader.cancel()
        if self._stderr is not None:
            self._stderr.cancel()
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RuntimeError("codex app-server closed"))
        self._pending.clear()
        self._listeners.clear()
        self._request_handlers.clear()

    async def _mark_closed(self) -> None:
        if self.closed:
            return
        self.closed = True
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RuntimeError("codex app-server exited"))
        self._pending.clear()
        if self.on_close is not None:
            with contextlib.suppress(Exception):
                self.on_close(self)


def _default_request_result(method: str, params: dict) -> Any:
    if method in ("item/commandExecution/requestApproval",
                  "item/fileChange/requestApproval"):
        return {"decision": "decline"}
    if method == "item/permissions/requestApproval":
        return {"permissions": {}, "scope": "turn"}
    if method == "item/tool/requestUserInput":
        return {"answers": {}}
    if method == "mcpServer/elicitation/request":
        return {"action": "decline"}
    if method == "item/tool/call":
        return {"contentItems": [], "success": False}
    return {}


class CodexServer:
    """The node-wide `codex app-server`. Started on the first Codex session."""

    _instance: "CodexServer | None" = None

    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None
        self.client: CodexClient | None = None
        self._lock = asyncio.Lock()

    @classmethod
    def get(cls) -> "CodexServer":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    async def ensure(self) -> CodexClient:
        async with self._lock:
            if (self.proc is not None and self.proc.returncode is None
                    and self.client is not None and self.client.alive):
                return self.client
            await self._discard_locked()
            exe = _binary()
            if not exe or not available():
                raise RuntimeError(
                    f"codex >= {CODEX_MIN_VERSION} not found on PATH")
            self.proc = await asyncio.create_subprocess_exec(
                exe, "app-server", "--listen", "stdio://",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                limit=16 * 1024 * 1024,
            )
            client = CodexClient(self.proc)
            client.on_close = self._closed
            try:
                await client.start()
            except Exception:
                await self._discard_locked()
                raise
            self.client = client
            return client

    async def _discard_locked(self) -> None:
        """Close a dead/stale connection and its process (lock already held)."""
        client, self.client = self.client, None
        proc, self.proc = self.proc, None
        if client is not None:
            with contextlib.suppress(Exception):
                await client.close()
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()

    def _closed(self, client: CodexClient) -> None:
        if self.client is client:
            self.client = None

    async def stop(self) -> None:
        async with self._lock:
            await self._discard_locked()


async def _with_client(fn):
    client = await CodexServer.get().ensure()
    return await fn(client)


def _models_from_data(data: Any) -> list[dict]:
    out = []
    for m in data if isinstance(data, list) else []:
        if not isinstance(m, dict) or m.get("hidden"):
            continue
        value = m.get("id") or m.get("value") or m.get("model")
        if not valid_codex_model(value):
            continue
        name = m.get("displayName") or m.get("name") or m.get("model") or value
        out.append({"value": value, "name": str(name)[:80], "auto": False})
    return out


async def available_models() -> list[dict]:
    try:
        data = await _with_client(lambda c: c.request("model/list", {"limit": 100}))
    except Exception as e:
        log.debug("codex model/list: %s", e)
        return []
    return _models_from_data((data or {}).get("data"))


# ---------- past sessions / projects (node_rpc) ----------

ALL_SESSIONS_PAGE = 200
ALL_SESSIONS_MAX = 50 * ALL_SESSIONS_PAGE


async def _thread_page(client: CodexClient, *, cwd: str | None = None,
                       limit: int = 200, cursor: str | None = None,
                       archived: bool | None = None) -> dict:
    params: dict[str, Any] = {"limit": limit}
    if cwd:
        params["cwd"] = cwd
    if cursor:
        params["cursor"] = cursor
    if archived is not None:
        params["archived"] = archived
    return await client.request("thread/list", params, timeout=20)


async def all_sessions() -> list[dict]:
    """Every thread, archived included: a folder move must not miss history."""
    out: list[dict] = []
    for archived in (False, True):
        cursor = None
        while len(out) < ALL_SESSIONS_MAX:
            page = await _with_client(
                lambda c, cursor=cursor, archived=archived: _thread_page(
                    c, limit=ALL_SESSIONS_PAGE, cursor=cursor, archived=archived))
            rows = page.get("data") or []
            out.extend(rows)
            cursor = page.get("nextCursor")
            if not rows or not cursor:
                break
    return out


def _under(path: str, root: Path) -> bool:
    try:
        here = Path(path)
        want = Path(os.path.realpath(root))
        return here.is_relative_to(root) or Path(os.path.realpath(here)).is_relative_to(want)
    except (OSError, ValueError):
        return False


async def has_sessions_under(path: str) -> bool:
    root = Path(path)
    try:
        infos = await all_sessions()
    except Exception as e:
        log.warning("codex session check for %s: %s", path, e)
        raise
    return any(not i.get("parentThreadId") and not i.get("ephemeral")
               and _under(i.get("cwd") or "", root) for i in infos)


def _thread_summary(info: dict) -> str:
    name = (info.get("name") or "").strip()
    if name:
        return name
    preview = " ".join((info.get("preview") or "").split())
    return preview[:80] or "(untitled)"


def _past_item(info: dict) -> dict:
    cwd = info.get("cwd") or ""
    updated = info.get("updatedAt") or info.get("recencyAt") or 0
    created = info.get("createdAt") or 0
    return {
        "session_id": info.get("id") or "",
        "summary": _thread_summary(info),
        "first_prompt": info.get("preview") or "",
        "last_modified_ms": int(updated) * 1000 if updated < 10**11 else int(updated),
        "created_at_ms": int(created) * 1000 if created < 10**11 else int(created),
        "git_branch": None,
        "cwd": cwd,
        "cwd_short": short_path(cwd) if cwd else "",
        "context_tokens": 0,
        "model": "",
        "backend": "codex",
    }


async def skills_for(cwd: str) -> list[dict]:
    """The enabled skills Codex offers in `cwd`: [{name, description, path}].
    Empty when codex cannot be asked."""
    try:
        data = await _with_client(lambda c: c.request(
            "skills/list", {"cwds": [cwd]}, timeout=20))
    except Exception as e:
        log.debug("codex skills/list: %s", e)
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for entry in (data or {}).get("data") or []:
        for s in entry.get("skills") or []:
            name, path = s.get("name"), s.get("path")
            if not name or not path or s.get("enabled") is False or name in seen:
                continue
            seen.add(name)
            out.append({"name": name, "path": path,
                        "description": s.get("shortDescription")
                        or s.get("description") or ""})
    return out


async def title_rows(cwd: str | None = None) -> list[dict]:
    """Past-session rows of every live thread (of project `cwd` only, when
    given), for the name search (search.title_hits). Archived threads are
    left out, as in the project's past list. Empty when codex cannot be
    asked."""
    rows: list[dict] = []
    try:
        cursor = None
        while len(rows) < ALL_SESSIONS_MAX:
            page = await _with_client(
                lambda c, cursor=cursor: _thread_page(
                    c, limit=ALL_SESSIONS_PAGE, cursor=cursor, archived=False))
            got = page.get("data") or []
            rows.extend(got)
            cursor = page.get("nextCursor")
            if not got or not cursor:
                break
    except Exception as e:
        log.warning("codex session titles: %s", e)
        return []
    want = os.path.realpath(cwd) if cwd else None
    return [_past_item(i) for i in rows
            if not i.get("parentThreadId") and not i.get("ephemeral")
            and (want is None
                 or os.path.realpath(i.get("cwd") or "") == want)]


async def recent_projects(limit: int = 40) -> list[dict]:
    try:
        page = await _with_client(
            lambda c: _thread_page(c, limit=200, archived=False))
    except Exception as e:
        log.warning("codex recent projects: %s", e)
        return []
    counts: dict[str, int] = {}
    activity: dict[str, int] = {}
    for info in page.get("data") or []:
        if info.get("parentThreadId") or info.get("ephemeral"):
            continue
        cwd = info.get("cwd") or ""
        if not cwd:
            continue
        counts[cwd] = counts.get(cwd, 0) + 1
        ts = info.get("updatedAt") or info.get("recencyAt") or 0
        ts = int(ts) * 1000 if ts < 10**11 else int(ts)
        if ts > activity.get(cwd, 0):
            activity[cwd] = ts
    items = []
    for path, ts in activity.items():
        p = Path(path)
        items.append({"path": path, "name": p.name or path,
                      "parent": str(p.parent), "exists": p.is_dir(),
                      "last_active_ms": ts,
                      "session_count": counts.get(path, 0)})
    items.sort(key=lambda x: x["last_active_ms"], reverse=True)
    return items[:limit]


async def _read_thread(thread_id: str, *, turns: bool = False) -> dict | None:
    try:
        data = await _with_client(lambda c: c.request(
            "thread/read", {"threadId": thread_id, "includeTurns": turns},
            timeout=20))
    except Exception:
        return None
    return (data or {}).get("thread")


async def past_sessions(cwd: str, limit: int = 25, offset: int = 0,
                        pinned: list[str] | None = None) -> tuple[list[dict], bool]:
    try:
        page = await _with_client(
            lambda c: _thread_page(c, cwd=cwd, limit=limit + 1,
                                   archived=False))
    except Exception as e:
        log.warning("codex past sessions: %s", e)
        return [], False
    infos = [i for i in page.get("data") or []
             if not i.get("parentThreadId") and not i.get("ephemeral")
             and os.path.realpath(i.get("cwd") or "") == os.path.realpath(cwd)]
    more = bool(page.get("nextCursor")) or len(infos) > limit
    infos = infos[:limit]
    seen = {i.get("id") for i in infos}
    for sid in pinned or []:
        if sid in seen:
            continue
        info = await _read_thread(sid)
        if info and os.path.realpath(info.get("cwd") or "") == os.path.realpath(cwd):
            infos.append(info)
            seen.add(sid)
    return [_past_item(i) for i in infos], more


def _item_text(item: dict) -> str:
    if item.get("type") == "agentMessage":
        return item.get("text") or ""
    return ""


def _user_text(item: dict) -> str:
    parts = []
    for block in item.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text") or "")
    return "\n".join(p for p in parts if p)


async def session_preview(session_id: str, cwd: str, tail: int = 12) -> list[dict]:
    thread = await _read_thread(session_id, turns=True)
    if not thread or os.path.realpath(thread.get("cwd") or "") != os.path.realpath(cwd):
        return []
    out: list[dict] = []
    for turn in thread.get("turns") or []:
        for item in turn.get("items") or []:
            if item.get("type") == "userMessage":
                text = _user_text(item).strip()
                if text:
                    out.append({"role": "user", "text": text[:600]})
            elif item.get("type") == "agentMessage":
                text = _item_text(item).strip()
                if text:
                    out.append({"role": "assistant", "text": text[:600]})
    return out[-tail:]


async def session_cwd(session_id: str, cwd: str) -> str | None:
    thread = await _read_thread(session_id)
    if not thread:
        return None
    found = thread.get("cwd") or ""
    if found and os.path.realpath(found) != os.path.realpath(cwd):
        return None
    return found or cwd


async def rename_session(session_id: str, title: str, cwd: str) -> None:
    thread = await _read_thread(session_id)
    if not thread:
        raise ValueError("no such Codex thread")
    if os.path.realpath(thread.get("cwd") or "") != os.path.realpath(cwd):
        raise ValueError("Codex thread belongs to another project")
    await _with_client(lambda c: c.request(
        "thread/name/set", {"threadId": session_id, "name": title}, timeout=20))


def _history_events(thread: dict) -> list[dict]:
    """Convert thread turns/items into clicker4ai's event vocabulary."""
    evs: list[dict] = []
    for turn in thread.get("turns") or []:
        for item in turn.get("items") or []:
            typ = item.get("type")
            if typ == "userMessage":
                text = _user_text(item)
                if text:
                    evs.append({"kind": "user_text", "text": clip(text)})
            elif typ == "agentMessage":
                text = _item_text(item)
                if text:
                    evs.append({"kind": "text", "text": clip(text)})
            elif typ == "reasoning":
                text = "\n".join((item.get("summary") or []) + (item.get("content") or []))
                if text:
                    evs.append({"kind": "thinking", "text": clip(text)})
            elif typ in ("commandExecution", "fileChange", "mcpToolCall",
                         "webSearch", "imageView", "dynamicToolCall"):
                # a past tool is drawn as the same start + result pair as a
                # live one, or its result would have no card to land in
                evs.extend(_item_events(item, False))
                evs.extend(_item_events(item, True))
            elif typ == "plan":
                evs.extend(_item_events(item, True))
            elif typ == "contextCompaction":
                evs.append({"kind": "compact"})
        status = turn.get("status")
        if status == "failed":
            err = ((turn.get("error") or {}).get("message")) or "Turn failed"
            evs.append({"kind": "notice", "level": "error", "text": clip(err)})
    return evs


# ---------- runner ----------

# The "/" commands this backend can run. Codex's terminal has more, but they
# are the terminal's own: app-server has a method for /review only (and for
# /compact, which the app itself answers). Anything else typed with a "/" is
# refused by the node instead of being sent to the model as plain text.
SLASH_COMMANDS: tuple[dict, ...] = (
    {"name": "review", "argument_hint": "[focus]",
     "description": "Review the uncommitted changes, or what you name"},
)


def slash_name(text: str) -> str | None:
    """The command a message starts with ("/review x" -> "review"), or None
    when it is not a "/" command. A path ("/tmp/x is broken") is not one:
    the name must be followed by a space or the end of the message. The
    caller checks the name against SLASH_COMMANDS."""
    m = re.match(r"/([A-Za-z][\w-]*)(?:\s|$)", text or "")
    return m.group(1).lower() if m else None


def is_slash_command(name: str) -> bool:
    return any(c["name"] == name for c in SLASH_COMMANDS)


_SKILL_RE = re.compile(r"(?<![\w$])\$([A-Za-z][\w:-]*)")


def skill_inputs(text: str, skills: list[dict]) -> list[dict]:
    """`turn/start` input items for the skills a message names with
    `$name`: one per skill, in order of first mention. A `$word` that is not
    an enabled skill is just text (shell variables are common in prompts)."""
    by_name = {s["name"]: s for s in skills or [] if s.get("name") and s.get("path")}
    out: list[dict] = []
    seen: set[str] = set()
    for name in _SKILL_RE.findall(text or ""):
        s = by_name.get(name)
        if s and name not in seen:
            seen.add(name)
            out.append({"type": "skill", "name": name, "path": s["path"]})
    return out


class CodexRunner(SessionRunner):
    def __init__(self, manager, sid: str, cwd: str, title: str = "",
                 model: str = "default", permission_mode: str = "default",
                 backend: str = "codex"):
        super().__init__(manager, sid, cwd, title=title, model=model,
                         permission_mode=permission_mode, backend=backend)
        self.client = None       # type: ignore[assignment]
        self._turn_id: str | None = None
        self._turn_started = 0.0
        self._last_usage: dict | None = None
        self._settings = ("", "", "")
        self._server_futures: dict[str, asyncio.Future] = {}
        self._question_ids: dict[str, dict[str, str]] = {}
        self._items: dict[str, dict] = {}
        self._compact_emitted = 0.0
        self._auto_compact = False
        super().cancel_watcher()

    # the Claude transcript watcher must never run for a Codex thread
    def ensure_watcher(self) -> None:  # noqa: D401
        return

    def cancel_watcher(self) -> None:
        return

    def unborn(self) -> bool:
        return False

    @property
    def thread_id(self) -> str | None:
        return self.claude_ids[-1] if self.claude_ids else None

    def _client(self) -> CodexClient:
        if self.client is None:
            raise RuntimeError("Codex session is not started")
        return self.client  # type: ignore[return-value]

    def _register(self, client: CodexClient) -> None:
        tid = self.thread_id
        if not tid:
            return
        client.subscribe(tid, self._on_notification)
        client.set_request_handler(tid, self._on_request)

    def _unregister(self, client: CodexClient | None = None) -> None:
        tid = self.thread_id
        client = client or self.client
        if client is not None and tid:
            client.unsubscribe(tid)

    async def start(self, resume: str | None = None, fork: bool = False,
                    announce: bool = True) -> None:
        async with self._starting_lock:
            if self.client is not None and not self.client.alive:
                self.client = None
            if self.client is not None or self.deleted:
                return
            epoch = self._start_epoch
            await self.manager.make_room(self)
            if epoch != self._start_epoch or self.deleted:
                return
            self._connecting = True
            try:
                self.ensure_events_loaded()
                self._closing = False
                self.set_status("starting", "Starting Codex…")
                t0 = time.monotonic()
                client = await CodexServer.get().ensure()
                source = resume or (self.claude_ids[-1] if self.claude_ids else None)
                opts = thread_options(self.mode, self.model)
                forked = bool(source and (fork or self.fork_pending))
                try:
                    if source:
                        if forked:
                            data = await client.request("thread/fork", {
                                "threadId": source, "cwd": self.cwd, **opts,
                            }, timeout=45)
                        else:
                            data = await client.request("thread/resume", {
                                "threadId": source, "cwd": self.cwd, **opts,
                            }, timeout=45)
                    else:
                        data = await client.request("thread/start", {
                            "cwd": self.cwd,
                            "ephemeral": bool(self.incognito),
                            **opts,
                        }, timeout=45)
                except Exception as e:
                    log.warning("%s codex start failed: %s", self.sid, e)
                    self.set_status("error", "Failed to start")
                    self.notice(f"Failed to start Codex session: {e}", "error")
                    raise
                thread = data.get("thread") or {}
                tid = thread.get("id")
                if not tid:
                    raise RuntimeError("codex did not return a thread id")
                if epoch != self._start_epoch or self.deleted:
                    with contextlib.suppress(Exception):
                        await client.request("thread/unsubscribe",
                                             {"threadId": tid}, timeout=10)
                    return
                if forked:
                    # a fork is a new conversation: the old id must not be
                    # resumed again by a later start
                    if self.claude_ids:
                        self.claude_ids[-1] = tid
                    else:
                        self.claude_ids.append(tid)
                    self.fork_pending = False
                elif not self.claude_ids or self.claude_ids[-1] != tid:
                    self.claude_ids.append(tid)
                self.client = client      # type: ignore[assignment]
                # resume/fork do not take effort, and a new thread has none
                # yet: the first send applies model, effort and mode together.
                self._settings = ("", "", "")
                self._register(client)
                meta = {"model": data.get("model") or thread.get("model")}
                if meta["model"]:
                    self.meta.update(meta)
                if self.title_sync or (self.title and not thread.get("name")):
                    asyncio.create_task(self._push_title())
                log.info("%s started codex thread %s in %.1f s", self.sid, tid,
                         time.monotonic() - t0)
            finally:
                self._connecting = False
            self.set_status("idle", "Ready")
            if resume and announce:
                self.notice("Resumed Codex session" + (" (forked)" if fork else ""))
            asyncio.create_task(self._post_connect())

    async def _post_connect(self) -> None:
        with contextlib.suppress(Exception):
            models = await available_models()
            if models:
                self.manager.note_models(models, "codex")
        await self._load_commands()

    async def _load_commands(self) -> None:
        """What the chat's "/" palette lists for this session: Codex's own
        commands (SLASH_COMMANDS) and its enabled skills, which are used as
        `$name` (a `kind: "skill"` entry; the palette groups them apart)."""
        skills = await skills_for(self.cwd)
        cmds = [{"name": c["name"], "description": c["description"],
                 "argument_hint": c["argument_hint"]} for c in SLASH_COMMANDS]
        cmds += [{"name": s["name"], "description": s.get("description") or "",
                  "argument_hint": "", "kind": "skill"} for s in skills]
        self.meta["skills"] = skills
        self.meta["commands"] = cmds
        self.emit({"kind": "commands", "commands": cmds})

    async def ensure_started(self) -> None:
        if self.client is not None and not self.client.alive:
            self.client = None
        if self.client is not None:
            return
        resume = self.thread_id
        await self.start(resume=resume, fork=self.fork_pending, announce=False)

    async def _apply_settings(self) -> None:
        client = self._client()
        tid = self.thread_id
        if not tid:
            return
        want = (self.model, self.effort, self.mode)
        if want == self._settings:
            return
        try:
            await client.request("thread/settings/update", {
                "threadId": tid,
                **settings_options(self.mode, self.model, self.effort),
            }, timeout=20)
        except Exception as e:
            # do not pretend the switch worked: say so. _settings keeps the
            # last applied values, so the next message tries again.
            self.notice(f"Codex did not accept the new settings ({e}); "
                        "it may still be running the previous model", "error")
            self.manager.schedule_sessions_update()
            raise
        self._settings = want
        self._show_model(self.model)

    async def send(self, text: str, images: list[dict] | None = None) -> None:
        text = (text or "").rstrip()
        images = images or []
        if not text and not images:
            return
        self.last_active = now_ms()
        if not self.title:
            self.title = _plain_prompt(text).splitlines()[0][:64] if text else "Image"
        self.asks = False
        ev = {"kind": "user_text", "text": text}
        if images:
            ev["images"] = [image_id(b["source"]["data"]) for b in images]
        self.emit(ev)
        self.save_meta()
        await self.ensure_started()
        await self._apply_settings()
        client = self._client()
        tid = self.thread_id
        assert tid
        # `$name` of an enabled skill goes in as a skill item ahead of the
        # text, which is sent whole (the terminal keeps the `$name` too)
        payload: list[dict] = skill_inputs(text, self.meta.get("skills") or [])
        for b in images:
            src = b.get("source") or {}
            payload.append({"type": "image", "url":
                            f"data:{src.get('media_type') or 'image/png'};base64,"
                            f"{src.get('data') or ''}"})
        if text:
            # the first message after a handoff carries the earlier
            # conversation; the chat log keeps only what was typed
            payload.append({"type": "text", "text": self.take_handoff(text)})
        self.set_status("working", "Sending…")
        try:
            if slash_name(text) == "review":
                # /review [focus]: app-server's review/start, in this thread.
                # Its result arrives as a normal agent message.
                focus = text.partition(" ")[2].strip()
                target = ({"type": "custom", "instructions": focus} if focus
                          else {"type": "uncommittedChanges"})
                data = await client.request("review/start", {
                    "threadId": tid, "target": target, "delivery": "inline",
                }, timeout=30)
            else:
                data = await client.request("turn/start", {
                    "threadId": tid, "input": payload,
                }, timeout=30)
        except Exception as e:
            self.set_status("idle", "Could not send")
            self.notice(f"Codex could not start the turn: {e}", "error")
            raise
        turn = (data or {}).get("turn") or {}
        self._turn_id = turn.get("id")
        self._turn_started = time.monotonic()
        self.set_status("working", "Working…")

    async def _on_request(self, method: str, params: dict) -> Any:
        """A server request: approval, permissions, or a question."""
        rid = f"codex-{uuid.uuid4().hex[:12]}"
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        self._server_futures[rid] = fut
        try:
            if method == "item/commandExecution/requestApproval":
                cmd = params.get("command") or ""
                inp = {"command": cmd, "cwd": params.get("cwd") or self.cwd}
                ev = {
                    "kind": "permission", "request_id": rid,
                    "tool": "Bash", "input": inp,
                    "summary": tool_summary("Bash", inp),
                    "reason": params.get("reason") or "",
                    # "Always allow" would need a Codex execpolicy amendment;
                    # until then only the one-off Allow is offered.
                    "suggestions": [],
                }
            elif method == "item/fileChange/requestApproval":
                # the request itself carries no paths; the started item does
                item = self._items.get(params.get("itemId") or "") or {}
                changes = item.get("changes") or []
                paths = [c.get("path") for c in changes if isinstance(c, dict)]
                first = next((p for p in paths if p), "")
                inp = {"file_path": first or params.get("grantRoot") or "",
                       "reason": params.get("reason") or "",
                       "diff": "\n".join(c.get("diff") or "" for c in changes
                                         if isinstance(c, dict))}
                ev = {"kind": "permission", "request_id": rid,
                      "tool": "Edit", "input": clip_input(inp),
                      "summary": Path(first).name if first else "file changes",
                      "reason": params.get("reason") or "",
                      "suggestions": []}
            elif method == "item/permissions/requestApproval":
                inp = {"permissions": params.get("permissions") or {},
                       "cwd": params.get("cwd") or self.cwd}
                ev = {"kind": "permission", "request_id": rid,
                      "tool": "Permissions", "input": inp,
                      "summary": params.get("reason") or "",
                      "reason": params.get("reason") or "",
                      "suggestions": []}
            elif method == "item/tool/requestUserInput":
                questions, ids = _questions(params.get("questions") or [])
                self._question_ids[rid] = ids
                ev = {"kind": "question", "request_id": rid,
                      "questions": questions}
            elif method == "mcpServer/elicitation/request":
                # a form whose fields come from the server's own JSON schema;
                # this UI cannot render it yet, so decline instead of granting
                # something the agent did not ask for.
                self.notice("Codex MCP elicitation is not supported yet; "
                            "the request was declined", "warn")
                return {"action": "decline"}
            else:
                log.info("codex server request %s ignored", method)
                return _default_request_result(method, params)
            self.pending_info[rid] = {"method": method, "params": params}
            self.emit(ev)
            self.set_status("awaiting", "Needs your approval")
            self.manager.schedule_sessions_update()
            resp = await fut
        finally:
            self.pending.pop(rid, None)
            self.pending_info.pop(rid, None)
            self._server_futures.pop(rid, None)
        self._emit_resolved(rid, resp.get("behavior", "deny"),
                            resp.get("message", ""))
        if self.client is not None:
            self.set_status("working", "Continuing…")
        if method in ("item/commandExecution/requestApproval",
                      "item/fileChange/requestApproval"):
            if resp.get("behavior") != "allow":
                return {"decision": "cancel" if resp.get("interrupt") else "decline"}
            if resp.get("apply_suggestions"):
                return {"decision": "acceptForSession"}
            return {"decision": "accept"}
        if method == "item/permissions/requestApproval":
            if resp.get("behavior") != "allow":
                return {"permissions": {}, "scope": "turn"}
            return {"permissions": params.get("permissions") or {}, "scope": "turn"}
        if method == "item/tool/requestUserInput":
            ids = self._question_ids.pop(rid, {})
            answers = resp.get("answers") or {}
            if resp.get("behavior") != "allow":
                return {"answers": {}}
            return {"answers": {
                ids[text]: {"answers": [str(value)]}
                for text, value in answers.items() if text in ids
            }}
        return _default_request_result(method, params)

    def _on_notification(self, method: str, params: dict) -> None:
        try:
            if method == "turn/started":
                self._turn_id = (params.get("turn") or {}).get("id") or self._turn_id
                self.set_status("working", "Working…")
            elif method == "item/started":
                self._item_started(params.get("item") or {})
            elif method == "item/completed":
                self._item_completed(params.get("item") or {})
            elif method == "item/agentMessage/delta":
                self.emit({"kind": "delta", "text": params.get("delta") or "",
                           "transient": True})
                self.set_status("working", "Writing…")
            elif method in ("item/reasoning/textDelta",
                            "item/reasoning/summaryTextDelta"):
                self.emit({"kind": "thinking_delta",
                           "text": params.get("delta") or "", "transient": True})
            elif method == "item/reasoning/summaryPartAdded":
                self.emit({"kind": "block_stop", "transient": True})
            elif method == "thread/tokenUsage/updated":
                self._record_usage(params.get("tokenUsage") or {})
            elif method == "thread/name/updated":
                name = params.get("threadName")
                if isinstance(name, str) and name.strip():
                    self.title = name.strip()[:64]
                    self.title_sync = False
                    self.save_meta()
                    self.manager.schedule_sessions_update()
            elif method == "turn/completed":
                self._turn_completed(params.get("turn") or {})
            elif method == "thread/compacted":
                self._compact_done()
            elif method == "error":
                err = (params.get("error") or {}).get("message") or "Codex error"
                self.notice(str(err), "error")
            elif method == "warning":
                text = params.get("message")
                if text:
                    self.notice(str(text), "warn")
            elif method == "thread/status/changed":
                status = (params.get("status") or {}).get("type")
                if status == "idle" and not self._turn_id and self.state == "working":
                    self.set_status("idle", "Ready")
        except Exception:
            log.exception("%s codex notification %s failed", self.sid, method)

    def _item_started(self, item: dict) -> None:
        typ = item.get("type")
        if item.get("id"):
            self._items[item["id"]] = item
        if typ in ("agentMessage", "reasoning", "userMessage",
                   "contextCompaction", "plan"):
            return
        for ev in _item_events(item, False):
            self.emit(ev)

    def _item_completed(self, item: dict) -> None:
        typ = item.get("type")
        if item.get("id"):
            self._items[item["id"]] = item
        if typ == "reasoning":
            text = "\n".join((item.get("summary") or []) + (item.get("content") or []))
            if text:
                self.emit({"kind": "thinking", "text": clip(text)})
            return
        if typ == "agentMessage":
            text = item.get("text") or ""
            if text:
                self.emit({"kind": "text", "text": clip(text)})
            return
        if typ == "userMessage":
            return
        if typ == "contextCompaction":
            self._compact_done()
            return
        for ev in _item_events(item, True):
            self.emit(ev)
        if typ == "commandExecution":
            self.set_status("working", "Working…")

    def _compact_done(self) -> None:
        now = time.monotonic()
        if now - self._compact_emitted < 2:   # thread/compacted + the item
            return
        self._compact_emitted = now
        if self.state == "compacting":
            self.set_status("idle", "Compacted")
        self.emit({"kind": "compact"})
        self.context = None
        asyncio.create_task(self.refresh_context())

    def _record_usage(self, usage: dict) -> None:
        self._last_usage = usage
        total = (usage.get("total") or {}).get("totalTokens")
        last = (usage.get("last") or {}).get("totalTokens")
        window = usage.get("modelContextWindow")
        tokens = last or total
        if tokens is None:
            return
        self.context = {
            "total_tokens": tokens,
            "max_tokens": window,
            "percentage": round(100 * tokens / window, 1) if window else None,
        }
        self.manager.broadcast_event(
            self.sid, {"kind": "context", **self.context, "seq": None})
        self.manager.schedule_sessions_update()

    def _turn_completed(self, turn: dict) -> None:
        status = turn.get("status") or "completed"
        failed = status == "failed"
        if status == "completed":
            self.asks = self._turn_asks()
        duration = turn.get("durationMs")
        if duration is None and self._turn_started:
            duration = int((time.monotonic() - self._turn_started) * 1000)
        self.last_active = now_ms()
        sub = {"completed": "success", "failed": "error",
               "interrupted": "interrupted"}.get(status, status)
        ev = {
            "kind": "result", "subtype": sub, "is_error": failed,
            "duration_ms": duration, "cost_usd": None,
            "usage": self._last_usage or {},
            "errors": ([((turn.get("error") or {}).get("message"))
                        or "Turn failed"] if failed else []),
        }
        self.emit(ev)
        if failed:
            self.set_status("idle", "Turn failed")
        else:
            self.set_status("idle", "Done" + (f" in {duration / 1000:.0f}s"
                                              if duration else ""))
        self._turn_id = None
        self.effort_live = self.effort or self.effort_live
        self.save_meta()
        self.manager.schedule_sessions_update()
        asyncio.create_task(self.refresh_context())

    async def interrupt(self) -> None:
        self._fail_pending("Interrupted by user")
        client, tid, turn = self.client, self.thread_id, self._turn_id
        if client is None or not tid:
            self.set_status("detached", "")
            return
        if turn:
            with contextlib.suppress(Exception):
                await client.request("turn/interrupt",
                                     {"threadId": tid, "turnId": turn}, timeout=15)
        self.notice("Interrupted")
        self.set_status("idle", "Interrupted")

    async def stop(self) -> None:
        self._fail_pending("Session stopped")
        self._start_epoch += 1
        self._connecting = False
        client, tid, turn = self.client, self.thread_id, self._turn_id
        self.client = None
        self._turn_id = None
        if client is not None and tid:
            if turn and self.state in BUSY_STATES:
                with contextlib.suppress(Exception):
                    await client.request("turn/interrupt",
                                         {"threadId": tid, "turnId": turn},
                                         timeout=10)
            client.unsubscribe(tid)
            with contextlib.suppress(Exception):
                await client.request("thread/unsubscribe", {"threadId": tid},
                                     timeout=10)
        self.set_status("detached", "Stopped — resumes on next message")
        self.save_meta()

    async def _teardown_client(self) -> None:
        await self.stop()

    async def detach_for_terminal(self) -> None:
        return

    async def terminal_argv(self, cid: str, new: bool) -> list[str]:
        raise RuntimeError("True View is not available for Codex yet")

    def id_for_terminal(self) -> tuple[str, bool]:
        raise RuntimeError("True View is not available for Codex yet")

    async def rename(self, title: str) -> None:
        self.title = title
        self.title_sync = True
        self.save_meta()
        await self._push_title()
        self.manager.schedule_sessions_update()

    async def _push_title(self) -> None:
        tid = self.thread_id
        if not tid or not self.title_sync or self.client is None:
            return
        try:
            await self._client().request(
                "thread/name/set", {"threadId": tid, "name": self.title}, timeout=15)
        except Exception:
            return
        self.title_sync = False
        self.save_meta()

    async def set_model(self, model: str) -> None:
        model = model or "default"
        if not valid_model(model, "codex"):
            raise ValueError(f"invalid model {model}")
        self.model = model
        self._show_model(model)
        self.save_meta()
        # Codex only hears of it with the next message (_apply_settings)
        self.notice(f"Model set to {self.model} (applies with your next message)")
        self.manager.schedule_sessions_update()

    def _show_model(self, model: str) -> None:
        """What the chat shows as the model: snapshot() prefers meta["model"],
        which the start wrote once from the thread, so a switch has to
        update it too. "default" has no name until the engine says one."""
        if model and model != "default":
            self.meta["model"] = model
        else:
            self.meta.pop("model", None)

    async def set_effort(self, level: str) -> None:
        level = level or ""
        if level and level not in EFFORT_LEVELS:
            raise ValueError(f"invalid effort level {level}")
        self.effort = level
        self.save_meta()
        self.notice(f"Effort set to {level or 'default'}")
        self.manager.schedule_sessions_update()

    async def set_mode(self, mode: str) -> None:
        if mode not in REMOTE_MODES:
            raise ValueError(f"permission mode {mode} is not available in remote control")
        self.mode = mode
        self.save_meta()
        self.notice(f"Permission mode: {mode}")
        self.manager.schedule_sessions_update()

    async def refresh_context(self) -> None:
        if self.context:
            self.manager.broadcast_event(
                self.sid, {"kind": "context", **self.context, "seq": None})
            self.manager.schedule_sessions_update()

    def resume_tokens(self) -> int | None:
        return (self.context or {}).get("total_tokens")

    def transcript_stats(self) -> dict:
        return {"context_tokens": (self.context or {}).get("total_tokens"),
                "model": self.meta.get("model"),
                "custom_title": self.title or None}

    def display_title(self, stats: dict | None = None) -> str:
        return self.title or "(new session)"

    async def backfill_history(self, thread_id: str) -> None:
        self.ensure_events_loaded()
        if any(ev.get("kind") == "resumed" for ev in self.events):
            return
        thread = await _read_thread(thread_id, turns=True)
        if thread is None:
            return
        evs = _history_events(thread)
        for ev in evs:
            self.emit(ev)
        self.emit({"kind": "resumed", "claude_session_id": thread_id,
                   "shown": len(evs), "total": len(evs)})
        if thread.get("name"):
            self.title = thread["name"]

    async def sent_text(self, ev: dict) -> str | None:
        return ev.get("text")

    async def sent_image(self, ev: dict | None, i: int,
                         wanted: str | None = None) -> tuple[str, bytes] | None:
        return None

    async def rewind(self, seq: int, has_terminal: bool, dry: bool = False) -> dict:
        self.ensure_events_loaded()
        if self.state in BUSY_STATES or self.pending:
            raise ValueError("Wait for the turn to finish, or stop it first")
        if has_terminal:
            raise ValueError("End True View first")
        idx = next((i for i, ev in enumerate(self.events)
                    if ev.get("seq") == seq and ev.get("kind") == "user_text"), None)
        if idx is None:
            raise ValueError("That message is no longer in the conversation")
        prompts = [ev for ev in self.events[idx:] if ev.get("kind") == "user_text"]
        if len(prompts) > REWIND_MAX:
            raise ValueError(f"Only the last {REWIND_MAX} prompts can be edited here")
        tid = self.thread_id
        if not tid:
            raise ValueError("No conversation to rewind yet")
        text = self.events[idx].get("text") or ""
        want = clip(text.strip())
        same = sum(1 for ev in prompts if clip((ev.get("text") or "").strip()) == want)
        thread = await _read_thread(tid, turns=True)
        if not thread:
            raise ValueError("Could not read this Codex thread")
        turns = thread.get("turns") or []
        hits = []
        for turn in turns:
            for item in turn.get("items") or []:
                if item.get("type") == "userMessage" and clip(_user_text(item).strip()) == want:
                    hits.append(turn)
                    break
        if len(hits) < same:
            raise ValueError("That prompt is not in the current conversation "
                             "(cleared or compacted since)")
        target = hits[-same]
        dropped = self.events[idx:]
        files = sorted({(ev.get("input") or {}).get("file_path")
                        or (ev.get("input") or {}).get("notebook_path") or ""
                        for ev in dropped
                        if ev.get("kind") == "tool_start" and ev.get("tool") in EDIT_TOOLS} - {""})
        if dry:
            return {"text": text, "prompts": len(prompts), "files": files}
        prompt = self.events[idx]
        lost = len(prompt.get("images") or [])
        client = self._client()
        opts = thread_options(self.mode, self.model)
        data = await client.request("thread/fork", {
            "threadId": tid, "cwd": self.cwd,
            "beforeTurnId": target.get("id"), **opts,
        }, timeout=45)
        new_id = ((data or {}).get("thread") or {}).get("id")
        if not new_id:
            raise ValueError("Codex could not fork this thread")
        client.unsubscribe(tid)
        self.claude_ids.append(new_id)
        self._settings = ("", "", "")
        self._register(client)
        self.events = self.events[:idx]
        try:
            write_private(self.dir / "events.jsonl",
                          "".join(json.dumps(ev, default=str) + "\n" for ev in self.events))
        except OSError:
            pass
        self.last_msg = self.last_msg if self.events else None
        self.context = None
        self.emit({"kind": "rewound", "from_seq": seq, "prompts": len(prompts)})
        self.set_status("idle", "Rewound — send the edited prompt")
        self.save_meta()
        self.manager.schedule_sessions_update()
        return {"text": text, "images": [], "images_lost": lost,
                "prompts": len(prompts), "files": files}

    async def compact(self, instructions: str = "") -> None:
        await self.ensure_started()
        tid = self.thread_id
        if not tid:
            return
        self.set_status("compacting", "Compacting conversation…")
        self.notice("Compacting conversation…")
        try:
            await self._client().request("thread/compact/start",
                                         {"threadId": tid}, timeout=30)
        except Exception as e:
            self.set_status("idle", "Compaction failed")
            self.notice(f"Compaction failed: {e}", "error")

    async def clear(self) -> None:
        self._fail_pending("Conversation cleared")
        client, tid = self.client, self.thread_id
        if client is not None and tid:
            with contextlib.suppress(Exception):
                await client.request("thread/archive", {"threadId": tid}, timeout=15)
            client.unsubscribe(tid)
        self.client = None
        self.claude_ids.clear()
        self.context = None
        self.emit({"kind": "cleared"})
        await self.start()
        self.notice("Conversation cleared — fresh context started")

    async def delete_remote(self) -> None:
        tid = self.thread_id
        if not tid:
            return
        # delete() stops the runner first, so the session's client is gone;
        # archive through the node-wide server so the app's forgotten thread
        # does not reappear in Codex's own history.
        with contextlib.suppress(Exception):
            await _with_client(lambda c: c.request(
                "thread/archive", {"threadId": tid}, timeout=15))

    def snapshot(self) -> dict:
        if self.last_msg is None and not self._last_msg_scanned:
            self._scan_last_msg()
        proj = Path(self.cwd)
        ctx = self.context or {}
        return {
            "sid": self.sid,
            "title": self.display_title(),
            "cwd": self.cwd,
            "cwd_short": short_path(self.cwd),
            "cwd_missing": not self.incognito and not proj.is_dir(),
            "project": "incognito" if self.incognito else (proj.name or self.cwd),
            "incognito": self.incognito,
            "state": self.state,
            "detail": self.detail,
            "model": self.meta.get("model") or self.model,
            "context_tokens": ctx.get("total_tokens"),
            "mode": self.mode,
            "effort": self.effort,
            "effort_live": self.effort_live,
            "cost_usd": None,
            "context_pct": ctx.get("percentage"),
            "claude_session_id": self.thread_id,
            "created_at": self.created_at,
            "last_active": self.last_active,
            "live": self.client is not None,
            "terminal": False,
            "pending_permissions": len(self.pending),
            "rewind_pending": False,
            "last_msg": self.last_msg,
            "asks": self.asks,
            "usage": None,
            "backend": "codex",
            "origin": getattr(self, "origin", None),
            "handoff_chars": len((getattr(self, "handoff_pending", None) or {}).get("digest") or ""),
        }

    @classmethod
    def from_disk(cls, manager, meta: dict) -> "CodexRunner":
        r = cls(manager, meta["sid"], meta.get("cwd", ""),
                meta.get("title", ""), meta.get("model", "default"),
                meta.get("mode", "default"))
        r.effort = meta.get("effort") if meta.get("effort") in EFFORT_LEVELS else ""
        r.created_at = meta.get("created_at", now_ms())
        r.last_active = meta.get("last_active", r.created_at)
        r.claude_ids = meta.get("claude_ids", [])
        r.cost_usd = meta.get("cost_usd")
        r.seq = meta.get("seq", 0)
        r.last_msg = meta.get("last_msg")
        r.asks = bool(meta.get("asks"))
        r.title_sync = bool(meta.get("title_sync"))
        r.fork_pending = bool(meta.get("fork_pending"))
        r.incognito = bool(meta.get("incognito"))
        r.owner = meta.get("owner") or ""
        r.origin = meta.get("origin") or None
        r.handoff_pending = meta.get("handoff_pending") or None
        r._last_msg_scanned = "last_msg" in meta
        r._events_loaded = False
        return r


def _plain_prompt(text: str) -> str:
    text = " ".join((text or "").split())
    return text[:64] or "Image"


def _questions(raw: list) -> tuple[list[dict], dict[str, str]]:
    out: list[dict] = []
    ids: dict[str, str] = {}
    for q in raw if isinstance(raw, list) else []:
        if not isinstance(q, dict):
            continue
        text = q.get("question") or q.get("header") or ""
        qid = str(q.get("id") or "")
        opts = []
        for o in q.get("options") or []:
            if isinstance(o, dict):
                opts.append({"label": o.get("label") or o.get("value") or "",
                             "description": o.get("description") or ""})
            else:
                opts.append({"label": str(o)})
        out.append({"question": str(text), "header": str(q.get("header") or ""),
                    "options": opts, "multiSelect": False})
        if qid:
            ids[str(text)] = qid
    return out, ids


def _item_events(item: dict, completed: bool) -> list[dict]:
    """One Codex thread item -> clicker4ai tool/text events."""
    typ = item.get("type")
    iid = item.get("id") or ""
    if typ == "commandExecution":
        cmd = item.get("command") or ""
        inp = {"command": cmd, "cwd": item.get("cwd") or ""}
        out = []
        if not completed:
            out.append({"kind": "tool_start", "tool_use_id": iid,
                        "tool": "Bash", "input": clip_input(inp),
                        "summary": tool_summary("Bash", inp)})
        else:
            status = item.get("status") or ""
            code = item.get("exitCode")
            text = item.get("aggregatedOutput") or ""
            if code not in (None, 0):
                text = (text + f"\n[exit {code}]").strip()
            out.append({"kind": "tool_result", "tool_use_id": iid,
                        "text": clip(text),
                        "is_error": status in ("failed", "declined")
                        or (code not in (None, 0))})
        return out
    if typ == "fileChange":
        changes = item.get("changes") or []
        paths = [c.get("path") for c in changes if isinstance(c, dict)]
        first = next((p for p in paths if p), "")
        diff = "\n".join(c.get("diff") or "" for c in changes
                         if isinstance(c, dict))
        inp = {"file_path": first, "diff": diff}
        out = []
        if not completed:
            out.append({"kind": "tool_start", "tool_use_id": iid,
                        "tool": "Edit", "input": clip_input(inp),
                        "summary": Path(first).name if first else "file changes"})
        else:
            status = item.get("status") or ""
            out.append({"kind": "tool_result", "tool_use_id": iid,
                        "text": clip(diff),
                        "is_error": status in ("failed", "declined")})
        return out
    if typ == "mcpToolCall":
        tool = f"mcp__{item.get('server') or 'mcp'}__{item.get('tool') or 'tool'}"
        args = item.get("arguments") or {}
        out = []
        if not completed:
            out.append({"kind": "tool_start", "tool_use_id": iid,
                        "tool": tool, "input": clip_input(args),
                        "summary": tool_summary(tool, args)})
        else:
            result = item.get("result")
            err = item.get("error")
            text = err if isinstance(err, str) else json.dumps(
                result if result is not None else err, ensure_ascii=False, default=str)
            out.append({"kind": "tool_result", "tool_use_id": iid,
                        "text": clip(text),
                        "is_error": bool(err) or item.get("status") in
                        ("failed", "declined")})
        return out
    if typ == "webSearch":
        query = item.get("query") or ""
        inp = {"query": query}
        if not completed:
            return [{"kind": "tool_start", "tool_use_id": iid,
                     "tool": "WebSearch", "input": inp,
                     "summary": tool_summary("WebSearch", inp)}]
        return [{"kind": "tool_result", "tool_use_id": iid, "text": "",
                 "is_error": False}]
    if typ == "imageView":
        path = item.get("path") or ""
        inp = {"file_path": path}
        if not completed:
            return [{"kind": "tool_start", "tool_use_id": iid,
                     "tool": "Read", "input": inp,
                     "summary": tool_summary("Read", inp)}]
        return [{"kind": "tool_result", "tool_use_id": iid, "text": "",
                 "is_error": False}]
    if typ == "dynamicToolCall":
        tool = item.get("tool") or "Tool"
        args = item.get("arguments") or {}
        if not completed:
            return [{"kind": "tool_start", "tool_use_id": iid,
                     "tool": tool, "input": clip_input(args),
                     "summary": tool_summary(tool, args)}]
        return [{"kind": "tool_result", "tool_use_id": iid,
                 "text": "", "is_error": not item.get("success", True)}]
    if typ == "plan":
        text = item.get("text") or ""
        return [{"kind": "text", "text": clip(text)}] if text else []
    return []
