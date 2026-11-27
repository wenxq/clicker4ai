"""Live transcript tailing: mirror turns appended to a claude session's
JSONL by OTHER processes (a terminal `claude` on the same session) into
the UI event log, so the webapp shows terminal activity in real time.

Dedup contract (enforced by the caller in sessions.py): the tailer only
reads while this UI session's own subprocess is quiet — rows our own
turns write are skipped by fast-forwarding the read offset to EOF when
the turn's result arrives.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import unicodedata
from pathlib import Path

from .config import CLAUDE_DIR
from .history import (_assistant_events, _clean_user_text, _user_events, full_user_text,
                      image_id)
from .events import MAX_TEXT, clip

try:
    # Private SDK helper (may move between SDK versions): resolves the transcript path
    # with the CLI's exact directory munging, worktree and long-path rules.
    from claude_agent_sdk._internal.sessions import _resolve_session_file_path
except ImportError:  # pragma: no cover — SDK internals moved
    _resolve_session_file_path = None


# Claude session ids are UUIDs; anything else could escape the projects dir
# (the id becomes the `<id>.jsonl` file name).
SESSION_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def valid_session_id(session_id: str) -> bool:
    return isinstance(session_id, str) and SESSION_ID_RE.fullmatch(session_id) is not None


def transcript_path(session_id: str, cwd: str | None) -> Path | None:
    if not valid_session_id(session_id):
        return None
    if _resolve_session_file_path is not None:
        try:
            return _resolve_session_file_path(session_id, cwd)
        except Exception:
            pass
    if not cwd:
        return None
    folder = project_dir(cwd)
    p = folder / f"{session_id}.jsonl" if folder is not None else None
    return p if p is not None and p.exists() else None


# the CLI cuts longer folder names and appends a hash
PROJECT_DIR_NAME_MAX = 200


def project_dir(cwd: str) -> Path | None:
    """The CLI's transcript folder for `cwd`, for when the SDK's private
    helpers are gone. A long name is matched by its first 200 characters:
    the hash differs between runtimes (the SDK does the same)."""
    projects = CLAUDE_DIR / "projects"
    safe = re.sub(r"[^a-zA-Z0-9]", "-",
                  unicodedata.normalize("NFC", os.path.realpath(cwd)))
    if len(safe) <= PROJECT_DIR_NAME_MAX:
        return projects / safe
    prefix = safe[:PROJECT_DIR_NAME_MAX] + "-"
    try:
        for entry in projects.iterdir():
            if entry.is_dir() and entry.name.startswith(prefix):
                return entry
    except OSError:
        pass
    return None


def rows_to_events(lines: list[str]) -> list[dict]:
    """Raw transcript JSONL lines → UI events, marked external.

    Applies the same visibility rules as the SDK's chain reader: only
    top-level user/assistant rows, no meta/sidechain/team entries.
    """
    evs: list[dict] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(row, dict) or row.get("type") not in ("user", "assistant"):
            continue
        if row.get("isMeta") or row.get("isSidechain") or row.get("teamName"):
            continue
        message = row.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if content is None:
            continue
        if row["type"] == "user":
            new = _user_events(content)
        else:
            new = _assistant_events(content)
        for ev in new:
            ev["external"] = True
        evs.extend(new)
    return evs


# What a message image may be served as (the formats the API takes)
IMAGE_MEDIA_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


def find_image(session_ids: list[str], cwd: str | None,
               wanted: str) -> tuple[str, bytes] | None:
    """(media type, bytes) of the image in a user message whose image_id is
    `wanted`, from the newest of the session's transcripts that has it.
    The app keeps no copy of what it sent: the transcript is the only one."""
    for sid in reversed(session_ids):
        path = transcript_path(sid, cwd)
        if path is None:
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if '"image"' not in line:
                        continue
                    found = _image_in_row(line, wanted)
                    if found is not None:
                        return found
        except OSError:
            continue
    return None


def _image_in_row(line: str, wanted: str) -> tuple[str, bytes] | None:
    try:
        row = json.loads(line)
    except ValueError:
        return None
    message = row.get("message") if isinstance(row, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if row.get("type") != "user" or not isinstance(content, list):
        return None
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "image":
            continue
        src = block.get("source") or {}
        data = src.get("data")
        if src.get("type") != "base64" or not isinstance(data, str) \
                or image_id(data) != wanted:
            continue
        return _decoded(block)
    return None


def _decoded(block: dict) -> tuple[str, bytes] | None:
    src = block.get("source") or {}
    if src.get("type") != "base64" or src.get("media_type") not in IMAGE_MEDIA_TYPES:
        return None
    try:
        return src["media_type"], base64.b64decode(src.get("data") or "", validate=True)
    except binascii.Error:
        return None


def find_image_at(session_ids: list[str], cwd: str | None, text: str,
                  count: int, from_end: int, index: int) -> tuple[str, bytes] | None:
    """An image the app sent, by position: `claude` stores a re-encoded
    copy (a big photo comes back as another JPEG), so its hash is not the
    one the app computed. Image `index` of the user message with this text
    and `count` images, the `from_end`-th such message from the newest.
    Two equal messages with the same number of images can be told apart
    only by that count."""
    text = clip(_clean_user_text(text)) if text else ""
    hits: list[dict] = []
    for sid in session_ids:
        path = transcript_path(sid, cwd)
        if path is None:
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if '"image"' not in line:
                        continue
                    block = _nth_image(line, text, count, index)
                    if block is not None:
                        hits.append(block)
        except OSError:
            continue
    if not 0 <= from_end < len(hits):
        return None
    return _decoded(hits[-1 - from_end])


def find_text_at(session_ids: list[str], cwd: str | None, text: str,
                 from_end: int) -> str | None:
    """The whole text of a prompt the chat shows clipped (one read from the
    transcript, e.g. typed in True View): the `from_end`-th user message,
    from the newest, whose clipped text is `text`. Only rows longer than
    the clip limit can hold one."""
    hits: list[str] = []
    for sid in session_ids:
        path = transcript_path(sid, cwd)
        if path is None:
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if len(line) <= MAX_TEXT:
                        continue
                    full = _full_text_in_row(line)
                    if full and clip(full) == text:
                        hits.append(full)
        except OSError:
            continue
    if not 0 <= from_end < len(hits):
        return None
    return hits[-1 - from_end]


def _full_text_in_row(line: str) -> str:
    try:
        row = json.loads(line)
    except ValueError:
        return ""
    if not isinstance(row, dict) or row.get("type") != "user":
        return ""
    message = row.get("message")
    if not isinstance(message, dict):
        return ""
    return full_user_text(message.get("content"))


def _nth_image(line: str, text: str, count: int, index: int) -> dict | None:
    try:
        row = json.loads(line)
    except ValueError:
        return None
    message = row.get("message") if isinstance(row, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if row.get("type") != "user" or not isinstance(content, list):
        return None
    images = [b for b in content if isinstance(b, dict) and b.get("type") == "image"]
    if len(images) != count or not 0 <= index < count:
        return None
    ev = next((e for e in _user_events(content) if e.get("kind") == "user_text"), None)
    if ev is None or ev.get("text") != text:
        return None
    return images[index]
