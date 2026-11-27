"""Code identity and code updates between the hub and its nodes.

A node runs the hub's code (no feature negotiation); the one exception is
the drain below, when an old node is served for a while. The identity
is a digest of the package's Python files (`stamp`), not a version number,
so a development checkout counts too. It is taken once, from the files as
they were when this process started: a file edited later is not what runs.

A node that connects with another stamp gets the hub's code over the
channel (serve_update, hub side): a gzipped tar of those same files, plus
the hub's requirements. The node (node_client.py) checks the bundle's stamp,
installs it next to the old code (node_boot.py) and restarts into it. If
a turn runs, a permission waits or a True View is open, it drains first:
it connects again on the old code saying what it has installed ("staged"),
the hub serves it as usual, and the node lets what runs be watched,
answered and stopped but starts nothing new (node.DRAIN_COMMANDS), then
restarts once nothing is busy, at the latest after node_client.DRAIN_MAX.
Packages from PyPI only when the node's installed version does not meet
the hub's requirement.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import io
import logging
import re
import tarfile
import time
from pathlib import Path

log = logging.getLogger("clicker4ai.hub")

PACKAGE_DIR = Path(__file__).resolve().parent
PACKAGE = PACKAGE_DIR.name


def _read_files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*.py")) if "__pycache__" not in p.parts}


def files_stamp(files: dict[str, bytes]) -> str:
    h = hashlib.sha256()
    for name in sorted(files):
        h.update(name.encode() + b"\0" + hashlib.sha256(files[name]).digest())
    return h.hexdigest()[:16]


def dir_stamp(root: Path) -> str:
    return files_stamp(_read_files(root))


_SNAPSHOT: dict[str, bytes] = _read_files(PACKAGE_DIR)
_STAMP = files_stamp(_SNAPSHOT)


def stamp() -> str:
    """The code this process runs."""
    return _STAMP


def bundle() -> bytes:
    """The running code as a gzipped tar (`clicker4ai/...`)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in sorted(_SNAPSHOT.items()):
            info = tarfile.TarInfo(f"{PACKAGE}/{name}")
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def extract(data: bytes, target: Path) -> str:
    """A bundle into target/clicker4ai; returns its stamp. Only regular
    .py files under the package directory are taken."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        tar.extractall(target, members=[
            m for m in tar.getmembers()
            if m.isfile() and m.name.startswith(PACKAGE + "/") and m.name.endswith(".py")
            and ".." not in Path(m.name).parts], filter="data")
    return dir_stamp(target / PACKAGE)


# ---------------- requirements ----------------

_REQ = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*(.*)$")


def requirements() -> list[dict]:
    """The hub's dependencies as {name, spec, version}: spec from
    pyproject.toml beside the package (a source checkout) or the installed
    metadata; version = what the hub itself runs (installed on a node that
    lacks it)."""
    specs: list[str] = []
    pyproject = PACKAGE_DIR.parent / "pyproject.toml"
    if pyproject.is_file():
        import tomllib
        try:
            specs = list(tomllib.loads(pyproject.read_text())["project"]["dependencies"])
        except (OSError, ValueError, KeyError):
            specs = []
    if not specs:
        specs = [r for r in importlib.metadata.requires(PACKAGE) or [] if ";" not in r]
    out = []
    for raw in specs:
        m = _REQ.match(raw)
        if not m:
            continue
        name, spec = m.group(1), m.group(2).replace(" ", "")
        try:
            version = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            version = ""
        out.append({"name": name, "spec": spec, "version": version})
    return out


def _vtuple(v: str) -> tuple:
    parts = []
    for p in re.split(r"[.+\-]", v):
        m = re.match(r"(\d+)", p)
        parts.append(int(m.group(1)) if m else 0)
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def satisfies(version: str, spec: str) -> bool:
    """`version` against a spec like ">=0.2.111,<0.3" (the operators
    pyproject uses: >=, >, <=, <, ==, !=)."""
    if not version:
        return False
    v = _vtuple(version)
    for clause in filter(None, spec.split(",")):
        m = re.match(r"(>=|<=|==|!=|>|<|~=)(.+)", clause)
        if not m:
            continue
        op, want = m.group(1), _vtuple(m.group(2))
        ok = {">=": v >= want, "<=": v <= want, "==": v == want, "!=": v != want,
              ">": v > want, "<": v < want, "~=": v >= want}[op]
        if not ok:
            return False
    return True


def missing(reqs: list[dict]) -> list[dict]:
    """The hub's requirements this process's packages do not meet."""
    out = []
    for r in reqs:
        try:
            have = importlib.metadata.version(r["name"])
        except importlib.metadata.PackageNotFoundError:
            have = ""
        if not satisfies(have, r.get("spec") or ""):
            out.append(r)
    return out


# ---------------- hub side ----------------

async def serve_update(link, ch, hello: dict) -> None:
    """A node with other code: send ours and show it as "update" until it
    reconnects with it (or stays, if it may not update itself)."""
    link.locks = [x for x in hello.get("locks") or [] if isinstance(x, str)]
    link.update_info = {"state": "sent", "node_stamp": hello.get("stamp"),
                        "since": time.time()}
    link._set_status("update")
    link.hub.changed()
    try:
        await ch.send({"t": "update", "stamp": stamp(),
                       "bundle": base64.b64encode(bundle()).decode(),
                       "requires": requirements()})
        while True:
            msg = await ch.recv()
            if msg is None:
                break
            if msg.get("t") == "update_status":
                link.update_info = {**link.update_info,
                                    "state": str(msg.get("state") or ""),
                                    "message": str(msg.get("message") or "")}
                log.warning("node %s update: %s %s", link.name, msg.get("state"),
                            msg.get("message") or "")
                link.hub.changed()
    except Exception as e:
        log.warning("node %s update connection ended (%s)", link.name, e)
    finally:
        if link.ch is None and link.status == "update":
            link._set_status("offline")

