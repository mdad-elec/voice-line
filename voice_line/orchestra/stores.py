"""The CLIs' own session stores, read only, and the writers holding a session.

    store.list()        -> [Session]   every session the CLI keeps, newest first (cheap fields only; files read again only
                                      when they changed)
    store.read(id, n)   -> dict        one session: its last n turns, model, effort, permission mode, folder, state
    store.writers(own)  -> {id: Writer} sessions held by a live process that is not one of `own` (the line's own runs)

Nothing here writes to a store, and nothing reads a credential: Claude Code's registry is read only from its `*.json` files
(never the `.key` files beside them), Codex only from `sessions/` and `session_index.jsonl`, OpenCode and Antigravity only
through their own list/export commands."""
from __future__ import annotations

import dataclasses as dc
import json
import os
import pathlib
import re
import subprocess
import threading
import time

from .. import door as doors
from .. import system

HOME = pathlib.Path.home()
TAIL = 2 << 20              # a session file is read at most this much from its end
HEAD = 64 << 10             # ... and this much from its start (its folder and first prompt)
FRESH_S = 120.0             # a session whose turn has not ended and whose file was written this lately seems busy
TEXT_CUT = 600
OWN_MARKS = ("(call note", "[my phone call", "(phone rule", "[voice line")     # the voice line's own talker sessions: left out


@dc.dataclass
class Writer:
    pid: int | None
    kind: str               # "terminal" | "background" | "headless" | "app" | "unknown"
    status: str = ""        # the CLI's own word for it when it has one (busy, idle, waiting, ...)
    how: str = ""           # how it was detected
    permission: str = ""    # process permission mode when known from argv/settings (e.g. bypass, auto)
    approval: str = ""      # approval policy when known (e.g. Codex: never, on-request, auto_review)


@dc.dataclass
class Session:
    cli: str
    id: str
    title: str = ""
    first: str = ""
    folder: str = ""
    last: float = 0.0       # last activity, epoch seconds
    ended: bool | None = None   # its last turn ended (None: unknown)
    model: str = ""
    effort: str = ""
    permission: str = ""
    path: str = ""
    sub: bool = False       # a subagent's session (part of another session's work): never listed
    approval: str = ""      # approval policy when distinct from sandbox/permission (Codex approval_policy)

    def name(self):
        return self.title or self.first or "(untitled)"


def _clip(text, n=TEXT_CUT, tail=False):
    text = " ".join((text or "").split())
    if len(text) <= n:
        return text
    return ("… " + text[-n:]) if tail else (text[:n] + " …")


def _lines(path, start, size):
    """Complete lines of a byte range (the first, possibly cut, line is dropped when the range does not start at 0)."""
    try:
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read(size)
    except OSError:
        return []
    rows = data.split(b"\n")
    if start > 0:
        rows = rows[1:]
    if len(data) == size:
        rows = rows[:-1]            # (a cut last line)
    out = []
    for raw in rows:
        if not raw.strip() or raw.startswith(b'{"type":"api-request'):
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def head_rows(path, size=HEAD, line_max=4 << 20):
    """The rows of the file's first `size` bytes, whole lines (a first line longer than `size`, as Codex's session_meta
    with its instructions, is still read, up to `line_max`)."""
    out, used = [], 0
    try:
        with open(path, "rb") as f:
            while used < size:
                raw = f.readline(line_max)
                if not raw:
                    break
                used += len(raw)
                if not raw.endswith(b"\n") or not raw.strip():
                    continue
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    out.append(row)
    except OSError:
        pass
    return out


def tail_rows(path, size=TAIL):
    try:
        n = os.path.getsize(path)
    except OSError:
        return []
    start = max(0, n - size)
    return _lines(path, start, n - start + 1)


def _scan_backwards_rows(path, needles, end_offset, chunk=1 << 20):
    """Yield parsed JSON dict rows from `path` scanning backwards from `end_offset` down to 0, skipping chunks that
    contain none of the byte substrings in `needles` (fast path across multi-MB tool-output spans)."""
    if end_offset <= 0 or not needles:
        return
    try:
        size = os.path.getsize(path)
    except OSError:
        return
    pos = min(size, end_offset)
    carry = b""
    try:
        with open(path, "rb") as f:
            while pos > 0:
                start = max(0, pos - chunk)
                f.seek(start)
                data = f.read(pos - start)
                pos = start
                block = data + carry
                if pos > 0:
                    nl = block.find(b"\n")
                    if nl < 0:
                        carry = block
                        continue
                    carry, block = block[:nl], block[nl + 1:]
                else:
                    carry = b""
                if not any(n in block for n in needles):
                    continue
                for raw in reversed(block.split(b"\n")):
                    if not raw.strip() or not any(n in raw for n in needles):
                        continue
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        yield row
    except OSError:
        return


_CLAUDE_HOLD = re.compile(r"(?:^|/|\s)claude(?:\s.*?)?\s(?:--resume[= ]|-r\s+|--session-id[= ])"
                         r"([\"']?)([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")


AGY_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _processes():
    """-> [(pid, command line)] of the live processes (system.py: /proc on Linux, ps on macOS)."""
    return system.HERE.processes()


class _Cache:
    """Per file: what was parsed from it, kept while its size and mtime are unchanged."""

    def __init__(self):
        self.d = {}
        self._mu = threading.Lock()

    def get(self, path, st, make):
        key = str(path)
        sig = (st.st_size, st.st_mtime_ns)
        with self._mu:
            hit = self.d.get(key)
            if hit and hit[0] == sig:
                return hit[1]
        val = make()
        with self._mu:
            self.d[key] = (sig, val)
        return val


# --------------------------------------------------------------------------------------------------- Claude Code
_SKIP_PROMPT = ("<command-", "<local-command", "Caveat:", "[Request interrupted", "<system-reminder", "<bash-")


def _claude_text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list) or any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return ""
    return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")


def _claude_prompt(row):
    """The caller's typed prompt in a Claude Code row, or ""."""
    if row.get("type") != "user" or row.get("isMeta") or row.get("isSidechain"):
        return ""
    if (row.get("origin") or {}).get("kind") not in (None, "human"):
        return ""
    text = _claude_text((row.get("message") or {}).get("content")).strip()
    return "" if not text or text.startswith(_SKIP_PROMPT) else text


