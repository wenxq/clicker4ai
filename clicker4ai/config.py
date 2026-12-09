"""Server configuration: paths, private file helpers, LAN IP detection."""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


def _data_dir() -> Path:
    """~/.clicker4ai, also when running from a source checkout: a data/
    folder inside the repo would sit under an allowed root (the repo usually
    lives in one) and hand devices the tokens and other sessions' events.
    C4AI_DATA_DIR overrides it (tests)."""
    env = os.environ.get("C4AI_DATA_DIR")
    return Path(env or Path.home() / ".clicker4ai").expanduser().resolve()


DATA_DIR = _data_dir()
SESSIONS_DIR = DATA_DIR / "sessions"
# CLI debug files (`--debug-file`), written only at log_level "debug"
LOGS_DIR = DATA_DIR / "logs"
CONFIG_PATH = DATA_DIR / "config.json"

DEFAULT_PORT = 8780
DEFAULT_HOST = "127.0.0.1"
# How many sessions may hold a live `claude` process at once. Each one costs
# roughly 300 MB of RAM, while stopping one costs the price of rebuilding its
# context on the next message — so this is a memory ceiling, not a policy.
DEFAULT_MAX_RUNNERS = 6
# Newest events a first attach of a chat replays (config.json "attach_tail"):
# a long session's whole log is megabytes and stalls the phone.
DEFAULT_ATTACH_TAIL = 400
# Characters of the earlier conversation a handoff to another engine puts in
# front of the first message (config.json "handoff_budget"); see handoff.py.
DEFAULT_HANDOFF_BUDGET = 60_000
# A device with a passkey is locked after this many minutes without a
# request (0 = never); the passkey wakes it. See auth.DeviceStore.verify.
DEFAULT_LOCK_IDLE_MINUTES = 15
LOG_LEVELS = ("error", "warning", "info", "debug")
DEFAULT_LOG_LEVEL = "warning"


class ConfigError(ValueError):
    """config.json holds something the server cannot run with; cli.main
    prints the message alone, without a traceback."""

# Incognito chats (sessions.py): each gets a fresh folder
# INCOGNITO_DIR/<device id>/<sid>, erased together with everything Claude Code
# kept for it after INCOGNITO_IDLE_HOURS without activity or when its device
# goes. Inside DATA_DIR, so no allowed root can hold it (see PROTECTED_DIRS).
# C4AI_INCOGNITO_DIR moves it (tests).
INCOGNITO_DIR = Path(os.environ.get("C4AI_INCOGNITO_DIR")
                     or DATA_DIR / "incognito").expanduser().resolve()
INCOGNITO_IDLE_HOURS = 24
# Claude Code's own directory (transcripts of every session, incognito ones
# included, settings, credentials); CLAUDE_CONFIG_DIR moves it.
CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR")
                  or Path.home() / ".claude").expanduser().resolve()
# opencode's CLI; looked up on PATH when the first opencode session starts.
OPENCODE_BIN = os.environ.get("C4AI_OPENCODE_BIN") or "opencode"
OPENCODE_DEFAULT_MODEL = os.environ.get("C4AI_OPENCODE_MODEL") \
    or "opencode/deepseek-v4.1-flash-free"
# The backend speaks the `serve` API of opencode 1.x and 2.x (2.x changed the
# startup banner, added basic auth and moved the routes to /api: see
# opencode_v2.py). A newer major version is reported as unavailable instead of
# hanging every list on a server it cannot talk to.
OPENCODE_MAX_MAJOR = int(os.environ.get("C4AI_OPENCODE_MAX_MAJOR") or 2)
# Codex's app-server (the harness its IDE extension uses); looked up on PATH
# when the first Codex session starts. Older versions lack the thread/turn API
# this backend relies on, so availability also checks the version.
CODEX_BIN = os.environ.get("C4AI_CODEX_BIN") or "codex"
CODEX_MIN_VERSION = os.environ.get("C4AI_CODEX_MIN_VERSION") or "0.146.0"
BACKENDS = ("claude", "opencode", "codex")
# the global config (MCP servers, projects) sits beside ~/.claude, but inside
# CLAUDE_CONFIG_DIR when that is set
CLAUDE_JSON = (CLAUDE_DIR / ".claude.json" if os.environ.get("CLAUDE_CONFIG_DIR")
               else Path.home() / ".claude.json")
