"""The door. One small interface into the working session, the same door typing uses:

    door.present()  -> Presence(there, why, pid)             level: asked of the session itself every time
    door.post(text) -> (ok, why)                             a call marker, as given (never the caller's words); nothing is added
    door.record()   -> path of the session's own record (its transcript), read by record.Follower
    door.session_name() -> the session's own name as its CLI records it, or None (shown at the top of the call page;
                       read only: nothing is ever written to the CLI's session store)

ClaudeCodeDoor (proven 2026-11-27): every Claude Code session binds an inbox socket and writes a registry file
~/.claude/sessions/<pid>.json naming its sessionId, pid, procStart (the process start time as system.py reads it: on Linux
/proc/<pid>/stat field 22, on macOS the UTC `ps -o lstart` text) and the socket path. Registry files of crashed or resumed
sessions stay behind, so a file alone proves nothing: the session is there only when a file for its id names a live pid with
that very start time AND its socket accepts a connection. Only `*.json` registry files are read; the `.key` files beside them
are never opened.

The Codex door is providers.codex.CodexDoor. FileDoor stands in for a working session in tests."""
from __future__ import annotations

import dataclasses as dc
import json
import os
import pathlib

from . import system

HOME = pathlib.Path.home()


@dc.dataclass(frozen=True)
class Presence:
    there: bool
    why: str = ""
    pid: int | None = None


def _proc_start(pid):
    return system.HERE.process_start(pid)


_TITLE_KINDS = {b'"custom-title"': ("custom-title", "customTitle"), b'"ai-title"': ("ai-title", "aiTitle"),
                b'"summary"': ("summary", "summary")}


LINE_CHUNK = 64 * 1024              # a line is read at most this much at a time; longer lines are skipped, never held


def scan_appended(path, seen, on_line):
    """Stream the complete lines appended to `path` since the last call, read only, with bounded memory: one line of at
    most LINE_CHUNK bytes is held at a time (a longer line is passed over unread). `seen` remembers the path, its
    inode, size, mtime and the offset after the last complete line, so a later call scans only what was appended; a
    file replaced or cut shorter is read again from its start (`on_line(None)` is called first to say so). A half-written
    last line waits for its newline."""
    path = pathlib.Path(path)
    try:
        st = path.stat()
    except OSError:
        return
    if seen.get("path") != str(path) or seen.get("inode") != st.st_ino or st.st_size < seen.get("offset", 0):
        seen.clear()
        seen.update(path=str(path), inode=st.st_ino, offset=0)
        on_line(None)
    seen.update(size=st.st_size, mtime=st.st_mtime_ns)
    if st.st_size <= seen["offset"]:
        return
    with path.open("rb") as f:
        f.seek(seen["offset"])
        while True:
            start = f.tell()
            line = f.readline(LINE_CHUNK)
            if not line:
                return
            if not line.endswith(b"\n"):
                if len(line) < LINE_CHUNK:          # (half written: read again next time)
                    return
                while line and not line.endswith(b"\n"):   # (a long line: passed over, never parsed)
                    line = f.readline(LINE_CHUNK)
                if not line:
                    f.seek(start)
                    return
                seen["offset"] = f.tell()
                continue
            seen["offset"] = start + len(line)
            on_line(line)


def record_title(path, seen):
    """-> the best title in a Claude Code session record, or None: the last "custom-title", else the last "ai-title",
    else the last "summary". `seen` keeps what was read between calls (see scan_appended)."""
    if not path:
        return None
    titles = seen.setdefault("titles", {})

    def take(raw):
        if raw is None:
            titles.clear()
            return
        for mark, (kind, field) in _TITLE_KINDS.items():
            if mark in raw:
                try:
                    row = json.loads(raw)
                except ValueError:
                    return
                if isinstance(row, dict) and row.get("type") == kind and isinstance(row.get(field), str) and row[field].strip():
                    titles[kind] = row[field]
                return
    scan_appended(path, seen, take)
    seen["titles"] = titles
    for kind in ("custom-title", "ai-title", "summary"):
        if titles.get(kind):
            return titles[kind]
    return None


