"""Command line entry point:

    c4ai [serve] [--host IP] [--port N] [--public-url URL] [--node-listen ADDR:PORT]
                 [--no-qr] [--no-pair]
    c4ai pair [--node NODE] [--root DIR ... | --all-roots] [--manage-devices] [--terminal]
              [--no-passkey] [--quiet-exempt] [--files] [--files-upload]
              [--manage-projects] [--public-url URL] [--no-qr]
    c4ai devices
    c4ai devices set <device> [--node NODE] [--root DIR ... | --add-root DIR ...
                     | --all-roots | --no-roots] [--[no-]manage-devices] [--[no-]terminal]
                     [--[no-]passkey] [--[no-]quiet-exempt]
                     [--[no-]files] [--[no-]files-upload] [--[no-]manage-projects]
    c4ai devices lock|unlock <device>
    c4ai devices rename <device> <name>
    c4ai revoke <device>
    c4ai nodes [pair | remove <node>]
    c4ai node join <hub>[:port] <code> [--http] [--name NAME]
    c4ai node leave [--force]
    c4ai node run
    c4ai passkeys [remove <passkey-id> | rename <passkey-id> <name>]
    c4ai trust [add <folder> | remove <folder>]
    c4ai trash [restore <id> | empty <id>]
    c4ai quiet-hours [HH:MM-HH:MM | off] [--tz ZONE | --tz host]
    c4ai config [set <key> <value> | unset <key> | roots add|remove <folder>]
    c4ai sdk [update [--yes]]

<device> is a device id or its name (names are unique and never equal
another device's id; an exact id wins).

`serve` (the default) runs the local server. Binds 127.0.0.1 unless --host
(or "host" in ~/.clicker4ai/config.json) says otherwise. --public-url (or
"public_url" in ~/.clicker4ai/config.json) is the address phones use, e.g. behind a
TLS reverse proxy; pairing links and QR codes point there.

Login is per device: `pair` (and every server start) prints a one-time
pairing code, link and QR; `devices` / `revoke` manage signed-in devices.
The server never prints a long-lived credential.

Grants are set here only, never from the app. A new device starts with
**no folders**: `--root` gives it one (repeatable, inside "allowed_roots"
in ~/.clicker4ai/config.json) and `--all-roots` gives it every one of them;
`devices set` changes this later, with the same flags. Folders belong to a
node (one clicker process on one account; `c4ai nodes` lists them): `--root`
and `--add-root` are on this host's node unless `--node` names another,
`--all-roots` alone is every folder on every node, also nodes added later,
and with `--node` every folder of that node; `--no-roots` alone takes
everything, with `--node` that node. `--manage-devices` lets it list and revoke other
devices in the app (without it a device only sees and signs out itself)
and `--terminal` allows True View — the real Claude Code TUI, where `!cmd`
runs shell commands directly, so it is off by default.

Nodes: the server is the hub and also runs this account's node; a node on
another account or host joins it. On the hub, `nodes pair` prints a code
(the hub key's fingerprint and a one-time token, 10 minutes); on the node's
account, `node join <hub address> <code>` checks the hub's key against it
and joins (https unless --http; the certificate is not what is checked),
then `node run` (under pm2 or systemd) keeps the node connected. That
account needs its own `claude`, already logged in, and its own
"allowed_roots". Devices with every folder (`--all-roots`) reach the new
node at once; others get folders there with `devices set --node`, given as
paths on that node (they are checked there, not here). `nodes remove` (hub)
or `node leave` (node) part them. `--node-listen ADDR:PORT` (or
"node_listen" in config.json) serves the node routes on a socket of their
own, e.g. on the LAN while devices stay behind a proxy; then the main
socket does not serve them.

`devices lock` puts a device session to sleep without touching its grants:
its cookie stays valid but every request is refused until a passkey wakes
it in the app (or `devices unlock` here). Useful for a phone you have
mislaid but do not want to re-pair. A locked session stops sliding its
30-day idle expiry.

`trust` lists the folders whose project settings (hooks, allow rules,
commands with !`…` lines, .mcp.json) may run without asking — trusted in
the terminal (~/.claude.json, read only here) or from the app
(trust.py). `trust add` does what "Trust and continue" does in the app;
`trust remove` takes the app's trust back, so the app asks again.

Passkeys (passkey.py) are registered from the app, not here; `passkeys`
lists them, `passkeys remove` deletes one and `passkeys rename` relabels
one (the label is the server's own; the keychain shows "Clicker4AI" for
every key). A passkey carries no grants
at all: signing in with one creates a device with no folders, which then
needs `devices set` here like any other — that is the whole point of
grants being CLI-only.

A device paired by code or signed in with a passkey must carry a passkey:
until it registers one the app offers nothing else (`pair --no-passkey`
skips that, e.g. for a desktop without a platform authenticator). The
app can switch the requirement on; only `devices set <device> --no-passkey`
switches it off. A device with a passkey is locked after
"lock_idle_minutes" (~/.clicker4ai/config.json, default 15, 0 = never) without a
request.

`--files` (on `pair` or `devices set`) lets a device list, view and download
the files under its folders in the app (no Claude involved); `--files-upload`
also lets it upload (up to 50 MB, never over an existing file) and turns
`--files` on with it; `devices set <device> --no-files` turns both off
(files.py).

`quiet-hours` sets a nightly window (e.g. 00:30-08:00) in which no device
may start a new turn — a running one finishes. It is in each device's own
time zone, sent by the app; `--tz Europe/London` (else host time) covers a
device that has not sent one yet. `--quiet-exempt` (on `pair` or
`devices set`) leaves one device out (quiet.py).

`config` shows ~/.clicker4ai/config.json key by key; `config set` and
`config unset` change one key, checked as the server checks it, and leave
the rest of the file as written. `--host`, `--port` and `--public-url` on
`serve` are for that one run; `config set` keeps them. `config roots
add|remove` changes allowed_roots and names the devices that gain or lose
folders by it. All of it applies when the server restarts, except
max_runners: at the next start of a session's process.

`sdk` compares claude-agent-sdk with the `claude` CLI the runners use and
asks PyPI for a newer SDK inside the supported range (sdk_update.py);
`sdk update` installs it into this environment, checks the server still
imports and otherwise puts the old one back. The running server keeps the
old SDK until it is restarted. `sdk update-cli` runs `claude update` when
npm has a newer CLI (the CLI does not update itself from inside the
server); new sessions use it without a restart. The app offers both to a
device with the manage grant, after a passkey confirmation.
"""

from __future__ import annotations

import argparse
import functools
import logging
import shlex
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

WILDCARD_HOSTS = {"0.0.0.0", "::"}


def _public_url(raw: str) -> str:
    """argparse type: absolute http(s) URL without path, trailing / removed."""
    url = raw.strip().rstrip("/")
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.netloc or u.path or u.query or u.fragment:
        raise argparse.ArgumentTypeError(
            "expected http(s)://host[:port] without a path, e.g. https://rc.example.com")
    return url


def _resolve_public(args: argparse.Namespace, cfg) -> str | None:
    if args.public_url is not None:
        return args.public_url
    if cfg.extra.get("public_url"):
        try:
            return _public_url(str(cfg.extra["public_url"]))
        except argparse.ArgumentTypeError as e:
            sys.exit(f"config.json public_url: {e}")
    return None


def _urls(cfg, public: str | None) -> list[tuple[str, str]]:
    from .config import lan_ip

    urls = []
    if public:
        urls.append(("Public URL", public))
    if cfg.host in WILDCARD_HOSTS:
        lan = lan_ip()
        if lan:
            urls.append(("LAN (all interfaces)", f"http://{lan}:{cfg.port}"))
        urls.append(("This machine", f"http://localhost:{cfg.port}"))
    else:
        host = f"[{cfg.host}]" if ":" in cfg.host else cfg.host
        urls.append(("Listening on", f"http://{host}:{cfg.port}"))
    return urls


