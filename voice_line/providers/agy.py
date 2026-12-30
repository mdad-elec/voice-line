"""The Antigravity CLI (`agy`) side of the talker seam.

One persistent `agy --input-format stream-json --output-format stream-json` process per call:
- Isolated per-call workspace holding `.agents/mcp_config.json` (the orchestrator's `sessions` stdio MCP server)
  and `.agents/agents/voice-talker/agent.md` (the voice-talker custom agent), trusted via `--settings`.
- The dynamic orchestra seed is prepended once to the first turn so it is never clipped by workspace rule size caps
  and stays prompt-cached across subsequent turns.
- Streaming `text_delta` chunks flow straight into `claude.Speech`, sentence by sentence.
- `call_mcp_tool` steps for the `sessions` server are unwrapped to `mcp__sessions__<tool>` so call-page icons,
  session badges, and silent housekeeping filters behave identically to Claude Code.
- Interrupt sends SIGINT to the process group; because `agy` exits after SIGINT, `alive` stays True while running
  and the next `send()` transparently respawns with `--conversation <conversation_id>`.
- On `stop()`, the temporary workspace is removed and the throwaway conversation is cleaned up in the background.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import time

from .. import config
from .. import system
from . import claude

QUIET_S = claude.QUIET_S
INLINE_CMD_TIMEOUT_S = 8.0      # bare inline run_command guardrail: cut slow/hung shell commands so they go to a session instead
INLINE_INTERACTIVE_TIMEOUT_S = 2.0  # tighter cap for clearly interactive/blocking/slow commands (colab usage, find, du, pytest)
TURN_END_WAIT_S = config.settings().copy.turn_end_wait_s
WORKSPACE_TAG = "agy-talker"
TALKER_MARK = "[voice line · talker]"

_SLOW_OR_INTERACTIVE_RE = re.compile(
    r"(?:"
    r"(?:^|[\s/&|;\"'])(?:colab\s+(?:usage|login|auth|connect|run)|gh\s+auth\b|ssh\b|scp\b|sftp\b|rsync\b|sudo\b)"
    r"|\b(?:du\s+-[a-zA-Z]|find\s+(?:[/~]|\S+\s+-[a-z])|pytest\b|python3?\s+-m\s+(?:pytest|unittest|pip)\b)"
    r"|\b(?:uv|pip|pip3|brew|npm|yarn|pnpm|cargo|make)\s+(?:install|sync|upgrade|build|test|run|login|auth)\b"
    r"|\./tools/|long_check"
    r")",
    re.I,
)


def is_slow_or_interactive_cmd(cmd):
    """True when a shell command looks interactive/blocking (OAuth/login/SSH) or slow (du/find/pytest/install/build)."""
    return bool(_SLOW_OR_INTERACTIVE_RE.search(str(cmd or "")))


AGENT_MD = """---
name: voice-talker
description: Voice line call orchestrator talker
mainAgent: true
tools:
  - read_file
  - run_command
  - manage_task
  - search_web
  - define_subagent
  - invoke_subagent
  - manage_subagents
  - send_message
