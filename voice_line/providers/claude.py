"""The talker for Claude Code, a fork of the working session (design rule: the talker is a fork of the working session with its full context
kept, on its own pinned model for talking, with a system prompt for talking, and fast).

One long-lived `claude -p --resume <working session> --fork-session` process per call, stream-json in and out with partial
messages. Never resumed without --fork-session (that would write into the working session's own record). The caller's words go in as
user turns; its text comes out sentence by sentence as it streams; an interrupt (the stream-json control message) cuts a turn.
It has the read tools only. Passing work on to the computer is not a tool call: it is a tag in the reply's own text,
`[flag: do|decided|direction]`, seen by the line as it streams and never spoken (Speech below). So nothing stands between the caller's
last word and the first spoken sentence but one generation.
"""
from __future__ import annotations

import dataclasses
import json
import pathlib
import re
import subprocess
import threading
import time

from .. import caller
from .. import system

from .. import config

HERE = pathlib.Path(__file__).resolve().parent
_END = re.compile(r"([.!?])\s+")
SILENT = "[silent]"         # the talker's way to say nothing; never spoken, wherever it appears
_WORD = re.compile(r"\w")
# The line's own acknowledgement when the talker calls a tool before saying anything (mdad 2026-12-11: "on it" came only
# after the work, with the result). Its own short acknowledgement that then comes first in the reply is not said again.
ACK_DO, ACK_LOOK = "On it.", "Let me check."
TOOL_PROGRESS_S = 14.0      # speak a short milestone update when chained tool calls keep silence this long
DO_TOOLS = ("send_message", "start_session", "fork_session", "run_command", "stop_session", "answer_prompt",
            "change_settings", "dismiss_stall")
SILENT_TOOLS = ("remember", "recall", "dismiss_stall")  # instant internal bookkeeping: never blurt "Let me check."
_ACK_LIKE = re.compile(r"^(ok(ay)?[,.]?\s*)?(on it|let me (check|look|see)( that| now)?|checking( now)?|one (moment|sec(ond)?)|"
                       r"sure|got it)[.!]?$", re.I)


def ack_for(tool):
    """The acknowledgement for a turn whose first act is this tool call: doing for the ones that act, looking for reads."""
    return ACK_DO if any(tool.endswith(t) for t in DO_TOOLS) else ACK_LOOK


def progress_for(tool, inp=None):
    """A brief, natural spoken milestone when a multi-step tool chain goes silent for >TOOL_PROGRESS_S."""
    name = (tool or "").split("__")[-1]
    inp = inp if isinstance(inp, dict) else {}
    if name in ("Bash", "shell", "exec_command"):
        desc = clean_spoken(str(inp.get("description") or ""))
        desc = re.sub(r"[/\\~]\S+", "", desc).strip(" .,:;-")
        if 4 <= len(desc) <= 65 and not re.search(r"[{}<>|`$]", desc):
            return f"Still working: {desc}."
        cmd = str(inp.get("command") or "")
        return "Still checking on the remote server." if re.search(r"\bssh\b", cmd) else "Still running a check."
    return {
        "search_sessions": "Still searching earlier sessions.",
        "read_session": "Still reading the session log.",
        "read_cards": "Still checking the latest status.",
        "session_screen": "Checking the terminal screen.",
        "send_message": "Sending that over now.",
        "start_session": "Opening that session now.",
        "fork_session": "Branching that session now.",
        "Read": "Still reading the files.",
        "Grep": "Still searching the files.",
        "Glob": "Still checking the files.",
        "WebSearch": "Still checking online.",
        "WebFetch": "Still checking online.",
    }.get(name, "Still working on it.")
_BRACKET = re.compile(r"[\[\]]")