# Never reachable from a device, even when an allowed root contains one
# (scope.py, projects.browse), and never an allowed root or inside one
# (_parse_roots). A device's own incognito folder is the one exception.
PROTECTED_DIRS = (DATA_DIR, INCOGNITO_DIR, CLAUDE_DIR)


def _tighten(path: Path, mode: int) -> int | None:
    """chmod `path` to `mode`; the old mode when it was looser than that,
    else None (a new path never is: it is created with `mode` or tighter)."""
    was = stat.S_IMODE(os.stat(path).st_mode)
    if was != mode:
        os.chmod(path, mode)
    return was if was & ~mode else None


def _warn_loose(what: str) -> None:
    """One stderr line (a terminal, or pm2's error log under pm2): someone
    or something opened up the data, and the fix alone would hide that."""
    print(f"clicker4ai: {what}", file=sys.stderr)


def secure_dir(path: Path) -> Path:
    """Create a directory (if missing) and restrict it to the owner (0700)."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if (was := _tighten(path, 0o700)) is not None:
        _warn_loose(f"{path} was {was:04o}, now 0700")
    return path


def write_private(path: Path, data: dict | list | str) -> None:
    """Atomically write an owner-only (0600) file: temp file in the same
    directory, fsync, rename over the target. Dicts/lists become JSON."""
    text = data if isinstance(data, str) else json.dumps(data, indent=2)
    secure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:   # mkstemp → 0600
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def open_private_append(path: Path):
    """Open a file for appending text, creating it 0600 if missing."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    return os.fdopen(fd, "a", encoding="utf-8")


def _harden_existing() -> None:
    """Tighten data written before files were created private (umask 0002
    → 0775 dirs / 0664 files). Only our own paths: DATA_DIR may be any
    directory (C4AI_DATA_DIR), so never walk it blindly."""
    paths: list[tuple[Path, int]] = [(DATA_DIR, 0o700), (SESSIONS_DIR, 0o700)]
    paths += [(DATA_DIR / n, 0o600) for n in
              ("config.json", "devices.json", "pairing.json", "passkeys.json",
               ".auth.lock")]
    with contextlib.suppress(OSError):
        for d in SESSIONS_DIR.iterdir():
            if d.is_dir() and not d.is_symlink():
                paths += [(d, 0o700), (d / "meta.json", 0o600),
                          (d / "events.jsonl", 0o600)]
    loose = []
    for p, mode in paths:
        with contextlib.suppress(OSError):
            if p.exists() and not p.is_symlink():
                if (was := _tighten(p, mode)) is not None:
                    loose.append(f"{p} was {was:04o}, now {mode:04o}")
    if loose:
        more = f" (and {len(loose) - 1} more)" if len(loose) > 1 else ""
        _warn_loose(loose[0] + more)


def _parse_host(raw) -> str:
    if raw is None:
        return DEFAULT_HOST
    if not isinstance(raw, str) or not raw.strip() or any(c.isspace() for c in raw.strip()):
        raise ConfigError("config.json: host must be an IP address or a host name")
    return raw.strip()


def _parse_port(raw) -> int:
    if raw is None:
        return DEFAULT_PORT
    if isinstance(raw, bool) or (isinstance(raw, float) and not raw.is_integer()):
        raise ConfigError("config.json: port must be a whole number")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ConfigError("config.json: port must be a number")
    if not 1 <= value <= 65535:
        raise ConfigError("config.json: port must be between 1 and 65535")
    return value


def _parse_max_runners(raw) -> int:
    if raw is None:
        return DEFAULT_MAX_RUNNERS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ConfigError("config.json: max_runners must be a positive integer")
    if value < 1:
        raise ConfigError("config.json: max_runners must be at least 1")
    return value