class ClaudeStore:
    cli = "claude"

    def __init__(self, home=HOME):
        self.projects = pathlib.Path(home) / ".claude/projects"
        self.registry = pathlib.Path(home) / ".claude/sessions"
        self.cache = _Cache()
        self._path_by_id = {}
        self._head_cache = {}
        self._mu = threading.Lock()

    def available(self):
        return self.projects.is_dir()

    def paths(self):
        out = {}
        try:
            for proj in os.scandir(self.projects):
                if not proj.is_dir():
                    continue
                for f in os.scandir(proj.path):
                    if f.name.endswith(".jsonl") and f.is_file():
                        sid = f.name[:-6]
                        st = f.stat()
                        if sid not in out or st.st_mtime > out[sid][1].st_mtime:
                            out[sid] = (f.path, st)
        except OSError:
            pass
        with self._mu:
            self._path_by_id = {sid: p for sid, (p, _st) in out.items()}
        return out

    def _head_info(self, path, st=None):
        """Immutable head metadata (folder, first prompt) cached by (path, inode)."""
        try:
            ino = st.st_ino if st is not None else os.stat(path).st_ino
        except OSError:
            ino = None
        key = (str(path), ino)
        with self._mu:
            hit = self._head_cache.get(key)
        if hit is not None:
            return hit
        folder, first = "", ""
        for row in head_rows(path):
            if not folder and row.get("cwd"):
                folder = row["cwd"]
            if not first:
                first = _claude_prompt(row)
            if folder and first:
                break
        res = (folder, first)
        if ino is not None and (folder or first):
            with self._mu:
                self._head_cache[key] = res
        return res

    def _meta(self, sid, path, st=None):
        s = Session("claude", sid, path=path)
        s.folder, s.first = self._head_info(path, st)
        titles = {}
        for row in tail_rows(path, 512 << 10):
            t = row.get("type")
            if t == "custom-title" and row.get("customTitle"):
                titles["custom"] = row["customTitle"]
            elif t == "ai-title" and row.get("aiTitle"):
                titles["ai"] = row["aiTitle"]
            elif t == "summary" and row.get("summary"):
                titles["summary"] = row["summary"]
            elif t == "permission-mode" and row.get("permissionMode"):
                s.permission = row["permissionMode"]
            if isinstance(row.get("effort"), str) and row.get("effort"):
                s.effort = row["effort"]
            if t == "assistant" and not row.get("isSidechain"):
                m = (row.get("message") or {}).get("model")
                if m and not m.startswith("<"):
                    s.model = m
                s.ended = (row.get("message") or {}).get("stop_reason") in ("end_turn", "stop_sequence")
            elif t == "system" and row.get("subtype") == "turn_duration":
                s.ended = True
            elif t == "user" and not row.get("isSidechain") and not row.get("isMeta"):
                s.ended = False
            if not s.folder and row.get("cwd"):
                s.folder = row["cwd"]
        if not s.permission:
            try:
                fsize = st.st_size if st is not None else os.path.getsize(path)
            except OSError:
                fsize = 0
            if fsize > (512 << 10):
                for row in _scan_backwards_rows(path, (b'"permission-mode"',), fsize - (512 << 10) + 65536):
                    if row.get("type") == "permission-mode" and row.get("permissionMode"):
                        s.permission = row["permissionMode"]
                        break
        s.title = titles.get("custom") or titles.get("ai") or titles.get("summary") or ""
        return s

    def list(self, limit=None):
        """Newest first; the files of the newest `limit` are read (the rest come with id and time only)."""
        out = []
        items = sorted(self.paths().items(), key=lambda kv: kv[1][1].st_mtime, reverse=True)
        for n, (sid, (path, st)) in enumerate(items):
            if limit is not None and n >= limit:
                s = Session("claude", sid, path=path)
            else:
                s = self.cache.get(path, st, lambda p=path, st_=st, sid_=sid: self._meta(sid_, p, st_))
            s.last = st.st_mtime
            if not s.first.startswith(OWN_MARKS) and not s.sub:
                out.append(s)
        return out

    def find(self, sid):
        with self._mu:
            cached_path = self._path_by_id.get(sid)
        hit = None
        if cached_path:
            try:
                hit = (cached_path, os.stat(cached_path))
            except OSError:
                hit = None
        if hit is None:
            hit = self.paths().get(sid)
        if not hit:
            return None
        s = self.cache.get(hit[0], hit[1], lambda: self._meta(sid, hit[0], hit[1]))
        s.last = hit[1].st_mtime
        return s

    def read(self, sid, turns=6):
        s = self.find(sid)
        if s is None:
            return None
        out, cur = [], None
        for row in tail_rows(s.path):
            if row.get("isSidechain"):
                continue
            prompt = _claude_prompt(row)
            if prompt:
                cur = {"user": prompt, "said": [], "tools": 0}
                out.append(cur)
                continue
            if row.get("type") == "assistant":
                if cur is None:
                    cur = {"user": "", "said": [], "tools": 0}
                    out.append(cur)
                blocks = (row.get("message") or {}).get("content") or []
                for b in blocks if isinstance(blocks, list) else []:
                    if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip():
                        cur["said"].append(b["text"].strip())
                    elif isinstance(b, dict) and b.get("type") == "tool_use":
                        cur["tools"] += 1
        return _read_view(s, out[-turns:])

    def writers(self, own=()):
        """Registry files naming a live pid whose process start matches (the door's rule, door.ClaudeCodeDoor)."""
        out = {}
        try:
            files = list(self.registry.glob("*.json"))
        except OSError:
            return out
        for f in files:
            try:
                d = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            pid, sid = d.get("pid"), d.get("sessionId")
            if not isinstance(pid, int) or not sid or pid in own:
                continue
            if doors._proc_start(pid) != str(d.get(system.HERE.start_field)):
                continue
            kind = d.get("kind") if d.get("kind") in ("interactive", "background") else "unknown"
            out[sid] = Writer(pid, "terminal" if kind == "interactive" else kind, str(d.get("status") or ""), "registry")
        # (2026-12-11: an interactive `claude --resume <id>` in a Terminal window wrote no registry file, so the session looked
        # free and the line ran it headless beside the window: two writers. A process naming the session on its command line
        # holds it too; a print-mode one is background work, an interactive one a terminal.)
        try:
            procs = _processes()
        except Exception:  # noqa: BLE001
            procs = []
        for pid, cmd in procs:
            if pid in own or pid == os.getpid() or "--fork-session" in cmd:
                continue
            m = _CLAUDE_HOLD.search(cmd)
            if not m or m.group(2) in out:
                continue
            bg = " -p " in f" {cmd} " or "--print" in cmd
            out[m.group(2)] = Writer(pid, "background" if bg else "terminal", "", "command line")
        return out


