"""A session's own transcript, read from its CLI's store, as events (oldest first). Read only. Every event is a dict
with `k` (its kind) and `at` (epoch seconds):

    the caller       text                       the caller's prompt: a real exchange starts
    said     text                       the session wrote text
    tool     id, name, what, cmd, path, kind   it called a tool; kind: what the call does (consequence())
    result   id, text, error            a tool's result came back (error: it failed)
    bg       task, status, summary, result     background work came back (Claude Code task notifications)
    notice   text                       a message from another session or a line marker, not the caller's
    end                                 a turn ended

    events(cli, path, since)        the events of a session file from `since` on (Claude Code, Codex)
    opencode_events(export)         the events of an OpenCode export
    Follower                        one file followed by byte offset: only what was appended is parsed
    turns(evs), is_exchange(t)      the events cut into turns; a turn of notices that said nothing is not an exchange
    running(evs, now)               one line on the running turn, or None
"""
from __future__ import annotations

import calendar
from datetime import datetime, timezone
import json
import os
import re
import time

from . import stores as S

CHUNK = 4 << 20             # a record is read backwards this much at a time ...
READ_CAP = 64 << 20         # ... at most this much in all
_PROBE = 64 << 10           # small read window for binary-searching byte offsets
AGY_GEN_MAX_S = 900.0       # max gap between Antigravity PLANNER_RESPONSE created_at and file mtime (flush time)
_TAG = {k: re.compile(rf"<{k}>(.*?)</{k}>", re.S) for k in ("task-id", "status", "summary", "result")}
EDIT_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path",
              "edit": "filePath", "write": "filePath", "patch": "filePath", "replace": "file_path",
              "replace_in_file": "file_path",
              "write_file": "file_path", "edit_file": "file_path", "write_to_file": "file_path",
              "replace_file_content": "file_path", "multi_replace_file_content": "file_path"}
AGENT_TOOLS = ("Agent", "Task", "spawn_agent", "task", "invoke_subagent")
_CMD_KINDS = [  # (kind, pattern over a shell command), the first that matches
    ("pr", re.compile(r"\bgh\s+pr\s+(create|merge|close|ready)\b")),
    ("commit", re.compile(r"\bgit\b[^|;&]*\bcommit\b")),
    ("push", re.compile(r"\bgit\b[^|;&]*\bpush\b")),
    ("merge", re.compile(r"\bgit\b[^|;&]*\bmerge\b")),
    ("deploy", re.compile(r"\b(deploy\w*|systemctl\s+(--user\s+)?(restart|start|stop|reload)|docker\s+compose\s+up|"
                          r"kubectl\s+(apply|rollout)|terraform\s+apply)\b")),
]
_FAILED = re.compile(r"(?i)^script failed|\b(exit(ed)? with code|exit code|exit status:?)\s*[1-9]\d*\b")
_JS_CMD = re.compile(r"cmd\s*:\s*(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`)", re.S)
_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.M)