def _parse_attach_tail(raw) -> int:
    if raw is None:
        return DEFAULT_ATTACH_TAIL
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ConfigError("config.json: attach_tail must be a positive integer")
    if value < 1:
        raise ConfigError("config.json: attach_tail must be at least 1")
    return value


def _parse_handoff_budget(raw) -> int:
    if raw is None:
        return DEFAULT_HANDOFF_BUDGET
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ConfigError("config.json: handoff_budget must be a positive integer")
    if value < 2_000:
        raise ConfigError("config.json: handoff_budget must be at least 2000")
    return value


def _parse_lock_idle(raw) -> int:
    if raw is None:
        return DEFAULT_LOCK_IDLE_MINUTES
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ConfigError("config.json: lock_idle_minutes must be a whole number")
    if value < 0:
        raise ConfigError("config.json: lock_idle_minutes must be 0 (off) or more")
    return value


def _parse_log_level(raw) -> str:
    if raw is None:
        return DEFAULT_LOG_LEVEL
    if not isinstance(raw, str) or raw.lower() not in LOG_LEVELS:
        raise ConfigError("config.json: log_level must be one of "
                         + ", ".join(LOG_LEVELS))
    return raw.lower()


def _parse_backend(raw) -> str:
    if raw is None:
        return "claude"
    if not isinstance(raw, str) or raw not in BACKENDS:
        raise ConfigError("config.json: backend must be one of "
                         + ", ".join(BACKENDS))
    return raw


# What a node's owner may switch off on it, whatever the hub's devices may
# do elsewhere (config.json "locks"; node.py enforces, the app hides them):
# True View, files (browse and download, upload with it), upload alone,
# incognito chats, and updates (the SDK/CLI from the app, code from the hub).
NODE_LOCKS = ("terminal", "files", "upload", "incognito", "updates")


def _parse_locks(raw) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ConfigError("config.json: locks must be a list of names")
    bad = [x for x in raw if x not in NODE_LOCKS]
    if bad:
        raise ConfigError(f"config.json: unknown lock {bad[0]!r} "
                          f"(one of {', '.join(NODE_LOCKS)})")
    return sorted(set(raw))


def _parse_node_listen(raw) -> tuple[str, int] | None:
    """config.json "node_listen": "ADDR:PORT" of a second socket that serves
    only the node routes (/node/...), or None."""
    if raw in (None, ""):
        return None
    if not isinstance(raw, str):
        raise ConfigError("config.json: node_listen must look like 10.0.0.5:8782")
    host, sep, port = raw.strip().rpartition(":")
    host = host.strip("[]")
    if not sep or not host:
        raise ConfigError("config.json: node_listen must look like 10.0.0.5:8782")
    try:
        value = int(port)
    except ValueError:
        raise ConfigError("config.json: node_listen must look like 10.0.0.5:8782") from None
    if not 1 <= value <= 65535:
        raise ConfigError("config.json: node_listen port must be between 1 and 65535")
    return host, value


def _parse_roots(raw) -> list[str]:
    """config.json "allowed_roots": non-empty list of directories
    (~ expanded), required. The home directory and its ancestors are refused:
    a root there would hand every device ~/.ssh and ~/.claude.json (MCP
    tokens) through browse and the session tools. So is a root inside
    PROTECTED_DIRS; a root that contains one is fine (scope.py hides it)."""
    if raw is None:
        raise ConfigError("No folders set: run `c4ai config roots add ~/work` "
                          "(the folders devices may use)")
    if not isinstance(raw, list) or not raw \
            or not all(isinstance(r, str) and r.strip() for r in raw):
        raise ConfigError("config.json: allowed_roots must be a non-empty list of paths")
    roots = [Path(r).expanduser().resolve() for r in raw]
    home = Path.home().resolve()
    for r in roots:
        if home.is_relative_to(r):
            raise ConfigError(f"config.json: allowed_roots must not contain {r} "
                             "(the home directory or above); use sub-folders, "
                             'e.g. ["~/work"]')
        for d in PROTECTED_DIRS:
            if r.is_relative_to(d):
                raise ConfigError(f"config.json: allowed_roots must not contain {r}: "
                                 f"it lies in {d}, which no device may reach")
    return [str(r) for r in roots]


