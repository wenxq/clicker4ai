"""Task notifications in the transcript watcher, in process: a turn the
session's own process starts itself (a background task's
<task-notification> prompt, written to the transcript but not to stdout)
shows in the chat but does not mark the client's context stale, so the next
message does not swap the process (and kill its background tasks). A
terminal's turn still does.

Builds a throwaway CLAUDE_CONFIG_DIR with a hand-made transcript under
e2e_test/ (removed at exit), so the live ~/.claude is never read. The
session is opened by resume, which starts no `claude` process.

    timeout -s KILL 300 .venv/bin/python scripts/notify_stale_test.py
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import ROOT, TEST_ROOT, isolate  # noqa: E402

# environment first: clicker4ai reads it at import (config.CLAUDE_DIR)
isolate("notify")
base = Path(tempfile.mkdtemp(prefix="c4ai-notify-claude-", dir=TEST_ROOT))
atexit.register(shutil.rmtree, base, True)
os.environ["CLAUDE_CONFIG_DIR"] = str(base / "claude")

from clicker4ai.sessions import TAIL_POLL_SECS, SessionManager  # noqa: E402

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
path = folder / f"{CID}.jsonl"


def row(kind: str, content) -> str:
    return json.dumps({"type": kind, "cwd": str(cwd), "sessionId": CID,
                       "message": {"role": kind, "content": content}}) + "\n"


NOTE = ("<task-notification>\n<task-id>b7e7nh0b6</task-id>\n<summary>Monitor event: "
        "\"sim progress\"</summary>\n</task-notification>")
path.write_text(row("user", "first prompt")
                + row("assistant", [{"type": "text", "text": "first answer"}]))


async def tick() -> None:
    await asyncio.sleep(TAIL_POLL_SECS * 2.5)


def append(*rows: str) -> None:
    with open(path, "a") as f:
        f.write("".join(rows))


async def main() -> None:
    m = SessionManager()
    r = await m.create(cwd=str(cwd), resume=CID)
    r.ensure_watcher()
    await tick()   # the watcher's first look seeks to the end
    ok(not r.context_stale, "opened: context current")

    # 1. a notification alone (seen in a real session): shown, context current
    append(row("user", NOTE))
    await tick()
    shown = [e for e in r.events if e.get("kind") == "user_text" and e.get("external")]
    ok(any((e.get("text") or "").startswith("<task-notification>") for e in shown),
       "notification shown in the chat")
    ok(not r.context_stale, "notification alone → context not stale")

    # 2. a notification answered by rows our reader never streamed (a
    # terminal's own task): stale
    append(row("user", NOTE), row("assistant", [{"type": "text", "text": "terminal reply"}]))
    await tick()
    ok(r.context_stale, "notification + terminal reply → stale")

    # 3. a terminal's typed prompt: stale
    r.context_stale = False
    append(row("user", "typed in a terminal"))
    await tick()
    ok(r.context_stale, "typed terminal prompt → stale")

    r.cancel_watcher()
    await m.delete(r.sid)


asyncio.run(main())
print(f"\n{fails} FAILED" if fails else "\nOK")
sys.exit(1 if fails else 0)
