"""A permission card that nobody answered must not come back as a live card.

When a turn is interrupted (or the process ends, or the session is stopped)
with an approval card open, the card's `permission` event is already in
events.jsonl. The matching `permission_resolved` used to be written only by
the awaiting coroutine, which never runs again in those paths — so every
later attach drew the card again and asked for Allow.

Two guarantees are pinned here:

1. `_fail_pending` writes the `permission_resolved` itself, once per id.
2. An attach marks a card `stale` when its request_id is no longer in
   `runner.pending` — which covers the history written before the fix,
   without rewriting events.jsonl.

Builds a throwaway CLAUDE_CONFIG_DIR under e2e_test/ (removed at exit), so
the live ~/.claude is never read. No `claude` process, no server.

    timeout -s KILL 300 .venv/bin/python scripts/stale_card_test.py
"""

import asyncio
import atexit
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import ROOT, TEST_ROOT, isolate  # noqa: E402

# environment first: clicker4ai reads it at import (config.CLAUDE_DIR)
isolate("stalecard")
base = Path(tempfile.mkdtemp(prefix="c4ai-stalecard-claude-", dir=TEST_ROOT))
atexit.register(shutil.rmtree, base, True)
os.environ["CLAUDE_CONFIG_DIR"] = str(base / "claude")

from clicker4ai import node as node_mod  # noqa: E402
from clicker4ai.config import NodeConfig  # noqa: E402
from clicker4ai.scope import Scope  # noqa: E402
from clicker4ai.sessions import SessionManager  # noqa: E402

fails = 0


def ok(cond: bool, msg: str) -> None:
    global fails
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails += 1


cwd = (base / "work" / "proj").resolve()
cwd.mkdir(parents=True)
CID = "00000000-0000-4000-8000-000000000001"
folder = base / "claude" / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(cwd))
folder.mkdir(parents=True)
(folder / f"{CID}.jsonl").write_text("")


class FakeViewer:
    """NodeService.command talks to a Viewer; this keeps what it pushed."""

    def __init__(self):
        self.pushed: list[dict] = []
        self.subs: set[str] = set()
        self.view: dict = {}
        self.scope = Scope([cwd])

    def push(self, payload: dict) -> None:
        self.pushed.append(payload)

    def error(self, sid, message, code=None, data=None):
        self.push({"type": "error", "message": message, "ref": sid, "code": code})


