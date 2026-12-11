"""A stand-in for `claude -p --resume … --fork-session` in tests: the same stream-json in and out, no model, no seat.

Each user turn is answered from a script: the reply text is streamed as text deltas, a few characters at a time. Words in the
user's message choose the reply:
  "flag"     the fork answers and ends its reply with the tag [flag: do]
  "script: …" the reply is exactly the rest of that line (tags and all), streamed 6 characters at a time
  "toolfirst" a tool call (Read) comes before the reply's text
  "checkfirst" a short opening line ("Let me check.", no space after it, as the model writes it) ends its text block, then a
             slow tool call (1 s), then the answer in a second message, as Claude Code streams a turn that uses a tool
An update (it starts "(at the computer, since the last update") is answered like the instruction it carries: a fact the
fork wrote that is for the caller ("… passed", or "Done: …", or a hand-off that "did not go through") is spoken unless one of the phone seat's own sentences placed beside
the update already holds it; with nothing new, [silent].
  "silent"   the fork's turn has no text at all
  "long"     a long reply streamed slowly (for the interrupt test)
An interrupt control message stops the reply in flight; its turn ends with subtype "interrupted"; the next message is answered.

FAKE_FORK_RESAY=1 (the repeat replay): the stand-in behaves as the harshest re-sayer. Whatever a call note or the
list beside an update tells it the caller did not hear (cut, not said, or an answer that never sounded) it says again, before its
own reply. FAKE_FORK_PICKUP_WAIT / FAKE_FORK_UPDATE_WAIT: seconds the pick-up / an update waits before its first word (an
interrupt ends it with no text, as a real first turn interrupted before its first token).
FAKE_FORK_START_NOTICES=1: as a real fork does at start, Claude Code queues into the first turn task notices about the PARENT's
background agent and shells (status failed / stopped, "didn't finish before the previous session ended"); they are also put
out as user messages. The stand-in reads them as the harshest reader: unless the pick-up note says such notices are about its
own new process, its pick-up reports them as the work having stopped.
FAKE_FORK_TRANSCRIPT=path: each reply is appended there whole, as Claude Code writes the copy's own record (notes and all).
"""
import re
import json
import os
import sys
import threading
import time

out_lock = threading.Lock()
interrupted = threading.Event()
turn_done = threading.Event()
turn_done.set()


def emit(obj):
    with out_lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def _norm(t):
    return " ".join("".join(c for c in t.lower() if c.isalnum() or c.isspace()).split())


def update_reply(text):
    facts = [ln.split("wrote: ", 1)[1] for ln in text.splitlines() if "] wrote: " in ln]
    facts += ["Done: " + ln.split("] ", 1)[1] for ln in text.splitlines() if "did not go through" in ln and "] " in ln]
    beside = _norm(" ".join(ln.split("«", 1)[1] for ln in text.splitlines() if ln.startswith("- ") and "«" in ln))
    new = []
    for f in facts:
        f = f[len("Done: "):] if f.startswith("Done: ") else (f if "passed" in f.lower() else None)
        if f and _norm(f) not in beside:
            new.append(f[0].upper() + f[1:].rstrip(".") + ".")
    return " ".join(new) or "[silent]"


replies = {}                    # (FAKE_FORK_RESAY) the caller's words -> my own reply to them, to answer again when told it never sounded
_CUT = re.compile(r"\(call note: the caller cut me off\. Of my reply the caller heard: «.*?»\. The caller did not hear: «(.*?)»\.\)")
_NEVER = re.compile(r"\(call note: these sentences of mine were never said: «(.*?)»\.?\)")
_UNANSWERED = re.compile(r"before this I heard «(.*?)» and my answer to it never sounded")
_BESIDE_UNHEARD = re.compile(r"^- (?:cut, not heard|not said): «(.*)»$", re.M)


def resay(text):
    """FAKE_FORK_RESAY: what I am told the caller did not hear, said again (once each, in order)."""
    out = []
    for m in _UNANSWERED.finditer(text):
        out += [r for k, r in replies.items() if k and k in m.group(1)]
    out += _CUT.findall(text) + _NEVER.findall(text) + _BESIDE_UNHEARD.findall(text)
    seen, keep = set(), []
    for x in out:
        if x and x not in seen:
            seen.add(x)
            keep.append(x)
    return " ".join(keep)


