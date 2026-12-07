"""The device-session cookie name carries the served port.

Cookies are keyed by name/domain/path, not port, so a dev and a prod instance
on the same host (different ports, different data dirs) shared one
`c4ai_session` cookie and logged each other out. `configure()` now folds the
served port into the name; unconfigured (tests, in-process use) keeps the
plain name the e2e scripts reference.

    .venv/bin/python scripts/cookie_scope_test.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import isolate  # noqa: E402

isolate("cookie_scope")

from clicker4ai import main as srv  # noqa: E402

fails = 0


def ok(cond: bool, msg: str) -> None:
    global fails
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails += 1


ok(srv._cookie_name() == srv.COOKIE_PLAIN,
   "unconfigured: plain name (e2e scripts keep working)")

srv.configure(None, 18780)
dev = srv._cookie_name()
ok(dev == f"{srv.COOKIE_PLAIN}_18780", "http dev: port suffix")
ok(not dev.startswith("__Host-"), "http: no __Host- prefix")

srv.configure(None, 18781)
prod = srv._cookie_name()
ok(prod == f"{srv.COOKIE_PLAIN}_18781", "http prod: port suffix")
ok(dev != prod, "two ports on one host get distinct cookie names")

srv.configure("https://example.com", 8443)
host = srv._cookie_name()
ok(host == f"{srv.COOKIE_HOST}_8443", "https: __Host- prefix + port suffix")
ok(host.startswith("__Host-"), "https: __Host- name stays valid")

srv.configure(None, 0)
ok(srv._cookie_name() == srv.COOKIE_PLAIN, "port 0: falls back to plain name")

print(f"\n{fails} FAILED" if fails else "\nOK")
sys.exit(1 if fails else 0)
