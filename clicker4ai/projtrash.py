"""Project folders: moving (renaming) them and the trash.

A *project* is a folder that Claude Code or this server knows (an entry in
~/.claude.json, transcripts, a session here) or that looks like one: a .git
folder, .claude/ or CLAUDE.md. Claude Code deletes old transcripts on its
own (cleanupPeriodDays), so a project may have lost them and still be one.

Rules (agreed with the user):
  - a device's folders (its roots), allowed_roots, the home directory and
    the server's own directories are never moved or trashed, nor is a folder
    that holds one of them;
  - a folder goes to the trash only when no project lies below it: the
    projects inside go first, one by one; a move takes them along;
  - nothing happens while a session in the folder runs (a live `claude`
    process or True View);
  - the trash keeps everything TRASH_DAYS, then the sweep deletes it.

Trash entry: TRASH_DIR/<id>/
    entry.json   {id, kind, path, trashed_at, by, claude: [{path, dir}],
                  sessions: [sid], size, files}
    folder/      the folder itself (kind "folder"; kind "data" keeps it)
    claude/<d>   its transcript folders from ~/.claude/projects
    sessions/<s> its sessions' folders from DATA_DIR/sessions

~/.claude.json is only read (trust.py: every `claude` rewrites it, a second
writer could lose an update). A move re-adds the folder's local MCP servers
with `claude mcp add-json -s local` in the new place and leaves the old
entry, which the app does not list (its folder is gone). Final deletion
puts the transcripts back and runs `claude purge`, which also takes the
entry, file history and prompt history; if the old path has transcripts
again by then, purge would take those too, so it is skipped.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

from .config import (CLAUDE_DIR, DATA_DIR, INCOGNITO_DIR, PROTECTED_DIRS,
                     SESSIONS_DIR, secure_dir, write_private)

log = logging.getLogger("clicker4ai.projects")

TRASH_DIR = DATA_DIR / "trash"
TRASH_DAYS = 30
# folders moved from the app: Claude Code lists a moved transcript under the
# cwd it was started in, so projects.py and search.py learn the new paths here
MOVED_PATH = DATA_DIR / "moved.json"
# sessions a CLI `trash restore` put back; the server loads them (node.py)
RESTORED_PATH = TRASH_DIR / "restored.json"
PROJECTS = CLAUDE_DIR / "projects"
DIR_NAME_MAX = 200          # longer names get a hash we cannot reproduce
WALK_MAX = 50_000           # folders looked at for projects inside
# .claude: a project's own settings (.claude/CLAUDE.md), not one inside it
SKIP_WALK = {"node_modules", ".git", ".venv", "venv", "__pycache__",
             ".tox", ".mypy_cache", ".pytest_cache", ".claude"}
NESTED_SHOWN = 20
CLAUDE_TIMEOUT = 60


class ProjectError(Exception):
    """A refusal; `code` is one of the blocker codes the app translates."""
    def __init__(self, code: str, message: str, data: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data or {}


# ---------------- what is a project ----------------

def dir_name(path: str) -> str:
    """Claude Code's folder name for `path` under ~/.claude/projects."""
    return re.sub(r"[^a-zA-Z0-9]", "-", unicodedata.normalize("NFC", path))


def existing_dir(path: str) -> str | None:
    """The name of `path`'s transcript folder under ~/.claude/projects, if
    there is one. A name over DIR_NAME_MAX gets a hash we cannot reproduce,
    so its first DIR_NAME_MAX characters decide (as watch.project_dir)."""
    name = dir_name(path)
    if len(name) <= DIR_NAME_MAX:
        return name if (PROJECTS / name).is_dir() else None
    prefix = name[:DIR_NAME_MAX] + "-"
    with contextlib.suppress(OSError):
        for entry in PROJECTS.iterdir():
            if entry.name.startswith(prefix) and entry.is_dir():
                return entry.name
    return None


def _under(p: str | Path, folder: Path) -> bool:
    try:
        return Path(p).is_relative_to(folder)
    except (TypeError, ValueError):
        return False


def _claude_json() -> dict:
    from .library import _read_claude_json
    return _read_claude_json().get("projects") or {}


def known_paths(extra: list[str] = ()) -> set[str]:
    """Every path with Claude data: ~/.claude.json entries, the cwds the
    transcripts record, folders moved from the app, and `extra` (the cwds
    of this server's sessions)."""
    from . import projects
    out = set(_claude_json()) | set(moved_paths()) | set(extra)
    with contextlib.suppress(Exception):
        out |= {p["path"] for p in projects.recent_projects(limit=10 ** 6)}
    # recent_projects keeps one path per transcript folder; paths that only
    # differ in "_" vs "-" share a folder and both must be known, or moving
    # one would silently clear the other's data
    try:
        from claude_agent_sdk import list_sessions
        out |= {i.cwd for i in list_sessions() if i.cwd}
    except Exception:
        pass
    return out


