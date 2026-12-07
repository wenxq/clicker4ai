"""/clear in True View, in process: the TUI's SessionStart hook (the exact
command terminal.quiet_settings gives it) reports the new claude session
id, and the chat follows it — shows the turns in the new transcript, from
its first row, and resumes that id next. A startup id and an id the chat
already has are ignored.

Builds a throwaway CLAUDE_CONFIG_DIR with hand-made transcripts under
e2e_test/ (removed at exit); no `claude` process (the session is opened by
resume, the hook is run by hand).

    timeout -s KILL 300 .venv/bin/python scripts/term_clear_test.py
"""

import asyncio
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import ROOT, TEST_ROOT, isolate  # noqa: E402

# environment first: clicker4ai reads it at import (config.CLAUDE_DIR)
isolate("term_clear")
base = Path(tempfile.mkdtemp(prefix="c4ai-term_clear-claude-", dir=TEST_ROOT))
atexit.register(shutil.rmtree, base, True)
os.environ["CLAUDE_CONFIG_DIR"] = str(base / "claude")

from clicker4ai.sessions import TAIL_POLL_SECS, SessionManager  # noqa: E402
from clicker4ai.terminal import quiet_settings  # noqa: E402

fails = 0


def ok(cond: bool, msg: str) -> None:
    global fails
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails += 1


cwd = (base / "work" / "proj").resolve()
cwd.mkdir(parents=True)
OLD = "00000000-0000-4000-8000-000000000001"
NEW = "00000000-0000-4000-8000-000000000002"
OTHER = "00000000-0000-4000-8000-000000000003"
folder = base / "claude" / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(cwd))
folder.mkdir(parents=True)


def row(cid: str, kind: str, content) -> str:
    return json.dumps({"type": kind, "cwd": str(cwd), "sessionId": cid,
                       "message": {"role": kind, "content": content}}) + "\n"


(folder / f"{OLD}.jsonl").write_text(
    row(OLD, "user", "first prompt")
    + row(OLD, "assistant", [{"type": "text", "text": "first answer"}]))


async def tick() -> None:
    await asyncio.sleep(TAIL_POLL_SECS * 2.5)


def hook(sid: str, source: str, csid: str) -> None:
    cmd = json.loads(quiet_settings(sid))["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    r = subprocess.run(cmd, shell=True, cwd=cwd, timeout=30,
                       input=json.dumps({"session_id": csid, "source": source,
                                         "hook_event_name": "SessionStart"}),
                       text=True, capture_output=True)
    assert r.returncode == 0, r.stderr


def texts(r) -> list[str]:
    out = []
    for e in r.events:
        if e.get("kind") == "user_text":
            out.append(e.get("text") or "")
        elif e.get("kind") == "text":
            out.append(e.get("text") or "")
    return out


async def main() -> None:
    m = SessionManager()
    r = await m.create(cwd=str(cwd), resume=OLD)
    r.ensure_watcher()
    await tick()

    # True View opens: startup/resume of the chat's own id change nothing
    hook(r.sid, "resume", OLD)
    hook(r.sid, "startup", OTHER)
    await tick()
    ok(r.claude_ids == [OLD], f"resume of own id, startup ignored: {r.claude_ids}")

    # /clear: the hook runs before the new transcript has rows
    hook(r.sid, "clear", NEW)
    await tick()
    ok(r.claude_ids[-1] == NEW, f"new id followed: {r.claude_ids}")
    ok(any(e.get("kind") == "cleared" for e in r.events), "divider in the chat")
    (folder / f"{NEW}.jsonl").write_text(
        row(NEW, "user", "after clear")
        + row(NEW, "assistant", [{"type": "text", "text": "PONG"}]))
    await tick()
    t = texts(r)
    ok("after clear" in t and "PONG" in t, f"terminal turn after /clear shown: {t[-3:]}")
    ok(r.context_stale, "context marked stale")
    ok(not (r.dir / "term_session_starts").exists(), "hook file taken")

    # a /resume back to an id earlier in the chain is followed, once
    hook(r.sid, "resume", OLD)
    await tick()
    ok(r.claude_ids == [NEW, OLD], f"resume back to the old id followed: {r.claude_ids}")

    # the next chat message resumes it (kept in meta.json too)
    meta = json.loads((r.dir / "meta.json").read_text())
    ok(meta.get("claude_ids", [])[-1:] == [OLD], "saved in meta.json")

    # lines left by a read cut short are not lost to the next replace
    (r.dir / "term_session_starts.taken").write_text(
        json.dumps({"session_id": NEW, "source": "resume"}) + "\n")
    await tick()
    ok(r.claude_ids == [OLD, NEW], f"left-over hook lines read: {r.claude_ids}")
    ok(not (r.dir / "term_session_starts.taken").exists(), "left-over file removed")

    r.cancel_watcher()
    await m.delete(r.sid)


asyncio.run(main())
print(f"\n{fails} FAILED" if fails else "\nOK")
sys.exit(1 if fails else 0)
