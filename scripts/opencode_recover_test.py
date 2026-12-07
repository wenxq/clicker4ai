"""Recovery when an opencode session is deleted out from under a chat.

Covers `OpencodeRunner._session_gone` (a 404 prompt or the
`FOREIGN KEY constraint failed` session error opencode emits when the
session was removed mid-turn) and `_recover_lost_session` (drops the dead
id and starts a fresh one). In process, no opencode server.

    .venv/bin/python scripts/opencode_recover_test.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import isolate  # noqa: E402

isolate("opencode_recover")

import httpx  # noqa: E402

from clicker4ai.backends.opencode import OpencodeRunner  # noqa: E402


def status_is_gone() -> None:
    req = httpx.Request("POST", "http://127.0.0.1/session/ses_x/prompt_async")
    resp = httpx.Response(404, request=req)
    err = httpx.HTTPStatusError("404 Not Found", request=req, response=resp)
    assert OpencodeRunner._session_gone(err)
    assert OpencodeRunner._session_gone(
        '{"message": "Failed query: ... FOREIGN KEY constraint failed"}')
    assert OpencodeRunner._session_gone("session not found")
    assert not OpencodeRunner._session_gone("tool not found")
    assert not OpencodeRunner._session_gone("connection refused")


def make_runner(calls: list) -> OpencodeRunner:
    r = object.__new__(OpencodeRunner)
    r.sid = "test"
    r.claude_ids = ["ses_dead"]
    r.deleted = False
    r._oc_dead = True
    r._oc_recovering = False
    r._oc_idle_done = False
    r.notice = lambda text, level="info": calls.append(("notice", text))

    async def teardown() -> None:
        calls.append(("teardown", list(r.claude_ids)))

    async def start() -> None:
        calls.append(("start", list(r.claude_ids)))
        r.claude_ids.append("ses_new")

    class Manager:
        def schedule_sessions_update(self) -> None:
            calls.append(("schedule",))

    r._teardown_client = teardown
    r.start = start
    r.manager = Manager()
    return r


async def recovery() -> None:
    calls: list = []
    r = make_runner(calls)
    await r._recover_lost_session("test")
    assert r.claude_ids == ["ses_new"], r.claude_ids
    assert r._oc_dead is False and r._oc_recovering is False
    # the dead id is gone before teardown/start, so start() creates fresh
    assert ("teardown", []) in calls, calls
    assert ("start", []) in calls, calls
    assert ("schedule",) in calls, calls
    assert any(c[0] == "notice" for c in calls), calls

    # re-entrancy guard: a second call while one is in flight does nothing
    calls2: list = []
    r2 = make_runner(calls2)
    r2._oc_recovering = True
    await r2._recover_lost_session("again")
    assert calls2 == [], calls2


async def ensure_started_recovers() -> None:
    calls: list = []
    r = object.__new__(OpencodeRunner)
    r.sid = "test"
    r._oc_live = True
    r._oc_dead = True
    r._oc_recovering = False
    r._oc_recover_task = None

    async def recover(reason: str = "") -> None:
        calls.append(reason)
        r._oc_dead = False

    r._recover_lost_session = recover
    await OpencodeRunner.ensure_started(r)
    assert calls == ["marked dead"], calls
    await OpencodeRunner.ensure_started(r)   # not dead anymore: no-op
    assert calls == ["marked dead"], calls


def main() -> None:
    status_is_gone()
    asyncio.run(recovery())
    asyncio.run(ensure_started_recovers())
    print("opencode_recover_test: ok")


if __name__ == "__main__":
    main()