# --------------------------------------------------------------------------------------------------- Codex
_ROLLOUT = re.compile(r"rollout-.*-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$")
_CODEX_PROFILE_MAP = {
    ":danger-full-access": "danger-full-access",
    ":workspace": "workspace-write",
    ":read-only": "read-only",
}
_CODEX_TOML_KV = re.compile(r'^\s*(approval_policy|sandbox_mode)\s*=\s*"([^"]+)"')
_CODEX_EXEC_CMD = re.compile(r"(?:^|/|\s)codex(?:\s+[^|;&]*?)?\s+exec(?:\s|$)")
_CODEX_SANDBOX_FLAG = re.compile(
    r"(?:^|\s)(?:-s|--sandbox)(?:=|\s+)([A-Za-z0-9_-]+)|-c\s+['\"]?sandbox_mode\s*=\s*['\"]?([A-Za-z0-9_-]+)"
)
_CODEX_APPROVAL_FLAG = re.compile(
    r"(?:^|\s)(?:-a|--ask-for-approval)(?:=|\s+)([A-Za-z0-9_-]+)|-c\s+['\"]?approval_policy\s*=\s*['\"]?([A-Za-z0-9_-]+)"
)
_CODEX_META_NEEDLES = (
    b'"turn_context"',
    b'"thread_settings_applied"',
    b'"configuration_update"',
    b'"task_started"',
    b'"task_complete"',
    b'"turn_aborted"',
)


def _codex_policy_from_dict(p):
    """Extract (permission, approval) from a Codex turn_context payload or thread_settings dict."""
    if not isinstance(p, dict):
        return "", ""
    perm = ""
    sb = p.get("sandbox_policy")
    if isinstance(sb, dict) and isinstance(sb.get("type"), str) and sb["type"].strip():
        perm = sb["type"].strip()
    if not perm or perm == "disabled":
        prof_id = (p.get("active_permission_profile") or {}).get("id")
        if isinstance(prof_id, str) and prof_id in _CODEX_PROFILE_MAP:
            perm = _CODEX_PROFILE_MAP[prof_id]
        elif (p.get("permission_profile") or {}).get("type") == "disabled" or perm == "disabled":
            perm = "danger-full-access"
    approval = ""
    ap = p.get("approval_policy")
    if isinstance(ap, str) and ap.strip():
        approval = ap.strip()
    rev = p.get("approvals_reviewer")
    if approval != "never" and isinstance(rev, str) and rev.strip() in ("auto_review", "guardian_subagent"):
        approval = "auto_review"
    return perm, approval


def _codex_writer_kind(cmd):
    s = f" {cmd or ''} "
    if " app-server" in s or " exec-server" in s or "/ChatGPT.app/" in s or "/Codex.app/" in s or "/CodexCLI.app/" in s:
        return "app"
    if _CODEX_EXEC_CMD.search(cmd or ""):
        return "background"
    return "terminal"


def _codex_cmd_policy(cmd, kind=""):
    s = f" {cmd or ''} "
    perm, approval = "", ""
    if " --dangerously-bypass-approvals-and-sandbox " in s or " --yolo " in s:
        perm, approval = "danger-full-access", "never"
    else:
        ms = _CODEX_SANDBOX_FLAG.search(s)
        if ms:
            perm = (ms.group(1) or ms.group(2) or "").strip()
        ma = _CODEX_APPROVAL_FLAG.search(s)
        if ma:
            approval = (ma.group(1) or ma.group(2) or "").strip()
        if not approval and " --approve-for-me " in s:
            approval = "auto_review"
    if kind == "background" and not approval:
        approval = "never"
    return perm, approval


