"""Moving project folders and the trash (clicker4ai/projtrash.py and the
node's projects.* / trash.* methods), in process.

A throwaway C4AI_DATA_DIR and CLAUDE_CONFIG_DIR under e2e_test/ (removed at
exit), hand-made transcripts and a stub `claude` first on PATH that only
records `purge` and `mcp add-json` (purge also deletes the transcript
folder, as the real one does). No real `claude`, no server, never reads
~/.claude.

    timeout -s KILL 300 .venv/bin/python scripts/projects_test.py
"""

import asyncio
import atexit
import json
import os
import re
import shutil
import sys
import tempfile
import threading
from datetime import date
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import ROOT, TEST_ROOT, isolate  # noqa: E402

# environment first: clicker4ai reads it at import (config.CLAUDE_DIR)
data = isolate("projects")
base = Path(tempfile.mkdtemp(prefix="c4ai-projects-claude-", dir=TEST_ROOT)).resolve()
atexit.register(shutil.rmtree, base, True)
CLAUDE = base / "claude"
os.environ["CLAUDE_CONFIG_DIR"] = str(CLAUDE)
WORK = base / "work"
WORK.mkdir()
(data / "config.json").write_text(json.dumps({"allowed_roots": [str(WORK)]}))

# the stub claude: logs its calls, purge deletes the project's transcripts
BIN = base / "bin"
BIN.mkdir()
LOG = base / "claude-calls.log"
(BIN / "claude").write_text(f"""#!/bin/sh
echo "$(pwd)|$*" >> "{LOG}"
if [ "$1" = purge ]; then
  d=$(printf '%s' "$3" | sed 's/[^a-zA-Z0-9]/-/g')
  rm -rf "{CLAUDE}/projects/$d"
fi
exit 0
""")
(BIN / "claude").chmod(0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"

from clicker4ai import node_rpc, projects, projtrash, rpc, trust  # noqa: E402
from clicker4ai.config import SESSIONS_DIR, NodeConfig  # noqa: E402
from clicker4ai.node_rpc import NodeCtx, RpcError  # noqa: E402
from clicker4ai.scope import Scope  # noqa: E402
from clicker4ai.sessions import FolderBusy, SessionManager  # noqa: E402

fails = 0


def check(cond, what: str) -> None:
    global fails
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        fails += 1


def munged(p: Path) -> Path:
    return CLAUDE / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(p))


n = 0


def transcript(cwd: Path) -> str:
    global n
    n += 1
    sid = f"00000000-0000-4000-8000-{n:012d}"
    folder = munged(cwd)
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "user", "cwd": str(cwd), "sessionId": sid, "uuid": f"u{n}",
             "timestamp": f"{date(2026, 11, 20)}T10:00:00.000Z",
             "message": {"role": "user", "content": f"hello {n}"}},
            {"type": "assistant", "cwd": str(cwd), "sessionId": sid, "uuid": f"a{n}",
             "parentUuid": f"u{n}", "timestamp": f"{date(2026, 11, 20)}T10:00:05.000Z",
             "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}]}}]
    (folder / f"{sid}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return sid


def session_meta(sid: str, cwd: Path, title: str) -> None:
    d = SESSIONS_DIR / sid
    d.mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"sid": sid, "cwd": str(cwd), "title": title}))


# --- the tree ---
A = WORK / "alpha"                 # transcripts, an entry with a local MCP server
T = WORK / "tymczasowe"            # holds projects
X, Y, PLAIN = T / "x", T / "y", T / "plain"
for d in (A, X / ".git", Y, PLAIN):
    d.mkdir(parents=True)
