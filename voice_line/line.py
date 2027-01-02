"""The line. The thin runtime between the core and the world. It feeds the core its inputs (the caller's voice from the audio shell, the
door's presence, the copy's sentences, time), carries out the core's effects (the thread file, the mouth, the copy), and passes
the working session's record to the copy as updates. It decides nothing."""
from __future__ import annotations

import collections
import json
import os
import pathlib
import queue
import re
import time

from . import call_record
from . import config
from . import core as C
from . import handoff as handoffs
from . import page_state
from . import record as records
from .providers import claude
from . import telemetry

# Design rule: one mind in two seats. Everything the line writes, to the phone seat and into the call record, is in the first
# person: the computer's work arrives as my own memory, the call record reads as my own call. Nothing names another party.
# the exact texts below.
UPDATE_HEAD = ("(at the computer, since the last update, I wrote and did the following. None of it has been spoken on this "
               "call.)")
UPDATE_RULE = ("(I speak only if the caller would want to hear it now: something they asked for is finished, something "
               "failed, or they must decide; and only what my own sentences on this call do not already hold. Otherwise I reply exactly "
               "[silent] and nothing else.)")
BESIDE_HEAD = "(what I have already said on this call about it, from my call record:"
BESIDE_SINCE_FLAG = 8       # with a flag raised on this call: my sentences since the turn that raised it, at most this many
BESIDE_LAST = 4             # with none: my last few sentences
# The phone rule rides on each of the caller's messages (rules in the appended system prompt lost to the session's habits in a replay;
# attached to the message they held). Not written into the call record.
PHONE_RULE = ("(phone rule: I answer the caller in one short sentence, two at most, never more than three, and my first sentence "
              "comes before any look-up; I speak as \"I\" and never name another party: no \"session\", \"talker\", "
              "\"copy\", \"computer side\" or \"agent\". When the caller asks for an act now, gives a decision, or a design talk has "
              "settled, I end my reply with one tag: [flag: do], [flag: decided] or [flag: direction], and for direction "
              "[flag: direction from N] with N the call-record line where that talk began. A question I can answer, a concern "
              "the caller is still thinking through, agreement in the middle of a walk-through, or a point about how I myself behave "
              "is not a flag. I never promise a change to how I myself behave: I say the point is noted for the design. "
              "Anything not meant for the caller goes in "
              "square brackets and is never spoken. I reply exactly [silent] only when there is nothing to say, never to a "
              "decision or an ask.)")
# A fact told at pick-up. When the copy starts, Claude Code itself queues into its first turn notices about
# background tasks, agents and shells of the record it was forked from (failed, stopped, "didn't finish before the previous
# session ended"). They describe the copy's own new process, which has none of them; the working session's are alive and not
# visible to the copy. The line cannot remove them (they are added inside the copy's process; no flag of `claude` stops them).
START_NOTICES_FACT = ("(a fact about my start on this call: any notice about background tasks, agents or shells that came as I "
                      "picked up this call, such as one saying they failed, were stopped, or «didn't finish before the "
                      "previous session ended», is about my own new process on this call, which started with none of them. "
                      "It says nothing about the work at the computer, whose tasks, agents and shells I cannot see from "
                      "here. What the work at the computer is doing I know only from my memory up to this call and from "
                      "the \"(at the computer, since the last update …)\" entries that come to me on it. I do not report "
                      "such notices to the caller as events.)")
PICKUP_RULE = "(phone rule: I greet the caller in one or two short sentences, the most important new thing first.)"
FLAG_KINDS = ("do", "decided", "direction")
_FLAG = re.compile(r"^flag\s*:\s*(do|decided|direction)(?:\s+from\s+(\d+))?\s*$", re.I)
_QUIET_ASK = re.compile(
    r"\b(?:shut\s+up|be\s+quiet|stay\s+quiet|be\s+silent|stay\s+silent|go\s+silent|stop\s+talking|"
    r"don'?t\s+(?:talk|speak|say\s+anything)|mute|"
    r"hold\s+on|one\s+sec(?:ond)?|wait\s+a\s+sec(?:ond)?|give\s+me\s+a\s+(?:sec(?:ond)?|moment|minute))\b",
    re.I,
)
_QUIET_ONLY = re.compile(r"^\s*(?:stop|enough|hush|shh|quiet|silent|wait|never\s*mind)[.!?, ]*$", re.I)
SILENT_NUDGE = ("(call note: my last reply to the caller produced no spoken words; the caller is waiting on the line. "
                "I answer their last message aloud briefly now.)")


def _caller_words(e_text):
    """Plain spoken words of a ToTalker payload (header and second-reading annotation stripped)."""
    body = e_text.split("\n", 1)[1] if "\n" in e_text else e_text
    lines = [ln.strip() for ln in body.splitlines()
             if ln.strip() and not (ln.startswith("(second reading: ") and ln.endswith(")"))]
    return " ".join(lines) or body.strip()
# the call record's own labels: the caller's words as I heard them, my sentences as heard, cut or never said
HEARD, ALSO_HEARD, SAID, CUT, NOT_SAID = "I heard", "I also heard", "I said", "I was cut before saying", "I did not say"
UPDATE_SETTLE_S = config.settings().copy.update_settle_s       # entries arriving within this of each other go together in one delivery
MAX_UPDATE_LINES = 16       # cap one update burst so a long multi-session stretch never bloats talker context
_URGENT_UPDATE_MARKERS = (
    "WAITING ON YOU", "WITH A RESULT", "failed:", "stopped unfinished",
    "new file", "(freshness)", "tell the caller", "answer_prompt",
)


def _trim_updates(lines, limit=MAX_UPDATE_LINES):
    """Keep all urgent update entries plus the newest routine entries up to `limit`, preserving original order."""
    if len(lines) <= limit:
        return list(lines)
    urgent_idx = {i for i, ln in enumerate(lines) if any(m in ln for m in _URGENT_UPDATE_MARKERS)}
    budget = max(1, limit - 1)          # reserve 1 slot for the omission summary line
    if len(urgent_idx) >= budget:
        keep = set(sorted(urgent_idx)[-budget:])
    else:
        routine_idx = [i for i in range(len(lines)) if i not in urgent_idx]
        keep = urgent_idx | set(routine_idx[-(budget - len(urgent_idx)):])
    omitted = len(lines) - len(keep)
    trimmed = [lines[i] for i in range(len(lines)) if i in keep]
    return [f"(… {omitted} earlier routine update entries omitted; call read_cards for current state)"] + trimmed
INLINE_CHARS = 600          # a result or tool input longer than this is given by its place in the record, not inline
# What the hand-off's watch saw (handoff.py), told to me as an update. Never silent: a hand-off that started
# no turn, or whose turn could not use its tools, is told with its real reason, so I can say so to the caller at once.
HANDOFF_FAILED = "what I passed on to my work at the computer did not go through: {why}. Nothing of it is being done there."
HANDOFF_WAITING = "what I passed on to my work at the computer has not gone in yet: {why}."
HANDOFF_LATE = "what I passed on to my work at the computer, which I had found not taken in, was taken in after all."
HANDOFF_HELD = ("what I passed on to my work at the computer has not gone in: {why}. Nothing of it is done until someone "
                "approves it there.")
# a hand-off's event -> its event sound (sound_sets.EVENTS): taken in = sent; not gone in yet = it waits for you
HANDOFF_SOUND = {"started": "sent", "held": "held", "failed": "error", "waiting": "needs_you"}
HANDOFF_UNTOLD = "(a fact from before this call: {text})"
TAKEOVER = ("(call note: the talker before you on this call stopped: its provider's usage limit is reached. You are {label} "
            "and take this call over now, mid-way. Say in one short sentence that you switched to {label} because of the "
            "usage limit, then carry on. The call so far, from its record:\n{record}\n"
            "The caller's last words, not answered yet: «{words}»)")
MANUAL_SWITCH = ("(call note: the caller switched this call's talker to {label}. Say in one short sentence that you "
                 "switched to {label} and are ready, then carry on. The call so far, from its record:\n{record})")
