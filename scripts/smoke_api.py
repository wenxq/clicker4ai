"""REST-layer smoke test — no Claude subprocess is spawned."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _testdata import isolate  # noqa: E402
isolate("smoke_api")   # never the live ~/.clicker4ai

import json  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

# ---- a node runs without the hub's modules (node.py's promise)
probe = subprocess.run(
    [sys.executable, "-c", "import sys, clicker4ai.node; print(sorted(m for m in "
     "('clicker4ai.main', 'clicker4ai.auth', 'clicker4ai.passkey', 'clicker4ai.rpc') "
     "if m in sys.modules))"],
    cwd=Path(__file__).resolve().parent.parent, capture_output=True, text=True,
    env=os.environ, timeout=60)
assert probe.returncode == 0 and probe.stdout.strip() == "[]", (probe.stdout, probe.stderr)
print("node import ok — no main/auth/passkey/rpc")

from clicker4ai import main as srv  # noqa: E402
from clicker4ai import auth  # noqa: E402
from clicker4ai.auth import issue_pairing_code  # noqa: E402
from clicker4ai.scope import add_node_roots, node_roots, with_node_roots  # noqa: E402

roots = srv.config.allowed_roots
LOCAL = srv.hub.local_id
assert LOCAL == auth.local_node()["id"] and len(LOCAL) == 8, LOCAL
assert srv.local.roundtrip, "the tests run every hub-node message through JSON"

# ---- roots per node: the pure rules behind `--node`
assert node_roots(None, "n1", LOCAL) is None
assert node_roots(["/a"], LOCAL, LOCAL) == ["/a"] and node_roots(["/a"], "n1", LOCAL) == []
assert node_roots({"n1": "all"}, "n1", LOCAL) is None and node_roots({}, "n1", LOCAL) == []
assert with_node_roots(None, None, None, [LOCAL]) is None
assert with_node_roots({"n1": "all"}, None, [], [LOCAL]) == {}
assert with_node_roots(None, "n1", ["/a"], [LOCAL, "n1"]) == {LOCAL: "all", "n1": ["/a"]}
assert with_node_roots({"n1": ["/a"]}, "n1", [], [LOCAL, "n1"]) == {}
assert with_node_roots({"n1": ["/a"]}, "n1", None, []) == {"n1": "all"}
assert add_node_roots({"n1": ["/a"]}, "n1", ["/b", "/a"]) == {"n1": ["/a", "/b"]}
assert add_node_roots({"n1": "all"}, "n1", ["/b"]) == {"n1": "all"}
assert add_node_roots(None, "n1", ["/b"]) is None
print("roots per node ok — all/node/folders rules")

# ---- migration: roots written before nodes (a plain list) move to the
# local node when the server starts, devices.json copied first
legacy_dir = str(Path(roots[0]))
auth.DEVICES_PATH.write_text(json.dumps({"devices": [
    {"id": "0ldd0001", "name": "legacy scoped", "token_sha256": "x" * 64,
     "created_at": 0, "last_seen": 9e9, "roots": [legacy_dir]},
    {"id": "0ldd0002", "name": "legacy empty", "token_sha256": "y" * 64,
     "created_at": 0, "last_seen": 9e9, "roots": []},
    {"id": "0ldd0003", "name": "legacy all", "token_sha256": "z" * 64,
     "created_at": 0, "last_seen": 9e9}]}))
auth.PAIRING_PATH.write_text(json.dumps({"codes": [
    {"code_sha256": "c" * 64, "expires_at": 9e9, "roots": [legacy_dir]}]}))
legacy_text = auth.DEVICES_PATH.read_text()

with TestClient(srv.app) as client:
    devs = {d["id"]: d for d in json.loads(auth.DEVICES_PATH.read_text())["devices"]}
    assert devs["0ldd0001"]["roots"] == {LOCAL: [legacy_dir]}, devs
    assert devs["0ldd0002"]["roots"] == {}, devs
    assert "roots" not in devs["0ldd0003"], devs
    code = json.loads(auth.PAIRING_PATH.read_text())["codes"][0]
    assert code["roots"] == {LOCAL: [legacy_dir]}, code
    assert auth.DEVICES_BACKUP.read_text() == legacy_text, "no copy before the migration"
    assert oct(auth.DEVICES_BACKUP.stat().st_mode & 0o777) == "0o600"
    assert auth.migrate_roots() == 0, "a second run must change nothing"
    for i in ("0ldd0001", "0ldd0002", "0ldd0003"):
        srv.devices.revoke(i)
    auth.PAIRING_PATH.write_text(json.dumps({"codes": []}))
    print(f"migration ok — roots moved to node {LOCAL}, devices.json copied once")

    r = client.get("/api/state")
    assert r.status_code == 401, f"expected 401, got {r.status_code}"

    r = client.post("/api/login", json={"code": "WRONG-CODE0"})
    assert r.status_code == 401

    code = issue_pairing_code(require_passkey=False)   # passkey_test.py covers the gate
    r = client.post("/api/login", json={"code": code, "name": "smoke test"})
    assert r.status_code == 200, r.text
    r = client.post("/api/login", json={"code": code})
    assert r.status_code == 401, "pairing code must be single use"
    print("pairing login ok")

    r = client.get("/api/state")
    assert r.status_code == 200, r.text
    state = r.json()
    assert "sessions" in state and "defaults" in state
    assert state["node"] == LOCAL, state
    print(f"state ok — {len(state['sessions'])} stored sessions")

    # ---- node:sid routing: a bare id is the local node, an unknown node
    # or session is not found, never an error of another kind
    for sid in ("zzz", f"{LOCAL}:zzz", "0000beef:zzz"):
        r = client.post(f"/api/sessions/{sid}/stop", json={})
        assert r.status_code == 404, (sid, r.status_code, r.text)
    r = client.get("/api/sessions/image", params={"sid": "0000beef:zzz", "id": "x"})
    assert r.status_code == 404, r.text
    print("node:sid routing ok — bare = local, unknown node 404")

    r = client.get("/api/projects")
    assert r.status_code == 200, r.text
    projs = r.json()["projects"]
    print(f"projects ok — {len(projs)} recent projects; first 3:")
    for p in projs[:3]:
        print(f"   {p['name']:32s} {p['session_count']:3d} sessions  {p['path']}")

    if projs:
        cwd = projs[0]["path"]
        r = client.get("/api/projects/sessions", params={"cwd": cwd})
        assert r.status_code == 200, r.text
        sess = r.json()["sessions"]
        print(f"past sessions ok — {len(sess)} for {cwd}; first:")
        for s in sess[:2]:
            print(f"   {s['session_id'][:8]}  {s['summary'][:70]!r}")
        if sess:
            r = client.get("/api/projects/preview",
                           params={"session_id": sess[0]["session_id"], "cwd": cwd})
            assert r.status_code == 200, r.text
            msgs = r.json()["messages"]
            print(f"preview ok — {len(msgs)} messages in tail")

    r = client.get("/api/library")
    assert r.status_code == 200, r.text
    lib = r.json()
    print(f"library ok — {len(lib['skills'])} skills, {len(lib['commands'])} commands, "
          f"{len(lib['agents'])} agents, {len(lib['mcp_servers'])} mcp servers")
    for s in lib["skills"][:5]:
        print(f"   skill: {s['name']} [{s['scope']}{('/' + s['source']) if s['source'] else ''}]")
    for c in lib["commands"][:5]:
        print(f"   cmd:   /{c['name']} [{c['scope']}]  {c['description'][:40]}")
    for m in lib["mcp_servers"]:
        print(f"   mcp:   {m['name']} ({m['transport']}) [{m['scope']}]")

    # one allowed root → browse starts there; several → list of roots (path None)
    top = roots[0] if len(roots) == 1 else None
    r = client.get("/api/browse")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["path"] == top, b
    print(f"browse ok — {len(b['dirs'])} dirs under {b['path'] or 'allowed_roots'}")

    r = client.get("/api/browse", params={"path": "/etc"})
    assert r.json()["path"] == top, "browse escaped allowed_roots!"
    print("browse root confinement ok")

    r = client.get("/api/projects/sessions", params={"cwd": "/etc"})
    assert r.status_code == 403, f"projects.sessions escaped root: {r.status_code}"
    r = client.get("/api/projects/preview", params={"session_id": "../../x", "cwd": roots[0]})
    assert r.status_code == 400, f"bad session id accepted: {r.status_code}"
    print("projects jail + session id validation ok")

    # logout revokes this device (keeps devices.json clean)
    r = client.post("/api/logout", json={})
    assert r.status_code == 200, r.text
    r = client.get("/api/state")
    assert r.status_code == 401, "device must be revoked after logout"
    print("logout ok — device revoked")

# ---- rate limit: numbers always, a chat notice only on a refusal ----
# The SDK reports the limit after every request. The app shows the numbers
# in the status line; the chat hears only of a rejection, naming the window
# that ran out (clicker4ai/events.py).
from claude_agent_sdk.types import RateLimitEvent, RateLimitInfo  # noqa: E402

from clicker4ai.events import normalize_message  # noqa: E402


def _rl(status: str, rtype: str | None = None) -> list[dict]:
    raw = {"unifiedWindows": {
        "five_hour": {"utilization": 0.21, "resetsAt": 1790200000},
        "seven_day": {"utilization": 0.99 if status == "rejected" else 0.82,
                      "resetsAt": 1790600000}}}
    info = RateLimitInfo(status=status, rate_limit_type=rtype, raw=raw)
    return normalize_message(RateLimitEvent(rate_limit_info=info, uuid="u", session_id="s"))


for status in ("allowed", "allowed_warning"):
    evs = _rl(status)
    assert [e["kind"] for e in evs] == ["usage"], evs
    assert evs[0]["windows"]["seven_day"]["utilization"] == 0.82, evs
evs = _rl("rejected", "seven_day")
notice = [e for e in evs if e["kind"] == "notice"]
assert len(notice) == 1 and notice[0]["text"] == "Rate limit reached — weekly limit" \
    and notice[0]["resets_at"] == 1790600000, notice
# no type from the CLI: the fullest window is the one that ran out
notice = [e for e in _rl("rejected") if e["kind"] == "notice"]
assert notice[0]["window"] == "seven_day", notice
print("rate limit ok — no warning in the chat, a refusal names its window")

print("\nALL REST SMOKE TESTS PASSED")
