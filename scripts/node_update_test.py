"""Code updates of a remote node (codeupdate.py, node_boot.py), in the
order the design gives: the automatic update, then its failures, then a
node that may not update itself.

1. The node runs other code than the hub (a copy of the package with one
   changed comment, on PYTHONPATH): the hub sends its code, the node
   installs it in DATA_DIR/code/<stamp>, restarts into it (same process,
   exec) and comes back with the hub's stamp. CLI commands then run in
   that copy too (not during a trial, nor after `node leave`).
2. A copy that dies at its first start: the next start goes back to the
   code before it and records the stamp in code/failed.json (no hub
   needed). A node that has that stamp in failed.json refuses it from the
   hub and stays "update".
3. A node with "updates" in its locks refuses the update.
4. A busy node drains: it installs the code, comes back on the old one
   (served, nothing new starts there), restarts once nothing is busy, or
   when the drain runs out of time. A hub on newer code meanwhile serves it
   on and offers nothing until the restart. "Busy" is a file in the node's
   data directory here (its old code is patched), so no `claude` is needed.
Plus the requirement checks (no PyPI: nothing is installed here).

No `claude` turns; the node starts no session.
Run: timeout -s KILL 300 .venv/bin/python scripts/node_update_test.py
"""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _testdata import PLAYGROUND, TEST_ROOT, isolate  # noqa: E402
isolate("node_update")   # never the live ~/.clicker4ai

import uvicorn  # noqa: E402

from clicker4ai import codeupdate, main as srv  # noqa: E402

HOST, PORT = "127.0.0.1", 8794
NODE_ROOT = PLAYGROUND / "nodeside"
NODE_ROOT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="c4ai-node_update-", dir=TEST_ROOT))
PROCS: list[subprocess.Popen] = []
SERVER = None


def ok(what: str) -> None:
    print(f"ok   {what}")