BUSY_STALE_S = 900.0        # a tool call counts as running at most this long after the last line of the session's record
THINKING_FRESH_S = 8.0      # the talker's thinking is shown for this long after its last piece
ACTIVITY_CHARS = 90         # the line under the orb: the end of the thinking, about this many characters
                            # (a session that died in the middle of a tool call writes no result)


def _hms(at):
    return (at or "")[11:19] + "Z" if at and len(at) >= 19 else ""


def update_line(fact, record_path):
    """One record fact -> one labelled line for the talker (None: not delivered). Nothing is summarised: what is too long is
    given by its line in the record, which the talker can read with its own Read tool."""
    kind = fact[0]
    if kind == "said":
        return f"[{_hms(fact[2])}] wrote: {fact[1]}"
    if kind == "step":
        name, inp, at = fact[1], fact[2], fact[3]
        line = fact[5] if len(fact) > 5 else None
        body = json.dumps(inp, ensure_ascii=False)
        if len(body) > INLINE_CHARS:
            short = {k: (v if not isinstance(v, str) or len(v) <= 200 else v[:200] + f"… ({len(v)} chars)") for k, v in inp.items()}
            body = json.dumps(short, ensure_ascii=False) + (f" (whole at {record_path} line {line})" if line else "")
        return f"[{_hms(at)}] step {name}: {body}"
    if kind == "result":
        name, text, at, line = fact[1], fact[2] or "", fact[3], fact[4]
        if len(text) > INLINE_CHARS:
            return f"[{_hms(at)}] result of {name}: {text.count(chr(10)) + 1} lines, {len(text)} chars; read it at {record_path} line {line}"
        return f"[{_hms(at)}] result of {name}: {' '.join(text.split())}"
    return None


def parse_flag(inner):
    """The inner text of a [flag: …] tag -> (kind, from line or None), or None when it is not one of the three kinds."""
    m = _FLAG.match(inner.strip())
    if not m:
        return None
    return m.group(1).lower(), (int(m.group(2)) if m.group(2) else None)


def pickup_note(call, calls_dir, now_path, presence):
    """The phone seat's first turn, built by the line."""
    parts = [f"(call note: the call has started (call {call}). The caller is on the phone now and hears only what I say. I "
             "greet the caller and tell them briefly, in my own words, what is new for them; I do not go over what they "
             "already know.)"]
    if presence:
        seen = (f" and the reply they saw there ended at {_hms(presence['seen_at'])}"
                + (f", ending «{presence['seen_said'][-160:]}»" if presence.get("seen_said") else "")) if presence.get("seen_at") else ""
        parts.append(f"The caller was last at the computer at {_hms(presence['typed_at'])}: their last typed message began "
                     f"«{presence['typed'][:160]}»{seen}. They have seen everything up to there.")
    else:
        parts.append("The caller has not typed to me at the computer in this conversation.")
    parts.append(START_NOTICES_FACT)
    earlier = sorted(p for p in pathlib.Path(calls_dir).glob("call-*.txt") if p != pathlib.Path(now_path))
    if earlier:
        last = earlier[-1]
        heard = [ln for ln in last.read_text().splitlines() if any(f"  {w}:" in ln for w in (HEARD, ALSO_HEARD, SAID, CUT, NOT_SAID, "call"))]
        parts.append(f"My last call with the caller ({last}), as my call record has it (\"{SAID}\" lines they heard; \"{CUT}\" "
                     f"and \"{NOT_SAID}\" lines they did not):\n" + "\n".join(heard[-40:]))
        if len(earlier) > 1:
            parts.append("My older call records: " + ", ".join(str(p) for p in earlier[-6:-1]))
    parts.append(PICKUP_RULE)
    return "\n\n".join(parts)


