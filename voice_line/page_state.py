"""What the call page is told beside the conversation, built here as plain data (pure: no I/O, no clock):

  readiness   whether the line is really ready, and the true steps on the way (the page shows a loading panel at its top until
              it is: no orb, no text). Before a call: the speech models (and the working session's presence, shown, never
              waited for: the line keeps the caller's words while it is away). During a call: its sound connected, the copy started, the
              copy's first read of the session (the pick-up) answered. Once a call has been ready it stays ready for that call.
  tool lines  the working session's tool calls, one line each, as they appear in its record: the kind of tool (the page draws
              an icon for it) and the command itself (the shell command, the path read or edited, the search pattern, the
              address). Nothing else: no explanation, no result. Anything that looks like a secret is masked first, then the
              line is cut to TOOL_CHARS.
"""
from __future__ import annotations

import json
import math
import os
import re

TOOL_CHARS = 120            # a tool line is cut to this many characters (the page cuts it again to its width)
TOOL_KEEP = 6               # tool lines the line keeps and sends (the page shows the newest TOOL_SHOWN of them)
MASK = "•••"


# ------------------------------------------------------------------------------------------------------------ readiness
def step(sid, label, state, note=""):
    """state: waiting | working | done | failed | away (away: shown, not waited for)."""
    return {"id": sid, "label": label, "state": state, "note": note}


LABELS = {"session": "working session", "copy": "copy of the session", "pickup": "reading the session"}
# (the orchestrator mode: no single working session and no copy of one; it reads every session at pick-up)
ORCHESTRA_LABELS = {"session": "your sessions", "copy": "starting up", "pickup": "reading your sessions"}


def readiness(*, models, there, there_why="", call=None, media_wait=False, copy=None, pickup=None, latched=False,
              labels=None):
    """-> {"ready", "call", "steps"}.
    models      "loading" | "ready"                       the speech models (or the protocol-only start)
    there       True | False | None                      the working session's presence (None: not looked at yet)
    call        the open call's id, or None
    media_wait  the call's sound has not connected yet
    copy        None (not started yet) | "up" | "failed: <why>"
    pickup      None (not sent yet) | "reading" | "done" | "failed: <why>"
    latched     this call was ready once: it stays ready
    labels      the steps' words (LABELS; ORCHESTRA_LABELS in the orchestrator mode)"""
    w = dict(LABELS, **(labels or {}))
    steps = [step("models", "speech models", "done" if models == "ready" else "working"),
             step("session", w["session"], "working" if there is None else "done" if there else "away",
                  "" if there in (None, True) else (there_why or "not running"))]
    ready = models == "ready"
    if call:
        audio = step("audio", "call audio", "working" if media_wait else "done")
        if media_wait:
            cp = step("copy", w["copy"], "waiting")
        elif copy is None:
            cp = step("copy", w["copy"], "working")
        elif copy == "up":
            cp = step("copy", w["copy"], "done")
        else:
            cp = step("copy", w["copy"], "failed", copy.partition(": ")[2] or "did not start")
        if cp["state"] in ("waiting", "failed") or pickup is None:
            pk = step("pickup", w["pickup"], "waiting" if cp["state"] != "failed" else "failed",
                      "" if cp["state"] != "failed" else "no copy")
        elif pickup == "done":
            pk = step("pickup", w["pickup"], "done")
        elif pickup == "reading":
            pk = step("pickup", w["pickup"], "working")
        else:
            pk = step("pickup", w["pickup"], "failed", pickup.partition(": ")[2] or "it stopped")
        steps += [audio, cp, pk]
        ready = latched or (ready and all(s["state"] == "done" for s in (audio, cp, pk)))
        if latched:
            for s in steps:
                if s["state"] in ("working", "waiting"):
                    s["state"] = "done"
    return {"ready": bool(ready), "call": call, "steps": steps}