(Y / "CLAUDE.md").write_text("# y\n")
(PLAIN / "notes.txt").write_text("not a project\n")
(A / "README.md").write_text("alpha\n")
transcript(A)
y_sid = transcript(Y)
CLAUDE.mkdir(exist_ok=True)
(CLAUDE / ".claude.json").write_text(json.dumps({"projects": {
    str(A): {"hasTrustDialogAccepted": True,
             "mcpServers": {"notes": {"type": "stdio", "command": "notes-mcp"}}},
}}))
session_meta("aaaa000001", A, "alpha chat")
session_meta("yyyy000001", Y, "y chat")


def view(**kw) -> dict:
    v = {"id": "dev1", "roots": None, "manage_projects": True, "confirmed": True,
         "stepup_ok": True}
    v.update(kw)
    return v


async def call(m, method: str, params: dict, **kw):
    v = view(**kw)
    ctx = NodeCtx(v, Scope([WORK]))
    return await node_rpc.dispatch(m, NodeConfig(allowed_roots=[str(WORK)]), ctx,
                                   method, dict(params))


async def refused(m, method, params, code, **kw) -> dict | None:
    try:
        await call(m, method, params, **kw)
    except RpcError as e:
        # a refusal without data has e.data None: still the expected one
        return (e.data or {}) if e.code == code else {"wrong_code": e.code, "msg": e.message}
    return None


def codes(data: dict | None) -> list[str]:
    return [b["code"] for b in (data or {}).get("blockers", [])]


