"""The working session, found. A fixed session.id goes stale when a program that wraps Claude Code (a gateway, say) restarts
its own session under a new id; session.pick finds the session again instead, when the line starts and at the start of
every call (server.py).

    resolve(session_settings) -> (id, why)      id "" when none is found; why says what was looked for

session.id, when set, is the fixed override and is returned as it is. session.pick = "latest": among Claude Code's session
records (~/.claude/projects/<folder slug>/<id>.jsonl) in session.pick_folder (any folder when empty), the one written to
last whose first PICK_HEAD bytes hold session.pick_contains (any when empty). Subagent records (agent-*.jsonl) are not
sessions. Read only: nothing is written to the CLI's session store."""
from __future__ import annotations

import json
import pathlib
import re

HOME = pathlib.Path.home()
PICK_HEAD = 512 * 1024          # how far into a record session.pick_contains is looked for
PICK_MAX = 200                  # at most this many of the latest records are opened in one lookup
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def folder_slug(folder):
    """Claude Code's folder name for a working folder's records: every character but a letter or a digit becomes "-"."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(folder))


def _holds(path, text):
    if not text:
        return True
    try:
        with pathlib.Path(path).open("rb") as f:
            head = f.read(PICK_HEAD)
    except OSError:
        return False
    # (the record is JSON lines: a text inside a prompt is stored as a JSON string, its quotes escaped)
    return any(t.encode() in head for t in (text, json.dumps(text, ensure_ascii=False)[1:-1], json.dumps(text)[1:-1]))


def resolve(session, projects=None):
    """-> (id, why): the fixed session.id, else the session session.pick finds, else ("", what was looked for)."""
    fixed = (session.id or "").strip()
    if fixed:
        return fixed, ""
    if not session.pick:
        return "", "no session.id and no session.pick"
    if session.provider != "claude":
        return "", "session.pick finds Claude Code sessions only; set session.id"
    projects = pathlib.Path(projects or HOME / ".claude/projects")
    folder = str(session.pick_folder or "")
    pattern = f"{folder_slug(folder)}/*.jsonl" if folder else "*/*.jsonl"
    records = []
    for p in projects.glob(pattern):
        if not _UUID.match(p.stem):
            continue
        try:
            records.append((p.stat().st_mtime, p))
        except OSError:
            continue
    records.sort(reverse=True)
    for _, p in records[:PICK_MAX]:
        if _holds(p, session.pick_contains):
            return p.stem, ""
    where = f"in {folder}" if folder else "in any folder"
    what = f" holding «{session.pick_contains}»" if session.pick_contains else ""
    return "", f"session.pick found no Claude Code session {where}{what}"