def _wait(env):
    """Seconds by the clock, not a count of sleeps: a short sleep on a loaded machine (a macOS CI runner) lasts much longer."""
    until = time.monotonic() + float(os.environ.get(env) or 0)
    while time.monotonic() < until:
        if interrupted.is_set():
            return
        time.sleep(0.01)


NOTICES = [
    "<task-notification>\n<task-id>example-agent-1</task-id>\n<status>failed</status>\n<summary>Background agent \"Run the "
    "checks\" didn't finish before the previous session ended</summary>\n<note>It was running when the previous Claude Code "
    "process exited and did not complete. Its in-process state was lost.</note>\n</task-notification>",
    "<task-notification>\n<task-id>example-shell-1</task-id>\n<task-id>example-shell-2</task-id>\n<status>stopped</status>\n<summary>2 "
    "background shell command tasks didn't finish before the previous session ended.</summary>\n<note>They have been marked "
    "stopped.</note>\n</task-notification>",
]
STOPPED = "The work stopped because the session restarted."      # (what a reader that believes the notices says)
start_notices = []              # (FAKE_FORK_START_NOTICES) queued into my first turn


def _text_block(text):
    emit({"type": "stream_event", "event": {"type": "message_start"}})
    emit({"type": "stream_event", "event": {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}})
    for i in range(0, len(text), 6):
        emit({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                                 "delta": {"type": "text_delta", "text": text[i:i + 6]}}})
        time.sleep(0.005)
    emit({"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}})


def _check_first():
    _text_block("Let me check.")
    emit({"type": "stream_event", "event": {"type": "content_block_start", "index": 1,
                                             "content_block": {"type": "tool_use", "name": "Read", "input": {}}}})
    emit({"type": "stream_event", "event": {"type": "content_block_stop", "index": 1}})
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "Let me check."},
                                                      {"type": "tool_use", "name": "Read", "input": {"file_path": "/x/y"}}]}})
    time.sleep(1.0)                                 # (the slow tool)
    emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}})
    _text_block("Two sessions are running.")
    emit({"type": "result", "subtype": "success", "result": "Two sessions are running.", "usage": {}})
    turn_done.set()


