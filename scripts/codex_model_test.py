"""Switching the model of a Codex chat shows up, and is applied or reported.

The chat's model comes from the snapshot, which prefers what the thread said
at its start (`meta["model"]`). A switch used to change only `runner.model`,
so the chat kept showing the old model while the notice said it had changed.

Pins: the snapshot follows `set_model` at once; the next message sends the
model to Codex (`thread/settings/update`) before `turn/start`; a refused
update says so in the log and the message is not sent as if all were well; a
switch back to "default" stops showing the old name.

    timeout -s KILL 60 .venv/bin/python scripts/codex_model_test.py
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

data = isolate("codexmodel")
base = Path(tempfile.mkdtemp(prefix="c4ai-codexmodel-claude-", dir=TEST_ROOT)).resolve()
atexit.register(shutil.rmtree, base, True)
os.environ["CLAUDE_CONFIG_DIR"] = str(base / "claude")
WORK = base / "work"
WORK.mkdir()
(data / "config.json").write_text(json.dumps({"allowed_roots": [str(WORK)]}))

from clicker4ai.sessions import SessionManager  # noqa: E402

fails = 0


def check(cond, what: str) -> None:
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.refuse = False
        self.alive = True

    async def request(self, method, params, timeout=None):
        self.calls.append((method, params))
        if method == "thread/settings/update" and self.refuse:
            raise RuntimeError("model not found")
        return {"turn": {"id": "t1"}}


async def main() -> None:
    m = SessionManager(max_runners=2)

    async def no_launch(runner):
        m.runners[runner.sid] = runner
        runner.save_meta()
    m._launch = no_launch

    r = await m.create(str(WORK), backend="codex", model="haiku")
    fake = FakeClient()
    r.client = fake
    r.claude_ids.append("thread-1")
    # what a start leaves: the thread's own model, and the settings it was
    # started with
    r.meta["model"] = "haiku"
    r._settings = ("haiku", r.effort, r.mode)

    async def noop(*a, **k):
        return None
    r.ensure_started = noop
    check(r.snapshot()["model"] == "haiku", "the chat starts out showing the thread's model")

    await r.set_model("sonnet")
    check(r.snapshot()["model"] == "sonnet", "the chat shows the new model right after the switch")
    notices = [e["text"] for e in r.events if e.get("kind") == "notice"]
    check(any("sonnet" in n and "next message" in n for n in notices),
          "the notice says it applies with the next message")
    check(not any(c[0] == "thread/settings/update" for c in fake.calls),
          "nothing is sent to Codex before there is a message")

    await r.send("hello")
    upd = [c for c in fake.calls if c[0] == "thread/settings/update"]
    check(len(upd) == 1 and upd[0][1]["model"] == "sonnet" and upd[0][1]["threadId"] == "thread-1",
          "the next message sends the model to Codex")
    order = [c[0] for c in fake.calls]
    check(order.index("thread/settings/update") < order.index("turn/start"),
          "and does so before the turn starts")
    check(r.snapshot()["model"] == "sonnet", "the chat still shows it afterwards")

    # a refused update is reported, not swallowed
    fake.calls.clear()
    fake.refuse = True
    await r.set_model("opus")
    raised = False
    try:
        await r.send("again")
    except RuntimeError:
        raised = True
    check(raised, "a refused settings update fails the send instead of hiding it")
    check(not any(c[0] == "turn/start" for c in fake.calls),
          "no turn is started on settings Codex refused")
    notices = [e["text"] for e in r.events if e.get("kind") == "notice" and e.get("level") == "error"]
    check(any("did not accept" in n and "model not found" in n for n in notices),
          "the log says Codex refused, with its reason")
    check(r._settings[0] == "sonnet", "the applied settings stay at the last good ones")

    # the next message tries again, and works once Codex agrees
    fake.refuse = False
    fake.calls.clear()
    await r.send("third")
    check(any(c[0] == "thread/settings/update" and c[1]["model"] == "opus" for c in fake.calls),
          "the next message sends the new model again")
    check(r.snapshot()["model"] == "opus", "and the chat shows it")

    # back to default: the old name must not stay on screen
    await r.set_model("default")
    check(r.snapshot()["model"] == "default", "default no longer shows the old model name")
    fake.calls.clear()
    await r.send("fourth")
    upd = [c for c in fake.calls if c[0] == "thread/settings/update"]
    check(len(upd) == 1 and upd[0][1]["model"] is None,
          "default is sent to Codex as no model (its own)")

    try:
        await r.set_model("bad model!")
    except ValueError:
        check(True, "an invalid model id is still refused")
    else:
        check(False, "an invalid model id is still refused (did not raise)")


asyncio.run(main())
print(f"\n{'all ok' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