async def main() -> None:
    m = SessionManager()
    r = await m.create(cwd=str(cwd), resume=CID)
    r.ensure_events_loaded()

    # --- 1. _fail_pending writes the resolve, exactly once -----------------
    fut = asyncio.get_running_loop().create_future()
    rid = "abc123def456"
    r.pending[rid] = fut
    r.emit({"kind": "permission", "request_id": rid, "tool": "Bash",
            "input": {"command": "ls"}, "suggestions": []})

    r._fail_pending("Interrupted by user")
    resolved = [e for e in r.events
                if e.get("kind") == "permission_resolved" and e.get("request_id") == rid]
    ok(len(resolved) == 1, f"_fail_pending writes one permission_resolved (got {len(resolved)})")
    ok(bool(resolved) and resolved[0].get("behavior") == "deny", "the resolve is a deny")
    ok(fut.done(), "the waiting future was settled")

    # a second call (the awaiting coroutine finally resuming, or another
    # teardown) must not write it again
    r._fail_pending("Interrupted by user")
    r._emit_resolved(rid, "allow", "late answer")
    again = [e for e in r.events
             if e.get("kind") == "permission_resolved" and e.get("request_id") == rid]
    ok(len(again) == 1, f"no duplicate resolve on a second path (got {len(again)})")

    # --- 2. attach marks an unanswered card stale --------------------------
    # a card whose request is gone (the real 1c4309c7de shape): the event is
    # in the log, nothing waits for it
    old_rid = "dead00000001"
    r.emit({"kind": "permission", "request_id": old_rid, "tool": "Bash",
            "input": {"command": "ls"}, "suggestions": []})
    ok(old_rid not in r.pending, "the old card has no waiter")

    v = FakeViewer()
    svc = SimpleNamespace(viewers={"v1": v}, emit=lambda vid, p: v.push(p),
                          manager=m, draining=False, config=NodeConfig(),
                          scope=lambda view: Scope([cwd]))
    svc._refresh = lambda viewer, view: None   # the scope check before attach

    await node_mod.NodeService.command(svc, "v1", {"type": "attach", "session_id": r.sid},
                                      {"id": "d", "roots": None})
    att = next(p for p in v.pushed if p.get("type") == "attached")
    cards = {e.get("request_id"): e for e in att["events"]
             if e.get("kind") in ("permission", "question", "plan_approval")}
    ok(cards.get(old_rid, {}).get("stale") is True,
       "an unanswered historical card is marked stale on attach")
    # the card _fail_pending closed is not waiting either, so it is marked
    # stale too — harmless, because the same batch carries its resolve and
    # the chat draws it expired either way. What matters is that the resolve
    # is there; a stale card with no resolve would be the bug.
    resolved_ids = {e.get("request_id") for e in att["events"]
                    if e.get("kind") == "permission_resolved"}
    ok(rid in resolved_ids, "the card _fail_pending closed ships its resolve")
    ok(old_rid not in resolved_ids, "the unanswered one has no resolve (hence stale)")

    # and the live event list itself was not mutated
    raw = next(e for e in r.events
               if e.get("kind") == "permission" and e.get("request_id") == old_rid)
    ok("stale" not in raw, "runner.events is left untouched (no in-place edit)")

    # --- 3. a still-waiting card stays live --------------------------------
    live_rid = "live00000001"
    r.pending[live_rid] = asyncio.get_running_loop().create_future()
    r.emit({"kind": "permission", "request_id": live_rid, "tool": "Bash",
            "input": {"command": "pwd"}, "suggestions": []})
    v.pushed.clear()
    await node_mod.NodeService.command(svc, "v1", {"type": "attach", "session_id": r.sid},
                                      {"id": "d", "roots": None})
    att = next(p for p in v.pushed if p.get("type") == "attached")
    live = next(e for e in att["events"] if e.get("request_id") == live_rid)
    ok(not live.get("stale"), "a card still waiting is not marked stale")
    ok(att["hidden"] == 0, "a short log is sent whole")

    # --- 3b. attach: configurable tail, and no streaming fragments ---------
    # an older opencode build logged every token; those rows must not reach
    # the chat or eat the tail
    frag = [{"kind": k, "text": "x"} for k in
            ("text_open", "delta", "delta", "thinking_open", "thinking_delta")]
    for ev in frag:
        r.emit({**ev})
    for i in range(10):
        r.emit({"kind": "text", "text": f"answer {i}"})
    svc.config = NodeConfig(attach_tail=4)
    v.pushed.clear()
    await node_mod.NodeService.command(svc, "v1", {"type": "attach", "session_id": r.sid},
                                      {"id": "d", "roots": None})
    att = next(p for p in v.pushed if p.get("type") == "attached")
    ok(len(att["events"]) == 4, f"a first attach sends attach_tail events (got {len(att['events'])})")
    ok([e["text"] for e in att["events"]] == [f"answer {i}" for i in range(6, 10)],
       "they are the newest ones")
    ok(not any(e.get("kind") in node_mod.STREAM_KINDS for e in att["events"]),
       "no streaming fragment is replayed")
    hidden_all = len([e for e in r.events if e.get("kind") not in node_mod.STREAM_KINDS])
    ok(att["hidden"] == hidden_all - 4,
       f"hidden counts only the rows left out, not the fragments (got {att['hidden']})")
    v.pushed.clear()
    since = r.events[-3]["seq"] - 1
    await node_mod.NodeService.command(svc, "v1", {"type": "attach", "session_id": r.sid,
                                                  "since_seq": since},
                                      {"id": "d", "roots": None})
    att = next(p for p in v.pushed if p.get("type") == "attached")
    ok(len(att["events"]) == 3 and att["hidden"] == 0,
       "an attach with since_seq is the whole gap, never cut")
    svc.config = NodeConfig()

    # --- 3c. a Codex message that starts with an unknown "/" command -------
    # is refused before it reaches the model; the app puts the text back
    sent: list[str] = []

    class FakeEngine:
        incognito = False
        client = None
        _term_opening = False
        cwd = str(cwd)
        sid = "fake"

        def __init__(self, backend):
            self.backend = backend
            # a Claude session with no client would start a `claude` process,
            # which first asks for the folder's trust: not what this checks
            self.client = object() if backend == "claude" else None

        async def send(self, text, images=None):
            sent.append(text)

    class FakeTerms:
        def close(self, sid, why): pass
        async def wait_closed(self, sid): pass

    async def no_room(runner): pass

    def engine_svc(backend):
        eng = FakeEngine(backend)
        mgr = SimpleNamespace(get=lambda sid: eng, make_room=no_room)
        return SimpleNamespace(viewers={"v1": v}, emit=lambda vid, p: v.push(p),
                               manager=mgr, draining=False, config=NodeConfig(),
                               terms=FakeTerms(), scope=lambda view: Scope([cwd]),
                               _refresh=lambda viewer, view: None)

    async def send_text(backend, text):
        v.pushed.clear()
        sent.clear()
        await node_mod.NodeService.command(
            engine_svc(backend), "v1",
            {"type": "send", "session_id": "fake", "text": text},
            {"id": "d", "roots": None})
        await asyncio.sleep(0.05)   # runner.send runs as a task
        return [p for p in v.pushed if p.get("type") == "error"]

    errs = await send_text("codex", "/nope do it")
    ok(len(errs) == 1 and errs[0].get("code") == "unknown_command" and not sent,
       f"an unknown /command in a Codex chat is refused and not sent ({errs})")
    ok(not (await send_text("codex", "/review the diff")) and sent == ["/review the diff"],
       "/review goes through in a Codex chat")
    ok(not (await send_text("codex", "/tmp/x is broken")) and sent == ["/tmp/x is broken"],
       "a message that starts with a path is not a command")
    ok(not (await send_text("codex", "plain words")) and sent == ["plain words"],
       "plain text goes through in a Codex chat")
    ok(not (await send_text("opencode", "/nope")) and sent == ["/nope"],
       "opencode takes any /command (its own list decides)")
    errs = await send_text("claude", "/nope")
    ok(not errs and sent == ["/nope"], f"claude takes any /command ({errs})")

    # --- 4. answering a dead card closes it on screen ----------------------
    v.pushed.clear()
    await node_mod.NodeService.command(
        svc, "v1",
        {"type": "permission", "session_id": r.sid, "request_id": "gone00000001",
         "behavior": "allow"},
        {"id": "d", "roots": None})
    close = [p for p in v.pushed
             if p.get("type") == "event" and p.get("ev", {}).get("kind") == "permission_resolved"]
    ok(len(close) == 1, "answering a dead card pushes a permission_resolved")
    ok(bool(close) and close[0]["ev"].get("request_id") == "gone00000001", "it names that card")
    ok(all(p.get("ev", {}).get("seq") is None for p in close),
       "it carries no seq (nothing is appended to events.jsonl)")


asyncio.run(main())
print(f"\n{'all ok' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
