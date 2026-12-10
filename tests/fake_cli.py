"""A stand-in for the four coding CLIs, headless, in tests: their output formats as documented, no model, no seat.

    fake_cli.py <claude|codex|opencode|agy> <the CLI's own arguments ...>

The prompt chooses the turn:
  "slow"   the turn runs ~8 s (Claude Code: messages written meanwhile are taken in by the CLI's own priority rules,
           see claude(); an interrupt ends it)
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
    """As Claude Code 2.1.337 measured (docs/cli-commands.md): stdin stays open across turns; a user message written while
    a turn runs is taken in at its next step (no priority, "next"), cuts the turn short and runs next ("now"), or runs
    after it ("later", and any slash command); one written after a turn's result starts the next turn."""
    sid = opt("--session-id") or opt("--resume") or str(uuid.uuid4())
    if "--fork-session" in ARGS:
        sid = str(uuid.uuid4())
    lines = iter(sys.stdin.readline, "")
    first = json.loads(next(lines))
    prompt = first["message"]["content"]
    log(prompt=prompt)
    st = {"in_turn": False, "steered": [], "pending": [], "eof": False, "answers": {}}
    cv, cut, cut_now = threading.Condition(), threading.Event(), threading.Event()

    def take():
        for raw in lines:
            msg = json.loads(raw)
            if msg.get("type") == "user":
                text, prio = msg["message"]["content"], msg.get("priority")
                log(steer=text, priority=prio)
                with cv:
                    if st["in_turn"] and prio in (None, "next") and not text.startswith("/"):
                        st["steered"].append(text)
                    elif st["in_turn"] and prio == "now":
                        st["pending"].insert(0, text)
                        cut_now.set()
                    else:
                        st["pending"].append(text)
                    cv.notify_all()
            elif msg.get("type") == "control_response":
                log(answer=msg["response"])
                with cv:
                    st["answers"][msg["response"]["request_id"]] = msg["response"].get("response") or {}
                    cv.notify_all()
            elif msg.get("type") == "control_request":
                req = msg["request"]
                log(control=req)
                if req["subtype"] == "interrupt":
                    cut.set()
                if (req["subtype"] == "set_permission_mode" and req.get("mode") == "bypassPermissions"
                        and not {"--allow-dangerously-skip-permissions", "--dangerously-skip-permissions"} & set(sys.argv)):
                    out({"type": "control_response", "response": {      # (as Claude Code 2.1.339 answers it)
                        "subtype": "error", "request_id": msg["request_id"], "error_code": "bypass_not_launched",
                        "error": "Cannot set permission mode to bypassPermissions because the session was not launched "
                                 "with --dangerously-skip-permissions"}})
                    continue
                out({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"]}})
        with cv:
            st["eof"] = True
            cv.notify_all()

    def turn(text):
        out({"type": "system", "subtype": "init", "session_id": sid, "model": opt("--model") or "fake"})
        if "fail" in text:
            sys.stderr.write("boom: the fake failed\n")
            sys.exit(3)
        if "hang" in text:
            time.sleep(30)
        if text.startswith("/"):
            said = f"command: {text}"
            out({"type": "assistant", "message": {"content": [{"type": "text", "text": said}]}})
            out({"type": "result", "subtype": "success", "is_error": False, "result": said})
            return
        if "ask" in text and "--permission-prompt-tool" in ARGS:     # (a permission prompt: held until answered)
            rid = f"req-{uuid.uuid4().hex[:6]}"
            tool_ = "AskUserQuestion" if "question" in text else "Bash"
            inp = ({"questions": [{"question": "Which one?", "options": [{"label": "Red"}, {"label": "Blue"}]}]}
                   if tool_ == "AskUserQuestion" else {"command": "touch probe.txt", "description": "Make a file"})
            out({"type": "control_request", "request_id": rid, "request": {
                "subtype": "can_use_tool", "tool_name": tool_, "input": inp, "description": inp.get("description", ""),
                "permission_suggestions": [{"type": "addRules", "rules": [{"toolName": tool_}], "behavior": "allow",
                                            "destination": "localSettings"}]}})
            with cv:
                cv.wait_for(lambda: rid in st["answers"] or st["eof"] or cut.is_set(), timeout=20)
                ans = st["answers"].get(rid, {})
            said = f"answered: {ans.get('behavior')} {ans.get('message', '')} {json.dumps(ans.get('updatedInput', {}))}"
            out({"type": "assistant", "message": {"content": [{"type": "text", "text": said}]}})
            out({"type": "result", "subtype": "success", "is_error": False, "result": said})
            return
        if "slow" in text:
            with cv:
                st["in_turn"], st["steered"] = True, []
            out({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}]}})
            t0 = time.monotonic()
            while time.monotonic() - t0 < 8 and not (cut.is_set() or cut_now.is_set() or STOP.is_set()):
                time.sleep(0.05)
            with cv:
                st["in_turn"] = False
                steered = st["steered"]
            if cut.is_set() or STOP.is_set():
                out({"type": "result", "subtype": "error_during_execution", "is_error": True})
            elif cut_now.is_set():
                cut_now.clear()
                out({"type": "result", "subtype": "success", "is_error": False, "result": ""})
            else:
                said = "slow done" + "".join(f" steered: {x}" for x in steered)
                out({"type": "assistant", "message": {"content": [{"type": "text", "text": said}]}})
                out({"type": "result", "subtype": "success", "is_error": False, "result": said})
            return
        out({"type": "assistant", "message": {"content": [{"type": "text", "text": f"echo: {text}"},
                                                          {"type": "tool_use", "name": "Read", "input": {}}]}})
        out({"type": "result", "subtype": "success", "is_error": False, "result": f"echo: {text}"})

    threading.Thread(target=take, daemon=True).start()
    turn(prompt)
    while not (cut.is_set() or STOP.is_set()):
        with cv:
            while not st["pending"] and not st["eof"]:
                cv.wait()
            if not st["pending"]:
                return
            text = st["pending"].pop(0)
        turn(text)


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
    if "--command" in ARGS:             # (opencode run --command <name> [-- args]: one of its commands)
        prompt = "/" + opt("--command") + ("".join(" " + a for a in ARGS[ARGS.index("--") + 1:]) if "--" in ARGS else "")
    else:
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


def gemini():
    if "--list-models" in ARGS:
        print("gemini-2.5-pro\ngemini-2.5-flash")
        return
    prompt = opt("-p")
    log(prompt=prompt)
    sid = opt("--resume") or opt("--session-id") or str(uuid.uuid4())
    out({"type": "init", "session_id": sid, "model": opt("--model") or "gemini-2.5-pro"})
    if "fail" in prompt:
        out({"type": "result", "status": "error", "error": {"message": "the fake failed"}})
        sys.exit(1)
    out({"type": "tool_use", "tool_name": "run_shell_command", "tool_id": "t1", "parameters": {"command": "echo hi"}})
    if "slow" in prompt and turn_wait():
        sys.exit(130)
    for piece in ("echo: ", prompt):
        out({"type": "message", "role": "assistant", "content": piece, "delta": True})
    out({"type": "result", "status": "success"})


{"claude": claude, "codex": codex, "opencode": opencode, "agy": agy, "gemini": gemini}[KIND]()
