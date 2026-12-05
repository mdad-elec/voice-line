"""A stand-in for the four coding CLIs, headless, in tests: their output formats as documented, no model, no seat.

    fake_cli.py <claude|codex|opencode|agy> <the CLI's own arguments ...>

The prompt chooses the turn:
  "slow"   the turn runs ~8 s (Claude Code: messages written meanwhile are answered as steered; an interrupt ends it)
  "fail"   the process exits 3 with an error on stderr, no end event
  "hang"   no output at all for 30 s
  else     one message "echo: <prompt>", one tool call, then the turn's end
Each run appends its argv (and what it took in) to $FAKE_CLI_LOG, one JSON line. Subcommands that list or queue answer
from $FAKE_CLI_DATA (JSON) or with nothing."""
import json
import os
import signal
import sys
import threading
import time
import uuid

KIND, ARGS = sys.argv[1], sys.argv[2:]
STOP = threading.Event()


def log(**kw):
    path = os.environ.get("FAKE_CLI_LOG")
    if path:
        with open(path, "a") as f:
            f.write(json.dumps(dict(kind=KIND, argv=ARGS, pid=os.getpid(), **kw)) + "\n")


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def opt(name):
    return ARGS[ARGS.index(name) + 1] if name in ARGS else None


def on_sigint(*_):
    STOP.set()


signal.signal(signal.SIGINT, on_sigint)


def turn_wait(secs=8.0):
    """A slow turn: wait, ended early by an interrupt."""
    return STOP.wait(secs)


def claude():
    sid = opt("--session-id") or opt("--resume") or str(uuid.uuid4())
    if "--fork-session" in ARGS:
        sid = str(uuid.uuid4())
    lines = iter(sys.stdin.readline, "")
    first = json.loads(next(lines))
    prompt = first["message"]["content"]
    log(prompt=prompt)
    out({"type": "system", "subtype": "init", "session_id": sid, "model": opt("--model") or "fake"})
    if "fail" in prompt:
        sys.stderr.write("boom: the fake failed\n")
        sys.exit(3)
    if "hang" in prompt:
        time.sleep(30)
    if "slow" in prompt:
        out({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}})
        steered, cut = [], threading.Event()

        def take():
            for raw in lines:
                msg = json.loads(raw)
                if msg.get("type") == "user":
                    steered.append(msg["message"]["content"])
                    log(steer=msg["message"]["content"])
                elif msg.get("type") == "control_request":
                    req = msg["request"]
                    log(control=req)
                    if req["subtype"] == "interrupt":
                        cut.set()
                    out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"]}})
        taker = threading.Thread(target=take, daemon=True)
        taker.start()
        t0 = time.monotonic()
        while time.monotonic() - t0 < 8 and not cut.is_set() and not STOP.is_set():
            time.sleep(0.05)
        if cut.is_set() or STOP.is_set():
            out({"type": "result", "subtype": "error_during_execution", "is_error": True})
        else:
            text = "slow done" + "".join(f" steered: {s}" for s in steered)
            out({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
            out({"type": "result", "subtype": "success", "is_error": False, "result": text})
        taker.join()            # (until stdin is closed)
        return
    else:
        out({"type": "assistant", "message": {"content": [{"type": "text", "text": f"echo: {prompt}"},
                                                          {"type": "tool_use", "name": "Read", "input": {}}]}})
        out({"type": "result", "subtype": "success", "is_error": False, "result": f"echo: {prompt}"})
    for _ in lines:             # (stdin open: wait until it is closed)
        pass


def codex():
    if ARGS[:1] == ["queue"]:
        log(queue=opt("--message"), thread=opt("--thread"))
        return
    if ARGS[:2] == ["debug", "models"]:
        print("gpt-small\ngpt-big")
        return
    prompt = sys.stdin.read() if ARGS[-1] == "-" else ARGS[-1]
    log(prompt=prompt)
    if "resume" in ARGS[:2]:
        sid = ARGS[ARGS.index("-") - 1]
    else:
        sid = str(uuid.uuid4())
    out({"type": "thread.started", "thread_id": sid})
    out({"type": "turn.started"})
    if "fail" in prompt:
        sys.stderr.write("boom: the fake failed\n")
        sys.exit(3)
    if "hang" in prompt:
        time.sleep(30)
    out({"type": "item.started", "item": {"id": "c1", "type": "command_execution", "command": "ls"}})
    if "slow" in prompt and turn_wait():
        sys.exit(130)
    out({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": f"echo: {prompt}"}})
    out({"type": "turn.completed", "usage": {}})


def opencode():
    if ARGS[:2] == ["session", "list"]:
        print(os.environ.get("FAKE_CLI_DATA", "[]"))
        return
    if ARGS[:1] == ["models"]:
        print("prov/small\nprov/big")
        return
    prompt = ARGS[ARGS.index("--") + 1]
    log(prompt=prompt)
    sid = opt("--session") or f"ses_{uuid.uuid4().hex[:20]}"
    if "--fork" in ARGS:
        sid = f"ses_{uuid.uuid4().hex[:20]}"
    out({"type": "step_start", "sessionID": sid, "part": {"type": "step-start"}})
    if "fail" in prompt:
        sys.stderr.write("boom: the fake failed\n")
        sys.exit(3)
    out({"type": "tool_use", "sessionID": sid, "part": {"type": "tool", "tool": "bash"}})
    if "slow" in prompt and turn_wait():
        sys.exit(130)
    out({"type": "text", "sessionID": sid, "part": {"type": "text", "text": f"echo: {prompt}"}})
    out({"type": "step_finish", "sessionID": sid, "part": {"type": "step-finish", "reason": "stop"}})


def agy():
    if ARGS[:2] == ["conversations", "list"]:
        print(os.environ.get("FAKE_CLI_DATA", "Saved conversations: 0 (total 0 B)"))
        return
    prompt = opt("-p")
    log(prompt=prompt)
    sid = opt("--conversation") or str(uuid.uuid4())
    out({"event": "init", "conversation_id": sid, "init": {"cwd": os.getcwd(), "permission_mode": "request-review"}})
    if "fail" in prompt:
        out({"event": "result", "result": {"conversation_id": sid, "status": "ERROR", "error": "the fake failed"}})
        sys.exit(1)
    out({"event": "step_update", "step_update": {"conversation_id": sid, "step_index": 1, "state": "DONE",
                                                 "step_type": "tool", "tool_name": "run_command"}})
    if "slow" in prompt and turn_wait():
        out({"event": "result", "result": {"conversation_id": sid, "status": "INTERRUPTED", "response": ""}})
        return
    for piece in ("echo: ", prompt):
        out({"event": "step_update", "step_update": {"conversation_id": sid, "step_index": 2, "state": "ACTIVE",
                                                     "step_type": "agent_response", "text_delta": piece}})
    out({"event": "step_update", "step_update": {"conversation_id": sid, "step_index": 2, "state": "DONE",
                                                 "step_type": "agent_response", "text_delta": "\n"}})
    out({"event": "result", "result": {"conversation_id": sid, "status": "SUCCESS", "response": f"echo: {prompt}\n"}})


{"claude": claude, "codex": codex, "opencode": opencode, "agy": agy}[KIND]()