def _codex_text(content):
    return "\n".join(c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") in ("output_text", "input_text"))


def _codex_prompt(row):
    p = row.get("payload") or {}
    if row.get("type") != "response_item" or p.get("type") != "message" or p.get("role") != "user":
        return ""
    text = _codex_text(p.get("content")).strip()
    return "" if not text or text.startswith(("<", "# AGENTS.md")) else text


class CodexStore:
    cli = "codex"

    def __init__(self, home=HOME):
        base = system.HERE.codex_home() if home is HOME else pathlib.Path(home) / ".codex"     # (system.py: CODEX_HOME on Windows)
        self.base = base
        self.root = base / "sessions"
        self.index = base / "session_index.jsonl"
        self.cache = _Cache()
        self._names, self._index_seen = {}, {}
        self._path_by_id, self._head_cache = {}, {}
        self._config_policy = (None, "", "")   # (mtime, sandbox_mode, approval_policy)
        self._mu = threading.Lock()

    def _default_policy(self):
        """Read top-level sandbox_mode and approval_policy from ~/.codex/config.toml (cached by mtime)."""
        p = self.base / "config.toml"
        try:
            mt = p.stat().st_mtime
        except OSError:
            self._config_policy = (None, "", "")
            return "", ""
        if self._config_policy[0] == mt:
            return self._config_policy[1], self._config_policy[2]
        perm, approval = "", ""
        try:
            for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
                st = ln.strip()
                if not st or st.startswith("#"):
                    continue
                if st.startswith("["):
                    break
                m = _CODEX_TOML_KV.match(st)
                if m:
                    if m.group(1) == "sandbox_mode":
                        perm = m.group(2).strip()
                    elif m.group(1) == "approval_policy":
                        approval = m.group(2).strip()
        except OSError:
            pass
        self._config_policy = (mt, perm, approval)
        return perm, approval

    def available(self):
        return self.root.is_dir()

    def paths(self):
        out = {}

        def walk(d):
            try:
                for e in os.scandir(d):
                    if e.is_dir(follow_symlinks=False):
                        walk(e.path)
                    else:
                        m = _ROLLOUT.search(e.name)
                        if m:
                            out[m.group(1)] = (e.path, e.stat())
            except OSError:
                pass
        walk(self.root)
        with self._mu:
            self._path_by_id = {sid: p for sid, (p, _st) in out.items()}
        return out

    def names(self):
        """id -> its last thread_name (read by byte offset: only what was appended since the last look)."""
        with self._mu:
            def take(raw):
                if raw is None:
                    self._names.clear()
                    return
                try:
                    row = json.loads(raw)
                except ValueError:
                    return
                if isinstance(row, dict) and row.get("id") and isinstance(row.get("thread_name"), str) and row["thread_name"].strip():
                    self._names[row["id"]] = row["thread_name"].strip()
            doors.scan_appended(self.index, self._index_seen, take)
            return dict(self._names)

    def _head_info(self, path, st=None):
        try:
            ino = st.st_ino if st is not None else os.stat(path).st_ino
        except OSError:
            ino = None
        key = (str(path), ino)
        with self._mu:
            hit = self._head_cache.get(key)
        if hit is not None:
            return hit
        folder, first, sub = "", "", False
        for row in head_rows(path, 1 << 20):        # (its instructions come first and are long)
            p = row.get("payload") or {}
            if row.get("type") == "session_meta":
                folder = p.get("cwd") or folder
                sub = p.get("thread_source") == "subagent"
            if not first:
                first = _codex_prompt(row)
            if folder and first:
                break
        res = (folder, first, sub)
        if ino is not None and (folder or first):
            with self._mu:
                self._head_cache[key] = res
        return res

    def _meta(self, sid, path, st=None):
        s = Session("codex", sid, path=path)
        s.folder, s.first, s.sub = self._head_info(path, st)
        saw_ctx = False
        tail_size = 512 << 10
        for row in tail_rows(path, tail_size):
            p = row.get("payload") or {}
            t = row.get("type")
            if t == "turn_context":
                saw_ctx = True
                s.model = p.get("model") or s.model
                eff = p.get("effort") or ((p.get("collaboration_mode") or {}).get("settings") or {}).get("reasoning_effort")
                s.effort = eff or s.effort
                perm, appr = _codex_policy_from_dict(p)
                s.permission = perm or s.permission
                s.approval = appr or s.approval
                s.folder = s.folder or p.get("cwd") or ""
            elif t == "event_msg" and p.get("type") == "thread_settings_applied":
                ts = p.get("thread_settings") or {}
                if isinstance(ts, dict):
                    s.model = ts.get("model") or s.model
                    perm, appr = _codex_policy_from_dict(ts)
                    s.permission = perm or s.permission
                    s.approval = appr or s.approval
                    s.folder = s.folder or ts.get("cwd") or ""
            elif t == "response_item" and p.get("type") == "configuration_update":
                eff = (p.get("reasoning") or {}).get("effort")
                if isinstance(eff, str) and eff:
                    s.effort = eff
            elif t == "event_msg" and p.get("type") in ("task_complete", "turn_aborted"):
                s.ended = True
            elif t == "event_msg" and p.get("type") == "task_started":
                s.ended = False
        # Long active turns can emit several MB of tool outputs after turn_context / task_started; scan backwards
        # past the 512 KB tail when settings or open-turn state were pushed out of the tail window.
        if not saw_ctx or s.ended is None:
            try:
                fsize = st.st_size if st is not None else os.path.getsize(path)
            except OSError:
                fsize = 0
            if fsize > tail_size:
                for row in _scan_backwards_rows(path, _CODEX_META_NEEDLES, fsize - tail_size + 65536):
                    p = row.get("payload") or {}
                    t = row.get("type")
                    if t == "turn_context" and not saw_ctx:
                        saw_ctx = True
                        s.model = s.model or (p.get("model") or "")
                        eff = p.get("effort") or ((p.get("collaboration_mode") or {}).get("settings") or {}).get("reasoning_effort")
                        s.effort = s.effort or (eff or "")
                        perm, appr = _codex_policy_from_dict(p)
                        s.permission = s.permission or perm
                        s.approval = s.approval or appr
                        s.folder = s.folder or p.get("cwd") or ""
                    elif t == "event_msg" and p.get("type") == "thread_settings_applied" and not saw_ctx:
                        ts = p.get("thread_settings") or {}
                        if isinstance(ts, dict):
                            s.model = s.model or (ts.get("model") or "")
                            perm, appr = _codex_policy_from_dict(ts)
                            s.permission = s.permission or perm
                            s.approval = s.approval or appr
                            s.folder = s.folder or ts.get("cwd") or ""
                    elif t == "response_item" and p.get("type") == "configuration_update" and not s.effort:
                        eff = (p.get("reasoning") or {}).get("effort")
                        if isinstance(eff, str) and eff:
                            s.effort = eff
                    elif s.ended is None and t == "event_msg" and p.get("type") in ("task_complete", "turn_aborted"):
                        s.ended = True
                    elif s.ended is None and t == "event_msg" and p.get("type") == "task_started":
                        s.ended = False
                    if saw_ctx and s.ended is not None:
                        break
        if not s.permission or not s.approval:
            def_perm, def_appr = self._default_policy()
            s.permission = s.permission or def_perm
            s.approval = s.approval or def_appr
        return s

    def list(self, limit=None):
        """Newest first; the files of the newest `limit` are read (the rest come with id, time and name only)."""
        names = self.names()
        out = []
        items = sorted(self.paths().items(), key=lambda kv: kv[1][1].st_mtime, reverse=True)
        for n, (sid, (path, st)) in enumerate(items):
            if limit is not None and n >= limit:
                s = Session("codex", sid, path=path)
            else:
                s = self.cache.get(path, st, lambda p=path, st_=st, sid_=sid: self._meta(sid_, p, st_))
            s.last, s.title = st.st_mtime, names.get(sid, "")
            if not s.first.startswith(OWN_MARKS) and not s.sub:
                out.append(s)
        return out

    def find(self, sid):
        with self._mu:
            cached_path = self._path_by_id.get(sid)
        hit = None
        if cached_path:
            try:
                hit = (cached_path, os.stat(cached_path))
            except OSError:
                hit = None
        if hit is None:
            hit = self.paths().get(sid)
        if not hit:
            return None
        s = self.cache.get(hit[0], hit[1], lambda: self._meta(sid, hit[0], hit[1]))
        s.last, s.title = hit[1].st_mtime, self.names().get(sid, "")
        return s

    def read(self, sid, turns=6):
        s = self.find(sid)
        if s is None:
            return None
        out, cur = [], None
        for row in tail_rows(s.path):
            p = row.get("payload") or {}
            prompt = _codex_prompt(row)
            if prompt:
                cur = {"user": prompt, "said": [], "tools": 0}
                out.append(cur)
                continue
            if row.get("type") != "response_item" or p.get("role") in ("user", "developer", "system"):
                continue                    # (context the CLI adds, not the caller's words)
            if cur is None:
                cur = {"user": "", "said": [], "tools": 0}
                out.append(cur)
            if p.get("type") == "message" and p.get("role") == "assistant":
                t = _codex_text(p.get("content")).strip()
                if t:
                    cur["said"].append(t)
            elif p.get("type") in ("function_call", "custom_tool_call", "local_shell_call"):
                cur["tools"] += 1
        return _read_view(s, out[-turns:])

    def writers(self, own=(), paths=None):
        """A live process (not one of `own`) holding the rollout file open, or naming the id on its command line."""
        paths = paths if paths is not None else self.paths()
        by_path = {os.path.realpath(p): sid for sid, (p, _) in paths.items()}
        out = {}
        for pid, cmd in _processes():
            if pid in own or pid == os.getpid():
                continue
            if "codex" not in cmd:
                continue
            kind = _codex_writer_kind(cmd)
            perm, appr = _codex_cmd_policy(cmd, kind)
            for sid in paths:
                if sid in cmd:
                    out[sid] = Writer(pid, kind, "", "command line", permission=perm, approval=appr)
            for target in system.HERE.open_files(pid):
                if target in by_path:
                    out[by_path[target]] = Writer(pid, kind, "", "open file", permission=perm, approval=appr)
        return out


# --------------------------------------------------------------------------------------------------- OpenCode
def _run_json(argv, timeout=30):
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
                           cwd=str(HOME))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


