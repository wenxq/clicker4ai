"""SessionStart hook for True View terminals.

    python -m clicker4ai.session_hook <sid>

terminal.claude_argv adds it with --settings (next to quiet_hook.py).
`/clear` (and `/resume` of another session) in the TUI moves it to a new
claude session id, which the chat never hears of from its own SDK events.
The hook appends `{"source", "session_id"}` to a file in the session's
directory; the runner's transcript tail (sessions.py) takes the lines and
follows the new id. Kept to the stdlib; never blocks the TUI (always 0).
"""

from __future__ import annotations

import json
import os
import re
import sys

from .config import SESSIONS_DIR

TERM_SESSION_FILE = "term_session_starts"


def main() -> int:
    sid = sys.argv[1] if len(sys.argv) > 1 else ""
    if not re.fullmatch(r"[0-9a-f]{1,32}", sid):
        return 0
    try:
        data = json.loads(sys.stdin.read() or "{}")
        line = json.dumps({"source": data.get("source"),
                           "session_id": data.get("session_id")}) + "\n"
        fd = os.open(SESSIONS_DIR / sid / TERM_SESSION_FILE,
                     os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(line)
    except (OSError, ValueError, AttributeError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
