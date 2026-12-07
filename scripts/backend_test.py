"""Backend selection and model lists, in process and without opencode.

Checks the parts that need no `opencode serve`: config parsing, the model
validators/list cleaning, and that `SessionManager.create` builds an
`OpencodeRunner` when the node's backend is opencode. A live opencode turn is
covered by the e2e scripts that start a real server.

    timeout -s KILL 60 .venv/bin/python scripts/backend_test.py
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
from _testdata import ROOT, TEST_ROOT, isolate  # noqa: E402

try:
    sys.stdout.reconfigure(line_buffering=True)
except AttributeError:
    pass

# environment first: clicker4ai reads it at import (config.CLAUDE_DIR)
data = isolate("backend")
base = Path(tempfile.mkdtemp(prefix="c4ai-backend-claude-", dir=TEST_ROOT)).resolve()
atexit.register(shutil.rmtree, base, True)
os.environ["CLAUDE_CONFIG_DIR"] = str(base / "claude")
WORK = base / "work"
WORK.mkdir()
(data / "config.json").write_text(json.dumps({
    "allowed_roots": [str(WORK)],
    "backend": "opencode",
}))

from clicker4ai.backends import opencode as oc  # noqa: E402
from clicker4ai.config import (  # noqa: E402
    BACKENDS, Config, ConfigError, OPENCODE_DEFAULT_MODEL, _parse_backend,
)
from clicker4ai.sessions import (  # noqa: E402
    OC_MODEL_RE, SessionManager, SessionRunner, clean_models, valid_model,
)
from clicker4ai import node_rpc  # noqa: E402

fails = 0


def check(cond, what: str) -> None:
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


def raises(fn, exc, what: str) -> None:
    try:
        fn()
    except exc:
        check(True, what)
    except Exception as e:  # noqa: BLE001 - the test prints the wrong error
        check(False, f"{what} (raised {type(e).__name__}: {e})")
    else:
        check(False, f"{what} (did not raise)")


check(_parse_backend(None) == "claude", "backend defaults to claude")
check(_parse_backend("opencode") == "opencode", "backend accepts opencode")
raises(lambda: _parse_backend("nope"), ConfigError, "backend rejects an unknown name")
raises(lambda: _parse_backend(1), ConfigError, "backend rejects a non-string")

cfg = Config.load()
check(cfg.backend() == "opencode", "config.json backend is read")
check(cfg.node().backend == "opencode", "NodeConfig carries the backend")

check(valid_model("claude-opus-5", "claude"), "claude model id is valid")
check(not valid_model("provider/model", "claude"), "claude rejects a slash")
check(valid_model("opencode/deepseek-v4.1-flash-free", "opencode"),
      "opencode provider/model is valid")
check(not valid_model("model-only", "opencode"), "opencode requires a slash")
check(OC_MODEL_RE.fullmatch("opencode/deepseek-v4.1-flash-free") is not None,
      "OC_MODEL_RE accepts the default model")
check(oc.parse_model("p/m") == ("p", "m"), "opencode splits provider and model")

cleaned = clean_models([
    {"value": "p/a", "name": "A", "auto": False},
    {"value": "p/a", "name": "duplicate", "auto": True},
    {"value": "bad"},
], "opencode")
check(len(cleaned) == 1 and cleaned[0]["name"] == "A" and cleaned[0]["auto"] is False,
      "clean_models keeps opencode names/auto and drops duplicates")

rules = oc.permission_ruleset("default")
check(rules and all(r["action"] != "deny" for r in rules), "default permission rules exist")
check(any(r["permission"] == "bash" and r["action"] == "ask" for r in rules),
      "default asks before bash")
check(all(r["action"] == "allow" for r in oc.permission_ruleset("auto")),
      "auto allows every tool")
check(oc.agent_for_mode("plan") == "plan" and oc.agent_for_mode("default") == "build",
      "mode maps to the opencode agent")


async def main() -> None:
    m = SessionManager(max_runners=2)

    # create() launches a new session in the background (starting a real
    # server); this test only checks which runner gets built.
    async def no_launch(runner):
        m.runners[runner.sid] = runner
        runner.save_meta()
    m._launch = no_launch

    r = await m.create(str(WORK), backend="opencode")
    check(isinstance(r, oc.OpencodeRunner), "create builds an OpencodeRunner")
    check(r.backend == "opencode", "runner records its backend")
    check(r.model == OPENCODE_DEFAULT_MODEL, "default model is normalised")
    check(r.snapshot()["backend"] == "opencode", "snapshot carries the backend")

    await r.set_model("openai/gpt-5")
    check(r.model == "openai/gpt-5", "opencode accepts a provider/model switch")
    try:
        await r.set_model("no-provider")
    except ValueError:
        check(True, "opencode refuses a model without a provider")
    else:
        check(False, "opencode refuses a model without a provider (did not raise)")
    try:
        await r.set_effort("high")
    except ValueError:
        check(True, "opencode refuses effort levels")
    else:
        check(False, "opencode refuses effort levels (did not raise)")
    await r.set_mode("plan")
    check(r.mode == "plan", "opencode accepts a permission mode")

    c = await m.create(str(WORK), backend="claude")
    check(type(c) is SessionRunner and c.backend == "claude",
          "create still builds a Claude SessionRunner")
    check(c.model == "default", "claude keeps the default alias")

    # the lists are per backend: an opencode list must not replace claude's
    m.models = [{"value": "claude-opus-5", "name": "Opus", "auto": True}]
    m.note_models([{"value": "p/a", "name": "A", "auto": False}], "opencode")
    check(m.model_defaults("claude")["models"] == ["claude-opus-5"],
          "opencode models do not replace claude's")
    check(m.model_defaults("opencode")["models"] == ["p/a"],
          "opencode models are listed on their own")
    m.models_by_backend.pop("opencode", None)
    check(m.model_defaults("opencode")["models"] == ["default", OPENCODE_DEFAULT_MODEL],
          "opencode fallback is used before the first state")

    # availability gates both the picker and sessions.create; opencode may
    # disappear from PATH between requests, so the default falls back too
    orig_available = oc.available
    try:
        oc.available = lambda: False
        check(node_rpc._available_backends() == ["claude"],
              "a missing opencode binary leaves Claude alone")
        check(node_rpc._default_backend(cfg.node()) == "claude",
              "an opencode default falls back when the binary is missing")
        oc.available = lambda: True
        check(node_rpc._available_backends() == ["claude", "opencode"],
              "both engines are offered when opencode is installed")
        check(node_rpc._default_backend(cfg.node()) == "opencode",
              "the configured default wins when it is available")
    finally:
        oc.available = orig_available

    # merged history: newest first across engines, tagged, de-duplicated
    pages = [
        ("claude", [{"session_id": "c1", "last_modified_ms": 100}], False),
        ("opencode", [{"session_id": "o1", "last_modified_ms": 300},
                      {"session_id": "o2", "last_modified_ms": 200}], False),
    ]
    page, more = node_rpc._merge_past(pages, 0, 2)
    check([s["session_id"] for s in page] == ["o1", "o2"],
          "past history merges on one timeline")
    check(page[0]["backend"] == "opencode" and more,
          "past history tags the engine and reports the next page")
    page, more = node_rpc._merge_past(pages, 2, 2)
    check([s["session_id"] for s in page] == ["c1"] and not more,
          "the last merged page does not claim another")
    page, more = node_rpc._merge_past(
        [("claude", [{"session_id": "x", "last_modified_ms": 2}], False),
         ("opencode", [{"session_id": "x", "last_modified_ms": 2}], False)], 0, 5)
    check(len(page) == 1 and page[0]["backend"] == "claude",
          "the same id from both engines is listed once")

    # opencode cannot move its sessions: trash/move refuse, failed checks too
    orig_sessions, orig_available = oc.has_sessions_under, oc.available
    try:
        oc.available = lambda: True
        async def found(_path):
            return True
        async def broken(_path):
            raise RuntimeError("database busy")
        oc.has_sessions_under = found
        check(await node_rpc._opencode_blocker(Path("/p"), "trash") ==
              [{"code": "opencode_sessions"}], "opencode history blocks trash")
        check(await node_rpc._opencode_blocker(Path("/p"), "move") ==
              [{"code": "opencode_sessions"}], "opencode history blocks move")
        check(await node_rpc._opencode_blocker(Path("/p"), "clear") == [],
              "clear only touches Claude data")
        oc.has_sessions_under = broken
        check(await node_rpc._opencode_blocker(Path("/p"), "trash") ==
              [{"code": "opencode_unknown"}], "a failed check blocks too")
        oc.available = lambda: False
        check(await node_rpc._opencode_blocker(Path("/p"), "trash") == [],
              "no opencode binary means nothing to block")
    finally:
        oc.has_sessions_under, oc.available = orig_sessions, orig_available

    # a session id is scoped to its project, not just to the device's roots
    orig_client = oc._with_client
    class FakeClient:
        def __init__(self, directory): self.directory = directory
        async def get_session(self, _sid, _cwd): return {"directory": self.directory}
    def with_dir(directory):
        async def run(fn): return await fn(FakeClient(directory))
        return run
    try:
        oc._with_client = with_dir("/other")
        check(await oc.session_cwd("s1", "/work") is None,
              "an opencode session in another project is refused")
        oc._with_client = with_dir("/work")
        check(await oc.session_cwd("s1", "/work") == "/work",
              "an opencode session in this project is accepted")
    finally:
        oc._with_client = orig_client

    await m.shutdown()


asyncio.run(main())
print()
print("all ok" if not fails else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
