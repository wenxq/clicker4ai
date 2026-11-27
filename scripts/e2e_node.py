"""Hub + a remote node: the hub in this process (uvicorn on 127.0.0.1, a
main socket and a node socket), the node a second process
(`python -m clicker4ai node run`) on this same account with its own
C4AI_DATA_DIR. Covers: the node socket kept apart, `nodes pair` and
`node join` (wrong hub key, wrong, used and expired codes), rpc and session
commands through the node, folders per node, file download and upload
(xfer.py, also tampered and cut short), True View through the node with the
hub's quiet-hours answer, the node dropping and coming back (viewers and
attached sessions restored, runners kept), `nodes remove`, `node leave`,
joining through the main socket, and the node's locks.

Starts `claude` processes on the node (a session's runner is not started:
no message is sent; True View starts the TUI), sends no messages.

Run: timeout -s KILL 300 .venv/bin/python scripts/e2e_node.py
"""

import asyncio
import atexit
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _testdata import PLAYGROUND, isolate, purge_playground  # noqa: E402
HUB_DIR = isolate("e2e_node")   # never the live ~/.clicker4ai

import httpx  # noqa: E402
import uvicorn  # noqa: E402
import websockets  # noqa: E402

from clicker4ai import auth, main as srv, noise, remote, xfer  # noqa: E402
from clicker4ai.auth import issue_pairing_code  # noqa: E402

HOST, PORT, NPORT = "127.0.0.1", 8796, 8797
BASE, NBASE = f"http://{HOST}:{PORT}", f"http://{HOST}:{NPORT}"
NODE_ROOT = PLAYGROUND / "nodeside"
NODE_ROOT.mkdir(parents=True, exist_ok=True)
# the node's sessions are a project of their own to `claude`: purged too
atexit.register(purge_playground, os.environ.get("CLAUDE_CONFIG_DIR"), NODE_ROOT)
LOCAL = srv.hub.local_id

NODE_DIRS: list[Path] = []
PROCS: list[subprocess.Popen] = []
CREATED: list[str] = []
SERVER = None


def node_dir(locks=None) -> Path:
    d = Path(tempfile.mkdtemp(prefix="c4ai-e2e_node-node-", dir=ROOT / ".scratch"))
    cfg = {"allowed_roots": [str(NODE_ROOT)]}
    if locks:
        cfg["locks"] = locks
    (d / "config.json").write_text(json.dumps(cfg))
    os.chmod(d / "config.json", 0o600)
    NODE_DIRS.append(d)
    return d


def env_for(d: Path) -> dict:
    env = dict(os.environ)
    env["C4AI_DATA_DIR"] = str(d)
    env["PYTHONUNBUFFERED"] = "1"
    env.pop("C4AI_LINK_JSON", None)
    return env


async def cli(*args, env=None, timeout=60) -> subprocess.CompletedProcess:
    """The CLI in a subprocess, off the event loop: the hub answering it
    runs in this process."""
    return await asyncio.to_thread(
        subprocess.run, [sys.executable, "-m", "clicker4ai", *args], cwd=ROOT,
        env=env or dict(os.environ), capture_output=True, text=True, timeout=timeout)


def start_node(d: Path) -> subprocess.Popen:
    log = open(d / "node.log", "w")
    p = subprocess.Popen([sys.executable, "-m", "clicker4ai", "node", "run"], cwd=ROOT,
                         env=env_for(d), stdout=log, stderr=subprocess.STDOUT)
    PROCS.append(p)
    return p


def stop_node(p: subprocess.Popen) -> int:
    if p.poll() is None:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(5)
    return p.returncode


def ok(what: str) -> None:
    print(f"ok   {what}")


async def until(pred, what: str, timeout: float = 20.0, every: float = 0.1):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = pred()
        if v:
            return v
        await asyncio.sleep(every)
    raise AssertionError(f"timed out: {what}")


