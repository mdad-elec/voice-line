"""What both rivals get, identical: the instructions, two tools on the working session, and a follower of the session's
record for the framework's own "long-running tool" progress channel (LiveKit: RunContext.update; Pipecat:
result_callback(is_final=False)) and for proactive speech when the session finishes work no tool is waiting on.

Tools (the framework decides how they run; these are the bodies):
  send_to_session(message)  pass a request, change, stop or question to the working session (codex queue, as our line)
  check_session()           what the session is doing now / did last (from its record)
"""
from __future__ import annotations

import asyncio
import os
import time

import session_door as door

THREAD = os.environ.get("WS_ID", "")

INSTRUCTIONS = """You are the caller's voice on a phone call to their own coding session: the coding agent that works in
their project on their computer. The caller cannot see a screen. You are their eyes and hands on that session.

How you speak: like a person on the phone. One short sentence, two at most. No lists, no markdown, no code, no file paths
read out, no long numbers. Never invent progress or results: say only what a tool result or session update shows.

Your hands: send_to_session(message). Use it whenever the caller asks for any work, change, fix, test run, commit, stop,
change of plan, or anything the session must do or answer from its own history. Write the message as the caller's
request in clear words, keeping every detail they gave (names, numbers, constraints). One call per request. Then tell
the caller briefly that it is passed on. If the caller says stop or changes the plan, send that at once.

Your eyes: check_session(). Use it when the caller asks what is happening, what finished, whether tests passed, or how
far along the work is. Answer from its result.

Session updates and results arrive as notes. When one arrives, tell the caller what they would want to know (finished,
failed, result, needs a decision) in one or two sentences; otherwise say nothing (empty say).

Questions about earlier work that check_session does not answer: ask the session with send_to_session and tell the caller
you will report back when it answers."""

TOOLS = [
    {"name": "send_to_session",
     "description": "Pass the caller's request, change of plan, stop, or question to the coding session. Returns at once; "
                    "the session's progress and result come back later as updates.",
     "parameters": {"type": "object", "properties": {"message": {"type": "string", "description": "the request in clear words"}},
                    "required": ["message"]}},
    {"name": "check_session",
     "description": "What the coding session is doing now and what it did last (its latest step, last command result, "
                    "last finished message).",
     "parameters": {"type": "object", "properties": {}, "required": []}},
]

PREFIX = "(phone call) "


def send(message: str, follow_it: bool = True) -> str:
    """Post; with follow_it the turn is marked as followed by a tool at once (before it can end), so the proactive
    watcher leaves it to the tool."""
    if follow_it:
        FOLLOWING.add(PREFIX + (message or "").strip())
    # busy is read BEFORE posting: read after, an idle session that already started on this very message looked busy
    was_busy = door.busy(door.events(THREAD))
    ok, err = door.post(THREAD, PREFIX + (message or "").strip())
    if not ok:
        return f"Could not pass it on: {err}"
    return "Passed on. The session " + ("is busy with earlier work and will take it when that turn ends." if was_busy
                                         else "is starting on it now.")


def check() -> str:
    return door.status(THREAD)


def describe_step(e) -> str:
    if e["kind"] == "step" and e.get("cmds"):
        return "The session is running: " + "; ".join(e["cmds"])[:200]
    if e["kind"] == "cmd_done":
        return f"A command finished (exit {e['exit']}): {e['cmd'][:120]}; output end: {e['out'][-200:]}"
    if e["kind"] == "said":
        return "The session wrote: " + e["text"][:300]
    return ""


FOLLOWING: set = set()      # the messages (as posted) a running tool in this process is following


def _turns(evs):
    """[(turn_start_event, user_text, [events in the turn], turn_end_event|None)]"""
    out, cur = [], None
    for e in evs:
        if e["kind"] == "turn_start":
            cur = [e, None, [], None]
            out.append(cur)
        elif cur is not None:
            if e["kind"] == "user" and cur[1] is None:
                cur[1] = e["text"]
            elif e["kind"] == "turn_end":
                cur[3] = e
                cur = None
            else:
                cur[2].append(e)
    return out


async def follow(message: str, progress_every_s: float = 15.0, poll_s: float = 0.5, deadline_s: float = 900.0):
    """Async generator over the session turn that took `message` (as posted by send()): yields ("progress", text) at most
    every `progress_every_s` while it runs, then ("final", text) when it ends."""
    posted = PREFIX + (message or "").strip()
    FOLLOWING.add(posted)
    try:
        seen, last_prog, t_end = 0, time.time(), time.time() + deadline_s
        while time.time() < t_end:
            mine = [t for t in _turns(door.events(THREAD)) if t[1] and t[1].strip() == posted]
            if mine:
                start, _, inner, end = mine[-1]
                new, seen = inner[seen:], len(inner)
                for e in new:
                    if time.time() - last_prog >= progress_every_s:
                        d = describe_step(e)
                        if d:
                            last_prog = time.time()
                            yield "progress", d
                if end is not None:
                    yield "final", "The session finished. Its final message: " + (end.get("last") or "")[:600]
                    return
            await asyncio.sleep(poll_s)
        yield "final", "No result from the session within the wait."
    finally:
        FOLLOWING.discard(posted)


async def watch_unclaimed(on_done, poll_s: float = 0.5):
    """Proactive path for session work no tool is following (work started at the keyboard, or a request from an earlier
    call): awaits `on_done(text)` for every turn that ends after this watcher started."""
    t0 = time.time()
    done = set()
    while True:
        for start, user, _, end in _turns(door.events(THREAD)):
            if end is None or end["t"] <= t0 or end["turn"] in done:
                continue
            done.add(end["turn"])
            if (user or "").strip() not in FOLLOWING:
                await on_done("The session finished work" + (f" on: {user[:200]}" if user else "") +
                              ". Its final message: " + (end.get("last") or "")[:600])
        await asyncio.sleep(poll_s)