def _projects_note(manage_projects: bool, roots) -> None:
    """--manage-projects counts only on a node where the device has every
    folder (rpc.device_view): say so when it has that nowhere."""
    from .scope import NODE_ALL
    if manage_projects and roots is not None and not (
            isinstance(roots, dict) and NODE_ALL in roots.values()):
        print("  Note: manage projects works only on a node where the device has\n"
              "  every folder (--all-roots); it has that nowhere yet.")


def _print_pairing(base_url: str, no_qr: bool, roots: dict | None = None,
                   manage_devices: bool = False, terminal: bool = False,
                   require_passkey: bool = True, passkeys_ok: bool = True,
                   quiet_exempt: bool = False, files: bool = False,
                   files_upload: bool = False, manage_projects: bool = False) -> None:
    """Issue a one-time pairing code and print it with a link + QR. The code
    travels in the URL *fragment* — never in a query string."""
    from .auth import PAIRING_TTL_SECS, issue_pairing_code

    code = issue_pairing_code(roots=roots, manage_devices=manage_devices,
                              terminal=terminal, require_passkey=require_passkey,
                              quiet_exempt=quiet_exempt, files=files,
                              files_upload=files_upload,
                              manage_projects=manage_projects)
    link = f"{base_url}/#login={code}"
    mins = int(PAIRING_TTL_SECS // 60)
    print(f"\n  Pairing code (valid {mins} min, single use): {code}")
    folders = _roots_label(roots, none="none (grant with `devices set`)",
                           everything="all, on every node")
    print(f"  Folders: {folders}"
          f" · manage devices: {'yes' if manage_devices else 'no'}"
          f" · True View: {'yes' if terminal else 'no'}"
          f" · passkey: {'required' if require_passkey else 'optional'}")
    print(f"  Files: {'upload' if files_upload else 'view' if files else 'no'}"
          f" · quiet hours: {'exempt' if quiet_exempt else 'apply'}"
          f" · manage projects: {'yes' if manage_projects else 'no'}")
    _projects_note(manage_projects, roots)
    if require_passkey and not passkeys_ok:
        print("  Warning: passkeys are off here (they need an https public URL or\n"
              "  localhost), so this device could never meet the requirement —\n"
              "  pair with --no-passkey, or set public_url.")
    print(f"  Pairing link:\n  {link}\n")
    if not no_qr:
        try:
            import qrcode
            qr = qrcode.QRCode(border=1)
            qr.add_data(link)
            qr.make(fit=True)
            qr.print_ascii(invert=True)
            print("  Scan with the phone camera to open + pair this device.\n")
        except Exception:
            pass


def _setup_logging(level: str) -> None:
    """The server's own log ("clicker4ai.*"), apart from uvicorn's."""
    log = logging.getLogger("clicker4ai")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)
    log.setLevel(level.upper())
    log.propagate = False


def _serve(args: argparse.Namespace) -> None:
    import uvicorn

    from .config import DATA_DIR, Config, ConfigError, _parse_node_listen

    if (DATA_DIR / "node.json").exists():
        # two processes would share DATA_DIR/sessions
        sys.exit(f"clicker4ai: this account is a node of another hub "
                 f"({DATA_DIR / 'node.json'}); `c4ai node leave` first")
    cfg = Config.load()
    _setup_logging(cfg.log_level)
    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port
    public = _resolve_public(args, cfg)
    urls = _urls(cfg, public)

    print()
    print("  ┌─────────────────────────────────────────────┐")
    print("  │  Clicker4AI — remote control server         │")
    print("  └─────────────────────────────────────────────┘")
    for label, url in urls:
        print(f"  {label:28s} {url}")

    from . import main as main_mod
    from . import passkey
    main_mod.configure(public, cfg.port)
    if not args.no_pair:
        _print_pairing(urls[0][1], args.no_qr, passkeys_ok=passkey.available())
    print("  Pair devices with `c4ai pair`")
    try:
        node_sock = (_parse_node_listen(args.node_listen) if args.node_listen
                     else cfg.node_listen)
    except ConfigError as e:
        sys.exit(str(e).replace("config.json: node_listen", "--node-listen"))
    if node_sock and node_sock[1] == cfg.port:
        # the sockets are told apart by port (main._NodeSocketApart)
        sys.exit(f"the node socket needs a port of its own, not {cfg.port} "
                 "(the main one)")
    if node_sock:
        print(f"  Nodes connect to {node_sock[0]}:{node_sock[1]} "
              "(node routes only there)")

    if passkey.available():
        print(f"  Passkeys enabled for {passkey.rp_id()}\n")
    else:
        print("  Passkeys off: they need an https public URL "
              "(--public-url) or localhost\n")
    from . import sdk_update
    if not node_sock:
        server = uvicorn.Server(uvicorn.Config(main_mod.app, host=cfg.host, port=cfg.port,
                                               log_level="warning"))
        sdk_update.stopper = lambda: setattr(server, "should_exit", True)
        server.run()
    else:
        main_mod.NODE_SOCKET = node_sock
        server = uvicorn.Server(uvicorn.Config(main_mod.app, log_level="warning"))
        sdk_update.stopper = lambda: setattr(server, "should_exit", True)
        server.run(sockets=[_bind(cfg.host, cfg.port), _bind(*node_sock)])
    if sdk_update.restart_requested:
        sys.exit(sdk_update.RESTART_EXIT)


