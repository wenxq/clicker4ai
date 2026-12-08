"""opencode streams assistant text as `message.part.delta` only — it never
sends the text part's `message.part.updated`. The runner therefore has to
synthesise the final `text` event from the buffered deltas when the text
block ends, otherwise the UI stays raw until the whole turn finishes.

Covers `_flush_text` and the step-finish / message.completed / session.idle /
interrupt / stop hooks. In process, no opencode server.

    .venv/bin/python scripts/opencode_text_flush_test.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import isolate  # noqa: E402

isolate("opencode_text_flush")

from clicker4ai.backends.opencode import OpencodeRunner  # noqa: E402

SID = "ses_main"


def make_runner():
    r = object.__new__(OpencodeRunner)
    r.sid = "test"
    r.claude_ids = [SID]
    r.cwd = "/tmp"
    r.events = []
    r.emit = lambda ev: r.events.append(ev)
    r.set_status = lambda *a, **k: None
    r.notice = lambda *a, **k: None
    r._fail_pending = lambda *a, **k: None
    r.save_meta = lambda: None
    r._oc_roles = {}
    r._oc_part_type = {}
    r._oc_text_started = set()
    r._oc_thinking_started = set()
    r._oc_tool_started = set()
    r._oc_seen_user = set()
    r._oc_last_user_mid = None
    r._oc_text_buf = {}
    r._oc_text_done = set()
    r._oc_idle_done = True
    r._oc_prompted = False
    r.cost_usd = 0.0
    r.context = None
    r.model = None
    r.last_active = 0
    r._turn_asks = lambda: []
    r._oc = None

    async def refresh_context():
        pass

    async def teardown():
        pass

    class Manager:
        def close_terminal(self, sid, detail):
            pass

    r.refresh_context = refresh_context
    r._teardown_client = teardown
    r.manager = Manager()
    return r


def delta(r, pid, text):
    r._handle_oc({"type": "message.part.delta", "properties": {
        "sessionID": SID, "messageID": "msg_a", "partID": pid,
        "field": "text", "delta": text}})


def step_finish(r):
    r._handle_oc({"type": "message.part.updated", "properties": {
        "sessionID": SID, "part": {"type": "step-finish", "id": "step_1",
                                   "messageID": "msg_a", "sessionID": SID}}})


def texts(r):
    return [e["text"] for e in r.events if e["kind"] == "text"]


def kinds(r):
    return [e["kind"] for e in r.events]


def flush_on_step_finish() -> None:
    r = make_runner()
    delta(r, "p1", "Hello ")
    delta(r, "p1", "**x**")
    assert kinds(r) == ["text_open", "delta", "delta"], kinds(r)
    # streamed, never logged: SessionRunner.emit drops `transient` events from
    # events.jsonl, so reopening the chat replays text, not every token
    assert all(e.get("transient") for e in r.events), r.events
    assert r._oc_text_buf == {"p1": "Hello **x**"}
    assert texts(r) == [], "must not emit final text while still streaming"

    step_finish(r)
    assert texts(r) == ["Hello **x**"], texts(r)
    # the one event that stays in the log is the finished text
    assert [e for e in r.events if not e.get("transient")] == [
        {"kind": "text", "text": "Hello **x**"}], r.events
    assert r._oc_text_buf == {}
    assert "p1" in r._oc_text_done

    # a second step-finish for the same flushed block is a no-op
    step_finish(r)
    assert texts(r) == ["Hello **x**"], texts(r)


def resumed_part_after_flush() -> None:
    r = make_runner()
    delta(r, "p1", "one")
    step_finish(r)
    assert texts(r) == ["one"]

    # the same part streams again after we flushed it: open a fresh block so
    # the delta does not overwrite the already-rendered markdown
    delta(r, "p1", " two")
    assert "text_open" in kinds(r)[-2:], kinds(r)
    step_finish(r)
    assert texts(r) == ["one", " two"], texts(r)


def flush_on_message_completed() -> None:
    r = make_runner()
    delta(r, "p2", "done via message.updated")
    r._handle_oc({"type": "message.updated", "properties": {
        "sessionID": SID, "info": {"id": "msg_a", "role": "assistant",
                                   "time": {"completed": 1}}}})
    assert texts(r) == ["done via message.updated"], texts(r)


def flush_on_error() -> None:
    r = make_runner()
    delta(r, "p6", "partial before error")
    r._handle_oc({"type": "session.error", "properties": {
        "sessionID": SID, "error": "boom"}})
    assert texts(r) == ["partial before error"], texts(r)


def flush_orders_multiple_parts() -> None:
    r = make_runner()
    delta(r, "pa", "A")
    delta(r, "pb", "B")
    r._flush_text()
    assert texts(r) == ["A", "B"], texts(r)


async def flush_on_idle() -> None:
    r = make_runner()
    r._oc_idle_done = False
    delta(r, "p3", "idle text")
    r._handle_oc({"type": "session.idle", "properties": {"sessionID": SID}})
    await asyncio.sleep(0)
    assert texts(r) == ["idle text"], texts(r)
    assert "result" in kinds(r), kinds(r)


async def flush_on_interrupt_stop() -> None:
    r = make_runner()
    delta(r, "p4", " interrupted")
    await r.interrupt()
    assert texts(r) == [" interrupted"], texts(r)

    r = make_runner()
    delta(r, "p5", " stopped")
    await r.stop()
    assert texts(r) == [" stopped"], texts(r)


def main() -> None:
    flush_on_step_finish()
    resumed_part_after_flush()
    flush_on_message_completed()
    flush_on_error()
    flush_orders_multiple_parts()
    asyncio.run(flush_on_idle())
    asyncio.run(flush_on_interrupt_stop())
    print("opencode_text_flush_test: ok")


if __name__ == "__main__":
    main()
