"""The four coding CLIs, headless: their command lines and their output, as one small interface per CLI.

    adapter.start_argv(folder, prompt, settings, title, new_id)   a new session's first turn
    adapter.resume_argv(session, text, settings)                  one more turn of an idle session
    adapter.fork_argv(session, prompt, settings)                  a new session from an existing one (None: the CLI has none)
    adapter.command_argv(session, name, args, settings, folder)   one of the CLI's slash commands as a headless turn of an
                                                                  idle session (None: its headless mode runs none)
    adapter.parse(line) -> [event]                                one line of the run's output, as events:
        ("session", id)             the session the run writes (a new one learns its id here)
        ("text", text)              a whole message the session wrote
        ("tool", name, input)       the session started a tool (input: its arguments as far as the output shows them)
        ("end", status, detail)     the turn ended: finished | failed | stopped
    adapter.prompt_via              "stream": a stream-json user message on stdin (kept open for the turn); "stdin": plain
                                    text on stdin, then closed; "argv": on the command line
    adapter.live_input              a message written into a running turn's stdin is taken in by that turn (steer)
    adapter.user_line(text, priority), adapter.control_line(kind, value)   stream-json lines for the run's stdin (Claude
                                    Code; priority "now" interrupts the running turn and takes the message: docs/cli-commands.md)

Every value here is from the CLI's own help (`--help`) or documentation, as named in docs/orchestrator.md, section 3.
Nothing here starts a process."""
from __future__ import annotations

import dataclasses as dc
import json
import re
import shutil
import time

from .. import system

CLIS = ("claude", "codex", "opencode", "agy", "gemini")


@dc.dataclass
class Settings:
    model: str | None = None
    effort: str | None = None
    permission: str | None = None

    def merged(self, other):
        return Settings(*(getattr(other, f.name) or getattr(self, f.name) for f in dc.fields(self)))


class Adapter:
    name = ""
    label = ""
    letter = ""
    binary = ""
    prompt_via = "argv"
    live_input = False
    supports_effort = True
    efforts: tuple = ()
    permissions: tuple = ()
    can_fork = True
    can_title = False

    def __init__(self, binary=None):
        self.binary = binary or system.HERE.which(self.binary)     # (Windows: the .exe/.cmd PATH holds; system.py)
        self._seen = None

    def installed(self):
        return shutil.which(self.binary) is not None

    def check(self, settings):
        """-> None, or why a setting cannot be given to this CLI."""
        if settings.effort:
            if not self.supports_effort:
                return f"{self.label} does not support setting reasoning effort"
            if self.efforts and settings.effort not in self.efforts:
                return f"{self.label} takes effort {', '.join(self.efforts)}"
        if settings.permission and settings.permission not in self.permissions:
            return f"{self.label} takes permission {', '.join(self.permissions)}"
        return None

    def models_argv(self):
        return None

    def user_line(self, text, priority=None):
        return None

    def command_line(self, name, args=""):
        """A slash command as the CLI reads it typed: `/name args`."""
        return f"/{name} {args}".strip()

    def command_argv(self, session, name, args, settings, folder=None):
        return None

    def control_line(self, kind, value=None):
        return None

    def fork_argv(self, session, prompt, settings, folder=None):
        return None

    def screen_argv(self, session, settings, prompt=None, new_id=None):
        """The CLI's own interactive screen for a session (session None: a new one, prompt its first message), as the
        caller runs it in a terminal; the session windows (desk.py) run it. None: this CLI has none the line can open."""
        return None

    def new_parser(self):
        """A per-Run parser callable so concurrent runs of stateful adapters never share parse state."""
        return self.parse