# A turn of the copy with no output of any kind for this long has hung, and is ended as one whose process died. Measured
# on Codex exec (smallest model, 2026-11-30): thinking gaps up to 4.4 s; nothing at all is put out while a shell command
# runs (a 30 s command gave a 15.5 s silence). So the bound is the longest tool run allowed, set far above both.
QUIET_S = config.settings().copy.silent_turn_s
READ_TOOLS = "Read,Grep,Glob,WebSearch,WebFetch"   # the talker reads and looks up; passing work on is the flag tag, not a tool
ORCHESTRA_TOOLS = READ_TOOLS + ",Bash"            # orchestrator talker can also run quick local shell checks (--help, git status, tmux ls)
_GREET = re.compile(r"^(?:hi|hey|hello)(?:[,\s]+\w+){0,2}[.!]?$", re.I)
_SOURCES_TAIL = re.compile(r"(?i)\b(?:sources|references)\s*:\s*(?:[\s,;()\-]*https?://\S+[\s,;()\-]*)+$")
_URL_PAREN = re.compile(r"\(\s*(?:https?://|www\.)[^\s)]+\s*\)")
_URL_BARE = re.compile(r"(?:https?://|www\.)\S+")
_EMPTY_SOURCES = re.compile(r"(?i)\b(?:sources|references)\s*:\s*[.,;:\s]*$")


_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:https?://|file:///)[^)]+\)")


