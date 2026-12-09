"""The node: sessions, True View terminals, files and the rpc methods of
one clicker process on one Linux account (node_rpc.py), behind the hub-node
seam (link.py).

The hub calls in with the calling device's *view* — a JSON dict:

    {"id", "roots": None | [dirs],   # this node's share (scope.node_roots)
     "terminal", "files", "files_upload", "manage", "quiet_exempt",
     "stepup_ok", "confirmed"}       # passkeys are judged by the hub

and the node resolves `roots` against its own ceiling (allowed_roots). Each
browser connection is a *viewer* here (the hub registers it with the
device's view and updates it when the view changes); the node sends every
viewer its own session list and the events of the sessions it attached to,
filtered by that view. Session ids are this node's own; the hub adds the
node prefix (`node:sid`) on the way out and takes it off on the way in.

Nothing here imports main, auth or passkey: a node runs without them.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from . import files, login_watch, node_rpc, projtrash, sdk_update
from .backends import codex as codex_backend
from .config import NodeConfig
from .node_rpc import NodeCtx, RpcError
from .scope import Scope, device_scope
from .sessions import (BUSY_STATES, INCOGNITO_MODES, FolderBusy, RunnerLimit, SessionManager,
                       message_images, suggestion_paths)
from .quiet import mark_term_quiet
from .term_attach import attach_terminal
from .terminal import TerminalManager

log = logging.getLogger("clicker4ai.files")
TRASH_TICK_SECS = 60          # sessions a CLI `trash restore` put back
TRASH_SWEEP_SECS = 3600       # entries past projtrash.TRASH_DAYS
# Streaming fragments. They are broadcast live and never logged any more
# (`transient`), but a log written by an older build (opencode) holds one
# per token: replaying them redraws every answer token by token and eats the
# attach_tail budget, so an attach leaves them out.
STREAM_KINDS = ("delta", "thinking_delta", "text_open", "thinking_open")
# Events that ask the user something and wait for an answer. One whose
# request_id is no longer in runner.pending is a card that died unanswered
# (see the "stale" flag in NodeService.command).
CARD_KINDS = ("permission", "question", "plan_approval")

TERMINAL_DENIED = "True View is not enabled for this device"
TERMINAL_LOCKED = "True View is turned off on this node"
FILES_LOCKED = "files are turned off on this node"
UPLOAD_LOCKED = "upload is turned off on this node"
# While the hub's new code waits for the work under way (node_client.py):
# what is running can be watched, answered and stopped, nothing new starts
DRAINING = "this node restarts for an update once its sessions are done; try again then"
DRAIN_METHODS = {"sessions.create", "sessions.incognito", "sessions.rewind",
                 "sessions.handoff",
                 "sdk.install", "sdk.cli_update", "sdk.restart"}
DRAIN_COMMANDS = {"send", "btw", "compact", "clear", "refresh_context"}
TERM_DRAINING = "True View does not start while this node waits to restart for an update"
# rpc methods a node's owner can switch off (config "locks", config.py)
METHOD_LOCKS = {"files.list": ("files", FILES_LOCKED),
                "files.text": ("files", FILES_LOCKED),
                "sessions.incognito": ("incognito", "incognito chats are turned off "
                                                    "on this node"),
                "sdk.install": ("updates", "updates are turned off on this node"),
                "sdk.cli_update": ("updates", "updates are turned off on this node"),
                "sdk.restart": ("updates", "updates are turned off on this node")}
# True View is the full CLI with the user's tools and settings: it would give
# an incognito chat back everything its session leaves out (sessions.py)
INCOGNITO_DENIED = "True View is not available in an incognito chat"
STEPUP_DENIED = "Confirm with your passkey to open True View"


class Viewer:
    """One browser connection as this node sees it (main.WSConn on the
    hub): the device's view, the scope resolved from it and the sessions
    it is attached to. SessionManager pushes to it like to a connection."""

    def __init__(self, node: "NodeService", vid: str, view: dict, scope: Scope):
        self.node = node
        self.vid = vid
        self.view = view
        self.scope = scope
        self.subs: set[str] = set()

    def push(self, payload: dict) -> None:
        self.node.emit(self.vid, payload)

    def push_sessions(self, snaps: list[dict]) -> None:
        """Session list, limited to what this connection's device may see;
        `roots`: the folders it was made for (the hub keeps it for them)."""
        self.push({"type": "sessions", "roots": self.view.get("roots"),
                   "sessions": [s for s in snaps if self.scope.contains(s["cwd"])]})

    def error(self, sid: str, message: str, code: str | None = None,
              data: dict | None = None) -> None:
        """A refusal about one session: `ref_sid` tells the hub that `ref`
        is a session id, to be given the node prefix."""
        err = {"type": "error", "message": message, "ref": sid, "ref_sid": True}
        if code:
            err["code"] = code
        if data:
            err["data"] = data
        self.push(err)


def _suggestions_in_scope(runner, request_id: str, picked: list, scope: Scope) -> list:
    """Drop the "Always" suggestions that would open a path outside this
    device's folders for the rest of the session (an edit of ~/.bashrc
    offers the whole of ~). The one-off Allow still goes through; what was
    left out is said in the chat."""
    info = runner.pending_info.get(request_id)
    if info is None:
        return picked
    sugg = info["context"].suggestions or []
    kept, skipped = [], []
    for i in picked:
        if not (isinstance(i, int) and 0 <= i < len(sugg)):
            continue
        outside = [p for p in suggestion_paths(sugg[i], runner.cwd) if not scope.contains(p)]
        if outside:
            skipped += outside
        else:
            kept.append(i)
    if skipped:
        runner.notice("Always: left out access outside this device's folders ("
                      + ", ".join(sorted(set(skipped))) + ") — allowed once", "warn")
    return kept


async def _safe(coro, runner) -> None:
    try:
        await coro
    except Exception as e:
        with contextlib.suppress(Exception):
            runner.notice(f"Action failed: {e}", "error")


class _ViewTerm:
    """The TermTransport attach_terminal drives, over the hub's relay: every
    client message arrives with the device's current view, so a grant or
    folder taken away meanwhile ends the terminal (exit + close 4403) — the
    hub itself closes it for a device that is gone or locked."""

    def __init__(self, node: "NodeService", sid: str, relay, view: dict):
        self.node = node
        self.sid = sid
        self.relay = relay
        self.view = view   # as of the last message

    def quiet_refusal(self) -> str | None:
        """The hub's quiet-hours answer for this device (the view's
        "quiet"): it comes with every message and on its own whenever it
        changes, e.g. as the window opens."""
        q = self.view.get("quiet")
        return q if isinstance(q, str) and q else None

    async def send_bytes(self, data: bytes) -> None:
        await self.relay.send_bytes(data)

    async def send_json(self, obj: dict) -> None:
        await self.relay.send_json(obj)

    async def close(self, code: int = 1000) -> None:
        await self.relay.close(code)

    async def recv_json(self) -> dict | None:
        while True:
            item = await self.relay.recv_json()
            if item is None:
                return None
            view = item.get("view") or {}
            denial = self.node.terminal_denial(view, self.sid)
            if denial:
                with contextlib.suppress(Exception):
                    await self.relay.send_json({"type": "exit", "reason": denial})
                await self.relay.close(4403)
                return None
            self.view = view
            if item.get("msg") is not None:
                return item["msg"]
            # the quiet answer alone: it counts if this device typed last
            term = self.node.terms.get(self.sid)
            if term is not None and term.writer is self \
                    and term.writer_quiet != self.quiet_refusal():
                term.writer_quiet = self.quiet_refusal()
                mark_term_quiet(self.sid, term.writer_quiet)


class NodeService:
    def __init__(self, config: NodeConfig):
        self.config = config
        self.manager: SessionManager | None = None
        self.terms = TerminalManager()
        self.viewers: dict[str, Viewer] = {}
        # set by the link: delivers a viewer's push to the hub
        self.emit = lambda vid, payload: None
        self._tasks: list[asyncio.Task] = []
        # set by node_client while new code waits for the sessions to end
        self.draining = False

    # ---------- life ----------

    async def start(self, background: bool = True) -> None:
        m = self.manager = SessionManager(max_runners=self.config.max_runners)
        terms = self.terms
        m.on_delete = lambda sid: terms.close(sid, "Session deleted")
        m.terminal_open = lambda sid: terms.get(sid) is not None
        m.terminal_running = terms.running
        m.close_terminal = terms.close
        def _term_closed(sid: str) -> None:
            # a /login there would otherwise show only after the cache ages
            login_watch.forget()
            m.terminal_closed(sid)
        terms.on_exit = _term_closed
        sdk_update.WATCH.busy = self.busy
        if background:
            self._tasks = [asyncio.create_task(sdk_update.WATCH.loop()),
                           asyncio.create_task(sdk_update.WATCH.idle_restarter()),
                           asyncio.create_task(self._trash_loop())]

    async def _trash_loop(self) -> None:
        """Load the sessions a CLI restore brought back, and delete trash
        entries older than projtrash.TRASH_DAYS (checked hourly)."""
        last_sweep = 0.0
        loop = asyncio.get_running_loop()
        while True:
            try:
                sids = await asyncio.to_thread(projtrash.take_restored)
                if sids:
                    self.manager.load(sids)
                if loop.time() - last_sweep >= TRASH_SWEEP_SECS:
                    last_sweep = loop.time()
                    gone = await asyncio.to_thread(projtrash.sweep)
                    if gone:
                        logging.getLogger("clicker4ai").info(
                            "trash: deleted %d entries past %d days", len(gone),
                            projtrash.TRASH_DAYS)
            except Exception as e:
                logging.getLogger("clicker4ai").warning("trash sweep: %s", e)
            await asyncio.sleep(TRASH_TICK_SECS)

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        self.terms.close_all()
        if self.manager is not None:
            await self.manager.shutdown()

    def busy(self) -> int:
        """What a restart would interrupt: sessions in a turn (or waiting on
        a permission) and every open True View terminal, whose turn we
        cannot see."""
        m = self.manager
        return (sum(1 for r in m.runners.values() if r.state in BUSY_STATES or r.pending)
                + sum(1 for t in list(self.terms.terms.values()) if t.alive))

    def scope(self, view: dict) -> Scope:
        if "roots" not in view:
            # only an explicit None means every folder: a view that lost
            # the key gets none
            return Scope([])
        return device_scope(self.config.allowed_roots,
                            {"id": view.get("id"), "roots": view.get("roots")})

    # ---------- rpc ----------

    def locked(self, name: str) -> bool:
        return name in self.config.locks

    async def rpc(self, method: str, params: dict, view: dict) -> dict:
        lock = METHOD_LOCKS.get(method)
        if lock and self.locked(lock[0]):
            raise RpcError("forbidden", lock[1])
        if self.draining and method in DRAIN_METHODS:
            raise RpcError("node_draining", DRAINING)
        ctx = NodeCtx(view, self.scope(view))
        result = await node_rpc.dispatch(self.manager, self.config, ctx, method, params)
        if method == "state" and self.locked("incognito"):
            result = {**result, "can_incognito": False}
        return result

    # ---------- viewers ----------

    def open_viewer(self, vid: str, view: dict) -> None:
        v = self.viewers[vid] = Viewer(self, vid, view, self.scope(view))
        self.manager.conns.add(v)
        v.push_sessions(self.manager.snapshots())

    def update_viewer(self, vid: str, view: dict) -> None:
        v = self.viewers.get(vid)
        if v is not None:
            self._refresh(v, view)

    def close_viewer(self, vid: str) -> None:
        v = self.viewers.pop(vid, None)
        if v is not None:
            self.manager.conns.discard(v)

    def push_sessions(self, vid: str) -> None:
        v = self.viewers.get(vid)
        if v is not None:
            v.push_sessions(self.manager.snapshots())

    def _refresh(self, v: Viewer, view: dict) -> None:
        """The device's view may have changed (CLI devices set): new scope,
        and subscriptions outside it (or of deleted sessions) dropped."""
        m = self.manager
        v.view = view
        v.scope = self.scope(view)
        v.subs = {sid for sid in v.subs
                  if (r := m.get(sid)) is not None and v.scope.contains(r.cwd)}

    # ---------- session commands (the browser's /ws messages) ----------

    async def command(self, vid: str, msg: dict, view: dict) -> None:
        """One session command from a viewer. Quiet hours and the passkey
        step-up for "Always allow" are the hub's (main.handle_ws); what
        needs the session itself is here. Answers go through the viewer."""
        v = self.viewers.get(vid)
        if v is None:
            return
        self._refresh(v, view)
        m = self.manager
        scope = v.scope
        mtype = msg.get("type")
        sid = msg.get("session_id", "")
        runner = m.get(sid)
        if runner is not None and not scope.contains(runner.cwd):
            runner = None   # outside this device's scope: behave as if missing

        if mtype == "attach":
            if runner is None:
                v.error(sid, "no such session", "no_session")
                return
            runner.ensure_events_loaded()
            since = int(msg.get("since_seq") or 0)
            events = [e for e in runner.events
                      if (e.get("seq") or 0) > since
                      and e.get("kind") not in STREAM_KINDS]
            # A first attach (since_seq 0) on a long session sent the whole
            # log — megabytes of tool output — and the phone parsed and drew
            # every row before the chat was usable. Only the newest rows go;
            # the chat says how many older ones it left out. An incremental
            # attach (since_seq > 0) stays whole: it is already just the gap.
            hidden = 0
            tail = self.config.attach_tail   # config.json "attach_tail"
            if since <= 0 and len(events) > tail:
                hidden = len(events) - tail
                events = events[-tail:]
            # A card whose request is no longer waiting is dead: the turn was
            # interrupted or the process ended before it was answered, and
            # the matching permission_resolved never got written (older
            # builds did not write one). `pending` is the live truth — empty
            # after any restart — so the chat can draw those as expired
            # instead of asking again. A new dict: runner.events must not be
            # touched, they are the log this attach is reading.
            live = set(runner.pending)
            events = [
                {**e, "stale": True}
                if e.get("kind") in CARD_KINDS and e.get("request_id")
                and e.get("request_id") not in live else e
                for e in events
            ]
            v.subs.add(sid)
            v.push({
                "type": "attached", "session_id": sid,
                "snapshot": runner.snapshot(),
                "status": {"state": runner.state, "detail": runner.detail,
                           "asks": runner.asks},
                "context": runner.context,
                "meta": runner.meta,
                "events": events,
                "hidden": hidden,
                "btw": runner.btw,
            })
            return

        if mtype == "detach":
            v.subs.discard(sid)
            return

        if mtype == "seen":
            # the chat is on screen: its question has been read, on every device
            if runner is not None:
                runner.set_asks(False)
            return

        if runner is None:
            v.error(sid, "no such session", "no_session")
            return

        if self.draining and mtype in DRAIN_COMMANDS:
            v.error(sid, DRAINING, "node_draining")
            return

        images: list[dict] = []
        if mtype == "send":
            # checked before anything below acts on the message
            try:
                images = message_images(msg.get("images"))
            except ValueError as e:
                v.error(sid, str(e), "bad_images")
                return
            # Codex has no "/" commands beyond the few app-server offers
            # (codex.SLASH_COMMANDS): "/init" would reach the model as plain
            # text, so it is refused and the app puts the message back
            if runner.backend == "codex":
                name = codex_backend.slash_name(msg.get("text", ""))
                if name and not codex_backend.is_slash_command(name):
                    v.error(sid, f"Codex has no /{name} command", "unknown_command")
                    return

        if mtype in ("send", "compact", "clear") and runner._term_opening:
            # a True View terminal is starting and nothing is there to close
            # yet: resuming now would put a second process on the transcript
            v.error(sid, "True View is opening — try again in a moment", "term_opening")
            return

        if mtype in ("send", "compact", "clear") and runner.backend == "claude" \
                and not runner.incognito \
                and (runner.client is None or mtype == "clear"):
            # a `claude` process starts here (clear always restarts it): a
            # folder with project settings needs the device's trust first
            try:
                await node_rpc.check_trust(runner.cwd)
            except RpcError as err:
                v.error(sid, err.message, err.code, err.data)
                return

        if mtype in ("send", "compact", "clear"):
            # The chat is taking the session back — a live True View terminal
            # would be left behind the transcript, so close it first, and let
            # its `claude` finish (also one closed by a stop just before):
            # two processes must never resume one transcript.
            self.terms.close(sid, "Continued from the app")
            await self.terms.wait_closed(sid)

        if mtype == "send":
            # a message to a stopped session restarts it, so the limit applies
            # here too — answer with the same candidate list the app knows
            try:
                await m.make_room(runner)
            except RunnerLimit as e:
                err = node_rpc.runner_limit_error(e, scope)
                v.error(sid, err.message, err.code, err.data)
                return
            except FolderBusy as e:
                v.error(sid, str(e), "folder_busy")
                return
            asyncio.create_task(_safe(runner.send(msg.get("text", ""), images), runner))
        elif mtype == "interrupt":
            asyncio.create_task(_safe(runner.interrupt(), runner))
        elif mtype == "permission":
            if msg.get("apply_suggestions"):
                msg = {**msg, "apply_suggestions": _suggestions_in_scope(
                    runner, msg.get("request_id", ""), msg["apply_suggestions"], scope)}
            rid = msg.get("request_id", "")
            ok = runner.respond_permission(rid, msg)
            if not ok:
                # the card is dead (the turn was interrupted, the process
                # ended, or a restart dropped the wait): close it on the
                # screen too, or it stays a button that does nothing. No
                # seq, so nothing new goes into events.jsonl for it.
                v.push({"type": "event", "session_id": sid,
                        "ev": {"kind": "permission_resolved", "request_id": rid,
                               "behavior": "deny", "note": "no longer pending"}})
                v.push({"type": "error",
                        "message": "permission request no longer pending"})
        elif mtype == "clear":
            asyncio.create_task(_safe(runner.clear(), runner))
        elif mtype == "compact":
            asyncio.create_task(_safe(runner.compact(msg.get("instructions", "")), runner))
        elif mtype == "set_model":
            asyncio.create_task(_safe(runner.set_model(msg.get("model", "default")), runner))
        elif mtype == "set_effort":
            asyncio.create_task(_safe(runner.set_effort(str(msg.get("effort") or "")), runner))
        elif mtype == "set_mode":
            if runner.incognito and msg.get("mode") not in INCOGNITO_MODES:
                # plan mode would wait for ExitPlanMode, which an incognito chat
                # does not have; acceptEdits has nothing to accept
                v.error(sid, "an incognito chat runs in the default or auto "
                             "permission mode")
                return
            asyncio.create_task(_safe(runner.set_mode(msg.get("mode", "default")), runner))
        elif mtype == "btw":
            # a side question reads the transcript and leaves the session (and
            # a True View terminal on it) alone
            try:
                runner.ask_btw(str(msg.get("question") or ""))
            except ValueError as e:
                v.error(sid, str(e))
        elif mtype == "btw_clear":
            runner.clear_btw()
        elif mtype == "refresh_context":
            asyncio.create_task(_safe(runner.refresh_context(), runner))

    # ---------- True View ----------

    def terminal_denial(self, view: dict, sid: str) -> str | None:
        """Why this device may not use the session's True View, or None.
        The passkey confirmation is not checked here: it guards starting a
        terminal only (see terminal()), so a terminal already open is not
        torn down when the elevation expires."""
        runner = self.manager.get(sid)
        if runner is None:
            return "No such session"
        if self.locked("terminal"):
            return TERMINAL_LOCKED
        if runner.incognito:
            return INCOGNITO_DENIED
        if not view.get("terminal"):
            return TERMINAL_DENIED
        if not self.scope(view).contains(runner.cwd):
            return "No such session"
        return None

    async def terminal(self, sid: str, view: dict, relay) -> None:
        """Attach one client (the hub's relay) to the session's PTY; returns
        when the client leg is gone. True View is a real shell: a passkey
        device confirms before starting a new terminal process, not before
        joining one that already runs (switching between open terminals asks
        nothing; the device's idle lock guards those)."""
        denial = self.terminal_denial(view, sid)
        if denial:
            with contextlib.suppress(Exception):
                await relay.send_json({"type": "exit", "reason": denial})
                await relay.close()
            return
        # draining (node_client): a running terminal can be joined, to watch
        # its turn or close it, but none starts
        spawn_denial = (TERM_DRAINING if self.draining
                        else None if view.get("stepup_ok") else STEPUP_DENIED)
        await attach_terminal(self.manager, self.terms, sid,
                              _ViewTerm(self, sid, relay, view), spawn_denial=spawn_denial)

    # ---------- files and images ----------

    def download(self, view: dict, path: str) -> dict:
        """One file for /api/files/raw: where it is and how to send it."""
        if not files.can_view(view):
            raise RpcError("forbidden", "this device may not browse files "
                                        "(devices set --files on the server)")
        if self.locked("files"):
            raise RpcError("forbidden", FILES_LOCKED)
        try:
            p = files.jail(path, self.scope(view))
        except files.FilesError as e:
            raise RpcError(e.code, e.message) from None
        if not p.is_file():
            raise RpcError("not_found", "no such file")
        return {"path": str(p), "name": p.name, "media_type": files.image_type(p)}

    async def upload(self, view: dict, dir: str, name: str, chunks) -> dict:
        """`chunks` (async bytes) → dir/name. An existing name is refused
        before any byte is read."""
        if self.draining:
            raise RpcError("node_draining", DRAINING)
        if not files.can_upload(view):
            raise RpcError("forbidden", "this device may not upload "
                                        "(devices set --files-upload on the server)")
        if self.locked("files") or self.locked("upload"):
            raise RpcError("forbidden", UPLOAD_LOCKED)
        try:
            target = await asyncio.to_thread(files.upload_target, dir, name,
                                             self.scope(view))
            up = await asyncio.to_thread(files.Upload, target)
        except files.FilesError as e:
            raise RpcError(e.code, e.message) from None
        except OSError as e:
            raise RpcError("bad_request", e.strerror or "cannot write here") from None
        try:
            async for chunk in chunks:
                await asyncio.to_thread(up.write, chunk)
            await asyncio.to_thread(up.finish)
        except files.FilesError as e:
            up.abort()
            raise RpcError(e.code, e.message) from None
        except BaseException:
            up.abort()
            raise
        log.info("upload %s (%d bytes) by device %s", target, up.size, view.get("id"))
        return {"ok": True, "path": str(target), "size": up.size}

    async def session_image(self, view: dict, sid: str, image_id: str,
                            seq: int, i: int) -> tuple[str, bytes]:
        """An image sent in one of the session's messages, read back from
        its transcripts: by its hash (a message read from the transcript),
        else by position — image `i` of the user_text event `seq` (one the
        app sent: `claude` stores a re-encoded copy)."""
        runner = self.manager.get(sid)
        if runner is None or not self.scope(view).contains(runner.cwd):
            raise RpcError("not_found", "no such session")
        ev = None
        if seq:
            runner.ensure_events_loaded()
            ev = next((e for e in runner.events
                       if e.get("seq") == seq and e.get("kind") == "user_text"), None)
        found = await runner.sent_image(ev, i, image_id)
        if found is None:
            raise RpcError("not_found", "image not found")
        return found

    async def session_text(self, view: dict, sid: str, seq: int) -> str:
        """The whole text of the user message `seq`, which the chat shows
        clipped, read back from the session's transcripts."""
        runner = self.manager.get(sid)
        if runner is None or not self.scope(view).contains(runner.cwd):
            raise RpcError("not_found", "no such session")
        runner.ensure_events_loaded()
        ev = next((e for e in runner.events
                   if e.get("seq") == seq and e.get("kind") == "user_text"), None)
        text = await runner.sent_text(ev) if ev is not None else None
        if text is None:
            raise RpcError("not_found", "message not found in the transcript")
        return text

    # ---------- devices ----------

    async def device_gone(self, device_id: str) -> None:
        """A device signed out or was revoked on the hub: its incognito
        chat here goes at once."""
        await self.manager.erase_owner(device_id)

    async def incognito_sweep(self, known: list[str]) -> None:
        await self.manager.incognito_sweep(set(known))