async def until(pred, what: str, timeout: float = 30.0, every: float = 0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = pred()
        if v:
            return v
        await asyncio.sleep(every)
    raise AssertionError(f"timed out: {what}")


def old_code() -> Path:
    """A copy of the package that differs from the hub's by one comment."""
    root = TMP / "old"
    if not root.exists():
        shutil.copytree(ROOT / "clicker4ai", root / "clicker4ai",
                        ignore=shutil.ignore_patterns("__pycache__", "web"))
        f = root / "clicker4ai" / "xfer.py"
        f.write_text(f.read_text() + "\n# an older node\n")
        # says when a CLI command runs here, not in the copy (enter_cli)
        f = root / "clicker4ai" / "cli.py"
        s = f.read_text()
        hook = "    node_boot.enter_cli(argv)"
        assert s.count(hook) == 1
        f.write_text(s.replace(hook, hook + "\n    print('installed cli', file=sys.stderr)"))
    return root


def busy_code(name: str, drain_max: int | None = None) -> Path:
    """The old code, busy while DATA_DIR/busy exists; `drain_max` shortens
    the drain (node_client.DRAIN_MAX)."""
    root = TMP / name
    shutil.copytree(old_code(), root)
    f = root / "clicker4ai" / "node.py"
    s = f.read_text()
    hook = "    def busy(self) -> int:\n"
    assert s.count(hook) == 1
    f.write_text(s.replace(hook, hook + "        import os, pathlib\n"
                           "        if (pathlib.Path(os.environ['C4AI_DATA_DIR']) / 'busy').exists():\n"
                           "            return 1\n"))
    if drain_max is not None:
        f = root / "clicker4ai" / "node_client.py"
        s = f.read_text()
        assert s.count("DRAIN_MAX = 2 * 3600") == 1
        f.write_text(s.replace("DRAIN_MAX = 2 * 3600", f"DRAIN_MAX = {drain_max}"))
    return root


def node_dir(name: str, locks=None) -> Path:
    d = TMP / name
    d.mkdir()
    cfg = {"allowed_roots": [str(NODE_ROOT)]}
    if locks:
        cfg["locks"] = locks
    (d / "config.json").write_text(json.dumps(cfg))
    os.chmod(d / "config.json", 0o600)
    return d


def env_for(d: Path, code: Path | None) -> dict:
    env = dict(os.environ)
    env["C4AI_DATA_DIR"] = str(d)
    env["PYTHONUNBUFFERED"] = "1"
    env.pop("C4AI_LINK_JSON", None)
    env.pop("PYTHONPATH", None)
    if code is not None:
        env["PYTHONPATH"] = str(code)
    return env


async def run_cli(args, d, code, timeout=60):
    # cwd outside the repo: `python -m` would take ./clicker4ai first
    return await asyncio.to_thread(
        subprocess.run, [sys.executable, "-m", "clicker4ai", *args], cwd=d,
        env=env_for(d, code), capture_output=True, text=True, timeout=timeout)


def start(d: Path, code: Path | None) -> subprocess.Popen:
    log = open(d / "node.log", "a")
    p = subprocess.Popen([sys.executable, "-m", "clicker4ai", "node", "run"], cwd=d,
                         env=env_for(d, code), stdout=log, stderr=subprocess.STDOUT)
    PROCS.append(p)
    return p


def stop(p: subprocess.Popen) -> None:
    if p.poll() is None:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(5)


async def join(d: Path, code: Path | None) -> str:
    from clicker4ai.auth import issue_node_code
    r = await run_cli(["node", "join", f"{HOST}:{PORT}", issue_node_code(), "--http"], d, code)
    assert r.returncode == 0, r.stderr
    return json.loads((d / "node.json").read_text())["node_id"]


def link(node_id):
    return srv.hub.links.get(node_id)


def connections(d: Path) -> int:
    return (d / "node.log").read_text().count("connected to the hub")


def test_requirements():
    assert codeupdate.satisfies("0.2.120", ">=0.2.111,<0.3")
    assert not codeupdate.satisfies("0.3.0", ">=0.2.111,<0.3")
    assert not codeupdate.satisfies("15.9", ">=16.0")
    assert codeupdate.satisfies("50.0.1", ">=50.0")
    assert not codeupdate.satisfies("", ">=1")
    reqs = codeupdate.requirements()
    names = {r["name"] for r in reqs}
    assert {"cryptography", "websockets", "fastapi"} <= names, names
    assert codeupdate.missing(reqs) == [], codeupdate.missing(reqs)
    need = codeupdate.missing([{"name": "websockets", "spec": ">=999", "version": "999"},
                               {"name": "no-such-package-c4ai", "spec": "", "version": "1"}])
    assert [r["name"] for r in need] == ["websockets", "no-such-package-c4ai"], need
    ok("requirements: specs read, met here, a newer or missing one is named")


async def test_rollback_without_hub():
    """A copy that dies at its first start is left on the next one."""
    d = node_dir("rollback")
    code = d / "code"
    copy = code / "deadbeef"
    shutil.copytree(ROOT / "clicker4ai", copy / "clicker4ai",
                    ignore=shutil.ignore_patterns("__pycache__", "web"))
    (copy / "clicker4ai" / "__main__.py").write_text("raise SystemExit(3)\n")
    os.symlink("deadbeef", code / "current")
    (code / "pending.json").write_text(json.dumps({"stamp": "deadbeef", "prev": None,
                                                   "tries": 0}))
    r = await run_cli(["node", "run"], d, None)
    assert r.returncode == 3, (r.returncode, r.stderr)
    assert json.loads((code / "pending.json").read_text())["tries"] == 1
    ok("trial: the new copy ran (and died) on its first start")
    r = await run_cli(["node", "run"], d, None)
    assert "failed its first start" in r.stderr, r.stderr
    assert "not joined" in r.stderr, r.stderr   # the installed package ran
    assert not (code / "current").exists() and not (code / "pending.json").exists()
    assert json.loads((code / "failed.json").read_text())["stamps"] == ["deadbeef"]
    ok("rollback: the next start went back to the installed code, stamp recorded")


def test_trial_no_verdict():
    """The hub out of reach, or offering other code, during a trial: the
    copy is not recorded as failed."""
    d = node_dir("noverdict")
    code = d / "code"
    (code / "newer").mkdir(parents=True)
    pending = code / "pending.json"
    pending.write_text(json.dumps({"stamp": "newer", "prev": "older", "tries": 1}))
    os.symlink("newer", code / "current")
    env = {**env_for(d, ROOT), "C4AI_CODE_ROOT": str(code / "newer")}

    def boot(call: str) -> None:
        r = subprocess.run([sys.executable, "-c",
                            f"from clicker4ai import node_boot; node_boot.{call}()"],
                           cwd=d, env=env, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr

    boot("still_starting")
    assert json.loads(pending.read_text()) == {"stamp": "newer", "prev": "older",
                                               "tries": 0}
    ok("trial: the hub out of reach makes the next start a first one again")
    boot("abandon")
    assert os.readlink(code / "current") == "older" and not pending.exists()
    assert not (code / "failed.json").exists()
    ok("trial: other code on the hub rolls back without recording the stamp")


async def main():
    global SERVER
    test_requirements()
    await test_rollback_without_hub()
    test_trial_no_verdict()

    server = SERVER = uvicorn.Server(uvicorn.Config(srv.app, host=HOST, port=PORT,
                                                    log_level="warning"))
    task = asyncio.create_task(server.serve())
    await until(lambda: server.started, "server start")
    hub_stamp = codeupdate.stamp()
    old = old_code()
    assert codeupdate.dir_stamp(old / "clicker4ai") != hub_stamp

    # ---- 1. the automatic update
    d = node_dir("auto")
    node_id = await join(d, old)
    p = start(d, old)
    await until(lambda: link(node_id) and link(node_id).online, "node online after update", 90)
    cur = d / "code" / "current"
    assert cur.is_symlink() and os.readlink(cur) == hub_stamp, os.readlink(cur)
    assert codeupdate.dir_stamp(d / "code" / hub_stamp / "clicker4ai") == hub_stamp
    assert not (d / "code" / "pending.json").exists(), "the trial must end once connected"
    assert p.poll() is None
    log = (d / "node.log").read_text()
    assert log.count("connected to the hub") == 1, log
    ok(f"update: the node took the hub's code {hub_stamp}, restarted in place, connected")
    stop(p)
    p = start(d, old)   # started again from the old installed code: picks the copy
    await until(lambda: link(node_id).online, "node online again", 60)
    assert not (d / "code" / "pending.json").exists()
    ok("restart: an old installed package starts the copy, no second update")
    stop(p)

    # CLI commands run in the copy too, but never during its trial
    r = await run_cli(["config"], d, old)
    assert r.returncode == 0 and "installed cli" not in r.stderr, r.stderr
    assert "max_runners" in r.stdout, r.stdout
    pending = d / "code" / "pending.json"
    pending.write_text(json.dumps({"stamp": hub_stamp, "prev": None, "tries": 0}))
    r = await run_cli(["config"], d, old)
    assert r.returncode == 0 and "installed cli" in r.stderr, r.stderr
    assert json.loads(pending.read_text())["tries"] == 0, "a command took a trial"
    assert os.readlink(cur) == hub_stamp
    pending.unlink()
    (d / "node.json").rename(d / "node.json.away")   # as after `node leave`
    r = await run_cli(["config"], d, old)
    assert r.returncode == 0 and "installed cli" in r.stderr, r.stderr
    (d / "node.json.away").rename(d / "node.json")
    ok("cli: runs in the hub's copy; the installed package during a trial "
       "and on a node that left")

    # ---- 2. code that failed here before is not taken again
    d = node_dir("failed")
    node_id = await join(d, old)
    (d / "code").mkdir(mode=0o700)
    (d / "code" / "failed.json").write_text(json.dumps({"stamps": [hub_stamp]}))
    p = start(d, old)
    await until(lambda: link(node_id) and link(node_id).status == "update"
                and link(node_id).update_info.get("state") == "refused",
                "node refuses the failed code", 60)
    assert "failed its first start" in link(node_id).update_info["message"]
    assert not (d / "code" / hub_stamp).exists()
    n = next(n for n in srv.hub.nodes() if n["id"] == node_id)
    assert n["status"] == "update" and not n["online"] and n["update"]["state"] == "refused"
    ok("failed before: refused, the node stays \"update\" (shown to the app)")
    stop(p)
    await until(lambda: link(node_id).status == "offline", "offline after stop", 20)

    # ---- 3. updates locked on the node
    d = node_dir("locked", locks=["updates"])
    node_id = await join(d, old)
    p = start(d, old)
    await until(lambda: link(node_id) and link(node_id).update_info.get("state") == "refused",
                "locked node refuses", 60)
    assert "blocked" in link(node_id).update_info["message"]
    assert not (d / "code").exists()
    assert link(node_id).locks == ["updates"]
    ok("locked: \"updates\" refuses the hub's code, nothing installed")
    stop(p)

    # ---- 4. a busy node drains, then restarts into the hub's code
    from clicker4ai.node_rpc import RpcError
    view = {"id": None, "roots": None}
    d = node_dir("drain")
    (d / "busy").touch()
    code = busy_code("old-busy")
    node_id = await join(d, code)
    p = start(d, code)
    await until(lambda: link(node_id) and link(node_id).online and link(node_id).draining,
                "busy node back on its old code, draining", 90)
    assert os.readlink(d / "code" / "current") == hub_stamp
    n = next(n for n in srv.hub.nodes() if n["id"] == node_id)
    assert n["online"] and n["draining"] is True, n
    st = await link(node_id).call("state", {}, view)
    assert "sessions" in st, st
    try:
        await link(node_id).call("sessions.create", {"cwd": str(NODE_ROOT)}, view)
        raise AssertionError("a draining node started a session")
    except RpcError as e:
        assert e.code == "node_draining", e.code
    assert p.poll() is None
    ok("drain: installed, served on the old code, reads work, new sessions refused")

    real_stamp = codeupdate.stamp
    codeupdate.stamp = lambda: "0" * len(hub_stamp)   # the hub moved on meanwhile
    try:
        # the hub may see the node online before its log says so
        before = await until(lambda: connections(d), "first connection logged", 10)
        link(node_id).disconnect()
        await until(lambda: connections(d) > before, "connected again", 60)
        await until(lambda: link(node_id).online, "online again", 30)
        assert link(node_id).draining
        assert "update failed" not in (d / "node.log").read_text()
        assert os.readlink(d / "code" / "current") == hub_stamp
    finally:
        codeupdate.stamp = real_stamp
    ok("drain: a hub on newer code serves the node on and offers nothing")
    (d / "busy").unlink()
    await until(lambda: "sessions done" in (d / "node.log").read_text(),
                "restart once idle", 30)
    await until(lambda: link(node_id).online and not link(node_id).draining,
                "online on the new code", 60)
    assert os.readlink(d / "code" / "current") == hub_stamp
    assert not (d / "code" / "pending.json").exists(), "the trial must end once connected"
    assert p.poll() is None
    ok("drain: nothing busy, the node restarted into the hub's code")
    stop(p)

    d = node_dir("drain-max")
    (d / "busy").touch()
    code = busy_code("old-busy-short", drain_max=3)
    node_id = await join(d, code)
    p = start(d, code)
    await until(lambda: "restarting anyway" in (d / "node.log").read_text(),
                "forced restart after the drain limit", 90)
    await until(lambda: link(node_id).online and not link(node_id).draining,
                "online on the new code", 60)
    assert os.readlink(d / "code" / "current") == hub_stamp
    ok("drain limit: still busy at the end, restarted anyway")
    stop(p)

    server.should_exit = True
    await task
    print("\nNODE UPDATE TEST PASS")


def cleanup(remove: bool) -> None:
    for p in PROCS:
        stop(p)
    if SERVER is not None:
        SERVER.should_exit = True
    if remove:
        shutil.rmtree(TMP, ignore_errors=True)


try:
    asyncio.run(main())
except BaseException:
    for log in sorted(TMP.glob("*/node.log")):
        print(f"--- {log} (tail)")
        print("\n".join(log.read_text().splitlines()[-20:]))
    cleanup(remove=False)
    raise
cleanup(remove=True)