class Browser:
    """One app connection: rpc calls, and every push kept for asserts."""

    def __init__(self, token: str, query: str = ""):
        self.hdr = {"Cookie": f"{srv.COOKIE_PLAIN}={token}", "Origin": BASE}
        self.query = query
        self.msgs: list[dict] = []
        self._rid = 0
        self._results: dict[int, dict] = {}

    async def __aenter__(self):
        self.ws = await websockets.connect(f"ws://{HOST}:{PORT}/ws{self.query}",
                                           additional_headers=self.hdr)
        self._reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *a):
        self._reader.cancel()
        await self.ws.close()

    async def _read(self):
        async for raw in self.ws:
            msg = json.loads(raw)
            if msg.get("type") == "rpc_result":
                self._results[msg["id"]] = msg
            else:
                self.msgs.append(msg)

    async def rpc(self, method, params=None):
        self._rid += 1
        rid = self._rid
        await self.ws.send(json.dumps({"type": "rpc", "id": rid, "method": method,
                                       "params": params or {}}))
        return await until(lambda: self._results.pop(rid, None), f"rpc {method}", 60)

    async def send(self, msg):
        await self.ws.send(json.dumps(msg))

    def last(self, kind, pred=lambda m: True):
        return next((m for m in reversed(self.msgs) if m.get("type") == kind and pred(m)),
                    None)

    def node(self, node_id):
        m = self.last("nodes") or self.last("hello")
        return next((n for n in (m or {}).get("nodes") or [] if n["id"] == node_id), None)


async def login(client, name, **grants) -> tuple[str, str]:
    grants.setdefault("require_passkey", False)
    r = await client.post(f"{BASE}/api/login",
                          json={"code": issue_pairing_code(**grants), "name": name})
    assert r.status_code == 200, r.text
    token = r.cookies.get(srv.COOKIE_PLAIN)
    dev = srv.devices.verify(token)
    CREATED.append(dev["id"])
    return token, dev["id"]


def code_from(out: str) -> str:
    for line in out.splitlines():
        line = line.strip()
        if line.count("-") == 2 and len(line) == 26 + 1 + 11:
            return line
    raise AssertionError(f"no node code in: {out}")


# ---------------- xfer, without a server ----------------

async def test_xfer_units():
    key, xid = xfer.new_key(), xfer.new_id()
    data = os.urandom(200_000)

    async def chunks(b, size):
        for i in range(0, len(b), size):
            yield b[i:i + size]

    frames = b"".join([f async for f in xfer.seal_aiter(key, xid, chunks(data, 7000))])

    async def opened(raw, piece=1000):
        return b"".join([c async for c in xfer.open_aiter(key, xid, chunks(raw, piece))])

    assert await opened(frames) == data
    ok("xfer: sealed and opened in odd pieces")
    empty = b"".join([f async for f in xfer.seal_aiter(key, xid, chunks(b"", 1))])
    assert await opened(empty) == b""
    ok("xfer: empty file")
    for what, raw in (("cut short", frames[:-10]),
                      ("cut at a frame boundary", frames[:4 + 65536 + 17]),
                      ("tampered", frames[:100] + bytes([frames[100] ^ 1]) + frames[101:]),
                      ("trailing data", frames + b"x")):
        try:
            await opened(raw)
        except xfer.XferError:
            ok(f"xfer: {what} refused")
        else:
            raise AssertionError(f"xfer: {what} accepted")
    try:
        b"".join([c async for c in xfer.open_aiter(key, xfer.new_id(), chunks(frames, 999))])
    except xfer.XferError:
        ok("xfer: another transfer's id refused")
    else:
        raise AssertionError("xfer: wrong id accepted")


# ---------------- the test ----------------

