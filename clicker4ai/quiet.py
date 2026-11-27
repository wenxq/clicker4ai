"""Quiet hours: a nightly window in which no device may start a new turn.

config.json "quiet_hours": "HH:MM-HH:MM" (e.g. "00:30-08:00"; a window may
cross midnight), in the device's own time zone: the app sends it (an IANA
name from Intl) when it connects and the server keeps it on the device
("tz" in devices.json, main._ws_auth), so the window follows a phone that
travels. A device that has not sent one yet gets "quiet_tz" when set, else
the host's local time. Set with `c4ai quiet-hours`, never from the app. A
device is left out only by `--quiet-exempt` (on `pair` or
`devices set <device>`).

A turn already running when the window opens finishes, and its permission
cards can still be answered; what is refused is the next prompt. The chat
checks in main.py; True View (the real TUI, where the server sees only
keystrokes) gets a UserPromptSubmit hook (quiet_hook.py). The hub decides
for the device that last typed into the terminal and tells the node with
every terminal message and whenever the answer changes (main._TermRelay);
the node keeps the answer in a file the hook reads, so a node needs no
window, zone or clock of its own.

Read from config.json on every check (cached by mtime), so a change made
with the CLI applies without a restart — also to terminals already open.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import CONFIG_PATH, SESSIONS_DIR

_WINDOW_RE = re.compile(r"(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})")
# what a device may send as its zone: an IANA name, never a path
_ZONE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}")

# True View: the refusal for the device that last typed into the session's
# terminal, present only while prompts are refused (term_attach.py writes
# it with the hub's answer, quiet_hook.py reads it)
TERM_QUIET_FILE = "term_quiet_refusal"

_cache: tuple = (None, None, None)   # (config stamp, window, zone)


def parse_window(raw: str) -> tuple[int, int]:
    """"HH:MM-HH:MM" → (start, end) in minutes after midnight."""
    m = _WINDOW_RE.fullmatch(str(raw).replace(" ", ""))
    if not m:
        raise ValueError("quiet hours must look like 00:30-08:00")
    h1, m1, h2, m2 = map(int, m.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59:
        raise ValueError("quiet hours: hours 0–23, minutes 0–59")
    start, end = h1 * 60 + m1, h2 * 60 + m2
    if start == end:
        raise ValueError("quiet hours: start and end must differ")
    return start, end


def parse_zone(raw: str) -> ZoneInfo:
    """An IANA zone name → ZoneInfo."""
    try:
        return ZoneInfo(str(raw))
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"unknown time zone {raw!r} (e.g. Europe/London)") from None


def device_zone(raw) -> str | None:
    """A zone name a device sent, when it is a known IANA zone, else None."""
    if not isinstance(raw, str) or len(raw) > 64 or not _ZONE_RE.fullmatch(raw):
        return None
    try:
        ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return raw


def fmt(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _load() -> tuple[tuple[int, int] | None, ZoneInfo | None]:
    """(window, zone) from config.json. A window the CLI would refuse
    (edited by hand) counts as none; such a zone as host time, so a typo
    does not lift the limit."""
    global _cache
    try:
        st = CONFIG_PATH.stat()
        stamp = (st.st_mtime_ns, st.st_ino)
    except OSError:
        return None, None
    if _cache[0] == stamp:
        return _cache[1], _cache[2]
    try:
        cfg = json.loads(CONFIG_PATH.read_text())
        raw = cfg.get("quiet_hours")
        value = parse_window(raw) if raw else None
    except (OSError, ValueError, AttributeError):
        cfg, value = {}, None
    try:
        zone = parse_zone(cfg["quiet_tz"]) if cfg.get("quiet_tz") else None
    except (ValueError, AttributeError):
        zone = None
    _cache = (stamp, value, zone)
    return value, zone


def window() -> tuple[int, int] | None:
    """The configured window, or None when there is none."""
    return _load()[0]


def active(now: datetime | None = None,
           device_tz: str | None = None) -> tuple[int, int] | None:
    """The window when it is open now (in the device's zone when given and
    known, else the configured one), else None."""
    win, zone = _load()
    if win is None:
        return None
    if now is None:
        dz = device_zone(device_tz)
        now = datetime.now(ZoneInfo(dz) if dz else zone)
    t = now.hour * 60 + now.minute
    start, end = win
    inside = start <= t < end if start < end else (t >= start or t < end)
    return win if inside else None


def refusal(device: dict | None) -> str | None:
    """Why this device may not start a turn now, or None."""
    if device and device.get("quiet_exempt"):
        return None
    win = active(device_tz=(device or {}).get("tz"))
    if win is None:
        return None
    return (f"Quiet hours until {fmt(win[1])} — a running turn finishes, "
            "new prompts wait")


def mark_term_quiet(sid: str, reason: str | None) -> None:
    """Record whether True View prompts are refused now, and why."""
    path = SESSIONS_DIR / sid / TERM_QUIET_FILE
    try:
        if reason:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(reason)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass
