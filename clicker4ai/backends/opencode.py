"""opencode backend: one lazy `opencode serve` per node, one SSE stream per
session, and the legacy `/event` family normalized into clicker4ai events.

The engine is not a long-lived per-session process. `OpencodeRunner` keeps
the session id and a live SSE connection; turns are `prompt_async` calls.
That keeps True View and the web app on the same conversation without a
transcript handoff.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from ..config import (
    OPENCODE_BIN,
    OPENCODE_DEFAULT_MODEL,
    OPENCODE_MAX_MAJOR,
    write_private,
)
from ..events import approval_input, clip, tool_summary
from ..sessions import (
    BUSY_STATES,
    EDIT_TOOLS,
    REMOTE_MODES,
    SessionRunner,
    now_ms,
    valid_model,
)
from ..transcript import short_path

log = logging.getLogger("clicker4ai.opencode")

# 1.x prints "opencode server listening on URL", 2.x "server listening on URL"
_LISTEN_RE = re.compile(r"(?:opencode )?server listening on (http://[^\s]+)")
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")

# `opencode serve` has to print its address within this long, else it is
# taken as not running; a failed start is then remembered for _FAIL_TTL so
# the next lists answer at once instead of each waiting out the timeout.
_START_TIMEOUT = 15.0
_FAIL_TTL = 60.0

# (executable, usable) of the last version probe
_available_cache: tuple[str, bool] | None = None
# executable -> its major version, as read by the same probe
_major_cache: dict[str, int | None] = {}


def _binary() -> str | None:
    """The opencode executable, if this node can run the backend at all."""
    return shutil.which(OPENCODE_BIN)


def available() -> bool:
    """Whether the installed opencode is one this backend can talk to: found
    on PATH and no newer than OPENCODE_MAX_MAJOR (see config.py). The probe
    runs once per executable; a version that cannot be read counts as usable,
    as before."""
    global _available_cache
    exe = _binary()
    if not exe:
        return False
    if _available_cache is not None and _available_cache[0] == exe:
        return _available_cache[1]
    ok = True
    major: int | None = None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True,
                             text=True, timeout=8).stdout
        match = _VERSION_RE.search(out or "")
        if match:
            major = int(match.group(1))
        if major is not None and major > OPENCODE_MAX_MAJOR:
            log.warning("opencode %s is newer than this backend supports "
                        "(up to %d.x); the opencode backend is disabled",
                        match.group(0) if match else major, OPENCODE_MAX_MAJOR)
            ok = False
    except (OSError, subprocess.SubprocessError):
        pass
    _available_cache = (exe, ok)
    _major_cache[exe] = major
    return ok


def server_major() -> int:
    """Major version of the installed opencode: 1 (the API this backend was
    written for) when it cannot be read."""
    exe = _binary()
    if exe and exe not in _major_cache:
        available()
    return (_major_cache.get(exe or "") or 1)


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    """Kill `opencode serve` and what it spawned. The `opencode` launcher may
    be a wrapper script, and killing only that leaves the real server behind
    (it runs in its own session, see ensure)."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


def parse_model(model: str) -> tuple[str, str]:
    provider, _, model_id = (model or "").partition("/")
    return provider, model_id


def model_ref(model: str, *, session: bool = False) -> dict:
    provider, model_id = parse_model(model or OPENCODE_DEFAULT_MODEL)
    if session:
        return {"providerID": provider, "id": model_id}
    return {"providerID": provider, "modelID": model_id}


def agent_for_mode(mode: str) -> str:
    return "plan" if mode == "plan" else "build"


def permission_ruleset(mode: str) -> list[dict]:
    """Translate clicker4ai's modes into opencode permission rules.

    default/plan ask before writes and shell commands; acceptEdits lets file
    edits through but keeps shell commands gated; auto lets everything run.
    The ruleset is applied when the opencode session is created.
    """
    if mode == "auto" or mode == "bypassPermissions":
        return [{"permission": "*", "pattern": "*", "action": "allow"}]
    if mode == "acceptEdits":
        return [
            {"permission": "edit", "pattern": "*", "action": "allow"},
            {"permission": "write", "pattern": "*", "action": "allow"},
            {"permission": "bash", "pattern": "*", "action": "ask"},
        ]
    if mode == "dontAsk":
        return [{"permission": "*", "pattern": "*", "action": "deny"}]
    # reads are not worth a tap; writes and shell commands are, in the
    # modes that cannot run them unchecked
    read_only = ["read", "glob", "grep", "list", "webfetch", "websearch",
                 "todowrite", "question", "lsp"]
    rules = [{"permission": p, "pattern": "*", "action": "allow"}
             for p in read_only]
    if mode != "acceptEdits":
        rules += [{"permission": p, "pattern": "*", "action": "ask"}
                  for p in ("edit", "write", "patch")]
    rules += [{"permission": p, "pattern": "*", "action": "ask"}
              for p in ("bash", "task", "external_directory")]
    return rules


def normalize_tool(name: str) -> str:
    key = (name or "").lower().replace("-", "").replace("_", "")
    return {
        "bash": "Bash", "shell": "Bash", "edit": "Edit", "write": "Write",
        "read": "Read", "grep": "Grep", "glob": "Glob", "list": "LS",
        "webfetch": "WebFetch", "websearch": "WebSearch", "task": "Task",
        "todowrite": "TodoWrite", "todoread": "TodoRead",
    }.get(key, name or "Tool")


def normalize_input(tool: str, data: dict) -> dict:
    """opencode tool inputs are camelCase in a few places; the cards were
    built for Claude's snake_case names."""
    if not isinstance(data, dict):
        return {}
    out = dict(data)
    aliases = {
        "filePath": "file_path", "oldString": "old_string",
        "newString": "new_string", "replaceAll": "replace_all",
        "notebookPath": "notebook_path",
    }
    for src, dst in aliases.items():
        if src in out and dst not in out:
            out[dst] = out.pop(src)
    if tool == "Bash":
        out.setdefault("command", data.get("command") or data.get("cmd") or "")
    return out