class OpenCodeStore:
    cli = "opencode"
    LIST_TTL_S = 20.0

    def __init__(self, binary="opencode", run_json=_run_json):
        self.binary, self.run_json = binary, run_json
        self._list, self._at = None, 0.0

    def available(self):
        from shutil import which
        return which(self.binary) is not None

    def list(self, limit=None):
        if self._list is not None and time.monotonic() - self._at < self.LIST_TTL_S:
            return self._list
        rows = self.run_json([self.binary, "session", "list", "--format", "json"]) or []
        out = []
        for r in rows if isinstance(rows, list) else []:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            out.append(Session("opencode", r["id"], title=r.get("title") or "", folder=r.get("directory") or "",
                               last=(r.get("updated") or 0) / 1000.0))
        self._list, self._at = sorted(out, key=lambda s: s.last, reverse=True), time.monotonic()
        return self._list

    def find(self, sid):
        hit = next((s for s in self.list() if s.id == sid), None)
        if hit is None:                 # (a session made since the last list: listed again, once)
            self._list = None
            hit = next((s for s in self.list() if s.id == sid), None)
        return hit

    def export(self, sid):
        return self.run_json([self.binary, "export", sid], timeout=60)

    def read(self, sid, turns=6):
        d = self.export(sid)
        if not isinstance(d, dict):
            return None
        info = d.get("info") or {}
        s = Session("opencode", sid, title=info.get("title") or "", folder=info.get("directory") or "",
                    last=((info.get("time") or {}).get("updated") or 0) / 1000.0)
        out, cur = [], None
        for m in d.get("messages") or []:
            i, parts = m.get("info") or {}, m.get("parts") or []
            text = "\n".join(p.get("text", "") for p in parts if p.get("type") == "text" and not p.get("synthetic")).strip()
            if i.get("role") == "user":
                cur = {"user": text, "said": [], "tools": 0}
                out.append(cur)
                model = i.get("model") or {}
                if model.get("modelID"):
                    s.model = f'{model.get("providerID")}/{model["modelID"]}'
                s.permission = i.get("agent") or s.permission
                s.effort = i.get("variant") or s.effort
            elif i.get("role") == "assistant":
                if cur is None:
                    cur = {"user": "", "said": [], "tools": 0}
                    out.append(cur)
                if text:
                    cur["said"].append(text)
                cur["tools"] += sum(1 for p in parts if p.get("type") == "tool")
                s.ended = bool((i.get("time") or {}).get("completed"))
                if i.get("modelID"):
                    s.model = f'{i.get("providerID")}/{i["modelID"]}'
        return _read_view(s, out[-turns:])

    def writers(self, own=(), sessions=None):
        """A live opencode process naming the id on its command line; an opencode process with no id (its TUI) whose
        folder is a session's folder holds that folder's sessions written to in the last 10 minutes (it may be any
        of them: counted as a writer for each, so nothing is resumed under it)."""
        sessions = sessions if sessions is not None else self.list()
        out, tui = {}, []
        for pid, cmd in _processes():
            if pid in own or pid == os.getpid():
                continue
            if "opencode" not in cmd:
                continue
            named = [s.id for s in sessions if s.id in cmd]
            for sid in named:
                out[sid] = Writer(pid, "terminal", "", "command line")
            if not named and not re.search(r"opencode\S*\s+(run|session|export|models|serve|db|debug)\b", cmd):
                cwd = system.HERE.cwd(pid)
                if cwd:
                    tui.append((pid, cwd))
        now = time.time()
        for pid, cwd in tui:
            for s in sessions:
                if s.folder == cwd and now - s.last < 600 and s.id not in out:
                    out[s.id] = Writer(pid, "terminal", "", "open in its folder")
        return out


# --------------------------------------------------------------------------------------------------- Antigravity
_AGY_ROW = re.compile(r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s+(\S+\s+\S+)\s+"
                      r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+(active|idle)\s*(.*)$")


def _run_text(argv, timeout=30):
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, cwd=str(HOME))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


AGY_HOME = HOME / ".gemini" / "antigravity-cli"
_AGY_MODE_FLAG = re.compile(r"(?:^|\s)--mode(?:=|\s+)([A-Za-z0-9_-]+)")


def _agy_cmd_permission(cmd):
    """Infer Antigravity's permission mode from its process command line, if passed explicitly."""
    s = f" {cmd or ''} "
    if " --dangerously-skip-permissions " in s:
        return "bypass"
    m = _AGY_MODE_FLAG.search(s)
    return m.group(1).strip() if m else ""