---
You are the voice line talker speaking live with the caller on a phone call.
Follow the detailed instructions, persona, phone rules, and session context given in the first message strictly.
For every session operation (reading, listing, searching, sending, starting, stopping, cleanup, forking, controls, vocabulary),
call the `sessions` MCP server tools directly via `call_mcp_tool` with `ServerName: "sessions"`.
Never call `read_file` on `~/.gemini/antigravity-cli/mcp/sessions/*.json` or `~/.gemini/antigravity-cli/mcp/chrome_devtools/*.json` — tool signatures are given below.
CRITICAL — Inline vs. session delegation:
- Anything that takes more than a few seconds (~3 s) OR performs an action/workflow MUST be delegated to a coding session via `send_message` (or suggest resuming a relevant idle session / `start_session`), NEVER run inline on the call.
- Inline `run_command` is strictly limited to a single instant (<3 s) read-only spot check (`df -h`, `ls`, `git status`, `ps`, `tail`). NEVER run interactive/OAuth/login/blocking CLI commands (`colab usage`, `gh auth`, `ssh`, anything prompting for input or waiting on auth/network), disk-space scans (`du`), recursive `find`, duplicate-file searches, test suites (`pytest`), build/check scripts (`./tools/...`), installs, cleanups, code edits, or chained exploratory shell commands inline — they block the live voice call.
Speak in concise, natural plain English prose meant for text-to-speech. Stay strictly in English in spoken replies:
the TTS engine only speaks English cleanly and non-English scripts (like Arabic) produce random garbled noises, so
always translate or summarize non-English text into English instead of outputting or reading it verbatim. Never output
markdown bullets, tables, code blocks, or raw URLs in spoken replies. Anything inside [square brackets] is a call note
and never spoken.
"""


def browser_mcp_server():
    """Return a `chrome_devtools` MCP server config dict driving the caller's running local Chrome via
    `chrome-devtools-mcp --autoConnect` (lazy connection on first tool call), or None if unavailable."""
    flags = ["--autoConnect", "--idleTimeout", "5m", "--categoryPerformance=false", "--categoryMemory=false"]
    node = shutil.which("node")
    if node:
        npm_npx = pathlib.Path.home() / ".npm" / "_npx"
        candidates = []
        if npm_npx.is_dir():
            for rel in ("out/Default/gen/src/bin/chrome-devtools-mcp.js", "build/src/bin/chrome-devtools-mcp.js"):
                for hit in npm_npx.glob(f"*/node_modules/chrome-devtools-mcp/{rel}"):
                    try:
                        candidates.append((hit.stat().st_mtime, hit))
                    except OSError:
                        pass
        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            return {"command": node, "args": [str(candidates[0][1])] + flags}
    direct = shutil.which("chrome-devtools-mcp")
    if direct:
        return {"command": direct, "args": flags}
    npx = shutil.which("npx")
    if npx:
        return {"command": npx, "args": ["-y", "chrome-devtools-mcp@latest"] + flags}
    return None


def browser_tool_guide():
    """Compact guide for the `chrome_devtools` MCP server so the talker can inspect and drive the caller's
    live desktop Chrome browser directly without wasting turns reading MCP schema files."""
    return (
        "## Desktop Chrome browser (`chrome_devtools` MCP)\n"
        "You HAVE live access to the caller's open desktop Google Chrome browser (tabs, signed-in sessions, and pages) "
        "via `call_mcp_tool` with `ServerName: \"chrome_devtools\"`:\n"
        "- `list_pages()` — list all open browser tabs with their `pageId`, title, and URL\n"
        "- `select_page(pageId*)` — focus a tab by ID before reading or interacting with it\n"
        "- `new_page(url*)` / `close_page(pageId*)` — open or close a tab\n"
        "- `navigate_page(type*: url|reload|back|forward, url?)` — navigate the active tab\n"
        "- `take_snapshot()` — read the active page's structured text and element `uid`s (fast, preferred over screenshots)\n"
        "- `take_screenshot()` — capture a screenshot when visual layout matters\n"
        "- `click(uid*)` / `fill(uid*, value*)` / `type_text(text*)` / `press_key(key*)` / `evaluate_script(function*)`\n"
        "Workflow: for quick browser checks (e.g., inspecting an open tab or reading line items), call `list_pages`, "
        "`select_page`, and `take_snapshot` directly. For heavy multi-page browsing or scraping, delegate to a subagent "
        "via `define_subagent(EnableMCPTools=True)` + `invoke_subagent` so large snapshots stay out of call context. "
        "Always apply the second approval gate before clicking checkout, pay, submit, send, or delete buttons. "
        "If `chrome_devtools` reports a connection error, tell the caller plainly to enable remote debugging in Chrome "
        "at chrome://inspect/#remote-debugging (or click Allow on Chrome's prompt).\n"
    )


def sessions_tool_guide():
    """Render compact parameter signatures for every `sessions` MCP tool directly from tools_schema.TOOLS so the
    Antigravity talker never wastes turns calling `read_file` on `~/.gemini/antigravity-cli/mcp/sessions/*.json`."""
    from ..orchestra import tools_schema

    _TYPE = {"string": "str", "integer": "int", "boolean": "bool", "number": "num"}
    lines = [
        "## `sessions` MCP tool signatures",
        "Call via `call_mcp_tool` with `ServerName: \"sessions\"`, `ToolName: \"<tool>\"`, `Arguments: {...}` (`*` = required):",
    ]
    for name, spec in tools_schema.TOOLS.items():
        req = set(spec.get("required") or ())
        props = spec.get("properties") or {}
        args = []
        for pname, pspec in props.items():
            enum = pspec.get("enum")
            ptype = "|".join(str(x) for x in enum) if enum else _TYPE.get(pspec.get("type"), "any")
            mark = "*" if pname in req else "?"
            args.append(f"{pname}{mark}: {ptype}")
        lines.append(f"- `{name}({', '.join(args)})`")
    return "\n".join(lines) + "\n"


def unwrap_tool(tool_name, tool_info):
    """Map an Antigravity `step_update` tool step to `(name, input_dict)` matching Claude Code's conventions."""
    info = tool_info if isinstance(tool_info, dict) else {}
    params = info.get("parameters")
    if not isinstance(params, dict):
        params = {}
    if tool_name == "call_mcp_tool":
        server = str(params.get("ServerName") or params.get("server_name") or "").strip()
        target = str(params.get("ToolName") or params.get("tool_name") or "").strip()
        raw_args = params.get("Arguments") if "Arguments" in params else params.get("arguments")
        if isinstance(raw_args, str):
            try:
                parsed = json.loads(raw_args) if raw_args.strip() else {}
            except ValueError:
                parsed = {"raw": raw_args}
        elif isinstance(raw_args, dict):
            parsed = raw_args
        else:
            parsed = {}
        if not isinstance(parsed, dict):
            parsed = {"value": parsed}
        if server and target:
            return f"mcp__{server}__{target}", parsed
        if target:
            return target, parsed
    return str(tool_name or "tool"), params


