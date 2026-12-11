"""The Codex side of the provider seam (the talker mechanism on a Codex CLI session, with the smallest model).

The two provider-specific parts of the talker mechanism, for Codex CLI (0.170), beside the Claude ones (providers.claude.ForkTalker,
door.ClaudeCodeDoor):

  CodexForkTalker   the copy: `codex exec fork <working session> --json` for the first turn (a fork needs a prompt), then
                    `codex exec resume <copy> --json` per turn. One process per turn (Codex exec has no stdin stream);
                    text comes whole per message (agent_message items), not as deltas, and is cut into sentences here;
                    interrupt = SIGINT to the turn's process. Model, prompt (developer_instructions) and read-only sandbox
                    are given per turn with --ignore-user-config, so none of the user's own MCP servers load. Passing work on
                    is the [flag: …] tag in its own text (providers.claude.Speech), not a tool.
  CodexDoor         post = `codex queue --thread <working session> --message <marker>`: Codex delivers it as a user message
                    at that session's next turn (a running session gets it at its next turn; an idle one only when resumed).
                    present = its rollout file exists (Codex exec sessions have no live process to ask).
  facts(row)        the working session's rollout lines as the follower's facts (said / step / result / read / turn_end).
"""
from __future__ import annotations

import collections
import json
import pathlib
import subprocess
import threading
import time

from .. import config
from .. import door as doors
from .. import system
from . import claude

HERE = pathlib.Path(__file__).resolve().parent
SESSIONS = system.HERE.codex_home() / "sessions"        # (~/.codex; on Windows $CODEX_HOME when set: system.py)
SESSION_INDEX = system.HERE.codex_home() / "session_index.jsonl"     # {"id", "thread_name", "updated_at"} per line
CODEX_NOTE = ("\n\nOn this call my one tool is a read-only shell. Anything the caller asks to change, or decides, I pass on with the "
              "flag tag at the end of my reply, as the phone rule says.")
TURN_END_WAIT_S = config.settings().copy.turn_end_wait_s           # the longest sending waits for the turn before to be told ended (the 5 s stop() gives a turn's
                                #  process to end); the line itself never sends while a turn is open, so this is a safety net
# Sent instead of the caller's words when a turn died before any reply was said but the copy had already saved the caller's message (a retry
# with the words would put them in its history twice). Plain and neutral: what happened, and to answer the caller's last message.
RETRY_NOTE = "(call note: my previous reply did not reach the caller. I answer their last message now.)"
QUIET_S = claude.QUIET_S      # a turn whose process puts out nothing at all for this long has hung: ended as one that died
SAVED_CHECK_S = config.settings().copy.saved_check_s             # the longest the retry waits to read the copy's saved session; past it, the caller's words are sent again
SMALLEST = "gpt-6-luna"         # `codex debug models`: "Fast and affordable model for easier tasks" (current generation)


def _write_prompt(p, text):
    """(Windows) the turn's prompt on its stdin; a process that already ended leaves its end to the reader."""
    try:
        with p.stdin as f:
            f.write(text)
    except OSError:
        pass


def rollout(session_id):
    hits = sorted(SESSIONS.glob(f"*/*/*/rollout-*-{session_id}.jsonl"))
    return hits[-1] if hits else None