class OpencodeServer:
    """The node-wide `opencode serve`. Started on the first session and
    shared by every runner; one process, one SQLite database."""

    _instance: "OpencodeServer | None" = None

    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None
        self.url = ""
        self._lock = asyncio.Lock()
        self._pump: asyncio.Task | None = None
        self._tail: list[str] = []
        # (monotonic time, message) of the last failed start
        self._failed: tuple[float, str] | None = None
        # opencode 2.x only: the major version of the running server and the
        # password this node chose for it (1.x serves without one)
        self.major = 1
        self.password = ""

    def new_client(self) -> "OpencodeClient":
        """A client for the running server; `ensure()` first."""
        if self.major >= 2:
            from .opencode_v2 import V2Client
            return V2Client(self.url, self.password)
        return OpencodeClient(self.url)

    @classmethod
    def get(cls) -> "OpencodeServer":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    async def ensure(self) -> str:
        async with self._lock:
            if self.proc is not None and self.proc.returncode is None and self.url:
                return self.url
            if self._failed and time.monotonic() - self._failed[0] < _FAIL_TTL:
                raise RuntimeError(self._failed[1])
            exe = _binary()
            if not exe:
                raise RuntimeError("opencode CLI not found on PATH")
            self._tail.clear()
            # 2.x requires basic auth: choose the password ourselves (both
            # variable names, as the versions differ) instead of parsing it
            # from the startup output. 1.x is started as before.
            self.major = await asyncio.to_thread(server_major)
            env = None
            self.password = ""
            if self.major >= 2:
                self.password = secrets.token_urlsafe(24)
                env = {**os.environ, "OPENCODE_PASSWORD": self.password,
                       "OPENCODE_SERVER_PASSWORD": self.password}
            # `--port 0` falls back to opencode's default 4096, which a
            # desktop `opencode` may already hold: ask the kernel instead.
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            self.proc = await asyncio.create_subprocess_exec(
                exe, "serve", "--hostname", "127.0.0.1", "--port", str(port),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
                env=env,
            )
            try:
                assert self.proc.stdout is not None
                while True:
                    line = await asyncio.wait_for(
                        self.proc.stdout.readline(), timeout=_START_TIMEOUT)
                    if not line:
                        raise RuntimeError(
                            "opencode server exited: " + "\n".join(self._tail[-8:]))
                    text = line.decode("utf-8", errors="replace").rstrip()
                    self._tail.append(text)
                    log.debug("opencode serve: %s", text)
                    match = _LISTEN_RE.search(text)
                    if match:
                        self.url = match.group(1).rstrip("/")
                        break
                self._pump = asyncio.create_task(self._drain(self.proc))
                log.info("opencode server at %s (pid %s)", self.url, self.proc.pid)
                self._failed = None
                return self.url
            except asyncio.CancelledError:
                # the caller gave up first (a list's own, shorter timeout):
                # the half-started server must not outlive it
                _kill_group(self.proc)
                self.proc = None
                raise
            except Exception as e:
                _kill_group(self.proc)
                self.proc = None
                # a timeout has no message of its own: say what was waited for
                why = str(e) or ("opencode serve did not report its address "
                                 f"within {_START_TIMEOUT:.0f}s: "
                                 + " | ".join(self._tail[-4:]))
                self._failed = (time.monotonic(), why)
                raise RuntimeError(why) from e

    async def _drain(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                self._tail.append(text)
                if len(self._tail) > 80:
                    del self._tail[:40]
                log.debug("opencode serve: %s", text)
        except asyncio.CancelledError:
            return
        finally:
            if self.proc is proc:
                log.warning("opencode server ended: %s", "\n".join(self._tail[-8:]))

    async def stop(self) -> None:
        proc, self.proc = self.proc, None
        self.url = ""
        if self._pump:
            self._pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pump
            self._pump = None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGTERM)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), 5)
            if proc.returncode is None:
                _kill_group(proc)


class OpencodeClient:
    def __init__(self, url: str, auth: tuple[str, str] | None = None) -> None:
        self.url = url
        # trust_env=False: a desktop HTTP_PROXY must not swallow localhost
        self.http = httpx.AsyncClient(
            base_url=url, trust_env=False, auth=auth,
            timeout=httpx.Timeout(connect=10.0, read=60.0, write=60.0, pool=10.0),
        )

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.http.aclose()

    async def _json(self, method: str, path: str, *, params: dict | None = None,
                    json_body: dict | None = None, timeout: float | None = None
                    ) -> Any:
        resp = await self.http.request(method, path, params=params,
                                       json=json_body, timeout=timeout)
        resp.raise_for_status()
        if resp.status_code == 204 or not resp.content:
            return None
        return resp.json()

    async def create_session(self, cwd: str, title: str, model: str,
                             mode: str) -> dict:
        body: dict[str, Any] = {
            "title": title or "New session",
            "agent": agent_for_mode(mode),
            "permission": permission_ruleset(mode),
        }
        if model and model != "default":
            body["model"] = model_ref(model, session=True)
        return await self._json("POST", "/session", params={"directory": cwd},
                                json_body=body)

    async def get_session(self, sid: str, cwd: str) -> dict:
        return await self._json("GET", f"/session/{sid}", params={"directory": cwd})

    async def update_session(self, sid: str, cwd: str, body: dict) -> dict:
        return await self._json("PATCH", f"/session/{sid}",
                                params={"directory": cwd}, json_body=body)

    async def delete_session(self, sid: str, cwd: str) -> None:
        await self._json("DELETE", f"/session/{sid}", params={"directory": cwd})

    async def prompt(self, sid: str, cwd: str, text: str,
                     images: list[dict], model: str, mode: str,
                     message_id: str) -> None:
        parts: list[dict] = []
        for img in images:
            media = (img.get("source") or {}).get("media_type") or "image/png"
            data = (img.get("source") or {}).get("data") or ""
            parts.append({"type": "file", "mime": media,
                          "filename": "image",
                          "url": f"data:{media};base64,{data}"})
        if text:
            parts.append({"type": "text", "text": text})
        body: dict[str, Any] = {
            "messageID": message_id,
            "parts": parts,
            "agent": agent_for_mode(mode),
        }
        if model and model != "default":
            body["model"] = model_ref(model)
        await self._json("POST", f"/session/{sid}/prompt_async",
                         params={"directory": cwd}, json_body=body)

    async def command(self, sid: str, cwd: str, command: str, args: str,
                      model: str, mode: str, message_id: str | None = None) -> None:
        body: dict[str, Any] = {
            "command": command, "arguments": args,
            "agent": agent_for_mode(mode), "model": model or OPENCODE_DEFAULT_MODEL,
        }
        if message_id:
            body["messageID"] = message_id
        await self._json("POST", f"/session/{sid}/command",
                         params={"directory": cwd}, json_body=body)

    async def abort(self, sid: str, cwd: str) -> None:
        await self._json("POST", f"/session/{sid}/abort",
                         params={"directory": cwd})

    async def fork(self, sid: str, cwd: str, message_id: str | None) -> dict:
        body = {"messageID": message_id} if message_id else {}
        return await self._json("POST", f"/session/{sid}/fork",
                                params={"directory": cwd}, json_body=body)

    async def revert_stage(self, sid: str, cwd: str, message_id: str) -> Any:
        return await self._json("POST", f"/api/session/{sid}/revert/stage",
                                params={"directory": cwd},
                                json_body={"messageID": message_id,
                                           "files": False})

    async def revert_commit(self, sid: str, cwd: str) -> Any:
        return await self._json("POST", f"/api/session/{sid}/revert/commit",
                                params={"directory": cwd})

    async def revert_clear(self, sid: str, cwd: str) -> None:
        await self._json("POST", f"/api/session/{sid}/revert/clear",
                         params={"directory": cwd})

    async def messages(self, sid: str, cwd: str,
                       limit: int | None = None) -> list[dict]:
        params: dict[str, Any] = {"directory": cwd}
        if limit:
            params["limit"] = limit
        return await self._json("GET", f"/session/{sid}/message", params=params)

    async def sessions(self, cwd: str, limit: int = 50,
                       start: int = 0) -> list[dict]:
        return await self._json("GET", "/session",
                                params={"directory": cwd, "limit": limit,
                                        "start": start})

    async def sessions_all(self, limit: int = 200,
                           start: int = 0) -> list[dict]:
        return await self._json("GET", "/session",
                                params={"limit": limit, "start": start,
                                        "roots": "true"})

    async def summarize(self, sid: str, cwd: str, model: str) -> None:
        model = model if model and model != "default" else OPENCODE_DEFAULT_MODEL
        provider, model_id = parse_model(model)
        await self._json("POST", f"/session/{sid}/summarize",
                         params={"directory": cwd},
                         json_body={"providerID": provider, "modelID": model_id})

    async def commands(self, cwd: str) -> list[dict]:
        return await self._json("GET", "/command", params={"directory": cwd})

    async def providers(self, cwd: str) -> dict:
        return await self._json("GET", "/config/providers", params={"directory": cwd})

    async def permission_reply(self, request_id: str, cwd: str,
                               reply: str, message: str = "") -> None:
        body: dict[str, Any] = {"reply": reply}
        if message:
            body["message"] = message
        await self._json("POST", f"/permission/{request_id}/reply",
                         params={"directory": cwd}, json_body=body)

    async def question_reply(self, request_id: str, cwd: str,
                             answers: list[list[str]]) -> None:
        await self._json("POST", f"/question/{request_id}/reply",
                         params={"directory": cwd},
                         json_body={"answers": answers})

    async def events(self, cwd: str) -> AsyncIterator[dict]:
        """The legacy `/event` SSE stream. `trust_env=False` matters here:
        an HTTP_PROXY would otherwise buffer the stream forever."""
        timeout = httpx.Timeout(connect=10.0, read=None, write=10.0, pool=10.0)
        async with self.http.stream("GET", "/event",
                                    params={"directory": cwd},
                                    timeout=timeout) as resp:
            resp.raise_for_status()
            data: list[str] = []
            async for line in resp.aiter_lines():
                if line == "":
                    if data:
                        raw = "\n".join(data)
                        data.clear()
                        with contextlib.suppress(json.JSONDecodeError):
                            yield json.loads(raw)
                    continue
                if line.startswith("data:"):
                    data.append(line[5:].lstrip())


