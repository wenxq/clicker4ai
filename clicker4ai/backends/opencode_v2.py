"""opencode 2.x on the shape the opencode backend was written for.

`OpencodeRunner` and the past-session helpers in opencode.py read the 1.x
API: `/session` routes, `{info, parts}` messages, `{type, properties}` events.
opencode 2.x serves the same things under `/api` with other bodies, cursors
instead of offsets, basic auth and a different event vocabulary
(`session.text.delta`, `session.tool.called`, `form.created`, ...).

`V2Client` is a drop-in for `OpencodeClient`: every method takes what the
1.x method takes and returns what the 1.x method returned, and `events()`
yields 1.x events (`EventTranslator`). The runner above it stays as it is.
Shapes here were read off a live opencode 2.4.3; see scripts/opencode_v2_test.py.
"""

from __future__ import annotations

import contextlib
import json
import time
from typing import Any, AsyncIterator
from urllib.parse import quote

import httpx

from .opencode import (
    OpencodeClient,
    agent_for_mode,
    model_ref,
    permission_ruleset,
)

# 1.x action names that 2.x calls something else (2.x has one "edit" action
# for every file write, and "shell" for what 1.x called "bash")
_ACTION_V2 = {"bash": "shell", "write": "edit", "patch": "edit"}
_USER = "opencode"
_PAGE = 200            # rows asked of a list per request
_LIST_MAX = 10000      # a list is never followed past this many rows
_TOOL_STATUS = {"completed": "completed", "error": "error", "failed": "error"}
# non-chat model kinds, left out of the model picker
_NOT_CHAT = {"image", "video", "realtime", "embedding", "transcription"}


def v2_permissions(rules: list[dict]) -> list[dict]:
    """1.x `{permission, pattern, action}` rules as 2.x `{action, resource,
    effect}`, in the same order (the later rule wins, as before)."""
    out: list[dict] = []
    for rule in rules or []:
        item = {"action": _ACTION_V2.get(rule.get("permission"), rule.get("permission")),
                "resource": rule.get("pattern") or "*",
                "effect": rule.get("action")}
        if item not in out:
            out.append(item)
    return out


def _total(tokens: dict) -> int:
    cache = tokens.get("cache") or {}
    return sum(int(x or 0) for x in (tokens.get("input"), tokens.get("output"),
                                     tokens.get("reasoning"), cache.get("read"),
                                     cache.get("write")))


def _with_total(tokens: dict | None) -> dict:
    tokens = dict(tokens or {})
    tokens["total"] = _total(tokens)
    return tokens


def v1_session(d: dict) -> dict:
    """A 2.x session as the 1.x session info the callers read."""
    out: dict[str, Any] = {
        "id": d.get("id"),
        "title": d.get("title") or "",
        "directory": (d.get("location") or {}).get("directory") or "",
        "time": d.get("time") or {},
        "cost": d.get("cost"),
        "tokens": _with_total(d.get("tokens")),
    }
    if d.get("parentID"):
        out["parentID"] = d["parentID"]
    model = d.get("model") or {}
    if model.get("id"):
        out["model"] = {"id": model.get("id"), "providerID": model.get("providerID")}
    return out