def _last_user_text(path):
    """The text of the last message from the caller in a saved Codex session (None: none there). Reads the file's last 4 MB."""
    with pathlib.Path(path).open("rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - (4 << 20)))
        data = f.read()
    last = None
    for raw in data.splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        pl = row.get("payload") or {}
        if row.get("type") == "response_item" and pl.get("type") == "message" and pl.get("role") == "user":
            last = _text(pl.get("content"))
    return last


def words_saved(session_id, text, limit=SAVED_CHECK_S):
    """Did the copy's saved session already take these words as its last message from the caller? True / False, or None when it
    could not be read within `limit` seconds (the caller then sends the words again, as before)."""
    if not session_id:
        return False
    out = []

    def look():
        try:
            path = rollout(session_id)
            out.append(path is not None and text.strip() in (_last_user_text(path) or ""))
        except Exception:  # noqa: BLE001
            out.append(None)
    th = threading.Thread(target=look, daemon=True)
    th.start()
    th.join(limit)
    return out[0] if out else None


def mcp_config(name, argv, env=None):
    """`-c` overrides that give a turn one stdio MCP server (Codex's mcp_servers table), its tools approved."""
    out = ["-c", f"mcp_servers.{name}.command={json.dumps(argv[0])}",
           "-c", f"mcp_servers.{name}.args={json.dumps(list(argv[1:]))}",
           # (exec pins approvals to "never", which refuses every MCP call unless the server's tools are pre-approved:
           # measured 2026-12-05, the talker answered "approval is unavailable")
           "-c", f'mcp_servers.{name}.default_tools_approval_mode="approve"']
    for k, v in (env or {}).items():
        out += ["-c", f"mcp_servers.{name}.env.{k}={json.dumps(v)}"]
    return out


def turn_config(model, prompt_text):
    return ["--json", "-m", model, "--skip-git-repo-check", "--ignore-user-config",
            "-c", 'sandbox_mode="read-only"',
            "-c", "developer_instructions=" + json.dumps(prompt_text or "")]


class CodexForkTalker:
    """Same surface as providers.claude.ForkTalker: start, send, interrupt, stop, alive, in_turn, session_id, trace."""
    queues_mid_turn = False             # one process per turn: the caller's next words wait (in the line) until this turn has ended

    def __init__(self, parent, model, prompt_text, on_sentence, on_turn_end, log=lambda *a: None,
                 on_tool=None, on_usage=None, on_tag=None, cwd=None, extra=()):
        # parent None: a fresh session, not a fork (the orchestrator mode); extra: more config for every turn (its MCP server)
        self.parent, self.model, self.prompt, self.cwd, self.extra = parent, model, prompt_text, cwd, list(extra)
        self.on_tag = on_tag
        self.on_sentence, self.on_turn_end, self.log = on_sentence, on_turn_end, log
        self.on_tool = on_tool or (lambda n, i: None)
        self.on_usage = on_usage or (lambda u, c: None)
        self.session_id, self.p, self.started_at, self.ready_at = None, None, None, None
        self.running, self.trace, self._cut = False, [], False
        self._text, self._tries, self._said = None, 0, 0
        self._idle = threading.Event()       # set once a turn's end has been told (its reader is done), not when its process exits
        self._idle.set()
        self._gen = 0                        # the turn attempt a reader belongs to (a reader given up on is ignored)
        self._last_out = time.monotonic()    # when the turn's process last put out anything

    def start(self):
        self.started_at = time.monotonic()
        self.running = True                  # (the copy itself is made with the first turn: `exec fork` requires a prompt)

    @property
    def alive(self):
        return self.running

    @property
    def in_turn(self):
        return not self._idle.is_set()

    def argv(self, text):
        """(on Windows the prompt goes on stdin, given as "-": system.codex_prompt_on_stdin)"""
        conf = turn_config(self.model, self.prompt) + self.extra
        codex, text = system.HERE.which("codex"), "-" if system.HERE.codex_prompt_on_stdin else text
        if self.session_id is None and self.parent is None:
            return [codex, "exec", *conf, text]
        if self.session_id is None:
            return [codex, "exec", "fork", self.parent, *conf, text]
        return [codex, "exec", "resume", self.session_id, *conf, text]

    def send(self, text):
        if not self.running:
            raise RuntimeError("the talker is not running")
        if not self._idle.wait(TURN_END_WAIT_S):     # (one turn at a time; its end told first, within the bound)
            self._give_up()
        self._cut, self._text, self._tries, self._said = False, text, 0, 0
        self._acked = self._ack_spoken = False     # (the line's own acknowledgement this turn; then the talker's own one)
        self._idle.clear()
        try:
            self._run()
        except OSError:
            self._idle.set()
            raise

    def _run(self, text=None):
        """One attempt at the turn (a turn whose process dies before any of its reply was said is run once more)."""
        self._tries += 1
        self._gen += 1
        text = self._text if text is None else text
        stdin = system.HERE.codex_prompt_on_stdin
        self.p = subprocess.Popen(self.argv(text), stdin=subprocess.PIPE if stdin else subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, encoding="utf-8" if stdin else None, cwd=self.cwd,
                                  **system.HERE.child_options())
        if stdin:
            _write_prompt(self.p, text)
        self._last_out = time.monotonic()
        threading.Thread(target=self._read, args=(self.p, self._gen), daemon=True).start()
        threading.Thread(target=self._watch, args=(self.p,), daemon=True).start()

    def _watch(self, p):
        """A turn whose process is alive but puts out nothing for QUIET_S has hung: it is killed, and its reader ends the
        turn as one whose process died (run once more if nothing was said; then the copy is down)."""
        while p.poll() is None:
            time.sleep(min(1.0, QUIET_S / 4))
            if p.poll() is None and time.monotonic() - self._last_out > QUIET_S and p is self.p:
                self.log(f"copy turn: no output for {QUIET_S:.0f} s; ending it as died")
                self._kill(p)
                return

    def _kill(self, p):
        if p is not None and p.poll() is None:
            system.HERE.signal_group(p, force=True)

    def _give_up(self):
        """The turn before never told its end within TURN_END_WAIT_S (its reader is gone): it is ended as a turn whose
        process died, its process killed, its reader ignored from now on."""
        self.log(f"copy turn end did not come within {TURN_END_WAIT_S:.0f} s; ending it")
        self._gen += 1
        self._kill(self.p)
        self.on_turn_end("exited")
        self._idle.set()

    def interrupt(self):
        if self.in_turn and self.p is not None and self.p.poll() is None:
            self._cut = True
            system.HERE.signal_group(self.p)

    def stop(self):
        self.interrupt()
        if self.p is not None:
            try:
                self.p.wait(5)
            except subprocess.TimeoutExpired:
                system.HERE.signal_group(self.p, force=True)
        self.running = False

    def _sentence(self, text):
        if getattr(self, "_acked", False) and not getattr(self, "_ack_spoken", False):
            self._ack_spoken = True
            if claude._ACK_LIKE.match(text.strip()):
                return              # (I already said it when the tool call started)
        self._said += 1
        self.on_sentence(text)

    def _say(self, text):
        speech = claude.Speech(self._sentence, self.on_tag)
        speech.feed(text)
        speech.end(final=True)

    def _read(self, p, gen):
        try:
            done = self._events(p)
        except Exception as x:  # noqa: BLE001
            self.log(f"copy reader failed: {type(x).__name__}")      # (the turn ends as one whose process died)
            self._kill(p)
            done = False
        p.wait()
        if gen != self._gen:
            return                          # (given up on by send: its end was already told)
        self._ended(p, done)

    def _events(self, p):
        done, seen = False, set()
        for line in p.stdout:
            self._last_out = time.monotonic()
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            t = ev.get("type")
            item = ev.get("item") or {}
            self.trace.append((round(time.monotonic() - self.started_at, 2), t, item.get("type", "")))
            if t == "thread.started" and self.session_id is None:
                self.session_id = ev.get("thread_id")
                self.ready_at = time.monotonic() - self.started_at
            elif t == "item.completed" and item.get("type") == "agent_message" and not self._cut:
                self._say(item.get("text", ""))
            elif (t == "item.started" and item.get("type") in ("command_execution", "mcp_tool_call") and not self._said
                  and not getattr(self, "_acked", False) and not self._cut):
                # (a tool call before any word: say something now, while it runs, not after it with the result)
                self._acked = True
                self.on_sentence(claude.ack_for(item.get("tool") or "shell"))
                if item.get("type") == "command_execution" and item.get("id") not in seen:
                    seen.add(item.get("id"))
                    self.on_tool("shell", {"command": item.get("command", "")})
            elif t in ("item.started", "item.completed") and item.get("type") == "command_execution" and item.get("id") not in seen:
                seen.add(item.get("id"))
                self.on_tool("shell", {"command": item.get("command", "")})
            elif t == "turn.completed":
                self.on_usage(ev.get("usage") or {}, None)
                done = True
            elif t in ("error", "turn.failed") and claude.is_limit(json.dumps(ev)):
                self.log(f"copy turn: usage limit: {json.dumps(ev)[:160]}")
                self._limited = True
        return done

    def _ended(self, p, done):
        if getattr(self, "_limited", False) and not done:
            self._limited = False           # (its usage limit: no retry; the line may switch to a fallback talker)
            self.on_turn_end("limited")
            self._idle.set()
            return
        if not done and not self._cut and not self._said and self.running:
            # the turn's process died (killed, failed, no output) before any of the reply was said: the same words once
            # more; a second failure puts the copy down (the line keeps the caller's words). A reply cut short after part of it
            # was said is not run again.
            if self._tries < 2:
                # (on this reader thread, bounded: the line's thread never waits for it)
                saved = words_saved(self.session_id, self._text)
                self.log(f"copy turn failed (exit {p.returncode}); running it once more"
                         + (" without repeating the caller's words (already saved)" if saved else ""))
                try:
                    self._run(RETRY_NOTE if saved else None)
                    return
                except OSError:
                    pass
            self.running = False
            self.on_turn_end("lost")
            self._idle.set()
            return
        self.on_turn_end("success" if done and not self._cut else ("interrupted" if self._cut else "exited"))
        self._idle.set()                     # (after its end is told: the next turn's words never meet this turn's end)

    def delete(self):
        """Throwaway copy: remove its saved session (Codex's own `codex delete`). Never the parent."""
        if self.session_id and self.session_id != self.parent:
            subprocess.run([system.HERE.which("codex"), "delete", "--force", self.session_id], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)


class CodexDoor:
    def __init__(self, session_id, index=None):
        self.session_id, self._path = session_id, None
        self.index = pathlib.Path(index or SESSION_INDEX)
        self._index_seen = {}

    def _rollout(self):
        if self._path is None or not self._path.exists():
            self._path = rollout(self.session_id)
        return self._path

    def present(self):
        path = self._rollout()
        return doors.Presence(path is not None, "" if path else "no saved Codex session", None)

    def post(self, text):
        r = subprocess.run([system.HERE.which("codex"), "queue", "--thread", self.session_id, "--message", text],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        return (r.returncode == 0, "" if r.returncode == 0 else (r.stderr.strip().splitlines() or ["queue failed"])[-1][:200])

    def record(self):
        return self._rollout()

    def session_name(self):
        """The thread's name as Codex records it in its session index (the last entry for this thread), or None.
        Read only, streamed, and only what was appended since the last read (door.scan_appended)."""
        state = self._index_seen
        mine = self.session_id.encode()

        def take(raw):
            if raw is None:
                state["name"] = None
                return
            if mine not in raw:
                return
            try:
                row = json.loads(raw)
            except ValueError:
                return
            if isinstance(row, dict) and row.get("id") == self.session_id and isinstance(row.get("thread_name"), str):
                state["name"] = row["thread_name"].strip() or state.get("name")
        name = state.get("name")
        doors.scan_appended(self.index, state, take)
        state.setdefault("name", name)
        return state.get("name")


def _text(content):
    return "\n".join(c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") in ("output_text", "input_text"))


def facts(row):
    """One Codex rollout line -> follower facts (the same kinds as record.facts)."""
    at, p = row.get("timestamp") or "", row.get("payload") or {}
    if row.get("type") == "response_item":
        kind = p.get("type")
        if kind == "message" and p.get("role") == "assistant":
            t = _text(p.get("content"))
            return [("said", t, at)] if t else []
        if kind == "message" and p.get("role") == "user":
            t = _text(p.get("content"))
            return [("read", t, at)] if t and not t.startswith("<environment_context") else []
        if kind in ("function_call", "custom_tool_call"):
            inp = p.get("arguments") if kind == "function_call" else p.get("input")
            try:
                inp = json.loads(inp) if isinstance(inp, str) else (inp or {})
            except ValueError:
                inp = {"input": inp}
            return [("step", p.get("name") or kind, inp if isinstance(inp, dict) else {"input": inp}, at, p.get("call_id") or "")]
        if kind in ("function_call_output", "custom_tool_call_output"):
            out = p.get("output")
            out = out if isinstance(out, str) else _text(out) if isinstance(out, list) else json.dumps(out)
            return [("result", p.get("call_id") or "", out or "", at)]
    if row.get("type") == "event_msg" and p.get("type") == "task_complete":
        return [("turn_end", at)]
    return []


def presence_point(path):
    """The caller's last message in the Codex session (a user message that is not context) and the end of the turn that
    answered it. Scanned backward in 4 MB chunks so large rollout files are never loaded whole into RAM."""
    if not path:
        return None
    p = pathlib.Path(path)
    try:
        end = p.stat().st_size
    except OSError:
        return None
    after = collections.deque(maxlen=4000)
    tail = b""
    chunk = 4 << 20
    with p.open("rb") as f:
        while end > 0:
            start = max(0, end - chunk)
            f.seek(start)
            data = f.read(end - start) + tail
            lines = data.split(b"\n")
            tail, lines = (lines[0], lines[1:]) if start > 0 else (b"", lines)
            for raw in reversed(lines):
                if not raw.strip():
                    continue
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                for fct in facts(row):
                    if fct[0] == "read" and not fct[1].startswith("[my phone call"):
                        said, seen = "", None
                        for r in reversed(after):
                            for af in facts(r):
                                if af[0] == "said":
                                    said = af[1]
                                elif af[0] == "turn_end" and seen is None:
                                    seen = af[1]
                                    return {"typed_at": fct[2], "typed": fct[1], "seen_at": seen, "seen_said": said}
                        return {"typed_at": fct[2], "typed": fct[1], "seen_at": seen, "seen_said": said}
                if b'"assistant"' in raw or b'"task_complete"' in raw:
                    after.append(row)
            end = start
    return None
