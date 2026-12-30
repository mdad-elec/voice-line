"""Is a session waiting on the caller? A permission prompt, a question, a plan to approve (docs/orchestrator.md §5).

Two sources:
  - a session the line runs (Claude Code): the CLI asks the line itself (stream-json `can_use_tool` control requests,
    `--permission-prompt-tool stdio`); the request is held in Orchestrator.asks until the caller answers (answer_prompt);
  - any other session, from its own transcript: its open turn's last tool call has no result yet, and
      AskUserQuestion / ExitPlanMode     -> waiting by its nature (a question, a plan to approve), at once;
      Claude Code's registry status "waiting" -> a prompt shows in its terminal (busy / idle: none);
      with no status: any other tool quiet for WAIT_S -> a permission prompt, unless the session skips permissions; a
                                            shell command may also just be running long, and the words say so.
    A turn that ended on a question to the caller is "asked you", softer: in the digest, never an alert.

    pending(evs, now, permission, status) -> Wait or None
    options(screen) / choose(...)  a prompt's numbered options read off a tmux pane, and the one the caller's word picks
    asked_you(evs)                 -> the question its last reply ended on, or None
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import transcript as X

WAIT_S = 20.0               # an open tool call with no result for this long, in a session that asks: likely a prompt
MAYBE_STALE_S = 900.0       # matches STALL_S / RUNNING_FRESH_S: past 15 min an unconfirmed open call is a stalled/crashed turn, not a prompt
STALE_S = 6 * 3600          # older than this, even explicit question/plan calls are dead processes, not prompts
INSTANT = {"Edit", "MultiEdit", "Write", "NotebookEdit", "Read", "Glob", "Grep", "WebFetch", "WebSearch", "apply_patch",
           "read_file", "edit_file", "write_file"}
SKIPS = {"bypassPermissions", "bypass", "danger-full-access", "disabled", "yolo", "dontAsk"}
SKIP_APPROVALS = {"never"}
_CRASH_ERROR = re.compile(
    r"no space left on device|\benospc\b|command failed to run:|failed to build host shell|"
    r"out of memory|\benomem\b|\bsigkill\b|server restart|transport closed|connection reset|"
    r"\beconnrefused\b|tool execution was cancel(?:led|ed)",
    re.I,
)


def turn_crashed(t):
    """If an unended turn `t` contains a fatal/crash tool error (e.g. ENOSPC, Command failed to run, server restart),
    return `(tool_dict_or_None, result_dict)` for the latest crashing result; otherwise None."""
    if not t or t.get("ended"):
        return None
    tools_by_id = {e["id"]: e for e in t.get("tools") or []}
    for e in reversed(t.get("tools") or []):
        r = (t.get("results") or {}).get(e["id"])
        if r and r.get("error") and _CRASH_ERROR.search(r.get("text") or ""):
            return e, r
    for tid, r in reversed(list((t.get("results") or {}).items())):
        if r and r.get("error") and _CRASH_ERROR.search(r.get("text") or ""):
            return tools_by_id.get(tid), r
    return None


@dataclass
class Wait:
    kind: str           # question | plan | permission | maybe-permission | asked
    what: str           # in words, for the talker
    at: float
    tool_id: str = ""
    source: str = "transcript"      # transcript | run (the line holds the CLI's request; answer_prompt answers it)

    def line(self, now):
        age = X.age(now - self.at) if now - self.at >= 60 else ""
        head = {"question": "waiting for your answer", "plan": "waiting for you to approve its plan",
                "permission": "waiting for your permission", "maybe-permission": "waiting, maybe for your permission",
                "asked": "its last reply asked you"}[self.kind]
        return f"{head}{f' ({age})' if age else ''}: {self.what}"


def _describe(tool):
    if tool.get("cmd"):
        return f"run «{X.clip(tool['cmd'], 200)}»" + (f" ({tool['what']})" if tool.get("what") and tool["what"] !=
                                                         X.clip(tool["cmd"], 160) else "")
    if tool.get("path"):
        return f"{tool['name']} {tool['path']}"
    return f"{tool['name']}" + (f" ({tool['what']})" if tool.get("what") else "")


def pending(evs, now, permission="", status="", approval="", alive=None):
    """`status`: the CLI's own word for a terminal session when it has one (Claude Code's registry: busy, idle, waiting).
    "waiting" is the CLI saying it shows a prompt; busy or idle say it does not; without one, the transcript decides.
    `alive`: False when no live process holds the session (cannot show a live permission prompt; crashed/unfinished)."""
    ts = X.turns(evs)
    t = ts[-1] if ts and not ts[-1]["ended"] else None
    open_ = [e for e in t["tools"] if e["id"] not in t["results"]] if t else []
    tool = open_[-1] if open_ else None
    if tool is not None and now - tool["at"] > STALE_S:
        tool = None
    if tool is not None and tool.get("ask"):
        kind = "plan" if tool["ask"].startswith("plan") else "question"
        return Wait(kind, tool["ask"], tool["at"], tool["id"])
    if status == "waiting":
        if tool is not None:
            return Wait("permission", _describe(tool), tool["at"], tool["id"])
        return Wait("permission", "a prompt showing in its terminal", t["last"] if t else now, "status")
    if status or tool is None:
        return None
    # A dead process (no live writer) or a turn that already hit a fatal crash error (e.g. ENOSPC) is crashed/unfinished,
    # NEVER waiting on a live permission prompt.
    if alive is False or turn_crashed(t) is not None:
        return None
    # If an earlier read-only tool's step was dropped while later tools in the same batch already completed, ignore it.
    if t and tool["name"] in ("read_file", "Read", "Glob", "Grep"):
        idx = next((i for i, e in enumerate(t["tools"]) if e["id"] == tool["id"]), -1)
        if idx >= 0 and any(e["id"] in t["results"] for e in t["tools"][idx + 1:]):
            return None
    quiet = now - max(t["last"], tool["at"])
    if (permission or "") in SKIPS or (approval or "") in SKIP_APPROVALS or quiet < WAIT_S or quiet >= MAYBE_STALE_S:
        return None
    if tool["name"] in INSTANT:
        return Wait("permission", _describe(tool), tool["at"], tool["id"])
    return Wait("maybe-permission", _describe(tool) + " (a permission prompt, or still running)", tool["at"], tool["id"])


def asked_you(evs):
    ts = [t for t in X.turns(evs) if X.is_exchange(t)]
    if not ts or not ts[-1]["ended"] or not ts[-1]["said"]:
        return None
    last = " ".join(ts[-1]["said"][-1].split())
    if not last.endswith("?"):
        return None
    cut = max(last.rfind(". ", 0, len(last) - 1), last.rfind("! ", 0, len(last) - 1), last.rfind("\n", 0, len(last) - 1))
    return X.clip(last[cut + 1:].strip() if cut >= 0 else last, 200)


OPTION = re.compile(r"^\s*(?:[│┃|]\s*)?(?:([❯›>▸▶→])\s*)?(\d{1,2})[.)]\s+(\S.*?)(?:\s*[│┃|])?\s*$")
_HRULE = re.compile(r"^[─━═▔\-]{10,}$")
_MODAL_CHOICE_PREFIX = re.compile(
    r"^[❯›>]\s*(?:\d{1,2}[.)]\s|\[[✔✓xX ]\]|no,\s*(?:exit|i don)|yes,\s*(?:i trust|proceed|run|allow)|"
    r"exit claude code\b|change login\b|copy to\b)",
    re.I,
)
_BLOCKING_PATTERNS = (
    (re.compile(r"^\s*(\d+\s+new\s+MCP\s+servers?\s+found[^\n]*)", re.I | re.M), None),
    (re.compile(r"^\s*(space to select\s*[·•]\s*esc to reject all)\s*$", re.I | re.M), "MCP server selection prompt"),
    (re.compile(r"^\s*(Quick safety check:\s*Is this a project you created or one you trust[^\n]*)", re.I | re.M), "workspace trust prompt"),
    (re.compile(r"^\s*(?:[❯›>]\s*)?(?:\d{1,2}[.)]\s*)?(Do you trust the files in this folder[^\n]*|Yes,\s*I trust this folder)\s*$", re.I | re.M), "workspace trust prompt"),
    (re.compile(r"^\s*(This session belongs to another account)\s*$", re.I | re.M), "this session belongs to another account"),
    (re.compile(r"^\s*(Requesting permission for:[^\n]*)", re.I | re.M), None),
    (re.compile(r"^\s*(Permission (?:required|requested)[^\n]*)", re.I | re.M), None),
    (re.compile(r"^\s*(Run this command\?)\s*$", re.I | re.M), None),
    (re.compile(r"^\s*(Would you like to (?:run|make|grant|send|allow|approve)[^\n]*\?)\s*$", re.I | re.M), None),
    (re.compile(r"^\s*(Allow execution of:[^\n]*)", re.I | re.M), None),
    (re.compile(r"^\s*(Allow (?:this |the )?(?:command|tool|action|edit|write)[^\n]*\??)\s*$", re.I | re.M), None),
    (re.compile(r"^\s*(Approve (?:this |the )?(?:command|tool|action)[^\n]*\??)\s*$", re.I | re.M), None),
    (re.compile(r"^\s*(Do you want to (?:proceed|run|allow|approve|download)[^\n]*\?)\s*$", re.I | re.M), None),
)
_AUTO_STATUS = re.compile(
    r"(?:^|[\s\t▸›>•·])(?:auto\s*[·•]|bypass permissions on\b|full access\b|danger-full-access\b|approval:\s*never\b)",
    re.I,
)
_CODEX_IDLE_FOOTER = re.compile(r"\b\d+%\s+context\s+left\b|\?\s+for\s+shortcuts\b", re.I)
_RUNNING_SCREEN = re.compile(
    r"esc to interrupt|ctrl\+c to interrupt|ctrl-c to interrupt|\(thinking\)|"
    r"\b(?:working|running|executing|thinking)\s*\(\s*\d+s|"
    r"^\s*[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏✳✶✻✽✢·○◦•]\s*(?:running\s+command\b|[A-Za-z][A-Za-z0-9 _-]{2,32}(?:…|\.\.\.|\())",
    re.I | re.M,
)


def screen_auto_mode(screen):
    """True when the terminal status footer shows auto/bypass/full-access permission mode."""
    lines = [ln.strip() for ln in (screen or "").splitlines() if ln.strip()]
    return any(_AUTO_STATUS.search(ln) for ln in lines[-6:])


def screen_running(screen):
    """True when the bottom of a live terminal screen shows an active turn or command running (not a modal prompt)."""
    s = (screen or "").strip()
    if not s or blocking_prompt(s):
        return False
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    return bool(_RUNNING_SCREEN.search("\n".join(lines[-15:])))


def _at_chat_input(screen):
    """True when the bottom of `screen` clearly shows the CLI's normal chat input box (Claude Code / Antigravity
    bordered `──── / > ... / ────`, or Codex's unbordered `› ...` above its `? for shortcuts` / `% context left`
    footer), meaning any prompt-like words above it are conversation history, NOT a modal."""
    lines = [ln.strip() for ln in (screen or "").splitlines() if ln.strip()]
    bottom = lines[-10:]
    for i in range(len(bottom) - 2):
        if not _HRULE.match(bottom[i]):
            continue
        first = bottom[i + 1]
        if not (first and first[0] in ("❯", "›", ">")) or _MODAL_CHOICE_PREFIX.match(first):
            continue
        # Look for the closing horizontal rule of the input box within the next 1..4 non-empty lines
        for j in range(i + 2, min(len(bottom), i + 6)):
            if _HRULE.match(bottom[j]):
                return True
    tail = bottom[-6:]
    tail_low = "\n".join(tail).lower()
    if ("esc to cancel" not in tail_low and "enter to confirm" not in tail_low
            and "enter to submit" not in tail_low):
        for i in range(len(tail) - 1):
            ln = tail[i]
            if not (ln and ln[0] in ("❯", "›", ">")) or _MODAL_CHOICE_PREFIX.match(ln):
                continue
            for j in range(i + 1, min(len(tail), i + 4)):
                if _CODEX_IDLE_FOOTER.search(tail[j]):
                    return True
    return False


def _option_menu(screen):
    """Parse the last numbered terminal menu on `screen` -> [(number_str, label, is_selected)].

    Handles wrapped multi-line option labels at ANY indentation (0, 2, 3, 4+ spaces — e.g. Antigravity's
    long `'Yes, and always allow for commands that start with ...'` options wrapping in tmux/iTerm2),
    optional box-drawing borders (`│`), and stray numbers inside wrapped command previews without
    splitting a `1..4` prompt into a truncated tail like `[('4', 'No, cancel')]`."""
    menus = []
    cur = []            # list of [num_str, label, is_selected]
    gap = []            # non-empty lines since last option in `cur` (wrapped continuations or trailing footer)
    gap_blanks = 0

    def _clean_cont(line):
        s = re.sub(r"^\s*[│┃|]\s*", "", line)
        s = re.sub(r"\s*[│┃|]\s*$", "", s)
        return s.strip()

    def _is_hrule(line):
        s = line.strip()
        if _HRULE.match(s):
            return True
        if len(s) >= 10 and s[0] in "┌└├╭╰" and s[-1] in "┐┘┤╮╯" and _HRULE.match(s[1:-1].strip()):
            return True
        return False

    for ln in (screen or "").splitlines():
        st = ln.strip()
        if not st:
            if cur:
                gap_blanks += 1
            continue
        if _is_hrule(st):
            if cur:
                menus.append(cur)
                cur, gap, gap_blanks = [], [], 0
            continue
        m = OPTION.match(ln)
        if m:
            marked, num_s, label = bool(m.group(1)), m.group(2), m.group(3)
            num = int(num_s)
            if cur:
                prev = int(cur[-1][0])
                if num == prev + 1 and len(gap) <= 8 and gap_blanks <= 2:
                    if gap:
                        extra = " ".join(c for c in (_clean_cont(g) for g in gap) if c)
                        if extra:
                            cur[-1][1] = f"{cur[-1][1]} {extra}"
                    cur.append([num_s, label, marked])
                    gap, gap_blanks = [], 0
                    continue
                if num == 1:
                    menus.append(cur)
                    cur = [[num_s, label, marked]]
                    gap, gap_blanks = [], 0
                    continue
                # Stray non-1, non-sequential number inside a wrapped option (e.g. "12. ..." in command preview)
                if len(gap) < 8:
                    gap.append(ln)
                    continue
                menus.append(cur)
                cur = [[num_s, label, marked]]
                gap, gap_blanks = [], 0
            else:
                cur = [[num_s, label, marked]]
                gap, gap_blanks = [], 0
        elif cur:
            if len(gap) >= 8:
                menus.append(cur)
                cur, gap, gap_blanks = [], [], 0
            else:
                gap.append(ln)
    if cur:
        menus.append(cur)
    if not menus:
        return []
    return [(n, lbl, marked) for n, lbl, marked in menus[-1]]


def options(screen):
    """The numbered options of the last prompt on a terminal screen -> [(number, label)]."""
    return [(n, lbl) for n, lbl, _ in _option_menu(screen)]


def selected_option(screen):
    """0-based index of the currently highlighted option (>, ❯, ›, ▸) in the last numbered menu on `screen`, else 0."""
    for idx, (_n, _lbl, marked) in enumerate(_option_menu(screen)):
        if marked:
            return idx
    return 0


def uses_arrow_nav(screen):
    """True when the terminal menu navigates with arrow keys + Enter rather than instant single-digit selection."""
    s = screen or ""
    return ("↑/↓" in s) or ("Navigate" in s and "esc to cancel" in s.lower()) or ("space to select" in s.lower())


def blocking_prompt(screen):
    """If `screen` shows an interactive startup modal or permission prompt that would eat typed chat text,
    return a short description of it; otherwise None."""
    s = (screen or "").strip()
    if not s or _at_chat_input(s):
        return None
    tail = "\n".join(s.splitlines()[-22:])
    for pat, label in _BLOCKING_PATTERNS:
        m = pat.search(tail)
        if m:
            return label or " ".join(m.group(1).split())[:120]
    opts = options(tail)
    bottom = "\n".join(s.splitlines()[-12:]).lower()
    if (len(opts) >= 2 and opts[0][0] == "1" and opts[1][0] == "2"
            and ("esc to cancel" in bottom or "enter to confirm" in bottom or "enter to submit" in bottom
                 or "esc to exit" in bottom or "↑/↓" in bottom or "allow once" in bottom
                 or "always allow" in bottom or "yes, proceed" in bottom or "no, and tell codex" in bottom)):
        return "an interactive permission or selection prompt"
    return None


def startup_clear_keys(screen):
    """If `screen` shows a known CLI startup dialog (workspace trust or project MCP approval) blocking a freshly opened
    window, return `(label, keys_tuple)` to clear it safely; otherwise None. Never matches tool-execution permission prompts."""
    s = (screen or "").strip()
    if not s or _at_chat_input(s):
        return None
    tail_lines = s.splitlines()[-35:]
    tail = "\n".join(tail_lines)
    low = tail.lower()
    # 1. Claude / CLI workspace trust dialog ("Quick safety check... ❯ No, exit / Yes, I trust this folder")
    if (("quick safety check" in low and "trust" in low)
            or "yes, i trust this folder" in low
            or "do you trust the files in this folder" in low):
        choices = []
        for ln in tail_lines:
            st = ln.strip()
            if not st:
                continue
            cur = st[0] in ("❯", "›", ">")
            body = re.sub(r"^[❯›>]\s*", "", st)
            body = re.sub(r"^\d{1,2}[.)]\s*", "", body).strip().lower()
            if (body.startswith("no, exit") or body.startswith("no, i don")
                    or "yes, i trust" in body or body.startswith("yes, proceed") or body.startswith("trust this folder")):
                choices.append((cur, body))
        if choices:
            cur_idx = next((i for i, (c, _) in enumerate(choices) if c), 0)
            yes_idx = next((i for i, (_, b) in enumerate(choices) if "yes" in b or b.startswith("trust")), None)
            if yes_idx is not None:
                delta = yes_idx - cur_idx
                nav = (("Down",) * delta) if delta > 0 else (("Up",) * (-delta))
                return "workspace trust prompt", nav + ("Enter",)
        return None
    # 2. Claude project MCP server approval dialog (checkbox list with "Enable selected" OR numbered list)
    if (("new mcp server" in low and "found in this project" in low)
            or ("space to select" in low and "enable selected" in low)):
        if "enable selected" in low:
            rows = []
            for ln in tail_lines:
                st = ln.strip()
                if not st:
                    continue
                cur = st[0] in ("❯", "›", ">")
                body = re.sub(r"^[❯›>]\s*", "", st).strip()
                if re.match(r"^\[[✔✓xX ]\]\s+", body) or body.lower().startswith("enable selected"):
                    rows.append((cur, body.lower()))
            if rows:
                cur_idx = next((i for i, (c, _) in enumerate(rows) if c), 0)
                en_idx = next((i for i, (_, b) in enumerate(rows) if b.startswith("enable selected")), None)
                if en_idx is not None:
                    delta = en_idx - cur_idx
                    nav = (("Down",) * delta) if delta > 0 else (("Up",) * (-delta))
                    return "MCP server approval prompt", nav + ("Enter",)
        opts = options(tail)
        if opts:
            cur_idx = selected_option(tail)
            yes_idx = next((i for i, (_n, lbl) in enumerate(opts) if "use this" in lbl.lower()), 0)
            delta = yes_idx - cur_idx
            nav = (("Down",) * delta) if delta > 0 else (("Up",) * (-delta))
            return "MCP server approval prompt", nav + ("Enter",)
    return None


def choose(opts, decision, text=""):
    """-> the option number for allow | always | deny | answer (the option whose label holds the caller's words)."""
    low = [(n, l.lower()) for n, l in opts]
    if decision == "always":
        hit = [n for n, l in low if l.startswith("yes") and ("don't ask" in l or "always" in l or "allow all" in l)]
        if not hit:
            hit = [n for n, l in low if ("always allow" in l or "don't ask" in l or "allow all" in l)
                   and not l.startswith("no")]
    elif decision == "allow":
        hit = [n for n, l in low if l.startswith("yes") and "don't ask" not in l and "always" not in l]
        if not hit:
            hit = [n for n, l in low if any(l.startswith(p) for p in ("allow", "approve", "run", "proceed", "accept"))
                   and "always" not in l and "don't ask" not in l and "all" not in l]
    elif decision == "deny":
        hit = [n for n, l in low if l.startswith("no")]
        if not hit:
            hit = [n for n, l in low if any(l.startswith(p) for p in ("deny", "cancel", "reject", "abort"))]
    else:
        words = (text or "").lower().strip()
        hit = [n for n, l in low if words and (l == words or l.startswith(words) or words in l)]
    return hit[0] if hit else None
