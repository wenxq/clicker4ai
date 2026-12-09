"""Handing a session over to another engine, in process and with no engine.

Pins: the digest (what is kept, squeezed and dropped, within the budget),
`SessionManager.handoff` (history copied as `imported`, a divider row, origin
and pending digest, refusals), and the send path (the digest goes in front of
the first message only, never into the chat log, and survives a restart).

    timeout -s KILL 60 .venv/bin/python scripts/handoff_test.py
"""

import asyncio
import atexit
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import TEST_ROOT, isolate  # noqa: E402

data = isolate("handoff")
base = Path(tempfile.mkdtemp(prefix="c4ai-handoff-claude-", dir=TEST_ROOT)).resolve()
atexit.register(shutil.rmtree, base, True)
os.environ["CLAUDE_CONFIG_DIR"] = str(base / "claude")
WORK = base / "work"
WORK.mkdir()
(data / "config.json").write_text(json.dumps({"allowed_roots": [str(WORK)]}))

from clicker4ai import handoff as ho  # noqa: E402
from clicker4ai.backends import codex as cx  # noqa: E402
from clicker4ai.config import Config, ConfigError, _parse_handoff_budget  # noqa: E402
from clicker4ai.sessions import SessionManager  # noqa: E402

fails = 0


def check(cond, what: str) -> None:
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


def convo(turns: int, pad: int = 0) -> list[dict]:
    """`turns` question/answer turns, each with a tool call, a thought, a
    notice and an approval card (the last three are not conversation)."""
    out = []
    for i in range(turns):
        out += [
            {"kind": "user_text", "text": f"question {i} " + "q" * pad},
            {"kind": "thinking", "text": "secret reasoning"},
            {"kind": "tool_start", "tool": "Read", "summary": f"file{i}.py",
             "input": {"file_path": f"file{i}.py"}},
            {"kind": "tool_result", "text": f"contents {i} " + "r" * pad,
             "is_error": False},
            {"kind": "text", "text": f"answer {i} " + "a" * pad},
            {"kind": "notice", "level": "info", "text": "noise"},
            {"kind": "permission", "request_id": "x", "tool": "Bash"},
        ]
    return out


def numbered(events: list[dict]) -> list[dict]:
    return [{"seq": i + 1, **e} for i, e in enumerate(events)]