async def main() -> None:
    m = SessionManager(max_runners=6)
    m.load(["aaaa000001", "yyyy000001"])
    check(set(m.runners) == {"aaaa000001", "yyyy000001"}, "test sessions loaded")

    # --- permissions ---
    d = await refused(m, "projects.trash", {"path": str(PLAIN), "kind": "folder"},
                      "forbidden", manage_projects=False)
    check(d is not None and "wrong_code" not in d, "trash a folder needs manage_projects")
    d = await refused(m, "projects.trash", {"path": str(PLAIN), "kind": "folder"},
                      "stepup_required", confirmed=False)
    check(d is not None and "wrong_code" not in d, "trash needs a fresh passkey")
    d = await refused(m, "projects.trash", {"path": str(PLAIN), "kind": "folder"},
                      "forbidden", confirmed=None)
    check(d is not None and "wrong_code" not in d, "without any passkey: CLI only")
    d = await refused(m, "projects.trash", {"path": str(base / "elsewhere"), "kind": "folder"},
                      "forbidden")
    check(d is not None and "wrong_code" not in d, "outside the scope refused")
    d = await refused(m, "trash.list", {}, "forbidden", manage_projects=False)
    check(d is not None and "wrong_code" not in d, "trash list needs manage_projects")

    # --- blockers ---
    r = await call(m, "projects.check", {"path": str(WORK), "action": "trash"})
    check("root" in codes(r), "allowed root cannot go")
    r = await call(m, "projects.check", {"path": str(T), "action": "trash"})
    nested = next((b for b in r["blockers"] if b["code"] == "nested"), None)
    check(nested is not None and set(nested["paths"]) == {str(X), str(Y)},
          f"nested projects found: {nested and nested['paths']}")
    # a blocked action shows only why: no walk through the tree for it
    check("size" not in r and "files" not in r, "no size for a blocked action")
    r = await call(m, "projects.check", {"path": str(PLAIN), "action": "trash"})
    check(not r["blockers"] and r["size"] > 0 and r["files"] == 1,
          f"size and files counted ({r.get('blockers')}, {r.get('files')})")
    r = await call(m, "projects.check", {"path": str(PLAIN), "action": "trash",
                                         "_device_roots": [str(PLAIN)]})
    check("root" in codes(r), "another device's folder cannot go")
    r = await call(m, "projects.check", {"path": str(X), "action": "trash"})
    check(r["blockers"] == [] and r["git"] is not None, "a git project may go (git state shown)")

    # --- trash x, y, then tymczasowe; restore ---
    r = await call(m, "projects.trash", {"path": str(X), "kind": "folder"})
    check(r["ok"] and not X.exists(), "x in the trash")
    d = await refused(m, "projects.trash", {"path": str(T), "kind": "folder"}, "blocked")
    check(codes(d) == ["nested"], f"tymczasowe still holds y ({codes(d)})")
    r = await call(m, "projects.trash", {"path": str(Y), "kind": "folder"})
    check(not Y.exists() and not munged(Y).exists() and "yyyy000001" not in m.runners
          and not (SESSIONS_DIR / "yyyy000001").exists(),
          "y in the trash with transcripts and its session")
    r = await call(m, "projects.trash", {"path": str(T), "kind": "folder"})
    check(not T.exists(), "tymczasowe in the trash once empty of projects")
    lst = await call(m, "trash.list", {})
    check(len(lst["entries"]) == 3 and lst["days"] == 30, "three entries listed")
    by_path = {e["path"]: e["id"] for e in lst["entries"]}
    d = await refused(m, "trash.restore", {"id": by_path[str(Y)]}, "blocked")
    check(codes(d) == ["dest_parent"], "y cannot come back before tymczasowe")
    await call(m, "trash.restore", {"id": by_path[str(T)]})
    await call(m, "trash.restore", {"id": by_path[str(Y)]})
    check(T.is_dir() and (Y / "CLAUDE.md").exists() and munged(Y).is_dir()
          and "yyyy000001" in m.runners, "tymczasowe and y restored with session")

    # --- move tymczasowe with y inside ---
    T2 = WORK / "tymczasowe-2"
    d = await refused(m, "projects.move", {"path": str(T), "dest": str(A)}, "blocked")
    check(codes(d) == ["dest_exists"], "move onto an existing folder refused")
    d = await refused(m, "projects.move", {"path": str(T), "dest": str(Y / "in")}, "blocked")
    check("dest_inside" in codes(d), "move into itself refused")
    r = await call(m, "projects.move", {"path": str(T), "dest": str(T2)})
    Y2 = T2 / "y"
    check(r["path"] == str(T2) and (Y2 / "CLAUDE.md").exists() and munged(Y2).is_dir()
          and not munged(Y).exists(), "tymczasowe moved with y's transcripts")
    check(m.runners["yyyy000001"].cwd == str(Y2)
          and json.loads((SESSIONS_DIR / "yyyy000001" / "meta.json").read_text())["cwd"] == str(Y2),
          "y's session follows")
    projects.forget_cache()
    listed = {p["path"] for p in projects.recent_projects(100) if p["exists"]}
    check(str(Y2) in listed, f"moved project listed under the new path ({sorted(listed)})")
    past, _ = projects.past_sessions(str(Y2))
    check([s["session_id"] for s in past] == [y_sid], "its past session found there")

    # --- move alpha: trust and local MCP follow ---
    A2 = WORK / "alpha-2"
    LOG.write_text("")
    r = await call(m, "projects.move", {"path": str(A), "dest": str(A2)})
    calls = LOG.read_text().splitlines()
    check(any(c.startswith(f"{A2}|mcp add-json -s local notes ") for c in calls),
          f"local MCP re-added in the new folder ({calls})")
    trusted = json.loads((data / "trusted.json").read_text())
    check(str(A2) in trusted and str(A) not in trusted, "trust moved to the new path")
    check(r["mcp_failed"] == [], "no MCP failures")

    # --- a live session blocks ---
    m.runners["aaaa000001"].client = object()
    d = await refused(m, "projects.trash", {"path": str(A2), "kind": "data"}, "blocked")
    check(codes(d) == ["live"], "a running session blocks")
    m.runners["aaaa000001"].client = None

    # --- a session that starts while the checks run blocks too ---
    plain_check = node_rpc._check

    def racing(a, action, config, known):
        m.runners["aaaa000001"].client = object()
        return plain_check(a, action, config, known)
    node_rpc._check = racing
    for method, params in (("projects.trash", {"path": str(A2), "kind": "data"}),
                           ("projects.move", {"path": str(A2), "dest": str(WORK / "alpha-3")})):
        m.runners["aaaa000001"].client = None
        d = await refused(m, method, params, "blocked")
        check(codes(d) == ["live"] and "aaaa000001" in m.runners and A2.is_dir()
              and munged(A2).is_dir(), f"{method}: a session started meanwhile blocks")
    node_rpc._check = plain_check
    m.runners["aaaa000001"].client = None

    # --- clear only the Claude data ---
    r = await call(m, "projects.trash", {"path": str(A2), "kind": "data"},
                   manage_projects=False)
    check(A2.is_dir() and not munged(A2).exists() and "aaaa000001" not in m.runners,
          "data cleared, folder kept (no manage grant needed)")
    lst = await call(m, "trash.list", {})
    data_id = next(e["id"] for e in lst["entries"] if e["kind"] == "data")
    await call(m, "trash.restore", {"id": data_id})
    check(munged(A2).is_dir() and "aaaa000001" in m.runners, "data restored")

    # --- CLI restore marker ---
    projtrash.mark_restored(["s1", "s2"])
    projtrash.mark_restored(["s2", "s3"])
    check(projtrash.take_restored() == ["s1", "s2", "s3"] and projtrash.take_restored() == [],
          "restored marker merges and is taken once")

    # --- the sweep after 30 days ---
    await call(m, "projects.trash", {"path": str(Y2), "kind": "folder"})
    entry = (await call(m, "trash.list", {}))["entries"][0]
    LOG.write_text("")
    check(projtrash.sweep(entry["trashed_at"] + 29 * 86_400_000) == [], "kept for 29 days")
    gone = projtrash.sweep(entry["trashed_at"] + 30 * 86_400_000 + 1)
    calls = LOG.read_text().splitlines()
    # x, trashed at the start and never restored, is older and goes too
    check(entry["id"] in gone and len(gone) == 2 and any(c.endswith(f"|purge -y {Y2}") for c in calls)
          and not munged(Y2).exists() and not (projtrash.TRASH_DIR / entry["id"]).exists(),
          f"swept after 30 days with claude purge ({calls})")
    # a path with transcripts again is not purged
    await call(m, "projects.trash", {"path": str(T2 / "plain"), "kind": "folder"})
    e2 = (await call(m, "trash.list", {}))["entries"][0]
    LOG.write_text("")
    projtrash.delete_entry(e2["id"])
    check(LOG.read_text() == "", "no transcripts in the entry: no purge")

    # a "clear" swept while its folder is in use: no purge (it would drop
    # the folder's ~/.claude.json entry), the transcripts just go
    await call(m, "projects.trash", {"path": str(A2), "kind": "data"})
    e3 = (await call(m, "trash.list", {}))["entries"][0]
    LOG.write_text("")
    projtrash.delete_entry(e3["id"])
    check(LOG.read_text() == "" and A2.is_dir() and not munged(A2).exists()
          and not (projtrash.TRASH_DIR / e3["id"]).exists(),
          "cleared data of a live folder deleted without purge")

    # --- two paths that share one transcript folder ---
    S1, S2 = WORK / "sh_app", WORK / "sh-app"
    for d in (S1, S2):
        d.mkdir()
        transcript(d)
    projects.forget_cache()
    for action in ("trash", "clear"):
        r = await call(m, "projects.check", {"path": str(S1), "action": action})
        shared = [b for b in r["blockers"] if b["code"] == "shared_data"]
        check(shared and shared[0]["path"] == str(S2), f"{action}: shared folder blocks ({r['blockers']})")
    d = await refused(m, "projects.move", {"path": str(S1), "dest": str(WORK / "sh3")}, "blocked")
    check("shared_data" in codes(d) and S1.is_dir() and munged(S1).is_dir(),
          "move of a shared one refused, nothing moved")

    # --- a rename of only "_" / "-" keeps the transcript folder ---
    R1, R2 = WORK / "ren_x", WORK / "ren-x"
    R1.mkdir()
    transcript(R1)
    projects.forget_cache()
    r = await call(m, "projects.move", {"path": str(R1), "dest": str(R2)})
    check(r["ok"] and R2.is_dir() and not R1.exists() and munged(R2).is_dir(),
          "rename keeping the folder name allowed")

    # --- manage_projects only where the device has every folder ---
    hub = SimpleNamespace(local_id="L", nodes=lambda: [{"id": "L"}, {"id": "R"}])
    for roots, here, anywhere in ((None, True, True), ({"L": "all"}, True, True),
                                  ({"R": "all"}, False, True),
                                  ({"L": [str(WORK)]}, False, False), ([str(WORK)], False, False)):
        dev = {"id": "d", "roots": roots, "manage_projects": True}
        v = rpc.device_view(hub, dev, "L")
        check(v["manage_projects"] is here and rpc.manages_projects_somewhere(hub, dev) is anywhere,
              f"manage_projects with roots {roots}: here {here}, somewhere {anywhere}")

    # --- a transcript folder name over 200 characters (a hash at the end) ---
    L = WORK / ("long-" + "a" * 160)
    L.mkdir()
    long_dir = munged(L).name[:projtrash.DIR_NAME_MAX] + "-1a2b3c"
    (CLAUDE / "projects" / long_dir).mkdir()
    check(projtrash.existing_dir(str(L)) == long_dir, "hashed transcript folder found by prefix")
    for action, extra in (("trash", {}), ("move", {"dest": str(WORK / "short")})):
        r = await call(m, "projects.check", {"path": str(L), "action": action, **extra})
        check("long_name" in codes(r), f"{action}: long transcript folder name blocks ({codes(r)})")

    # --- nothing starts in a folder while it moves ---
    MV, MV2 = WORK / "moving", WORK / "moving-2"
    (MV / "sub").mkdir(parents=True)
    session_meta("mmmm000001", MV, "moving chat")
    m.load(["mmmm000001"])
    trust.add(str(MV / "sub"))   # past the trust check, to the busy one
    plain_move = projtrash.move

    started, release = threading.Event(), threading.Event()

    def slow_move(*a, **kw):
        # holds the move (in its thread) until the checks below are done
        started.set()
        release.wait(30)
        return plain_move(*a, **kw)
    projtrash.move = slow_move
    try:
        moving = asyncio.create_task(call(m, "projects.move", {"path": str(MV), "dest": str(MV2)}))
        await asyncio.to_thread(started.wait, 30)
        try:
            await m.make_room(m.runners["mmmm000001"])
            busy = False
        except FolderBusy:
            busy = True
        check(busy, "a session in the folder cannot start during the move")
        d = await refused(m, "sessions.create", {"cwd": str(MV / "sub")}, "folder_busy")
        check(d is not None and "wrong_code" not in d, f"no new session in it during the move ({d})")
        release.set()
        await moving
    finally:
        release.set()
        projtrash.move = plain_move
    check(not m.busy_paths and m.runners["mmmm000001"].cwd == str(MV2),
          "after the move the folder is free and the session follows")
    await m.make_room(m.runners["mmmm000001"])   # raises if still busy

    # --- a move across filesystems ---
    plain_rename = os.rename

    def exdev(src, dst, *a, **kw):
        if "xfs-" in str(src):
            raise OSError(18, "Invalid cross-device link")
        return plain_rename(src, dst, *a, **kw)
    projtrash.os.rename = exdev
    try:
        # the source cannot be deleted whole: the full copy stays, no error
        src, dst = base / "xfs-a", base / "xfs-a-to"
        (src / "ro").mkdir(parents=True)
        (src / "ro" / "f.txt").write_text("keep me\n")
        (src / "g.txt").write_text("g\n")
        (src / "ro").chmod(0o500)
        projtrash._move(src, dst)
        check((dst / "ro" / "f.txt").read_text() == "keep me\n" and (dst / "g.txt").exists(),
              "copy kept when the source cannot be deleted")
        (src / "ro").chmod(0o700)
        (dst / "ro").chmod(0o700)
        # the copy fails: the partial copy goes, the source stays whole
        src, dst = base / "xfs-b", base / "xfs-b-to"
        src.mkdir()
        (src / "a.txt").write_text("a\n")
        (src / "secret.txt").write_text("s\n")
        (src / "secret.txt").chmod(0)
        try:
            projtrash._move(src, dst)
            raised = False
        except OSError:
            raised = True
        check(raised and not dst.exists() and (src / "a.txt").exists(),
              "failed copy removed, source whole")
        (src / "secret.txt").chmod(0o600)
    finally:
        projtrash.os.rename = plain_rename

    # --- two live projects share one transcript folder ("/" and "-" fold) ---
    mine, other = WORK / "pp" / "proj", WORK / "pp-proj"
    mine.mkdir(parents=True)
    other.mkdir()
    own_sid, other_sid = transcript(mine), transcript(other)
    check(munged(mine) == munged(other), "colliding projects share a transcript folder")
    narrow = Scope([mine])
    listed = {s["session_id"]: s["cwd"] for s in projects.past_sessions(str(mine))[0]}
    check(listed.get(own_sid) == str(mine), "own session listed under its project")
    check(not narrow.contains(listed.get(other_sid)),
          f"other project's session is not in this scope: {listed.get(other_sid)}")
    check(projects.session_cwd(own_sid, str(mine)) == str(mine), "own session found")
    found = projects.session_cwd(other_sid, str(mine))
    check(found is None or not narrow.contains(found),
          f"other project's session refused for rename/preview: {found}")
    # a project moved away: its transcript records a path that is gone, the
    # folder it lies in still decides
    gone = WORK / "pp" / "proj-gone"
    gone_sid = transcript(gone)
    shutil.move(str(munged(gone) / f"{gone_sid}.jsonl"), str(munged(mine) / f"{gone_sid}.jsonl"))
    check(projects.owner_cwd(str(mine), str(gone)) == str(mine),
          "recorded path that no longer exists: the folder decides")
    check(projects.owner_cwd(str(mine), str(other)) == str(other),
          "recorded path that is another live project: it decides")

    # --- MCP endpoints shown to a device carry no credentials ---
    from clicker4ai import library  # noqa: E402
    mcp_proj = WORK / "mcp-proj"
    mcp_proj.mkdir()
    (mcp_proj / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "p": {"url": "https://h.example/p?token=SECRET3"}}}))
    library.CLAUDE_JSON.write_text(json.dumps({
        "mcpServers": {
            "a": {"type": "http",
                  "url": "https://user:SECRET0@h.example:8443/x/sse?token=SECRET1#SECRET4"},
            "b": {"command": "/usr/bin/node --key=SECRET2", "args": ["--key=SECRET2"]},
        },
        "projects": {str(mcp_proj): {"mcpServers": {
            "l": {"url": "https://h.example/l?k=SECRET5"}}}},
    }))
    library._claude_json_cache = None
    servers = library._mcp_servers(str(mcp_proj))
    blob = json.dumps(servers) + trust._mcp_note(mcp_proj / ".mcp.json")
    check(not re.search(r"SECRET\d", blob), f"MCP detail/note without credentials: {blob}")
    details = {s["name"]: s["detail"] for s in servers}
    check(details.get("a") == "https://h.example:8443/x/sse",
          f"MCP url keeps scheme, host, port, path: {details.get('a')}")
    check(details.get("b") == "node", f"MCP command shows the program only: {details.get('b')}")
    check(details.get("p") == "https://h.example/p" and details.get("l") == "https://h.example/l",
          "project and local MCP urls redacted too")

    await m.shutdown()


asyncio.run(main())
print(f"\n{'all ok' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