class AgyStore:
    """`agy conversations list` (documented: ID, SIZE, MODIFIED, STATUS active|idle, TITLE), joined with what the CLI
    keeps on disk under ~/.gemini/antigravity-cli: each conversation's step log (brain/<id>/.system_generated/logs/
    transcript_full.jsonl, one JSON step per line: the session's `path`, read like a Codex rollout), its folder
    (history.jsonl: the workspace of each prompt) and which conversations are another's subagents
    (brain/<id>/.system_generated/subagents/<sub id>.json: never listed). Without a step log, a read shows the list's
    row and what the line's own runs of it said (`own_log`, filled by the orchestrator)."""
    cli = "agy"
    LIST_TTL_S = 20.0

    def __init__(self, binary="agy", run_text=_run_text, home=None, ignore_ids=()):
        self.binary, self.run_text = binary, run_text
        self.home = pathlib.Path(home) if home else AGY_HOME
        self._list, self._by_id, self._status, self._at = None, {}, {}, 0.0
        self._first_cache = {}      # sid -> (mtime, first_prompt)
        self._settings_perm = (None, "")   # (mtime, permission)
        self.ignore_ids = set(ignore_ids or ())
        self.own_log = {}           # id -> [turn dict] of the line's own runs (filled by the orchestrator)

    def _default_permission(self):
        """Read default permission/agent mode from Antigravity's settings.json (cached by mtime)."""
        p = self.home / "settings.json"
        try:
            mt = p.stat().st_mtime
        except OSError:
            self._settings_perm = (None, "")
            return ""
        if self._settings_perm[0] == mt:
            return self._settings_perm[1]
        perm = ""
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            if data.get("dangerouslySkipPermissions") is True:
                perm = "bypass"
            else:
                for k in ("mode", "agentMode", "defaultMode", "permissionMode", "toolPermission"):
                    v = data.get(k)
                    if isinstance(v, str) and v.strip():
                        perm = v.strip()
                        break
        self._settings_perm = (mt, perm)
        return perm

    def add_ignore_id(self, sid):
        """Exclude a conversation id (e.g. the voice line's own Antigravity talker) from list/paths/writers immediately."""
        if not sid:
            return
        self.ignore_ids.add(sid)
        self._status.pop(sid, None)
        self._by_id.pop(sid, None)
        if self._list is not None:
            self._list = [s for s in self._list if s.id != sid]
        self._at = 0.0

    def _is_own_talker(self, sid, folder="", first=None):
        if sid in self.ignore_ids:
            return True
        if "/agy-talker/" in folder or folder.endswith("/agy-talker"):
            return True
        head = self._first_prompt(sid) if first is None else first
        return bool(head and head.startswith(OWN_MARKS))

    def step_log(self, sid):
        p = self.home / "brain" / sid / ".system_generated" / "logs" / "transcript_full.jsonl"
        if p.is_file():
            return str(p)
        p2 = self.home / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
        return str(p2) if p2.is_file() else ""

    def paths(self):
        """sid -> (path, stat) for every non-subagent Antigravity conversation with a step log (used by search_sessions)."""
        subs = self._subagents()
        folders = self._workspaces()
        out = {}
        brain = self.home / "brain"
        if not brain.is_dir():
            return out
        try:
            for d in os.scandir(brain):
                if not d.is_dir() or d.name in subs:
                    continue
                folder = folders.get(d.name, "")
                if self._is_own_talker(d.name, folder):
                    continue
                p = self.step_log(d.name)
                if not p:
                    continue
                try:
                    out[d.name] = (p, os.stat(p))
                except OSError:
                    continue
        except OSError:
            pass
        return out

    def _first_prompt(self, sid):
        """Extract the initial USER_INPUT prompt text from the conversation's compact transcript (cached by mtime)."""
        p = self.home / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
        if not p.is_file():
            p = self.home / "brain" / sid / ".system_generated" / "logs" / "transcript_full.jsonl"
        if not p.is_file():
            return ""
        try:
            mt = p.stat().st_mtime
        except OSError:
            return ""
        cached = self._first_cache.get(sid)
        if cached and cached[0] == mt:
            return cached[1]
        first = ""
        try:
            with open(p, "rb") as f:
                for _ in range(12):
                    raw = f.readline()
                    if not raw:
                        break
                    try:
                        row = json.loads(raw.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    if isinstance(row, dict) and row.get("type") == "USER_INPUT" and isinstance(row.get("content"), str):
                        txt = row["content"]
                        m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", txt, re.S)
                        first = " ".join((m.group(1) if m else txt).split())[:300]
                        break
        except OSError:
            pass
        self._first_cache[sid] = (mt, first)
        return first

    def _subagents(self):
        return {f.stem for f in self.home.glob("brain/*/.system_generated/subagents/*.json")}

    def _workspaces(self):
        """id -> folder: the workspace of its prompts (history.jsonl), else the one its subagents were started in."""
        out = {}
        for f in self.home.glob("brain/*/.system_generated/subagents/*.json"):
            try:
                uris = json.loads(f.read_text()).get("workspaceUris") or []
            except (OSError, ValueError, AttributeError):
                continue
            parent = f.parents[2].name
            if uris and isinstance(uris[0], str) and uris[0].startswith("file://"):
                out.setdefault(parent, uris[0][len("file://"):])
        for r in tail_rows(self.home / "history.jsonl", 8 << 20):
            sid, ws = r.get("conversationId"), r.get("workspace")
            if isinstance(sid, str) and isinstance(ws, str) and ws:
                out[sid] = ws
        return out

    def available(self):
        from shutil import which
        return which(self.binary) is not None

    def list(self, limit=None):
        if self._list is not None and time.monotonic() - self._at < self.LIST_TTL_S:
            return self._list
        text = self.run_text([self.binary, "conversations", "list", "--sort", "age", "--limit", "0"]) or ""
        out, status = [], {}
        subs, folders = self._subagents(), self._workspaces()
        default_perm = self._default_permission()
        for ln in text.splitlines():
            m = _AGY_ROW.match(ln.strip())
            if not m:
                continue
            sid, _size, mod, st, title = m.groups()
            try:
                last = time.mktime(time.strptime(mod, "%Y-%m-%d %H:%M"))
            except ValueError:
                last = 0.0
            title = "" if title.strip() == "(untitled)" else title.strip()
            if sid in subs:
                continue                # (a subagent's conversation: part of its parent's work)
            folder = folders.get(sid, "")
            first = self._first_prompt(sid)
            if self._is_own_talker(sid, folder, first):
                continue                # (the voice line's own Antigravity talker conversation)
            path = self.step_log(sid)
            if path:
                try:
                    last = max(last, os.path.getmtime(path))
                except OSError:
                    pass
            status[sid] = st
            out.append(Session("agy", sid, title=title, first=first, folder=folder,
                               last=last, ended=(st == "idle"), permission=default_perm, path=path))
        ordered = sorted(out, key=lambda s: s.last, reverse=True)
        self._list = ordered
        self._by_id = {s.id: s for s in ordered}
        self._status, self._at = status, time.monotonic()
        return self._list

    def find(self, sid):
        self.list()
        return self._by_id.get(sid)

    def last_model(self, sid):
        """-> (model, effort) its latest model step ran on, from its own step log (each model step records an id such as
        gemini-4-neon-xhigh: the model, then the effort), or (None, None). (2026-12-11: the line could not tell which model
        and effort an Antigravity turn ran on, and so could not show that a setting for the next turn had applied.)"""
        log = self.step_log(sid)
        if not log:
            return None, None
        try:
            with open(log, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 262144))
                tail = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return None, None
        for line in reversed(tail):
            if '"model"' not in line:
                continue
            try:
                m = json.loads(line).get("model")
            except ValueError:
                continue
            if m:
                head, _, eff = str(m).rpartition("-")
                return (str(m), eff) if head and eff in AGY_EFFORTS else (str(m), None)
        return None, None

    def turn_state(self, sid):
        """-> (ended, marker, text) of its last turn, from its step log: ended True when the last step (system notes
        aside) is the model's finished reply with no tool call, False when anything else is last (the caller's input,
        a tool step, a reply still being written), None with no log; marker: the last step's index; text: the reply."""
        log = self.step_log(sid)
        if not log:
            return None, None, ""
        try:
            with open(log, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 262144))
                tail = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return None, None, ""
        marker = None
        for line in reversed(tail):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if marker is None:
                marker = row.get("step_index", row.get("created_at"))
            if row.get("source") == "SYSTEM":
                continue
            done = (row.get("source") == "MODEL" and row.get("type") == "PLANNER_RESPONSE"
                    and row.get("status") == "DONE" and not row.get("tool_calls"))
            return done, marker, (str(row.get("content") or "") if done else "")
        return None, marker, ""

    def read(self, sid, turns=6):
        s = self.find(sid) or (Session("agy", sid) if sid in self.own_log else None)
        if s is None:
            return None
        model, effort = self.last_model(sid)
        if model:                           # (what its latest turn actually ran on)
            s.model = model
            s.effort = effort or s.effort
        view = _read_view(s, self.own_log.get(sid, [])[-turns:])
        if not self.own_log.get(sid):
            view["note"] = "Antigravity has no export command: only turns run from this line can be read."
        return view

    def holder(self, sid, own=()):
        """The process that has the conversation open: it holds presence/<id>.lock open while it runs (None: unknown)."""
        lock = self.home / "presence" / f"{sid}.lock"
        if not lock.exists():
            return None
        try:
            r = subprocess.run(["lsof", "-t", str(lock)], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        pids = [int(x) for x in r.stdout.split() if x.isdigit() and int(x) not in own]
        return pids[0] if pids else None

    def _lock_pids(self, sids):
        """Batch-query `lsof` once across all existing presence lock files for `sids` -> {sid: [pid, ...]}."""
        lock_to_sid = {}
        paths = []
        pres = self.home / "presence"
        for sid in sids:
            lock = pres / f"{sid}.lock"
            if lock.exists():
                p_str = str(lock)
                paths.append(p_str)
                lock_to_sid[p_str] = sid
                try:
                    lock_to_sid[os.path.realpath(p_str)] = sid
                except OSError:
                    pass
                lock_to_sid[lock.name] = sid
        out = {}
        if not paths:
            return out
        try:
            r = subprocess.run(["lsof", "-F", "pn", "--", *paths], capture_output=True, text=True, timeout=5)
            text = r.stdout or ""
        except (OSError, subprocess.TimeoutExpired):
            return out
        cur_pid = None
        for ln in text.splitlines():
            if not ln:
                continue
            tag, val = ln[0], ln[1:].strip()
            if tag == "p" and val.isdigit():
                cur_pid = int(val)
            elif tag == "n" and cur_pid is not None and val:
                sid = lock_to_sid.get(val) or lock_to_sid.get(os.path.basename(val))
                if not sid:
                    try:
                        sid = lock_to_sid.get(os.path.realpath(val))
                    except OSError:
                        sid = None
                if sid:
                    pids = out.setdefault(sid, [])
                    if cur_pid not in pids:
                        pids.append(cur_pid)
        return out

    def writers(self, own=()):
        self.list()
        own_set = set(own or ())
        out = {}
        default_perm = self._default_permission()
        procs = None
        active_sids = [sid for sid, st in list(self._status.items()) if st == "active" and sid not in self.ignore_ids]
        pids_by_sid = self._lock_pids(active_sids)
        for sid in active_sids:
            raw_pids = pids_by_sid.get(sid, [])
            if raw_pids and all(p in own_set for p in raw_pids):
                continue                # (only our own run holds this lock: not an external writer)
            pid = next((p for p in raw_pids if p not in own_set), None)
            # (a print-mode process holds it as background work, with no terminal to type into: it was reported as
            # "open in a terminal" the caller could not find, 2026-12-11)
            kind = "terminal"
            cmd = ""
            if pid is not None:
                if procs is None:
                    try:
                        procs = dict(_processes())
                    except Exception:  # noqa: BLE001
                        procs = {}
                cmd = procs.get(pid, "")
                if " -p " in f" {cmd} " or "--print" in cmd:
                    kind = "background"
                if "--agent voice-talker" in cmd or "--agent=voice-talker" in cmd:
                    self.add_ignore_id(sid)
                    continue
            perm = _agy_cmd_permission(cmd) or default_perm
            out[sid] = Writer(pid, kind, "active", "agy list + presence lock", permission=perm)
        return out


# --------------------------------------------------------------------------------------------------- Gemini CLI
GEMINI_HOME = HOME / ".gemini"


class GeminiStore:
    """Gemini CLI sessions stored as JSON files under ~/.gemini/tmp/<project>/chats/session-*.json, with folder
    mappings in ~/.gemini/projects.json and ~/.gemini/tmp/<project>/.project_root."""
    cli = "gemini"

    def __init__(self, home=None):
        self.home = (pathlib.Path(home) / ".gemini") if home is not None else GEMINI_HOME
        self.root = self.home / "tmp"
        self.cache = _Cache()
        self._path_by_id = {}
        self._mu = threading.Lock()

    def available(self):
        return self.root.is_dir()

    def _project_folders(self):
        out = {}
        try:
            data = json.loads((self.home / "projects.json").read_text())
            for folder, slug in (data.get("projects") or {}).items():
                if isinstance(folder, str) and isinstance(slug, str):
                    out[slug] = folder
        except (OSError, ValueError, AttributeError):
            pass
        try:
            for d in os.scandir(self.root):
                if not d.is_dir():
                    continue
                rf = pathlib.Path(d.path) / ".project_root"
                if rf.is_file():
                    try:
                        folder = rf.read_text().strip()
                        if folder:
                            out[d.name] = folder
                    except OSError:
                        pass
        except OSError:
            pass
        return out

    def paths(self):
        out = {}
        folders = self._project_folders()
        try:
            for proj in os.scandir(self.root):
                if not proj.is_dir():
                    continue
                chats = pathlib.Path(proj.path) / "chats"
                if not chats.is_dir():
                    continue
                folder = folders.get(proj.name, "")
                for f in os.scandir(chats):
                    if f.name.startswith("session-") and f.name.endswith(".json") and f.is_file():
                        try:
                            st = f.stat()
                        except OSError:
                            continue
                        sid = self._sid_of(f.path, st)
                        if sid and (sid not in out or st.st_mtime > out[sid][1].st_mtime):
                            out[sid] = (f.path, st, folder)
        except OSError:
            pass
        with self._mu:
            self._path_by_id = {sid: (p, folder) for sid, (p, _st, folder) in out.items()}
        return out

    def _sid_of(self, path, st):
        s = self.cache.get(path, st, lambda: self._meta(path, ""))
        return s.id if s else None

    def _meta(self, path, folder=""):
        try:
            data = json.loads(pathlib.Path(path).read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not data.get("sessionId"):
            return None
        sid = str(data["sessionId"])
        s = Session("gemini", sid, folder=folder, path=str(path))
        msgs = data.get("messages") or []
        for m in msgs:
            if not isinstance(m, dict):
                continue
            t = m.get("type")
            if t == "user" and not s.first:
                c = m.get("content")
                if isinstance(c, str) and c.strip():
                    s.first = c.strip()
                elif isinstance(c, list):
                    txt = " ".join(b.get("text", "") for b in c if isinstance(b, dict)).strip()
                    if txt:
                        s.first = txt
            elif t == "gemini":
                if m.get("model"):
                    s.model = str(m["model"])
                s.ended = True
            elif t == "user":
                s.ended = False
        if data.get("title"):
            s.title = str(data["title"])
        return s

    def list(self, limit=None):
        items = sorted(self.paths().items(), key=lambda kv: kv[1][1].st_mtime, reverse=True)
        out = []
        for n, (sid, (path, st, folder)) in enumerate(items):
            if limit is not None and n >= limit:
                s = Session("gemini", sid, folder=folder, path=path)
            else:
                s = self.cache.get(path, st, lambda p=path, f=folder: self._meta(p, f))
                if s is None:
                    continue
                if folder and not s.folder:
                    s.folder = folder
            s.last = st.st_mtime
            if not s.first.startswith(OWN_MARKS) and not s.sub:
                out.append(s)
        return out

    def find(self, sid):
        with self._mu:
            cached = self._path_by_id.get(sid)
        hit = None
        if cached:
            try:
                hit = (cached[0], os.stat(cached[0]), cached[1])
            except OSError:
                hit = None
        if hit is None:
            hit = self.paths().get(sid)
        if not hit:
            return None
        s = self.cache.get(hit[0], hit[1], lambda: self._meta(hit[0], hit[2]))
        if s is None:
            return None
        if hit[2] and not s.folder:
            s.folder = hit[2]
        s.last = hit[1].st_mtime
        return s

    def read(self, sid, turns=6):
        s = self.find(sid)
        if s is None:
            return None
        try:
            data = json.loads(pathlib.Path(s.path).read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            return _read_view(s, [])
        out, cur = [], None
        for m in data.get("messages") or []:
            if not isinstance(m, dict):
                continue
            t = m.get("type")
            if t == "user":
                c = m.get("content")
                text = c if isinstance(c, str) else " ".join(b.get("text", "") for b in (c or []) if isinstance(b, dict))
                cur = {"user": text.strip(), "said": [], "tools": 0}
                out.append(cur)
            elif t == "gemini":
                if cur is None:
                    cur = {"user": "", "said": [], "tools": 0}
                    out.append(cur)
                c = m.get("content")
                if isinstance(c, str) and c.strip():
                    cur["said"].append(c.strip())
                cur["tools"] += len(m.get("toolCalls") or [])
        return _read_view(s, out[-turns:])

    def writers(self, own=()):
        paths = self.paths()
        by_path = {os.path.realpath(p): sid for sid, (p, _st, _f) in paths.items()}
        out = {}
        own_set = set(own or ())
        for pid, cmd in _processes():
            if pid in own_set or pid == os.getpid() or "gemini" not in cmd:
                continue
            for sid in paths:
                if sid in cmd:
                    out[sid] = Writer(pid, "terminal", "", "command line")
            for target in system.HERE.open_files(pid):
                if target in by_path:
                    out[by_path[target]] = Writer(pid, "terminal", "", "open file")
        return out


STORES = {"claude": ClaudeStore, "codex": CodexStore, "opencode": OpenCodeStore, "agy": AgyStore, "gemini": GeminiStore}


def _read_view(s, turns):
    return {"cli": s.cli, "id": s.id, "title": s.name(), "folder": s.folder, "model": s.model, "effort": s.effort,
            "permission": s.permission, "last": s.last, "ended": s.ended,
            "turns": [{"user": _clip(t["user"], 300), "said": _clip("\n".join(t["said"]), TEXT_CUT, tail=True),
                       "tools": t["tools"]} for t in turns]}
