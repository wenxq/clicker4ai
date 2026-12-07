"""Throwaway data directory for the test scripts: C4AI_DATA_DIR under
e2e_test/ next to the checkout, set before `clicker4ai` is imported and
removed at exit, so a failed run leaves no devices, pairing codes or
sessions in the live ~/.clicker4ai. The only allowed_root is e2e_test/.

The `claude` the tests start gets auto memory off and a playground that is
its own git repository: auto memory is keyed by the git repository, and
inside this repo a test turn ("remember codeword …") lands in the real
project's memory. Transcripts go under the playground's own project key,
which `claude purge` removes at exit, so the playground does not stay in the
app's project list (a run killed by `timeout` leaves it until the next one)."""

import atexit
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST_ROOT = ROOT / "e2e_test"
PLAYGROUND = TEST_ROOT / "playground"


def isolate(name: str) -> Path:
    TEST_ROOT.mkdir(parents=True, exist_ok=True)
    d = Path(tempfile.mkdtemp(prefix=f"c4ai-{name}-", dir=TEST_ROOT))
    (d / "config.json").write_text(json.dumps(
        {"allowed_roots": [str(TEST_ROOT)]}))
    os.environ["C4AI_DATA_DIR"] = str(d)
    # every hub-node message through JSON, as over a wire (link.py)
    os.environ["C4AI_LINK_JSON"] = "1"
    # inherited by the SDK's and True View's `claude` and by `claude -p`
    os.environ["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    PLAYGROUND.mkdir(parents=True, exist_ok=True)
    if not (PLAYGROUND / ".git").exists():
        subprocess.run(["git", "init", "-q", str(PLAYGROUND)], check=True)
    atexit.register(shutil.rmtree, d, True)
    atexit.register(purge_playground, os.environ.get("CLAUDE_CONFIG_DIR"))
    return d


def purge_playground(config: str | None = None, folder: Path = PLAYGROUND) -> None:
    """Transcripts, file history and the ~/.claude.json entry of the
    playground (the same purge as an erased incognito chat). Skipped when
    the test has since pointed CLAUDE_CONFIG_DIR at its own folder
    (search_test): the shared one was not used, and `claude` would
    recreate the folder the test has just deleted."""
    if os.environ.get("CLAUDE_CONFIG_DIR") != config:
        return
    claude = shutil.which("claude")
    if claude:
        subprocess.run([claude, "purge", "-y", str(folder)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=60, check=False)
