"""Search over past sessions (clicker4ai/search.py), in process.

Builds a throwaway CLAUDE_CONFIG_DIR with hand-made transcripts under
e2e_test/ (removed at exit), so the live ~/.claude is never read. No
`claude` process, no server.

    timeout -s KILL 300 .venv/bin/python scripts/search_test.py
"""

import atexit
import json
import re
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _testdata import ROOT, TEST_ROOT, isolate  # noqa: E402

# environment first: clicker4ai reads it at import (config.CLAUDE_DIR)
isolate("search")
base = Path(tempfile.mkdtemp(prefix="c4ai-search-claude-", dir=TEST_ROOT))
atexit.register(shutil.rmtree, base, True)
os.environ["CLAUDE_CONFIG_DIR"] = str(base / "claude")

from clicker4ai import search  # noqa: E402
from clicker4ai.scope import Scope  # noqa: E402

inside = (base / "work" / "proj").resolve()
outside = (base / "elsewhere" / "proj").resolve()
for d in (inside, outside):
    d.mkdir(parents=True)
scope = Scope([(base / "work").resolve()])

n = 0


def transcript(cwd: Path, rows: list[dict], title: str | None = None) -> str:
    global n
    n += 1
    sid = f"00000000-0000-4000-8000-{n:012d}"
    # named as the CLI names it, so a project's folder is found
    folder = base / "claude" / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(cwd))
    folder.mkdir(parents=True, exist_ok=True)
    lines = []
    for i, r in enumerate(rows):
        r = {"cwd": str(cwd), "sessionId": sid,
             "timestamp": f"2026-09-{10 + n:02d}T10:{i:02d}:00.000Z", **r}
        lines.append(json.dumps(r, ensure_ascii=False, separators=(",", ":")))
    if title:
        lines.append(json.dumps({"type": "custom-title", "customTitle": title,
                                 "sessionId": sid}, ensure_ascii=False,
                                separators=(",", ":")))
    (folder / f"{sid}.jsonl").write_text("\n".join(lines) + "\n")
    return sid


def user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def claude(text):
    return {"type": "assistant", "message": {"role": "assistant",
            "content": [{"type": "text", "text": text}]}}


def tool_result(text):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "x", "content": text}]}}


A = transcript(inside, [
    user("ok, a small LXC for gitea with silverbullet"),
    claude("For that, ile pamięci ram: 1 GB is enough.\nThe file lists a program."),
    user('he said "hello" twice'),
])
B = transcript(inside, [
    user("the file is part of the program"),
    claude("Rdzeń jednostki ma 4 wątki. ŁÓDŹ nocą."),
])
C = transcript(inside, [user("nothing here")], title="Serwer Gitea")
D = transcript(inside, [user("look"), tool_result("secretword in a file")])
E = transcript(inside, [user("main"), {**claude("hiddenword from a subagent"), "isSidechain": True}])
F = transcript(outside, [user("gitea ram outside the scope")])
G = transcript(inside, [user("x " + "a" * 200_000)])
H = transcript(inside, [claude("Plan for forgejo:\n- 2 cores, 2 GB memory\n\n"
                               "zzzebra comes later")])


def ids(q):
    found, _ = search.search(q, scope.contains)
    return {s["session_id"] for s in found}


fails = 0


def check(what, cond, got=None):
    global fails
    print(("ok   " if cond else "FAIL ") + what + ("" if cond or got is None else f": {got!r}"))
    fails += not cond


check("all words in one line", ids("gitea silverbullet") == {A})
check("all words in one paragraph, across lines", ids("forgejo memory") == {H})
check("not across paragraphs", ids("forgejo zzzebra") == set())
check("not across messages", ids("gitea ram") == set())
check("scope: a session outside the roots is left out", F not in ids("gitea ram"))
check("* crosses words in one line", ids("ile*ram") == {A})
check("words match from their start", ids("ile") == {A})
check("leading * finds mid-word", ids("*ile") == {A, B})
check("? is one character", ids("rdze?") == {B})
check("[..] is one of", ids("rdze[nń]") == {B})
check("no diacritics folding", ids("rdzen") == set())
check("uppercase Polish letters", ids("łódź") == {B})
check("* carries on within a word", ids("ser*er") == {C})
check("session name is searched", ids("serwer") == {C})
check("phrase", ids('"pamięci ram"') == {A} and ids('"ram pamięci"') == set())
check("quotes in the text (JSON escaped)", ids('"hello" twice') == {A})
check("tool results are not searched", ids("secretword") == set())
check("subagent rows are not searched", ids("hiddenword") == set())

found, _ = search.search("ile*ram", scope.contains)
s = found[0]
check("snippet and find text", [p[0] for p in s["snippet"] if p[1]] == ["ile pamięci ram"]
      and s["find"] == ["ile pamięci ram"] and s["role"] == "assistant")
check("unnamed session is called after its first prompt",
      s["summary"].startswith("ok, a small LXC"))


def one(q):
    found, _ = search.search(q, scope.contains)
    s = found[0]
    return "".join(p[0] for p in s["snippet"]), [p[0] for p in s["snippet"] if p[1]], s["find"]


text, hits, find = one("gitea silverbullet")
check("every word marked in the snippet", hits == ["gitea", "silverbullet"]
      and find == ["gitea", "silverbullet"]
      and text == "ok, a small LXC for gitea with silverbullet")