class OpencodeRunner(SessionRunner):
    def __init__(self, manager, sid: str, cwd: str, title: str = "",
                 model: str = OPENCODE_DEFAULT_MODEL,
                 permission_mode: str = "default", backend: str = "opencode"):
        if not model or model == "default":
            model = OPENCODE_DEFAULT_MODEL
        super().__init__(manager, sid, cwd, title=title, model=model,
                         permission_mode=permission_mode, backend=backend)
        self._server = OpencodeServer.get()
        self._oc: OpencodeClient | None = None
        self._oc_live = False
        self._oc_stream: asyncio.Task | None = None
        self._oc_prompted = False
        self._oc_roles: dict[str, str] = {}
        self._oc_part_type: dict[str, str] = {}
        self._oc_text_started: set[str] = set()
        self._oc_thinking_started: set[str] = set()
        self._oc_tool_started: set[str] = set()
        self._oc_seen_user: set[str] = set()
        self._oc_last_user_mid: str | None = None
        self._oc_idle_done = True
        self._oc_text_buf: dict[str, str] = {}
        self._oc_text_done: set[str] = set()
        self._oc_model_limits: dict[str, int] = {}
        self._oc_dead = False
        self._oc_recovering = False
        self._oc_recover_task: asyncio.Task | None = None
        self._oc_retry_attempt = 0   # last retry attempt noticed (see _on_retry)
        self.meta.setdefault("backend", "opencode")

    # No Claude transcript tailer.
    def ensure_watcher(self) -> None:
        return

    @property
    def live(self) -> bool:
        return self._oc_live

    def _set_live(self, value: bool) -> None:
        self._oc_live = value

    @staticmethod
    def _session_gone(err: object) -> bool:
        """True when opencode says the session no longer exists. That can
        arrive as a 404 (a later prompt) or as a session error whose write
        hit `FOREIGN KEY constraint failed` because the session was deleted
        mid-turn."""
        if isinstance(err, httpx.HTTPStatusError) and err.response is not None:
            if err.response.status_code == 404:
                return True
        text = str(err).lower()
        return ("foreign key" in text
                or "session not found" in text
                or "no such session" in text
                or "unknown session" in text)

    async def _client(self) -> OpencodeClient:
        if self._oc is None:
            await self._server.ensure()
            self._oc = self._server.new_client()
        return self._oc

    async def start(self, resume: str | None = None, fork: bool = False,
                    announce: bool = True) -> None:
        async with self._starting_lock:
            if self._oc_live or self.deleted:
                return
            await self.manager.make_room(self)
            self._connecting = True
            try:
                self.ensure_events_loaded()
                self._closing = False
                self.set_status("starting", "Starting opencode…")
                client = await self._client()
                sid = self.claude_ids[-1] if self.claude_ids else None
                if resume:
                    sid = resume
                forked = False
                if sid is not None and fork:
                    # /fork without a message point hangs this opencode
                    # build; the last message copies the whole conversation.
                    msgs = await client.messages(sid, self.cwd)
                    last_mid = next((m.get("info", {}).get("id")
                                     for m in reversed(msgs or [])
                                     if m.get("info", {}).get("id")), None)
                    if last_mid is None:
                        fork = False
                    else:
                        info = await client.fork(sid, self.cwd, last_mid)
                        new_id = info.get("id")
                        if not new_id:
                            raise RuntimeError("fork returned no session id")
                        if self.claude_ids:
                            self.claude_ids[-1] = new_id
                        else:
                            self.claude_ids.append(new_id)
                        sid = new_id
                        forked = True
                if sid is None:
                    info = await client.create_session(
                        self.cwd, self.title or "New session",
                        self.model, self.mode)
                    sid = info["id"]
                    self.claude_ids.append(sid)
                    if info.get("title") and not self.title:
                        self.title = info["title"]
                    self.save_meta()
                else:
                    if sid not in self.claude_ids:
                        self.claude_ids.append(sid)
                    # A session that exists only in opencode: pull its title
                    with contextlib.suppress(Exception):
                        info = await client.get_session(sid, self.cwd)
                        if info.get("title") and not self.title:
                            self.title = info["title"]
                    self.save_meta()
                self._set_live(True)
                self.set_status("idle", "Ready")
                if resume and announce:
                    self.notice("Resumed session" + (" (forked)" if forked else ""))
                self._oc_stream = asyncio.create_task(self._stream_loop())
                asyncio.create_task(self._post_connect())
            finally:
                self._connecting = False

    async def ensure_started(self) -> None:
        if self._oc_recovering and self._oc_recover_task is not None:
            with contextlib.suppress(Exception):
                await self._oc_recover_task
            return
        if self._oc_live:
            if self._oc_dead:
                await self._recover_lost_session("marked dead")
            return
        resume = self.claude_ids[-1] if self.claude_ids else None
        fork = self.fork_pending
        self.fork_pending = False
        await self.start(resume=resume, fork=fork)

    async def _post_connect(self) -> None:
        await self.refresh_context()
        await self._load_commands()
        await self._load_models()

    async def _load_models(self) -> None:
        client = self._oc
        if client is None:
            return
        try:
            data = await client.providers(self.cwd)
        except Exception as e:
            log.debug("%s providers: %s", self.sid, e)
            return
        self._oc_model_limits.update(_model_limits_from_providers(data))
        models = _models_from_providers(data)
        if models:
            self.manager.note_models(models, "opencode")

    async def _load_commands(self) -> None:
        client = self._oc
        if client is None:
            return
        try:
            items = await client.commands(self.cwd)
        except Exception:
            return
        cmds = []
        for c in items or []:
            if not isinstance(c, dict):
                continue
            cmds.append({"name": c.get("name") or "", "description": c.get("description") or "",
                         "argument_hint": c.get("argumentHint") or ""})
        if cmds:
            self.meta["commands"] = cmds
            self.emit({"kind": "commands", "commands": cmds})

    async def _stream_loop(self) -> None:
        client = self._oc
        if client is None:
            return
        backoff = 1.0
        while self._oc_live and not self.deleted:
            try:
                async for ev in client.events(self.cwd):
                    backoff = 1.0
                    try:
                        self._handle_oc(ev)
                    except Exception:
                        log.exception("%s bad opencode event", self.sid)
            except asyncio.CancelledError:
                return
            except Exception as e:
                if not self._oc_live:
                    return
                log.warning("%s opencode event stream ended: %s", self.sid, e)
            if not self._oc_live:
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 15.0)

    def _props(self, ev: dict) -> dict:
        props = ev.get("properties")
        if isinstance(props, dict):
            return props
        data = ev.get("data")
        return data if isinstance(data, dict) else {}

    def _update_context_from_tokens(self, info: dict) -> None:
        """A completed assistant turn carries the current context in
        `tokens.total`. The in-progress message reports zeros, so only a
        positive total is ever allowed to replace a known-good figure."""
        tokens = info.get("tokens") or {}
        total = tokens.get("total") or (tokens.get("input", 0)
                                        + tokens.get("output", 0))
        if not isinstance(total, int) or total <= 0:
            return
        model = info.get("modelID") or self.model
        provider = info.get("providerID") or ""
        key = f"{provider}/{model}" if provider else model
        mx = self._oc_model_limits.get(key) or self._oc_model_limits.get(model)
        self.context = {
            "total_tokens": total,
            "max_tokens": mx,
            "percentage": round(100 * total / mx, 1) if mx else None,
            "model": model,
            "categories": [],
        }
        self.manager.broadcast_event(
            self.sid, {"kind": "context", **self.context, "seq": None})
        self.manager.schedule_sessions_update()

    def _handle_oc(self, ev: dict) -> None:
        typ = ev.get("type") or ""
        p = self._props(ev)
        sid = p.get("sessionID") or (p.get("info") or {}).get("sessionID")
        if sid and sid not in self.claude_ids:
            return
        if not sid and typ.startswith(("session.", "message.", "permission.",
                                       "question.")):
            return
        if typ == "message.updated":
            info = p.get("info") or {}
            role = info.get("role")
            mid = info.get("id")
            if role and mid:
                self._oc_roles[mid] = role
            if role == "assistant":
                if info.get("time", {}).get("completed"):
                    self.last_active = now_ms()
                    self._flush_text()
                    self._update_context_from_tokens(info)
        elif typ == "message.part.updated":
            part = p.get("part") or {}
            self._on_part(part)
        elif typ == "message.part.delta":
            self._on_delta(p)
        elif typ == "permission.asked":
            d = p.get("data") if isinstance(p.get("data"), dict) else p
            asyncio.create_task(self._oc_permission(d))
        elif typ == "permission.replied":
            d = p.get("data") if isinstance(p.get("data"), dict) else p
            rid = d.get("requestID") or d.get("id")
            self._emit_resolved(rid, "allow" if d.get("reply") != "reject" else "deny")
        elif typ == "question.asked":
            d = p.get("data") if isinstance(p.get("data"), dict) else p
            asyncio.create_task(self._oc_question(d))
        elif typ in ("session.error", "session.next.step.failed"):
            self._flush_text()
            err = p.get("error") or p.get("message") or typ
            if self._session_gone(err):
                if not self._oc_dead and not self._oc_recovering:
                    self._oc_dead = True
                    self._oc_recover_task = asyncio.create_task(
                        self._recover_lost_session(str(err)))
            else:
                self.notice(f"opencode: {err}", "error")
                self.set_status("idle", "Turn failed")
        elif typ in ("session.idle", "session.status"):
            status = p.get("status") or {}
            if typ == "session.status" and status.get("type") == "retry":
                self._on_retry(status)
            elif typ == "session.status" and status.get("type") == "busy":
                self.set_status("working", self.detail or "Working…")
            elif typ == "session.idle" or status.get("type") == "idle":
                self._oc_retry_attempt = 0   # the turn moved on: a retry now is new
                self._finish_turn()
        elif typ == "session.next.retried":
            # the `next` stream's own report of the same retry: the attempt
            # is beside the error, not inside it
            self._on_retry({**p, **(p.get("error") or {})})
        elif typ == "session.compacted":
            self.emit({"kind": "notice", "level": "info", "text": "Conversation compacted"})
            self.set_status("idle", "Compacted")
            asyncio.create_task(self.refresh_context())

    def _on_retry(self, status: dict) -> None:
        """A provider retry (free quota used up, rate limit): opencode waits
        and tries again, so the turn is not hung — say what is happening and
        which attempt it is. The same attempt arrives twice (a status event
        and the `next` stream's retried event): one notice per attempt."""
        attempt = int(status.get("attempt") or 0)
        if attempt and attempt == self._oc_retry_attempt:
            return
        self._oc_retry_attempt = attempt
        msg = (status.get("message") or status.get("error") or "").strip()
        action = (status.get("action") or {}).get("label") if isinstance(
            status.get("action"), dict) else None
        what = msg or "the provider asked to wait"
        nxt = status.get("next")
        when = ""
        if isinstance(nxt, (int, float)):
            secs = max(0, int((nxt / 1000) - time.time()))
            if secs:
                when = f" (retrying in {secs} s)"
        label = f" · {action}" if action else ""
        self.notice(f"opencode is retrying (attempt #{attempt}): {what}{label}{when}",
                    "warn")
        self.set_status("working", f"Retrying: {what}{when}")

    def _on_part(self, part: dict) -> None:
        if part.get("sessionID") and part["sessionID"] not in self.claude_ids:
            return
        ptype = part.get("type")
        mid = part.get("messageID") or ""
        pid = part.get("id") or ""
        role = self._oc_roles.get(mid)
        if ptype == "text":
            if pid and pid in self._oc_text_done:
                return
            text = part.get("text") or ""
            if mid == self._oc_last_user_mid:
                return
            if role == "user":
                if mid == self._oc_last_user_mid or mid in self._oc_seen_user:
                    return
                if text:
                    self._oc_seen_user.add(mid)
                    self.emit({"kind": "user_text", "text": text,
                               "oc_message_id": mid})
                return
            if pid:
                self._oc_part_type[pid] = "text"
            if text and not pid in self._oc_text_started:
                # a one-shot text part (no deltas): show it directly
                self._oc_text_started.add(pid)
                self.emit({"kind": "text", "text": text})
                self.set_status("working", "Writing…")
            elif text and part.get("time", {}).get("end"):
                # final full text replaces the provisional block
                self._oc_text_buf.pop(pid, None)
                self._oc_text_done.add(pid)
                self.emit({"kind": "text", "text": text})
            elif not text:
                self._oc_text_started.add(pid)
                # transient, like the deltas after it: only the finished
                # text is kept in the log, so reopening the chat replays
                # answers, not every token of them
                self.emit({"kind": "text_open", "oc_part_id": pid,
                           "transient": True})
        elif ptype == "reasoning":
            text = part.get("text") or ""
            if pid:
                self._oc_part_type[pid] = "reasoning"
            if text and not pid in self._oc_thinking_started:
                self._oc_thinking_started.add(pid)
                self.emit({"kind": "thinking", "text": text})
            elif text and part.get("time", {}).get("end"):
                self.emit({"kind": "thinking", "text": text})
            elif not text:
                self._oc_thinking_started.add(pid)
                self.emit({"kind": "thinking_open", "oc_part_id": pid,
                           "transient": True})
        elif ptype == "tool":
            self._on_tool(part)
        elif ptype == "step-start":
            self.set_status("working", "Working…")
        elif ptype == "step-finish":
            self._flush_text()

    def _on_tool(self, part: dict) -> None:
        call_id = part.get("callID") or part.get("id") or ""
        state = part.get("state") or {}
        status = state.get("status") or ""
        tool = normalize_tool(part.get("tool") or state.get("title") or "Tool")
        inp = normalize_input(tool, state.get("input") or {})
        has_input = any(v not in (None, "", [], {}) for v in inp.values())
        if status == "running" and has_input and call_id not in self._oc_tool_started:
            self._oc_tool_started.add(call_id)
            shown, cut = approval_input(inp)
            self.emit({"kind": "tool_start", "tool": tool,
                       "tool_use_id": call_id, "input": shown,
                       "clipped": cut,
                       "summary": tool_summary(tool, inp)})
            self.set_status("working", f"Running {tool}")
        if status in ("completed", "error"):
            if call_id not in self._oc_tool_started:
                self._oc_tool_started.add(call_id)
                shown, cut = approval_input(inp)
                self.emit({"kind": "tool_start", "tool": tool,
                           "tool_use_id": call_id, "input": shown,
                           "clipped": cut,
                           "summary": tool_summary(tool, inp)})
            output = state.get("output")
            if isinstance(output, list):
                output = "\n".join(str(x.get("text") if isinstance(x, dict) else x)
                                   for x in output)
            text = clip(str(output or state.get("error") or ""))
            self.emit({"kind": "tool_result", "tool_use_id": call_id,
                       "text": text, "is_error": status == "error"})

    def _on_delta(self, p: dict) -> None:
        mid = p.get("messageID") or ""
        if mid and (mid == self._oc_last_user_mid
                    or self._oc_roles.get(mid) == "user"):
            return
        pid = p.get("partID") or p.get("id") or ""
        field = p.get("field") or "text"
        delta = p.get("delta") or ""
        if not delta:
            return
        if field == "text":
            if pid in self._oc_text_done:
                # the part resumed after we flushed it: start a fresh block
                self._oc_text_done.discard(pid)
                self._oc_text_buf.pop(pid, None)
                self._oc_text_started.discard(pid)
            if pid not in self._oc_text_started:
                self._oc_text_started.add(pid)
                self.emit({"kind": "text_open", "oc_part_id": pid,
                           "transient": True})
            self._oc_text_buf[pid] = self._oc_text_buf.get(pid, "") + delta
            self._oc_part_type[pid] = "text"
            # streamed to whoever is watching, never written to the log:
            # _flush_text keeps the whole text as one event (as claude and
            # codex do)
            self.emit({"kind": "delta", "text": delta, "transient": True})
            self.set_status("working", "Writing…")
        elif field in ("reasoning", "thinking"):
            if pid not in self._oc_thinking_started:
                self._oc_thinking_started.add(pid)
                self.emit({"kind": "thinking_open", "oc_part_id": pid,
                           "transient": True})
            self._oc_part_type[pid] = "reasoning"
            self.emit({"kind": "thinking_delta", "text": delta,
                       "transient": True})
            self.set_status("working", "Thinking…")

    def _flush_text(self) -> None:
        for pid, text in list(self._oc_text_buf.items()):
            self._oc_text_buf.pop(pid, None)
            if not text:
                continue
            self._oc_text_done.add(pid)
            self.emit({"kind": "text", "text": text})

    def _finish_turn(self) -> None:
        self._flush_text()
        if not self._oc_idle_done:
            self._oc_idle_done = True
            self.asks = self._turn_asks()
            self.set_status("idle", "Done")
            self.emit({"kind": "result", "cost_usd": self.cost_usd})
            self.save_meta()
            asyncio.create_task(self.refresh_context())
        else:
            self.set_status("idle", "Ready")
        self._oc_prompted = False

    async def _oc_permission(self, data: dict) -> None:
        rid = data.get("id") or data.get("requestID") or uuid.uuid4().hex[:12]
        permission = data.get("permission") or "tool"
        patterns = data.get("patterns") or []
        tool = normalize_tool(permission)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        if rid in self.pending:
            return
        self.pending[rid] = fut
        shown, cut = approval_input({"patterns": patterns,
                                     "permission": permission})
        self.emit({"kind": "permission", "request_id": rid,
                   "tool": tool, "input": shown, "clipped": cut,
                   "summary": ", ".join(map(str, patterns))[:200],
                   "title": f"{tool} permission",
                   "display_name": tool,
                   "description": "opencode is asking to run this tool.",
                   "reason": "", "suggestions": []})
        self.set_status("awaiting", f"Needs your approval: {tool}")
        try:
            resp = await fut
        finally:
            self.pending.pop(rid, None)
            self.pending_info.pop(rid, None)
        behavior = resp.get("behavior", "deny")
        reply = "reject"
        if behavior == "allow":
            reply = "always" if resp.get("apply_suggestions") else "once"
        client = self._oc
        if client is not None:
            with contextlib.suppress(Exception):
                await client.permission_reply(rid, self.cwd, reply,
                                              resp.get("message") or "")
        self._emit_resolved(rid, behavior, resp.get("message", ""))
        if self._oc_live:
            self.set_status("working", "Continuing…")

    async def _oc_question(self, data: dict) -> None:
        rid = data.get("id") or data.get("requestID") or uuid.uuid4().hex[:12]
        questions = []
        for q in data.get("questions") or []:
            options = []
            for opt in q.get("options") or []:
                if isinstance(opt, dict):
                    options.append({"label": opt.get("label") or "",
                                    "description": opt.get("description") or ""})
                else:
                    options.append({"label": str(opt), "description": ""})
            questions.append({"question": q.get("question") or "",
                              "header": q.get("header") or "",
                              "options": options,
                              "multiSelect": bool(q.get("multiple"))})
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        self.emit({"kind": "question", "request_id": rid, "questions": questions})
        self.set_status("awaiting", "Needs your answer")
        try:
            resp = await fut
        finally:
            self.pending.pop(rid, None)
        answers: list[list[str]] = []
        raw = resp.get("answers") or {}
        for i, _ in enumerate(questions):
            value = raw.get(str(i)) or raw.get(i) or []
            if isinstance(value, str):
                value = [value]
            answers.append([str(v) for v in value])
        client = self._oc
        if client is not None:
            with contextlib.suppress(Exception):
                await client.question_reply(rid, self.cwd, answers)
        self._emit_resolved(rid, "allow")
        if self._oc_live:
            self.set_status("working", "Continuing…")

    async def send(self, text: str, images: list[dict] | None = None) -> None:
        text = (text or "").rstrip()
        images = images or []
        if not text and not images:
            return
        self.last_active = now_ms()
        if not self.title:
            self.title = (text.splitlines()[0][:64] if text else "Image")
        self.asks = False
        mid = "msg_" + uuid.uuid4().hex
        self._oc_last_user_mid = mid
        self._oc_seen_user.add(mid)
        self._oc_idle_done = False
        ev = {"kind": "user_text", "text": text, "oc_message_id": mid}
        if images:
            ev["images"] = [uuid.uuid4().hex[:16] for _ in images]
        self.emit(ev)
        self.save_meta()
        await self.ensure_started()
        self.set_status("working", "Sending…")
        for attempt in (0, 1):
            if not self.claude_ids:
                await self.start()
            client = await self._client()
            try:
                sid = self.claude_ids[-1]
                if text.startswith("/"):
                    name, _, args = text.partition(" ")
                    await client.command(sid, self.cwd, name[1:], args,
                                         self.model, self.mode, mid)
                else:
                    await client.prompt(sid, self.cwd, self.take_handoff(text),
                                        images, self.model, self.mode, mid)
                return
            except Exception as e:
                if attempt == 0 and not self.deleted and self._session_gone(e):
                    log.warning("%s prompt hit a dead opencode session; "
                                "recovering", self.sid)
                    await self._recover_lost_session(str(e))
                    continue
                log.warning("%s opencode prompt failed: %s", self.sid, e)
                self._oc_idle_done = True
                self.notice(f"opencode request failed: {e}", "error")
                self.set_status("idle", "Request failed")
                return

    async def interrupt(self) -> None:
        self._flush_text()
        self._fail_pending("Interrupted by user")
        client = self._oc
        if client is not None and self.claude_ids:
            with contextlib.suppress(Exception):
                await client.abort(self.claude_ids[-1], self.cwd)
        self.notice("Interrupted")
        self.set_status("idle", "Interrupted")

    async def stop(self) -> None:
        self._flush_text()
        self._fail_pending("Session stopped")
        self.manager.close_terminal(self.sid, "Session stopped")
        client = self._oc
        if client is not None and self.claude_ids and self.state in BUSY_STATES:
            with contextlib.suppress(Exception):
                await client.abort(self.claude_ids[-1], self.cwd)
        await self._teardown_client()
        self.set_status("detached", "Stopped — resumes on next message")
        self.notice("Session process stopped")
        self.save_meta()

    async def stop_unused(self, detail: str) -> None:
        await self.stop()
        self.set_status("detached", detail)

    async def _recover_lost_session(self, reason: str = "") -> None:
        """The opencode session was deleted (by another client or a failed
        write). Drop the dead id and start a fresh conversation so the chat
        does not 404 on every later message."""
        if self._oc_recovering:
            return
        self._oc_recovering = True
        try:
            dead = self.claude_ids[-1] if self.claude_ids else None
            log.warning("%s opencode session %s gone (%s); recreating",
                        self.sid, dead, reason)
            self.claude_ids.clear()
            await self._teardown_client()
            self._oc_idle_done = True
            self.notice("opencode session was removed — started a fresh one")
            await self.start()
            self.manager.schedule_sessions_update()
        finally:
            self._oc_dead = False
            self._oc_recovering = False
            self._oc_recover_task = None

    async def _teardown_client(self) -> None:
        self._start_epoch += 1
        self._connecting = False
        self._set_live(False)
        self._closing = True
        if self._oc_stream:
            self._oc_stream.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._oc_stream
            self._oc_stream = None
        if self._oc is not None:
            with contextlib.suppress(Exception):
                await self._oc.close()
            self._oc = None
        self._closing = False

    async def detach_for_terminal(self) -> None:
        self._fail_pending("Handed off to terminal view")
        await self._teardown_client()
        self.set_status("detached", "In terminal view")
        self.save_meta()

    async def delete_remote(self) -> None:
        """Drop the opencode-side session too, or it reappears in the past
        list after the app forgets it."""
        if not self.claude_ids:
            return
        if self._oc is None:
            await self._server.ensure()
        client = self._oc or self._server.new_client()
        try:
            await client.delete_session(self.claude_ids[-1], self.cwd)
        finally:
            if self._oc is None:
                await client.close()

    async def clear(self) -> None:
        self._fail_pending("Conversation cleared")
        await self._teardown_client()
        self.emit({"kind": "cleared"})
        self.claude_ids.clear()
        self.context = None
        self.save_meta()
        await self.start()
        self.notice("Conversation cleared — fresh context started")

    async def compact(self, instructions: str = "") -> None:
        await self.ensure_started()
        self.set_status("compacting", "Compacting conversation…")
        self.notice("Compacting conversation…")
        client = await self._client()
        try:
            await client.summarize(self.claude_ids[-1], self.cwd, self.model)
        except Exception as e:
            self.notice(f"Compaction failed: {e}", "error")
            self.set_status("idle", "Compaction failed")

    async def rename(self, title: str) -> None:
        self.title = title
        self.title_sync = False
        self.save_meta()
        client = self._oc
        if client is not None and self.claude_ids:
            with contextlib.suppress(Exception):
                await client.update_session(self.claude_ids[-1], self.cwd,
                                            {"title": title})
        self.manager.schedule_sessions_update()

    async def set_model(self, model: str) -> None:
        model = model if model and model != "default" else OPENCODE_DEFAULT_MODEL
        if not valid_model(model, "opencode"):
            raise ValueError(f"invalid model {model}")
        self.model = model
        self.save_meta()
        self.notice(f"Model set to {model}")
        self.manager.schedule_sessions_update()

    async def set_mode(self, mode: str) -> None:
        if mode not in REMOTE_MODES:
            raise ValueError(f"permission mode {mode} is not available in remote control")
        self.mode = mode
        self.save_meta()
        client = self._oc
        if client is not None and self.claude_ids:
            with contextlib.suppress(Exception):
                await client.update_session(self.claude_ids[-1], self.cwd,
                                            {"permission": permission_ruleset(mode)})
        self.notice(f"Permission mode: {mode}")
        self.manager.schedule_sessions_update()

    async def set_effort(self, level: str) -> None:
        if level:
            raise ValueError("opencode does not expose effort levels")
        self.effort = ""
        self.save_meta()
        self.notice("Effort is not configurable for opencode")

    def ask_btw(self, question: str) -> None:
        raise ValueError("Side questions are not available with opencode yet")

    async def refresh_context(self) -> None:
        client = self._oc
        if client is None or not self.claude_ids:
            return
        try:
            info = await client.get_session(self.claude_ids[-1], self.cwd)
        except Exception:
            return
        model = (info.get("model") or {}).get("id") or self.model
        provider = (info.get("model") or {}).get("providerID") or ""
        key = f"{provider}/{model}" if provider else model
        if key not in self._oc_model_limits and model not in self._oc_model_limits:
            with contextlib.suppress(Exception):
                self._oc_model_limits.update(
                    _model_limits_from_providers(
                        await client.providers(self.cwd)))
        mx = self._oc_model_limits.get(key) or self._oc_model_limits.get(model)
        total = await self._context_total(client)
        if total is None:
            total = (self.context or {}).get("total_tokens")
        self.context = {
            "total_tokens": total,
            "max_tokens": mx,
            "percentage": round(100 * total / mx, 1) if total and mx else None,
            "model": model,
            "categories": [],
        }
        if info.get("cost") is not None:
            self.cost_usd = info.get("cost")
        if info.get("title") and not self.title_sync and not self.title:
            self.title = info["title"]
        self.manager.broadcast_event(
            self.sid, {"kind": "context", **self.context, "seq": None})
        self.manager.schedule_sessions_update()

    async def _context_total(self, client: OpencodeClient) -> int | None:
        """Current context size: the last completed assistant turn's token
        total. The session-level `tokens` is cumulative usage, not a size."""
        if not self.claude_ids:
            return None
        try:
            msgs = await client.messages(self.claude_ids[-1], self.cwd, limit=8)
        except Exception:
            return None
        for msg in reversed(msgs or []):
            info = msg.get("info") or {}
            if info.get("role") != "assistant":
                continue
            if not (info.get("time") or {}).get("completed"):
                continue
            tokens = info.get("tokens") or {}
            total = tokens.get("total") or (tokens.get("input", 0)
                                            + tokens.get("output", 0))
            if isinstance(total, int) and total > 0:
                return total
        return None

    async def backfill_history(self, oc_id: str) -> None:
        self.ensure_events_loaded()
        if any(ev.get("kind") == "resumed" for ev in self.events):
            return
        client = await self._client()
        if not self.title:
            with contextlib.suppress(Exception):
                info = await client.get_session(oc_id, self.cwd)
                if info.get("title"):
                    self.title = info["title"]
                    self.save_meta()
        try:
            msgs = await client.messages(oc_id, self.cwd)
        except Exception as e:
            self.notice(f"Could not read opencode history: {e}", "error")
            msgs = []
        count = 0
        for msg in msgs:
            info = msg.get("info") or {}
            role = info.get("role")
            mid = info.get("id") or ""
            if role == "user":
                texts = [p.get("text") or "" for p in msg.get("parts") or []
                         if p.get("type") == "text"]
                text = "\n".join(t for t in texts if t)
                if text:
                    self.emit({"kind": "user_text", "text": text,
                               "oc_message_id": mid})
                    count += 1
            elif role == "assistant":
                for part in msg.get("parts") or []:
                    ptype = part.get("type")
                    if ptype == "text" and part.get("text"):
                        self.emit({"kind": "text", "text": part["text"]})
                        count += 1
                    elif ptype == "reasoning" and part.get("text"):
                        self.emit({"kind": "thinking", "text": part["text"]})
                        count += 1
                    elif ptype == "tool":
                        state = part.get("state") or {}
                        tool = normalize_tool(part.get("tool") or "")
                        inp = normalize_input(tool, state.get("input") or {})
                        call = part.get("callID") or part.get("id") or ""
                        shown, cut = approval_input(inp)
                        self.emit({"kind": "tool_start", "tool": tool,
                                   "tool_use_id": call, "input": shown,
                                   "clipped": cut,
                                   "summary": tool_summary(tool, inp)})
                        out = state.get("output") or ""
                        if isinstance(out, list):
                            out = "\n".join(str(x) for x in out)
                        self.emit({"kind": "tool_result", "tool_use_id": call,
                                   "text": clip(str(out)),
                                   "is_error": state.get("status") == "error"})
                        count += 1
        self.emit({"kind": "resumed", "claude_session_id": oc_id,
                   "shown": count, "total": count})

    def transcript_stats(self) -> dict:
        return {"context_tokens": (self.context or {}).get("total_tokens") or 0,
                "model": self.model, "custom_title": None}

    def display_title(self, stats: dict | None = None) -> str:
        return self.title or "(new session)"

    def resume_tokens(self) -> int | None:
        total = (self.context or {}).get("total_tokens")
        if isinstance(total, int) and total > 0:
            return total
        try:
            return (self.dir / "events.jsonl").stat().st_size // 4
        except OSError:
            return None

    async def sent_image(self, ev: dict | None, i: int,
                         wanted: str | None = None):
        return None

    async def sent_text(self, ev: dict) -> str | None:
        return ev.get("text")

    def unborn(self) -> bool:
        return False

    def id_for_terminal(self) -> tuple[str, bool]:
        if not self.claude_ids:
            raise RuntimeError("opencode session not created yet — send a message first")
        return self.claude_ids[-1], False

    async def terminal_argv(self, cid: str, new: bool) -> list[str]:
        url = await self._server.ensure()
        if self._server.major >= 2:
            raise RuntimeError("True View is not available with opencode 2.x yet")
        exe = shutil.which(OPENCODE_BIN) or OPENCODE_BIN
        return [exe, "attach", url, "--session", cid, "--dir", self.cwd]

    async def rewind(self, seq: int, has_terminal: bool, dry: bool = False) -> dict:
        self.ensure_events_loaded()
        if self.state in BUSY_STATES or self.pending:
            raise ValueError("Wait for the turn to finish, or stop it first")
        if has_terminal:
            raise ValueError("End True View first — or rewind there")
        idx = next((i for i, ev in enumerate(self.events)
                    if ev.get("seq") == seq and ev.get("kind") == "user_text"), None)
        if idx is None:
            raise ValueError("That message is no longer in the conversation")
        prompts = [ev for ev in self.events[idx:] if ev.get("kind") == "user_text"]
        if not prompts:
            raise ValueError("No conversation to rewind yet")
        text = self.events[idx].get("text") or ""
        images_lost = len(self.events[idx].get("images") or [])
        dropped = self.events[idx:]
        files = sorted({(ev.get("input") or {}).get("file_path")
                        or (ev.get("input") or {}).get("notebook_path") or ""
                        for ev in dropped
                        if ev.get("kind") == "tool_start" and ev.get("tool") in EDIT_TOOLS} - {""})
        if dry:
            return {"text": text, "prompts": len(prompts), "files": files}
        if not self.claude_ids:
            raise ValueError("No conversation to rewind yet")
        mid = self.events[idx].get("oc_message_id")
        if not mid:
            raise ValueError("opencode message id missing for that prompt")
        await self._teardown_client()
        client = await self._client()
        sid = self.claude_ids[-1]
        ok = False
        try:
            await client.revert_stage(sid, self.cwd, mid)
            await client.revert_commit(sid, self.cwd)
            ok = True
        except Exception as e:
            log.debug("%s revert failed, trying fork: %s", self.sid, e)
            with contextlib.suppress(Exception):
                await client.revert_clear(sid, self.cwd)
        if not ok:
            try:
                info = await client.fork(sid, self.cwd, mid)
                new_id = info.get("id")
                if not new_id:
                    raise RuntimeError("fork returned no session id")
                self.claude_ids[-1] = new_id
            except Exception as e:
                raise ValueError(f"Could not rewind in opencode: {e}") from e
        self.events = self.events[:idx]
        try:
            write_private(self.dir / "events.jsonl",
                          "".join(json.dumps(ev, default=str) + "\n"
                                  for ev in self.events))
        except OSError:
            pass
        self.last_msg = None
        self.context = None
        self.rewind_at = None
        self.emit({"kind": "rewound", "from_seq": seq, "prompts": len(prompts)})
        self.set_status("detached", "Rewound — send the edited prompt")
        self.save_meta()
        self.manager.schedule_sessions_update()
        return {"text": text, "images": [], "images_lost": images_lost,
                "prompts": len(prompts), "files": files}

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
            "cwd_missing": not proj.is_dir(),
            "project": proj.name or self.cwd,
            "incognito": False,
            "state": self.state,
            "detail": self.detail,
            "model": self.meta.get("model") or self.model,
            "context_tokens": ctx.get("total_tokens"),
            "mode": self.mode,
            "effort": "",
            "effort_live": None,
            "cost_usd": self.cost_usd,
            "context_pct": ctx.get("percentage"),
            "claude_session_id": self.claude_ids[-1] if self.claude_ids else None,
            "created_at": self.created_at,
            "last_active": self.last_active,
            "live": self.live or self.manager.terminal_open(self.sid),
            "terminal": self.manager.terminal_open(self.sid),
            "pending_permissions": len(self.pending),
            "rewind_pending": False,
            "last_msg": self.last_msg,
            "asks": self.asks,
            "usage": self.manager.usage or None,
            "backend": "opencode",
            "origin": getattr(self, "origin", None),
            "handoff_chars": len((getattr(self, "handoff_pending", None) or {}).get("digest") or ""),
        }


