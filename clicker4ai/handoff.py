"""Hand a conversation over to another engine.

A Claude, opencode and Codex session each keep their conversation in their
own store, and none reads another's. What clicker4ai does hold for all three
is the shared event log (events.jsonl). A handoff opens a new session on the
target engine, copies that log in as history (marked `imported`), and puts a
digest of it in front of the first message the user sends there.

This module only builds the digest and the copied history; the session
plumbing is SessionManager.handoff.
"""

from __future__ import annotations

from .events import clip

DEFAULT_BUDGET = 60_000       # characters of digest
MIN_BUDGET = 2_000
MAX_BUDGET = 400_000

ENGINE_LABEL = {"claude": "Claude Code", "opencode": "OpenCode", "codex": "Codex"}

# the only rows worth carrying over; cards, streaming fragments and status
# notices describe the old engine's process, not the conversation
HISTORY_KINDS = ("user_text", "text", "thinking", "tool_start", "tool_result")
# fields that point into the old engine's own store (images are read back
# from its transcript, opencode ids belong to its server)
DROP_FIELDS = ("seq", "images", "oc_message_id", "uuid", "stale")

_FULL_RESULT = 800
_FULL_ERROR = 2_000
_FULL_EVENT = 20_000
_COMPACT_TEXT = 300
_COMPACT_ERROR = 200

HEADER = (
    "The conversation below happened earlier with another AI coding assistant "
    "({engine}) in this same project folder. Continue from where it stopped. "
    "Do not redo work it reports as done. Files may have changed since, so "
    "read a file again before editing it. Your next instruction follows the "
    "closing tag.")


def label(backend: str) -> str:
    return ENGINE_LABEL.get(backend, backend)


def history_rows(events: list[dict]) -> list[dict]:
    """The rows of `events` that a new session on another engine gets as its
    history: the conversation only, cut loose from the old engine's ids."""
    out = []
    for ev in events:
        if ev.get("kind") not in HISTORY_KINDS:
            continue
        out.append({k: v for k, v in ev.items() if k not in DROP_FIELDS})
    return out


def _one_line(text: str, limit: int) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[:limit].rstrip() + "…"


def _turns(events: list[dict]) -> list[list[dict]]:
    """Group the rows by user message: a turn starts at each user_text."""
    turns: list[list[dict]] = []
    for ev in events:
        if ev.get("kind") not in HISTORY_KINDS or ev.get("kind") == "thinking":
            continue
        if ev["kind"] == "user_text" or not turns:
            turns.append([])
        turns[-1].append(ev)
    return turns


def _render(turn: list[dict], full: bool) -> str:
    lines: list[str] = []
    for ev in turn:
        kind = ev["kind"]
        text = ev.get("text") or ""
        if kind == "user_text":
            lines.append("User: " + (clip(text, _FULL_EVENT) if full
                                     else _one_line(text, _COMPACT_TEXT)))
        elif kind == "text":
            lines.append("Assistant: " + (clip(text, _FULL_EVENT) if full
                                          else _one_line(text, _COMPACT_TEXT)))
        elif kind == "tool_start":
            summary = ev.get("summary") or ""
            lines.append(f"[tool {ev.get('tool') or '?'}"
                         + (f": {_one_line(summary, 120)}" if summary else "") + "]")
        elif kind == "tool_result":
            failed = bool(ev.get("is_error"))
            if full:
                body = clip(text, _FULL_ERROR if failed else _FULL_RESULT)
            elif failed:
                body = _one_line(text, _COMPACT_ERROR)
            else:
                continue        # a compact turn keeps only what failed
            if body.strip():
                lines.append(("  error: " if failed else "  result: ") + body)
    return "\n".join(lines)


def build_digest(events: list[dict], budget: int = DEFAULT_BUDGET,
                 source: str = "claude") -> str:
    """The conversation in `events` as one block of text of at most about
    `budget` characters, newest turns whole and older ones squeezed, then
    dropped. "" when there was no conversation."""
    budget = max(MIN_BUDGET, min(int(budget), MAX_BUDGET))
    turns = _turns(events)
    if not turns:
        return ""
    full = [_render(t, True) for t in turns]
    compact = [_render(t, False) for t in turns]
    shown = list(full)
    size = sum(len(s) + 1 for s in shown)
    # squeeze from the oldest turn forward, the newest stays whole
    for i in range(len(turns) - 1):
        if size <= budget:
            break
        size -= len(shown[i]) - len(compact[i])
        shown[i] = compact[i]
    # still over: drop the oldest turns, keeping at least the newest
    dropped = 0
    while size > budget and len(shown) - dropped > 1:
        size -= len(shown[dropped]) + 1
        dropped += 1
    body = shown[dropped:]
    if len(body) == 1 and len(body[0]) > budget:
        body[0] = clip(body[0], budget)
    note = (f"[{dropped} earlier turn{'s' if dropped != 1 else ''} left out]\n"
            if dropped else "")
    return (HEADER.format(engine=label(source)) + "\n"
            f"<prior_conversation from=\"{source}\">\n"
            + note + "\n\n".join(body) + "\n</prior_conversation>")


def handoff_title(title: str, backend: str) -> str:
    """"Fix login" -> "Fix login → Codex"; a title that already ends in an
    arrow suffix gets the new engine instead of a second one."""
    base = (title or "").strip()
    for name in ENGINE_LABEL.values():
        suffix = f" → {name}"
        if base.endswith(suffix):
            base = base[: -len(suffix)].rstrip()
    base = base or "Session"
    return f"{base[:50].rstrip()} → {label(backend)}"