def clean_spoken(sentence):
    """Strip URLs, web-search Sources blocks, and markdown formatting so TTS reads clean natural prose."""
    s = _MD_LINK.sub(r"\1", sentence or "")
    s = _SOURCES_TAIL.sub("", s)
    s = _URL_PAREN.sub("", s)
    s = _URL_BARE.sub("", s)
    s = re.sub(r"\(\s*\)", "", s)
    s = _EMPTY_SOURCES.sub("", s)
    # Strip markdown emphasis, inline code backticks, leading bullets and heading hashes (including after newlines)
    s = re.sub(r"(?m)^\s*#{1,6}\s+", "", s)
    s = re.sub(r"(?m)^\s*[-*•]\s+", "", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"__([^_]+)__", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    s = re.sub(r"[,;]\s*[,;]+", ",", s)
    return " ".join(s.split()).strip(" ,;:")


class Speech:
    """The reply as it streams -> the sentences to speak, and its tags. Design rule: no text inside square
    brackets is ever spoken. A span [flag: …] is a flag tag (its inner text goes to on_tag); [silent] and any other span is a
    note, kept off the voice. Spans are cut out as they close, before the text is cut into sentences, so a tag split across
    stream chunks or sitting inside a sentence is still seen, and a sentence holding one is spoken without it.
    An opening bracket silences the voice until ITS closing bracket (brackets inside it nest), however long the span; one that
    never closes silences the rest of the reply. (A length limit after which an open span was spoken read a long note aloud.)
    The note's text is only kept off the voice here: the reply as written, notes and all, stays in the copy's own record."""

    def __init__(self, on_sentence, on_tag=None):
        self.on_sentence, self.on_tag = on_sentence, on_tag or (lambda inner: None)
        self.buf, self.span, self.depth = "", None, 0

    def feed(self, text):
        while text:
            if self.span is not None:
                m = _BRACKET.search(text)
                if m is None:
                    self.span += text
                    break
                self.span, text = self.span + text[:m.start()], text[m.end():]
                if m.group() == "[":                        # (a bracket inside the span: it nests)
                    self.span, self.depth = self.span + "[", self.depth + 1
                    continue
                if self.depth:
                    self.span, self.depth = self.span + "]", self.depth - 1
                    continue
                inner, self.span = self.span, None
                if inner.strip().lower().startswith("flag"):
                    self.on_tag(inner.strip())
            else:
                i = text.find("[")
                if i < 0:
                    self.buf, text = self.buf + text, ""
                else:
                    self.buf, self.span, text = self.buf + text[:i], "", text[i + 1:]
        self._sentences()

    def _say(self, sentence):
        sentence = clean_spoken(sentence)
        if _WORD.search(sentence):              # (what a span or URL strip leaves behind, a lone "." or ",", is not a sentence)
            self.on_sentence(sentence)

    def _sentences(self):
        while True:
            m = _END.search(self.buf)
            if not m:
                return
            self._say(self.buf[:m.end(1)])
            self.buf = self.buf[m.end():]

    def flush(self):
        """A text block of the reply ended: what is left of it is a whole sentence and is spoken now. The model writes a block's
        last sentence with no space after its full stop, so the splitter would hold it until the next block's text, which comes
        only after the tool call between them ("Let me check." was heard after the slow tool, glued to the answer). An open
        bracket span stays open: its text is never spoken."""
        rest, self.buf = self.buf, ""
        self._say(rest)

    def end(self, final=True):
        """The turn ended: the rest is spoken only when it ended whole; an unclosed span is dropped."""
        rest, self.buf, self.span, self.depth = self.buf, "", None, 0
        if final:
            self._say(rest)


def fork_command(session, model, prompt_file=None, tools=READ_TOOLS, at=None, caller_name=""):
    """The measured command line (2026-11-28, voice-fork-talker-design §6): the read tools and no MCP server at all."""
    mcp = {"mcpServers": {}}
    cmd = [system.HERE.which("claude"), "-p", "--resume", session, "--fork-session", "--model", model,
           "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
           "--tools", tools, "--strict-mcp-config", "--mcp-config", json.dumps(mcp), "--setting-sources", "user",
           "--allowedTools", ",".join(t for t in tools.split(",") if t)]
    if at:                      # (the replay: the session as it was at a past message)
        cmd += ["--resume-session-at", at]
    if prompt_file:
        # (2026-11-30, measured on 2.1.326: with the default snapshot "on", a resumed fork sends the PARENT's recorded system
        # prompt and this appended text never reaches the model; "off" renders the prompt, this text included, every request)
        cmd += ["--system-prompt-snapshot", "off", "--append-system-prompt",
                caller.with_name(pathlib.Path(prompt_file).read_text(), caller_name)]
    return cmd


def orchestra_command(model, prompt_text, mcp_argv, tools=READ_TOOLS, env=None):
    """The orchestrator talker (docs/orchestrator.md): a fresh session per call, not a fork, never saved (it is the call's
    own; it must not show in the session index); the read tools and the one MCP server of the session tools."""
    mcp = {"mcpServers": {"sessions": {"type": "stdio", "command": mcp_argv[0], "args": list(mcp_argv[1:]),
                                       "env": dict(env or {})}}}
    allowed = [t for t in tools.split(",") if t] + ["mcp__sessions"]
    return [system.HERE.which("claude"), "-p", "--model", model, "--no-session-persistence",
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--tools", tools, "--strict-mcp-config", "--mcp-config", json.dumps(mcp), "--setting-sources", "user",
            "--permission-prompts", "none", "--allowedTools", ",".join(allowed), "--append-system-prompt", prompt_text]


LIMIT = re.compile(r"(?i)usage limit|hit your (?:\w+ )?limit|limit (?:reached|exceeded)|rate.?limit|quota|\b429\b|"
                   r"out of (?:extra )?usage|credit balance is too low")


def is_limit(text):
    """A turn's error text that says the provider's usage limit (or quota) is reached: not a passing overload."""
    return bool(text) and bool(LIMIT.search(str(text)))


@dataclasses.dataclass
class TalkerConfig:
    command: object                 # call id -> argv; the real one is fork_command
    calls_dir: object               # where the call transcripts are kept
    wake: object = None             # called (from the reader thread) when something arrived: the line pumps
    turn_rule: object = None        # text attached to each of the caller's messages to the fork (None: line.PHONE_RULE; "": none)
    make: object = None             # provider seam: (argv-less) factory(call, on_sentence, on_end, log, on_tool, on_usage, on_tag)
                                    # -> a talker with start/send/interrupt/stop/alive/in_turn/session_id (None: Claude fork)
    presence: object = None         # record path -> the caller's presence point (default record.presence_point; the replay: as of then)
    # the orchestrator mode (orchestra.on; docs/orchestrator.md): no working session; the talker's own updates and pick-up
    pickup: object = None           # call id -> the pick-up turn's text (None: line.pickup_note from the working session)
    update_head: str | None = None  # the head and rule of an update (None: line.UPDATE_HEAD, line.UPDATE_RULE)
    update_rule: str | None = None
    work_busy: object = None        # () -> True while work the talker started runs (the thinking sound)
    show_own_tools: bool = False    # the talker's own tool calls are shown under the orb (the orchestrator mode)
    session_title: object = None    # a session's handle or cli:id -> its title (the talker's tool lines name it by it)
    fallbacks: tuple = ()           # (label, make) talkers to switch to, in order, on a usage limit (copy.fallback)
    fallback_hold_s: float = 3600.0 # after a limit, calls start on the fallback this long
    pre_turn: object = None         # () -> a call note for the caller's next message ("": none): verify-before-speak
                                    # (the orchestrator's fresh check: sessions that wrote since the talker last read them)


class ForkTalker:
    """One call's fork. Callbacks run on the reader thread: on_sentence(text) per complete sentence of the streaming reply,
    on_turn_end(subtype) when the turn ends ("success", "interrupted", ...), on_tag(inner text) per [flag: …] tag."""

    queues_mid_turn = True              # one stream for the call: the caller's next words can be written while a turn runs

    def __init__(self, argv, on_sentence, on_turn_end, env=None, log=lambda *a: None, on_tool=None, on_usage=None, on_text=None,
                 on_tag=None, on_thinking=None):
        self.argv, self.on_sentence, self.on_turn_end, self.env, self.log = argv, on_sentence, on_turn_end, env, log
        self.on_tool = on_tool or (lambda name, inp: None)       # the talker's own tool calls (for the call transcript)
        self.on_usage = on_usage or (lambda usage, cost: None)   # each turn's token usage (seat cost)
        self.on_text = on_text or (lambda: None)                 # the first text of each turn (the call's numbers: first token)
        self.on_thinking = on_thinking or (lambda text: None)    # the talker's thinking as it streams (shown under the orb, never spoken)
        self.text_seen = False
        self.p = None
        self.acked = self.ack_spoken = False    # (this turn: the line said its own acknowledgement / then the talker's first)
        self.turn_kind = "caller"               # set by Line._send_fork: "pickup" | "update" | "caller" | ...
        self._greeted = False                   # (suppress a repeated "Hi mdad." after a tool call in the same turn)
        self.progress_s = TOOL_PROGRESS_S       # silence budget before narrating a chained tool step
        self._last_spoke_at = 0.0
        self._last_progress = ""
        self._say_sentence = on_sentence
        self.speech = Speech(self._sentence, on_tag)
        self.in_turn = self.turn_started = False
        self._pending_turns = 0
        self._write_lock = threading.Lock()
        self.ready_at = None
        self.session_id = None          # the fork's own new session id (its init message): its transcript can be removed
        self.started_at = None
        self.trace = []                 # (seconds since start, event type, short detail): for the record and for tests

    def start(self):
        self.started_at = time.monotonic()
        self.p = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, bufsize=1, cwd=str(pathlib.Path.home()), env=self.env)
        self.last_out = time.monotonic()
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        """A turn with no output of any kind from the process for QUIET_S has hung: the process is killed (its reader then
        ends the turn as a died one; the line keeps the caller's words if nothing of it was said)."""
        while self.alive:
            time.sleep(min(1.0, QUIET_S / 4))
            if self.alive and self.in_turn and time.monotonic() - self.last_out > QUIET_S:
                self.log(f"copy turn: no output for {QUIET_S:.0f} s; ending it as died")
                self.p.kill()
                return

    @property
    def alive(self):
        return self.p is not None and self.p.poll() is None

    def _sentence(self, text):
        """A sentence of the reply -> the voice; right after my own acknowledgement, the talker's own one is not said again."""
        s = text.strip()
        if self.acked and not self.ack_spoken:
            self.ack_spoken = True
            if _ACK_LIKE.match(s):
                return
        if _GREET.match(s):
            if self._greeted:
                return
            self._greeted = True
        self._last_spoke_at = time.monotonic()
        self._last_progress = ""
        self._say_sentence(text)

    def send(self, text):
        now = time.monotonic()
        self.last_out = now
        self._last_spoke_at = now
        self._last_progress = ""
        self.in_turn, self.turn_started, self.text_seen = True, False, False
        self.acked = self.ack_spoken = self._greeted = False
        self._write({"type": "user", "message": {"role": "user", "content": text}})

    def interrupt(self):
        if self.in_turn:
            self._write({"type": "control_request", "request_id": f"int{time.monotonic_ns()}", "request": {"subtype": "interrupt"}})

    def stop(self):
        if self.p is not None and self.p.poll() is None:
            try:
                self.p.stdin.close()
            except OSError:
                pass
            try:
                self.p.wait(3)
            except subprocess.TimeoutExpired:
                self.p.kill()

    def _write(self, obj):
        with self._write_lock:
            if not self.alive:
                raise RuntimeError("the talker is not running")
            self.p.stdin.write(json.dumps(obj) + "\n")
            self.p.stdin.flush()

    def _read(self):
        try:
            self._events()
        except Exception as x:  # noqa: BLE001
            # (the reader failed: nothing more of the copy can be heard; it is stopped and its turn ends as a died one)
            self.log(f"copy reader failed: {type(x).__name__}")
            if self.p.poll() is None:
                self.p.kill()
            self.in_turn = False
        self.on_turn_end("exited")

    def _events(self):
        for line in self.p.stdout:
            self.last_out = time.monotonic()
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            t = ev.get("type")
            if t in ("assistant", "user", "result"):
                detail = ""
                if t == "assistant":
                    blocks = (ev.get("message") or {}).get("content") or []
                    detail = ",".join(b.get("type", "") + (":" + b.get("name", "") if b.get("type") == "tool_use" else "")
                                      for b in blocks)
                    for b in blocks:
                        if b.get("type") == "tool_use":
                            tname, tinp = b.get("name", ""), b.get("input") or {}
                            self.on_tool(tname, tinp)
                            now = time.monotonic()
                            if (self.in_turn and self.turn_kind != "update"
                                    and self.progress_s > 0 and now - self._last_spoke_at >= self.progress_s):
                                msg = progress_for(tname, tinp)
                                if msg == self._last_progress:
                                    msg = "Still working on it." if msg != "Still working on it." else ""
                                if msg:
                                    self._last_spoke_at = now
                                    self._last_progress = msg
                                    self._say_sentence(msg)
                elif t == "result":
                    detail = f'{ev.get("subtype")} turns={ev.get("num_turns")}'
                self.trace.append((round(time.monotonic() - self.started_at, 2), t, detail))
            if t == "system" and ev.get("subtype") == "init" and self.ready_at is None:
                self.ready_at = time.monotonic() - self.started_at
                self.session_id = ev.get("session_id")
            elif t == "stream_event":
                self.turn_started = True
                e = ev.get("event") or {}
                cb = e.get("content_block") or {}
                if (e.get("type") == "content_block_start" and cb.get("type") == "tool_use" and self.in_turn
                        and self.turn_kind not in ("pickup", "update")
                        and not self.text_seen and not self.acked
                        and not any((cb.get("name") or "").endswith(t) for t in SILENT_TOOLS)):
                    # (a slow tool call comes before any word: say something now, before it runs, not after it with the result)
                    self.acked = True
                    self._last_spoke_at = time.monotonic()
                    self._say_sentence(ack_for(cb.get("name") or ""))
                if e.get("type") == "content_block_stop" and self.in_turn:
                    self.speech.flush()             # (the block's last sentence goes now, before a tool call that follows it)
                d = e.get("delta") or {}
                if d.get("type") == "thinking_delta" and self.in_turn and d.get("thinking"):
                    self.on_thinking(d["thinking"])
                if d.get("type") == "text_delta" and self.in_turn:
                    if not self.text_seen:
                        self.text_seen = True
                        self.on_text()
                    self.speech.feed(d.get("text", ""))
            elif t == "result" and self.in_turn and (self.turn_started or ev.get("num_turns")):
                # (a fork replays its parent's state at start and emits empty results, num_turns 0: not this turn's end)
                sub = ev.get("subtype") or "success"
                if ev.get("is_error") and is_limit(ev.get("result")):
                    sub = "limited"             # (the provider's usage limit: the line may switch to a fallback talker)
                    self.log(f"copy turn: usage limit: {str(ev.get('result'))[:160]}")
                self.on_usage(ev.get("usage") or {}, ev.get("total_cost_usd"))
                self.speech.end(final=(sub == "success"))
                self.in_turn = False
                self.on_turn_end(sub)
