"""The rivals' door into the working session, and the one reader of a working session's record for everything else
(the rivals' tools, the scorer). Same primitives as our line's Codex door, so the comparison is about the voice layer:

  post(text)   `codex queue --thread <id> --message <text>` (exactly what voice_line.providers.codex.CodexDoor.post runs).
               An idle session takes it at once; a busy one at the end of its current turn (Codex 0.170, checked).
  status()     what the session is doing and did last, read from its rollout file (the record our line's follower reads).
  events()     the rollout as a list of plain facts with wall-clock times (epoch seconds).

The working session runs as Codex's own interactive TUI under the benchmark's own Codex home (GOAL_HOME), never the
user's. Nothing here can reach any other session: the thread id is always one this benchmark made.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import pathlib
import re
import subprocess

GOAL = pathlib.Path(__file__).resolve().parents[1]
# The benchmark's own Codex home (HOME for every Codex process of a run; harness/setup_home.sh makes it). Never your own.
GOAL_HOME = pathlib.Path(os.environ.get("GOAL_HOME", str(GOAL / "home")))
CODEX = os.environ.get("CODEX", "codex")


def env():
    e = dict(os.environ)
    e["HOME"] = str(GOAL_HOME)
    return e


def rollout(thread_id, home=None):
    hits = sorted((pathlib.Path(home or GOAL_HOME) / ".codex/sessions").glob(f"*/*/*/rollout-*-{thread_id}.jsonl"))
    return hits[-1] if hits else None


def ts(s):
    return _dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _text(content):
    return "\n".join(c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") in ("output_text", "input_text"))


_CMD = re.compile(r'cmd:\s*"((?:[^"\\]|\\.)*)"')


def events(thread_id, path=None):
    """The rollout as facts: dicts with t (epoch s), kind and fields.
    kinds: turn_start(turn, trigger) | user(text) | step(cmds: [str], call) | cmd_done(cmd, exit, out, secs) |
           said(text) | turn_end(turn, last) | compacted"""
    path = path or rollout(thread_id)
    out = []
    if not path or not pathlib.Path(path).exists():
        return out
    with open(path, "rb") as f:
        for raw in f:
            try:
                r = json.loads(raw)
            except ValueError:
                continue
            p = r.get("payload") or {}
            t = r.get("timestamp")
            if not t:
                continue
            t = ts(t)
            typ, k = r.get("type"), p.get("type")
            if typ == "event_msg" and k == "task_started":
                out.append({"t": t, "kind": "turn_start", "turn": p.get("turn_id"),
                            "trigger": (p.get("turn_attribution") or {}).get("turn_trigger")})
            elif typ == "event_msg" and k == "task_complete":
                out.append({"t": t, "kind": "turn_end", "turn": p.get("turn_id"), "last": p.get("last_agent_message") or ""})
            elif typ == "event_msg" and k in ("context_compacted", "compacted"):
                out.append({"t": t, "kind": "compacted"})
            elif typ == "compacted":
                out.append({"t": t, "kind": "compacted"})
            elif typ == "response_item" and k == "message" and p.get("role") == "user":
                x = _text(p.get("content"))
                if x and not x.startswith("<environment_context") and not x.startswith("<"):
                    out.append({"t": t, "kind": "user", "text": x})
            elif typ == "response_item" and k == "message" and p.get("role") == "assistant":
                x = _text(p.get("content"))
                if x:
                    out.append({"t": t, "kind": "said", "text": x})
            elif typ == "response_item" and k in ("custom_tool_call", "function_call"):
                inp = p.get("input") if k == "custom_tool_call" else p.get("arguments")
                inp = inp if isinstance(inp, str) else json.dumps(inp)
                cmds = [bytes(m, "utf-8").decode("unicode_escape", "ignore") for m in _CMD.findall(inp or "")]
                if not cmds and k == "function_call":
                    try:
                        a = json.loads(inp)
                        c = a.get("cmd") or a.get("command")
                        cmds = [c if isinstance(c, str) else " ".join(c)] if c else []
                    except (ValueError, AttributeError):
                        pass
                out.append({"t": t, "kind": "step", "name": p.get("name"), "cmds": cmds, "input": (inp or "")[:400]})
            elif typ == "event_msg" and k == "item_completed" and (p.get("item") or {}).get("type") == "CommandExecution":
                it = p["item"]
                cmd = it.get("command")
                cmd = cmd[-1] if isinstance(cmd, list) and cmd else str(cmd)
                d = it.get("duration") or {}
                out.append({"t": t, "kind": "cmd_done", "cmd": cmd, "exit": it.get("exit_code"),
                            "out": (it.get("aggregated_output") or "")[-1500:], "secs": d.get("secs")})
    return out


def busy(evs):
    """Is a turn running at the end of these events?"""
    state = False
    for e in evs:
        if e["kind"] == "turn_start":
            state = True
        elif e["kind"] == "turn_end":
            state = False
    return state


def _ago(t, now):
    s = max(0, int(now - t))
    return f"{s} s ago" if s < 120 else f"{s // 60} min ago"


def status(thread_id, now=None, limit=900):
    """A short plain-text account of the session's real state, for a voice agent's tool result."""
    import time
    now = now or time.time()
    evs = events(thread_id)
    if not evs:
        return "No session record found."
    lines = []
    running = busy(evs)
    last_user = next((e for e in reversed(evs) if e["kind"] == "user"), None)
    last_end = next((e for e in reversed(evs) if e["kind"] == "turn_end"), None)
    if running:
        start = next(e for e in reversed(evs) if e["kind"] == "turn_start")
        lines.append(f"The session is WORKING now (turn started {_ago(start['t'], now)}).")
        if last_user:
            lines.append(f"Its current request: {last_user['text'][:240]}")
        step = next((e for e in reversed(evs) if e["kind"] == "step" and e["t"] >= start["t"]), None)
        done = [e for e in evs if e["kind"] == "cmd_done" and e["t"] >= start["t"]]
        if step:
            lines.append(f"Latest step ({_ago(step['t'], now)}): runs " + "; ".join(step["cmds"])[:240] if step["cmds"] else
                         f"Latest step ({_ago(step['t'], now)}): {step['input'][:200]}")
        if done:
            d = done[-1]
            lines.append(f"Last finished command: {d['cmd'][:120]} (exit {d['exit']}), output end: {d['out'][-240:]}")
    else:
        lines.append("The session is IDLE (not working).")
    if last_end:
        lines.append(f"Last finished turn ({_ago(last_end['t'], now)}), its final message: {last_end['last'][:400]}")
    return "\n".join(lines)[:limit]


def post(thread_id, text):
    r = subprocess.run([CODEX, "queue", "--thread", thread_id, "--message", text], stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=60, env=env())
    return r.returncode == 0, (r.stderr or r.stdout).strip()[-200:]