def answer(text):
    interrupted.clear()
    notices = list(start_notices)
    start_notices.clear()
    low = text.split("(phone rule:")[0].lower()     # (the rule attached to the caller's words is not the caller's words)
    low = "\n".join(x for x in low.splitlines() if not x.startswith("(call note: before this") and not x.startswith("(call note: the caller cut")
                    and not x.startswith("(call note: these sentences"))
    script = next((ln.split("script:", 1)[1].strip() for ln in reversed(text.split("(phone rule:")[0].splitlines())
                   if "script:" in ln and not ln.startswith("(")), None)
    if "take this call over" in low:     # (a fallback talker taking a call over: copy.fallback)
        reply = "I switched talkers. On it."
        _text_block(reply)
        emit({"type": "result", "subtype": "success", "num_turns": 1, "result": reply, "usage": {}})
        return
    if "hitlimit" in low:                # (the provider's usage limit, as `claude -p` ends such a turn)
        emit({"type": "result", "subtype": "success", "is_error": True, "num_turns": 1,
              "result": "Claude AI usage limit reached|1800000000", "usage": {}})
        return
    if "thinksfirst" in low:       # (thinking streams before the reply, as Claude puts it out with thinking on)
        for piece in ("I should read ", "the open pull requests first."):
            emit({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                                     "delta": {"type": "thinking_delta", "thinking": piece}}})
    if "checkfirst" in low:
        _check_first()
        return
    if "toolnow" in low:          # (a tool call before any word, a slow tool, then the reply starting with its own "On it.")
        emit({"type": "stream_event", "event": {"type": "message_start"}})
        emit({"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                                 "content_block": {"type": "tool_use", "name": "mcp__sessions__send_message", "input": {}}}})
        emit({"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}})
        emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "mcp__sessions__send_message", "input": {}}]}})
        time.sleep(1.0)
        emit({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "sent"}]}})
        _text_block("On it. I sent that to the build.")
        emit({"type": "result", "subtype": "success", "result": "On it. I sent that to the build.", "usage": {}})
        turn_done.set()
        return
    if "toolfirst" in low:
        emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "/x/y"}}]}})
        time.sleep(0.05)
    if script is not None:
        reply, step = script, 0.005
    elif low.startswith("(at the computer, since the last update"):
        _wait("FAKE_FORK_UPDATE_WAIT")
        reply, step = update_reply(text), 0.005
    elif "the call has started" in low:
        _wait("FAKE_FORK_PICKUP_WAIT")
        reply, step = ("", 0.0) if interrupted.is_set() else ("Hello. Here is what is new.", 0.05)
        if notices and not interrupted.is_set() and "is about my own new process" not in text:
            reply = "Hello. " + STOPPED
        if os.environ.get("FAKE_FORK_TOOL"):
            emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "/x/y"}}]}})
    elif "hangs" in low:                 # (goes silent mid-turn without dying: no output of any kind)
        time.sleep(600)
        return
    elif "silent" in low:
        reply, step = "", 0.0
    elif "slow" in low:                  # (a reply that comes late, like Codex's whole messages)
        until = time.monotonic() + 1.0
        while time.monotonic() < until and not interrupted.is_set():
            time.sleep(0.01)
        reply, step = "Here is the slow answer.", 0.005
    elif "long" in low:
        reply, step = ("This is a long answer. " * 40).strip(), 0.03
    elif "flag" in low:
        reply, step = "I have passed that on. It is being looked at now. [flag: do]", 0.005
    else:
        reply, step = "I heard you. Here is my answer.", 0.005
    if os.environ.get("FAKE_FORK_RESAY") and not interrupted.is_set():
        if script is not None and not low.startswith("(at the computer"):
            replies[script] = reply
        again = resay(text)
        if again:
            reply = again + ("" if reply.strip() == "[silent]" else " " + reply)
    emit({"type": "stream_event", "event": {"type": "message_start"}})
    sub = "interrupted" if interrupted.is_set() else "success"
    for i in range(0, len(reply), 6):
        if interrupted.is_set():
            sub = "interrupted"
            break
        emit({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": reply[i:i + 6]}}})
        time.sleep(step)
    # (usage as Claude reports it, from the sizes of what it got and said: the call's numbers show it; no seat is used)
    usage = {"input_tokens": len(text) // 4, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0,
             "output_tokens": len(reply) // 4}
    if os.environ.get("FAKE_FORK_TRANSCRIPT"):
        with open(os.environ["FAKE_FORK_TRANSCRIPT"], "a") as f:
            f.write(json.dumps({"reply": reply, "subtype": sub}) + "\n")
    emit({"type": "result", "subtype": sub, "result": reply if sub == "success" else "", "usage": usage})
    turn_done.set()


def main():
    emit({"type": "system", "subtype": "init", "session_id": "fake-fork"})
    # (a real fork replays its parent's state at start and emits empty results, num_turns 0, before any turn of ours)
    emit({"type": "result", "subtype": "success", "num_turns": 0, "result": "", "usage": {}})
    if os.environ.get("FAKE_FORK_START_NOTICES"):
        start_notices.extend(NOTICES)
        for n in NOTICES:
            emit({"type": "user", "origin": {"kind": "task-notification"}, "message": {"role": "user", "content": n}})
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("type") == "control_request" and (m.get("request") or {}).get("subtype") == "interrupt":
            interrupted.set()
            continue
        if m.get("type") == "user":
            if os.environ.get("FAKE_FORK_LOG"):
                with open(os.environ["FAKE_FORK_LOG"], "a") as f:
                    f.write(json.dumps({"at": time.time(), "content": m["message"]["content"]}) + "\n")
            turn_done.wait(10)
            turn_done.clear()
            threading.Thread(target=answer, args=(m["message"]["content"],), daemon=True).start()


if __name__ == "__main__":
    main()
