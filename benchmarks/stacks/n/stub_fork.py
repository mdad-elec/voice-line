"""The voice line's brain for the comparison: a stand-in for the copy's process (`claude -p ... --input-format stream-json
--output-format stream-json --include-partial-messages`), speaking the same stream-json, driven by the shared stub brain
(common/stub_brain.py). It plugs into the line through the line's own test seam for a talker command
(test.talker_command, set by stacks/n/run.sh); nothing in the line's code is changed. No model is called.

Messages: the pick-up note ("the call has started") gets the pick-up reply; an update ("(at the computer, since the last
update") gets [silent]; anything else is the caller's words: the reply. An interrupt control message stops the reply in flight.
"""
import json
import pathlib
import sys
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "common"))
import stub_brain as SB  # noqa: E402

out_lock = threading.Lock()
interrupted = threading.Event()
turn_done = threading.Event()
turn_done.set()


def emit(obj):
    with out_lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def caller_words(text):
    """What the line handed the brain as the caller's words: the message minus its rule, notes, head line and alternative readings."""
    body = text.split("(phone rule:")[0]
    keep = [ln for ln in body.splitlines() if ln.strip() and not ln.startswith("(call note") and not ln.startswith("[")
            and not ln.startswith("(second reading:")]
    return " ".join(keep).strip()


def answer(text):
    interrupted.clear()
    if "the call has started" in text:
        kind = "pickup"
        SB.log("pickup", "", "n")
    elif text.startswith("(at the computer, since the last update"):
        kind = "silent"
        SB.log("other", "update", "n")
    else:
        kind = "turn"
        SB.log("turn", caller_words(text), "n", {"raw_chars": len(text)})
    emit({"type": "stream_event", "event": {"type": "message_start"}})
    sub = "success"
    if kind == "silent":
        emit({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "[silent]"}}})
    else:
        for tok in SB.stream(kind, interrupted):
            emit({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": tok}}})
        if interrupted.is_set():
            sub = "interrupted"
    emit({"type": "result", "subtype": sub, "num_turns": 1, "result": "", "usage": {}})
    turn_done.set()


def main():
    emit({"type": "system", "subtype": "init", "session_id": "stub-brain"})
    emit({"type": "result", "subtype": "success", "num_turns": 0, "result": "", "usage": {}})
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if m.get("type") == "control_request" and (m.get("request") or {}).get("subtype") == "interrupt":
            interrupted.set()
            continue
        if m.get("type") == "user":
            turn_done.wait(30)
            turn_done.clear()
            c = m["message"]["content"]
            threading.Thread(target=answer, args=(c if isinstance(c, str) else json.dumps(c),), daemon=True).start()


if __name__ == "__main__":
    main()
