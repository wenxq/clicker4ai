"""opencode reports two different token figures: the session-level `tokens`
is cumulative usage across the whole conversation, while the *current*
context size is the last completed assistant message's `tokens.total`.
`refresh_context` used the former (and the in-progress message reports
zeros, which used to clobber the header to "ctx 0").

In process, no opencode server.

    .venv/bin/python scripts/opencode_context_test.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import isolate  # noqa: E402

isolate("opencode_context")

from clicker4ai.backends.opencode import OpencodeRunner  # noqa: E402
from clicker4ai.transcript import short_path  # noqa: E402

SID = "ses_main"
MODEL = "opencode/deepseek-v4.1-flash-free"
LIMIT = 200_000
TOTAL = 156_677
PROVIDERS = {"providers": [{"id": "opencode", "models": {
    "deepseek-v4.1-flash-free": {"limit": {"context": LIMIT}}}}]}


class FakeClient:
    def __init__(self, session, msgs):
        self.session = session
        self.msgs = msgs
        self.last_limit = None

    async def get_session(self, sid, cwd):
        return self.session

    async def messages(self, sid, cwd, limit=None):
        self.last_limit = limit
        return self.msgs

    async def providers(self, cwd):
        return PROVIDERS


class Manager:
    def __init__(self):
        self.events = []
        self.updates = 0

    def broadcast_event(self, sid, ev):
        self.events.append(ev)

    def schedule_sessions_update(self):
        self.updates += 1

    def terminal_open(self, sid):
        return False

    usage = None


def base_runner() -> OpencodeRunner:
    r = object.__new__(OpencodeRunner)
    r.sid = "test"
    r.cwd = str(Path.home() / "clicker4ai-test")
    r.claude_ids = [SID]
    r.model = MODEL
    r.context = None
    r.cost_usd = 0
    r.title = ""
    r.title_sync = False
    r.meta = {}
    r._oc_model_limits = {}
    r._oc_live = False
    r._oc_roles = {}
    r._oc_last_user_mid = None
    r._oc_seen_user = set()
    r._oc_part_type = {}
    r._oc_text_started = set()
    r._oc_thinking_started = set()
    r._oc_tool_started = set()
    r._oc_text_buf = {}
    r._oc_text_done = set()
    r.last_active = 0
    r.manager = Manager()
    r.events = []
    r.emit = lambda ev: r.events.append(ev)
    r.set_status = lambda *a, **k: None
    r.notice = lambda *a, **k: None
    r._fail_pending = lambda *a, **k: None
    r.save_meta = lambda: None
    r._oc_idle_done = True
    r._oc_prompted = False
    r.state = "idle"
    r.detail = ""
    r.mode = "acceptEdits"
    r.effort = ""
    r.effort_live = None
    r.created_at = 1
    r.pending = []
    r.asks = False
    r.last_msg = None
    r._last_msg_scanned = True
    return r


def session_info() -> dict:
    return {
        "id": SID,
        "model": {"id": "deepseek-v4.1-flash-free", "providerID": "opencode"},
        "tokens": {"input": 1_888_032, "output": 108_155,
                   "cache": {"read": 43_601_792}},
        "cost": 0.42,
        "title": "codex support",
    }


def messages() -> list[dict]:
    return [
        {"info": {"role": "assistant", "time": {"completed": 1},
                  "tokens": {"total": TOTAL}}},
        {"info": {"role": "assistant", "time": {},
                  "tokens": {"input": 0, "output": 0, "total": 0}}},
    ]


async def refresh_uses_last_completed() -> None:
    r = base_runner()
    client = FakeClient(session_info(), messages())
    r._oc = client
    await r.refresh_context()

    assert client.last_limit == 8, client.last_limit
    assert r.context["total_tokens"] == TOTAL, r.context
    assert r.context["max_tokens"] == LIMIT, r.context
    assert r.context["percentage"] == round(100 * TOTAL / LIMIT, 1), r.context
    assert r.context["model"] == "deepseek-v4.1-flash-free", r.context
    assert r.cost_usd == 0.42, r.cost_usd
    ctx = [e for e in r.manager.events if e.get("kind") == "context"]
    assert ctx and ctx[-1]["total_tokens"] == TOTAL, ctx
    assert "opencode/deepseek-v4.1-flash-free" in r._oc_model_limits


async def refresh_keeps_known_when_none() -> None:
    r = base_runner()
    r.context = {"total_tokens": 1234, "max_tokens": LIMIT,
                 "percentage": 0.6, "model": "m", "categories": []}
    r._oc = FakeClient(session_info(),
                       [{"info": {"role": "assistant", "time": {},
                                  "tokens": {"total": 0}}}])
    await r.refresh_context()
    assert r.context["total_tokens"] == 1234, r.context


def zero_tokens_do_not_clobber() -> None:
    r = base_runner()
    r.context = {"total_tokens": 1000, "max_tokens": LIMIT,
                 "percentage": 0.5, "model": "m", "categories": []}
    r._oc_model_limits = {"opencode/deepseek-v4.1-flash-free": LIMIT}
    r._handle_oc({"type": "message.updated", "properties": {
        "sessionID": SID,
        "info": {"id": "m1", "role": "assistant", "modelID": "deepseek-v4.1-flash-free",
                 "providerID": "opencode", "time": {},
                 "tokens": {"input": 0, "output": 0, "total": 0}}}})
    assert r.context["total_tokens"] == 1000, r.context
    assert not [e for e in r.manager.events if e.get("kind") == "context"]

    r._handle_oc({"type": "message.updated", "properties": {
        "sessionID": SID,
        "info": {"id": "m1", "role": "assistant", "modelID": "deepseek-v4.1-flash-free",
                 "providerID": "opencode", "time": {"completed": 1},
                 "tokens": {"total": 2000}}}})
    assert r.context["total_tokens"] == 2000, r.context
    assert r.context["percentage"] == 1.0, r.context
    ctx = [e for e in r.manager.events if e.get("kind") == "context"]
    assert ctx and ctx[-1]["total_tokens"] == 2000, ctx


def snapshot_matches_claude() -> None:
    r = base_runner()
    snap = r.snapshot()
    assert snap["project"] == "clicker4ai-test", snap["project"]
    assert snap["cwd_short"] == short_path(r.cwd), snap["cwd_short"]
    assert snap["cwd_short"].startswith("~/"), snap["cwd_short"]
    assert snap["model"] == MODEL, snap["model"]


def main() -> None:
    asyncio.run(refresh_uses_last_completed())
    asyncio.run(refresh_keeps_known_when_none())
    zero_tokens_do_not_clobber()
    snapshot_matches_claude()
    print("opencode_context_test: ok")


if __name__ == "__main__":
    main()