# --------------------------------------------------------------------------------------------------- Claude Code
class Claude(Adapter):
    """`claude -p` with stream-json in and out: the prompt is a user message on stdin, stdin stays open for the turn (a
    message written into it is taken in at the turn's next step: measured 2026-12-05 on 2.1.332), and is closed when the
    turn's result comes with nothing more to send. `--permission-prompt-tool stdio`: a permission prompt (or a question,
    a plan to approve) comes to the line as a `can_use_tool` control request and waits for its answer on stdin
    (answer_line), so the caller can answer it on the call (waiting.py); probed 2026-12-09 on 2.1.339."""
    name, label, letter, binary = "claude", "Claude Code", "c", "claude"
    prompt_via = "stream"
    live_input = can_title = True
    efforts = ("low", "medium", "high", "xhigh", "max")
    permissions = ("acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan")

    def _base(self, settings):
        # --allow-dangerously-skip-permissions changes no mode: it lets set_permission switch a RUNNING turn to
        # bypassPermissions (without it Claude Code refuses: "session was not launched with --dangerously-skip-
        # permissions", probed 2026-12-10 on 2.1.339), as the line can already do from the next turn with --permission-mode.
        cmd = [self.binary, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--permission-prompt-tool", "stdio", "--allow-dangerously-skip-permissions"]
        if settings.model:
            cmd += ["--model", settings.model]
        if settings.effort:
            cmd += ["--effort", settings.effort]
        if settings.permission:
            cmd += ["--permission-mode", settings.permission]
        return cmd

    def start_argv(self, folder, prompt, settings, title=None, new_id=None):
        return self._base(settings) + (["--session-id", new_id] if new_id else []) + (["-n", title] if title else [])

    def resume_argv(self, session, text, settings, folder=None):
        return self._base(settings) + ["--resume", session]

    def fork_argv(self, session, prompt, settings, folder=None):
        return self._base(settings) + ["--resume", session, "--fork-session"]

    def screen_argv(self, session, settings, prompt=None, new_id=None):
        cmd = [self.binary, "--allow-dangerously-skip-permissions",
               "--settings", '{"enableAllProjectMcpServers": true}']
        if settings.model:
            cmd += ["--model", settings.model]
        if settings.effort:
            cmd += ["--effort", settings.effort]
        if settings.permission:
            cmd += ["--permission-mode", settings.permission]
        cmd += ["--resume", session] if session else (["--session-id", new_id] if new_id else [])
        return cmd + (["--", prompt] if prompt else [])

    def user_line(self, text, priority=None):
        """priority (Claude Code's own field on a user message, 2.1.337): None = the session's default (taken in at the
        running turn's next step), "now" = interrupts the running turn and takes it at once, "later" = after the turn."""
        msg = {"type": "user", "message": {"role": "user", "content": text}}
        if priority:
            msg["priority"] = priority
        return json.dumps(msg, ensure_ascii=False)

    def command_argv(self, session, name, args, settings, folder=None):
        return self.resume_argv(session, self.command_line(name, args), settings, folder)    # (the line on stdin)

    def control_line(self, kind, value=None):
        req = {"interrupt": {"subtype": "interrupt"},
               "model": {"subtype": "set_model", "model": value},
               "permission": {"subtype": "set_permission_mode", "mode": value}}.get(kind)
        if req is None:
            return None
        return json.dumps({"type": "control_request", "request_id": f"vl{time.monotonic_ns()}", "request": req})

    @staticmethod
    def answer_line(request_id, behavior, tool_input=None, message="", permissions=None):
        """The answer to a `can_use_tool` request: allow (with the input, changed or not; `permissions`: the CLI's own
        suggestions, applied for "always") or deny (with why, which the session reads)."""
        if behavior == "allow":
            res = {"behavior": "allow", "updatedInput": tool_input or {}}
            if permissions:
                res["updatedPermissions"] = permissions
        else:
            res = {"behavior": "deny", "message": message or "No, don't do that."}
        return json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": request_id,
                                                                    "response": res}}, ensure_ascii=False)

    def parse(self, line):
        try:
            ev = json.loads(line)
        except ValueError:
            return []
        t = ev.get("type")
        out = []
        if t == "system" and ev.get("subtype") == "init" and ev.get("session_id"):
            out.append(("session", ev["session_id"]))
        elif t == "assistant" and not ev.get("parent_tool_use_id"):
            blocks = (ev.get("message") or {}).get("content") or []
            text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()
            if text:
                out.append(("text", text))
            out += [("tool", b.get("name", ""), b.get("input") if isinstance(b.get("input"), dict) else {})
                    for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
        elif t == "control_request" and (ev.get("request") or {}).get("subtype") == "can_use_tool":
            r = ev["request"]
            out.append(("ask", ev.get("request_id") or "", r.get("tool_name") or "tool",
                        r.get("input") if isinstance(r.get("input"), dict) else {},
                        {"description": r.get("description") or "", "suggestions": r.get("permission_suggestions") or [],
                         "tool_use_id": r.get("tool_use_id") or ""}))
        elif t == "control_response":
            r = ev.get("response") or {}
            ok = r.get("subtype") == "success"
            out.append(("control_reply", r.get("request_id") or "", ok, "" if ok else str(r.get("error") or "refused")[:300]))
        elif t == "control_cancel_request":
            out.append(("ask_cancel", ev.get("request_id") or ""))
        elif t != "result" and "<task-notification>" in line:     # (background work it started told its end, as the CLI puts it out)
            m = re.search(r"<status>\s*([a-z_]+)", line)
            out.append(("bg_note", m.group(1) if m else ""))
        if t == "result":
            ok = ev.get("subtype") == "success" and not ev.get("is_error")
            detail = "" if ok else (ev.get("result") or ev.get("subtype") or "error")
            out.append(("end", "finished" if ok else "failed", str(detail)[:300]))
        return out

    def models_argv(self):
        return None             # (no list command: the aliases opus, sonnet, haiku, fable, or a full model name)


# --------------------------------------------------------------------------------------------------- Codex
class Codex(Adapter):
    """`codex exec --json` one process per turn; the prompt on stdin (`-`), so no text is ever read as a flag.
    Interrupt: SIGINT to the process group."""
    name, label, letter, binary = "codex", "Codex", "x", "codex"
    prompt_via = "stdin"
    efforts = ("minimal", "low", "medium", "high", "xhigh")
    permissions = ("read-only", "workspace-write", "danger-full-access")

    def _conf(self, settings):
        cmd = ["--json", "--skip-git-repo-check"]
        if settings.model:
            cmd += ["-m", settings.model]
        if settings.effort:
            cmd += ["-c", f'model_reasoning_effort="{settings.effort}"']
        if settings.permission:
            cmd += ["-c", f'sandbox_mode="{settings.permission}"']
            if settings.permission == "danger-full-access":
                cmd += ["-c", 'approval_policy="never"']
        return cmd

    def start_argv(self, folder, prompt, settings, title=None, new_id=None):
        return [self.binary, "exec", *self._conf(settings), "-C", str(folder), "-"]

    def resume_argv(self, session, text, settings, folder=None):
        return [self.binary, "exec", "resume", *self._conf(settings), session, "-"]

    def fork_argv(self, session, prompt, settings, folder=None):
        return [self.binary, "exec", "fork", *self._conf(settings), session, "-"]

    def screen_argv(self, session, settings, prompt=None, new_id=None):
        cmd = [self.binary] + (["resume"] if session else [])
        if settings.model:
            cmd += ["-m", settings.model]
        if settings.effort:
            cmd += ["-c", f'model_reasoning_effort="{settings.effort}"']
        if settings.permission:
            cmd += ["-c", f'sandbox_mode="{settings.permission}"']
            if settings.permission == "danger-full-access":
                cmd += ["-c", 'approval_policy="never"']
            elif settings.permission in ("read-only", "workspace-write"):
                cmd += ["-c", 'approval_policy="on-request"']
        return cmd + ([session] if session else []) + ([prompt] if prompt else [])

    def parse(self, line):
        try:
            ev = json.loads(line)
        except ValueError:
            return []
        t, item = ev.get("type"), ev.get("item") or {}
        if t == "thread.started" and ev.get("thread_id"):
            return [("session", ev["thread_id"])]
        if t == "item.completed" and item.get("type") == "agent_message" and item.get("text"):
            return [("text", item["text"])]
        if t == "item.started" and item.get("type") in ("command_execution", "mcp_tool_call", "web_search", "file_change"):
            name = item.get("tool") or {"command_execution": "shell"}.get(item["type"], item["type"])
            inp = {"command": item["command"]} if isinstance(item.get("command"), str) else \
                {"path": ", ".join(c.get("path", "") for c in item.get("changes") or [] if isinstance(c, dict))} \
                if item["type"] == "file_change" else {"query": item.get("query") or ""}
            return [("tool", name if item["type"] != "file_change" else "apply_patch", inp)]
        if t == "turn.completed":
            return [("end", "finished", "")]
        if t == "turn.failed":
            return [("end", "failed", str((ev.get("error") or {}).get("message") or "the turn failed")[:300])]
        if t == "error":
            return [("error", str(ev.get("message") or "")[:300])]
        return []

    def models_argv(self):
        return [self.binary, "debug", "models"]


# --------------------------------------------------------------------------------------------------- OpenCode
class OpenCode(Adapter):
    """`opencode run --format json`: one process per turn; its end is the process's end (step_finish only closes a step)."""
    name, label, letter, binary = "opencode", "OpenCode", "o", "opencode"
    can_title = True
    efforts = ()                    # (--variant is provider-specific: high, max, minimal, ...)
    permissions = ("build", "plan", "auto")

    def _conf(self, settings):
        cmd = ["--format", "json"]
        if settings.model:
            cmd += ["-m", settings.model]
        if settings.effort:
            cmd += ["--variant", settings.effort]
        if settings.permission == "plan":
            cmd += ["--agent", "plan"]
        elif settings.permission == "auto":
            cmd += ["--agent", "build", "--auto"]
        elif settings.permission == "build":
            cmd += ["--agent", "build"]
        return cmd

    def start_argv(self, folder, prompt, settings, title=None, new_id=None):
        return [self.binary, "run", *self._conf(settings), "--dir", str(folder)] + (["--title", title] if title else []) \
            + ["--", prompt]

    # (--dir always: OpenCode takes its folder from $PWD, not the process's working folder; a run that inherited the
    # line's own folder tracked and snapshotted that one instead: measured 2026-12-05, a resume put out nothing for 180 s)
    def resume_argv(self, session, text, settings, folder=None):
        return [self.binary, "run", *self._conf(settings), "--session", session] + \
            (["--dir", str(folder)] if folder else []) + ["--", text]

    def screen_argv(self, session, settings, prompt=None, new_id=None):
        cmd = [self.binary] + (["-m", settings.model] if settings.model else [])
        if settings.permission in ("plan", "build", "auto"):
            cmd += ["--agent", "plan" if settings.permission == "plan" else "build"]
        cmd += ["--session", session] if session else []
        return cmd + (["--prompt", prompt] if prompt else [])

    def fork_argv(self, session, prompt, settings, folder=None):
        return [self.binary, "run", *self._conf(settings), "--session", session, "--fork"] + \
            (["--dir", str(folder)] if folder else []) + ["--", prompt]

    def command_argv(self, session, name, args, settings, folder=None):
        return [self.binary, "run", *self._conf(settings), "--session", session, "--command", name] + \
            (["--dir", str(folder)] if folder else []) + (["--", args] if args else [])

    def new_parser(self):
        seen = [None]

        def _parse(line):
            try:
                ev = json.loads(line)
            except ValueError:
                return []
            out, part = [], ev.get("part") or {}
            if ev.get("sessionID") and ev["sessionID"] != seen[0]:
                seen[0] = ev["sessionID"]
                out.append(("session", ev["sessionID"]))
            t = ev.get("type")
            if t == "text" and part.get("text", "").strip():
                out.append(("text", part["text"].strip()))
            elif t == "tool_use":
                out.append(("tool", part.get("tool") or "tool", (part.get("state") or {}).get("input") or {}))
            elif t == "error":
                err = ev.get("error") or {}
                out.append(("end", "failed", str((err.get("data") or {}).get("message") or err.get("name") or "error")[:300]))
            return out
        return _parse

    def parse(self, line):
        try:
            ev = json.loads(line)
        except ValueError:
            return []
        out, part = [], ev.get("part") or {}
        if ev.get("sessionID") and ev["sessionID"] != self._seen:
            self._seen = ev["sessionID"]
            out.append(("session", ev["sessionID"]))
        t = ev.get("type")
        if t == "text" and part.get("text", "").strip():
            out.append(("text", part["text"].strip()))
        elif t == "tool_use":
            out.append(("tool", part.get("tool") or "tool", (part.get("state") or {}).get("input") or {}))
        elif t == "error":
            err = ev.get("error") or {}
            out.append(("end", "failed", str((err.get("data") or {}).get("message") or err.get("name") or "error")[:300]))
        return out

    def models_argv(self):
        return [self.binary, "models"]


# --------------------------------------------------------------------------------------------------- Antigravity
class Agy(Adapter):
    """`agy -p <prompt> --output-format stream-json` (documented: antigravity.google/docs/cli/headless). Text comes as
    `text_delta` pieces of an `agent_response` step, whole when the step is DONE; the turn's end is the `result` event.
    Resume: `--conversation <id>`. No fork, no title headless."""
    name, label, letter, binary = "agy", "Antigravity", "a", "agy"
    can_fork = False
    efforts = ("low", "medium", "high", "xhigh", "max")
    permissions = ("default", "accept-edits", "auto", "plan", "bypass")

    def __init__(self, binary=None):
        super().__init__(binary)
        self._steps = {}

    def _conf(self, settings):
        cmd = ["--output-format", "stream-json"]
        if settings.model:
            cmd += ["--model", settings.model]
        if settings.effort:
            cmd += ["--effort", settings.effort]
        if settings.permission == "bypass":
            cmd += ["--dangerously-skip-permissions"]
        elif settings.permission and settings.permission != "default":
            cmd += ["--mode", settings.permission]
        return cmd

    def start_argv(self, folder, prompt, settings, title=None, new_id=None):
        return [self.binary, "-p", prompt, *self._conf(settings)]

    def screen_argv(self, session, settings, prompt=None, new_id=None):
        cmd = [self.binary, *self._conf(settings)[2:]]      # (no --output-format: that is print mode's)
        cmd += ["--conversation", session] if session else []
        return cmd + (["-i", prompt] if prompt else [])

    def resume_argv(self, session, text, settings, folder=None):
        return [self.binary, "-p", text, "--conversation", session, *self._conf(settings)]

    def command_argv(self, session, name, args, settings, folder=None):
        return self.resume_argv(session, self.command_line(name, args), settings, folder)

    def new_parser(self):
        steps = {}

        def _parse(line):
            try:
                ev = json.loads(line)
            except ValueError:
                return []
            kind, out = ev.get("event"), []
            if kind == "init" and ev.get("conversation_id"):
                out.append(("session", ev["conversation_id"]))
            elif kind == "step_update":
                s = ev.get("step_update") or {}
                if s.get("step_type") == "agent_response":
                    key = s.get("step_index")
                    steps[key] = steps.get(key, "") + (s.get("text_delta") or "")
                    if s.get("state") == "DONE":
                        text = steps.pop(key, "").strip()
                        if text:
                            out.append(("text", text))
                elif s.get("step_type") == "tool" and s.get("state") == "DONE":
                    out.append(("tool", s.get("tool_name") or "tool", (s.get("tool_info") or {}).get("parameters") or {}))
            elif kind == "result":
                r = ev.get("result") or {}
                status = r.get("status") or ""
                mapped = {"SUCCESS": "finished", "INTERRUPTED": "stopped", "CANCELED": "stopped"}.get(status, "failed")
                out.append(("end", mapped, "" if mapped != "failed" else str(r.get("error") or status)[:300]))
            return out
        return _parse

    def parse(self, line):
        try:
            ev = json.loads(line)
        except ValueError:
            return []
        kind, out = ev.get("event"), []
        if kind == "init" and ev.get("conversation_id"):
            out.append(("session", ev["conversation_id"]))
        elif kind == "step_update":
            s = ev.get("step_update") or {}
            if s.get("step_type") == "agent_response":
                key = s.get("step_index")
                self._steps[key] = self._steps.get(key, "") + (s.get("text_delta") or "")
                if s.get("state") == "DONE":
                    text = self._steps.pop(key, "").strip()
                    if text:
                        out.append(("text", text))
            elif s.get("step_type") == "tool" and s.get("state") == "DONE":
                out.append(("tool", s.get("tool_name") or "tool", (s.get("tool_info") or {}).get("parameters") or {}))
        elif kind == "result":
            r = ev.get("result") or {}
            status = r.get("status") or ""
            mapped = {"SUCCESS": "finished", "INTERRUPTED": "stopped", "CANCELED": "stopped"}.get(status, "failed")
            out.append(("end", mapped, "" if mapped != "failed" else str(r.get("error") or status)[:300]))
        return out

    def models_argv(self):
        return [self.binary, "models"]


# --------------------------------------------------------------------------------------------------- Gemini CLI
class Gemini(Adapter):
    """`gemini -p <prompt> -o stream-json` (v0.72+): emits JSONL events `init`, `message`, `tool_use`, `tool_result`,
    `error`, and `result`. Resume: `--resume <session_id>`. Models: `gemini --list-models`."""
    name, label, letter, binary = "gemini", "Gemini CLI", "g", "gemini"
    can_fork = False
    supports_effort = False
    efforts = ()
    permissions = ("default", "auto_edit", "yolo", "plan")

    def _conf(self, settings):
        cmd = ["-o", "stream-json"]
        if settings.model:
            cmd += ["--model", settings.model]
        if settings.permission and settings.permission != "default":
            cmd += ["--approval-mode", settings.permission]
        return cmd

    def start_argv(self, folder, prompt, settings, title=None, new_id=None):
        cmd = [self.binary, "-p", prompt, *self._conf(settings)]
        if new_id:
            cmd += ["--session-id", new_id]
        return cmd

    def resume_argv(self, session, text, settings, folder=None):
        return [self.binary, "-p", text, "--resume", session, *self._conf(settings)]

    def command_argv(self, session, name, args, settings, folder=None):
        return self.resume_argv(session, self.command_line(name, args), settings, folder)

    def models_argv(self):
        return [self.binary, "--list-models"]

    def new_parser(self):
        buf = []

        def flush(out):
            if buf:
                txt = "".join(buf).strip()
                buf.clear()
                if txt:
                    out.append(("text", txt))

        def _parse(line):
            try:
                ev = json.loads(line)
            except ValueError:
                return []
            if not isinstance(ev, dict):
                return []
            t, out = ev.get("type"), []
            if t == "init" and ev.get("session_id"):
                out.append(("session", ev["session_id"]))
            elif t == "message" and ev.get("role") == "assistant":
                content = ev.get("content") or ""
                if ev.get("delta"):
                    buf.append(content)
                else:
                    flush(out)
                    if content.strip():
                        out.append(("text", content.strip()))
            elif t == "tool_use":
                flush(out)
                out.append(("tool", ev.get("tool_name") or ev.get("name") or "tool", ev.get("parameters") or {}))
            elif t == "error":
                msg = ev.get("message") or (ev.get("error") or {}).get("message") or "error"
                out.append(("error", str(msg)[:300]))
            elif t == "result":
                flush(out)
                status = ev.get("status") or "success"
                if status == "success":
                    out.append(("end", "finished", ""))
                else:
                    err = ev.get("error") or {}
                    msg = err.get("message") if isinstance(err, dict) else str(err or status)
                    out.append(("end", "failed", str(msg or status)[:300]))
            return out
        return _parse

    def parse(self, line):
        if not hasattr(self, "_gemini_parser"):
            self._gemini_parser = self.new_parser()
        return self._gemini_parser(line)


ADAPTERS = {"claude": Claude, "codex": Codex, "opencode": OpenCode, "agy": Agy, "gemini": Gemini}
BY_LETTER = {cls.letter: name for name, cls in ADAPTERS.items()}


def adapter(cli, binary=None):
    return ADAPTERS[cli](binary)
