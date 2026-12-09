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
STALE_S = 6 * 3600          # older than this, an open call is a dead process, not a prompt
INSTANT = {"Edit", "MultiEdit", "Write", "NotebookEdit", "Read", "Glob", "Grep", "WebFetch", "WebSearch", "apply_patch"}
SKIPS = {"bypassPermissions", "bypass", "danger-full-access", "yolo", "dontAsk"}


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


def pending(evs, now, permission="", status=""):
    """`status`: the CLI's own word for a terminal session when it has one (Claude Code's registry: busy, idle, waiting).
    "waiting" is the CLI saying it shows a prompt; busy or idle say it does not; without one, the transcript decides."""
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
    quiet = now - max(t["last"], tool["at"])
    if (permission or "") in SKIPS or quiet < WAIT_S:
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


OPTION = re.compile(r"^\s*(?:[❯›>]\s*)?(\d{1,2})[.)]\s+(\S.*?)\s*$")


def options(screen):
    """The numbered options of the last prompt on a terminal screen -> [(number, label)]."""
    block, out = [], []
    for ln in (screen or "").splitlines():
        m = OPTION.match(ln)
        if m:
            block.append((m.group(1), m.group(2)))
        elif block and ln.strip() and not ln.startswith(" " * 4):
            out, block = block, []
    return block or out


def choose(opts, decision, text=""):
    """-> the option number for allow | always | deny | answer (the option whose label holds the caller's words)."""
    low = [(n, l.lower()) for n, l in opts]
    if decision == "always":
        hit = [n for n, l in low if l.startswith("yes") and ("don't ask" in l or "always" in l or "allow all" in l)]
    elif decision == "allow":
        hit = [n for n, l in low if l.startswith("yes") and "don't ask" not in l and "always" not in l]
    elif decision == "deny":
        hit = [n for n, l in low if l.startswith("no")]
    else:
        words = (text or "").lower().strip()
        hit = [n for n, l in low if words and (l == words or l.startswith(words) or words in l)]
    return hit[0] if hit else None