class ClaudeCodeDoor:
    def __init__(self, session_id, sessions=None, projects=None, connect_timeout=1.0, platform=None):
        self.session_id = session_id
        self.platform = platform or system.HERE
        self.sessions = pathlib.Path(sessions or HOME / ".claude/sessions")
        self.projects = pathlib.Path(projects or HOME / ".claude/projects")
        self.connect_timeout = connect_timeout
        self._socket = None
        self._names = {}

    def _candidates(self):
        out = []
        for f in self.sessions.glob("*.json"):
            try:
                d = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(d, dict) and d.get("sessionId") == self.session_id:
                out.append(d)
        return sorted(out, key=lambda d: d.get("startedAt") or 0, reverse=True)

    def present(self):
        found = self._candidates()
        if not found:
            self._socket = None
            return Presence(False, "no registry file for the session")
        why = "no live process for the session"
        for d in found:
            pid, sock = d.get("pid"), d.get("messagingSocketPath")
            if not isinstance(pid, int) or not sock or self.platform.process_start(pid) != str(d.get(self.platform.start_field)):
                continue
            s = self.platform.inbox_socket()
            if s is None:
                why = f"the line cannot reach a Claude Code inbox on {self.platform.name} (use the hand-off's headless driver)"
                continue
            s.settimeout(self.connect_timeout)
            try:
                s.connect(sock)
            except OSError as e:
                why = f"the inbox refused: {type(e).__name__}"
                continue
            finally:
                s.close()
            self._socket = sock
            return Presence(True, "", pid)
        self._socket = None
        return Presence(False, why)

    def post(self, text, priority=None):
        """priority: Claude Code's own field on an inbox message (None: the session's own default; "now": it interrupts
        the running turn and takes the message at once, measured on 2.1.337: docs/cli-commands.md)."""
        p = self.present()
        if not p.there:
            return False, p.why
        msg = {"type": "user", "message": {"role": "user", "content": text}}
        if priority:
            msg["priority"] = priority
        line = json.dumps(msg, ensure_ascii=False) + "\n"
        s = self.platform.inbox_socket()
        s.settimeout(self.connect_timeout)
        try:
            s.connect(self._socket)
            s.sendall(line.encode())
        except OSError as e:
            return False, f"the inbox refused: {type(e).__name__}"
        finally:
            s.close()
        return True, ""

    def record(self):
        hits = sorted(self.projects.glob(f"*/{self.session_id}.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        return hits[0] if hits else None

    def session_name(self):
        """The session's title as Claude Code records it in the session's record: the last name given to it
        ("custom-title"), else the last generated title ("ai-title"), else the last summary. Read only, by byte offset
        (complete lines only), so a long record is read once."""
        return record_title(self.record(), self._names)


class FileDoor:
    """A TEST door (round 5's page check): no session. Every post is written into a session-shaped record file (the rows a
    Claude Code record has: enqueue, dequeue, the peer user row, an assistant answer, turn_duration), so the follower sees it
    read and answered exactly as from a real session. Always present."""

    def __init__(self, folder, answer="Noted. I have your words and I am working on them now."):
        self.folder = pathlib.Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "session.jsonl"
        self.path.touch()
        self.answer = answer

    def present(self):
        return Presence(True, "", os.getpid())

    def post(self, text, priority=None):         # (priority: a real inbox's; this test door has none)
        import datetime
        def at():
            return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        rows = [{"type": "queue-operation", "operation": "enqueue", "timestamp": at(), "content": text},
                {"type": "queue-operation", "operation": "dequeue", "timestamp": at()},
                {"type": "user", "timestamp": at(), "isMeta": True, "isSidechain": False,
                 "message": {"role": "user", "content": "Another Claude session sent a message:\n" + text},
                 "origin": {"kind": "peer", "from": "unknown"}},
                {"type": "assistant", "timestamp": at(), "isSidechain": False,
                 "message": {"role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": self.answer}]}},
                {"type": "system", "subtype": "turn_duration", "timestamp": at(), "durationMs": 10}]
        with self.path.open("a") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
        return True, ""

    def record(self):
        return self.path

    def session_name(self):
        """(tests) the text of a file `name` in the folder, or None."""
        try:
            return (self.folder / "name").read_text().strip() or None
        except OSError:
            return None

    def posted(self):
        """(tests) the texts posted, in order."""
        return [r["content"] for r in (json.loads(x) for x in self.path.read_text().splitlines() if x.strip())
                if r.get("type") == "queue-operation" and r.get("operation") == "enqueue"]

