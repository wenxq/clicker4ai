"""A provider retry (free quota, rate limit) must show on the page.

opencode reports a retry as a `session.status` with `{type:"retry"}` (and,
on the `next` stream, a `session.next.retried` event). `_handle_oc` used to
ignore both, so a quota-exceeded turn looked hung with no notice. In process,
no opencode server.

    .venv/bin/python scripts/opencode_retry_test.py
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import isolate  # noqa: E402

isolate("opencode_retry")

from clicker4ai.backends.opencode import OpencodeRunner  # noqa: E402

SID = "ses_retry"
MSG = "Free usage exceeded, subscribe to Go"


def make_runner(calls: list) -> OpencodeRunner:
    r = object.__new__(OpencodeRunner)
    r.sid = "test"
    r.claude_ids = [SID]
    r._oc_retry_attempt = 0
    r._flush_text = lambda: None
    r.notice = lambda text, level="info": calls.append(("notice", level, text))
    r.set_status = lambda state, detail="", force=False: calls.append(
        ("status", state, detail))
    r._finish_turn = lambda: calls.append(("finish",))
    return r


def retry_status(attempt: int, next_ms: int) -> dict:
    return {"type": "session.status", "properties": {
        "sessionID": SID,
        "status": {"type": "retry", "attempt": attempt, "message": MSG,
                   "action": {"label": "Subscribe to Go",
                              "link": "https://opencode.ai/go"},
                   "next": next_ms}}}


def next_retried(attempt: int) -> dict:
    return {"type": "session.next.retried", "properties": {
        "sessionID": SID, "attempt": attempt,
        "error": {"message": MSG}}}


def notices(calls: list) -> list:
    return [c for c in calls if c[0] == "notice"]


def main() -> None:
    calls: list = []
    r = make_runner(calls)
    soon = int(time.time() * 1000) + 3_600_000

    r._handle_oc(retry_status(1, soon))
    n = notices(calls)
    assert len(n) == 1 and n[0][1] == "warn", calls
    assert MSG in n[0][2] and "attempt #1" in n[0][2], n[0][2]
    assert any(c[0] == "status" and c[1] == "working" and MSG in c[2]
               for c in calls), calls

    # the same attempt reported again (status + next stream) is not re-noticed
    r._handle_oc(retry_status(1, soon))
    r._handle_oc(next_retried(1))
    assert len(notices(calls)) == 1, calls

    # a new attempt is a new notice
    r._handle_oc(next_retried(2))
    assert len(notices(calls)) == 2, calls

    # idle clears the retry state and finishes the turn
    r._handle_oc({"type": "session.idle", "properties": {"sessionID": SID}})
    assert r._oc_retry_attempt == 0, r._oc_retry_attempt
    assert any(c[0] == "finish" for c in calls), calls

    print("opencode_retry_test: ok")


if __name__ == "__main__":
    main()