def _looks_like_project(p: Path) -> bool:
    try:
        return ((p / ".git").is_dir() or (p / ".claude").is_dir()
                or (p / "CLAUDE.md").is_file())
    except OSError:
        return False


def nested_projects(folder: Path, known: set[str]) -> list[str]:
    """Projects strictly below `folder`: known paths that still exist, and
    folders that look like projects (not descending into one found)."""
    found = {k for k in known
             if _under(k, folder) and Path(k) != folder and Path(k).is_dir()}
    seen = 0
    for dirpath, dirnames, _files in os.walk(folder):
        d = Path(dirpath)
        if d != folder and (dirpath in known or _looks_like_project(d)):
            found.add(dirpath)
            dirnames[:] = []
            continue
        dirnames[:] = [n for n in dirnames if n not in SKIP_WALK]
        seen += 1
        if seen > WALK_MAX:
            raise ProjectError("too_big", "too many folders inside to check")
    return sorted(found)


def folder_size(folder: Path) -> tuple[int, int]:
    """(bytes, files) under `folder`, symlinks not followed."""
    size = files = 0
    for dirpath, _dirnames, filenames in os.walk(folder):
        for name in filenames:
            with contextlib.suppress(OSError):
                size += os.lstat(os.path.join(dirpath, name)).st_size
                files += 1
    return size, files