# ------------------------------------------------------------------------------------------------------------ tool lines
KINDS = ("shell", "git", "read", "edit", "search", "web", "agent", "session-read", "session-list", "session-send",
         "session-start", "session-stop", "session-fork", "session-settings", "models", "other")
CLIS = ("claude", "codex", "opencode", "agy", "gemini")
_HANDLE_CLI = {"c": "claude", "x": "codex", "o": "opencode", "a": "agy", "g": "gemini"}
_HANDLE_RE = re.compile(r"^([cxoag])\d+$", re.I)
# The talker's own tools (the orchestrator's sessions server) -> (kind, words before the session's title)
SILENT_ROWS = {"mcp__sessions__where"}      # rows the line adds itself (where work runs): shown, no tool sound
SESSION_TOOLS = {"read_session": ("session-read", "Reading"), "send_message": ("session-send", "Sending to"),
                 "stop_session": ("session-stop", "Stopping"), "fork_session": ("session-fork", "Forking"),
                 "set_model": ("session-settings", "Model of"), "set_effort": ("session-settings", "Effort of"),
                 "set_permission": ("session-settings", "Permissions of"),
                 "show_session": ("session-read", "Opening"), "session_screen": ("session-read", "Screen of"),
                 "press_keys": ("session-send", "Keys to"), "run_command": ("session-send", "Running in")}
_GIT = re.compile(r"^(?:cd\s+\S+\s*(?:&&|;)\s*)?(?:git|gh)\b")
BACKGROUND_TOOLS = {"manage_vocab", "mcp__sessions__manage_vocab"}
_SKIP = {"todowrite", "update_plan", "write_stdin", "bashoutput", "killshell", "killbash", "taskoutput", "exitplanmode", "wait",
         "manage_vocab", "mcp__sessions__manage_vocab"}


def is_background_tool(name):
    """True for silent housekeeping tools (such as vocabulary maintenance) that must never surface in the call UI,
    tool sounds, or call log."""
    low = (name or "").strip().lower()
    if not low:
        return False
    if low in BACKGROUND_TOOLS:
        return True
    if low.startswith("mcp__"):
        return low.rsplit("__", 1)[-1] in BACKGROUND_TOOLS
    return False

# key = value, key: value, --key value, where the key names a secret
_KEYED = re.compile(r"(?i)((?:[\w.-]*?(?:pass(?:word|wd|phrase)?|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|"
                    r"client[_-]?secret|auth|credential|cookie|session[_-]?key)[\w.-]*)[\"']?\s*(?:=|:\s*|\s+(?=[\"']?\S{6,})))"
                    r"([\"']?)([^\s\"'&;|]+)")
_BEARER = re.compile(r"(?i)\b(bearer|basic|token)\s+([A-Za-z0-9._~+/=-]{8,})")
_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+):([^/\s@]+)@")
_PREFIXED = re.compile(r"\b(?:sk-(?:ant-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|"
                       r"xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}|AIza[\w-]{30,}|hf_[A-Za-z0-9]{30,}|"
                       r"eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})")
_HEX = re.compile(r"\b[0-9a-fA-F]{32,}\b|\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_RUN = re.compile(r"[A-Za-z0-9+/=_-]{24,}")


def _entropy(s):
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in (s.count(ch) for ch in set(s)))


def _random_looking(s):
    """A long run with upper and lower case letters and digits and the spread of characters of a random key."""
    return (any(c.isdigit() for c in s) and any(c.islower() for c in s) and any(c.isupper() for c in s)
            and _entropy(s) >= 4.2)


