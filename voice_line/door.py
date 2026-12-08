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

The sender's permission mode (measured on 2.1.337, docs/cli-commands.md): a session that bypasses permission prompts HOLDS a
message whose sender did not attest its permission mode ("Held peer message", for its user to approve in its terminal), and
one whose attested class differs from its own. The attestation is Claude Code's own envelope around the text,
`<cross-session-message from-name="…" from-mode="bypass|prompting">\\n…\\n</cross-session-message>`, which the session
parses out of the message (a label the sender asserts; the inbox also reads the connecting pid from the kernel). The door
attests the class of the session's own last recorded permission mode (`envelope`, `mode_class`), and reads the session's
record for a held notice about what it sent (`held`). With no recorded mode the text goes as it is, as before.

The Codex door is providers.codex.CodexDoor. FileDoor stands in for a working session in tests."""
from __future__ import annotations

import dataclasses as dc
import json
import os
import pathlib
import threading
import re
import time
import unicodedata

from . import system

HOME = pathlib.Path.home()
SENDER_NAME = "voice line"              # how the session names the line (from-name: "Message from @voice-line")
TAG = "cross-session-message"
HELD_MARK = "Held peer message"         # the start of the session's own record row for a message it holds
HELD_WINDOW_S = 300.0                   # a sent text is looked for in held notices this long after it was sent
MODE_TAIL = 1 << 18                     # the record's last bytes read for its permission mode (records are hundreds of MB)
# The modes whose class is certain from the record alone. bypassPermissions is the bypass class; plan is the bypass class only
# when it was entered from bypass, which the record does not say, so it has no class here.
_PROMPTING = ("default", "acceptEdits", "auto", "dontAsk")
# Claude Code escapes a body where an opening angle (or one of its lookalikes) starts the envelope's own tag, and then the
# rebuilt envelope differs and the attestation is dropped. A text holding "<", a character NFKC folds to "<", or one of these
# angle lookalikes is sent without the envelope, never in one the session would read differently. (« and », common in
# Arabic, are not among them.)
_OPENERS = set("<＜﹤‹˂ᐸ〈⟨〈❮⧼❬❰⟪")


def mode_class(mode):
    """A Claude Code permission mode -> "bypass" | "prompting" | None (not certain from the record)."""
    if mode == "bypassPermissions":
        return "bypass"
    return "prompting" if mode in _PROMPTING else None


def envelope(text, klass, name=SENDER_NAME):
    """The text in Claude Code's cross-session envelope with the attested class, exactly as the session builds and checks it
    (it rebuilds the envelope from what it parsed and drops the attestation unless the two are equal), or None: no class, or
    a text the envelope could not carry intact."""
    if klass not in ("bypass", "prompting"):
        return None
    if any(c in _OPENERS or unicodedata.normalize("NFKC", c) == "<" for c in text):
        return None
    if "crosssessionmessage" in re.sub(r"[^a-z]", "", unicodedata.normalize("NFKC", text).casefold()):
        return None
    return f'<{TAG} from-name="{name}" from-mode="{klass}">\n{text}\n</{TAG}>'


def last_mode(path, tail=MODE_TAIL):
    """The session's last recorded permission mode: the last "permissionMode" in its record (a "permission-mode" row, or a
    user row's own field), read from the end, or None. Claude Code writes it with the session's rows, so a mode changed
    since the last row is not seen yet."""
    try:
        with pathlib.Path(path).open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - tail))
            lines = f.read().split(b"\n")
    except (OSError, TypeError):
        return None
    for raw in reversed(lines):
        if b'"permissionMode"' not in raw:
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("permissionMode"), str):
            return row["permissionMode"]
    return None


_HELD = re.compile(r"preview: «(?P<preview>.*)»(?P<summary>[^«»]*?) — not delivered to Claude "
                   r"\((?P<n>\d+) held\)\.\s*(?P<cause>.*)$", re.S)


def held_notice(row):
    """A record row -> (preview, cause) when it is the session's notice that it holds a message, else None."""
    if not isinstance(row, dict) or row.get("type") != "system":
        return None
    c = row.get("content")
    if not isinstance(c, str) or not c.startswith(HELD_MARK):
        return None
    m = _HELD.search(c)
    if not m:
        cause = c.split(" held). ", 1)[1] if " held). " in c else ""
        return "", cause.strip()
    return m.group("preview"), m.group("cause").strip()


