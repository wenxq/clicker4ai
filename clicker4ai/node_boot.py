"""Where a remote node's code comes from (codeupdate.py): the installed
package, or a copy of the hub's code in DATA_DIR/code/<stamp>.

`c4ai node run` always starts in the installed package, which calls
`enter()` first: when code/current points at a copy, the process replaces
itself with one running that copy (PYTHONPATH, C4AI_CODE_ROOT). So the
part that chooses stays in the installed package, and a broken copy cannot
stop its own rollback. Every other `c4ai` command on a joined node does
the same through `enter_cli()`, once the copy has passed its trial.

An update (install): the copy goes to code/<stamp> (complete before
anything points at it), code/pending.json records it with the previous
target, then code/current is switched (atomic rename of a symlink). The
first start of the copy counts as its trial; `confirm()` after a
successful handshake ends it. A second start while still on trial means
the first one died: `enter()` goes back to the previous code and records
the stamp in code/failed.json, so the node does not take the same code
again and again. Two cases are no verdict on the code and record nothing:
the hub out of reach (`still_starting()`: the next start is a first one
again) and the hub offering other code meanwhile (`abandon()`).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

from .config import DATA_DIR, secure_dir, write_private

CODE_DIR = DATA_DIR / "code"
CURRENT = CODE_DIR / "current"
PENDING = CODE_DIR / "pending.json"
FAILED = CODE_DIR / "failed.json"
ENV_ROOT = "C4AI_CODE_ROOT"
# copies kept besides the current one and the one before it
KEEP = 2


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def current() -> Path | None:
    try:
        target = os.readlink(CURRENT)
    except OSError:
        return None
    p = (CODE_DIR / target).resolve()
    return p if (p / "clicker4ai").is_dir() else None


def running_copy() -> Path | None:
    root = os.environ.get(ENV_ROOT)
    return Path(root) if root else None


def failed_stamps() -> list[str]:
    return [s for s in _read(FAILED).get("stamps") or [] if isinstance(s, str)]


def _point(name: str | None) -> None:
    """code/current → code/<name> (None: no copy, the installed package)."""
    if name is None:
        with_suppress_unlink(CURRENT)
        return
    tmp = CODE_DIR / ".current.tmp"
    with_suppress_unlink(tmp)
    os.symlink(name, tmp)
    os.replace(tmp, CURRENT)


def with_suppress_unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def enter(argv: list[str]) -> None:
    """Called by the installed package before anything else: run the copy
    code/current names, or roll back a copy whose trial failed. Returns
    only when the installed package is to run."""
    if running_copy() is not None:
        return
    pending = _read(PENDING)
    if pending:
        if pending.get("tries", 0) >= 1:
            stamps = failed_stamps()
            if pending.get("stamp") and pending["stamp"] not in stamps:
                stamps.append(pending["stamp"])
            secure_dir(CODE_DIR)
            write_private(FAILED, {"stamps": stamps[-10:]})
            _point(pending.get("prev"))
            with_suppress_unlink(PENDING)
            print(f"clicker4ai: code {pending.get('stamp')} failed its first start; "
                  f"back to {pending.get('prev') or 'the installed package'}",
                  file=sys.stderr)
        else:
            write_private(PENDING, {**pending, "tries": pending.get("tries", 0) + 1})
    root = current()
    if root is None:
        return
    _exec(root, argv)


def enter_cli(argv: list[str]) -> None:
    """Called by every `c4ai` command first: on a joined node, run it in
    the copy `node run` uses, so the CLI knows the same config keys and
    says the same as the code that reads them. Only a confirmed copy: a
    command must not count as a copy's trial start (enter() would roll it
    back), so during a trial the installed package runs. A node that left
    keeps its copies, hence the node.json check."""
    if (running_copy() is not None or _read(PENDING)
            or not (DATA_DIR / "node.json").exists()):
        return
    root = current()
    if root is not None:
        _exec(root, argv)


def _exec(root: Path, argv: list[str]) -> None:
    """Replace this process with one running the copy at root."""
    env = dict(os.environ)
    paths = [str(root)]
    if (root / "deps").is_dir():
        paths.insert(0, str(root / "deps"))
    env["PYTHONPATH"] = os.pathsep.join(paths + ([env["PYTHONPATH"]]
                                                 if env.get("PYTHONPATH") else []))
    env[ENV_ROOT] = str(root)
    # -P: the current directory stays off sys.path, else a source checkout
    # there (pm2's cwd, say) would shadow the copy
    os.execve(sys.executable, [sys.executable, "-P", "-m", "clicker4ai", *argv], env)


def confirm() -> None:
    """The copy this process runs connected fine: its trial is over."""
    pending = _read(PENDING)
    root = running_copy()
    if pending and root is not None and root.name == pending.get("stamp"):
        with_suppress_unlink(PENDING)


def still_starting() -> None:
    """The copy on trial runs but could not reach the hub (the network, not
    the code): a restart meanwhile is no failed start, so the next start
    counts as the first again."""
    pending = _read(PENDING)
    if on_trial() and pending.get("tries"):
        write_private(PENDING, {**pending, "tries": 0})


def abandon() -> None:
    """The copy on trial is not the code the hub wants any more: back to
    the one before, without recording the stamp as failed (the hub may
    return to it)."""
    pending = _read(PENDING)
    if on_trial():
        _point(pending.get("prev"))
        with_suppress_unlink(PENDING)


def on_trial() -> bool:
    root = running_copy()
    return root is not None and root.name == _read(PENDING).get("stamp")


def install(stamp: str, prepare) -> Path:
    """code/<stamp> made by `prepare(dir)` (fills it; raises to give up),
    then pointed at, with the trial recorded. Old copies beyond KEEP go."""
    secure_dir(CODE_DIR)
    target = CODE_DIR / stamp
    tmp = CODE_DIR / f".{stamp}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(mode=0o700)
    try:
        prepare(tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    shutil.rmtree(target, ignore_errors=True)
    os.replace(tmp, target)
    prev = current()
    write_private(PENDING, {"stamp": stamp, "prev": prev.name if prev else None,
                            "tries": 0})
    _point(stamp)
    _prune(keep={stamp, prev.name if prev else ""})
    return target


def _prune(keep: set[str]) -> None:
    copies = sorted((p for p in CODE_DIR.iterdir()
                     if p.is_dir() and not p.name.startswith(".") and p.name not in keep),
                    key=lambda p: p.stat().st_mtime, reverse=True)
    for old in copies[KEEP:]:
        shutil.rmtree(old, ignore_errors=True)


def restart(argv: list[str]) -> None:
    """Start over in the installed package (which picks code/current)."""
    env = {k: v for k, v in os.environ.items() if k != ENV_ROOT}
    root = running_copy()
    if root is not None and env.get("PYTHONPATH"):
        ours = {str(root), str(root / "deps")}
        rest = [p for p in env["PYTHONPATH"].split(os.pathsep) if p not in ours]
        if rest:
            env["PYTHONPATH"] = os.pathsep.join(rest)
        else:
            env.pop("PYTHONPATH")
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(sys.executable, [sys.executable, "-P", "-m", "clicker4ai", *argv], env)