async def main():
    global SERVER
    await test_xfer_units()

    srv.NODE_SOCKET = (HOST, NPORT)
    srv.QUIET_POLL_SECS = 1
    from clicker4ai.cli import _bind
    server = SERVER = uvicorn.Server(uvicorn.Config(srv.app, log_level="warning"))
    task = asyncio.create_task(server.serve(sockets=[_bind(HOST, PORT), _bind(HOST, NPORT)]))
    await until(lambda: server.started, "server start")

    async with httpx.AsyncClient(timeout=30) as client:
        # ---- the node socket serves the node routes and nothing else
        assert (await client.get(f"{BASE}/node/key")).status_code == 404
        r = await client.get(f"{NBASE}/node/key")
        assert r.status_code == 200 and len(r.json()["key"]) == 64
        assert (await client.get(f"{NBASE}/api/state")).status_code == 404
        try:
            async with websockets.connect(f"ws://{HOST}:{NPORT}/ws"):
                raise AssertionError("/ws answered on the node socket")
        except websockets.InvalidStatus:
            pass
        ok("node socket: node routes only there, the rest only on the main socket")

        # ---- join: the refusals first
        d1 = node_dir()
        good = code_from((await cli("nodes", "pair")).stdout)
        fp, rest = good.split("-", 1)
        wrong_fp = ("a" if fp[0] != "a" else "b") + fp[1:]
        r = await cli("node", "join", f"{HOST}:{NPORT}", f"{wrong_fp}-{rest}", "--http", env=env_for(d1))
        assert r.returncode != 0 and "not the hub" in r.stderr, r.stderr
        ok("join: a code from another hub (fingerprint) refused before connecting")
        r = await cli("node", "join", f"{HOST}:{NPORT}", f"{fp}-ABCDE-FGHJK", "--http", env=env_for(d1))
        assert r.returncode != 0 and "refused" in r.stderr, r.stderr
        ok("join: a wrong token refused")
        stale = auth.issue_node_code(ttl=1)
        await asyncio.sleep(1.3)
        r = await cli("node", "join", f"{HOST}:{NPORT}", stale, "--http", env=env_for(d1))
        assert r.returncode != 0 and "expired" in r.stderr, r.stderr
        ok("join: an expired code refused")
        assert not (d1 / "node.json").exists()
        # failed joins are throttled across clients, like device logins; a
        # valid code tried meanwhile is not used up
        remote._join_failures.extend([time.monotonic()] * remote.JOIN_FAIL_LIMIT)
        r = await cli("node", "join", f"{HOST}:{NPORT}", good, "--http", env=env_for(d1))
        assert r.returncode != 0 and "too many" in r.stderr, r.stderr
        remote._join_failures.clear()
        ok("join: throttled after too many failures, the valid code kept")

        # an account with paired devices is a hub: it cannot become a node
        (d1 / "devices.json").write_text(json.dumps({"devices": [{"id": "x"}]}))
        r = await cli("node", "join", f"{HOST}:{NPORT}", good, "--http", env=env_for(d1))
        assert r.returncode != 0 and "runs a hub" in r.stderr, r.stderr
        (d1 / "devices.json").unlink()
        assert not (d1 / "node.json").exists()
        ok("join: refused on an account that has paired devices")

        r = await cli("node", "join", f"{HOST}:{NPORT}", good, "--http", "--name", "test/node",
                env=env_for(d1))
        assert r.returncode == 0, r.stderr
        assert "Joined the hub" in r.stdout and "test/node" in r.stdout, r.stdout
        state = json.loads((d1 / "node.json").read_text())
        node_id = state["node_id"]
        assert (d1 / "node.json").stat().st_mode & 0o777 == 0o600
        rec = auth.node_by_key(noise.public_key(bytes.fromhex(state["key"])).hex())
        assert rec and rec["id"] == node_id and rec["name"] == "test/node"
        assert node_id in srv.hub.links and not srv.hub.links[node_id].online
        ok(f"join: node {node_id} recorded on the hub with its key, offline until run")
        r = await cli("serve", "--no-qr", env=env_for(d1))
        assert r.returncode != 0 and "node leave" in r.stderr, r.stderr
        ok("serve: refused on a joined node's account")
        d_other = node_dir()
        r = await cli("node", "join", f"{HOST}:{NPORT}", good, "--http", env=env_for(d_other))
        assert r.returncode != 0 and "refused" in r.stderr, r.stderr
        ok("join: a used code refused")
        r = await cli("node", "join", f"{HOST}:{NPORT}", good, "--http", env=env_for(d1))
        assert r.returncode != 0 and "already joined" in r.stderr
        ok("join: a node joins once")

        # ---- run
        p1 = start_node(d1)
        await until(lambda: srv.hub.links[node_id].online, "node online", 30)
        ok("run: the node connected")

        tok_a, dev_a = await login(client, "all", terminal=True, files=True,
                                   files_upload=True)   # roots None: every node
        tok_b, dev_b = await login(client, "local-only", roots={LOCAL: [str(Path.home() / "work")]})
        cookies_a = {srv.COOKIE_PLAIN: tok_a}

        async with Browser(tok_a) as a, Browser(tok_b) as b:
            await until(lambda: a.last("sessions") and b.last("sessions"), "session lists")
            hello = a.last("hello")
            n = next(n for n in hello["nodes"] if n["id"] == node_id)
            assert n["online"] and n["status"] == "online" and n["name"] == "test/node"
            ok("hello: the remote node listed online")

            r = await a.rpc("browse", {"node": node_id})
            assert r["ok"], r
            assert r["result"]["path"] == str(NODE_ROOT), r["result"]
            ok("rpc on the node: browse shows the node's own folders")
            # the playground's parent has project settings (e2e_rpc.py): the
            # node asks for trust, kept in the node's own data dir
            r = await a.rpc("sessions.create", {"node": node_id, "cwd": str(NODE_ROOT)})
            assert not r["ok"] and r["error"]["code"] == "untrusted", r
            r = await a.rpc("trust.add", {"node": node_id, "cwd": str(NODE_ROOT)})
            assert r["ok"], r
            assert str(NODE_ROOT) in json.loads((d1 / "trusted.json").read_text())
            ok("trust on the node: refused first, trust.add kept in the node's data dir")
            r = await a.rpc("sessions.create", {"node": node_id, "cwd": str(NODE_ROOT),
                                                "model": "haiku"})
            assert r["ok"], r
            sid = r["result"]["sid"]
            assert sid.startswith(node_id + ":") and r["result"]["node_name"] == "test/node"
            await until(lambda: any(s["sid"] == sid for s in a.last("sessions")["sessions"]),
                        "session in A's list")
            ok(f"sessions.create on the node: {sid}")
            r = await a.rpc("sessions.rename", {"sid": sid, "title": "remote one"})
            assert r["ok"] and r["result"]["sid"] == sid, r
            await a.send({"type": "attach", "session_id": sid, "since_seq": 0})
            att = await until(lambda: a.last("attached", lambda m: m["session_id"] == sid),
                              "attached")
            assert att["snapshot"]["sid"] == sid
            ok("session command through the node: attach")

            r = await b.rpc("browse", {"node": node_id})
            assert r["ok"] and r["result"]["path"] is None and not r["result"]["dirs"], r
            assert not any(s["sid"] == sid for s in b.last("sessions")["sessions"])
            ok("a device with folders only here reaches nothing on the node")
            r = await cli("devices", "set", "local-only", "--node", "test/node",
                    "--root", str(NODE_ROOT))
            assert r.returncode == 0, r.stderr
            await b.send({"type": "sessions"})
            await until(lambda: any(s["sid"] == sid for s in b.last("sessions")["sessions"]),
                        "B sees the node session after devices set --node", 15)
            r = await b.rpc("browse", {"node": node_id})
            assert r["ok"] and r["result"]["path"] == str(NODE_ROOT), r
            ok("devices set --node --root: a folder on the node, checked there")

            # ---- files both ways
            blob = os.urandom(300_000)
            (NODE_ROOT / "blob.bin").write_bytes(blob)
            r = await client.get(f"{BASE}/api/files/raw", cookies=cookies_a,
                                 params={"path": str(NODE_ROOT / "blob.bin"), "node": node_id,
                                         "download": 1})
            assert r.status_code == 200 and r.content == blob, (r.status_code, len(r.content))
            assert "attachment" in r.headers["content-disposition"]
            assert r.headers.get("content-security-policy") == "sandbox"
            ok("download from the node: 300 kB intact, attachment, sandboxed")
            r = await client.get(f"{BASE}/api/files/raw", cookies=cookies_a,
                                 params={"path": str(NODE_ROOT / "nope.bin"), "node": node_id})
            assert r.status_code == 404, r.status_code
            ok("download of a missing file: 404")
            up = os.urandom(250_000)
            hdr = {"x-c4ai-upload": "1", "Origin": BASE}
            (NODE_ROOT / "up.bin").unlink(missing_ok=True)
            r = await client.put(f"{BASE}/api/files/upload", cookies=cookies_a, headers=hdr,
                                 params={"dir": str(NODE_ROOT), "name": "up.bin",
                                         "node": node_id}, content=up)
            assert r.status_code == 200, r.text
            assert (NODE_ROOT / "up.bin").read_bytes() == up
            ok("upload to the node: 250 kB intact")
            r = await client.put(f"{BASE}/api/files/upload", cookies=cookies_a, headers=hdr,
                                 params={"dir": str(NODE_ROOT), "name": "up.bin",
                                         "node": node_id}, content=b"x")
            assert r.status_code == 409, r.status_code
            ok("upload over an existing name: 409")

            # ---- True View through the node, with quiet hours from the hub
            # (a new session starts its `claude` at once; True View waits
            # for that start to finish)
            await until(lambda: next((s["state"] for s in a.last("sessions")["sessions"]
                                      if s["sid"] == sid), None) == "idle",
                        "the session's start", 90, 0.5)
            term = await websockets.connect(f"ws://{HOST}:{PORT}/ws/term/{sid}",
                                            additional_headers=a.hdr, max_size=None)
            got = bytearray()
            texts: list = []

            async def read_term():
                async for m in term:
                    if isinstance(m, bytes):
                        got.extend(m)
                    else:
                        texts.append(m)

            reader = asyncio.create_task(read_term())
            await term.send(json.dumps({"type": "resize", "cols": 100, "rows": 30}))
            try:
                await until(lambda: b"\x1b[" in got and len(got) > 500, "TUI output", 60)
            except AssertionError:
                raise AssertionError(f"no TUI output; control messages: {texts}") from None
            ok(f"True View through the node: {len(got)} bytes from the TUI")
            node_sid = sid.split(":", 1)[1]
            marker = d1 / "sessions" / node_sid / "term_quiet_refusal"
            cfg_path = HUB_DIR / "config.json"
            hub_cfg = json.loads(cfg_path.read_text())
            now = datetime.now()
            win = f"{(now - timedelta(minutes=2)):%H:%M}-{(now + timedelta(minutes=10)):%H:%M}"
            cfg_path.write_text(json.dumps({**hub_cfg, "quiet_hours": win}))
            await term.send(json.dumps({"type": "input", "data": "x"}))
            await until(lambda: marker.exists(), "quiet marker on the node", 10)
            assert marker.read_text().startswith("Quiet hours"), marker.read_text()
            ok("quiet hours: the hub's answer reached the node's hook file")
            cfg_path.write_text(json.dumps(hub_cfg))
            await until(lambda: not marker.exists(), "quiet marker gone after the window", 10)
            ok("quiet hours: the window closing reached the node without typing")

            # ---- quiet hours in the device's own zone (?tz= on connect);
            # a session that does not exist, so an accepted send only gets
            # no_session back and nothing reaches `claude`
            host_off = datetime.now().astimezone().utcoffset()
            zone = next(z for z in ("Asia/Tokyo", "America/New_York")
                        if abs(datetime.now(ZoneInfo(z)).utcoffset() - host_off)
                        >= timedelta(hours=1))
            async with Browser(tok_a, "?tz=" + zone) as zb:
                await until(lambda: zb.last("hello"), "hello with a zone")
            assert srv.devices.verify(tok_a).get("tz") == zone
            async with Browser(tok_a, "?tz=..%2Fetc%2Fpasswd") as zb:
                await until(lambda: zb.last("hello"), "hello with a bad zone")
            assert srv.devices.verify(tok_a).get("tz") == zone
            ok(f"quiet hours: the app's zone kept on the device ({zone}), a bad one ignored")
            fake = f"{node_id}:no-such-session"

            async def answer(n_before):
                await a.send({"type": "send", "session_id": fake, "text": "x"})
                got = await until(lambda: [m for m in a.msgs if m.get("type") == "error"]
                                  [n_before:], "an answer to the send")
                return got[0].get("code")

            zt = datetime.now(ZoneInfo(zone))
            win_dev = f"{(zt - timedelta(minutes=2)):%H:%M}-{(zt + timedelta(minutes=10)):%H:%M}"
            cfg_path.write_text(json.dumps({**hub_cfg, "quiet_hours": win_dev}))
            n = len([m for m in a.msgs if m.get("type") == "error"])
            assert await answer(n) == "quiet_hours"
            ok("quiet hours: a window open in the device's zone refuses the send")
            cfg_path.write_text(json.dumps({**hub_cfg, "quiet_hours": win}))
            n = len([m for m in a.msgs if m.get("type") == "error"])
            assert await answer(n) == "no_session"
            ok("quiet hours: a window open only in host time lets the send through")
            cfg_path.write_text(json.dumps(hub_cfg))
            await term.send(json.dumps({"type": "kill"}))
            await until(lambda: reader.done(), "terminal closed", 20)
            await term.close()
            ok("True View closed from the app")

            # ---- the node drops and comes back
            pid = p1.pid
            seen_attached = len([m for m in a.msgs if m.get("type") == "attached"])
            srv.hub.links[node_id].disconnect()
            await until(lambda: (a.node(node_id) or {}).get("status") == "offline",
                        "app told the node is offline", 10)
            r = await a.rpc("browse", {"node": node_id})
            assert not r["ok"] and r["error"]["code"] == "node_offline", r
            r = await a.rpc("state")
            assert any(s["sid"] == sid for s in r["result"]["sessions"]), \
                "the offline node's sessions must stay listed"
            ok("offline: rpc refused with node_offline, its sessions still listed")
            await until(lambda: srv.hub.links[node_id].online, "node back", 20)
            await until(lambda: (a.node(node_id) or {}).get("status") == "online",
                        "app told the node is back", 10)
            await until(lambda: len([m for m in a.msgs if m.get("type") == "attached"])
                        > seen_attached, "re-attached after the reconnect", 10)
            assert p1.poll() is None and p1.pid == pid
            r = await a.rpc("browse", {"node": node_id})
            assert r["ok"], r
            assert any(s["sid"] == sid for s in a.last("sessions")["sessions"])
            ok("back: same process, session kept, viewer and attach restored")

            r = await a.rpc("sessions.delete", {"sid": sid})
            assert r["ok"], r

            # ---- nodes remove on the hub ends the node
            r = await cli("nodes", "remove", "test/node")
            assert r.returncode == 0, r.stderr
            await until(lambda: p1.poll() is not None, "node exits after removal", 20)
            assert p1.returncode == 2, p1.returncode
            await until(lambda: a.node(node_id) is None, "node gone from the app", 10)
            assert node_id not in srv.hub.links
            ok("nodes remove: the node is told and stops (exit 2), the app drops it")
            r = await cli("node", "leave", "--force", env=env_for(d1))
            assert r.returncode == 0 and not (d1 / "node.json").exists(), r.stderr
            ok("node leave --force after removal")

        # ---- through the main socket (no node socket), with locks
        srv.NODE_SOCKET = None
        d2 = node_dir(locks=["terminal", "upload", "incognito"])
        r = await cli("node", "join", f"{HOST}:{PORT}", code_from((await cli("nodes", "pair")).stdout),
                "--http", env=env_for(d2))
        assert r.returncode == 0, r.stderr
        node2 = json.loads((d2 / "node.json").read_text())["node_id"]
        ok("join through the main socket when there is no node socket")
        p2 = start_node(d2)
        await until(lambda: node2 in srv.hub.links and srv.hub.links[node2].online,
                    "node 2 online", 30)
        async with Browser(tok_a) as a:
            await until(lambda: a.node(node2), "node 2 listed")
            assert sorted(a.node(node2)["locks"]) == ["incognito", "terminal", "upload"]
            ok("locks reported to the app")
            r = await a.rpc("sessions.incognito", {"node": node2})
            assert not r["ok"] and r["error"]["code"] == "forbidden", r
            r = await client.put(f"{BASE}/api/files/upload", cookies=cookies_a,
                                 headers={"x-c4ai-upload": "1", "Origin": BASE},
                                 params={"dir": str(NODE_ROOT), "name": "locked.bin",
                                         "node": node2}, content=b"x")
            assert r.status_code == 403, r.status_code
            assert (await a.rpc("trust.add", {"node": node2, "cwd": str(NODE_ROOT)}))["ok"]
            r = await a.rpc("sessions.create", {"node": node2, "cwd": str(NODE_ROOT)})
            assert r["ok"], r
            sid2 = r["result"]["sid"]
            async with websockets.connect(f"ws://{HOST}:{PORT}/ws/term/{sid2}",
                                          additional_headers=a.hdr) as term:
                msg = json.loads(await asyncio.wait_for(term.recv(), 15))
                assert msg["type"] == "exit" and "turned off" in msg["reason"], msg
            r = await a.rpc("files.list", {"node": node2, "path": str(NODE_ROOT)})
            assert r["ok"], r   # files themselves are not locked here
            ok("locks enforced on the node: incognito, upload, True View")
            await a.rpc("sessions.delete", {"sid": sid2})
        r = await cli("node", "leave", env=env_for(d2))
        assert r.returncode == 0 and "Left the hub" in r.stdout, r.stdout + r.stderr
        await until(lambda: node2 not in srv.hub.links, "node 2 gone after leave", 10)
        assert not any(n.get("id") == node2 for n in auth.list_nodes())
        ok("node leave: the hub forgets it")
        stop_node(p2)

    server.should_exit = True
    await task
    print("\nNODE E2E PASS")


def cleanup() -> None:
    for p in PROCS:
        if p.poll() is None:
            stop_node(p)
    if SERVER is not None:
        SERVER.should_exit = True
    for i in CREATED:
        srv.devices.revoke(i)
    for f in ("blob.bin", "up.bin", "locked.bin"):
        (NODE_ROOT / f).unlink(missing_ok=True)


def remove_dirs() -> None:
    for d in NODE_DIRS:
        shutil.rmtree(d, ignore_errors=True)


try:
    asyncio.run(main())
except BaseException:
    for d in NODE_DIRS:
        log = d / "node.log"
        if log.exists():
            print(f"--- {log} (tail)")
            print("\n".join(log.read_text().splitlines()[-30:]))
    cleanup()
    raise
cleanup()
atexit.register(remove_dirs)