def git_state(folder: Path) -> dict | None:
    """Uncommitted changes and commits not on the upstream, for a git repo;
    `unpushed` None = the branch has no upstream."""
    if not (folder / ".git").exists() or shutil.which("git") is None:
        return None

    def git(*args: str) -> str | None:
        try:
            r = subprocess.run(["git", "-C", str(folder), *args], capture_output=True,
                               text=True, timeout=10, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return r.stdout if r.returncode == 0 else None

    status = git("status", "--porcelain")
    ahead = git("rev-list", "--count", "@{u}..HEAD")
    return {"changes": len(status.splitlines()) if status is not None else None,
            "unpushed": int(ahead.strip()) if ahead and ahead.strip().isdigit() else None}


def claude_dirs(folder: Path, known: set[str], only_self: bool = False) -> list[dict]:
    """Transcript folders of `folder` (and of every known path below it)
    that exist: [{path, dir}]."""
    out, names = [], set()
    paths = {str(folder)} | ({k for k in known if _under(k, folder)} if not only_self else set())
    for p in sorted(paths):
        name = existing_dir(p)
        if name is None or name in names:
            continue
        names.add(name)
        out.append({"path": p, "dir": name})
    return out


def _shared(folder: Path, known: set[str], only_self: bool) -> str | None:
    """A known path that stays but keeps its transcripts in a folder that
    would go: dir_name() maps "_", "-", "/" and the rest alike, so
    /x/my_app and /x/my-app share one folder under ~/.claude/projects."""
    dirs = {d["dir"] for d in claude_dirs(folder, known, only_self)}
    for k in sorted(known):
        goes = k == str(folder) or (not only_self and _under(k, folder))
        if not goes and existing_dir(k) in dirs:
            return k
    return None


# ---------------- checks ----------------

def _fixed(device_roots: list[str], allowed_roots: list[str]) -> list[Path]:
    """Folders that may never move or go: every device's and the node's
    roots, the home directory and the server's own directories: its data,
    its code (the checkout, or a node's copy) and the Python it runs on."""
    out = [Path.home().resolve(), *PROTECTED_DIRS,
           Path(__file__).resolve().parents[1], Path(sys.prefix).resolve()]
    code_root = os.environ.get("C4AI_CODE_ROOT")
    if code_root:
        out.append(Path(code_root).resolve())
    for raw in [*device_roots, *allowed_roots]:
        with contextlib.suppress(OSError, RuntimeError):
            out.append(Path(raw).expanduser().resolve())
    return out


def blockers(path: Path, action: str, *, known: set[str], device_roots: list[str],
             allowed_roots: list[str], live: list[str], dest: Path | None = None) -> list[dict]:
    """Why `action` ("trash", "move", "clear") cannot run on `path`;
    [] = it can. Each blocker: {code, ...data for the app's text}."""
    out: list[dict] = []
    if action != "clear":
        if not path.is_dir():
            return [{"code": "not_dir"}]
        for f in _fixed(device_roots, allowed_roots):
            if f == path or _under(f, path):
                out.append({"code": "root", "root": str(f)})
                break
        if path.is_relative_to(INCOGNITO_DIR):
            out.append({"code": "root", "root": str(INCOGNITO_DIR)})
    if live:
        out.append({"code": "live", "titles": live})
    if action == "trash":
        try:
            nested = nested_projects(path, known)
        except ProjectError as e:
            out.append({"code": e.code})
        else:
            if nested:
                out.append({"code": "nested", "count": len(nested),
                            "paths": nested[:NESTED_SHOWN]})
    if action == "move":
        if dest is None:
            out.append({"code": "dest_missing"})
        elif dest.exists():
            out.append({"code": "dest_exists", "dest": str(dest)})
        elif dest == path or _under(dest, path):
            out.append({"code": "dest_inside"})
        elif not dest.parent.is_dir():
            out.append({"code": "dest_parent", "dest": str(dest.parent)})
        elif any(_under(dest, f) for f in PROTECTED_DIRS):
            out.append({"code": "root", "root": str(dest)})
        else:
            for item in claude_dirs(path, known):
                new = str(dest) + item["path"][len(str(path)):]
                if len(dir_name(new)) > DIR_NAME_MAX:
                    out.append({"code": "long_name", "path": new})
                    break
                # a rename of only "_", "-", "." keeps the same folder
                if dir_name(new) != item["dir"] and (PROJECTS / dir_name(new)).exists():
                    out.append({"code": "dest_data", "path": new})
                    break
    other = _shared(path, known, only_self=action == "clear")
    if other:
        out.append({"code": "shared_data", "path": other})
    if action in ("trash", "move"):
        for item in claude_dirs(path, known):
            if len(item["dir"]) > DIR_NAME_MAX:
                out.append({"code": "long_name", "path": item["path"]})
                break
    return out


def summary(path: Path, action: str, *, known: set[str], sessions: int,
            blocked: list[dict]) -> dict:
    """What the confirmation shows: size, git state, transcripts, sessions."""
    only_self = action == "clear"
    dirs = claude_dirs(path, known, only_self=only_self)
    transcripts = sum(len(list((PROJECTS / d["dir"]).glob("*.jsonl"))) for d in dirs)
    out = {"path": str(path), "action": action, "blockers": blocked,
           "transcripts": transcripts, "sessions": sessions,
           "trash_days": TRASH_DAYS,
           "mcp": sum(map(len, local_mcp(path, known).values())) if action == "move" else 0}
    # a blocked action shows only why: no walk through a big tree for it
    if action != "clear" and path.is_dir() and not blocked:
        out["size"], out["files"] = folder_size(path)
        out["git"] = git_state(path)
    return out


# ---------------- moves on disk ----------------

def _move(src: Path, dst: Path) -> None:
    """Rename, or copy and delete across filesystems. A failed copy is
    removed (the source is whole); once the copy is whole, a failed delete
    of the source leaves its remains and the move counts as done, so an
    undo never deletes the only full copy."""
    try:
        os.rename(src, dst)
    except OSError as e:
        if e.errno != 18:   # EXDEV
            raise
        try:
            shutil.copytree(src, dst, symlinks=True)
        except BaseException:
            shutil.rmtree(dst, ignore_errors=True)
            raise
        try:
            shutil.rmtree(src)
        except OSError as err:
            log.warning("moved %s to %s, but its remains stay: %s", src, dst, err)


@contextlib.contextmanager
def _locked():
    """One trash operation at a time, also between the server and the CLI."""
    secure_dir(TRASH_DIR)
    with open(TRASH_DIR / ".lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _undo(done: list[tuple[Path, Path]]) -> bool:
    """Move back what moved; False = something stayed where it went."""
    whole = True
    for src, dst in reversed(done):
        try:
            _move(dst, src)
        except OSError as e:
            whole = False
            log.error("could not move %s back to %s: %s", dst, src, e)
    return whole


def trash(path: Path, kind: str, *, known: set[str], sessions: list[str],
          by: str | None) -> dict:
    """Put `path` (kind "folder") or only its Claude data (kind "data") in
    the trash, with the given sessions' folders (already unloaded by the
    caller). Returns the entry."""
    with _locked():
        eid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        edir = TRASH_DIR / eid
        secure_dir(edir)
        dirs = claude_dirs(path, known, only_self=kind == "data")
        entry = {"id": eid, "kind": kind, "path": str(path),
                 "trashed_at": int(time.time() * 1000), "by": by,
                 "claude": dirs, "sessions": list(sessions)}
        if kind == "folder":
            entry["size"], entry["files"] = folder_size(path)
        done: list[tuple[Path, Path]] = []
        try:
            write_private(edir / "entry.json", entry)
            if dirs:
                secure_dir(edir / "claude")
            for d in dirs:
                pair = (PROJECTS / d["dir"], edir / "claude" / d["dir"])
                _move(*pair)
                done.append(pair)
            if sessions:
                secure_dir(edir / "sessions")
            for sid in sessions:
                pair = (SESSIONS_DIR / sid, edir / "sessions" / sid)
                if pair[0].is_dir():
                    _move(*pair)
                    done.append(pair)
            if kind == "folder":
                pair = (path, edir / "folder")
                _move(*pair)
                done.append(pair)
        except BaseException:
            # what could not go back lives only in the entry: it stays
            if _undo(done):
                shutil.rmtree(edir, ignore_errors=True)
            else:
                log.error("trash of %s failed half way; entry %s kept", path, eid)
            raise
        from . import projects
        projects.forget_cache()
        return entry


def _entries() -> list[dict]:
    out = []
    for f in sorted(TRASH_DIR.glob("*/entry.json")) if TRASH_DIR.is_dir() else []:
        try:
            e = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(e, dict) and e.get("id") == f.parent.name:
            e["expires_at"] = e.get("trashed_at", 0) + TRASH_DAYS * 86_400_000
            out.append(e)
    return out


def entries(contains=None) -> list[dict]:
    """Trash entries, newest first; `contains(path)` filters by scope."""
    out = [e for e in _entries() if contains is None or contains(e.get("path"))]
    return sorted(out, key=lambda e: e.get("trashed_at", 0), reverse=True)


def get(eid: str) -> dict | None:
    if not isinstance(eid, str) or not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", eid):
        return None
    return next((e for e in _entries() if e["id"] == eid), None)


def restore_blockers(e: dict) -> list[dict]:
    out = []
    path = Path(e["path"])
    if e.get("kind") == "folder":
        if path.exists():
            out.append({"code": "dest_exists", "dest": str(path)})
        elif not path.parent.is_dir():
            out.append({"code": "dest_parent", "dest": str(path.parent)})
    for d in e.get("claude") or []:
        if (PROJECTS / d["dir"]).exists():
            out.append({"code": "dest_data", "path": d["path"]})
            break
    for sid in e.get("sessions") or []:
        if (SESSIONS_DIR / sid).exists():
            out.append({"code": "session_exists", "sid": sid})
            break
    return out


def restore(eid: str) -> dict:
    """Put an entry back where it came from. Returns the entry; the caller
    loads its sessions."""
    with _locked():
        e = get(eid)
        if e is None:
            raise ProjectError("not_found", "no such trash entry")
        blocked = restore_blockers(e)
        if blocked:
            raise ProjectError(blocked[0]["code"], "cannot restore: the place is taken",
                               {"blockers": blocked})
        edir = TRASH_DIR / eid
        done: list[tuple[Path, Path]] = []
        try:
            if e.get("kind") == "folder":
                pair = (edir / "folder", Path(e["path"]))
                _move(*pair)
                done.append(pair)
            for d in e.get("claude") or []:
                src = edir / "claude" / d["dir"]
                if src.is_dir():
                    secure_dir(PROJECTS)
                    pair = (src, PROJECTS / d["dir"])
                    _move(*pair)
                    done.append(pair)
            for sid in e.get("sessions") or []:
                src = edir / "sessions" / sid
                if src.is_dir():
                    secure_dir(SESSIONS_DIR)
                    pair = (src, SESSIONS_DIR / sid)
                    _move(*pair)
                    done.append(pair)
        except BaseException:
            # put back what moved, so the entry stays whole in the trash
            for src, dst in reversed(done):
                with contextlib.suppress(OSError):
                    _move(dst, src)
            raise
        shutil.rmtree(edir, ignore_errors=True)
        from . import projects
        projects.forget_cache()
        return e


def _purge(path: str) -> None:
    claude = shutil.which("claude")
    if claude is None:
        return
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run([claude, "purge", "-y", path], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=CLAUDE_TIMEOUT)


def delete_entry(eid: str) -> bool:
    """Delete an entry for good: its transcripts go back for `claude purge`
    to take with everything Claude Code keeps beside them, unless that
    path has transcripts again or its folder is there (a "clear", or one
    made anew: purge would also drop its ~/.claude.json entry, the MCP
    servers and trust); then the entry's folder goes."""
    with _locked():
        e = get(eid)
        if e is None:
            return False
        edir = TRASH_DIR / eid
        for d in e.get("claude") or []:
            src, dst = edir / "claude" / d["dir"], PROJECTS / d["dir"]
            if not src.is_dir() or dst.exists() or Path(d["path"]).is_dir():
                continue
            try:
                _move(src, dst)
            except OSError:
                continue
            _purge(d["path"])
            if dst.is_dir():   # no claude, or purge refused
                shutil.rmtree(dst, ignore_errors=True)
        shutil.rmtree(edir, ignore_errors=True)
        return True


def sweep(now_ms: int | None = None) -> list[str]:
    """Delete the entries older than TRASH_DAYS; their ids."""
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    gone = []
    for e in _entries():
        if e["expires_at"] <= now_ms and delete_entry(e["id"]):
            gone.append(e["id"])
    return gone


def mark_restored(sids: list[str]) -> None:
    """A CLI restore: tell the running server which sessions came back."""
    if not sids:
        return
    with _locked():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            old = json.loads(RESTORED_PATH.read_text(encoding="utf-8"))
            sids = list(old) + list(sids) if isinstance(old, list) else sids
        write_private(RESTORED_PATH, sorted(set(sids)))


def take_restored() -> list[str]:
    if not RESTORED_PATH.exists():   # the usual case, without the lock
        return []
    try:
        with _locked():
            sids = json.loads(RESTORED_PATH.read_text(encoding="utf-8"))
            RESTORED_PATH.unlink()
    except (OSError, json.JSONDecodeError):
        return []
    return [s for s in sids if isinstance(s, str)] if isinstance(sids, list) else []


# ---------------- move ----------------

def moved_paths() -> list[str]:
    """Folders moved from the app that still exist."""
    try:
        paths = json.loads(MOVED_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [p for p in paths if isinstance(p, str) and Path(p).is_dir()] \
        if isinstance(paths, list) else []


def local_mcp(folder: Path, known: set[str]) -> dict[str, dict[str, dict]]:
    """The local-scope MCP servers of `folder` and the paths below it, from
    ~/.claude.json: {path: {name: config}}."""
    out = {}
    for p, entry in _claude_json().items():
        if (p == str(folder) or _under(p, folder)) and isinstance(entry, dict):
            servers = entry.get("mcpServers")
            if isinstance(servers, dict) and servers:
                out[p] = {n: c for n, c in servers.items() if isinstance(c, dict)}
    return out


def _add_mcp(cwd: str, name: str, config: dict) -> str | None:
    """`claude mcp add-json -s local` in `cwd`; an error text or None."""
    claude = shutil.which("claude")
    if claude is None:
        return "no claude CLI"
    try:
        r = subprocess.run([claude, "mcp", "add-json", "-s", "local", name,
                            json.dumps(config)], cwd=cwd, capture_output=True,
                           text=True, timeout=CLAUDE_TIMEOUT, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)
    return None if r.returncode == 0 else (r.stderr.strip() or r.stdout.strip() or "failed")


def move(src: Path, dst: Path, *, known: set[str]) -> dict:
    """Move a folder with the transcripts of every project in it, the
    app's trust and the local MCP servers. Sessions are the caller's.
    Returns {"path", "mcp_failed": [{path, name, error}]}."""
    from . import projects, trust

    def new(p: str) -> str:
        return str(dst) + p[len(str(src)):]

    dirs = claude_dirs(src, known)
    mcp = local_mcp(src, known)
    trusted = [p for p in known | {str(src)}
               if (p == str(src) or _under(p, src)) and trust.is_trusted(p)]
    with _locked():
        done: list[tuple[Path, Path]] = []
        try:
            pair = (src, dst)
            _move(*pair)
            done.append(pair)
            for d in dirs:
                pair = (PROJECTS / d["dir"], PROJECTS / dir_name(new(d["path"])))
                if pair[0] == pair[1]:
                    continue
                _move(*pair)
                done.append(pair)
        except BaseException:
            _undo(done)
            raise
    for p in trusted:
        trust.add(new(p))
        trust.remove(p)
    failed = []
    for p, servers in mcp.items():
        for name, config in servers.items():
            err = _add_mcp(new(p), name, config)
            if err:
                failed.append({"path": new(p), "name": name, "error": err[:200]})
    moved = {p for p in moved_paths() if not (p == str(src) or _under(p, src))}
    moved |= {new(p) for p in known if p == str(src) or _under(p, src)}
    moved.add(str(dst))
    write_private(MOVED_PATH, sorted(moved))
    projects.forget_cache()
    return {"path": str(dst), "mcp_failed": failed}