async def main() -> None:
    # --- digest ------------------------------------------------------------
    d = ho.build_digest(numbered(convo(2)), 60_000, "claude")
    check('<prior_conversation from="claude">' in d and d.endswith("</prior_conversation>"),
          "the digest is wrapped in a tag naming the source")
    check("Claude Code" in d.splitlines()[0], "the header names the engine it came from")
    check("question 0" in d and "answer 1" in d, "user and assistant text are kept")
    check("[tool Read: file0.py]" in d and "contents 1" in d,
          "a tool call and its result are kept")
    check("secret reasoning" not in d and "noise" not in d,
          "thinking and notices are left out")
    check(d.index("question 0") < d.index("answer 0") < d.index("question 1"),
          "the turns are in order")
    check(ho.build_digest([{"kind": "notice", "text": "x"}]) == "",
          "no conversation, no digest")

    err = numbered(convo(1)) + [{"seq": 99, "kind": "tool_result",
                                 "text": "E" * 1500, "is_error": True}]
    check("E" * 1500 in ho.build_digest(err), "an error result is kept in full-ish")

    big = numbered(convo(40, pad=900))
    d = ho.build_digest(big, 20_000, "codex")
    check(len(d) <= 20_000 + 700, f"a long conversation fits its budget ({len(d)} chars)")
    check("answer 39 " + "a" * 900 in d, "the newest turn is kept whole")
    check("earlier turn" in d and "left out]" in d, "dropped turns are announced")
    check("question 0 " not in d, "the oldest turn is the one dropped")

    check(ho.handoff_title("Fix login", "codex") == "Fix login → Codex", "title gets the engine")
    check(ho.handoff_title("Fix login → Codex", "opencode") == "Fix login → OpenCode",
          "a second handoff replaces the suffix")
    check(ho.handoff_title("", "claude") == "Session → Claude Code", "an empty title still reads")

    rows = ho.history_rows([{"seq": 5, "kind": "user_text", "text": "hi",
                             "images": ["a"], "oc_message_id": "m1"},
                            {"seq": 6, "kind": "permission", "request_id": "x"}])
    check(rows == [{"kind": "user_text", "text": "hi"}],
          "imported rows keep the conversation and drop the old engine's ids")

    # --- config ------------------------------------------------------------
    check(_parse_handoff_budget(None) == 60_000, "handoff_budget defaults to 60000")
    check(_parse_handoff_budget("5000") == 5000, "handoff_budget takes a number")
    for bad in ("x", 10):
        try:
            _parse_handoff_budget(bad)
        except ConfigError:
            check(True, f"handoff_budget {bad!r} is refused")
        else:
            check(False, f"handoff_budget {bad!r} is refused (did not raise)")
    cfg = Config.load()
    check(cfg.handoff_budget == 60_000 and cfg.node().handoff_budget == 60_000,
          "the node's config carries it")

    # --- SessionManager.handoff --------------------------------------------
    m = SessionManager(max_runners=4)

    async def no_launch(runner):     # a real start would run an engine
        m.runners[runner.sid] = runner
        runner.save_meta()
    m._launch = no_launch

    src = await m.create(str(WORK), backend="claude", title="Fix login")
    for ev in convo(3):
        src.emit(dict(ev))
    src.emit({"kind": "delta", "text": "frag", "transient": True})

    new = await m.handoff(src.sid, "codex", mode="plan")
    check(isinstance(new, cx.CodexRunner) and new.sid != src.sid, "a new Codex session opens")
    check(new.cwd == src.cwd and new.mode == "plan", "same folder, the mode asked for")
    check(new.title == "Fix login → Codex", "the title names the engine")
    imp = [e for e in new.events if e.get("imported")]
    check(bool(imp) and imp[0]["kind"] == "user_text",
          "the old conversation is the start of the new log")
    check(all(e["kind"] in ho.HISTORY_KINDS for e in imp), "only conversation rows were copied")
    check(not any(e["kind"] in ("notice", "permission", "delta") for e in imp),
          "no notices, cards or fragments came along")
    seqs = [e["seq"] for e in new.events]
    check(seqs == sorted(seqs) and len(set(seqs)) == len(seqs), "the new log has its own seq")
    div = [e for e in new.events if e.get("kind") == "handoff"]
    check(len(div) == 1 and div[0]["from_backend"] == "claude" and div[0]["from_sid"] == src.sid,
          "one divider row says where it came from")
    check(new.events[-1]["kind"] == "handoff", "the divider closes the imported history")
    check(bool(new.origin) and new.origin["sid"] == src.sid
          and new.origin["backend"] == "claude",
          "origin points back at the old session")
    check(bool(new.handoff_pending and new.handoff_pending["digest"]), "a digest is waiting")
    snap = new.snapshot()
    check(snap["origin"]["sid"] == src.sid and snap["handoff_chars"] > 100,
          "the snapshot carries origin and the digest's size")
    check("prior_conversation" not in json.dumps(snap),
          "the digest itself is not sent to the app")
    check(m.get(src.sid) is src and any(e.get("kind") == "text" for e in src.events),
          "the old session is left as it was")

    async def refuses(*a, why: str, **k) -> None:
        try:
            await m.handoff(*a, **k)
        except ValueError:
            check(True, f"handoff refuses {why}")
        else:
            check(False, f"handoff refuses {why} (did not raise)")
    await refuses(src.sid, "claude", why="the same engine")
    inc = await m.create(str(WORK), backend="claude")
    inc.incognito = True
    await refuses(inc.sid, "codex", why="an incognito chat")
    empty = await m.create(str(WORK), backend="claude")
    await refuses(empty.sid, "codex", why="a session with no conversation")
    busy = await m.create(str(WORK), backend="claude")
    for ev in convo(1):
        busy.emit(dict(ev))
    busy.set_status("working", "x")
    await refuses(busy.sid, "codex", why="a session in the middle of a turn")
    try:
        await m.handoff("nope", "codex")
    except KeyError:
        check(True, "handoff of an unknown session is a KeyError")
    else:
        check(False, "handoff of an unknown session is a KeyError (did not raise)")

    # --- the first message carries the digest ------------------------------
    pending = new.handoff_pending["digest"]
    check(new.take_handoff("/review") == "/review" and new.handoff_pending is not None,
          "a /command does not use the digest up")
    check(new.take_handoff("  ") == "  " and new.handoff_pending is not None,
          "an empty message does not either")

    sent: list[dict] = []

    class FakeClient:
        async def request(self, method, params, timeout=None):
            sent.append({"method": method, **params})
            return {"turn": {"id": "t1"}}

    async def noop(*a, **k):
        return None
    new.ensure_started = noop
    new._apply_settings = noop
    new._client = lambda: FakeClient()
    new.claude_ids = ["thread-1"]
    await new.send("now add tests")
    turn = next(s for s in sent if s["method"] == "turn/start")
    texts = [i["text"] for i in turn["input"] if i.get("type") == "text"]
    check(texts == [pending + "\n\nnow add tests"],
          "the first message goes to Codex behind the digest")
    typed = [e for e in new.events if e.get("kind") == "user_text" and not e.get("imported")]
    check([e["text"] for e in typed] == ["now add tests"],
          "the chat log keeps only what was typed")
    check(new.handoff_pending is None, "the digest is used up")
    sent.clear()
    await new.send("and docs")
    turn = next(s for s in sent if s["method"] == "turn/start")
    check([i["text"] for i in turn["input"] if i.get("type") == "text"] == ["and docs"],
          "the second message goes alone")

    # --- a restart keeps a digest nobody has used yet ----------------------
    new.set_status("idle", "turn over")   # the fake send left it working
    for backend in ("opencode", "claude"):
        again = await m.handoff(src.sid if backend == "opencode" else new.sid, backend)
        m2 = SessionManager(max_runners=4)
        back = m2.get(again.sid)
        check(back is not None and bool(back.handoff_pending) and bool(back.origin),
              f"origin and the waiting digest of a {backend} session survive a restart")
        if back is not None and back.handoff_pending:
            check(back.take_handoff("go").startswith("The conversation below"),
                  f"and the first {backend} message after the restart still carries it")


asyncio.run(main())
print(f"\n{'all ok' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