class Transcript:
    """The voice thread's one file. Lines are only added; a torn last line (power cut) is cut off and kept beside the file."""

    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.torn = None

    def load(self):
        if not self.path.exists():
            return []
        data = self.path.read_bytes()
        out, at, good_end = [], 0, 0
        for raw in data.splitlines(keepends=True):
            start, at = at, at + len(raw)
            if not raw.strip():
                good_end = at
                continue
            try:
                if not raw.endswith(b"\n"):
                    raise ValueError("the last line has no end")
                entry = json.loads(raw.decode("utf-8"))
            except ValueError:
                if data[at:].strip(b" \t\r\n\0"):
                    raise ValueError(f"{self.path}: a damaged line at byte {start} with whole lines after it; this is not a torn tail")
                break
            out.append(entry)
            good_end = at
        if good_end < len(data):
            kept = self.path.with_name(self.path.name + time.strftime(".torn-%Y%m%dT%H%M%SZ", time.gmtime()))
            kept.write_bytes(data[good_end:])
            with self.path.open("r+b") as f:
                f.truncate(good_end)
                f.flush()
                os.fsync(f.fileno())
            self.torn = (len(data) - good_end, str(kept))
        return out

    def add(self, entry):
        fd = os.open(str(self.path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            data = (json.dumps(entry, ensure_ascii=False) + "\n").encode()
            if os.write(fd, data) != len(data):
                raise OSError("short transcript write")
            if entry.get("k") in ("caller", "end", "post", "got", "hold") or entry.get("what") in ("owed", "presence"):
                os.fsync(fd)            # (held words and endings must survive a crash: R1, R6)
        finally:
            os.close(fd)


class Line:
    def __init__(self, transcript, door, follower, clock=time.time, log=None, *, talker, handoff=None, handoff_markers=True,
                 approvals=None):
        if talker is None:
            raise ValueError("the line needs a talker (providers.claude.TalkerConfig): a copy of the working session per call")
        self.transcript, self.door, self.follower, self.clock = transcript, door, follower, clock
        self.talker = talker            # providers.claude.TalkerConfig: a copy (fork) of the working session per call
        # (handoff.py) the one way in to the working session, and its watch; the markers go through it unless the line has no
        # working session of its own (orchestra mode: there it carries only the talker's messages to session.id)
        self.handoff = handoff or handoffs.Direct(door)
        self.handoff_markers = handoff_markers
        self.approvals = approvals      # (approvals.Approvals or None) the caller's yes to what waits on them on their platform
        self.handoff_untold = []        # hand-off failures seen with no call open: told at the next pick-up
        self.fork, self.call_rec, self.call_id = None, None, None
        self.active_provider = getattr(talker, "provider", "") or ""
        self.active_model = getattr(talker, "model", "") or ""
        self.on_talker_change = None
        self.limited_at, self.limited_idx, self.talker_idx, self._fork_cbs = None, 0, 0, None   # (copy.fallback)
        self.from_fork = queue.Queue()  # ("sentence", text) | ("end", subtype): from the fork's reader thread
        self.fork_turn, self.flag_from = 0, 1
        self.pid_owner = {}             # (numbers only) a piece of the copy's reply -> the turn it belongs to
        self.unended = collections.deque()  # (numbers only) turns sent and not yet ended, oldest first: what the copy sends belongs to the oldest
        self.turn_uids, self.waiting_uids = [], []   # the caller's posts carried by the copy's current turn / by caller_waiting
        self.turn_said = 0              # sentences the copy's current turn has produced
        self.turn_open = False          # a turn was sent whose end has not been pumped yet (its process may already be gone)
        # Design rule: what the caller did not hear of mine (a cut, sentences never said) is told
        # to me ONCE, with my very next turn of whatever kind (the caller's words, an update), and never carried past it.
        self.notes = []                 # call notes owed to my next turn (a cut note)
        self.never = []                 # my sentences never said since my last turn was sent (one note with the next turn)
        self.fork_kind = None           # what the fork's current turn answers: the "caller" (the caller's words), an "update", the "pickup"
        self.caller_waiting = []        # queued (head, rest, words) caller turns waiting for an open/dropping turn to end
        self.updates, self.update_newest = [], 0.0
        self.usage = []                 # (kind, usage, cost) per fork turn: the seat cost
        self.markers_owed = []          # ended markers the door refused: posted again at every look until they go
        self.last_caller = None         # (fork turn, the caller's words) of the caller's last message to the copy
        self.unanswered_caller = []     # [(fork turn, words), ...] sent to the copy whose answer has not sounded yet
        self._silent_retried = False    # True once a silent direct-caller turn has already been nudged once
        self.dropping = False           # a superseded turn of the copy is ending: what it still says is not spoken
        self.telemetry = telemetry.Telemetry(on_line=self._timing_line)
        self.inbox = queue.Queue()      # (orchestrator mode) update lines from the runs' threads, taken in on the line's thread
        self.media_wait = None          # a call whose sound has not connected yet: no record, no marker, no copy until it does   # the call's numbers (measured here, shown on the page)
        # what the page shows beside the conversation (page_state): the copy's start and its first read, the working session's
        # tool calls; and whether the working session is in a turn (the working sound)
        self.copy_state, self.pickup = None, None   # None | "up" | "failed: <why>";  None | "reading" | "done" | "failed: <why>"
        self.tools_open, self.session_seen = 0, 0.0     # the working session's tool calls started and not yet ended
        self.tool_starts = 0            # the working session's tool calls started, in all (one tool-call sound each)
        self.sound_events = {}          # event -> how many so far (sent, finished, needs_you, held, error): one event sound each
        self.session_busy = False       # the working session is in a turn (any line of its record but a turn end)
        self.there_why = ""             # why the working session is away (the door's word), for the page
        self.tools, self.tools_n = collections.deque(maxlen=page_state.TOOL_KEEP), 0
        self.thinking_text, self.thinking_at = "", -1e9    # the talker's latest thinking (shown under the orb, never spoken)
        self.core = C.Core(transcript.load())
        self.mouth = None
        self.log = log or (lambda *a: None)
        self.on_view = None
        self.trace = []                 # (at, input, effects): the replay's evidence
        self.keep_trace = False
        if transcript.torn:
            self.log(f"thread: cut a torn tail of {transcript.torn[0]} bytes (kept at {transcript.torn[1]})")

    # ------------------------------------------------------------------------------------------------- inputs in
    def feed(self, inp, media_pending=False):
        if isinstance(inp, C.CallStart):
            if media_pending:               # (a WebRTC call: nothing of the phone seat until its sound connects)
                self.media_wait = inp.call
            else:
                self._call_start(inp.call)
        at = self.clock()
        if self.call_rec is not None:
            self._measure(inp, at)
        if self.approvals is not None and isinstance(inp, C.CallerVoiceOn):
            self.approvals.voice_on(at)     # (an answer to a read-back is words whose voice began after it ended)
        effects = self.core.step(inp, at)
        if self.keep_trace:
            self.trace.append((at, inp, effects))
        for e in effects:
            self._do(e)
        if isinstance(inp, C.CallStart):
            self._copy_level()
        if isinstance(inp, C.CallEnd):
            self._call_end(inp.why)
        if self.on_view is not None:
            self.on_view()
        return effects

    def _do(self, e):
        if isinstance(e, C.Append):
            self.transcript.add(e.entry)
            self._to_call_record(e.entry)
            if self.approvals is not None:
                self._read_back_seen(e.entry)
        elif isinstance(e, C.ToTalker):
            self._to_fork(e)
        elif isinstance(e, C.TalkerCut):
            self._fork_cut(e)
        elif isinstance(e, C.Say):
            refs = next((p.refs for p in self.core.pieces if p.pid == e.pid), None) or []
            if refs and str(refs[0]).startswith("t") and str(refs[0])[1:].isdigit():
                self.telemetry.say(e.pid, self.pid_owner.pop(e.pid, int(str(refs[0])[1:])))
            if self.mouth is not None:
                self.mouth.say(e)
        elif isinstance(e, C.Prepare):
            if self.mouth is not None and hasattr(self.mouth, "prepare"):
                self.mouth.prepare(e)
        elif isinstance(e, C.CloseSpeech):
            if self.mouth is not None:
                self.mouth.close(e.turn)
        elif isinstance(e, C.Cut):
            self.log(f"my voice cut: {e.why}")
            if self.mouth is not None:
                self.mouth.cut()
        elif isinstance(e, C.Pause):
            self.log(f"my voice paused: {e.why}")
            if self.mouth is not None:
                self.mouth.pause()
        elif isinstance(e, C.Resume):
            self.log("my voice resumed in place")
            if self.mouth is not None:
                self.mouth.resume()
        elif isinstance(e, (C.Duck, C.Unduck)):
            if self.mouth is not None:
                self.mouth.duck(isinstance(e, C.Duck))

    # ------------------------------------------------------------------------------------------------- the talker (fork)
    def _call_start(self, call):
        cfg = self.talker
        self.call_id = call
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        self.call_rec = call_record.CallRecord(pathlib.Path(cfg.calls_dir) / f"call-{stamp}-{call}.txt")
        self.call_rec.add("call", f"started (call {call})")
        self.telemetry.call_start(self.clock())
        self.flag_from, self.flag_pending, self.flag_turn_line, self.caller_turn_line = 1, None, None, None
        self.notes, self.never, self.last_caller, self.dropping = [], [], None, False
        self.unanswered_caller, self._silent_retried = [], False
        self.turn_open, self.turn_uids, self.waiting_uids = False, [], []
        self.told_upto = 0              # the call record's length when my last turn was sent (what was told in notes by then)
        self._post_marker(f"[my phone call {call} · started · record {self.call_rec.path} · from line 1]")

        def sentence(text):
            self.from_fork.put(("sentence", text))
            if cfg.wake:
                cfg.wake()

        def end(sub):
            self.from_fork.put(("end", sub))
            if cfg.wake:
                cfg.wake()
        def tool(name, inp):
            self.from_fork.put(("tool", (name, inp, self.clock())))   # (timed as it arrives: a look-up before my first word)
            if cfg.wake:
                cfg.wake()              # (at once: its line under the orb and its sound as it starts, not with my first word)

        def tag(inner):
            self.from_fork.put(("tag", inner))

        def usage(u, cost):
            self.usage.append((self.fork_kind, u, cost))
            self.from_fork.put(("usage", u))

        def first_text():
            self.from_fork.put(("first_text", self.clock()))     # (timed here, on the reader thread, as it arrives)
        self.updates, self.caller_waiting, self.fork_kind = [], [], None
        self.unended.clear()
        self.copy_state, self.pickup = None, None
        self._fork_cbs = (sentence, end, tool, usage, tag, first_text)
        self.fork = self._make_fork(call, self._talker_index())
        if self.talker_idx:
            self.call_rec.add("talker", f"{cfg.fallbacks[self.talker_idx - 1][0]} (the first talker's usage limit was "
                                        f"reached {round((self.clock() - self.limited_at) / 60)} min ago)")
        try:
            self.fork.start()
        except OSError as x:
            self.log(f"talker did not start: {type(x).__name__}")
            self.call_rec.add("fault", f"I could not start on the phone: {type(x).__name__}")
            self.fork = None
            self.copy_state = f"failed: {type(x).__name__}"
            return
        self.copy_state = "up"
        if cfg.pickup is not None:      # (orchestrator mode: the talker's own pick-up, no working session)
            note = cfg.pickup(call)
        else:
            record = self.door.record()
            find = cfg.presence or records.presence_point
            note = pickup_note(call, cfg.calls_dir, self.call_rec.path, find(record) if record else None)
        if self.approvals is not None:
            try:
                note += "\n\n" + self.approvals.call_started(on_update=self.add_update)
            except Exception as x:  # noqa: BLE001 (approvals never hold the call up)
                self.log(f"approvals at pick-up: {type(x).__name__}")
        if self.handoff_untold:
            note += "\n\n" + "\n".join(HANDOFF_UNTOLD.format(text=t) for t in self.handoff_untold)
            self.handoff_untold = []
        self.call_rec.add("pick-up", "begun")
        self._send_fork(note, "pickup")
        self.pickup = "reading"
        if self.core.call == call:          # (a copy is running: what was kept while none was goes in now, stamped with this
            self._copy_level()              #  call; a call not yet in the core does it right after its start, in feed)

    def _talker_index(self):
        """0: the configured talker; n: copy.fallback's n-th, while a usage limit was met less than fallback_hold_s ago."""
        cfg = self.talker
        if cfg.fallbacks and self.limited_at is not None and self.clock() - self.limited_at < cfg.fallback_hold_s:
            return min(self.limited_idx, len(cfg.fallbacks))
        self.limited_at, self.limited_idx = None, 0
        return 0

    def _call_make(self, fn, call, sentence, end, tool, usage, tag, first_text, thinking):
        try:
            return fn(call, sentence, end, self.log, tool, usage, tag, on_text=first_text, on_thinking=thinking)
        except TypeError:
            return fn(call, sentence, end, self.log, tool, usage, tag)

    def _make_fork(self, call, idx):
        cfg = self.talker
        self.fork_gen = gen = getattr(self, "fork_gen", 0) + 1

        def live(fn):                   # (a replaced talker's late events, its own "exited" first, are dropped)
            return lambda *a: fn(*a) if self.fork_gen == gen else None
        sentence, end, tool, usage, tag, first_text = (live(f) for f in self._fork_cbs)
        thinking = live(self.note_thinking)
        self.talker_idx = idx
        if idx > 0:
            return self._call_make(cfg.fallbacks[idx - 1][1], call, sentence, end, tool, usage, tag, first_text, thinking)
        if cfg.make_for is not None and self.active_provider and self.active_model:
            return self._call_make(cfg.make_for(self.active_provider, self.active_model),
                                   call, sentence, end, tool, usage, tag, first_text, thinking)
        if cfg.make is not None:        # (another provider's copy: providers.codex.CodexForkTalker)
            return self._call_make(cfg.make, call, sentence, end, tool, usage, tag, first_text, thinking)
        return claude.ForkTalker(cfg.command(call), sentence, end, log=self.log, on_tool=tool, on_usage=usage,
                                 on_text=first_text, on_tag=tag, on_thinking=thinking)

    def set_talker(self, provider, model):
        """Change the talker provider & model (takes effect immediately, including mid-call when supported).
        -> (ok, error_message)."""
        cfg = self.talker
        if cfg.make_for is None:
            return False, "switching talker is only available in orchestra mode"
        prev_p, prev_m = self.active_provider, self.active_model
        if provider == prev_p and model == prev_m and self.talker_idx == 0:
            return True, ""
        self.active_provider, self.active_model = provider, model
        self.limited_at, self.limited_idx, self.talker_idx = None, 0, 0
        rec = self.call_rec
        if rec is None or self._fork_cbs is None or self.call_id is None:
            if self.on_talker_change is not None:
                self.on_talker_change()
            return True, ""
        label = f"{provider}:{model}"
        rec.add("talker", f"caller switched to {label}")
        self.log(f"talker switched by caller: {label}")
        self.fork_gen = getattr(self, "fork_gen", 0) + 1
        old_fork = self.fork
        try:
            if old_fork is not None:
                old_fork.stop()
        except Exception as x:  # noqa: BLE001
            self.log(f"fork stop at manual switch: {type(x).__name__}")
        self.turn_open, self.dropping = False, False
        self.unended.clear()
        self.fork = self._make_fork(self.call_id, 0)
        try:
            self.fork.start()
        except OSError as x:
            self.log(f"manual switch talker {label} did not start: {type(x).__name__}")
            rec.add("fault", f"switched talker {label} did not start: {type(x).__name__}")
            self.fork = None
            return False, f"could not start {label}: {type(x).__name__}"
        try:
            lines = pathlib.Path(rec.path).read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
        except OSError:
            lines = []
        self._send_fork(MANUAL_SWITCH.format(label=label, record="\n".join(lines)), "takeover")
        if self.on_talker_change is not None:
            self.on_talker_change()
        return True, ""

    def note_thinking(self, text, now=None):
        """(the talker's reader thread) A piece of the talker's thinking: kept, the latest only, for the line under the orb."""
        now = time.monotonic() if now is None else now
        if now - self.thinking_at > THINKING_FRESH_S:
            self.thinking_text = ""
        self.thinking_text = (self.thinking_text + text)[-400:]
        self.thinking_at = now

    def activity(self, now=None):
        """The line under the orb, in a few words: the talker's latest thinking, else None (the page then says "Thinking"
        while I work, nothing otherwise). Tool calls are not here: they show as their own rows under the orb (tool_lines),
        and putting the same words in this line too showed every tool call twice."""
        now = time.monotonic() if now is None else now
        if self.thinking_text and now - self.thinking_at < THINKING_FRESH_S:
            words = " ".join(self.thinking_text.split())
            if len(words) > ACTIVITY_CHARS:
                words = "…" + words[-ACTIVITY_CHARS:].split(" ", 1)[-1]
            return "Thinking: " + words
        return None

    def _switch_talker(self):
        """The talker's turn ended on its provider's usage limit: the next talker of copy.fallback takes the call over,
        with the call so far; none left, the record says so."""
        cfg, rec = self.talker, self.call_rec
        if rec is None or self._fork_cbs is None:
            return
        nxt = self.talker_idx + 1
        if nxt > len(cfg.fallbacks):
            rec.add("fault", "the talker's usage limit is reached and no fallback talker is left (copy.fallback)")
            return
        label = cfg.fallbacks[nxt - 1][0]
        rec.add("talker", f"usage limit reached: switching to {label}")
        self.log(f"talker usage limit: switching to {label}")
        self.limited_at, self.limited_idx = self.clock(), nxt
        fb_p, _, fb_m = label.partition(":")
        if fb_p and fb_m:
            self.active_provider, self.active_model = fb_p, fb_m
            if self.on_talker_change is not None:
                self.on_talker_change()
        self.fork_gen = getattr(self, "fork_gen", 0) + 1     # (the old talker's events, its "exited" as it stops, are dropped)
        try:
            if self.fork is not None:
                self.fork.stop()
        except Exception as x:  # noqa: BLE001
            self.log(f"fork stop at switch: {type(x).__name__}")
        self.fork = self._make_fork(self.call_id, nxt)
        try:
            self.fork.start()
        except OSError as x:
            rec.add("fault", f"the fallback talker {label} did not start: {type(x).__name__}")
            self.fork = None
            return
        try:
            lines = pathlib.Path(rec.path).read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
        except OSError:
            lines = []
        prior = self._unanswered_words()
        words = " ".join(prior) if prior else (self.last_caller[1] if self.last_caller else "")
        self._send_fork(TAKEOVER.format(label=label, record="\n".join(lines), words=words), "takeover")

    def media_connected(self):
        """The call's sound connected (the leg says so once): now the record, the started marker and the copy."""
        call, self.media_wait = self.media_wait, None
        if call is not None and call == self.core.call and self.call_rec is None:
            self._call_start(call)
            if self.on_view is not None:
                self.on_view()

    def _call_end(self, why):
        """The ended marker ALWAYS goes (the working session reads the rest of the call there: an unflagged decision arrives
        late, never not at all): whatever the fork did, and if the door refuses it now, it is posted again until it goes."""
        if self.media_wait is not None:     # (its sound never connected: no copy was made, nothing to end but the line's call)
            self.log(f"call {self.media_wait} ended before its sound connected ({why}): no copy was made")
            self.media_wait = None
            return
        if self.call_rec is None:
            self._recover_open_calls(why)
            return
        # the call has ended (the core speaks nothing more): what the copy still sends is written as not said
        try:
            self._drain_unsaid()
            if self.fork is not None and self.fork.in_turn:
                self.call_rec.add(NOT_SAID, "(a reply was still being written when the call ended)")
        except Exception as x:  # noqa: BLE001
            self.log(f"drain at call end: {type(x).__name__}")
        try:
            if self.fork is not None:
                self.fork.stop()
        except Exception as x:  # noqa: BLE001
            self.log(f"fork stop at call end: {type(x).__name__}")
        try:
            self._drain_unsaid()                # (what came while it stopped)
            self._raise_flag()                  # (a flag given up to the end still posts its marker)
        except Exception as x:  # noqa: BLE001
            self.log(f"flags at call end: {type(x).__name__}")
        self.fork = None
        # the caller's words still waiting for a turn never reached a copy: they are kept (the next call's copy takes them, once)
        waiting, self.waiting_uids, self.caller_waiting = self.waiting_uids, [], []
        for uid in waiting:
            self.feed(C.Lost(uid, "the call ended before they went in"))
        self._copy_level()
        try:
            self._take_inbox()
            if self.updates:
                pending, self.updates = _trim_updates(self.updates), []
                for ln in pending[:20]:
                    self.call_rec.add("update not delivered", ln[:400])
        except Exception as x:  # noqa: BLE001
            self.log(f"updates at call end: {type(x).__name__}")
        try:
            self.telemetry.call_end(self.clock())   # (what is still open gets its timing line before the end line)
        except Exception as x:  # noqa: BLE001
            self.log(f"numbers at call end: {type(x).__name__}")
        if self.approvals is not None:
            try:
                self.approvals.call_ended()     # (nothing armed survives the call; the platform's call is closed)
            except Exception as x:  # noqa: BLE001
                self.log(f"approvals at call end: {type(x).__name__}")
        rec, call, self.call_rec = self.call_rec, self.call_id, None
        self._end_marker(rec, call, why)

    def _end_marker(self, rec, call, why):
        last = rec.add("call", f"ended ({why})")
        self._post_marker(f"[my phone call {call} · ended · record {rec.path} · last line {last}]", rec=rec, keep=True)

    def _recover_open_calls(self, why="the line restarted mid-call"):
        """After a restart (or any end that lost the call's state): every call transcript with no end gets its end line and
        its ended marker."""
        for path in sorted(pathlib.Path(self.talker.calls_dir).glob("call-*.txt")):
            if self.call_rec is not None and path == self.call_rec.path:
                continue
            lines = path.read_text().splitlines()
            if any("  call: ended" in ln for ln in lines):
                continue
            call = path.stem.split("-", 2)[2] if path.stem.count("-") >= 2 else path.stem
            self._end_marker(call_record.CallRecord(path), call, why)

    def _send(self, text):
        """A marker into the working session: through the hand-off (its driver and its watch)."""
        if not self.handoff_markers:
            return self.door.post(text)
        ok, why, _ = self.handoff.send(text)
        return ok, why

    def send_to_session(self, text, priority=None):
        """(orchestra mode, any thread) The talker's message to session.id, while that session is open elsewhere: through the
        hand-off (orchestrator.inbox_post; priority "now" steers where the hand-off is the inbox). -> (ok, why)"""
        ok, why, _ = self.handoff.send(text, priority) if priority else self.handoff.send(text)
        if self.talker.wake:
            self.talker.wake()
        return ok, why

    def _post_marker(self, text, rec=None, keep=False):
        rec = rec or self.call_rec
        ok, why = self._send(text)
        self.log(f"marker {'posted' if ok else 'refused: ' + why}: {text[:60]}")
        if not ok:
            if rec is not None:
                rec.add("marker", f"not delivered ({why})" + ("; posted again when the session is there" if keep else ""))
            if keep:
                self.markers_owed.append(text)

    def _post_owed_markers(self):
        while self.markers_owed:
            ok, why = self._send(self.markers_owed[0])
            if not ok:
                return
            self.log(f"marker posted late: {self.markers_owed.pop(0)[:60]}")

    def _answered(self, turn):
        """The caller's words sent with fork turn `turn` count as answered once ANY sentence of mine sounded (or began
        sounding before being cut by the caller) after them: of that turn's reply or of any later turn (an update, a
        pick-up). Counting actively playing and mid-playback-cut pieces avoids falsely reporting 'my answer never sounded'
        when the caller barges in mid-sentence (which otherwise trapped confirmations in multi-turn read-back loops)."""
        def _ref_turn(refs):
            if len(refs or ()) == 1:
                r = str(refs[0])
                if r.startswith("t") and r[1:].isdigit():
                    return int(r[1:])
            return None

        if any(p.kind == "talk" and p.state == "playing" and (_ref_turn(p.refs) or 0) >= turn
               for p in getattr(self.core, "pieces", ())):
            return True
        return any(((x["k"] == "me") or (x["k"] == "cut" and x.get("was_playing")))
                   and x.get("kind") == "talk"
                   and (_ref_turn(x.get("refs")) or 0) >= turn
                   and x.get("call") == self.core.call      # (the copy's turns count from 1 again at every call)
                   for x in self.core.entries)

    def _unanswered_words(self):
        """All sent caller fragments whose reply has not sounded yet, in order (pruning anything now answered)."""
        self.unanswered_caller = [(t, w) for t, w in self.unanswered_caller if not self._answered(t)]
        return [w for _, w in self.unanswered_caller]

    def _build_caller_turn(self, items, prior):
        """Assemble one clean fork turn from one or more queued caller items plus any unanswered earlier fragments."""
        rule = self.talker.turn_rule if self.talker.turn_rule is not None else PHONE_RULE
        parts = []
        if prior:
            who = "both" if len(prior) == 1 and len(items) == 1 else "all of it"
            parts.append(f"(call note: before this I heard «{' '.join(prior)}» and my answer to it never sounded; I answer {who} at once.)")
        for head, rest, _ in items:
            parts.append(head + ("\n" + rest if rest else ""))
        if rule:
            parts.append(rule)
        return "\n".join(parts)

    def _needs_silent_nudge(self, subtype):
        """True when a direct caller turn ended cleanly with zero spoken words and the caller did not ask for silence."""
        if (subtype != "success" or self.fork_kind != "caller" or self.turn_said > 0
                or self.dropping or self.caller_waiting or self._silent_retried
                or self.call_rec is None or self.fork is None or not self.fork.alive):
            return False
        words = self.last_caller[1] if self.last_caller else ""
        if not words or _QUIET_ASK.search(words) or _QUIET_ONLY.match(words):
            return False
        return True

    def _nudge_silent_caller(self):
        self._silent_retried = True
        self.log("caller turn produced no speech; nudging once")
        if self.call_rec is not None:
            self.call_rec.add("silent retry", "my last reply to the caller produced no spoken words; answering aloud now")
        try:
            self._send_fork(SILENT_NUDGE, "silent_nudge")
        except (RuntimeError, OSError) as err:
            self.log(f"silent retry failed: {type(err).__name__}")

    def _to_fork(self, e):
        self._silent_retried = False
        if self.approvals is not None:
            answered = self.approvals.heard(e.text, _caller_words(e.text))
            if answered:
                self.notes.append(answered)     # (told with the caller's words, which go on to the talker as always)
                if self.call_rec is not None:
                    self.call_rec.add("approval", answered[len("(call note: "):-2] if answered.startswith("(call note: ") else answered)
        words = e.text.split("\n", 1)[1] if "\n" in e.text else e.text
        clean_words = _caller_words(e.text)
        prior = self._unanswered_words()
        if prior:
            # the caller's earlier words got no answer that sounded before the caller spoke again: that turn of the copy
            # is stopped and nothing of it is spoken; the copy answers once, knowing all unanswered fragments
            if not self.dropping and self.call_rec is not None:
                self.call_rec.add("superseded", "my answer to the words before had not sounded when I heard these")
            if self.fork is not None and self.fork.in_turn and self.fork_kind in ("caller", "silent_nudge"):
                self.dropping = True
                try:
                    self.fork.interrupt()
                except (RuntimeError, OSError):
                    pass
        first = None
        for ln in words.splitlines():
            if self.call_rec is None:
                break
            if ln.startswith("(second reading: ") and ln.endswith(")"):
                n = self.call_rec.add(ALSO_HEARD, ln[len("(second reading: "):-1])
            else:
                n = self.call_rec.add(HEARD, ln)
            first = first or n
        self.caller_turn_line = first or self.caller_turn_line
        self.telemetry.words_in(self.clock())
        if self.fork is None or not self.fork.alive:
            self.feed(C.PostFailed(e.uid, "the talker is not running"))
            return
        head, _, rest = e.text.partition("\n")
        if first and head.endswith("]"):        # (the record line the caller's words begin on: a design talk's start can be cited)
            head = head[:-1] + f" · record line {first}]"
        item = (head, rest, clean_words)
        try:
            if (self.fork.in_turn or self.turn_open) and not getattr(self.fork, "queues_mid_turn", True) \
                    and not (self.fork_kind in ("update", "pickup", "silent_nudge") or self.dropping):
                # (a copy that takes one turn at a time: the caller's words wait here for this turn's end, never on the line's
                # thread; the turn's answer has begun to sound, so it is not interrupted)
                self.caller_waiting.append(item)
                self.waiting_uids.append(e.uid)
            elif (self.fork.in_turn or self.turn_open) and (self.fork_kind in ("update", "pickup", "silent_nudge") or self.dropping):
                # the caller's words never wait behind an update: that turn is interrupted, the caller's go next;
                # What it still sends after the caller's words is not spoken (written as not said, told with the caller's words)
                self.caller_waiting.append(item)
                self.waiting_uids.append(e.uid)
                self.dropping = True
                if self.fork_kind != "pickup":
                    self.fork.interrupt()
                # The pick-up turn is NOT interrupted. It is the copy's first read of the whole working
                # session, never cached (every pick-up wrote 230-307k tokens of cache and read 0-26k); interrupted, that
                # read is thrown away and the caller's words pay it again (6.8 s lost, then 9.6 s to the first token). Let to end,
                # nothing of it is spoken (written as not said, told once with the caller's words) and the caller's words are answered from
                # the read it cached (2.2 s in one call, where the interrupt came before the copy was up and was ignored).
            else:
                text = self._build_caller_turn([item], prior)
                self._send_fork(text, "caller", uids=(self.turn_uids if prior else []) + [e.uid], caller_words=[clean_words])
        except (RuntimeError, OSError) as x:
            self.feed(C.PostFailed(e.uid, f"the talker: {type(x).__name__}"))
            return
        self.feed(C.Read(e.uid))

    def _owed_notes(self):
        """The call notes owed to my next turn, whatever its kind, then cleared (told once, never carried past it)."""
        notes = list(self.notes)
        if self.never:
            notes.append(f"(call note: these sentences of mine were never said: «{' '.join(self.never)}».)")
        self.notes, self.never = [], []
        return notes

    def _send_fork(self, text, kind, uids=(), caller_words=None):
        saved_notes, saved_never = list(self.notes), list(self.never)
        notes = self._owed_notes()
        if kind == "caller" and getattr(self.talker, "pre_turn", None) is not None:
            try:
                fresh = self.talker.pre_turn()
            except Exception:  # noqa: BLE001 (a check that fails never holds the caller's words)
                fresh = ""
            if fresh:
                notes.append(fresh)
        if notes:
            text = "\n".join(notes) + "\n" + text
        try:
            self.fork.send(text)
        except Exception:
            # Restore owed notes on write failure and never leave turn_open wedged
            self.notes[:0] = saved_notes
            self.never[:0] = saved_never
            raise
        if self.call_rec is not None:
            self.told_upto = self.call_rec.lines
        self.fork_turn += 1
        self.fork_kind = kind
        self.turn_uids, self.turn_said, self.turn_open = list(uids), 0, True
        self.telemetry.sent(self.fork_turn, kind, self.clock())
        if kind == "caller":
            if caller_words is None:
                words = [w for w in text.split("(phone rule:")[0].strip().splitlines() if not w.startswith("(call note")]
                joined = " ".join(words[1:]) or " ".join(words)
            else:
                joined = " ".join(w for w in caller_words if w)
            self.unanswered_caller = [(t, w) for t, w in self.unanswered_caller if not self._answered(t)]
            if joined:
                self.unanswered_caller.append((self.fork_turn, joined))
            self.last_caller = (self.fork_turn, joined)
        self.unended.append(self.fork_turn)

    def _owner(self):
        """(numbers only) The turn what the copy sends now belongs to: the oldest one sent and not yet ended. The caller's words
        written to the copy while a turn runs do not make what that turn still sends theirs: its sentences and its end
        count for the running turn."""
        return self.unended[0] if self.unended else self.fork_turn

    def add_event(self, kind):
        """(any thread) Something happened to the work that has a sound (sound_sets.EVENTS): counted; the call's working
        sounds (working_sound.Conductor) play one sound for each new one, on a call only."""
        self.sound_events = dict(self.sound_events, **{kind: self.sound_events.get(kind, 0) + 1})

    def add_update(self, text):
        """(orchestrator mode, any thread) One line of what the sessions the talker runs did: delivered as an update in a
        call, between turns, like the working session's entries; outside a call it is not kept (the next call's index
        shows where each session stands)."""
        self.inbox.put(text)
        if self.talker.wake:
            self.talker.wake()

    def add_tool(self, name, inp, session=None):
        """(orchestrator mode, any thread) A tool call of a session the talker drives: a line under the orb, as the
        working session's tool calls were in the fork mode. Optional `session` carries {'cli', 'name'} for page badges."""
        self.inbox.put(("tool", name, inp, session))
        if self.talker.wake:
            self.talker.wake()

    def _page_tool(self, name, inp, now=None, session=None):
        now = time.monotonic() if now is None else now
        lines = page_state.tool_lines(name, inp, self.talker.session_title)
        if lines and name not in page_state.SILENT_ROWS:      # (a line that tells, not a tool that runs: no tool sound)
            self.tool_starts += 1
            self.session_seen = now
        cli, sname = page_state.tool_session(
            name, inp, title_of=self.talker.session_title,
            session_info=getattr(self.talker, "session_info", None), session=session,
        )
        for kind, text in lines:
            self.tools_n += 1
            row = {"id": self.tools_n, "kind": kind, "text": text, "seen": now}
            if cli:
                row["cli"] = cli
            if sname:
                row["session"] = sname
            self.tools.append(row)

    def _take_inbox(self):
        while not self.inbox.empty():
            text = self.inbox.get()
            if isinstance(text, tuple):
                self._page_tool(text[1], text[2], session=text[3] if len(text) > 3 else None)
                continue
            if self.call_rec is not None:
                self.updates.append(f"[{time.strftime('%H:%M:%S', time.gmtime(self.clock()))}Z] {text}")
                self.update_newest = self.clock()

    def _deliver_updates(self):
        """The working session's entries, coalesced, between turns, never over speech (the caller's or the talker's)."""
        self._take_inbox()
        if (not self.updates or self.fork is None or not self.fork.alive or self.fork.in_turn or self.turn_open
                or self.caller_waiting):      # (the caller's words waiting for a turn go first; a turn whose end is not in yet is still open)
            return
        # (design rule: they wait in this queue, kept and merged, until the floor is free on both sides; see Core.floor_free)
        if not self.core.floor_free(self.clock()) or self.clock() - self.update_newest < UPDATE_SETTLE_S:
            return
        lines, self.updates = self.updates, []
        lines = _trim_updates(lines)
        beside = self.said_beside()
        head = self.talker.update_head if self.talker.update_head is not None else UPDATE_HEAD
        rule = self.talker.update_rule if self.talker.update_rule is not None else UPDATE_RULE
        text = "\n".join([head] + lines + ([BESIDE_HEAD] + beside + [")"] if beside else []) + [rule])
        try:
            self._send_fork(text, "update")
        except (RuntimeError, OSError):
            return
        self.telemetry.update_entries(len(lines))
        if self.call_rec is not None:
            self.call_rec.add("update from the computer", f"{len(lines)} entries, {len(beside)} of my sentences beside them")
            for ln in lines[:20]:               # (what it said, so the call's record shows what the line was told)
                self.call_rec.add("update entry", ln[:400])

    def said_beside(self):
        """One answer to one ask, on the phone side: my own sentences on this call, from the call record (not from memory),
        each marked heard, cut or not said: since the turn that raised the last flag, or else the last few."""
        if self.call_rec is None or not self.call_rec.path.exists():
            return []
        marks = {SAID: "heard", CUT: "cut, not heard", NOT_SAID: "not said"}
        out = []
        for n, ln in enumerate(self.call_rec.path.read_text().splitlines(), 1):
            if self.flag_turn_line is not None and n < self.flag_turn_line:
                continue
            for label, mark in marks.items():
                if f"  {label}: " in ln:
                    if label != SAID and n <= getattr(self, "told_upto", 0):
                        continue        # (told to me once already, in a note with an earlier turn)
                    if label == SAID:
                        # A cut or unsaid sentence of mine followed by one the caller heard is no longer what the caller has not
                        # heard (it was told to me once, with my next turn): it is not placed beside again
                        out = [x for x in out if x.startswith("- heard: ")]
                    out.append(f"- {mark}: «{ln.split(f'  {label}: ', 1)[1]}»")
        return out[-BESIDE_SINCE_FLAG:] if self.flag_turn_line is not None else out[-BESIDE_LAST:]

    def _fork_cut(self, e):
        """The caller's voice cut the talker's reply: the turn is interrupted, and the talker is told what the caller heard and what not."""
        if self.fork is not None:
            try:
                self.fork.interrupt()
            except (RuntimeError, OSError):
                pass
        heard = " ".join(e.heard) or ("part of my reply before cutting in" if getattr(e, "interrupted_mid", False) else "nothing")
        self.notes.append(f"(call note: the caller cut me off. Of my reply the caller heard: «{heard}». The caller did not hear: "
                          f"«{' '.join(e.unheard)}».)")
        if self.call_rec is not None:
            self.call_rec.add(CUT, " ".join(e.unheard))

    def _to_call_record(self, entry):
        if self.call_rec is None:
            return
        k = entry.get("k")
        if k == "me" and entry.get("kind") == "talk":
            self.call_rec.add(SAID, entry.get("text", ""))
        elif k == "me" and entry.get("kind") == "didnt_catch":
            said = entry.get("text", "")
            self.call_rec.add(SAID, said)
            self.notes.append(f"(call note: I heard the caller speak but could not make out the words, so I said «{said}».)")
        elif k == "unsaid" and entry.get("texts"):
            self.call_rec.add(NOT_SAID, " ".join(entry["texts"]))
            self.never += list(entry["texts"])
        elif k == "caller" and entry.get("unread"):
            self.call_rec.add(HEARD, "(sound, no words made out)")

    # ------------------------------------------------------------------------------------------------- the call's numbers
    def _measure(self, inp, at):
        """The points of a turn the line itself sees: the caller's words final (and the caller's speech end before it), typed words, a piece
        of the talker's reply starting to sound."""
        if isinstance(inp, C.CallerTurnEnd):
            self.telemetry.heard(at, float((inp.evidence or {}).get("voice_ended_ago") or 0.0))
        elif isinstance(inp, C.Typed):
            self.telemetry.heard(at, 0.0, typed=True)
        elif isinstance(inp, C.PiecePlaying):
            self._fork_ready()                      # (its start-up always comes before its first sound)
            self.telemetry.playing(inp.pid, at)

    def _fork_ready(self):
        """Level: the copy's start-up message seen (its ready_at, seconds after it was started at the call's start)."""
        f = self.fork
        if f is not None and getattr(f, "ready_at", None) is not None and self.telemetry.ready_at is None \
                and self.telemetry.call_at is not None:
            self.telemetry.ready(self.telemetry.call_at + f.ready_at)

    def _timing_line(self, text):
        if self.call_rec is not None:
            self.call_rec.add("timing", text)

    def pump(self):
        """Carry what the fork sent (sentences, turn ends) into the core, and raised flags to the working session."""
        while not self.from_fork.empty():
            kind, x = self.from_fork.get()
            if kind == "sentence":
                self.turn_said += 1
                if self.fork_kind == "pickup" and self.pickup == "reading":
                    self.pickup = "done"            # (its first sentence: the copy has read the session and can speak)
                if self.dropping or self.call_rec is None:
                    if self.call_rec is not None:
                        self.call_rec.add(NOT_SAID, x)
                        self.never.append(x)
                    continue
                owner = self._owner()
                self.telemetry.sentence(owner, self.clock())
                before = {pc.pid for pc in self.core.pieces}
                self.feed(C.TalkerSays(x, self.fork_turn))
                for pc in self.core.pieces:             # (numbers only: the pieces it became count for its own turn)
                    if pc.pid not in before:
                        self.pid_owner[pc.pid] = owner
            elif kind == "first_text":
                if not self.dropping:
                    self.telemetry.first_text(self._owner(), x)
            elif kind == "usage":
                self.telemetry.usage(self._owner(), x)
            elif kind == "tool":
                if page_state.is_background_tool(x[0]):
                    continue
                self.telemetry.tool(self._owner(), x[2])
                if self.talker.show_own_tools:      # (orchestrator mode: the talker's own tool calls under the orb too)
                    self._page_tool(x[0], x[1])
                if self.call_rec is not None:
                    self.call_rec.add("my tool", f"{x[0]} {json.dumps(x[1], ensure_ascii=False)[:300]}")
            elif kind == "tag":
                self._tag(x)
            else:
                if self.fork_kind == "pickup" and self.pickup == "reading":
                    self.pickup = f"failed: the copy stopped ({x})" if x in ("exited", "lost") else "done"
                was_silent_caller = self._needs_silent_nudge(x)
                self.telemetry.turn_end(self._owner(), x, self.clock())
                self.unended.clear()    # (the copy tells one end for a running turn and what it took in meanwhile)
                self._raise_flag()
                self.dropping = False
                self.turn_open = False
                self._lost_words(x)
                if self.call_rec is not None and x not in ("success",):
                    self.call_rec.add("my turn ended", x)
                if x == "limited":
                    self._switch_talker()
                elif was_silent_caller:
                    self._nudge_silent_caller()
        if self.caller_waiting and self.fork is not None and self.fork.alive and not self.fork.in_turn and not self.turn_open:
            items, self.caller_waiting = self.caller_waiting, []      # (the caller's words that waited for the turn before to end)
            uids, self.waiting_uids = self.waiting_uids, []
            text = self._build_caller_turn(items, self._unanswered_words())
            try:
                self._send_fork(text, "caller", uids=uids, caller_words=[w for _, _, w in items])
            except (RuntimeError, OSError) as err:
                for uid in uids:
                    self.feed(C.Lost(uid, f"the talker: {type(err).__name__}"))
        if self.call_rec is not None:
            self._fork_ready()
            self._deliver_updates()
            self.feed(C.Tick())             # (a held sentence starts once the caller's quiet time has passed)

    def _lost_words(self, subtype):
        """The copy's process died (or its turn was lost twice): the caller's words of a turn that produced nothing, and words still
        waiting for a turn, are kept (the core's Lost: as when the copy could not take them). A reply cut short after part
        of it was produced is not replayed; those words are not kept again."""
        lost = []
        if subtype in ("exited", "lost") and self.fork_kind == "caller" and not self.turn_said:
            lost += self.turn_uids
        self.turn_uids = []                 # (the turn is over)
        if self.fork is None or not self.fork.alive:
            lost += self.waiting_uids
            self.caller_waiting, self.waiting_uids = [], []
        for uid in lost:
            self.feed(C.Lost(uid, f"the copy stopped ({subtype})"))

    def _drain_unsaid(self):
        """At the call's end: sentences still queued are written as not said; tags still count."""
        while not self.from_fork.empty():
            kind, x = self.from_fork.get()
            if kind == "sentence":
                self.call_rec.add(NOT_SAID, x)
            elif kind == "tag":
                self._tag(x)

    def _tag(self, inner):
        """A [flag: …] tag seen in my reply as it streamed (never spoken). One flag per reply: it is raised when the reply
        ends (or is cut, or the call ends): an order given before a cut still counts."""
        if self.call_rec is None:
            return
        if self.approvals is not None and inner.strip().lower().startswith("approve"):
            self._read_back(inner)
            return
        f = parse_flag(inner)
        if f is None:
            self.call_rec.add("fault", f"a flag tag that is not one of {', '.join(FLAG_KINDS)}: [{inner[:80]}]; no marker")
            return
        if self.flag_pending is not None:
            self.call_rec.add("fault", f"two flags in one reply; the last kind counts ({self.flag_pending[0]} -> {f[0]})")
        self.flag_pending = (f[0], f[1], self.caller_turn_line)

    def _raise_flag(self):
        """The reply's flag -> a content-free marker into the working session: the kind, and the record lines to read
        (for direction from the cited line where the talk began, else from the line after the previous flag)."""
        if self.flag_pending is None or self.call_rec is None:
            return
        (kind, frm, turn_line), self.flag_pending = self.flag_pending, None
        upto = self.call_rec.add("flag raised", kind)
        start = frm if kind == "direction" and frm is not None and 1 <= frm < upto else self.flag_from
        self._post_marker(f"[my phone call {self.call_id} · {kind} · read {self.call_rec.path} lines {start}-{upto}]")
        self.flag_from, self.flag_turn_line = upto + 1, turn_line

    # ------------------------------------------------------------------------------------------------- approvals
    def _read_back(self, tag):
        """[approve: <id>] in my reply: the line reads the item on the platform and speaks its read-back verbatim (never my words),
        or tells me why not."""
        out = self.approvals.read_back(tag)
        if out[0] == "say":
            self.call_rec.add("read-back", out[1])
            self.feed(C.ReadBack(out[1], out[2]))
        else:
            self.call_rec.add("approval", out[1])
            self.inbox.put(out[1])
            if self.talker.wake:
                self.talker.wake()

    def _read_back_seen(self, entry):
        """A read-back's fate, from the thread's own lines: played whole arms the answer; cut or never said does not."""
        if entry.get("kind") == "read_back" and entry.get("k") == "me":
            self.approvals.played((entry.get("refs") or [None])[0], entry.get("at", self.clock()))
        elif entry.get("kind") == "read_back" and entry.get("k") == "cut":
            self.approvals.not_heard(ref=(entry.get("refs") or [None])[0])
        elif entry.get("k") == "unsaid":
            for text in entry.get("texts") or ():
                self.approvals.not_heard(text=text)

    # ------------------------------------------------------------------------------------------------- the door and the record
    def boot(self):
        """After a restart: the working session's presence, the ended marker of a call cut by the restart, and the record
        followed from its end."""
        p = self.door.present()
        if self.handoff_markers:
            p = self.handoff.presence(p)
        self.feed(C.Presence(p.there, p.why))
        self._recover_open_calls()      # (a call cut by a restart still gets its ended marker)
        self.follower.poll()            # (the first look starts at the end of the record)

    def retarget(self, door=None, follower=None, handoff=None):
        """(server.refresh_session, at a call's start) The working session is another one now (session.pick found a new
        id): its door and the record followed (read from its end, as at boot), and the hand-off. door None: the line keeps
        its own (orchestra mode: only the hand-off changes)."""
        if door is not None:
            self.door = door
            if follower is not None:
                self.follower = follower
                self.follower.poll()
        self.handoff = handoff or handoffs.Direct(self.door)

    def poll(self):
        """Level, every look: the working session's presence from its own door, then what its record shows, then time."""
        self.observe(self.door.present(), self.follower.poll())

    def _watch(self, facts, now=None):
        """Every look, in a call or not: the working session's tool calls running (a tool call starts with its step and
        ends with its result; a turn end ends them all), whether it is in a turn, and its tool calls as page lines
        (page_state.tool_lines)."""
        now = time.monotonic() if now is None else now
        for f in facts:
            self.session_busy, self.session_seen = f[0] != "turn_end", now
            if f[0] == "step":
                self.tools_open += 1
                self.tool_starts += 1
                for kind, text in page_state.tool_lines(f[1], f[2]):
                    self.tools_n += 1
                    self.tools.append({"id": self.tools_n, "kind": kind, "text": text, "seen": now})
            elif f[0] == "result":
                self.tools_open = max(0, self.tools_open - 1)
            elif f[0] == "turn_end":
                self.tools_open = 0

    def thinking(self, now=None):
        """I am working on what the caller said, with no tool call running: the copy is in a turn, or (one working session)
        that session is in one (seen in its record lately). Sessions I started that run on in the background are NOT
        thinking (background): they run for hours, and counting them kept the orb and the thinking sound on all call long
        (mdad 2026-12-11: "it's like you're in a constant thinking state")."""
        now = time.monotonic() if now is None else now
        if self.tools_running(now):
            return False
        f = self.fork
        copy = f is not None and self.call_rec is not None and (bool(getattr(f, "in_turn", False)) or self.turn_open)
        return copy or (self.session_busy and now - self.session_seen < BUSY_STALE_S and self.core.there is not False)

    def background(self):
        """Sessions I started or sent work to are running (orchestra): shown quietly under the orb, never as thinking."""
        return bool(self.talker.work_busy is not None and self.call_rec is not None and self.talker.work_busy())

    def tools_running(self, now=None):
        """A tool call of the working session is running: started, no result yet, its record written to lately (a session
        that died in the middle of a tool call writes no result) and the session there."""
        now = time.monotonic() if now is None else now
        return self.tools_open > 0 and now - self.session_seen < BUSY_STALE_S and self.core.there is not False

    def _copy_level(self):
        """Level: tell the core whether a copy is running to take the caller's words (it dies, or none was made: the caller's words are kept
        and nothing is re-sent until a copy runs again; no copy is restarted within a call, so that is the next call's)."""
        up = self.fork is not None and self.fork.alive and self.call_rec is not None
        if up != self.core.copy_up:
            self.feed(C.Copy(up))

    def _handoff_event(self, ev):
        """What the hand-off's watch saw -> the log, the call record, and anything but a start or an end as an update to me
        (outside a call: told at the next pick-up)."""
        self.log(f"hand-off {ev.hid} ({ev.driver}): {ev.kind}" + (f": {ev.why}" if ev.why else ""))
        sound = HANDOFF_SOUND.get(ev.kind)
        if sound:
            self.add_event(sound)
        if ev.kind == "done":
            return
        if ev.kind == "started":
            if self.call_rec is not None:
                self.call_rec.add("hand-off", f"taken in ({ev.driver})")
            return
        text = {"failed": HANDOFF_FAILED, "waiting": HANDOFF_WAITING, "late": HANDOFF_LATE,
                "held": HANDOFF_HELD}[ev.kind].format(why=ev.why.rstrip("."))
        if self.call_rec is None:
            if ev.kind != "waiting":
                self.handoff_untold.append(text)
            return
        self.call_rec.add("hand-off", f"{ev.kind}: {ev.why}" if ev.why else ev.kind)
        self.updates.append(f"[{time.strftime('%H:%M:%S', time.gmtime(self.clock()))}Z] {text}")
        self.update_newest = self.clock() - UPDATE_SETTLE_S        # (told at the next free moment, not settled with others)

    def observe(self, presence, facts):
        self._take_inbox()              # (outside a call what came is dropped here)
        if self.handoff_markers:
            presence = self.handoff.presence(presence)
        for ev in self.handoff.poll(facts):
            self._handoff_event(ev)
        self._watch(facts)
        self.there_why = presence.why or ""
        self.feed(C.Presence(presence.there, presence.why))
        self._copy_level()
        if self.markers_owed:
            self._post_owed_markers()
        if self.call_rec is not None:
            for fact in facts:
                u = update_line(fact, self.follower.path)
                if u:
                    self.updates.append(u)
                    self.update_newest = self.clock()
            self._fork_ready()
            self._deliver_updates()
        self.feed(C.Tick())