def _model_limits_from_providers(data: dict) -> dict[str, int]:
    """Map `provider/model` (and bare `model`) to the model's context window."""
    limits: dict[str, int] = {}
    for provider in data.get("providers") or []:
        pid = provider.get("id") or ""
        for mid, m in (provider.get("models") or {}).items():
            ctx = (m.get("limit") or {}).get("context")
            if isinstance(ctx, int) and ctx > 0:
                limits[f"{pid}/{mid}"] = ctx
                limits.setdefault(mid, ctx)
    return limits


def _models_from_providers(data: dict) -> list[dict]:
    models = []
    for provider in data.get("providers") or []:
        pid = provider.get("id") or ""
        for mid, m in (provider.get("models") or {}).items():
            value = f"{pid}/{mid}"
            if not valid_model(value, "opencode"):
                continue
            models.append({"value": value, "name": m.get("name") or mid,
                           "auto": False})
    # literal order, so the list does not follow the API's provider order
    models.sort(key=lambda m: m["value"])
    return models


async def available_models() -> list[dict]:
    async def run(client: OpencodeClient):
        return await client.providers(str(Path.home()))
    try:
        data = await _with_client(run)
    except Exception as e:
        log.debug("opencode providers: %s", e)
        return []
    return _models_from_providers(data)