def ts(text):
    """ISO time (…Z or without zone, read as UTC) -> epoch seconds, or None."""
    if not isinstance(text, str) or len(text) < 19:
        return None
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        try:
            base = calendar.timegm(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            return None
        frac = re.match(r"\.(\d+)", text[19:])
        return base + (float("0." + frac.group(1)) if frac else 0.0)


def since_arg(value, now=None):
    """'2h', '30m', '1d', or an ISO time -> epoch seconds, or None."""
    now = time.time() if now is None else now
    if value is None:
        return None
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([mhd])\s*", str(value))
    if m:
        return now - float(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
    return ts(str(value).strip())


def clip(text, n=240):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def iso(at):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def hm(at):
    return time.strftime("%H:%MZ", time.gmtime(at))


def age(s):
    s = max(0, int(s))
    return f"{max(1, s // 60)} min" if s < 3600 else f"{s // 3600} h {s % 3600 // 60} min"


def row_at(r):
    """A record row's time: Claude Code and Codex stamp `timestamp`, Antigravity's step log `created_at`."""
    return ts(r.get("timestamp") or r.get("created_at"))


def _probe_first_ts(fh, offset, limit):
    """Return the first timestamp found starting at or after `offset` (skipping a cut first line when offset > 0), or None."""
    win = _PROBE
    while offset < limit:
        fh.seek(offset)
        data = fh.read(min(win, limit - offset))
        if not data:
            return None
        lines = data.split(b"\n")
        if offset > 0 and len(lines) > 1:
            lines = lines[1:]
        if offset + len(data) < limit and lines:
            lines = lines[:-1]
        for raw in lines:
            if not raw.strip():
                continue
            try:
                r = json.loads(raw)
            except ValueError:
                continue
            if isinstance(r, dict):
                at = row_at(r)
                if at is not None:
                    return at
        if offset + len(data) >= limit or win >= CHUNK:
            return None
        win = min(win * 4, CHUNK)
    return None


def _is_agy_final_reply(row):
    """True when a parsed Antigravity step row is a completed turn-ending PLANNER_RESPONSE (no tool_calls)."""
    return (isinstance(row, dict)
            and row.get("type") == "PLANNER_RESPONSE"
            and row.get("status") in (None, "DONE")
            and not row.get("tool_calls")
            and bool((row.get("content") or "").strip()))


def _agy_apply_completion(rows, evs, file_mtime, max_gen_s=AGY_GEN_MAX_S):
    """Antigravity stamps PLANNER_RESPONSE `created_at` when generation STARTS, not when the finished reply is
    written to disk. When the last row of the step log is a completed final PLANNER_RESPONSE and `file_mtime` is
    plausibly after `created_at` (0 < delta <= max_gen_s), stamp that final `said` + `end` pair at `file_mtime` so
    long replies flushed after a call cutoff aren't back-dated behind the cutoff."""
    if not rows or not evs or file_mtime is None:
        return evs
    if not _is_agy_final_reply(rows[-1]):
        return evs
    if evs[-1].get("k") != "end":
        return evs
    end_at = evs[-1]["at"]
    if not (0.0 < file_mtime - end_at <= max_gen_s):
        return evs
    evs[-1]["at"] = file_mtime
    if len(evs) >= 2 and evs[-2].get("k") == "said" and evs[-2]["at"] == end_at:
        evs[-2]["at"] = file_mtime
    return evs


def rows_since(path, since, chunk=CHUNK, cap=READ_CAP):
    """The record's rows from `since` on (binary-searched within the last `cap` bytes, then read and parsed once),
    and the byte offset the read ended at (for a Follower)."""
    try:
        st = os.stat(path)
        size = st.st_size
        mtime = st.st_mtime
    except OSError:
        return [], 0
    if size == 0:
        return [], 0
    floor_pos = max(0, size - cap)
    start = floor_pos
    if size - floor_pos > chunk:
        try:
            with open(path, "rb") as fh:
                lo, hi = floor_pos, size
                while hi - lo > chunk:
                    mid = (lo + hi) // 2
                    t = _probe_first_ts(fh, mid, hi)
                    if t is None:
                        # No timestamped line in [mid, hi]: widen backward from lo
                        break
                    if t < since:
                        lo = mid
                    else:
                        hi = mid
                start = max(floor_pos, lo)
        except OSError:
            start = floor_pos
    rows = S._lines(path, start, size - start + 1)
    out = []
    last_i = len(rows) - 1
    for i, r in enumerate(rows):
        at = row_at(r)
        if (at if at is not None else since) >= since:
            out.append(r)
        elif (i == last_i and at is not None and _is_agy_final_reply(r)
              and mtime >= since and 0.0 < mtime - at <= AGY_GEN_MAX_S):
            out.append(r)
    return out, size


def consequence(name, cmd, path):
    """What a tool call does, for the digest: edit | pr | commit | push | merge | deploy | command | agent | None."""
    if path:
        return "edit"
    if name in AGENT_TOOLS:
        return "agent"
    if cmd:
        for kind, rx in _CMD_KINDS:
            if rx.search(cmd):
                return kind
        return "command"
    return None


def _tool(at, tid, name, inp):
    inp = inp if isinstance(inp, dict) else {}
    cmd = inp.get("command") if isinstance(inp.get("command"), str) else None
    if isinstance(inp.get("command"), list):
        cmd = " ".join(str(x) for x in inp["command"])
    path = inp.get(EDIT_TOOLS[name]) if name in EDIT_TOOLS else None
    what = ""
    for k in ("description", "task_name", "command", "file_path", "filePath", "pattern", "url", "prompt", "message"):
        if isinstance(inp.get(k), str) and inp[k].strip():
            what = clip(inp[k], 160)
            break
    ev = {"k": "tool", "at": at, "id": tid or "", "name": name or "tool", "what": what, "cmd": cmd, "path": path,
          "kind": consequence(name, cmd, path)}
    ask = asked(name, inp)
    if ask:
        ev["ask"] = ask
    return ev


def asked(name, inp):
    """A tool that waits on the person by its nature -> what it asks, in a line (AskUserQuestion: each question and its
    options; ExitPlanMode: the plan, cut), else None."""
    if name == "AskUserQuestion":
        qs = inp.get("questions") if isinstance(inp.get("questions"), list) else []
        parts = []
        for q in qs[:4]:
            if not isinstance(q, dict):
                continue
            opts = [o.get("label") if isinstance(o, dict) else str(o) for o in (q.get("options") or [])]
            parts.append(clip(q.get("question") or "", 200) + (f" (options: {', '.join(str(o) for o in opts if o)})"
                                                               if opts else ""))
        return "question: " + " · ".join(parts) if parts else "a question"
    if name == "ExitPlanMode":
        return "plan approval: " + clip(inp.get("plan") or "", 300)
    return None


def _bg(text, at):
    if not isinstance(text, str) or "<task-notification>" not in text:
        return None
    g = {k: (rx.search(text).group(1).strip() if rx.search(text) else "") for k, rx in _TAG.items()}
    return {"k": "bg", "at": at, "task": g["task-id"], "status": g["status"] or "done", "summary": g["summary"],
            "result": g["result"]}


def _result_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return json.dumps(content) if content is not None else ""


class _Claude:
    def __init__(self):
        self.last, self.seen = 0.0, set()

    def rows(self, rows):
        out = []
        for r in rows:
            at = ts(r.get("timestamp"))
            at = self.last = at if at is not None else self.last    # (a row with no time: the time before it)
            if r.get("isSidechain"):
                continue
            t = r.get("type")
            if t == "attachment":
                a = r.get("attachment") or {}
                if a.get("type") == "queued_command":
                    e = _bg(a.get("prompt"), at)
                    out += self._bg(e) if e else [{"k": "notice", "at": at, "text": clip(a.get("prompt"), 200)}]
            elif t == "user":
                origin = (r.get("origin") or {}).get("kind")
                content = (r.get("message") or {}).get("content")
                if origin == "task-notification":
                    e = _bg(_result_text(content), at)
                    out += self._bg(e) if e else []
                elif origin in ("peer", "auto-continuation"):
                    out.append({"k": "notice", "at": at, "text": clip(_result_text(content), 200)})
                elif isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                    for b in content:
                        if isinstance(b, dict) and b.get("type") == "tool_result":
                            out.append({"k": "result", "at": at, "id": b.get("tool_use_id") or "",
                                        "text": _result_text(b.get("content")), "error": bool(b.get("is_error"))})
                else:
                    text = S._claude_prompt(r)
                    if text:
                        out.append({"k": "user", "at": at, "text": text})
            elif t == "assistant":
                for b in (r.get("message") or {}).get("content") or []:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text" and b.get("text", "").strip():
                        out.append({"k": "said", "at": at, "text": b["text"].strip()})
                    elif b.get("type") == "tool_use":
                        out.append(_tool(at, b.get("id"), b.get("name"), b.get("input")))
                if (r.get("message") or {}).get("stop_reason") in ("end_turn", "stop_sequence"):
                    out.append({"k": "end", "at": at})      # (headless sessions write no turn_duration: the reply's end)
            elif t == "system" and r.get("subtype") == "turn_duration":
                out.append({"k": "end", "at": at})
        return out

    def _bg(self, e):
        key = (e["task"], e["status"], e["summary"])     # (Claude Code records one as a queued command and as a turn)
        if e["task"] and key in self.seen:
            return []
        self.seen.add(key)
        return [e]


class _Codex:
    def __init__(self):
        self.last = 0.0

    def rows(self, rows):
        out = []
        for r in rows:
            at = ts(r.get("timestamp"))
            at = self.last = at if at is not None else self.last
            p, t = r.get("payload") or {}, r.get("type")
            kind = p.get("type")
            if t == "response_item" and kind == "message":
                text = S._codex_text(p.get("content")).strip()
                if p.get("role") == "assistant" and text:
                    out.append({"k": "said", "at": at, "text": text})
                elif p.get("role") == "user" and text:
                    if text.startswith(S.OWN_MARKS):
                        out.append({"k": "notice", "at": at, "text": clip(text, 200)})
                    elif not text.startswith(("<", "# AGENTS.md")):
                        out.append({"k": "user", "at": at, "text": text})
            elif t == "response_item" and kind in ("function_call", "custom_tool_call", "local_shell_call"):
                out.append(self._call(at, p))
            elif t == "response_item" and kind in ("function_call_output", "custom_tool_call_output"):
                text = _result_text(p.get("output"))
                out.append({"k": "result", "at": at, "id": p.get("call_id") or "", "text": text,
                            "error": bool(_FAILED.search(text[:4000]))})
            elif t == "event_msg" and p.get("type") in ("task_complete", "turn_aborted"):
                out.append({"k": "end", "at": at})
        return out

    def _call(self, at, p):
        name, raw = p.get("name") or p.get("type"), p.get("arguments") or p.get("input") or p.get("action") or ""
        args = raw
        if isinstance(raw, str):
            try:
                args = json.loads(raw)
            except ValueError:
                args = None
        if isinstance(args, dict):
            if isinstance(args.get("cmd"), str):
                args = dict(args, command=args["cmd"])
            e = _tool(at, p.get("call_id"), name, args)
        else:
            e = _tool(at, p.get("call_id"), name, {})
            text = raw if isinstance(raw, str) else ""
            m = _JS_CMD.search(text)            # (Codex's exec tool: a script calling exec_command({cmd: "…"}))
            if m:
                try:
                    cmd = json.loads(m.group(1)) if m.group(1)[0] == '"' else m.group(1)[1:-1]
                except ValueError:
                    cmd = m.group(1)[1:-1]
                e.update(cmd=cmd, what=clip(cmd, 160), kind=consequence(name, cmd, None))
            files = _PATCH_FILE.findall(text)
            if files:
                e.update(path=files[0].strip(), what=", ".join(f.strip() for f in files)[:160], kind="edit")
        return e


_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:file://|https?://)[^)]+\)")
_MD_DECOR = re.compile(r"(?m)^#{1,6}\s+|\*\*|__")
_ITEM_LINE = re.compile(r"^(?:#{1,6}\s+|\d+[.)]\s+|[-*•]\s+)(.+)$")


def clean_summary(text, n=1600):
    """Strip verbose markdown links (file:///..., https://...) and formatting noise so finished-work summaries retain
    every substantive finding/fix within the character budget. For long multi-item reports (> n chars), preserves the
    opening, EVERY section/bullet item's lead point, and the closing status instead of cutting off after item #1."""
    raw = _MD_LINK.sub(r"\1", text or "").strip()
    flat = " ".join(_MD_DECOR.sub("", raw).split())
    if len(flat) <= n:
        return flat
    raw_lines = [ln.rstrip() for ln in raw.splitlines() if ln.strip()]
    # Collect opening paragraph and top-level structured items (headings / numbered / non-indented bullets)
    opening = []
    items = []
    sub_bullets = []
    for ln in raw_lines:
        stripped = ln.strip()
        indented = len(ln) - len(ln.lstrip(" \t")) >= 2
        if _ITEM_LINE.match(stripped):
            clean_ln = " ".join(_MD_DECOR.sub("", stripped).split())
            if indented:
                sub_bullets.append(clean_ln)
            else:
                items.append(clean_ln)
        elif not items and not sub_bullets:
            opening.append(" ".join(_MD_DECOR.sub("", stripped).split()))
    picked = items if len(items) >= 2 else (items + sub_bullets)
    if len(picked) >= 2:
        # Allocate budget across opening + every structured item + closing line so nothing is dropped
        head = clip(" ".join(opening), min(280, n // 4)) if opening else ""
        last_raw = raw_lines[-1].strip()
        tail = " ".join(_MD_DECOR.sub("", last_raw).split())
        has_tail = bool(tail and not _ITEM_LINE.match(last_raw))
        tail_s = clip(tail, min(220, n // 5)) if has_tail else ""
        rem = max(200, n - len(head) - len(tail_s) - 16)
        per = max(70, rem // len(picked))
        body = " | ".join(clip(it, per) for it in picked)
        parts = [p for p in (head, body, tail_s) if p]
        joined = " — ".join(parts)
        return (joined[:n - 1].rstrip() + "…") if len(joined) > n else joined + "…"
    # Unstructured long prose: keep both opening (65%) and conclusion (35%)
    lead = int(n * 0.65)
    end = max(80, n - lead - 5)
    return flat[:lead].rstrip() + " … " + flat[-end:].lstrip() + "…"


_AGY_REQUEST = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
# Antigravity's tool arguments -> the names _tool() reads (what the call is about)
_AGY_ARGS = {"CommandLine": "command", "Path": "file_path", "Prompt": "prompt", "Message": "message", "Action": "description"}
_AGY_EXIT_CODE = re.compile(r"^Command exited with code\s+(\d+)\.?$", re.I)
_AGY_HEADER_ERR = re.compile(
    r"^(?:Encountered error in (?:step|tool) execution:|Error invalid tool call:|Script failed\b|"
    r"Command failed to run:|Failed to run:)",
    re.I,
)


def _agy_failed(status, text):
    """True only when Antigravity's step status or structured tool header reports an error — never from
    arbitrary command stdout, read_file contents, or MCP response bodies that happen to mention 'exit code 1'."""
    if status not in (None, "DONE", "RUNNING"):
        return True
    if status == "RUNNING":
        return False
    lines = (text or "")[:1200].splitlines()
    saw_trunc = False
    for raw in lines:
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith(("Created At:", "Completed At:")):
            continue
        if ln.startswith("The tool's output was truncated"):
            saw_trunc = True
            continue
        if saw_trunc:
            if ln.lower().startswith("here is a preview"):
                saw_trunc = False
            continue
        # First structured status line after metadata (and optional truncation notice):
        m = _AGY_EXIT_CODE.match(ln)
        if m:
            return int(m.group(1)) != 0
        if _AGY_HEADER_ERR.match(ln):
            return True
        return False
    return False


class _Agy:
    """Antigravity's step log (brain/<id>/.system_generated/logs/transcript_full.jsonl): one step per line with
    step_index, source (USER_EXPLICIT | MODEL | SYSTEM), type, status, created_at. USER_INPUT is the caller's prompt
    (inside <USER_REQUEST>); PLANNER_RESPONSE is the model's text and/or tool_calls [{name, args}]; each GENERIC step
    that follows is one tool's result, in call order. A response with text and no tool call ends the turn."""

    def __init__(self):
        self.last, self.pending, self._by_step = 0.0, [], {}

    def rows(self, rows):
        out = []
        for r in rows:
            at = row_at(r)
            at = self.last = at if at is not None else self.last
            kind, src, text = r.get("type"), r.get("source"), (r.get("content") or "").strip()
            if kind == "USER_INPUT":
                # New user turn invalidates any unreturned tool calls from an earlier crashed/truncated turn.
                self.pending.clear()
                self._by_step.clear()
                m = _AGY_REQUEST.search(text)
                said = (m.group(1) if m else text).strip()
                if said:
                    out.append({"k": "user", "at": at, "text": said})
            elif kind == "PLANNER_RESPONSE":
                calls = r.get("tool_calls") if isinstance(r.get("tool_calls"), list) else []
                self.pending.clear()
                self._by_step.clear()
                if text:
                    out.append({"k": "said", "at": at, "text": text})
                si = r.get("step_index")
                has_si = isinstance(si, int) and not isinstance(si, bool)
                for n, c in enumerate(calls):
                    c = c if isinstance(c, dict) else {}
                    args = c.get("args") if isinstance(c.get("args"), dict) else {}
                    inp = {_AGY_ARGS[k]: v for k, v in args.items() if k in _AGY_ARGS and isinstance(v, str)}
                    tid = f"{si}.{n}"
                    self.pending.append(tid)
                    if has_si:
                        self._by_step[si + 1 + n] = tid
                    out.append(_tool(at, tid, c.get("name"), inp))
                if text and not calls:
                    out.append({"k": "end", "at": at})
            elif kind == "GENERIC" and src == "MODEL" and (self.pending or self._by_step):
                # Prefer exact step_index matching (PLANNER_RESPONSE at si -> tool n result at si + 1 + n) so a
                # missing/dropped step (e.g. ENOSPC) never shifts all subsequent tool results off by one.
                gi = r.get("step_index")
                has_gi = isinstance(gi, int) and not isinstance(gi, bool)
                tid = None
                if has_gi and gi in self._by_step:
                    tid = self._by_step.pop(gi)
                    if tid in self.pending:
                        self.pending.remove(tid)
                elif self.pending and not self._by_step:
                    tid = self.pending.pop(0)
                elif self.pending:
                    # Fallback when step_index doesn't follow si+1+n (e.g. interleaved system step): pop oldest
                    tid = self.pending.pop(0)
                    for k_si, v_tid in list(self._by_step.items()):
                        if v_tid == tid:
                            del self._by_step[k_si]
                if tid is None:
                    continue
                # status == "RUNNING" is a backgrounded tool task (not a failure)
                st = r.get("status")
                out.append({"k": "result", "at": at, "id": tid, "text": text,
                            "error": _agy_failed(st, text)})
        return out


def gemini_events(path, since=0.0):
    """A Gemini CLI session JSON file -> events."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    out, last = [], ts(data.get("startTime")) or 0.0
    for m in data.get("messages") or []:
        if not isinstance(m, dict):
            continue
        at = ts(m.get("timestamp"))
        at = last = at if at is not None else last
        if at < since:
            continue
        t = m.get("type")
        if t == "user":
            c = m.get("content")
            text = c if isinstance(c, str) else "\n".join(b.get("text", "") for b in (c or []) if isinstance(b, dict))
            if text.strip():
                out.append({"k": "user", "at": at, "text": text.strip()})
        elif t == "gemini":
            for tc in m.get("toolCalls") or []:
                if not isinstance(tc, dict):
                    continue
                tid = str(tc.get("id") or "")
                out.append(_tool(at, tid, tc.get("name"), tc.get("args") or {}))
                if tc.get("result") is not None or tc.get("status") in ("success", "error"):
                    out.append({"k": "result", "at": at, "id": tid, "text": _result_text(tc.get("result")),
                                "error": tc.get("status") == "error"})
            c = m.get("content")
            text = c if isinstance(c, str) else "\n".join(b.get("text", "") for b in (c or []) if isinstance(b, dict))
            if text.strip():
                out.append({"k": "said", "at": at, "text": text.strip()})
            out.append({"k": "end", "at": at})
    return out


def _parser(cli):
    return _Claude() if cli == "claude" else _Codex() if cli == "codex" else _Agy() if cli == "agy" else None


def events(cli, path, since):
    if cli == "gemini":
        return gemini_events(path, since)
    rows, _ = rows_since(path, since)
    p = _parser(cli)
    evs = p.rows(rows) if p else []
    if cli == "agy" and rows and evs:
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = None
        _agy_apply_completion(rows, evs, mtime)
    return evs


def opencode_events(export):
    """An OpenCode export (opencode export <id>) -> events."""
    out = []
    for m in (export or {}).get("messages") or []:
        i, parts = m.get("info") or {}, m.get("parts") or []
        tm = i.get("time") or {}
        at = (tm.get("created") or 0) / 1000.0
        text = "\n".join(p.get("text", "") for p in parts if p.get("type") == "text" and not p.get("synthetic")).strip()
        if i.get("role") == "user":
            if text:
                out.append({"k": "user", "at": at, "text": text})
            continue
        for p in parts:
            if p.get("type") == "tool":
                st = p.get("state") or {}
                inp = st.get("input") or {}
                e = _tool(at, p.get("callID") or p.get("id"), p.get("tool"), inp)
                out.append(e)
                if st.get("status") in ("completed", "error"):
                    out.append({"k": "result", "at": at, "id": e["id"], "text": _result_text(st.get("output") or st.get("error")),
                                "error": st.get("status") == "error"})
        if text:
            out.append({"k": "said", "at": at, "text": text})
        if tm.get("completed"):
            out.append({"k": "end", "at": tm["completed"] / 1000.0})
    return out


class Follower:
    """One session file followed by byte offset: the first look reads back to `since`, every later one parses only
    what was appended. Events older than `keep_since` (moved on by the caller) are dropped."""

    def __init__(self, cli, path, since):
        self.cli, self.path = cli, str(path)
        self._floor = since
        self._sig = None
        self.parser = _parser(cli) or _Codex()
        if cli == "gemini":
            self.events = gemini_events(path, since)
            self.offset = 0
            try:
                st = os.stat(path)
                self.inode, self._sig = st.st_ino, (st.st_size, st.st_mtime_ns)
            except OSError:
                self.inode = None
            return
        rows, self.offset = rows_since(path, since)
        self.events = self.parser.rows(rows)
        try:
            st = os.stat(path)
            self.inode = st.st_ino
            if cli == "agy" and rows and self.events:
                _agy_apply_completion(rows, self.events, st.st_mtime)
        except OSError:
            self.inode = None

    def poll(self):
        """-> the events appended since the last look (also kept in self.events)."""
        try:
            st = os.stat(self.path)
        except OSError:
            return []
        if self.cli == "gemini":
            sig = (st.st_size, st.st_mtime_ns)
            if sig == self._sig:
                return []
            self._sig = sig
            evs = gemini_events(self.path, self._floor)
            new = evs[len(self.events):] if len(evs) >= len(self.events) else evs
            self.events = evs
            return new
        if st.st_ino != self.inode or st.st_size < self.offset:     # (replaced or cut: re-read bounded by floor/cap)
            self.inode = st.st_ino
            self.parser = _parser(self.cli) or _Codex()
            rows, self.offset = rows_since(self.path, self._floor)
            self.events = self.parser.rows(rows)
            if self.cli == "agy" and rows and self.events:
                _agy_apply_completion(rows, self.events, st.st_mtime)
            return list(self.events)
        if st.st_size <= self.offset:
            return []
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            data = f.read(st.st_size - self.offset)
        cut = data.rfind(b"\n")
        if cut < 0:
            return []
        at_eof = (cut + 1 == len(data))
        self.offset += cut + 1
        rows = []
        for raw in data[:cut].split(b"\n"):
            if not raw.strip() or raw.startswith(b'{"type":"api-request'):
                continue
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        new = self.parser.rows(rows)
        if self.cli == "agy" and at_eof and rows and new:
            _agy_apply_completion(rows, new, st.st_mtime)
        self.events += new
        return new

    def trim(self, keep_since):
        self._floor = keep_since
        self.events = [e for e in self.events if e["at"] >= keep_since]


# --------------------------------------------------------------------------------------------------- turns
def turns(evs):
    """-> [turn]: the caller, said [text], tools [tool event], results {id: result event}, bg [event], notices n, ended, at, last."""
    out, cur = [], None
    for e in evs:
        k = e["k"]
        if k == "user" or cur is None or (cur["ended"] and k != "end"):
            cur = {"user": e["text"] if k == "user" else "", "said": [], "tools": [], "results": {}, "bg": [], "notices": 0,
                   "ended": False, "at": e["at"], "last": e["at"]}
            out.append(cur)
            if k == "user":
                continue
        cur["last"] = e["at"]
        if k == "said":
            cur["said"].append(e["text"])
        elif k == "tool":
            cur["tools"].append(e)
        elif k == "result":
            cur["results"][e["id"]] = e
        elif k == "bg":
            cur["bg"].append(e)
        elif k == "notice":
            cur["notices"] += 1
        elif k == "end":
            cur["ended"] = True
    return out


def is_exchange(t):
    """The caller's prompt, the session did something (wrote, called a tool), or background work came back: not a turn of
    notices only (markers, messages from other sessions)."""
    return bool(t["user"] or t["said"] or t["tools"] or t["bg"])


RUNNING_FRESH_S = 900.0     # a turn quiet this long without an end is no longer running (limits.stall_s)


def running(evs, now=None, fresh_s=None):
    """One line on the running turn (its last tool or words, and since when), or None when its last turn ended or the
    record has been quiet longer than `fresh_s` (a process that died mid-turn writes no end)."""
    fresh_s = RUNNING_FRESH_S if fresh_s is None else fresh_s
    now = time.time() if now is None else now
    ts_ = turns(evs)
    if not ts_ or ts_[-1]["ended"] or now - ts_[-1]["last"] > fresh_s:
        return None
    t = ts_[-1]
    doing = None
    if t["tools"]:
        last = t["tools"][-1]
        doing = f"{'ran' if last['id'] in t['results'] else 'running'} {last['name']}" + \
            (f" ({last['what']})" if last["what"] else "")
    elif t["said"]:
        doing = f"last wrote «{clip(t['said'][-1], 120)}»"
    return f"running for {age(now - t['at'])}: " + (doing or "thinking") + \
        (f"; asked «{clip(t['user'], 100)}»" if t["user"] else "")