def _flat(s):
    return " ".join(str(s).split())


def _names(preview, text):
    """The preview a held notice shows (the start of the text, maybe cut short with an ellipsis) names this text."""
    p = _flat(preview).rstrip("…").rstrip()
    t = _flat(text)
    return bool(p) and (t.startswith(p) or _flat(text.split("\n", 1)[0]).startswith(p))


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
    def __init__(self, session_id, sessions=None, projects=None, connect_timeout=1.0, platform=None, attest=True,
                 clock=time.monotonic):
        self.session_id = session_id
        self.platform = platform or system.HERE
        self.sessions = pathlib.Path(sessions or HOME / ".claude/sessions")
        self.projects = pathlib.Path(projects or HOME / ".claude/projects")
        self.connect_timeout = connect_timeout
        self.attest = attest
        self.clock = clock
        self._socket = None
        self._names = {}
        self._sent = []             # [(text, sent at)]: what went in lately, looked for in the session's held notices
        self._held_seen = {}        # scan_appended's memory of the record, from the first send on
        self._record_path = None
        self._mu = threading.RLock()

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
        with self._mu:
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
        with self._mu:
            p = self.present()
            if not p.there or not self._socket:
                return False, p.why
            sock = self._socket
            record = self.record()
            content = (envelope(text, mode_class(last_mode(record))) if self.attest and record else None) or text
            msg = {"type": "user", "message": {"role": "user", "content": content}}
            if priority:
                msg["priority"] = priority
            line = json.dumps(msg, ensure_ascii=False) + "\n"
            self._mark(record)
            s = self.platform.inbox_socket()
            s.settimeout(self.connect_timeout)
            try:
                s.connect(sock)
                s.sendall(line.encode())
            except OSError as e:
                return False, f"the inbox refused: {type(e).__name__}"
            finally:
                s.close()
            self._sent.append((text, self.clock()))
            return True, ""

    def _mark(self, record):
        """Before the first send that is looked for: the record is read for held notices from its end as it is now."""
        if self._sent or not record:
            return
        try:
            st = pathlib.Path(record).stat()
        except OSError:
            return
        self._held_seen.clear()
        self._held_seen.update(path=str(record), inode=st.st_ino, offset=st.st_size)

    def held(self):
        """-> [(text, why)]: what this door sent that the session holds for its user's approval (its own "Held peer message"
        notice in its record), each told once. why is the session's own reason."""
        with self._mu:
            now = self.clock()
            self._sent = [(t, at) for t, at in self._sent if now - at < HELD_WINDOW_S]
            if not self._sent:
                return []
            record = self.record()
            if not record:
                return []
            notices = []

            def take(raw):
                if raw is None or HELD_MARK.encode() not in raw:
                    return
                try:
                    n = held_notice(json.loads(raw))
                except ValueError:
                    return
                if n:
                    notices.append(n)
            if not self._held_seen:
                self._held_seen.update(path=str(record), inode=None, offset=0)
            scan_appended(record, self._held_seen, take)
            out = []
            for preview, cause in notices:
                hit = next((i for i, (t, _) in enumerate(self._sent) if _names(preview, t)), None)
                if hit is None and not preview and len(self._sent) == 1:
                    hit = 0
                if hit is not None:
                    out.append((self._sent.pop(hit)[0], cause))
            return out

    def record(self):
        with self._mu:
            if self._record_path is not None and self._record_path.is_file():
                return self._record_path
            hits = sorted(self.projects.glob(f"*/{self.session_id}.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
            self._record_path = hits[0] if hits else None
            return self._record_path

    def session_name(self):
        """The session's title as Claude Code records it in the session's record: the last name given to it
        ("custom-title"), else the last generated title ("ai-title"), else the last summary. Read only, by byte offset
        (complete lines only), so a long record is read once."""
        with self._mu:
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

