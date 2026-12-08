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

from clicker4ai.backends import codex as cx  # noqa: E402
from clicker4ai.backends import opencode as oc  # noqa: E402
from clicker4ai.config import (  # noqa: E402
    BACKENDS, Config, ConfigError, OPENCODE_DEFAULT_MODEL, _parse_backend,
)
from clicker4ai.sessions import (  # noqa: E402
    CODEX_MODEL_RE, OC_MODEL_RE, SessionManager, SessionRunner, clean_models,
    valid_model,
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
check(_parse_backend("codex") == "codex", "backend accepts codex")
check("codex" in BACKENDS, "codex is a configured backend")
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
check(valid_model("Sonnet", "codex"), "codex accepts a plain model label")
check(valid_model("openai/gpt-5", "codex"), "codex accepts a provider prefix")
check(CODEX_MODEL_RE.fullmatch("gpt-5[1m]") is not None,
      "CODEX_MODEL_RE accepts bracketed aliases")
check(not valid_model("-bad", "codex"), "codex rejects a leading dash")

cleaned = clean_models([
    {"value": "p/a", "name": "A", "auto": False},
    {"value": "p/a", "name": "duplicate", "auto": True},
    {"value": "bad"},
], "opencode")
check(len(cleaned) == 1 and cleaned[0]["name"] == "A" and cleaned[0]["auto"] is False,
      "clean_models keeps opencode names/auto and drops duplicates")
cleaned = clean_models([
    {"value": "Sonnet", "name": "Sonnet", "auto": False},
    {"value": "Sonnet", "name": "duplicate", "auto": True},
    {"value": "bad model"},
], "codex")
check(len(cleaned) == 1 and cleaned[0]["name"] == "Sonnet",
      "clean_models keeps codex labels and drops duplicates")

check(cx.policy_for_mode("default") == ("untrusted", "workspace-write"),
      "codex default asks before sandbox escapes")
check(cx.policy_for_mode("acceptEdits") == ("on-request", "workspace-write"),
      "codex acceptEdits approves inside the workspace")
check(cx.policy_for_mode("plan") == ("never", "read-only"),
      "codex plan runs read-only")
check(cx.policy_for_mode("auto") == ("never", "danger-full-access"),
      "codex auto runs unchecked")
check(cx.sandbox_policy("plan") == {"type": "readOnly"},
      "codex maps the sandbox policy")
check(cx.thread_options("default", "Sonnet")["approvalsReviewer"] == "user",
      "codex routes approvals to the user")
check(cx._default_request_result("item/tool/call", {})
      == {"contentItems": [], "success": False},
      "codex declines unhandled dynamic tools with a valid response")
check(cx._default_request_result("mcpServer/elicitation/request", {})
      == {"action": "decline"},
      "codex declines unsupported MCP forms")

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

    x = await m.create(str(WORK), backend="codex")
    check(isinstance(x, cx.CodexRunner), "create builds a CodexRunner")
    check(x.backend == "codex" and x.model == "default",
          "codex keeps the model default")
    check(x.snapshot()["backend"] == "codex", "codex snapshot carries the backend")
    check(x.snapshot()["terminal"] is False, "codex has no True View")
    await x.set_model("Sonnet")
    check(x.model == "Sonnet", "codex accepts a plain model label")
    try:
        await x.set_model("bad model")
    except ValueError:
        check(True, "codex refuses an invalid model")
    else:
        check(False, "codex refuses an invalid model (did not raise)")
    await x.set_effort("high")
    check(x.effort == "high", "codex accepts effort levels")
    await x.set_mode("plan")
    check(x.mode == "plan", "codex accepts a permission mode")

    async def answer(request, params, response):
        task = asyncio.create_task(x._on_request(request, params))
        for _ in range(100):
            if x.pending:
                break
            await asyncio.sleep(0.01)
        rid = next(iter(x.pending), None)
        check(bool(rid), f"codex {request} asks")
        if rid:
            check(x.respond_permission(rid, response), f"codex {request} answerable")
        return await task

    res = await answer("item/commandExecution/requestApproval", {
        "threadId": "t1", "turnId": "u1", "itemId": "i1",
        "command": "echo hi", "cwd": str(WORK)},
        {"behavior": "allow"})
    check(res == {"decision": "accept"}, "codex command approval accepts")
    res = await answer("item/commandExecution/requestApproval", {
        "threadId": "t1", "turnId": "u1", "itemId": "i1",
        "command": "echo hi", "cwd": str(WORK)},
        {"behavior": "deny", "interrupt": True})
    check(res == {"decision": "cancel"}, "codex command denial can cancel")
    res = await answer("item/fileChange/requestApproval", {
        "threadId": "t1", "turnId": "u1", "itemId": "i1"},
        {"behavior": "allow"})
    check(res == {"decision": "accept"}, "codex file approval accepts")
    res = await answer("item/permissions/requestApproval", {
        "threadId": "t1", "turnId": "u1", "itemId": "i1",
        "permissions": {"network": {"enabled": True}}},
        {"behavior": "allow"})
    check(res == {"permissions": {"network": {"enabled": True}},
                  "scope": "turn"}, "codex permissions approval grants")
    res = await answer("item/tool/requestUserInput", {
        "threadId": "t1", "turnId": "u1",
        "questions": [{"id": "q1", "question": "Which?",
                       "options": [{"label": "A"}, {"label": "B"}]}]},
        {"behavior": "allow", "answers": {"Which?": "B"}})
    check(res == {"answers": {"q1": {"answers": ["B"]}}},
          "codex question answer uses the question id")
    again = cx.CodexRunner.from_disk(m, {
        "sid": "codexdisk", "cwd": str(WORK), "title": "Disk",
        "model": "default", "mode": "default", "effort": "high",
        "backend": "codex", "claude_ids": ["t1"],
    })
    check(again.backend == "codex" and again.thread_id == "t1",
          "CodexRunner reloads its backend and thread id")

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
    m.models_by_backend.pop("codex", None)
    check(m.model_defaults("codex")["models"] == ["default"],
          "codex falls back to the default alias")
    m.note_models([{"value": "Sonnet", "name": "Sonnet", "auto": False}], "codex")
    check(m.model_defaults("codex")["models"] == ["Sonnet"],
          "codex models are listed on their own")
    m.models_by_backend.pop("codex", None)

    # availability gates both the picker and sessions.create; opencode may
    # disappear from PATH between requests, so the default falls back too
    orig_available = oc.available
    orig_codex_available = cx.available
    try:
        oc.available = lambda: False
        cx.available = lambda: False
        check(node_rpc._available_backends() == ["claude"],
              "missing optional engines leave Claude alone")
        check(node_rpc._default_backend(cfg.node()) == "claude",
              "an opencode default falls back when the binary is missing")
        cx.available = lambda: True
        check(node_rpc._available_backends() == ["claude", "codex"],
              "codex is offered when it is installed")
        oc.available = lambda: True
        check(node_rpc._available_backends() == ["claude", "opencode", "codex"],
              "all engines are offered when both are installed")
        check(node_rpc._default_backend(cfg.node()) == "opencode",
              "the configured default wins when it is available")
        check(BACKEND_CAPABILITIES_TERMINAL := node_rpc.BACKEND_CAPABILITIES,
              "capabilities are exposed")
        check(BACKEND_CAPABILITIES_TERMINAL["codex"]["terminal"] is False,
              "codex has no True View capability")
    finally:
        oc.available = orig_available
        cx.available = orig_codex_available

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

    orig_codex_sessions, orig_codex_available = \
        cx.has_sessions_under, cx.available
    try:
        cx.available = lambda: True
        async def found(_path):
            return True
        async def broken(_path):
            raise RuntimeError("app-server busy")
        cx.has_sessions_under = found
        check(await node_rpc._codex_blocker(Path("/p"), "trash") ==
              [{"code": "codex_sessions"}], "codex history blocks trash")
        check(await node_rpc._codex_blocker(Path("/p"), "move") ==
              [{"code": "codex_sessions"}], "codex history blocks move")
        check(await node_rpc._codex_blocker(Path("/p"), "clear") == [],
              "clear only touches Claude data")
        cx.has_sessions_under = broken
        check(await node_rpc._codex_blocker(Path("/p"), "trash") ==
              [{"code": "codex_unknown"}], "a failed codex check blocks too")
        cx.available = lambda: False
        check(await node_rpc._codex_blocker(Path("/p"), "trash") == [],
              "no codex binary means nothing to block")
    finally:
        cx.has_sessions_under, cx.available = \
            orig_codex_sessions, orig_codex_available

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

    orig_codex_client = cx._with_client
    class FakeCodexClient:
        def __init__(self, directory): self.directory = directory
        async def request(self, method, params, timeout=30):
            return {"thread": {"id": params.get("threadId"),
                               "cwd": self.directory}}
    def with_codex_dir(directory):
        async def run(fn): return await fn(FakeCodexClient(directory))
        return run
    try:
        cx._with_client = with_codex_dir("/other")
        check(await cx.session_cwd("t1", "/work") is None,
              "a codex thread in another project is refused")
        cx._with_client = with_codex_dir("/work")
        check(await cx.session_cwd("t1", "/work") == "/work",
              "a codex thread in this project is accepted")
    finally:
        cx._with_client = orig_codex_client

    # --- "/" commands and $skills of a Codex session ---
    check(cx.slash_name("/review") == "review" and cx.slash_name("/Review fix it") == "review"
          and cx.slash_name("hello /review") is None and cx.slash_name("/") is None
          and cx.slash_name("/tmp/x is broken") is None and cx.slash_name("") is None,
          "slash_name reads the command a message starts with")
    check(cx.is_slash_command("review") and not cx.is_slash_command("init"),
          "only /review is a Codex command")
    skills = [{"name": "foo", "path": "/s/foo/SKILL.md"},
              {"name": "bar", "path": "/s/bar/SKILL.md"}]
    check(cx.skill_inputs("$foo do it", skills)
          == [{"type": "skill", "name": "foo", "path": "/s/foo/SKILL.md"}],
          "a named skill becomes a skill input")
    check([i["name"] for i in cx.skill_inputs("x $bar then $foo and $bar", skills)]
          == ["bar", "foo"], "each skill once, in order of mention")
    check(cx.skill_inputs("echo $HOME and $nope", skills) == []
          and cx.skill_inputs("cost is US$foo", skills) == [],
          "a $word that is not a skill (or is glued to a word) is text")
    check(node_rpc.BACKEND_CAPABILITIES["claude"]["library"] is True
          and node_rpc.BACKEND_CAPABILITIES["opencode"]["library"] is False
          and node_rpc.BACKEND_CAPABILITIES["codex"]["library"] is False,
          "the Library screens belong to Claude sessions only")

    class FakeTurnClient:
        def __init__(self):
            self.calls: list[tuple[str, dict]] = []
            self.alive = True

        async def request(self, method, params, timeout=30):
            self.calls.append((method, params))
            if method == "skills/list":
                return {"data": [{"cwd": "/w", "errors": [], "skills": [
                    {"name": "foo", "description": "long", "shortDescription": "short",
                     "path": "/s/foo/SKILL.md", "enabled": True, "scope": "user"},
                    {"name": "off", "description": "x", "path": "/s/off/SKILL.md",
                     "enabled": False, "scope": "user"},
                    {"name": "foo", "description": "dup", "path": "/s/foo2/SKILL.md",
                     "enabled": True, "scope": "repo"}]}]}
            return {"turn": {"id": "t1"}}

    fake = FakeTurnClient()
    runner = await m.create(str(WORK), backend="codex")
    runner.client = fake
    runner.claude_ids.append("thread-1")
    runner._settings = (runner.model, runner.effort, runner.mode)   # no settings call
    async def fake_with(fn): return await fn(fake)
    orig_with = cx._with_client
    cx._with_client = fake_with   # skills/list goes through the module's client
    try:
        await runner._load_commands()
    finally:
        cx._with_client = orig_with
    check(runner.meta["skills"] == [{"name": "foo", "path": "/s/foo/SKILL.md",
                                     "description": "short"}],
          "enabled skills only, once each, with their short description")
    names = [(c["name"], c.get("kind")) for c in runner.meta["commands"]]
    check(names == [("review", None), ("foo", "skill")],
          "the palette gets /review and the skills, told apart by kind")
    fake.calls.clear()
    await runner.send("/review")
    check(fake.calls[-1] == ("review/start", {
        "threadId": "thread-1", "target": {"type": "uncommittedChanges"},
        "delivery": "inline"}), "/review reviews the uncommitted changes")
    await runner.send("/review the auth code")
    check(fake.calls[-1][1]["target"] == {"type": "custom", "instructions": "the auth code"},
          "/review with words reviews that")
    await runner.send("plain words")
    check(fake.calls[-1][0] == "turn/start"
          and fake.calls[-1][1]["input"] == [{"type": "text", "text": "plain words"}],
          "plain text is a normal turn")
    await runner.send("$foo summarize")
    inp = fake.calls[-1][1]["input"]
    check(fake.calls[-1][0] == "turn/start" and inp[0] == {
        "type": "skill", "name": "foo", "path": "/s/foo/SKILL.md"}
        and inp[-1] == {"type": "text", "text": "$foo summarize"},
        "a $skill goes in as a skill item ahead of the whole text")

    # --- title_rows: the rows the name search reads from each engine ---
    class FakeOcRows:
        async def sessions_all(self, limit, start):
            rows = [{"id": "a", "title": "Alpha", "directory": "/w/p",
                     "time": {"updated": 1}},
                    {"id": "b", "title": "Child", "directory": "/w/p",
                     "parentID": "a"},
                    {"id": "c", "title": "Other", "directory": "/w/q",
                     "time": {"updated": 2}}]
            return rows[start:start + limit]

    class FakeCxRows:
        async def request(self, method, params, timeout=30):
            return {"data": [
                {"id": "x", "name": "Xray", "cwd": "/w/p", "updatedAt": 5},
                {"id": "y", "name": "Eph", "cwd": "/w/p", "ephemeral": True},
                {"id": "z", "name": "Sub", "cwd": "/w/p", "parentThreadId": "x"},
                {"id": "w", "name": "Else", "cwd": "/w/q", "updatedAt": 6}],
                "nextCursor": None}

    async def oc_rows(fn): return await fn(FakeOcRows())
    async def cx_rows(fn): return await fn(FakeCxRows())

    def broken(_fn):
        raise RuntimeError("engine down")

    orig_oc_client, orig_cx_client = oc._with_client, cx._with_client
    try:
        oc._with_client, cx._with_client = oc_rows, cx_rows
        check([r["session_id"] for r in await oc.title_rows()] == ["a", "c"],
              "opencode title rows leave out child sessions")
        check([r["session_id"] for r in await oc.title_rows("/w/p")] == ["a"],
              "opencode title rows can be limited to a project")
        check([r["session_id"] for r in await cx.title_rows()] == ["x", "w"],
              "codex title rows leave out ephemeral and child threads")
        check([r["session_id"] for r in await cx.title_rows("/w/p")] == ["x"],
              "codex title rows can be limited to a project")
        check({r["backend"] for r in await oc.title_rows()} == {"opencode"}
              and {r["backend"] for r in await cx.title_rows()} == {"codex"},
              "title rows say which engine they are from")
        oc._with_client = cx._with_client = broken
        check(await oc.title_rows() == [] and await cx.title_rows() == [],
              "an engine that cannot be asked gives no title rows")
    finally:
        oc._with_client, cx._with_client = orig_oc_client, orig_cx_client

    # --- an opencode this backend cannot talk to must not hang the lists ---
    fake_dir = Path(tempfile.mkdtemp(prefix="c4ai-fake-oc-", dir=TEST_ROOT))
    try:
        def fake_oc(name: str, body: str) -> str:
            path = fake_dir / name
            path.write_text("#!/usr/bin/env bash\n" + body)
            path.chmod(0o755)
            return str(path)

        orig_bin, orig_cache = oc.OPENCODE_BIN, oc._available_cache
        try:
            def probe(name: str, version_line: str) -> tuple[bool, int]:
                oc.OPENCODE_BIN = fake_oc(name, f'echo "{version_line}"\n')
                oc._available_cache = None
                oc._major_cache.clear()
                return oc.available(), oc.server_major()

            check(probe("oc1", "opencode v1.4.0") == (True, 1),
                  "opencode 1.x is available, major 1")
            check(probe("oc2", "opencode v2.4.3") == (True, 2),
                  "opencode 2.x is available, major 2")
            check(probe("oc3", "opencode v3.0.0")[0] is False,
                  "opencode 3.x is not available (above OPENCODE_MAX_MAJOR)")
            check(probe("ocx", "no version here") == (True, 1),
                  "an unreadable opencode version stays available, as 1.x")
        finally:
            oc.OPENCODE_BIN, oc._available_cache = orig_bin, orig_cache
            oc._major_cache.clear()

        # a `serve` that never prints its address: the start fails within the
        # timeout, is remembered, and leaves no process behind. The launcher
        # is a wrapper like the real one (no exec), so the child must go too.
        marker = f"c4ai-fake-serve-{os.getpid()}"
        orig = (oc.OPENCODE_BIN, oc._START_TIMEOUT, oc._FAIL_TTL,
                oc.OpencodeServer._instance)
        try:
            oc._available_cache = None
            oc._major_cache.clear()
            oc.OPENCODE_BIN = fake_oc(
                "ocserve",
                'if [ "$1" = "--version" ]; then echo "opencode v1.4.0"; exit 0; fi\n'
                f'bash -c "sleep 60; : {marker}" &\nwait\n')
            oc._START_TIMEOUT, oc._FAIL_TTL = 1.0, 30.0
            oc.OpencodeServer._instance = None
            server = oc.OpencodeServer.get()
            t0 = asyncio.get_running_loop().time()
            try:
                await server.ensure()
                check(False, "a silent opencode serve fails to start")
            except RuntimeError as e:
                check(bool(str(e)), "the failed start says why")
            took = asyncio.get_running_loop().time() - t0
            check(took < 5, f"the failed start returns at the timeout ({took:.1f}s)")
            t0 = asyncio.get_running_loop().time()
            try:
                await server.ensure()
                check(False, "a second start is refused while the failure is cached")
            except RuntimeError:
                check(asyncio.get_running_loop().time() - t0 < 0.5,
                      "a cached failure answers at once")
            await asyncio.sleep(0.3)
            left = await asyncio.create_subprocess_exec(
                "pgrep", "-f", marker, stdout=asyncio.subprocess.PIPE)
            out, _ = await left.communicate()
            check(not out.strip(), "the failed start leaves no process behind")

            # a caller that gives up first (a list's own timeout) cancels the
            # start; the half-started server must go with it
            oc._START_TIMEOUT, oc._FAIL_TTL = 30.0, 30.0
            oc.OpencodeServer._instance = None
            server = oc.OpencodeServer.get()
            task = asyncio.create_task(server.ensure())
            await asyncio.sleep(0.7)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            await asyncio.sleep(0.3)
            left = await asyncio.create_subprocess_exec(
                "pgrep", "-f", marker, stdout=asyncio.subprocess.PIPE)
            out, _ = await left.communicate()
            check(not out.strip(), "a cancelled start leaves no process behind")
        finally:
            (oc.OPENCODE_BIN, oc._START_TIMEOUT, oc._FAIL_TTL,
             oc.OpencodeServer._instance) = orig
    finally:
        shutil.rmtree(fake_dir, ignore_errors=True)

    # --- a backend that never answers is left out of a list, not waited for ---
    orig_timeout = node_rpc.BACKEND_LIST_TIMEOUT
    node_rpc.BACKEND_LIST_TIMEOUT = 0.3
    try:
        async def never():
            await asyncio.sleep(30)
        t0 = asyncio.get_running_loop().time()
        check(await node_rpc._bounded("test", never(), ["d"]) == ["d"],
              "a hung backend list falls back to its default")
        check(asyncio.get_running_loop().time() - t0 < 2,
              "a hung backend list is cut at the timeout")

        async def broken():
            raise RuntimeError("boom")
        check(await node_rpc._bounded("test", broken(), []) == [],
              "a failing backend list falls back to its default")

        async def fine():
            return ["x"]
        check(await node_rpc._bounded("test", fine(), []) == ["x"],
              "a healthy backend list is passed through")
    finally:
        node_rpc.BACKEND_LIST_TIMEOUT = orig_timeout

    await m.shutdown()


asyncio.run(main())
print()
print("all ok" if not fails else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