# ---------- past sessions / projects (node_rpc) ----------

async def _with_client(fn):
    server = OpencodeServer.get()
    await server.ensure()
    client = server.new_client()
    try:
        return await fn(client)
    finally:
        await client.close()


ALL_SESSIONS_PAGE = 200
ALL_SESSIONS_MAX = 50 * ALL_SESSIONS_PAGE


async def all_sessions() -> list[dict]:
    """Every root session, paged: opencode caps one response, and a move
    or trash check must not miss history beyond that cap."""
    out: list[dict] = []
    start = 0
    while len(out) < ALL_SESSIONS_MAX:
        page = await _with_client(
            lambda c, start=start: c.sessions_all(ALL_SESSIONS_PAGE, start))
        out.extend(page)
        if len(page) < ALL_SESSIONS_PAGE:
            break
        start += ALL_SESSIONS_PAGE
    return out


def _under(path: str, root: Path) -> bool:
    try:
        here = Path(path)
        want = Path(os.path.realpath(root))
        return here.is_relative_to(root) or Path(os.path.realpath(here)).is_relative_to(want)
    except (OSError, ValueError):
        return False


async def has_sessions_under(path: str) -> bool:
    """Whether any opencode history belongs to `path` or a folder below it."""
    root = Path(path)
    try:
        infos = await all_sessions()
    except Exception as e:
        # moving the folder while we cannot see its sessions could orphan
        # them: make the caller refuse rather than guess
        log.warning("opencode session check for %s: %s", path, e)
        raise
    return any(not i.get("parentID")
               and _under(i.get("directory") or "", root) for i in infos)


