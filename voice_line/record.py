"""The session's record, read. The session's own transcript (one writer: Claude Code) followed as it is written, by byte
offset, complete lines only. Each line becomes at most one fact:

    ("read", text, at)        the session took a message in: between steps (queued_command) or as a new turn (a peer user row)
    ("typed", text, at)       the caller typed to the session at the computer
    ("said", text, at)        the session wrote text to the caller (assistant text)
    ("step", tool, input, at, id) the session started a tool
    ("result", tool, text, at, line, id) a tool's result came back (line: its line in the record, so it can be read whole;
                              id: the tool_use id of its step; facts() itself gives ("result", id, text, at))
    ("refused", tool, text, at, line) the session's own permissions or hooks refused that tool call (permissionDecision
                              reject/deny on an error result); its "result" fact follows
    ("prompt", text, at)      a turn's prompt with no origin, as `claude -p --resume` writes it (the hand-off's headless turn)
    ("turn_end", at)          the session's turn ended (system/turn_duration)

The follower never writes and never interprets: the line passes the facts to the copy as updates (line.update_line)."""
from __future__ import annotations

import json
import pathlib


def _text(content):
    if isinstance(content, str):
        return content
    return "\n\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text").strip()


def _result_text(content):
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") if b.get("type") == "text" else f"[{b.get('type')}]"
                     for b in content or [] if isinstance(b, dict))


def facts(row):
    """One record line (parsed) -> list of facts."""
    t, at = row.get("type"), row.get("timestamp") or ""
    if t == "attachment":
        a = row.get("attachment") or {}
        if a.get("type") == "queued_command" and isinstance(a.get("prompt"), str):
            return [("read", a["prompt"], at)]
        return []
    if row.get("isSidechain"):
        return []
    if t == "user":
        origin = row.get("origin") or {}
        c = (row.get("message") or {}).get("content")
        if origin.get("kind") == "peer" and isinstance(c, str):
            return [("read", c, at)]
        if origin.get("kind") == "human":
            return [("typed", c if isinstance(c, str) else _text(c), at)]
        if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            refused = (row.get("permissionDecision") or {}).get("decision") in ("reject", "deny")
            out = []
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    if refused and b.get("is_error"):
                        out.append(("refused", b.get("tool_use_id") or "", _result_text(b.get("content")), at))
                    out.append(("result", b.get("tool_use_id") or "", _result_text(b.get("content")), at))
            return out
        if not row.get("isMeta") and not origin and isinstance(c, (str, list)):
            text = c if isinstance(c, str) else _text(c)
            return [("prompt", text, at)] if text.strip() else []
        return []
    if t == "assistant":
        out = []
        content = (row.get("message") or {}).get("content") or []
        said = _text(content)
        if said:
            out.append(("said", said, at))
        for b in content:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                out.append(("step", b.get("name") or "", b.get("input") or {}, at, b.get("id") or ""))
        return out
    if t == "system" and row.get("subtype") == "turn_duration":
        return [("turn_end", at)]
    return []


def _count_lines(path, upto):
    n, left = 0, upto
    with path.open("rb") as f:
        while left > 0:
            b = f.read(min(left, 1 << 20))
            if not b:
                break
            n, left = n + b.count(b"\n"), left - len(b)
    return n


class Follower:
    def __init__(self, path_fn, facts_fn=None):
        self.path_fn = path_fn          # () -> the record's path now (it can change when the session is resumed)
        self.facts_fn = facts_fn or facts   # the provider's record format (Claude Code by default; providers.codex.facts for Codex)
        self.path, self.ino, self.pos = None, None, 0
        self.absent = False             # the record did not exist when looked for: when it appears, all of it is new
        self.line = 0                   # lines of the record read so far (a result fact carries its line number)
        self.tool_names = {}            # tool_use id -> tool name (a result names its tool)

    def poll(self, from_start=False):
        """-> new facts since the last poll. The first look at an existing file starts at its end (old lines are history); a file
        that appears after the follower began (a new session writes its record only with its first message) is read whole."""
        path = self.path_fn()
        if path is None:
            self.absent = True
            return []
        path = pathlib.Path(path)
        try:
            st = path.stat()
        except OSError:
            self.absent = True
            return []
        if path != self.path or st.st_ino != self.ino or st.st_size < self.pos:
            fresh = from_start or self.absent or (self.path is not None and path != self.path) or st.st_size < self.pos
            self.path, self.ino = path, st.st_ino
            self.pos = 0 if fresh else st.st_size
            self.line = 0 if fresh else _count_lines(path, self.pos)
            self.absent = False
        if st.st_size <= self.pos:
            return []
        with path.open("rb") as f:
            f.seek(self.pos)
            chunk = f.read(st.st_size - self.pos)
        cut = chunk.rfind(b"\n")
        if cut < 0:
            return []
        self.pos += cut + 1
        out = []
        for raw in chunk[:cut].split(b"\n"):
            self.line += 1
            if not raw.strip() or raw.startswith(b'{"type":"api-request'):
                continue
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            for f in self.facts_fn(row):
                if f[0] == "step":
                    self.tool_names[f[4]] = f[1]
                    f = f + (self.line,)
                elif f[0] == "refused":
                    f = ("refused", self.tool_names.get(f[1], "a tool"), f[2], f[3], self.line)
                elif f[0] == "result":
                    f = ("result", self.tool_names.pop(f[1], "a tool"), f[2], f[3], self.line, f[1])
                out.append(f)
        return out


def presence_point(path, block=4 << 20, upto=None):
    """Where the caller was last present at the computer: the caller's last typed message in the record (origin kind "human") and the end of
    the turn that answered it (the next turn_duration). -> {"typed_at", "typed", "seen_at", "seen_said"} or None. Read from
    the end backwards: the record is hundreds of MB. upto (ISO time): as it was then (the replay)."""
    path = pathlib.Path(path)
    try:
        size = path.stat().st_size
    except OSError:
        return None
    after, end, tail = [], size, b""
    with path.open("rb") as f:
        while end > 0:
            start = max(0, end - block)
            f.seek(start)
            data = f.read(end - start) + tail
            lines = data.split(b"\n")
            tail, lines = (lines[0], lines[1:]) if start > 0 else (b"", lines)
            for raw in reversed(lines):
                if b'"human"' in raw:
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        row = None
                    if upto and isinstance(row, dict) and (row.get("timestamp") or "") > upto:
                        continue
                    if isinstance(row, dict) and (row.get("origin") or {}).get("kind") == "human" and row.get("type") == "user":
                        c = (row.get("message") or {}).get("content")
                        out = {"typed_at": row.get("timestamp") or "", "typed": c if isinstance(c, str) else _text(c),
                               "seen_at": None, "seen_said": ""}
                        said = ""
                        for r in reversed(after):           # (forward from the caller's message: the reply up to its turn end)
                            for fct in facts(r):
                                if fct[0] == "said":
                                    said = fct[1]
                                elif fct[0] == "turn_end":
                                    out["seen_at"], out["seen_said"] = fct[1], said
                                    return out
                        return out
                if b'"turn_duration"' in raw or b'"assistant"' in raw:
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and not row.get("isSidechain") and not (upto and (row.get("timestamp") or "") > upto):
                        after.append(row)
                        if len(after) > 4000:
                            after = after[-4000:]
            end = start
    return None
