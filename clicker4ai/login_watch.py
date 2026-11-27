"""When the `claude` sign-in on this node ends.

A claude.ai sign-in lasts a fixed time; `claude auth status` reports its end
(`loginExpiresAt`, CLI 2.1.331) and whether the CLI is signed in at all.
The CLI warns about the end only on a process's stderr, which nobody reads
here, so the node asks itself and the hub shows the answer in the app to
the devices that can do something about it (rpc.py: True View and the
manage grant together; /login works only in True View).

The answer is cached for CACHE_SECS: `state` asks on every reconnect, and
one `claude auth status` takes about half a second. A True View terminal
that ends drops the cache (node.py), so a /login there clears the warning
on the next `state` instead of an hour later.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from datetime import datetime

WARN_DAYS = 7
CACHE_SECS = 3600
FAIL_CACHE_SECS = 60   # a failed or odd answer: ask again soon
STATUS_TIMEOUT_SECS = 10

_lock = threading.Lock()
_cache: tuple[dict | None, float] = (None, 0.0)


def _ask() -> dict | None:
    """`claude auth status` as {"logged_in", "expires_at" (ms or None)};
    None when it cannot be asked or says something unexpected."""
    exe = shutil.which("claude")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "auth", "status"], capture_output=True,
                             text=True, timeout=STATUS_TIMEOUT_SECS)
        data = json.loads(out.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if not isinstance(data, dict) or "loggedIn" not in data:
        return None
    expires_at = None
    raw = data.get("loginExpiresAt")
    if isinstance(raw, str):
        try:
            expires_at = int(datetime.fromisoformat(raw.replace("Z", "+00:00"))
                             .timestamp() * 1000)
        except ValueError:
            pass
    return {"logged_in": bool(data["loggedIn"]), "expires_at": expires_at}


def status() -> dict | None:
    """The cached answer, asked again once it is older than CACHE_SECS.
    Blocking: call it off the event loop."""
    global _cache
    with _lock:
        st, at = _cache
        if time.time() - at > (CACHE_SECS if st is not None else FAIL_CACHE_SECS):
            st = _ask()
            _cache = (st, time.time())
        return st


def forget() -> None:
    """Ask again next time (a True View terminal ended: maybe a /login)."""
    global _cache
    with _lock:
        _cache = (None, 0.0)


def warning() -> dict | None:
    """What the app should show: {"logged_out": True}, {"expires_at": ms}
    within WARN_DAYS of the end, else None (also when unknown: an API key
    or another provider has no end, and a failed ask says nothing)."""
    st = status()
    if st is None:
        return None
    if not st["logged_in"]:
        return {"logged_out": True}
    end = st["expires_at"]
    if end is not None and end - time.time() * 1000 < WARN_DAYS * 86_400_000:
        return {"expires_at": end}
    return None