text, hits, find = one("memory forgejo")
check("words on two lines: a window each", hits == ["forgejo", "memory"]
      and find == ["memory", "forgejo"] and " … " in text, text)
text, hits, find = one("gitea gitea")
check("a word given twice is marked and found once",
      [h.lower() for h in hits] == ["gitea"] and len(find) == 1, (hits, find))
I = transcript(inside, [user("qqstart " + "filler " * 60 + "qqend")])
text, hits, _ = one("qqstart qqend")
check("far apart in one line: an ellipsis between", hits == ["qqstart", "qqend"]
      and "…" in text and len(text) < 200, text)

for bad in ("r*m", "ab", "", "a?c"):
    try:
        search.search(bad, scope.contains)
        check(f"refused: {bad!r}", False)
    except search.QueryError:
        check(f"refused: {bad!r}", True)

other = (base / "work" / "other").resolve()
other.mkdir()
J = transcript(other, [user("gitea silverbullet in the other project")])
check("project: only its own sessions", {s["session_id"] for s in
      search.search("gitea silverbullet", scope.contains, project=str(inside))[0]} == {A})
check("project: the other one", {s["session_id"] for s in
      search.search("gitea silverbullet", scope.contains, project=str(other))[0]} == {J})
check("no project: both", ids("gitea silverbullet") == {A, J})
check("project with no transcripts", search.search(
    "gitea", scope.contains, project=str(base / "work" / "none"))[0] == [])

t0 = time.perf_counter()
ids("aaa*b")
dt = time.perf_counter() - t0
check(f"a 200k-character line stays fast ({dt:.2f}s)", dt < 2)

# ---- sessions of other engines (opencode, Codex): by name only ------------
def row(sid, title, backend, when, cwd=inside):
    return {"session_id": sid, "summary": title, "cwd": str(cwd),
            "cwd_short": str(cwd), "last_modified_ms": when,
            "context_tokens": 7, "model": "m", "backend": backend}


# "quokka" is in no Claude transcript above, so these are the only hits
rows = [row("oc1", "Quokka migration plan", "opencode", 5),
        row("cx1", "quokka stripes fix", "codex", 4),
        row("oc2", "something else entirely", "opencode", 3),
        row("oc3", "(untitled)", "opencode", 2),
        row("cx2", "dreadful quokkas\nacross  lines", "codex", 1)]


def engine_search(q, **kw):
    return search.search(q, scope.contains, extra=rows, **kw)


def other_ids(q):
    return {s["session_id"] for s in engine_search(q)[0] if s["backend"] != "claude"}


check("another engine's name is searched (a word start: quokkas too)",
      other_ids("quokka") == {"oc1", "cx1", "cx2"})
check("words match from their start", other_ids("okka") == set()
      and other_ids("*okka") == {"oc1", "cx1", "cx2"})
check("all words must be in the name", other_ids("quokka plan") == {"oc1"})
check("a phrase", other_ids('"quokka stripes"') == {"cx1"})
check("? and [..]", other_ids("quokk?") == {"oc1", "cx1", "cx2"}
      and other_ids("quokk[a]") == {"oc1", "cx1", "cx2"})
check("an untitled one is never found", other_ids("untitled") == set())
check("whitespace in a name is folded", other_ids('"across lines"') == {"cx2"})
hit = next(s for s in engine_search("migration")[0] if s["session_id"] == "oc1")
check("the row says whose it is and shows the name",
      hit["role"] == "title" and hit["backend"] == "opencode" and hit["find"] == []
      and [p[0] for p in hit["snippet"] if p[1]] == ["migration"]
      and hit["context_tokens"] == 7 and hit["model"] == "m" and "_path" not in hit)
check("a Claude hit says so too",
      all(s["backend"] == "claude" for s in search.search("gitea", scope.contains)[0]))
merged, _ = search.search("gitea silverbullet", scope.contains, extra=[
    row("oc9", "gitea silverbullet notes", "opencode", 10**15)])
check("merged newest first with the Claude hits",
      merged[0]["session_id"] == "oc9" and A in {s["session_id"] for s in merged}
      and all(s["backend"] == "claude" for s in merged[1:]),
      [(s["session_id"], s["backend"]) for s in merged])
for bad in ("ab", "", "a?c"):
    try:
        search.search(bad, scope.contains, extra=rows)
        check(f"the same query errors with extra rows: {bad!r}", False)
    except search.QueryError:
        check(f"the same query errors with extra rows: {bad!r}", True)
page, more = search.search("*okka", scope.contains, limit=2, extra=rows)
page2, more2 = search.search("*okka", scope.contains, limit=2, offset=2, extra=rows)
check("paging over the merged list", [s["session_id"] for s in page] == ["oc1", "cx1"]
      and more and [s["session_id"] for s in page2] == ["cx2"] and not more2,
      ([s["session_id"] for s in page], more, [s["session_id"] for s in page2], more2))
check("without extra it is the old search", search.search("gitea silverbullet", scope.contains)[0]
      == search.search("gitea silverbullet", scope.contains, extra=[])[0])

print("FAILED" if fails else "all passed")
sys.exit(1 if fails else 0)