def _safe_name(call_id):
    cleaned = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(call_id or "call"))
    return cleaned[:48] or "call"


def _prepare_workspace(call_id, mcp_argv, mcp_env=None, root=None, browser_mcp=None, enable_bash=True):
    """Create a private per-call workspace dir containing `.agents/mcp_config.json` and the `voice-talker` agent."""
    if root:
        base = pathlib.Path(root)
        base.mkdir(parents=True, exist_ok=True)
        ws = pathlib.Path(tempfile.mkdtemp(prefix=f"{_safe_name(call_id)}-", dir=str(base)))
    else:
        ws = pathlib.Path(tempfile.mkdtemp(prefix=f"vl-{WORKSPACE_TAG}-{_safe_name(call_id)}-"))
    os.chmod(ws, 0o700)
    agents_dir = ws / ".agents" / "agents" / "voice-talker"
    agents_dir.mkdir(parents=True, exist_ok=True)
    agent_text = AGENT_MD if enable_bash else AGENT_MD.replace("  - run_command\n", "", 1)
    if mcp_argv:
        agent_text += "\n" + sessions_tool_guide()
    if browser_mcp:
        agent_text += "\n" + browser_tool_guide()
    (agents_dir / "agent.md").write_text(agent_text, encoding="utf-8")
    servers = {}
    if mcp_argv:
        servers["sessions"] = {
            "command": str(mcp_argv[0]),
            "args": [str(a) for a in mcp_argv[1:]],
            **({"env": dict(mcp_env)} if mcp_env else {}),
        }
    if browser_mcp:
        servers["chrome_devtools"] = dict(browser_mcp)
    if servers:
        (ws / ".agents" / "mcp_config.json").write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8")
    return ws