# MCP server and tool names: what Claude Code keeps unchanged in a tool's
# full name, mcp__<server>__<tool>, so the allow-list below matches it.
MCP_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _parse_incognito_mcp(raw) -> dict[str, dict]:
    """config.json "incognito_mcp": stdio MCP servers an incognito chat gets,
    {name: {"command", "args"?, "env"?, "tools" | "all_tools"}}. Each server
    names the tools the chat may call ("tools") or says "all_tools": true;
    neither is refused, so a server is never let in whole by accident.
    Absent = none, as before the key existed."""
    if raw is None:
        return {}
    where = "config.json: incognito_mcp"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be an object of servers by name")
    out = {}
    for name, srv in raw.items():
        at = f"{where}.{name}"
        if not MCP_NAME_RE.fullmatch(name):
            raise ConfigError(f"{at}: a name may hold only letters, digits, - and _")
        if not isinstance(srv, dict):
            raise ConfigError(f"{at} must be an object")
        cmd = srv.get("command")
        if not isinstance(cmd, str) or not cmd.strip():
            raise ConfigError(f"{at}.command must be a program to run")
        args = srv.get("args", [])
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise ConfigError(f"{at}.args must be a list of strings")
        env = srv.get("env", {})
        if not isinstance(env, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise ConfigError(f"{at}.env must map names to strings")
        tools, every = srv.get("tools"), srv.get("all_tools", False)
        if every is not True and every is not False:
            raise ConfigError(f"{at}.all_tools must be true or false")
        if every and tools is not None:
            raise ConfigError(f"{at}: give tools or all_tools, not both")
        if not every:
            if (not isinstance(tools, list) or not tools
                    or not all(isinstance(t, str) and MCP_NAME_RE.fullmatch(t)
                               for t in tools)):
                raise ConfigError(f"{at}.tools must list the tool names the chat "
                                  'may call (or set "all_tools": true)')
        out[name] = {"command": cmd, "args": list(args), "env": dict(env),
                     "tools": None if every else list(tools)}
    return out


def load_incognito_mcp() -> dict[str, dict]:
    """incognito_mcp read from the file each time an incognito chat starts
    its `claude`, so a change applies without a restart. A file that cannot
    be read or a broken entry gives no servers (logged by the caller)."""
    raw = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{CONFIG_PATH} must hold a JSON object")
    return _parse_incognito_mcp(raw.get("incognito_mcp"))


def load_max_runners() -> int:
    """max_runners read from the file before each `claude` process starts
    (SessionManager.make_room), so a change applies without a restart.
    Raises ConfigError or ValueError on a broken file; the caller keeps
    the limit it had."""
    raw = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{CONFIG_PATH} must hold a JSON object")
    return _parse_max_runners(raw.get("max_runners"))


@dataclass
class NodeConfig:
    """What a node runs with: its own limits, never set by the hub.
    `incognito_mcp` is read from the file at each incognito start
    (load_incognito_mcp), so it is not kept here; `max_runners` here is
    only the value at start (load_max_runners keeps it current)."""
    allowed_roots: list[str] = field(default_factory=list)
    max_runners: int = DEFAULT_MAX_RUNNERS
    locks: list[str] = field(default_factory=list)
    backend: str = "claude"
    attach_tail: int = DEFAULT_ATTACH_TAIL
    handoff_budget: int = DEFAULT_HANDOFF_BUDGET


@dataclass
class HubConfig:
    """What only the hub uses: where it listens and the device rules."""
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    lock_idle_minutes: int = DEFAULT_LOCK_IDLE_MINUTES


@dataclass
class Config:
    """config.json as one file: the hub's keys and the local node's
    together (`hub()`, `node()` split them)."""
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    # Global ceiling for what remote devices can reach (see scope.py);
    # absolute, resolved paths.
    allowed_roots: list[str] = field(default_factory=list)
    max_runners: int = DEFAULT_MAX_RUNNERS
    extra: dict = field(default_factory=dict)

    @classmethod
    def load(cls) -> "Config":
        secure_dir(DATA_DIR)
        secure_dir(SESSIONS_DIR)
        _harden_existing()
        if CONFIG_PATH.exists():
            try:
                raw = json.loads(CONFIG_PATH.read_text())
            except ValueError as e:
                raise ConfigError(f"{CONFIG_PATH} is not valid JSON ({e}); "
                                  "fix it by hand") from None
            if not isinstance(raw, dict):
                raise ConfigError(f"{CONFIG_PATH} must hold a JSON object; "
                                  "fix it by hand")
        else:
            raw = {}
        # The long-lived master token is gone (login = one-time pairing codes);
        # drop it from configs written by older versions.
        changed = raw.pop("token", None) is not None
        _parse_incognito_mcp(raw.get("incognito_mcp"))  # refuse to start on a bad one
        _parse_locks(raw.get("locks"))
        _parse_node_listen(raw.get("node_listen"))
        _parse_backend(raw.get("backend"))
        _parse_attach_tail(raw.get("attach_tail"))
        _parse_handoff_budget(raw.get("handoff_budget"))
        cfg = cls(
            host=_parse_host(raw.get("host")),
            port=_parse_port(raw.get("port")),
            allowed_roots=_parse_roots(raw.get("allowed_roots")),
            max_runners=_parse_max_runners(raw.get("max_runners")),
            extra={k: v for k, v in raw.items()
                   if k not in ("host", "port", "allowed_roots", "max_runners")},
        )
        if changed:
            cfg.save()
        return cfg

    @property
    def lock_idle_minutes(self) -> int:
        """config.json "lock_idle_minutes" — kept in `extra`, so a config
        that never set it is not rewritten with the default."""
        return _parse_lock_idle(self.extra.get("lock_idle_minutes"))

    @property
    def log_level(self) -> str:
        """config.json "log_level": what the server writes to stderr (pm2's
        error log). warning = stalls and processes that died; info = plus
        every start, stop and turn; debug = plus every SDK event, the
        `claude` process's stderr and its own debug file in DATA_DIR/logs/."""
        return _parse_log_level(self.extra.get("log_level"))

    @property
    def locks(self) -> list[str]:
        return _parse_locks(self.extra.get("locks"))

    @property
    def node_listen(self) -> tuple[str, int] | None:
        return _parse_node_listen(self.extra.get("node_listen"))

    def backend(self) -> str:
        """config.json "backend": which agent engine new sessions use."""
        return _parse_backend(self.extra.get("backend"))

    @property
    def attach_tail(self) -> int:
        """config.json "attach_tail": how many of the newest events a chat
        gets when it is first opened. Kept in `extra`, so a config that never
        set it is not rewritten with the default."""
        return _parse_attach_tail(self.extra.get("attach_tail"))

    @property
    def handoff_budget(self) -> int:
        """config.json "handoff_budget": characters of the earlier
        conversation a handoff to another engine carries."""
        return _parse_handoff_budget(self.extra.get("handoff_budget"))

    def node(self) -> NodeConfig:
        return NodeConfig(allowed_roots=list(self.allowed_roots),
                          max_runners=self.max_runners, locks=self.locks,
                          backend=self.backend(), attach_tail=self.attach_tail,
                          handoff_budget=self.handoff_budget)

    def hub(self) -> HubConfig:
        return HubConfig(host=self.host, port=self.port,
                         lock_idle_minutes=self.lock_idle_minutes)

    def save(self) -> None:
        payload = {
            "host": self.host,
            "port": self.port,
            "allowed_roots": self.allowed_roots,
            "max_runners": self.max_runners,
            **self.extra,
        }
        write_private(CONFIG_PATH, payload)


def lan_ip() -> str | None:
    """Best-effort LAN IP (no traffic is actually sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return None