def _past_item(info: dict) -> dict:
    directory = info.get("directory") or ""
    tokens = info.get("tokens") or {}
    model = info.get("model") or {}
    model_id = (f"{model.get('providerID')}/{model.get('id')}"
                if model.get("providerID") and model.get("id") else "")
    updated = (info.get("time") or {}).get("updated") or 0
    created = (info.get("time") or {}).get("created") or 0
    return {
        "session_id": info.get("id") or "",
        "summary": info.get("title") or "(untitled)",
        "first_prompt": "",
        "last_modified_ms": updated,
        "created_at_ms": created,
        "git_branch": None,
        "cwd": directory,
        "cwd_short": directory,
        "context_tokens": tokens.get("total") or 0,
        "model": model_id,
        "backend": "opencode",
    }


async def title_rows(cwd: str | None = None) -> list[dict]:
    """Past-session rows of every root session (of project `cwd` only, when
    given), for the name search (search.title_hits). Empty when the server
    cannot be asked."""
    try:
        infos = await all_sessions()
    except Exception as e:
        log.warning("opencode session titles: %s", e)
        return []
    want = os.path.realpath(cwd) if cwd else None
    return [_past_item(i) for i in infos
            if not i.get("parentID")
            and (want is None
                 or os.path.realpath(i.get("directory") or "") == want)]


