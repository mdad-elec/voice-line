"""A stand-in for a harness CLI in the hand-off tests (voice_line/handoff.py): no model, no seat, no network.

    fake_harness.py claude -p --resume <id> --output-format stream-json --verbose [extra…]   the prompt on stdin
    fake_harness.py codex exec resume <id> --json <prompt>
    fake_harness.py command [args…]                                                              the hand-off text on stdin

Every run appends one JSON line to $FAKE_LOG when it starts and one when it ends: {"event", "argv", "cwd", "text", "at"}, so
a test sees what was run, where, with what text, and whether two runs overlapped. $FAKE_MODE picks the behaviour:

  ok        claude: init (session id as resumed), then a success result after $FAKE_SLEEP s. codex: thread.started,
            turn.started, turn.completed. command: exit 0.
  error     claude: init, then an error result ("error_during_execution", is_error) and exit 1. codex: turn.failed.
            command: "gateway not reachable" on stderr, exit 3.
  missing   claude: "No conversation found with session ID: <id>" on stderr, nothing on stdout, exit 1.
  copy      claude: init under ANOTHER session id (a copy), then success.
  silent    no output for $FAKE_SLEEP s, then exit 0.
$FAKE_RECORD: a session-record file; claude and command runs append the prompt row there, as Claude Code does.
"""
import json
import os
import sys
import time


def log(event, **kw):
    path = os.environ.get("FAKE_LOG")
    if path:
        with open(path, "a") as f:
            f.write(json.dumps(dict(event=event, argv=sys.argv[1:], cwd=os.getcwd(), at=time.time(), **kw)) + "\n")


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def record(text):
    path = os.environ.get("FAKE_RECORD")
    if path:
        with open(path, "a") as f:
            f.write(json.dumps({"type": "user", "timestamp": "2026-01-01T00:00:00.000Z", "isSidechain": False,
                                "message": {"role": "user", "content": text}}) + "\n")


def main():
    mode, nap = os.environ.get("FAKE_MODE", "ok"), float(os.environ.get("FAKE_SLEEP", "0"))
    kind, args = sys.argv[1], sys.argv[2:]
    text = args[-1] if kind == "codex" else sys.stdin.read()
    log("start", text=text)
    rc = 0
    if mode == "silent":
        time.sleep(nap)
    elif kind == "claude":
        sid = args[args.index("--resume") + 1]
        if mode == "missing":
            sys.stderr.write(f"No conversation found with session ID: {sid}\n")
            rc = 1
        else:
            out({"type": "system", "subtype": "init", "session_id": "99999999-0000-4000-8000-000000000009" if mode == "copy" else sid})
            record(text)
            time.sleep(nap)
            if mode == "error":
                out({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "the model is overloaded",
                     "session_id": sid})
                rc = 1
            else:
                out({"type": "result", "subtype": "success", "is_error": False, "result": "done", "session_id": sid})
    elif kind == "codex":
        sid = args[args.index("resume") + 1]
        out({"type": "thread.started", "thread_id": sid})
        out({"type": "turn.started"})
        time.sleep(nap)
        if mode == "error":
            out({"type": "turn.failed", "error": {"message": "stream disconnected before completion"}})
            rc = 1
        else:
            out({"type": "turn.completed", "usage": {}})
    else:
        if mode == "error":
            sys.stderr.write("connecting…\ngateway not reachable\n")
            rc = 3
        else:
            record(text)
            time.sleep(nap)
    log("end", rc=rc)
    sys.exit(rc)


if __name__ == "__main__":
    main()