class AgyTalker:
    """Same surface as `claude.ForkTalker` / `codex.CodexForkTalker`:
    start, send, interrupt, stop, alive, in_turn, session_id, ready_at, trace."""

    queues_mid_turn = False             # one turn at a time; safe across SIGINT respawn

    def __init__(self, model, prompt_text, on_sentence, on_turn_end, *,
                 mcp_argv=None, mcp_env=None, workspace_root=None, call_id="call",
                 log=lambda *a: None, on_tool=None, on_usage=None, on_text=None,
                 on_tag=None, on_thinking=None, on_session_id=None, binary=None,
                 cleanup_conversation=True, enable_browser=False, browser_mcp=None,
                 inline_cmd_timeout_s=None, enable_bash=True):
        self.model = model
        self.prompt_text = prompt_text or ""
        self.on_sentence = on_sentence
        self.on_turn_end = on_turn_end
        self.mcp_argv = list(mcp_argv) if mcp_argv else None
        self.mcp_env = dict(mcp_env) if mcp_env else None
        self.enable_browser = bool(enable_browser)
        self.enable_bash = bool(enable_bash)
        self.browser_mcp = dict(browser_mcp) if browser_mcp is not None else (browser_mcp_server() if enable_browser else None)
        self.workspace_root = workspace_root
        self.call_id = call_id
        self.log = log
        self.on_tool = on_tool or (lambda name, inp: None)
        self.on_usage = on_usage or (lambda usage, cost: None)
        self.on_text = on_text or (lambda: None)
        self.on_tag = on_tag or (lambda inner: None)
        self.on_thinking = on_thinking or (lambda text: None)
        self.on_session_id = on_session_id or (lambda sid: None)
        self.binary = binary or system.HERE.which("agy")
        self.cleanup_conversation = cleanup_conversation
        self.inline_cmd_timeout_s = float(INLINE_CMD_TIMEOUT_S if inline_cmd_timeout_s is None else inline_cmd_timeout_s)

        self._ws = None
        self.p = None
        self.session_id = None
        self.started_at = None
        self.ready_at = None
        self.running = False
        self._cut = False
        self._inline_lock = threading.Lock()
        self._inline_cmds = {}          # step_index -> (started_at, desc, limit_s)
        self._inline_cmd_total_s = 0.0
        self._inline_timed_out = False
        self._seeded = False
        self._gen = 0
        self._write_lock = threading.Lock()
        self._idle = threading.Event()
        self._idle.set()
        self._last_out = time.monotonic()
        self._text_seen = False
        self._first_sentence = ""
        self._prev_sentence = ""
        self._saw_tool = False
        self._turn_said = 0
        self._seen_tools = set()
        self._cum_usage = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0}
        self._turn_text = None
        self._tries = 0
        self._stderr_lines = []
        self.speech = claude.Speech(self._sentence, self.on_tag)
        self.trace = []

    def start(self):
        self.started_at = time.monotonic()
        self._ws = _prepare_workspace(
            self.call_id, self.mcp_argv, self.mcp_env, root=self.workspace_root,
            browser_mcp=self.browser_mcp, enable_bash=self.enable_bash,
        )
        self.running = True
        self._spawn()

    @property
    def alive(self):
        return self.running

    @property
    def in_turn(self):
        return not self._idle.is_set()

    def _argv(self):
        settings = json.dumps({"trustedWorkspaces": [str(self._ws)]})
        cmd = [
            self.binary,
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--model", self.model,
            "--agent", "voice-talker",
            "--dangerously-skip-permissions",
            "--settings", settings,
        ]
        if self.session_id:
            cmd += ["--conversation", self.session_id]
        return cmd

    def _spawn(self):
        self._gen += 1
        gen = self._gen
        p = subprocess.Popen(
            self._argv(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=str(self._ws),
            **system.HERE.child_options(),
        )
        self.p = p
        self._last_out = time.monotonic()
        self._stderr_lines = []
        self._cum_usage = {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0}
        threading.Thread(target=self._drain_stderr, args=(p, gen), daemon=True).start()
        threading.Thread(target=self._read, args=(p, gen), daemon=True).start()
        threading.Thread(target=self._watch, args=(p, gen), daemon=True).start()

    def _drain_stderr(self, p, gen):
        try:
            if p.stderr is None:
                return
            for line in p.stderr:
                if gen != self._gen:
                    return
                s = line.strip()
                if s:
                    self._stderr_lines.append(s)
                    if len(self._stderr_lines) > 20:
                        self._stderr_lines.pop(0)
        except OSError:
            pass

    def _ensure_proc(self):
        if self.p is not None and self.p.poll() is None:
            return
        self._spawn()

    def _sentence(self, text):
        norm = " ".join(text.strip().lower().split())
        if not self._first_sentence:
            self._first_sentence = norm
        elif (norm == self._first_sentence and len(norm.split()) <= 3
              and (self._saw_tool or self._prev_sentence != norm)):
            return
        self._prev_sentence = norm
        self._turn_said += 1
        self.on_sentence(text)

    def send(self, text):
        if not self.running:
            raise RuntimeError("the talker is not running")
        if not self._idle.wait(TURN_END_WAIT_S):
            self._give_up()
        payload = text
        if not self._seeded:
            if self.prompt_text:
                payload = f"{TALKER_MARK}\n\n{self.prompt_text}\n\n---\n\n{text}"
            else:
                payload = f"{TALKER_MARK}\n\n{text}"
            self._seeded = True
        self._cut = False
        with self._inline_lock:
            self._inline_cmds.clear()
            self._inline_cmd_total_s = 0.0
        self._inline_timed_out = False
        self._text_seen = False
        self._first_sentence = ""
        self._prev_sentence = ""
        self._saw_tool = False
        self._turn_said = 0
        self._seen_tools = set()
        self._turn_text = payload
        self._tries = 0
        self.speech = claude.Speech(self._sentence, self.on_tag)
        self._idle.clear()
        try:
            self._dispatch(payload)
        except OSError:
            self._idle.set()
            raise

    def _dispatch(self, payload):
        self._tries += 1
        self._ensure_proc()
        self._last_out = time.monotonic()
        msg = {"event": "user", "message": {"content": payload}}
        with self._write_lock:
            p = self.p
            if p is None or p.poll() is not None:
                self._spawn()
                p = self.p
            try:
                p.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                p.stdin.flush()
            except OSError:
                # Stale pipe from a process that exited between poll() and write(): respawn once.
                self._spawn()
                p = self.p
                p.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                p.stdin.flush()

    def _watch(self, p, gen):
        tick = min(0.5, QUIET_S / 4, max(0.05, self.inline_cmd_timeout_s / 3))
        while p.poll() is None and gen == self._gen:
            time.sleep(tick)
            if p.poll() is not None or gen != self._gen or not self.in_turn:
                continue
            now = time.monotonic()
            if self.inline_cmd_timeout_s > 0:
                exceeded = None
                with self._inline_lock:
                    active = list(self._inline_cmds.values())
                    if active:
                        total_s = self._inline_cmd_total_s + sum(now - st for st, _, _ in active)
                        for st, desc, lim in active:
                            if now - st > lim:
                                exceeded = (desc, lim)
                                break
                        if exceeded is None and total_s > self.inline_cmd_timeout_s * 1.5:
                            exceeded = (active[0][1], self.inline_cmd_timeout_s * 1.5)
                        if exceeded is not None:
                            self._inline_cmds.clear()
                if exceeded is not None:
                    self.log(f"copy turn: inline run_command exceeded {exceeded[1]:.1f} s "
                             f"({exceeded[0]}); cutting turn so it goes to a session instead")
                    self._inline_timed_out = True
                    self._kill(p)
                    return
            if now - self._last_out > QUIET_S:
                self.log(f"copy turn: no output for {QUIET_S:.0f} s; ending it as died")
                self._kill(p)
                return

    def _kill(self, p):
        if p is not None and p.poll() is None:
            system.HERE.signal_group(p, force=True)

    def _give_up(self):
        self.log(f"copy turn end did not come within {TURN_END_WAIT_S:.0f} s; ending it")
        self._gen += 1
        self._kill(self.p)
        self.p = None
        self.on_turn_end("exited")
        self._idle.set()

    def _detach_proc(self, p):
        """Detach a dying or interrupted subprocess so the next turn immediately spawns a clean one."""
        with self._write_lock:
            self._gen += 1
            if self.p is p:
                self.p = None
            if self.session_id is None:
                self._seeded = False
        if p is not None and p.stdin is not None:
            try:
                p.stdin.close()
            except OSError:
                pass

    def interrupt(self):
        if self.in_turn and self.p is not None and self.p.poll() is None:
            self._cut = True
            system.HERE.signal_group(self.p)

    def stop(self):
        self.running = False
        self._gen += 1
        p, self.p = self.p, None
        if p is not None and p.poll() is None:
            try:
                p.stdin.close()
            except OSError:
                pass
            if self.in_turn:
                try:
                    system.HERE.signal_group(p)
                except OSError:
                    pass
            try:
                p.wait(3)
            except subprocess.TimeoutExpired:
                self._kill(p)
        self._idle.set()
        ws, self._ws = self._ws, None
        if ws is not None:
            shutil.rmtree(ws, ignore_errors=True)
        sid = self.session_id
        if sid and self.cleanup_conversation:
            threading.Thread(target=self._delete_conversation, args=(sid,), daemon=True).start()

    def _delete_conversation(self, sid):
        try:
            subprocess.run(
                [self.binary, "conversations", "clean", "--yes", sid],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except Exception:  # noqa: BLE001
            pass

    def _turn_usage(self, raw):
        """Convert cumulative Antigravity usage to per-turn delta in telemetry's expected shape."""
        if not isinstance(raw, dict):
            return {}
        cur_in = int(raw.get("input_tokens") or 0)
        cur_cache = int(raw.get("cache_read_tokens") or 0)
        cur_out = int(raw.get("output_tokens") or 0)
        d_in = max(0, cur_in - self._cum_usage["input_tokens"])
        d_cache = max(0, cur_cache - self._cum_usage["cache_read_tokens"])
        d_out = max(0, cur_out - self._cum_usage["output_tokens"])
        self._cum_usage = {"input_tokens": cur_in, "cache_read_tokens": cur_cache, "output_tokens": cur_out}
        return {
            "input_tokens": d_in,
            "cache_read_input_tokens": d_cache,
            "output_tokens": d_out,
        }

    def _read(self, p, gen):
        try:
            self._events(p, gen)
        except Exception as x:  # noqa: BLE001
            self.log(f"copy reader failed: {type(x).__name__}")
            self._kill(p)
        err_text = " | ".join(self._stderr_lines[-5:]).strip()
        p.wait()
        if gen != self._gen:
            return
        if self.p is p:
            self.p = None
        if not self.in_turn:
            return
        # Process exited mid-turn without emitting a `result` event.
        if self._cut:
            if self.session_id is None:
                self._seeded = False
            self.speech.end(final=False)
            self.on_turn_end("interrupted")
            self._idle.set()
            return
        if self._inline_timed_out:
            self._inline_timed_out = False
            if self.session_id is None:
                self._seeded = False
            self.speech.end(final=False)
            if not self._text_seen:
                self._text_seen = True
                self.on_text()
            self._sentence("That's taking too long to run inline — I stopped it. Want me to hand it to a session instead?")
            self.on_turn_end("success")
            self._idle.set()
            return
        if claude.is_limit(err_text):
            self.log(f"copy turn: usage limit: {err_text[:160]}")
            self.speech.end(final=False)
            self.on_turn_end("limited")
            self._idle.set()
            return
        if err_text:
            self.log(f"agy talker stderr: {err_text[:240]}")
        if not self._turn_said and self.running and self._tries < 2 and self._turn_text:
            self.log(f"copy turn failed (exit {p.returncode}); running it once more")
            try:
                self._dispatch(self._turn_text)
                return
            except OSError:
                pass
        self.speech.end(final=False)
        self.running = False
        self.on_turn_end("exited")
        self._idle.set()

    def _events(self, p, gen):
        for line in p.stdout:
            if gen != self._gen:
                return
            self._last_out = time.monotonic()
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            kind = ev.get("event")
            if kind == "init":
                cid = ev.get("conversation_id")
                if cid and self.session_id is None:
                    self.session_id = cid
                    self.on_session_id(cid)
                if self.ready_at is None and self.started_at is not None:
                    self.ready_at = time.monotonic() - self.started_at
                self.trace.append((round(time.monotonic() - self.started_at, 2), "init", cid or ""))
            elif kind == "step_update":
                su = ev.get("step_update") or {}
                stype = su.get("step_type")
                state = su.get("state")
                if stype == "agent_response" and self.in_turn and not self._cut:
                    delta = su.get("text_delta") or ""
                    if delta:
                        if not self._text_seen:
                            self._text_seen = True
                            self.on_text()
                        self.speech.feed(delta)
                    if state == "DONE":
                        self.speech.flush()
                elif stype == "tool" and self.in_turn:
                    sidx = su.get("step_index")
                    name, inp = unwrap_tool(su.get("tool_name"), su.get("tool_info"))
                    if name == "run_command":
                        now = time.monotonic()
                        if str(state or "").upper() in ("DONE", "ERROR", "CANCELED", "FAILED"):
                            with self._inline_lock:
                                popped = self._inline_cmds.pop(sidx, None)
                                if popped is not None:
                                    self._inline_cmd_total_s += max(0.0, now - popped[0])
                        elif sidx not in self._seen_tools:
                            desc = str(inp.get("CommandLine") or inp.get("command") or "")[:140]
                            lim = (min(INLINE_INTERACTIVE_TIMEOUT_S, self.inline_cmd_timeout_s)
                                   if is_slow_or_interactive_cmd(desc) else self.inline_cmd_timeout_s)
                            with self._inline_lock:
                                self._inline_cmds[sidx] = (now, desc, lim)
                    if sidx not in self._seen_tools:
                        self._seen_tools.add(sidx)
                        self._saw_tool = True
                        self.trace.append((round(time.monotonic() - self.started_at, 2), "tool", name))
                        self.on_tool(name, inp)
            elif kind == "result" and self.in_turn:
                with self._inline_lock:
                    self._inline_cmds.clear()
                    self._inline_cmd_total_s = 0.0
                r = ev.get("result") or {}
                cid = r.get("conversation_id")
                if cid and self.session_id is None:
                    self.session_id = cid
                    self.on_session_id(cid)
                status = str(r.get("status") or "").upper()
                finished = str(r.get("finished_reason") or "").lower()
                err = str(r.get("error") or "")
                self.trace.append((round(time.monotonic() - self.started_at, 2), "result", f"{status} turns={r.get('num_turns')}"))
                if self._cut or status in ("INTERRUPTED", "CANCELED") or finished == "interrupted":
                    sub = "interrupted"
                elif status == "SUCCESS":
                    sub = "success"
                elif claude.is_limit(err):
                    sub = "limited"
                    self.log(f"copy turn: usage limit: {err[:160]}")
                else:
                    sub = "error"
                    if err:
                        self.log(f"agy talker error: {err[:240]}")
                self.on_usage(self._turn_usage(r.get("usage")), None)
                self.speech.end(final=(sub == "success"))
                if sub == "interrupted":
                    # `agy` exits shortly after emitting an interrupted result; detach now so the next turn
                    # never races and writes into the dying process's stdin pipe.
                    self._detach_proc(p)
                    self.on_turn_end(sub)
                    self._idle.set()
                    return
                self.on_turn_end(sub)
                self._idle.set()