async def recent_projects(limit: int = 40) -> list[dict]:
    async def run(client: OpencodeClient):
        return await client.sessions_all(200)
    try:
        infos = await _with_client(run)
    except Exception as e:
        log.warning("opencode recent projects: %s", e)
        return []
    counts: dict[str, int] = {}
    activity: dict[str, int] = {}
    for info in infos:
        if info.get("parentID"):
            continue
        cwd = info.get("directory") or ""
        if not cwd:
            continue
        counts[cwd] = counts.get(cwd, 0) + 1
        ts = (info.get("time") or {}).get("updated") or 0
        if ts > activity.get(cwd, 0):
            activity[cwd] = ts
    items = []
    for path, ts in activity.items():
        p = Path(path)
        items.append({"path": path, "name": p.name or path,
                      "parent": str(p.parent), "exists": p.is_dir(),
                      "last_active_ms": int(ts),
                      "session_count": counts.get(path, 0)})
    items.sort(key=lambda x: x["last_active_ms"], reverse=True)
    return items[:limit]


async def past_sessions(cwd: str, limit: int = 25, offset: int = 0,
                        pinned: list[str] | None = None) -> tuple[list[dict], bool]:
    async def run(client: OpencodeClient):
        return await client.sessions(cwd, limit + 1, start=offset)
    try:
        infos = await _with_client(run)
    except Exception as e:
        log.warning("opencode past sessions: %s", e)
        return [], False
    infos = [i for i in infos if not i.get("parentID")]
    more = len(infos) > limit
    infos = infos[:limit]
    seen = {i.get("id") for i in infos}
    for sid in pinned or []:
        if sid in seen:
            continue
        try:
            info = await _with_client(
                lambda c, sid=sid: c.get_session(sid, cwd))
        except Exception:
            continue
        if (info.get("directory") or cwd) == cwd:
            infos.append(info)
            seen.add(sid)
    return [_past_item(i) for i in infos], more


async def session_preview(session_id: str, cwd: str, tail: int = 12) -> list[dict]:
    async def run(client: OpencodeClient):
        return await client.messages(session_id, cwd)
    try:
        msgs = await _with_client(run)
    except Exception:
        return []
    out: list[dict] = []
    for m in msgs:
        role = (m.get("info") or {}).get("role")
        if role not in ("user", "assistant"):
            continue
        text = "\n".join(p.get("text") or "" for p in m.get("parts") or []
                         if p.get("type") == "text").strip()
        if text:
            out.append({"role": role, "text": text[:600]})
    return out[-tail:]


async def session_cwd(session_id: str, cwd: str) -> str | None:
    async def run(client: OpencodeClient):
        return await client.get_session(session_id, cwd)
    try:
        info = await _with_client(run)
    except Exception:
        return None
    found = info.get("directory") or ""
    if found and os.path.realpath(found) != os.path.realpath(cwd):
        return None
    return found or cwd


async def rename_session(session_id: str, title: str, cwd: str) -> None:
    async def run(client: OpencodeClient):
        return await client.update_session(session_id, cwd, {"title": title})
    await _with_client(run)