def _text_of(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(str(x.get("text") or "") for x in content
                         if isinstance(x, dict) and x.get("type") == "text")
    return str(content or "")


def _v1_tool_part(call_id: str, name: str, state: dict, mid: str, sid: str) -> dict:
    status = _TOOL_STATUS.get(state.get("status") or "", "running")
    out: dict[str, Any] = {"status": status, "input": state.get("input") or {}}
    if status == "completed":
        out["output"] = _text_of(state.get("content"))
    elif status == "error":
        err = state.get("error")
        out["error"] = (err.get("message") if isinstance(err, dict) else err) or ""
        out["output"] = _text_of(state.get("content"))
    return {"type": "tool", "id": call_id, "callID": call_id, "tool": name,
            "messageID": mid, "sessionID": sid, "state": out}


def v1_messages(items: list[dict], sid: str = "") -> list[dict]:
    """2.x message rows (oldest first) as 1.x `{info, parts}`. Only what the
    chat shows is kept: the user's prompts and the assistant's text,
    reasoning and tool calls."""
    out: list[dict] = []
    for m in items or []:
        mid = m.get("id") or ""
        created = (m.get("time") or {}).get("created")
        if m.get("type") == "user":
            out.append({
                "info": {"id": mid, "role": "user", "sessionID": sid,
                         "time": {"created": created}},
                "parts": [{"type": "text", "id": f"{mid}:text", "messageID": mid,
                           "sessionID": sid, "text": m.get("text") or ""}]})
        elif m.get("type") == "assistant":
            model = m.get("model") or {}
            info = {"id": mid, "role": "assistant", "sessionID": sid,
                    "time": m.get("time") or {},
                    "tokens": _with_total(m.get("tokens")),
                    "modelID": model.get("id"), "providerID": model.get("providerID"),
                    "cost": m.get("cost")}
            parts: list[dict] = []
            for i, c in enumerate(m.get("content") or []):
                kind = c.get("type")
                if kind in ("text", "reasoning"):
                    parts.append({"type": kind, "id": f"{mid}:{kind}:{i}",
                                  "messageID": mid, "sessionID": sid,
                                  "text": c.get("text") or ""})
                elif kind == "tool":
                    parts.append(_v1_tool_part(c.get("id") or "", c.get("name") or "",
                                               c.get("state") or {}, mid, sid))
            out.append({"info": info, "parts": parts})
    return out


class EventTranslator:
    """2.x events to the 1.x events `OpencodeRunner._handle_oc` understands.

    It remembers what a later event needs from an earlier one: a tool's name
    (only `session.tool.input.started` carries it), the model of a step, and
    for a permission or form request which session it belongs to (the reply
    route needs the session, the 1.x reply call does not pass it)."""

    def __init__(self) -> None:
        self.tools: dict[str, str] = {}
        self.models: dict[str, dict] = {}
        self.req_session: dict[str, str] = {}
        self.forms: dict[str, list[dict]] = {}

    @staticmethod
    def _part_id(d: dict, kind: str) -> str:
        return f"{d.get('assistantMessageID')}:{kind}:{d.get('ordinal', 0)}"

    @staticmethod
    def _ev(typ: str, **props: Any) -> dict:
        return {"type": typ, "properties": props}

    @staticmethod
    def _error_text(err: Any) -> str:
        if isinstance(err, dict):
            return str(err.get("message") or err.get("type") or "error")
        return str(err or "error")

    def translate(self, ev: dict) -> list[dict]:
        typ = ev.get("type") or ""
        d = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        sid = d.get("sessionID")
        mk = self._ev
        if typ == "session.inbox.enqueued":
            item = d.get("item") or {}
            text = (item.get("payload") or {}).get("text")
            if item.get("type") != "user" or not text:
                return []
            mid = d.get("inboxID") or ""
            return [mk("message.updated", info={"id": mid, "role": "user", "sessionID": sid}),
                    mk("message.part.updated", part={
                        "type": "text", "id": f"{mid}:text", "messageID": mid,
                        "sessionID": sid, "text": text})]
        if typ == "session.execution.started":
            return [mk("session.status", sessionID=sid, status={"type": "busy"})]
        if typ in ("session.execution.succeeded", "session.execution.interrupted"):
            return [mk("session.idle", sessionID=sid)]
        if typ == "session.execution.failed":
            return [mk("session.error", sessionID=sid, error=self._error_text(d.get("error")))]
        if typ == "session.deleted":
            return [mk("session.error", sessionID=sid, error="session not found (deleted)")]
        if typ == "session.step.started":
            amid = d.get("assistantMessageID") or ""
            self.models[amid] = d.get("model") or {}
            return [mk("message.updated", info={"id": amid, "role": "assistant", "sessionID": sid}),
                    mk("message.part.updated", part={
                        "type": "step-start", "messageID": amid, "sessionID": sid})]
        if typ == "session.step.ended":
            amid = d.get("assistantMessageID") or ""
            model = self.models.get(amid) or {}
            return [mk("message.updated", info={
                "id": amid, "role": "assistant", "sessionID": sid,
                "time": {"completed": int(time.time() * 1000)},
                "tokens": _with_total(d.get("tokens")),
                "modelID": model.get("id"), "providerID": model.get("providerID")})]
        if typ in ("session.text.started", "session.reasoning.started"):
            kind = "text" if "text" in typ else "reasoning"
            return [mk("message.part.updated", part={
                "type": kind, "id": self._part_id(d, kind),
                "messageID": d.get("assistantMessageID"),
                "sessionID": sid, "text": ""})]
        if typ in ("session.text.delta", "session.reasoning.delta"):
            kind = "text" if "text" in typ else "reasoning"
            return [mk("message.part.delta", sessionID=sid,
                       messageID=d.get("assistantMessageID"),
                       partID=self._part_id(d, kind), field=kind,
                       delta=d.get("delta") or "")]
        if typ in ("session.text.ended", "session.reasoning.ended"):
            kind = "text" if "text" in typ else "reasoning"
            return [mk("message.part.updated", part={
                "type": kind, "id": self._part_id(d, kind),
                "messageID": d.get("assistantMessageID"),
                "sessionID": sid, "text": d.get("text") or "",
                "time": {"end": int(time.time() * 1000)}})]
        if typ == "session.tool.input.started":
            self.tools[d.get("id") or ""] = d.get("name") or ""
            return []
        if typ in ("session.tool.called", "session.tool.success", "session.tool.failed"):
            cid = d.get("id") or ""
            name = self.tools.get(cid) or ""
            state: dict[str, Any] = {"input": d.get("input") or {}}
            if typ == "session.tool.called":
                state["status"] = "running"
            elif typ == "session.tool.success":
                state.update(status="completed", content=d.get("content"))
            else:
                state.update(status="error", error=d.get("error"), content=d.get("content"))
            part = _v1_tool_part(cid, name, state, d.get("assistantMessageID") or "", sid or "")
            # success and failure carry no input: the card already has it
            if typ != "session.tool.called":
                part["state"].pop("input", None)
            return [mk("message.part.updated", part=part)]
        if typ == "permission.asked":
            rid = d.get("id") or ""
            if rid and sid:
                self.req_session[rid] = sid
            return [mk("permission.asked", id=rid, sessionID=sid, permission=d.get("action"),
                       patterns=d.get("resources") or [], metadata=d.get("metadata"))]
        if typ == "permission.replied":
            return [mk("permission.replied", sessionID=sid, requestID=d.get("requestID"),
                       reply=d.get("reply"))]
        if typ == "form.created":
            return self._form_asked(d.get("form") or {})
        if typ in ("form.replied", "form.cancelled"):
            self.forms.pop(d.get("id") or "", None)
            return [mk("permission.replied", sessionID=sid, requestID=d.get("id"),
                       reply="reject" if typ == "form.cancelled" else "once")]
        if typ == "session.compaction.ended":
            return [mk("session.compacted", sessionID=sid)]
        if typ == "session.compaction.failed":
            return [mk("session.error", sessionID=sid,
                       error="compaction failed: " + self._error_text(d.get("error")))]
        return []

    def _form_asked(self, form: dict) -> list[dict]:
        fid, sid = form.get("id") or "", form.get("sessionID")
        fields = [f for f in form.get("fields") or [] if f.get("type") != "external"]
        if not fid or not fields:
            return []
        if sid:
            self.req_session[fid] = sid
        self.forms[fid] = fields
        questions = []
        for f in fields:
            options = [{"label": o.get("label") or o.get("value") or "",
                        "description": o.get("description") or ""}
                       for o in f.get("options") or []]
            if f.get("type") == "boolean":
                options = [{"label": "Yes", "description": ""},
                           {"label": "No", "description": ""}]
            questions.append({"question": f.get("title") or form.get("title") or "",
                              "header": (form.get("title") or "")[:30],
                              "options": options,
                              "multiple": f.get("type") == "multiselect"})
        return [self._ev("question.asked", id=fid, sessionID=sid, questions=questions)]

    def form_answer(self, fid: str, answers: list[list[str]]) -> dict:
        """The 2.x `answer` object for what the user picked, by question order
        (a picked label is mapped to its option value; free text stays)."""
        out: dict[str, Any] = {}
        for i, f in enumerate(self.forms.get(fid) or []):
            picked = answers[i] if i < len(answers) else []
            by_label = {(o.get("label") or o.get("value")): o.get("value")
                        for o in f.get("options") or []}
            values = [by_label.get(p, p) for p in picked]
            kind = f.get("type")
            if kind == "multiselect":
                out[f["key"]] = values
            elif kind == "boolean":
                out[f["key"]] = bool(picked) and picked[0].lower() in ("yes", "true")
            elif kind in ("number", "integer"):
                with contextlib.suppress(ValueError, IndexError):
                    out[f["key"]] = int(values[0]) if kind == "integer" else float(values[0])
            else:
                out[f["key"]] = values[0] if values else ""
        return out


class V2Client(OpencodeClient):
    """`OpencodeClient` for an opencode 2.x server (see the module docstring)."""

    def __init__(self, url: str, password: str) -> None:
        super().__init__(url, auth=(_USER, password))
        self.tr = EventTranslator()
        # (model, agent) last set on a session, so a prompt only re-sends
        # them when the chat changed one
        self._applied: dict[str, tuple[str, str]] = {}

    @staticmethod
    def _scope(cwd: str | None) -> dict[str, str]:
        # the directory a request runs in (providers, commands); percent-
        # encoded because a header cannot carry a non-latin-1 path
        return {"x-opencode-directory": quote(cwd, safe="/")} if cwd else {}

    async def _v2(self, method: str, path: str, *, cwd: str | None = None,
                  params: dict | None = None, body: dict | None = None) -> Any:
        resp = await self.http.request(method, path, params=params, json=body,
                                       headers=self._scope(cwd))
        resp.raise_for_status()
        if resp.status_code == 204 or not resp.content:
            return None
        return resp.json()

    async def _data(self, method: str, path: str, **kw: Any) -> Any:
        out = await self._v2(method, path, **kw)
        return (out or {}).get("data") if isinstance(out, dict) else out

    async def _rows(self, path: str, params: dict, limit: int, start: int) -> list[dict]:
        """Rows `start`..`start + limit` of a cursor-paged list: the pages
        before `start` are read and dropped (2.x pages by cursor only)."""
        rows: list[dict] = []
        want = min(start + limit, _LIST_MAX)
        cursor = ""
        while len(rows) < want:
            q = {**params, "limit": min(want - len(rows), _PAGE)}
            if cursor:
                # the cursor already encodes the order: sending both is a 400
                q.pop("order", None)
                q["cursor"] = cursor
            page = await self._v2("GET", path, params=q) or {}
            got = page.get("data") or []
            rows.extend(got)
            cursor = (page.get("cursor") or {}).get("next") or ""
            if not got or not cursor:
                break
        return rows[start:start + limit]

    # -- sessions --
    async def create_session(self, cwd: str, title: str, model: str,
                             mode: str) -> dict:
        body: dict[str, Any] = {
            "title": title or "New session",
            "agent": agent_for_mode(mode),
            "permissions": v2_permissions(permission_ruleset(mode)),
            "location": {"directory": cwd},
        }
        if model and model != "default":
            body["model"] = model_ref(model, session=True)
        info = v1_session(await self._data("POST", "/api/session", body=body))
        self._applied[info["id"]] = (model if model != "default" else "",
                                     agent_for_mode(mode))
        return info

    async def get_session(self, sid: str, cwd: str) -> dict:
        return v1_session(await self._data("GET", f"/api/session/{sid}"))

    async def update_session(self, sid: str, cwd: str, body: dict) -> dict:
        patch: dict[str, Any] = {}
        if "title" in body:
            patch["title"] = body["title"]
        if "permission" in body:
            patch["permissions"] = v2_permissions(body["permission"])
        await self._v2("PATCH", f"/api/session/{sid}", body=patch)
        return {}

    async def delete_session(self, sid: str, cwd: str) -> None:
        await self._v2("DELETE", f"/api/session/{sid}")

    async def _sync(self, sid: str, model: str, mode: str) -> None:
        """Make the session use the chat's model and agent: 2.x takes them on
        the session, not on each prompt."""
        want = (model if model and model != "default" else "", agent_for_mode(mode))
        have = self._applied.get(sid)
        if have == want:
            return
        if want[0] and (have is None or have[0] != want[0]):
            await self._v2("POST", f"/api/session/{sid}/model",
                           body={"model": model_ref(want[0], session=True)})
        if have is None or have[1] != want[1]:
            await self._v2("POST", f"/api/session/{sid}/agent", body={"agent": want[1]})
        self._applied[sid] = want

    async def prompt(self, sid: str, cwd: str, text: str, images: list[dict],
                     model: str, mode: str, message_id: str) -> None:
        await self._sync(sid, model, mode)
        files = []
        for img in images:
            media = (img.get("source") or {}).get("media_type") or "image/png"
            data = (img.get("source") or {}).get("data") or ""
            files.append({"uri": f"data:{media};base64,{data}", "name": "image"})
        body: dict[str, Any] = {"id": message_id, "text": text}
        if files:
            body["files"] = files
        await self._v2("POST", f"/api/session/{sid}/prompt", body=body)

    async def command(self, sid: str, cwd: str, command: str, args: str,
                      model: str, mode: str, message_id: str | None = None) -> None:
        await self._sync(sid, model, mode)
        await self._v2("POST", f"/api/session/{sid}/command",
                       body={"name": command, "text": args})

    async def abort(self, sid: str, cwd: str) -> None:
        await self._v2("POST", f"/api/session/{sid}/interrupt")

    async def fork(self, sid: str, cwd: str, message_id: str | None) -> dict:
        body = {"before": message_id} if message_id else {}
        return v1_session(await self._data("POST", f"/api/session/{sid}/fork", body=body))

    async def revert_stage(self, sid: str, cwd: str, message_id: str) -> Any:
        return await self._v2("POST", f"/api/session/{sid}/revert/stage",
                              body={"messageID": message_id, "files": False})

    async def revert_commit(self, sid: str, cwd: str) -> Any:
        return await self._v2("POST", f"/api/session/{sid}/revert/commit")

    async def revert_clear(self, sid: str, cwd: str) -> None:
        await self._v2("DELETE", f"/api/session/{sid}/revert")

    async def summarize(self, sid: str, cwd: str, model: str) -> None:
        await self._v2("POST", f"/api/session/{sid}/compact", body={})

    async def messages(self, sid: str, cwd: str,
                       limit: int | None = None) -> list[dict]:
        if limit:
            page = await self._v2("GET", f"/api/session/{sid}/message",
                                  params={"limit": limit, "order": "desc"}) or {}
            items = list(reversed(page.get("data") or []))
        else:
            items = await self._rows(f"/api/session/{sid}/message",
                                     {"order": "asc"}, _LIST_MAX, 0)
        return v1_messages(items, sid)

    async def sessions(self, cwd: str, limit: int = 50, start: int = 0) -> list[dict]:
        rows = await self._rows("/api/session", {"directory": cwd}, limit, start)
        return [v1_session(r) for r in rows]

    async def sessions_all(self, limit: int = 200, start: int = 0) -> list[dict]:
        rows = await self._rows("/api/session", {}, limit, start)
        return [v1_session(r) for r in rows]

    # -- catalogs --
    async def commands(self, cwd: str) -> list[dict]:
        rows = await self._data("GET", "/api/command", cwd=cwd) or []
        return [{"name": c.get("name"), "description": c.get("description") or "",
                 "argumentHint": ""} for c in rows]

    async def providers(self, cwd: str) -> dict:
        """`{providers: [{id, models: {id: {name, limit}}}]}` as 1.x listed
        them, built from the flat model list."""
        rows = await self._data("GET", "/api/model", cwd=cwd) or []
        providers: dict[str, dict] = {}
        for m in rows:
            if m.get("type") in _NOT_CHAT or m.get("enabled") is False:
                continue
            pid = m.get("providerID") or ""
            entry = providers.setdefault(pid, {"id": pid, "models": {}})
            entry["models"][m.get("modelID") or ""] = {
                "name": m.get("name") or m.get("modelID"),
                "limit": {"context": (m.get("limit") or {}).get("context")}}
        return {"providers": list(providers.values())}

    # -- requests the user answers --
    def _session_of(self, request_id: str) -> str:
        sid = self.tr.req_session.get(request_id)
        if not sid:
            raise RuntimeError(f"unknown opencode request {request_id}")
        return sid

    async def permission_reply(self, request_id: str, cwd: str, reply: str,
                               message: str = "") -> None:
        body: dict[str, Any] = {"decision": reply}
        if message:
            body["message"] = message
        sid = self._session_of(request_id)
        await self._v2("POST", f"/api/session/{sid}/permission/{request_id}/reply",
                       body=body)

    async def question_reply(self, request_id: str, cwd: str,
                             answers: list[list[str]]) -> None:
        sid = self._session_of(request_id)
        await self._v2("POST", f"/api/session/{sid}/form/{request_id}/reply",
                       body={"answer": self.tr.form_answer(request_id, answers)})

    # -- events --
    async def events(self, cwd: str) -> AsyncIterator[dict]:
        """The `/api/event` stream, as 1.x events. One stream carries every
        session of the server; the runner keeps the ones it owns."""
        timeout = httpx.Timeout(connect=10.0, read=None, write=10.0, pool=10.0)
        async with self.http.stream("GET", "/api/event", timeout=timeout) as resp:
            resp.raise_for_status()
            data: list[str] = []
            async for line in resp.aiter_lines():
                if line == "":
                    if data:
                        raw = "\n".join(data)
                        data.clear()
                        with contextlib.suppress(json.JSONDecodeError):
                            for ev in self.tr.translate(json.loads(raw)):
                                yield ev
                    continue
                if line.startswith("data:"):
                    data.append(line[5:].lstrip())