def _bind(host: str, port: int):
    import socket
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    s = socket.socket(family, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind((host, port))
    except OSError as e:
        sys.exit(f"cannot listen on {host}:{port}: {e.strerror}")
    s.listen(2048)
    s.set_inheritable(True)
    return s


def _checked_roots(cfg, raws: list[str], node: str | None = None) -> list[str]:
    """Folders on `node` (None = this host's), checked against its ceiling.
    Another node's folders cannot be checked here: they are kept as given
    (absolute, or ~ for that node's home) and the node drops what lies
    outside its own allowed_roots."""
    from .auth import local_node
    from .scope import ScopeError, validate_roots

    if node is not None and node != local_node()["id"]:
        out = []
        for raw in raws:
            raw = raw.strip().rstrip("/") or "/"
            if not (raw.startswith("/") or raw == "~" or raw.startswith("~/")):
                sys.exit(f"--root: {raw!r}: on another node give an absolute path "
                         "(or ~/... for that account's home)")
            if raw not in out:
                out.append(raw)
        return out
    try:
        return validate_roots(cfg.allowed_roots, raws)
    except ScopeError as e:
        sys.exit(f"--root: {e}")


def _node_arg(args: argparse.Namespace) -> str | None:
    """--node NODE (id or name) → node id; None without --node."""
    from .auth import local_node, resolve_node

    if not getattr(args, "node", None):
        return None
    local_node()   # the local one has an id even before the first serve
    node = resolve_node(args.node)
    if node is None:
        sys.exit(f"No such node: {args.node} (see `c4ai nodes`)")
    return node


def _roots_label(raw, none: str = "(none)", everything: str = "(all roots)") -> str:
    """A device's `roots` for the CLI: per node, with the node's name once
    there is more than one."""
    from .auth import list_nodes, local_node
    from .scope import node_roots

    if raw is None:
        return everything
    local = local_node()["id"]
    nodes = list_nodes()
    parts = []
    for n in nodes:
        paths = node_roots(raw, n["id"], local)
        if paths is None:
            text = "(whole node)"
        elif paths:
            text = ", ".join(paths)
        else:
            continue
        parts.append(f"{n.get('name')}: {text}" if len(nodes) > 1 else text)
    return "; ".join(parts) or none


def _pair(args: argparse.Namespace) -> None:
    from . import passkey
    from .config import Config

    from .auth import local_node

    cfg = Config.load()
    if args.all_roots and args.root:
        sys.exit("--all-roots takes no --root")
    node = _node_arg(args)
    if node is not None and not (args.root or args.all_roots):
        sys.exit("--node needs --root or --all-roots")
    roots = _checked_roots(cfg, args.root, node) if args.root else []
    # Default: no folders. A device is paired first and given access
    # deliberately, the same way a passkey login starts empty.
    value: dict | None
    if args.all_roots:
        value = None if node is None else {node: "all"}
    else:
        value = {node or local_node()["id"]: roots} if roots else {}
    public = _resolve_public(args, cfg)
    passkey.configure(public, cfg.port)
    _print_pairing(_urls(cfg, public)[0][1], args.no_qr,
                   roots=value, manage_devices=args.manage_devices,
                   terminal=args.terminal, require_passkey=not args.no_passkey,
                   passkeys_ok=passkey.available(), quiet_exempt=args.quiet_exempt,
                   files=args.files, files_upload=args.files_upload,
                   manage_projects=args.manage_projects)


def _fmt_ts(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


def _devices(args: argparse.Namespace) -> None:
    from .auth import DeviceStore
    from .config import Config

    cfg = Config.load()  # creates/secures the data dir
    devs = sorted(DeviceStore().list(), key=lambda d: d.get("last_seen") or 0,
                  reverse=True)
    print(f"allowed_roots: {', '.join(cfg.allowed_roots)}")
    print(f"quiet hours: {_quiet_label(cfg.extra.get('quiet_hours'), cfg.extra.get('quiet_tz'))}")
    if not devs:
        print("No signed-in devices. Pair one with `c4ai pair`.")
        return
    print(f"{'ID':10s} {'NAME':24s} {'PAIRED':17s} {'LAST SEEN':17s} "
          f"{'MANAGE':7s} {'TERM':5s} {'KEY':4s} {'REQ':4s} {'QUIET':6s} "
          f"{'TZ':16s} {'FILES':7s} {'PROJ':5s} "
          f"{'STATE':7s} ROOTS")
    for d in devs:
        roots = _roots_label(d.get("roots"))
        print(f"{d['id']:10s} {str(d['name'])[:24]:24s} "
              f"{_fmt_ts(d.get('created_at')):17s} {_fmt_ts(d.get('last_seen')):17s} "
              f"{'yes' if d.get('manage_devices') else 'no':7s} "
              f"{'yes' if d.get('terminal') else 'no':5s} "
              f"{'yes' if d.get('passkey') else 'no':4s} "
              f"{'yes' if d.get('require_passkey') else 'no':4s} "
              f"{'exempt' if d.get('quiet_exempt') else 'yes':6s} "
              f"{str(d.get('tz') or '-')[:16]:16s} "
              f"{_files_label(d):7s} "
              f"{'yes' if d.get('manage_projects') else 'no':5s} "
              f"{'locked' if d.get('locked') else 'active':7s} {roots}")


def _files_label(d: dict) -> str:
    return "upload" if d.get("files_upload") else "view" if d.get("files") else "no"


class _OnOff(argparse.BooleanOptionalAction):
    """--x / --no-x that refuses both (or either twice) in one command."""
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error(f"{' / '.join(self.option_strings)}: give only one")
        super().__call__(parser, namespace, values, option_string)


def _set_grants(args: argparse.Namespace) -> None:
    from .auth import DeviceStore
    from .config import Config

    cfg = Config.load()
    picked = [f for f, on in (("--root", args.root), ("--add-root", args.add_root),
                              ("--all-roots", args.all_roots),
                              ("--no-roots", args.no_roots)) if on]
    if len(picked) > 1:
        sys.exit(f"{' and '.join(picked)} cannot be combined")
    node = _node_arg(args)
    if node is not None and not picked:
        sys.exit("--node needs --root, --add-root, --all-roots or --no-roots")
    changes: dict = {}
    if picked:
        changes["node"] = node
    if args.root:
        changes["roots"] = _checked_roots(cfg, args.root, node)
    elif args.all_roots:
        changes["roots"] = None
    elif args.no_roots:
        changes["roots"] = []
    elif args.add_root:
        changes["add_roots"] = _checked_roots(cfg, args.add_root, node)
    for key, val in (("manage", args.manage_devices), ("terminal", args.terminal),
                     ("require_passkey", args.passkey),
                     ("quiet_exempt", args.quiet_exempt),
                     ("manage_projects", args.manage_projects)):
        if val is not None:
            changes[key] = val
    # upload needs viewing; no viewing means no upload either
    if args.files_upload and args.files is False:
        sys.exit("--files-upload and --no-files cannot be combined")
    if args.files_upload:
        changes["files"] = changes["files_upload"] = True
    elif args.files_upload is False:
        changes["files_upload"] = False
    if args.files is not None:
        changes["files"] = args.files
        if not args.files:
            changes["files_upload"] = False
    if not changes:
        sys.exit("Nothing to change: give at least one option (see --help)")
    store = DeviceStore()
    before = next((d for d in store.list() if d["id"] == args.device_id), {})
    dev = store.set_grants(args.device_id, **changes)
    if dev is None:
        sys.exit(f"No such device: {args.device_id}")
    from .auth import local_node
    from .scope import node_roots
    if args.add_root and node_roots(before.get("roots"), node or local_node()["id"],
                                    local_node()["id"]) is None:
        print("  It already has that whole node; folders left as they were.")
    folders = _roots_label(dev.get("roots"), none="none", everything="all, on every node")
    print(f"Device {args.device_id} ({dev.get('name')}): folders = {folders}"
          f" · manage devices: {'yes' if dev.get('manage_devices') else 'no'}"
          f" · True View: {'yes' if dev.get('terminal') else 'no'}"
          f" · passkey: {'required' if dev.get('require_passkey') else 'optional'}"
          f" · quiet hours: {'exempt' if dev.get('quiet_exempt') else 'apply'}"
          f" · files: {_files_label(dev)}"
          f" · manage projects: {'yes' if dev.get('manage_projects') else 'no'}")
    _projects_note(bool(dev.get("manage_projects")), dev.get("roots"))
    if dev.get("require_passkey") and not dev.get("passkey"):
        print("  It has no passkey yet: the app offers nothing but adding one.")


def _nodes(args: argparse.Namespace) -> None:
    """The hub's nodes: this host's (created on first use) and those that
    joined. Whether one is connected only the server knows (the app)."""
    from .auth import list_nodes, local_node
    from .config import Config

    Config.load()
    local_node()
    print(f"{'ID':10s} {'NAME':32s} {'WHERE':34s} JOINED")
    for n in list_nodes():
        where = "this host (in the server process)" if n.get("local") else "remote"
        print(f"{str(n.get('id')):10s} {str(n.get('name'))[:32]:32s} {where:34s} "
              f"{'' if n.get('local') else _fmt_ts(n.get('created_at'))}")


def _nodes_pair(args: argparse.Namespace) -> None:
    from .auth import NODE_PAIRING_TTL_SECS, issue_node_code
    from .config import Config

    cfg = Config.load()
    code = issue_node_code()
    print(f"\n  Node code (one use, {NODE_PAIRING_TTL_SECS // 60} minutes):\n\n  {code}\n")
    print("  On the node's account, with the hub's address as that host reaches it:\n"
          "  c4ai node join <hub>[:port] <code>   (https; --http if the hub has none)")
    if cfg.node_listen:
        host, port = cfg.node_listen
        print(f"  This hub serves nodes on {host}:{port} (node_listen).")
    print()


def _nodes_remove(args: argparse.Namespace) -> None:
    from .auth import list_nodes, remove_node, resolve_node
    from .config import Config

    Config.load()
    node = resolve_node(args.node)
    rec = next((n for n in list_nodes() if n.get("id") == node), None)
    if rec is None:
        sys.exit(f"No such node: {args.node} (see `c4ai nodes`)")
    if rec.get("local"):
        sys.exit("This host's node is part of the server; it cannot be removed")
    remove_node(node)
    print(f"Removed node {rec.get('name')} ({node}) and every device's folders on it.\n"
          "The server disconnects it within seconds; on that account "
          "`c4ai node leave --force` forgets the hub.")


def _node_join(args: argparse.Namespace) -> None:
    import asyncio

    from .config import Config
    from .node_client import NodeFailure, join

    cfg = Config.load()
    try:
        res = asyncio.run(join(args.hub, args.code, http=args.http, name=args.name))
    except NodeFailure as e:
        sys.exit(str(e))
    print(f"Joined the hub at {res['hub']} as {res['name']} ({res['node_id']}).")
    n = res.get("devices_all") or 0
    print(f"{n} device(s) with every folder (--all-roots) reach this node at once; "
          "others need `devices set --node` on the hub.")
    if not cfg.allowed_roots:
        print("Set this node's folders first: `c4ai config roots add <folder>`.")
    print("Run it with `c4ai node run` (keep it running: pm2 or systemd).")


def _node_leave(args: argparse.Namespace) -> None:
    import asyncio

    from .node_client import NodeFailure, leave

    try:
        print(asyncio.run(leave(force=args.force)))
    except NodeFailure as e:
        sys.exit(str(e))


def _node_run(args: argparse.Namespace) -> None:
    import asyncio

    from . import node_boot
    node_boot.enter(["node", "run"])   # a copy of the hub's code, if there is one
    from .node_client import NodeFailure, run

    _setup_logging(_log_level())
    try:
        code = asyncio.run(run(["node", "run"]))
    except NodeFailure as e:
        sys.exit(str(e))
    from . import sdk_update
    sys.exit(sdk_update.RESTART_EXIT if sdk_update.restart_requested else code)


def _log_level() -> str:
    from .config import Config
    return Config.load().log_level


def _passkeys(args: argparse.Namespace) -> None:
    from .config import Config
    from .passkey import list_public

    Config.load()
    keys = sorted(list_public(), key=lambda k: k.get("created_at") or 0, reverse=True)
    if not keys:
        print("No passkeys. Register one in the app: menu → Devices → Add passkey.")
        return
    print(f"{'ID':24s} {'NAME':24s} {'CREATED':17s} {'LAST USED':17s} "
          f"{'SYNCED':7s} USED BY")
    for k in keys:
        print(f"{str(k['id'])[:22]:24s} {str(k['name'])[:24]:24s} "
              f"{_fmt_ts(k.get('created_at')):17s} {_fmt_ts(k.get('last_used')):17s} "
              f"{'yes' if k.get('backed_up') else 'no':7s} "
              f"{', '.join(k.get('used_by') or []) or '-'}")
    print("\nIDs are shortened for display; `passkeys remove` accepts a prefix.")


def _passkeys_remove(args: argparse.Namespace) -> None:
    from .auth import DeviceStore
    from .config import Config
    from .passkey import devices_with_keys, list_public, remove

    Config.load()
    hits = [k for k in list_public() if str(k["id"]).startswith(args.passkey_id)]
    if not hits:
        sys.exit(f"No such passkey: {args.passkey_id}")
    if len(hits) > 1:
        sys.exit(f"{args.passkey_id} matches {len(hits)} passkeys — use a longer prefix")
    remove(hits[0]["id"])
    # devices left without a key stop asking for it (step-up, unlock)
    DeviceStore().clear_passkey(hits[0]["used_by"], devices_with_keys())
    print(f"Removed passkey {hits[0]['name']} ({hits[0]['id'][:22]}).")


def _passkeys_rename(args: argparse.Namespace) -> None:
    from .config import Config
    from .passkey import PasskeyError, list_public, rename

    Config.load()
    hits = [k for k in list_public() if str(k["id"]).startswith(args.passkey_id)]
    if not hits:
        sys.exit(f"No such passkey: {args.passkey_id}")
    if len(hits) > 1:
        sys.exit(f"{args.passkey_id} matches {len(hits)} passkeys — use a longer prefix")
    try:
        name = rename(hits[0]["id"], " ".join(args.name))
    except PasskeyError as e:
        sys.exit(str(e))
    print(f"Passkey {hits[0]['id'][:22]}: name = {name}")


def _trust_path(raw: str) -> str:
    return str(Path(raw).expanduser().resolve())


def _trust(args: argparse.Namespace) -> None:
    from . import trust

    rows = trust.listing()
    if not rows:
        print("No trusted folders.")
        return
    print(f"{'WHERE':14s} FOLDER")
    for r in rows:
        print(f"{' + '.join(r['where']):14s} {r['path']}")
    print("\nOnly the exact folder counts, never its subfolders. `trust remove`\n"
          "takes back the app's trust; the terminal's lives in ~/.claude.json.")


def _trust_add(args: argparse.Namespace) -> None:
    from . import trust

    cwd = _trust_path(args.folder)
    if not Path(cwd).is_dir():
        sys.exit(f"Not a folder: {cwd}")
    trust.add(cwd)
    print(f"Trusted: {cwd}")


def _trust_remove(args: argparse.Namespace) -> None:
    from . import trust

    cwd = _trust_path(args.folder)
    removed = trust.remove(cwd)
    print(f"No longer trusted from the app: {cwd}" if removed
          else f"Not trusted from the app: {cwd}")
    if trust.is_trusted(cwd):
        sys.exit("It is still trusted in the terminal: set \"hasTrustDialogAccepted\"\n"
                 "to false under its path in ~/.claude.json while no claude runs.")
    if not removed:
        sys.exit(1)


def _size(n: int | None) -> str:
    if n is None:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return "-"


def _trash(args: argparse.Namespace) -> None:
    from . import projtrash
    from .config import Config

    Config.load()
    rows = projtrash.entries()
    if not rows:
        print("The trash is empty.")
        return
    print(f"{'ID':23s} {'WHAT':7s} {'TRASHED':17s} {'DELETED ON':17s} {'SIZE':9s} PATH")
    for e in rows:
        print(f"{e['id']:23s} {'folder' if e.get('kind') == 'folder' else 'data':7s} "
              f"{_fmt_ts(e.get('trashed_at', 0) / 1000):17s} "
              f"{_fmt_ts(e.get('expires_at', 0) / 1000):17s} "
              f"{_size(e.get('size')):9s} {e.get('path')}")
    print(f"\nEntries are deleted for good after {projtrash.TRASH_DAYS} days. \"data\" = "
          "only the transcripts\nand sessions; the folder itself stayed.")


def _trash_restore(args: argparse.Namespace) -> None:
    from . import projtrash
    from .config import Config

    Config.load()
    try:
        e = projtrash.restore(args.entry_id)
    except projtrash.ProjectError as err:
        sys.exit(f"{err.message}: " + ", ".join(
            b.get("dest") or b.get("path") or b.get("sid") or b["code"]
            for b in err.data.get("blockers") or [{"code": err.code}]))
    projtrash.mark_restored(e.get("sessions") or [])
    print(f"Restored: {e['path']}"
          + (f" ({len(e['sessions'])} sessions; the server lists them within a minute)"
             if e.get("sessions") else ""))


def _trash_empty(args: argparse.Namespace) -> None:
    from . import projtrash
    from .config import Config

    Config.load()
    if not projtrash.delete_entry(args.entry_id):
        sys.exit(f"No such trash entry: {args.entry_id}")
    print(f"Deleted for good: {args.entry_id}")


def _rename(args: argparse.Namespace) -> None:
    from .auth import DeviceStore, _clean_name
    from .config import Config

    Config.load()
    store = DeviceStore()
    name = " ".join(args.name)
    if store.name_taken(name, except_id=args.device_id):
        sys.exit(f"{name!r} is already another device's name or id.")
    if not store.set_name(args.device_id, name):
        sys.exit(f"No such device (or empty name): {args.device_id}")
    print(f"Device {args.device_id}: name = {_clean_name(name)}")   # as stored


def _set_lock(args: argparse.Namespace) -> None:
    from .auth import DeviceStore
    from .config import Config

    Config.load()
    on = args.devices_command == "lock"
    if not DeviceStore().set_locked(args.device_id, on):
        sys.exit(f"No such device: {args.device_id}")
    print(f"Device {args.device_id}: {'locked' if on else 'active'}"
          + (" — its passkey (or `devices unlock`) wakes it" if on else ""))


def _revoke(args: argparse.Namespace) -> None:
    from .auth import DeviceStore
    from .config import Config
    from .passkey import drop_device

    Config.load()
    if DeviceStore().revoke(args.device_id):
        drop_device(args.device_id)   # unlist it; the credential stays
        print(f"Revoked device {args.device_id}.")
    else:
        sys.exit(f"No such device: {args.device_id}")


def _quiet_label(raw, tz=None) -> str:
    from .quiet import fmt, parse_window, parse_zone

    if not raw:
        return "off"
    try:
        start, end = parse_window(raw)
    except ValueError as e:
        return f"{raw!r} is not valid ({e}), so off"
    where = "host time"
    if tz:
        try:
            parse_zone(tz)
            where = tz
        except ValueError:
            where = f"host time — {tz!r} is not a known zone"
    return (f"{fmt(start)}-{fmt(end)} (each device's own zone; "
            f"{where} until it sends one)")


def _quiet_hours(args: argparse.Namespace) -> None:
    """Show or set config.json "quiet_hours" and "quiet_tz". Only those keys
    change: the file is the user's own, so nothing else is rewritten or
    added. "off" keeps the zone for the next window."""
    import json

    from .config import CONFIG_PATH, Config, write_private
    from .quiet import fmt, parse_window, parse_zone

    cfg = Config.load()
    if args.window is None and args.tz is None:
        label = _quiet_label(cfg.extra.get("quiet_hours"), cfg.extra.get("quiet_tz"))
        print(f"Quiet hours: {label}")
        return
    raw = json.loads(CONFIG_PATH.read_text()) if CONFIG_PATH.exists() else {}
    if args.tz is not None:
        if args.tz.lower() == "host":
            raw.pop("quiet_tz", None)
        else:
            try:
                parse_zone(args.tz)
            except ValueError as e:
                sys.exit(str(e))
            raw["quiet_tz"] = args.tz
    if args.window is None:
        pass
    elif args.window.lower() == "off":
        raw.pop("quiet_hours", None)
    else:
        try:
            start, end = parse_window(args.window)
        except ValueError as e:
            sys.exit(str(e))
        raw["quiet_hours"] = f"{fmt(start)}-{fmt(end)}"
    write_private(CONFIG_PATH, raw)
    print(f"Quiet hours: {_quiet_label(raw.get('quiet_hours'), raw.get('quiet_tz'))}"
          " — applies at once, no restart needed")


def _cfg_host(raw) -> str:
    from .config import _parse_host
    if raw is None:
        raise ValueError("host must be an IP address or a host name")
    return _parse_host(raw)


def _cfg_port(raw) -> int:
    from .config import _parse_port
    if raw is None:
        raise ValueError("port must be a number")
    return _parse_port(raw)


def _cfg_public_url(raw) -> str | None:
    if raw is None or raw == "":
        return None
    try:
        return _public_url(str(raw))
    except argparse.ArgumentTypeError as e:
        raise ValueError(f"public_url: {e}")


@functools.cache
def _cfg_keys() -> dict:
    """`config set` keys: name -> (check and normalise, default). Each check
    is the one the server applies, so a bad value never reaches the file.
    Built once, on first use; callers only read it."""
    from .config import (DEFAULT_ATTACH_TAIL, DEFAULT_HANDOFF_BUDGET,
                         DEFAULT_HOST, DEFAULT_LOCK_IDLE_MINUTES,
                         DEFAULT_LOG_LEVEL, DEFAULT_MAX_RUNNERS, DEFAULT_PORT,
                         _parse_attach_tail, _parse_backend,
                         _parse_handoff_budget, _parse_lock_idle,
                         _parse_log_level, _parse_max_runners)
    return {
        "host": (_cfg_host, DEFAULT_HOST),
        "port": (_cfg_port, DEFAULT_PORT),
        "public_url": (_cfg_public_url, None),
        "max_runners": (_parse_max_runners, DEFAULT_MAX_RUNNERS),
        "lock_idle_minutes": (_parse_lock_idle, DEFAULT_LOCK_IDLE_MINUTES),
        "log_level": (_parse_log_level, DEFAULT_LOG_LEVEL),
        "backend": (_parse_backend, "claude"),
        "attach_tail": (_parse_attach_tail, DEFAULT_ATTACH_TAIL),
        "handoff_budget": (_parse_handoff_budget, DEFAULT_HANDOFF_BUDGET),
        "node_listen": (_cfg_node_listen, None),
        "locks": (_cfg_locks, None),
    }


def _cfg_node_listen(raw) -> str | None:
    from .config import _parse_node_listen
    parsed = _parse_node_listen(raw)
    return None if parsed is None else f"{parsed[0]}:{parsed[1]}"


def _cfg_locks(raw) -> list[str] | None:
    """`config set locks terminal,files` (comma-separated; "" = none)."""
    from .config import _parse_locks
    names = [x.strip() for x in str(raw or "").split(",") if x.strip()]
    return _parse_locks(names) or None


_CFG_ELSEWHERE = {
    "allowed_roots": "`c4ai config roots add|remove`",
    "quiet_hours": "`c4ai quiet-hours`",
    "quiet_tz": "`c4ai quiet-hours --tz`",
    "incognito_mcp": "`c4ai config incognito-mcp add|remove`",
}
_CFG_RESTART = "Takes effect when the server restarts."
# keys the server rereads from the file, so no restart is needed
_CFG_LIVE = {"max_runners": "Takes effect at the next start of a session's "
                            "process; running ones are not stopped."}


def _cfg_raw() -> dict:
    import json

    from .config import CONFIG_PATH
    if not CONFIG_PATH.exists():
        return {}
    try:
        raw = json.loads(CONFIG_PATH.read_text())
    except ValueError as e:
        sys.exit(f"{CONFIG_PATH} is not valid JSON ({e}); fix it by hand")
    if not isinstance(raw, dict):
        sys.exit(f"{CONFIG_PATH} must hold a JSON object; fix it by hand")
    return raw


def _cfg_key(name: str) -> str:
    key = name.replace("-", "_")
    if key in _CFG_ELSEWHERE:
        sys.exit(f"{key} is set with {_CFG_ELSEWHERE[key]}")
    if key not in _cfg_keys():
        sys.exit(f"Unknown key {name!r}; one of: {', '.join(_cfg_keys())}")
    return key


def _config(args: argparse.Namespace) -> None:
    """Show config.json: every key, its value and whether it is the default.
    The file is read as it is, so a broken value shows up here instead of
    stopping the command."""
    from .config import CONFIG_PATH, _parse_roots

    raw = _cfg_raw()
    print(f"{CONFIG_PATH}{'' if CONFIG_PATH.exists() else ' (not there yet)'}")
    roots = raw.get("allowed_roots")
    try:
        _parse_roots(roots)
        label = ", ".join(roots)
    except ValueError as e:
        label = f"{roots!r} — invalid: {str(e).removeprefix('config.json: ')}" if roots is not None else "not set (required)"
    print(f"  {'allowed_roots':18s} {label}")
    for key, (check, default) in _cfg_keys().items():
        if key not in raw:
            label = f"{default if default is not None else '-'} (default)"
        else:
            try:
                value = check(raw[key])
                label = "-" if value is None else str(value)
            except ValueError as e:
                label = f"{raw[key]!r} — invalid: {str(e).removeprefix('config.json: ')}"
        print(f"  {key:18s} {label}")
    print(f"  {'quiet_hours':18s} "
          f"{_quiet_label(raw.get('quiet_hours'), raw.get('quiet_tz'))}")
    _print_incognito_mcp(raw.get("incognito_mcp"))
    known = {"allowed_roots", "quiet_hours", "quiet_tz", "incognito_mcp", *_cfg_keys()}
    other = [k for k in raw if k not in known]
    if other:
        print(f"  other keys (unused): {', '.join(other)}")
    print("Changes take effect when the server restarts; quiet hours at once, "
          "max_runners at the next start of a session's process, "
          "incognito_mcp at the next start of an incognito chat.")


def _print_incognito_mcp(raw) -> None:
    """One line per server: the tools the chat may call and the command.
    Env values are left out: they may hold tokens."""
    from .config import _parse_incognito_mcp

    label = "incognito_mcp"
    try:
        servers = _parse_incognito_mcp(raw)
    except ValueError as e:
        print(f"  {label:18s} invalid: {str(e).removeprefix('config.json: ')}")
        return
    if not servers:
        print(f"  {label:18s} none (default)")
    for name, srv in servers.items():
        tools = "all tools" if srv["tools"] is None else ", ".join(srv["tools"])
        env = f" env {', '.join(srv['env'])}" if srv["env"] else ""
        print(f"  {label:18s} {name}: {tools} — {shlex.join([srv['command'], *srv['args']])}{env}")
        label = ""


def _config_incognito_mcp_add(args: argparse.Namespace) -> None:
    """Give incognito chats one stdio MCP server, with the tools they may
    call (--tool) or, said out loud, all of them (--all-tools)."""
    from .config import CONFIG_PATH, MCP_NAME_RE, _parse_incognito_mcp, write_private

    if not MCP_NAME_RE.fullmatch(args.name):
        sys.exit("A server name may hold only letters, digits, - and _")
    if bool(args.tool) == args.all_tools:
        sys.exit("Name the tools an incognito chat may call (--tool NAME, "
                 "repeatable) or give --all-tools")
    env = {}
    for item in args.env:
        key, sep, value = item.partition("=")
        if not sep or not key:
            sys.exit(f"--env {item!r}: expected NAME=VALUE")
        env[key] = value
    entry = {"command": args.command, "args": args.arg}
    if env:
        entry["env"] = env
    if args.all_tools:
        entry["all_tools"] = True
    else:
        entry["tools"] = args.tool
    raw = _cfg_raw()
    servers = raw.get("incognito_mcp")
    if servers is not None and not isinstance(servers, dict):
        sys.exit("incognito_mcp in config.json is not an object; fix it by hand")
    servers = dict(servers or {})
    replaced = args.name in servers
    servers[args.name] = entry
    try:
        _parse_incognito_mcp(servers)
    except ValueError as e:
        sys.exit(str(e).removeprefix("config.json: "))
    raw["incognito_mcp"] = servers
    write_private(CONFIG_PATH, raw)
    print(f"{'Replaced' if replaced else 'Added'} {args.name} for incognito chats. "
          "Takes effect at the next start of an incognito chat (one already "
          "running keeps what it had until it stops).")


def _config_incognito_mcp_remove(args: argparse.Namespace) -> None:
    from .config import CONFIG_PATH, write_private

    raw = _cfg_raw()
    servers = raw.get("incognito_mcp")
    if not isinstance(servers, dict) or args.name not in servers:
        sys.exit(f"{args.name} is not in incognito_mcp")
    del servers[args.name]
    if not servers:
        del raw["incognito_mcp"]
    write_private(CONFIG_PATH, raw)
    print(f"Removed {args.name} from incognito chats. Takes effect at the next "
          "start of an incognito chat.")


def _config_set(args: argparse.Namespace) -> None:
    from .config import CONFIG_PATH, write_private

    key = _cfg_key(args.key)
    check, _ = _cfg_keys()[key]
    try:
        value = check(args.value)
    except ValueError as e:
        sys.exit(str(e).removeprefix("config.json: "))
    raw = _cfg_raw()
    if value is None:
        raw.pop(key, None)
    else:
        raw[key] = value
    write_private(CONFIG_PATH, raw)
    print(f"{key}: {'-' if value is None else value}. "
          f"{_CFG_LIVE.get(key, _CFG_RESTART)}")


def _config_unset(args: argparse.Namespace) -> None:
    from .config import CONFIG_PATH, write_private

    key = _cfg_key(args.key)
    raw = _cfg_raw()
    if key not in raw:
        print(f"{key} is not in config.json; the default applies.")
        return
    del raw[key]
    write_private(CONFIG_PATH, raw)
    default = _cfg_keys()[key][1]
    print(f"{key}: back to the default ({'-' if default is None else default}). "
          f"{_CFG_LIVE.get(key, _CFG_RESTART)}")


def _cfg_roots(raw: dict) -> list[str]:
    roots = raw.get("allowed_roots", [])
    if not isinstance(roots, list) or not all(isinstance(r, str) for r in roots):
        sys.exit("allowed_roots in config.json is not a list of paths; fix it by hand")
    return roots


def _config_roots_add(args: argparse.Namespace) -> None:
    """Add a folder to allowed_roots, the ceiling of every device's grants.
    Devices that reach more because of it are named: those granted "all
    roots", and those whose own grants lie under it (cut off earlier by
    `roots remove`)."""
    from .auth import DeviceStore
    from .config import CONFIG_PATH, _parse_roots, write_private

    raw = _cfg_raw()
    roots = _cfg_roots(raw)
    new = Path(args.folder).expanduser().resolve()
    if not new.is_dir():
        sys.exit(f"Not a folder: {new}")
    ceiling = [Path(r).expanduser().resolve() for r in roots]
    for r, c in zip(roots, ceiling):
        if new.is_relative_to(c):
            sys.exit(f"{new} is already inside allowed root {r}")
    home = Path.home().resolve()
    entry = f"~/{new.relative_to(home)}" if new.is_relative_to(home) else str(new)
    try:
        _parse_roots(roots + [entry])
    except ValueError as e:
        sys.exit(str(e).removeprefix("config.json: "))
    for r, c in zip(roots, ceiling):
        if c.is_relative_to(new):
            # Overlapping roots would make `roots remove` report losses
            # that the wider root still covers.
            sys.exit(f"{new} contains allowed root {r}; "
                     f"remove {r} first, then add {new}")
    raw["allowed_roots"] = roots + [entry]
    write_private(CONFIG_PATH, raw)
    print(f"Added {entry} to allowed_roots. {_CFG_RESTART}")
    from .auth import local_node
    from .scope import node_roots
    local = local_node()["id"]
    for d in DeviceStore().list():
        own = node_roots(d.get("roots"), local, local)   # allowed_roots is this node's
        if own is None:
            print(f"  {d['name']} gets {entry} (all folders)")
            continue
        back = [r for r in own
                if Path(r).expanduser().resolve().is_relative_to(new)]
        if back:
            print(f"  {d['name']} gets back {', '.join(back)}")


def _config_roots_remove(args: argparse.Namespace) -> None:
    """Take a folder out of allowed_roots. Device grants under it stay in
    devices.json but reach nothing (scope.device_scope cuts every grant to
    the ceiling), and come back if the folder is added again."""
    from .auth import DeviceStore
    from .config import CONFIG_PATH, write_private

    raw = _cfg_raw()
    roots = _cfg_roots(raw)
    gone = Path(args.folder).expanduser().resolve()
    match = [r for r in roots if Path(r).expanduser().resolve() == gone]
    if not match:
        sys.exit(f"{gone} is not in allowed_roots ({', '.join(roots) or 'empty'})")
    left = [r for r in roots if r not in match]
    if not left:
        sys.exit("allowed_roots needs at least one folder; add the new one first")
    raw["allowed_roots"] = left
    write_private(CONFIG_PATH, raw)
    print(f"Removed {match[0]} from allowed_roots. {_CFG_RESTART}")
    from .auth import local_node
    from .scope import node_roots
    local = local_node()["id"]
    ceiling = [Path(r).expanduser().resolve() for r in left]
    for d in DeviceStore().list():
        own = node_roots(d.get("roots"), local, local)   # allowed_roots is this node's
        if own is None:
            lost = [match[0]]
        else:
            lost = [r for r in own
                    if Path(r).expanduser().resolve().is_relative_to(gone)
                    and not any(Path(r).expanduser().resolve().is_relative_to(c)
                                for c in ceiling)]
        if lost:
            print(f"  {d['name']} loses {', '.join(lost)}")


def _sdk_status(args: argparse.Namespace) -> dict:
    from . import sdk_update as su

    latest = ""
    try:
        latest = su.pypi_latest()
    except Exception as e:
        print(f"  PyPI check failed: {e}")
    cli_latest = ""
    try:
        cli_latest = su.npm_latest_cli()
    except Exception as e:
        print(f"  npm check failed: {e}")
    inst, cli, bundled = su.installed(), su.system_cli(), su.bundled_cli()
    print(f"  claude CLI (runners):   {cli or 'not found'}")
    print(f"  newest CLI ({su.CLI_CHANNEL}):    {cli_latest or '?'}")
    print(f"  SDK installed:          {inst or 'none'}"
          f"  (released with CLI {bundled or '?'})")
    print(f"  newest SDK {su.SDK_RANGE}: {latest or '?'}")
    if cli and bundled and cli != bundled:
        print(f"  The CLI is {cli}, the SDK was tested with {bundled}.")
    return {"latest": latest, "installed": inst, "cli": cli, "cli_latest": cli_latest}


def _sdk(args: argparse.Namespace) -> None:
    from . import sdk_update as su

    st = _sdk_status(args)
    if st["latest"] and su.newer(st["latest"], st["installed"]):
        print(f"\n  Update available: `c4ai sdk update` "
              f"({st['installed']} → {st['latest']})")
    elif st["latest"]:
        print("\n  The SDK is up to date.")
    if st["cli"] and st["cli_latest"] and su.newer(st["cli_latest"], st["cli"]):
        print(f"  CLI update available: `c4ai sdk update-cli` "
              f"({st['cli']} → {st['cli_latest']})")
    elif st["cli"] and st["cli_latest"]:
        print("  The CLI is up to date.")


def _sdk_update_cli(args: argparse.Namespace) -> None:
    from . import sdk_update as su

    st = _sdk_status(args)
    if not (st["cli"] and st["cli_latest"] and su.newer(st["cli_latest"], st["cli"])):
        print("\n  Nothing to update.")
        return
    if not args.yes:
        ans = input(f"\n  Run `claude update` ({st['cli']} → {st['cli_latest']})? [y/N] ")
        if ans.strip().lower() not in ("y", "yes"):
            sys.exit("  Cancelled.")
    print("  Updating…")
    res = su.update_cli()
    print(f"  {res['message']}")
    if not res["ok"]:
        sys.exit(1)


def _sdk_update(args: argparse.Namespace) -> None:
    from . import sdk_update as su

    st = _sdk_status(args)
    target = st["latest"]
    if not target or not su.newer(target, st["installed"]):
        print("\n  Nothing to update.")
        return
    if not su.can_install():
        sys.exit(f"\n  No pip in this environment; run:\n  {su.hint_command(target)}")
    if not args.yes:
        ans = input(f"\n  Install claude-agent-sdk {target} into {sys.prefix}? [y/N] ")
        if ans.strip().lower() not in ("y", "yes"):
            sys.exit("  Cancelled.")
    print("  Installing…")
    res = su.install(target)
    print(f"  {res['message']}")
    if not res["ok"]:
        sys.exit(1)
    print("  Restart the server to use it (pm2: `pm2 restart clicker4ai`);\n"
          "  that stops every running session.")


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    from . import node_boot
    node_boot.enter_cli(argv)   # a joined node: the hub's code, as `node run`
    commands = ("serve", "pair", "devices", "revoke", "passkeys", "trust", "trash",
                "quiet-hours",
                "config", "sdk", "nodes", "node")
    # `serve` is the default: bare flags (or nothing) mean serve.
    if not argv or (argv[0] not in commands and argv[0] not in ("-h", "--help")):
        argv.insert(0, "serve")
    # A passkey id is base64url, so about one in 64 starts with "-", and a
    # passkey or device name may too ("-old"); argparse would take either for
    # an option. These subcommands take no options, so everything after them
    # is data.
    for cmd in (["passkeys", "remove"], ["passkeys", "rename"], ["devices", "rename"],
                ["devices", "lock"], ["devices", "unlock"], ["revoke"]):
        n = len(cmd)
        if argv[:n] == cmd and not {"-h", "--help", "--"} & set(argv[n:]):
            argv.insert(n, "--")
            break

    parser = argparse.ArgumentParser(
        prog="c4ai",
        description="Mobile PWA remote control for Claude Code",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    public_help = ("URL phones use to reach the server (e.g. "
                   "https://rc.example.com behind a reverse proxy); "
                   "used for pairing links and QR codes")

    p = sub.add_parser("serve", help="run the server (default)")
    p.add_argument("--host", default=None,
                   help="IP address to bind (default: 127.0.0.1; "
                        "0.0.0.0 = all interfaces)")
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--public-url", type=_public_url, default=None, help=public_help)
    p.add_argument("--node-listen", metavar="ADDR:PORT", default=None,
                   help="serve the node routes (/node/...) on this socket only, "
                        "e.g. a LAN address for remote nodes")
    p.add_argument("--no-qr", action="store_true")
    p.add_argument("--no-pair", action="store_true",
                   help="don't issue a pairing code at start (e.g. under pm2, "
                        "whose logs would keep it); use `pair` instead")
    p.set_defaults(func=_serve)

    p = sub.add_parser("pair", help="issue a one-time pairing code (link + QR)")
    p.add_argument("--node", metavar="NODE",
                   help="the node --root / --all-roots are on (id or name; "
                        "default: this host's for --root, every node for --all-roots)")
    p.add_argument("--root", action="append", metavar="DIR",
                   help="give the device this folder (repeatable; must be "
                        "inside allowed_roots; default: none at all)")
    p.add_argument("--all-roots", action="store_true",
                   help="give the device every folder (on every node, or on --node)")
    p.add_argument("--manage-devices", action="store_true",
                   help="let the device list and sign out other devices in the app")
    p.add_argument("--terminal", action="store_true",
                   help="allow True View (full Claude Code TUI; `!cmd` runs shell "
                        "commands directly, regardless of --root)")
    p.add_argument("--no-passkey", action="store_true",
                   help="do not require the device to register a passkey first "
                        "(e.g. a desktop without Touch ID)")
    p.add_argument("--quiet-exempt", action="store_true",
                   help="may start turns during quiet hours")
    p.add_argument("--files", action="store_true",
                   help="may list, view and download files under its folders")
    p.add_argument("--files-upload", action="store_true",
                   help="may also upload files (implies --files)")
    p.add_argument("--manage-projects", action="store_true",
                   help="may move project folders and put them in the trash "
                        "(and restore them) in the app, with a passkey; only on a "
                        "node where it has every folder (--all-roots)")
    p.add_argument("--public-url", type=_public_url, default=None, help=public_help)
    p.add_argument("--no-qr", action="store_true")
    p.set_defaults(func=_pair)

    p = sub.add_parser("devices", help="list signed-in devices (or change grants)")
    p.set_defaults(func=_devices)
    dsub = p.add_subparsers(dest="devices_command")
    q = dsub.add_parser("set", help="change a device's grants (the flags of `pair`; "
                                    "what you leave out stays as it is)")
    q.add_argument("device_id", metavar="DEVICE")
    q.add_argument("--node", metavar="NODE",
                   help="the node the folder options change (id or name; default: "
                        "this host's for --root/--add-root, every node otherwise)")
    q.add_argument("--root", action="append", metavar="DIR",
                   help="only these folders on the node (repeatable; replaces its "
                        "current ones)")
    q.add_argument("--add-root", action="append", metavar="DIR",
                   help="add this folder to the current ones (repeatable)")
    q.add_argument("--all-roots", action="store_true",
                   help="every folder (on every node, or on --node)")
    q.add_argument("--no-roots", action="store_true",
                   help="no folders at all (what a passkey login starts with), "
                        "or none on --node")
    q.add_argument("--manage-devices", action=_OnOff,
                   default=None, help="may list and sign out other devices in the app")
    q.add_argument("--terminal", action=_OnOff, default=None,
                   help="may open True View")
    q.add_argument("--passkey", action=_OnOff, default=None,
                   help="must carry a passkey (the app can only switch this on)")
    q.add_argument("--quiet-exempt", action=_OnOff, default=None,
                   help="may start turns during quiet hours")
    q.add_argument("--files", action=_OnOff, default=None,
                   help="may list, view and download files under its folders")
    q.add_argument("--files-upload", action=_OnOff, default=None,
                   help="may also upload files (implies --files)")
    q.add_argument("--manage-projects", action=_OnOff, default=None,
                   help="may move project folders and put them in the trash "
                        "(and restore them) in the app, with a passkey; only on a "
                        "node where it has every folder (--all-roots)")
    q.set_defaults(func=_set_grants)
    for name, helptext in (("lock", "refuse its requests until a passkey wakes it"),
                           ("unlock", "wake a locked device")):
        q = dsub.add_parser(name, help=helptext)
        q.add_argument("device_id", metavar="DEVICE")
        q.set_defaults(func=_set_lock)
    q = dsub.add_parser("rename", help="give a device a different name "
                                       "(must be unique)")
    q.add_argument("device_id", metavar="DEVICE")
    q.add_argument("name", nargs="+", metavar="NAME")
    q.set_defaults(func=_rename)

    p = sub.add_parser("passkeys", help="list registered passkeys")
    p.set_defaults(func=_passkeys)
    ksub = p.add_subparsers(dest="passkeys_command")
    q = ksub.add_parser("remove", help="delete a passkey (id or a prefix of it)")
    q.add_argument("passkey_id")
    q.set_defaults(func=_passkeys_remove)
    q = ksub.add_parser("rename", help="give a passkey a different name "
                                       "(the label here and in the app)")
    q.add_argument("passkey_id")
    q.add_argument("name", nargs="+", metavar="NAME")
    q.set_defaults(func=_passkeys_rename)

    p = sub.add_parser("trust", help="list folders trusted to run their project "
                                     "settings (hooks, allow rules, commands)")
    p.set_defaults(func=_trust)
    tsub = p.add_subparsers(dest="trust_command")
    q = tsub.add_parser("add", help="trust a folder, as \"Trust and continue\" does")
    q.add_argument("folder")
    q.set_defaults(func=_trust_add)
    q = tsub.add_parser("remove", help="take back the app's trust in a folder")
    q.add_argument("folder")
    q.set_defaults(func=_trust_remove)

    p = sub.add_parser("trash", help="project folders and Claude data put in the "
                                     "trash from the app (this node's)")
    p.set_defaults(func=_trash)
    tsub = p.add_subparsers(dest="trash_command")
    q = tsub.add_parser("restore", help="put an entry back where it came from")
    q.add_argument("entry_id", metavar="ID")
    q.set_defaults(func=_trash_restore)
    q = tsub.add_parser("empty", help="delete an entry for good now")
    q.add_argument("entry_id", metavar="ID")
    q.set_defaults(func=_trash_empty)

    p = sub.add_parser("quiet-hours", help="show or set the nightly window with "
                                           "no new prompts")
    p.add_argument("window", nargs="?", metavar="HH:MM-HH:MM|off",
                   help="e.g. 00:30-08:00; off removes it")
    p.add_argument("--tz", metavar="ZONE|host",
                   help="time zone for a device that has not sent its own "
                        "yet, e.g. Europe/London; host (the default) = the "
                        "host's local time")
    p.set_defaults(func=_quiet_hours)

    p = sub.add_parser("config", help="show config.json (or change one key)")
    p.set_defaults(func=_config)
    csub = p.add_subparsers(dest="config_command")
    q = csub.add_parser("set", help="set a key, checked as the server checks it")
    q.add_argument("key", help="host, port, public_url, max_runners, "
                               "lock_idle_minutes, log_level, backend, "
                               "attach_tail or handoff_budget")
    q.add_argument("value")
    q.set_defaults(func=_config_set)
    q = csub.add_parser("unset", help="remove a key, so its default applies")
    q.add_argument("key")
    q.set_defaults(func=_config_unset)
    q = csub.add_parser("roots", help="change allowed_roots, the ceiling of "
                                      "every device's folders")
    rsub = q.add_subparsers(dest="roots_command", required=True)
    r = rsub.add_parser("add", help="add a folder (not your home or above)")
    r.add_argument("folder")
    r.set_defaults(func=_config_roots_add)
    r = rsub.add_parser("remove", help="remove a folder; lists the devices "
                                       "that lose it")
    r.add_argument("folder")
    r.set_defaults(func=_config_roots_remove)
    q = csub.add_parser("incognito-mcp", help="MCP servers an incognito chat "
                                              "gets (none by default)")
    rsub = q.add_subparsers(dest="incognito_mcp_command", required=True)
    r = rsub.add_parser("add", help="add (or replace) a stdio MCP server")
    r.add_argument("name", help="server name (letters, digits, - and _)")
    r.add_argument("--command", required=True, help="program that runs the server")
    r.add_argument("--arg", action="append", default=[], metavar="ARG",
                   help="one argument (repeatable; --arg=-x for one starting with -)")
    r.add_argument("--env", action="append", default=[], metavar="NAME=VALUE",
                   help="environment variable (repeatable); stored in "
                        "config.json, so prefer a token file over a token")
    r.add_argument("--tool", action="append", default=[], metavar="NAME",
                   help="a tool the chat may call, without the mcp__ prefix "
                        "(repeatable)")
    r.add_argument("--all-tools", action="store_true",
                   help="let the chat call every tool of the server")
    r.set_defaults(func=_config_incognito_mcp_add)
    r = rsub.add_parser("remove", help="take a server away from incognito chats")
    r.add_argument("name")
    r.set_defaults(func=_config_incognito_mcp_remove)

    p = sub.add_parser("sdk", help="compare the Agent SDK with the claude CLI")
    p.set_defaults(func=_sdk)
    ssub = p.add_subparsers(dest="sdk_command")
    q = ssub.add_parser("update", help="install the newest SDK in the supported range")
    q.add_argument("--yes", action="store_true", help="do not ask")
    q.set_defaults(func=_sdk_update)
    q = ssub.add_parser("update-cli", help="run `claude update` when npm has a newer CLI")
    q.add_argument("--yes", action="store_true", help="do not ask")
    q.set_defaults(func=_sdk_update_cli)

    p = sub.add_parser("nodes", help="list the nodes (clicker processes) devices "
                                     "get folders on")
    p.set_defaults(func=_nodes)
    nsub = p.add_subparsers(dest="nodes_command")
    q = nsub.add_parser("pair", help="a one-time code for `node join` on another account")
    q.set_defaults(func=_nodes_pair)
    q = nsub.add_parser("remove", help="forget a node that joined")
    q.add_argument("node", metavar="NODE", help="id or name")
    q.set_defaults(func=_nodes_remove)

    p = sub.add_parser("node", help="run this account as a node of a hub elsewhere")
    nsub = p.add_subparsers(dest="node_command", required=True)
    q = nsub.add_parser("join", help="join a hub with a code from its `nodes pair`")
    q.add_argument("hub", help="the hub's address: host or host:port (or a URL)")
    q.add_argument("code", help="the code `c4ai nodes pair` printed on the hub")
    q.add_argument("--http", action="store_true",
                   help="plain http (the channel is encrypted either way)")
    q.add_argument("--name", help="this node's name (default: host/account)")
    q.set_defaults(func=_node_join)
    q = nsub.add_parser("leave", help="leave the hub")
    q.add_argument("--force", action="store_true",
                   help="forget the hub here even if it cannot be reached")
    q.set_defaults(func=_node_leave)
    q = nsub.add_parser("run", help="connect to the hub and serve it (keep running)")
    q.set_defaults(func=_node_run)

    p = sub.add_parser("revoke", help="sign out a device")
    p.add_argument("device_id", metavar="DEVICE")
    p.set_defaults(func=_revoke)

    args = parser.parse_args(argv)
    if getattr(args, "device_id", None):
        from .auth import DeviceStore
        ref = args.device_id
        args.device_id = DeviceStore().resolve(ref)
        if args.device_id is None:
            sys.exit(f"No such device: {ref}")
    from .config import CONFIG_PATH, ConfigError
    try:
        args.func(args)
    except ConfigError as e:
        # a setup mistake, not a bug: the message alone, with the full path
        msg = str(e)
        if msg.startswith("config.json:"):
            msg = f"{CONFIG_PATH}:{msg.removeprefix('config.json:')}"
        sys.exit(msg)


if __name__ == "__main__":
    main()