def mask(text):
    """Anything that looks like a token, key or password -> MASK. Errs on the side of masking."""
    text = _USERINFO.sub(lambda m: f"{m.group(1)}:{MASK}@", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {MASK}", text)
    text = _KEYED.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
    text = _PREFIXED.sub(MASK, text)
    text = _HEX.sub(MASK, text)
    return _RUN.sub(lambda m: MASK if _random_looking(m.group(0)) else m.group(0), text)


def _home(text):
    h = os.path.expanduser("~")
    return text.replace(h + "/", "~/") if h and h != "/" else text


def _first_str(d, *keys):
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v
        if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
            return " ".join(v)
    return ""


def _shell_words(v):
    """Codex gives a command as a list (["bash", "-lc", "<script>"]) or a string."""
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        if len(v) >= 3 and v[0].rsplit("/", 1)[-1] in ("bash", "sh", "zsh") and v[1] in ("-lc", "-c"):
            return v[2]
        return " ".join(v)
    return v if isinstance(v, str) else ""


def _patch_paths(patch):
    return " ".join(re.findall(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", patch or "", re.M))


# Codex's code mode: one tool call "exec" whose input is a short script calling tools.<name>({key: "value", ...})
_CODE_CALL = re.compile(r"\btools\.([A-Za-z_]\w*)\s*\(")
_CODE_STR = r"""("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`[^`]*`)"""
_CODE_PAIR = re.compile(r"([A-Za-z_]\w*)\s*:\s*" + _CODE_STR)
_CODE_FIRST = re.compile(_CODE_STR)


def _code_str(lit):
    q, body = lit[0], lit[1:-1]
    if q == "`":
        return body
    try:
        return json.loads('"' + (body.replace("\\'", "'") if q == "'" else body) + '"')
    except ValueError:
        return body


def _code_calls(code):
    """-> [(tool name, {key: string value})] for each tools.<name>(...) call in a code-mode script, in order."""
    out, calls = [], list(_CODE_CALL.finditer(code or ""))
    for i, m in enumerate(calls):
        body = code[m.end():calls[i + 1].start() if i + 1 < len(calls) else len(code)]
        args = {}
        if body.lstrip().startswith("{"):
            for k, v in _CODE_PAIR.findall(body):
                args.setdefault(k, _code_str(v))
        else:
            first = _CODE_FIRST.match(body.lstrip())
            if first:
                args["input"] = _code_str(first.group(1))
        out.append((m.group(1), args))
    return out


def tool_lines(name, inp, title_of=None):
    """A tool call -> its page lines [(kind, command)]: one, none, or for Codex's code mode one per tool the script calls
    (a script that calls no tool is not shown). title_of: a session's handle or cli:id -> its title (the talker's own
    tools name the session they act on by it)."""
    if (name or "").lower() == "exec" and isinstance(inp, dict) and isinstance(inp.get("input"), str):
        return [x for x in (tool_line(n, a) for n, a in _code_calls(inp["input"])) if x]
    one = tool_line(name, inp, title_of)
    return [one] if one else []


def session_line(tool, inp, title_of=None):
    """The talker's own tool call (mcp__sessions__<tool>) -> (kind, words naming what it does and to which session)."""
    def title(ref):
        t = title_of(ref) if (title_of and ref) else None
        return _short_title(t or ref or "a session")
    if tool in SESSION_TOOLS:
        kind, verb = SESSION_TOOLS[tool]
        extra = {"set_model": inp.get("model"), "set_effort": inp.get("effort"),
                 "set_permission": inp.get("permission"),
                 "run_command": (("/" + str(inp.get("command")).lstrip("/")) if inp.get("command") else None)}.get(tool)
        return kind, f"{verb} {title(inp.get('session'))}" + (f": {extra}" if extra else "")
    if tool == "start_session":
        where = os.path.basename(str(inp.get("folder") or "").rstrip("/")) or "a folder"
        return "session-start", f"Starting {_cli_name(inp.get('cli'))} in {where}"
    if tool == "list_sessions":
        q = inp.get("query") or inp.get("folder") or inp.get("cli")
        return "session-list", "Listing sessions" + (f": {q}" if q else "")
    if tool == "where":
        return "session-read", f"{title(inp.get('session'))}: runs {inp.get('how') or 'somewhere'}" + (
            f" · open it: {inp['open']}" if inp.get("open") else "")
    if tool == "answer_prompt":
        word = {"allow": "allowing", "always": "always allowing", "deny": "declining", "answer": "answering"}.get(
            str(inp.get("decision")), "answering")
        return "session-send", f"{word.capitalize()} {title(inp.get('session'))}'s prompt"
    if tool == "check_topic":
        topic = " ".join(str(inp.get("topic") or "").split())
        return "session-list", "Checking other work on: " + (_short_title(topic, 60) if topic else "this topic")
    if tool == "list_models":
        return "models", f"Models of {_cli_name(inp.get('cli'))}"
    if tool == "manage_memory":
        act = str(inp.get("action") or "").strip().lower()
        topic = _short_title(inp.get("topic") or inp.get("text") or "", 48)
        if act == "save":
            return "session-settings", "Remembering" + (f": {topic}" if topic else "")
        if act == "remove":
            return "session-settings", "Forgetting" + (f": {topic}" if topic else "")
        return "session-read", "Checking caller memory"
    return None


_CLI_NAMES = {"claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode", "agy": "Antigravity", "gemini": "Gemini CLI"}


def _cli_name(cli):
    return _CLI_NAMES.get(str(cli or ""), str(cli or "a CLI"))


def _short_title(t, n=48):
    t = " ".join(str(t).split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def infer_cli(ref):
    """Best-effort CLI id ('claude', 'codex', 'opencode', 'agy', 'gemini') from a handle ('c1', 'a4') or 'cli:id'."""
    s = str(ref or "").strip()
    if not s:
        return None
    if ":" in s:
        head = s.split(":", 1)[0].strip().lower()
        if head in CLIS:
            return head
    m = _HANDLE_RE.match(s)
    if m:
        return _HANDLE_CLI.get(m.group(1).lower())
    return None


def tool_session(name, inp, *, title_of=None, session_info=None, session=None):
    """Resolve (cli, short_session_name) for a tool call shown on the call page, or (None, None)."""
    cli = sname = None
    if isinstance(session, dict):
        cli = str(session.get("cli") or "").strip().lower() or None
        sname = str(session.get("name") or session.get("title") or "").strip() or None
    elif isinstance(session, (tuple, list)) and len(session) >= 2:
        cli = str(session[0] or "").strip().lower() or None
        sname = str(session[1] or "").strip() or None

    n = (name or "").strip()
    low = n.lower()
    inp = inp if isinstance(inp, dict) else {}
    if not cli and not sname and low.startswith("mcp__sessions__"):
        sub = n.split("__", 2)[2]
        if sub == "start_session":
            cli = str(inp.get("cli") or "").strip().lower() or None
            where = os.path.basename(str(inp.get("folder") or "").rstrip("/"))
            sname = str(inp.get("title") or "").strip() or where or None
        elif sub == "list_models":
            cli = str(inp.get("cli") or "").strip().lower() or None
        elif inp.get("session"):
            ref = str(inp.get("session")).strip()
            if session_info is not None:
                try:
                    info = session_info(ref)
                except Exception:  # noqa: BLE001
                    info = None
                if info:
                    cli, sname = info[0], info[1]
            if not cli:
                cli = infer_cli(ref)
            if not sname:
                t = title_of(ref) if title_of else None
                sname = t or ref

    if cli and cli not in CLIS:
        cli = None
    if sname:
        sname = _short_title(mask(_home(sname)), 48)
    return cli, sname


def _browser_line(tool, inp):
    """Chrome DevTools MCP tool call (mcp__chrome_devtools__<tool>) -> (kind, crisp UI text)."""
    url = _short_title(_first_str(inp, "url"), 60)
    if tool == "list_pages":
        return "web", "Listing browser tabs"
    if tool == "select_page":
        pid = inp.get("pageId")
        return "web", f"Switching to browser tab {pid}" if pid is not None else "Switching browser tab"
    if tool in ("new_page", "navigate_page"):
        if url:
            return "web", f"Opening {url}"
        kind = str(inp.get("type") or "navigating").strip()
        return "web", f"Browser: {kind}"
    if tool in ("take_snapshot", "take_screenshot"):
        return "web", "Reading browser page"
    if tool == "click":
        return "web", "Clicking in browser"
    if tool in ("fill", "fill_form", "type_text", "press_key"):
        return "web", "Typing in browser"
    if tool == "close_page":
        return "web", "Closing browser tab"
    if tool == "evaluate_script":
        return "web", "Inspecting browser page"
    return "web", f"Browser: {tool}"


def tool_line(name, inp, title_of=None):
    """A tool call of the working session (its name and input, Claude Code or Codex) -> (kind, command) or None (not shown)."""
    n = (name or "").strip()
    low = n.lower()
    inp = inp if isinstance(inp, dict) else {"input": inp}
    if not n or low in _SKIP or is_background_tool(n):
        return None
    if low.startswith("mcp__sessions__"):
        sub = n.split("__", 2)[2]
        if sub.lower() in _SKIP:
            return None
        got = session_line(sub, inp, title_of)
        if got:
            return got[0], " ".join(mask(got[1]).split())[:TOOL_CHARS]
    if low.startswith("mcp__chrome_devtools__"):
        sub = n.split("__", 2)[2]
        got = _browser_line(sub, inp)
        return got[0], " ".join(mask(got[1]).split())[:TOOL_CHARS]
    if low in ("bash", "shell", "exec_command", "local_shell", "container.exec", "shell_command", "run_command"):
        kind, cmd = "shell", _shell_words(inp.get("command") if "command" in inp else (inp.get("CommandLine") if "CommandLine" in inp else inp.get("cmd")))
        if _GIT.match(cmd or ""):
            kind = "git"
    elif low in ("read", "read_file", "view_image", "notebookread", "ls"):
        kind, cmd = "read", _first_str(inp, "file_path", "path", "Path", "notebook_path")
        if "/.gemini/antigravity-cli/mcp/sessions/" in cmd or "/.gemini/antigravity-cli/mcp/chrome_devtools/" in cmd:
            return None
    elif low in ("edit", "edit_file", "multiedit", "write", "write_file", "notebookedit"):
        kind, cmd = "edit", _first_str(inp, "file_path", "notebook_path", "path", "Path")
    elif low == "apply_patch":
        kind, cmd = "edit", _patch_paths(_first_str(inp, "input", "patch")) or "patch"
    elif low in ("grep", "glob", "search", "find"):
        kind = "search"
        cmd = " ".join(x for x in (_first_str(inp, "pattern", "query"), _first_str(inp, "path", "glob")) if x)
    elif low in ("webfetch", "websearch", "web_search", "search_web", "web_fetch", "fetch", "web__run"):
        kind = "web"
        cmd = _first_str(inp, "url", "query", "q") or next((v for v in inp.values() if isinstance(v, str) and v.strip()), "")
    elif low in ("task", "agent", "spawn_agent", "invoke_subagent", "define_subagent"):
        kind, cmd = "agent", _first_str(inp, "description", "Role", "task_name", "subagent_type", "TypeName", "Name")
    elif low.startswith("mcp__"):
        parts = n.split("__")
        tool = ".".join(p for p in parts[1:] if p)
        arg = next((v for v in inp.values() if isinstance(v, str) and v.strip()), "")
        kind, cmd = "other", (tool + (" " + arg if arg else ""))
    else:
        arg = next((v for v in inp.values() if isinstance(v, str) and v.strip()), "")
        kind, cmd = "other", (n + (" " + arg if arg else ""))
    cmd = " ".join(mask(_home(cmd or n)).split())
    if len(cmd) > TOOL_CHARS:
        cmd = cmd[:TOOL_CHARS - 1] + "…"
    return kind, cmd
