"""Long pastes and clipped prompts, in process: the whole text of a prompt
the chat holds clipped, read back from the transcript (watch.find_text_at,
history.full_user_text), and the <paste> blocks left out of titles and
previews (sessions.plain_prompt).

Builds a throwaway CLAUDE_CONFIG_DIR with hand-made transcripts under
e2e_test/ (removed at exit), so the live ~/.claude is never read. No
`claude` process, no server.

    timeout -s KILL 300 .venv/bin/python scripts/paste_test.py
"""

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
isolate("paste")
base = Path(tempfile.mkdtemp(prefix="c4ai-paste-claude-", dir=TEST_ROOT))
atexit.register(shutil.rmtree, base, True)
os.environ["CLAUDE_CONFIG_DIR"] = str(base / "claude")

from clicker4ai.events import MAX_TEXT, clip  # noqa: E402
from clicker4ai.history import _user_events, full_user_text  # noqa: E402
from clicker4ai.sessions import _msg_snippet, plain_prompt  # noqa: E402
from clicker4ai.watch import find_text_at  # noqa: E402

fails = 0


def ok(cond: bool, msg: str) -> None:
    global fails
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails += 1


cwd = (base / "work" / "proj").resolve()
cwd.mkdir(parents=True)
n = 0


def transcript(contents: list) -> str:
    """A transcript of user rows with these contents (str or block lists)."""
    global n
    n += 1
    sid = f"00000000-0000-4000-8000-{n:012d}"
    folder = base / "claude" / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(cwd))
    folder.mkdir(parents=True, exist_ok=True)
    rows = [json.dumps({"type": "user", "cwd": str(cwd), "sessionId": sid,
                        "message": {"role": "user", "content": c}}, ensure_ascii=False)
            for c in contents]
    (folder / f"{sid}.jsonl").write_text("\n".join(rows) + "\n")
    return sid


def shown(content) -> str:
    """The text the chat holds for this row (what an event carries)."""
    return next(e for e in _user_events(content) if e["kind"] == "user_text")["text"]


log = "\n".join(f"12:{i // 60:02d}:{i % 60:02d} line {i} " + "x" * 120
                for i in range(400))
assert len(log) > MAX_TEXT
other = log.replace("line", "row")

# 1. a long string prompt, the same twice, and a block-list one
s1 = transcript([log, "short", log])
s2 = transcript([[{"type": "text", "text": "<system-reminder>noise</system-reminder>"},
                  {"type": "text", "text": other}]])
ok(shown(log) == clip(log) and shown(log) != log, "a long prompt is held clipped")
ok(find_text_at([s1], str(cwd), shown(log), 0) == log, "newest of two equal prompts read back whole")
ok(find_text_at([s1], str(cwd), shown(log), 1) == log, "older of two equal prompts read back whole")
ok(find_text_at([s1], str(cwd), shown(log), 2) is None, "no third one")
ok(find_text_at([s1, s2], str(cwd), shown([{"type": "text", "text": other}]), 0) == other,
   "block-list prompt read back whole, without the system reminder")
ok(find_text_at([s1], str(cwd), "short", 0) is None, "a short prompt is never looked up")
ok(find_text_at([s1], str(cwd), shown(other), 0) is None, "another transcript's prompt not found")
ok(full_user_text("<system-reminder>x</system-reminder>hello") == "hello",
   "full_user_text cleans like _user_events")

# 2. <paste> blocks out of titles and previews
block = '<paste lines="3">\nfirst\nsecond\nthird\n</paste>'
ok(plain_prompt(block + "\n\nwhat is wrong?") == "what is wrong?", "typed text wins over the paste")
ok(plain_prompt(block) == "first\nsecond\nthird", "only a paste: its text")
ok(plain_prompt("plain") == "plain", "no paste: unchanged")
snip = _msg_snippet({"kind": "user_text", "text": block + "\n\nwhy?"})
ok(snip is not None and snip["text"] == "why?", "card preview leaves the paste out")

print(f"\n{'OK' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
