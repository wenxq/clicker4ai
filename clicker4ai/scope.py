"""Directory scopes: which parts of the filesystem a device may reach.

`allowed_roots` in config.json is a node's ceiling (required; never the
home directory or above, see config.py). Roots are per node: the same
path on two nodes is two different folders, often of different accounts.
A device record's `roots` (set only from the CLI: `pair --root`,
`devices set`) is one of
  - absent: every folder on every node, also nodes added later;
  - {node id: "all"} for a node's whole ceiling, also folders added to it
    later, or {node id: [dirs]} for chosen folders; a node it does not
    name gives it nothing, and {} gives it nothing anywhere (what a
    passkey login creates, passkey.py, until the CLI gives it folders).
A plain list (the format before nodes) means the local node.

The hub turns that into a node's share (`node_roots`: None = the whole
ceiling, a list = those folders) and the node resolves it against its own
ceiling (`device_scope`). Own roots that fall outside the ceiling (e.g.
after the ceiling was narrowed) are dropped; if none remain the device sees
nothing — it never widens to the ceiling.

A scope limits what the remote UI can see and control. It is not a
sandbox: a Claude session may still touch files outside its cwd, which is
why bypassPermissions is not available remotely (sessions.py).

A device that has at least one folder also owns a private directory,
INCOGNITO_DIR/<device id>, for its incognito chat. It counts for access
checks (`contains`, `resolve`) but not for `roots`, so it never shows up in
the folder picker and no other device's scope includes it.

config.PROTECTED_DIRS (this server's data, the incognito folders, Claude
Code's own directory) are outside every scope, even under a root.
"""

from __future__ import annotations

from pathlib import Path

from .config import INCOGNITO_DIR, PROTECTED_DIRS


class ScopeError(ValueError):
    pass


def resolve_dir(raw: str) -> Path:
    return Path(raw).expanduser().resolve()


def _within(p: Path, roots: tuple[Path, ...] | list[Path]) -> bool:
    return any(p.is_relative_to(r) for r in roots)


class Scope:
    def __init__(self, roots: list[Path], private: list[Path] | None = None):
        self.roots = tuple(roots)
        self.private = tuple(private or ())

    def resolve(self, raw: str | Path | None) -> Path | None:
        """Resolved path if it lies inside the scope, else None."""
        if not raw:
            return None
        try:
            p = Path(raw).expanduser().resolve()
        except (OSError, RuntimeError):
            return None
        if p.is_relative_to(INCOGNITO_DIR):
            # a root may still contain it (C4AI_INCOGNITO_DIR can move it), but
            # only the owning device reaches its incognito folder
            return p if _within(p, self.private) else None
        if _within(p, PROTECTED_DIRS):
            return None
        return p if _within(p, self.roots) else None

    def contains(self, raw: str | Path | None) -> bool:
        return self.resolve(raw) is not None

    def root_of(self, p: Path) -> Path | None:
        """Deepest scope root containing an already-resolved path."""
        hits = [r for r in self.roots if p.is_relative_to(r)]
        return max(hits, key=lambda r: len(r.parts)) if hits else None


def incognito_home(device_id: str) -> Path | None:
    """The device's private directory for incognito chats; None for an id
    that could not be a single safe path component."""
    if not isinstance(device_id, str) or not device_id.isalnum():
        return None
    return INCOGNITO_DIR / device_id


NODE_ALL = "all"   # {node id: "all"}: the node's whole ceiling


def node_roots(raw, node_id: str, local_id: str) -> list[str] | None:
    """A device's share of one node from its record's `roots`: None = the
    node's whole ceiling, a list = those folders ([] = none)."""
    if raw is None:
        return None
    if isinstance(raw, list):   # before nodes: the local node's folders
        return [r for r in raw if isinstance(r, str)] if node_id == local_id else []
    if not isinstance(raw, dict):
        return []
    own = raw.get(node_id)
    if own == NODE_ALL:
        return None
    return [r for r in own if isinstance(r, str)] if isinstance(own, list) else []


def normalize_roots(raw, local_id: str) -> dict | None:
    """A record's `roots` in the per-node form (a plain list = local node)."""
    if raw is None or isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        return {local_id: list(raw)} if raw else {}
    return {}


def with_node_roots(cur: dict | None, node_id: str | None, value: list[str] | None,
                    known: list[str]) -> dict | None:
    """`cur` with one node's share replaced: `value` None = that node's whole
    ceiling, a list = those folders, [] = none. `node_id` None = every node
    (None: all of them, [] = nothing anywhere; a list needs a node). A
    device that had everything keeps every other node in `known` whole,
    though not nodes added later — it no longer has "everything"."""
    if node_id is None:
        if value:
            raise ValueError("folders need a node")
        return None if value is None else {}
    if cur is None:
        if value is None:
            return None   # it already has that node, and every other
        cur = {n: NODE_ALL for n in known if n != node_id}
    out = dict(cur)
    if value is None:
        out[node_id] = NODE_ALL
    elif value:
        out[node_id] = list(value)
    else:
        out.pop(node_id, None)
    return out


def add_node_roots(cur: dict | None, node_id: str, add: list[str]) -> dict | None:
    """`cur` with folders added on one node; a device that already has the
    whole node (or everything) stays as it is."""
    if cur is None or cur.get(node_id) == NODE_ALL:
        return cur
    own = cur.get(node_id) if isinstance(cur.get(node_id), list) else []
    return {**cur, node_id: own + [r for r in add if r not in own]}


def device_scope(allowed_roots: list[str], device: dict | None) -> Scope:
    """On a node: `device` is the hub's view of a device (`roots` already
    this node's share: None or a list, see node_roots)."""
    ceiling = [resolve_dir(r) for r in allowed_roots]
    own = device.get("roots") if device else None
    if own is None:
        roots = ceiling
    elif not isinstance(own, list) or not own:
        return Scope([])          # explicit empty: no folders at all
    else:
        roots = [p for p in (resolve_dir(r) for r in own if isinstance(r, str))
                 if _within(p, ceiling)]
    home = incognito_home(device.get("id")) if device and roots else None
    return Scope(roots, [home] if home else None)


def validate_roots(allowed_roots: list[str], raws: list[str]) -> list[str]:
    """CLI input → absolute, existing directories inside the ceiling."""
    ceiling = [resolve_dir(r) for r in allowed_roots]
    out: list[str] = []
    for raw in raws:
        p = resolve_dir(raw)
        if not p.is_dir():
            raise ScopeError(f"not a directory: {raw}")
        if not _within(p, ceiling):
            raise ScopeError(f"outside allowed_roots ({', '.join(allowed_roots)}): {raw}")
        if str(p) not in out:
            out.append(str(p))
    return out
