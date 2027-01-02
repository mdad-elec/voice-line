"""The core. The phone seat's floor and thread, as one deterministic function:

    core.step(input, at) -> [effects]

No I/O, no clock, no model. Every input is a fact: the caller's voice, the caller's words as the hearing gate admitted them, a sentence of the
copy's reply, a sentence that finished playing, the working session's presence as its door shows it, time passing. Every
effect is an act: add a line to the voice thread, speak a sentence, pass the caller's words to the copy, tell the copy what of its
reply the caller did not hear.

THE THREAD is the only durable state; Core(entries) rebuilds itself from the lines it wrote. Lines (k):
    the caller      an utterance of the caller's: u, text (primary reading), other (second reading when they disagree), uncertain, typed, more
    noise   a sound the gate did not attribute to the caller (echo of my voice, no caller): not a sentence of the caller's
    end     the one ending of an utterance (R1): u, how = typed | said_back, detail
    post    the caller's words as passed to the copy: uid, us (the utterances it carries), text (exactly what was passed)
    got     what became of a post: uid, state = received | read | failed
    hold    utterances kept while the working session is away or no copy is running: us
    me      a sentence of mine that finished playing: text, piece, kind (talk, a line's own, read_back), refs
    cut     the sentence in the air when my voice stopped; unsaid: sentences that never started
    event   call_start | call_end | presence | owed (a notice the caller must hear at the next call)

The invariants this core carries are written in docs/design.md."""
from __future__ import annotations

import dataclasses as dc
import re
import time as _time

from . import config

_FLOOR = config.settings().floor

# --------------------------------------------------------------------------------------------------------------- the floor ----
OPEN, CALLER, MINE, BOTH = "open", "caller", "mine", "both"
FLOOR = {
    (OPEN, "caller_on"): (CALLER, None),      (OPEN, "caller_off"): (OPEN, None),      (OPEN, "my_on"): (MINE, None),     (OPEN, "my_off"): (OPEN, None),
    (CALLER, "caller_on"): (CALLER, None),       (CALLER, "caller_off"): (OPEN, None),       (CALLER, "my_on"): (BOTH, "duck"),    (CALLER, "my_off"): (CALLER, None),
    (MINE, "caller_on"): (BOTH, "duck"),   (MINE, "caller_off"): (MINE, None),      (MINE, "my_on"): (MINE, None),     (MINE, "my_off"): (OPEN, None),
    (BOTH, "caller_on"): (BOTH, None),     (BOTH, "caller_off"): (MINE, "unduck"),  (BOTH, "my_on"): (BOTH, None),     (BOTH, "my_off"): (CALLER, "unduck"),
}
YIELD_SECS = 0.45           # the caller's voice over mine for this long (voiced time): I stop
NEAR_RESUME_S = _FLOOR.near_resume_s         # a pause for near-end voice resumes this long after it if no turn of the caller's opened
QUIET_AFTER_CALLER_S = _FLOOR.quiet_after_caller_s     # nothing of mine starts while the caller speaks or this soon after the caller's last voice (round 3: 1.5 s; round 6: 0.3)
LONG_TURN_S = _FLOOR.long_turn_s           # after a turn of the caller's this long (recorded seconds) the caller may only be pausing to think:
LONG_TURN_QUIET_S = _FLOOR.long_turn_quiet_s     #   nothing of mine starts until the caller's voice has been quiet this long (conversation check, round 6)
OPEN_TURN_S = 4.0           # a turn split at a pause (`more`) with no more of the caller's voice for this long is whole: it goes in
CONTINUE_S = _FLOOR.continue_s            # the caller's voice starting this soon after a post: what the caller says goes in as its continuation
# --------------------------------------------------------------------------------------------------------------- what I may say
# The only sentences the line speaks on its own; everything else it speaks is the copy's reply. Each has one trigger:
#   away / kept   the caller's words came while the working session is away or no copy is running: kept; away once per absence
#   back          what was kept has gone in after the working session came back
#   didnt_catch   the caller's sound was confirmed but no words were made out
LINES = {
    "away": "I'm not at my desk. I've kept that and it goes in the moment I'm back.",
    "kept": "Kept.",
    "back": "I'm back. What you said while I was away has gone in.",
    "didnt_catch": "I didn't catch that.",
}
_CONFIRM = {"yes", "yeah", "yep", "yup", "correct", "right", "thats right", "ok", "okay", "yes please"}


def _norm(text):
    return " ".join(re.sub(r"[^a-z ]", "", (text or "").lower().replace("'", "")).split())


def is_confirmation(text):
    return _norm(text) in _CONFIRM


_FILLERS = {"um", "uh", "er", "erm", "hmm", "mm", "ah"}


def near_same(a, b):
    """The two readings say the same words (R2 withdrawn: this only decides "· unsure"). Case, punctuation and fillers are
    ignored; a long reading may differ in a few words (at most 1 in 20, edits counted on words): a recorded 65-word turn
    differed in two small words and was wrongly held as doubtful. Short readings must match exactly."""
    x = [w for w in _norm(a).split() if w not in _FILLERS]
    y = [w for w in _norm(b).split() if w not in _FILLERS]
    if x == y:
        return True
    n = max(len(x), len(y))
    if n < 8:
        return False
    d = list(range(len(y) + 1))
    for i in range(1, len(x) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(y) + 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (x[i - 1] != y[j - 1]))
    return d[len(y)] <= -(-n // 20)


def caller_sound(evidence):
    """A sound the gate could not read is still HIS when the gate confirmed caller sound (clarify) or the capture lost frames."""
    ev = evidence or {}
    return ev.get("clarify") is True or str(ev.get("reason", "")).startswith("capture changed")


def label(at, typed=False, how=""):
    stamp = _time.strftime("%H:%M:%SZ", _time.gmtime(at))
    return f"[voice line · {'typed' if typed else 'as heard'} · {stamp}" + (f" · {how}" if how else "") + "]"


# --------------------------------------------------------------------------------------------------------------- inputs
@dc.dataclass(frozen=True)
class CallStart:
    call: str


@dc.dataclass(frozen=True)
class CallEnd:
    why: str = ""


@dc.dataclass(frozen=True)
class CallerVoiceOn:
    pass


@dc.dataclass(frozen=True)
class TalkerSays:               # one sentence of the copy's reply, as it streams (turn: the copy's turn number)
    text: str
    turn: int


@dc.dataclass(frozen=True)
class ReadBack:                 # the line's read-back of an approval (approvals.py): spoken verbatim, one piece, never merged
    text: str
    ref: str


@dc.dataclass(frozen=True)
class NearVoice:                # round 5: a voice on the mic AFTER the echo canceller (not my echo): pause my voice at once
    pass


@dc.dataclass(frozen=True)
class CallerVoiced:
    secs: float


@dc.dataclass(frozen=True)
class CallerVoiceOff:
    pass


@dc.dataclass(frozen=True)
class CallerTurnEnd:
    text: str
    other: str = ""
    conf: float | None = None
    conf_other: float | None = None
    secs: float = 0.0
    more: bool = False
    evidence: dict | None = dc.field(default=None, compare=False, hash=False)


@dc.dataclass(frozen=True)
class HearingUncertain:
    evidence: dict = dc.field(compare=False, hash=False)
    more: bool = False


@dc.dataclass(frozen=True)
class Typed:
    text: str


@dc.dataclass(frozen=True)
class PiecePlaying:
    pid: int


@dc.dataclass(frozen=True)
class PiecePlayed:
    pid: int


@dc.dataclass(frozen=True)
class PieceFailed:
    pid: int
    reason: str


@dc.dataclass(frozen=True)
class Presence:                 # the door, level: is the working session there now
    there: bool
    why: str = ""


@dc.dataclass(frozen=True)
class Copy:                     # the line, level: is a copy running now to take the caller's words (none between calls)
    up: bool


@dc.dataclass(frozen=True)
class Read:                     # the copy took the post in
    uid: str


@dc.dataclass(frozen=True)
class PostFailed:               # the copy could not take the post (it is not running): the copy is down, not the session
    uid: str
    why: str = ""


@dc.dataclass(frozen=True)
class Lost:                     # the copy took the post in, then died before any of its answer was said: the copy is down
    uid: str
    why: str = ""


@dc.dataclass(frozen=True)
class Tick:
    pass


# --------------------------------------------------------------------------------------------------------------- effects
@dc.dataclass(frozen=True)
class Append:
    entry: dict = dc.field(hash=False, compare=False)


@dc.dataclass(frozen=True)
class Say:
    pid: int
    turn: int
    text: str


@dc.dataclass(frozen=True)
class Prepare:                  # (2026-12-05) a sentence held only by the caller's quiet time: its voice may be made now, not sounded
    pid: int
    turn: int
    text: str


@dc.dataclass(frozen=True)
class CloseSpeech:
    turn: int


@dc.dataclass(frozen=True)
class Cut:
    why: str


@dc.dataclass(frozen=True)
class Pause:                    # round 8: hold my voice where it is (a false stop costs nothing: Resume continues it)
    why: str


@dc.dataclass(frozen=True)
class Resume:
    pass


@dc.dataclass(frozen=True)
class Duck:
    pass


@dc.dataclass(frozen=True)
class Unduck:
    pass


@dc.dataclass(frozen=True)
class ToTalker:                 # the caller's words go to the call's copy, never into the working session
    uid: str
    text: str


@dc.dataclass(frozen=True)
class TalkerCut:                # the caller's voice cut the copy's reply: what the caller heard of it, and what not
    heard: tuple
    unheard: tuple
    interrupted_mid: bool = False


@dc.dataclass
class Piece:
    pid: int
    text: str
    kind: str
    refs: list
    state: str = "held"         # held | sent | playing




class Core:
    def __init__(self, entries=(), yield_secs=YIELD_SECS, quiet_s=QUIET_AFTER_CALLER_S):
        # One mind in two seats: the caller talks with a copy of the working session; the caller's words go to it, its sentences are spoken.
        self.yield_secs, self.quiet_s = yield_secs, quiet_s
        self.entries = []
        self.call = None
        self.utterances = {}                # u -> the caller entry
        self.ended = {}             # u -> end entry
        self.posts = {}             # uid -> {"us", "text", "at", "state", "back"}
        self.posted = set()         # utterances carried by a post
        self.holding = []           # utterances kept while away, in order
        self.u_seq = self.post_seq = self.pid_seq = 0
        self.there = None
        self.copy_up = False        # a copy is running to take the caller's words (transient: none after a restart until the line says so)
        self.told_away = False      # this absence has been told (R6: once)
        self.owed = {}              # uid -> line key: a notice owed at the next call
        self.floor, self.ducked, self.over = OPEN, False, False
        self.pieces = []
        self.prepared = None        # the held sentence whose voice was asked to be made ahead (Prepare)
        # (view only, in memory) sentences shown on the page ahead of the voice that left the mouth with no line of their own
        # in the thread: the rest of a reply cut with its first sentence. entry n -> [(pid, text, "cut" | "unsaid")]
        self.gone = {}
        self.caller_last = -1e9            # when the caller's voice was last heard (rule: never over the caller)
        self.talk_from = None           # when the caller's current stretch of talk began (voice-on with no gap over LONG_TURN_QUIET_S)
        self.dc_owed = False            # "I didn't catch that." said or waiting since the caller's last understood words
        self.near_cut_at = None         # a pause for near-end voice not yet settled by the caller's hearing
        self.paused = False             # round 8: my voice is paused in place (Pause), not cut
        self.voice_on_at, self.last_post_at = -1e9, None
        self.long_turn = False    # (round 6: a continuation of a post is labelled so)
        self.false_cut, self.false_cut_open = [], False     # a cut whose hearing is still out: (text, kind, refs) said again if not the caller's
        self._out, self._at = None, 0.0
        for e in entries:
            self._fold(dict(e))

    # ------------------------------------------------------------------------------------------------- the fold
    def _fold(self, e):
        if e.get("k") == "he":          # (an older thread file names the caller's rows "he": read them as "caller")
            e["k"] = "caller"
        self.entries.append(e)
        k = e["k"]
        if k == "caller":
            self.utterances[e["u"]] = e
            self.u_seq = max(self.u_seq, int(e["u"][1:]))
        elif k == "end":
            self.ended[e["u"]] = e
            if e["u"] in self.holding:
                self.holding.remove(e["u"])
        elif k == "post":
            self.posts[e["uid"]] = {"us": list(e["us"]), "text": e["text"], "at": e["at"], "state": "posted",
                                    "back": bool(e.get("back"))}
            self.posted.update(e["us"])
            self.holding = [u for u in self.holding if u not in e["us"]]
            self.post_seq = max(self.post_seq, int(e["uid"][1:]))
        elif k == "got":
            p = self.posts.get(e["uid"])
            if p is not None:
                if e["state"] == "failed":
                    p["state"] = e["state"]
                    self.posted.difference_update(p["us"])
                elif not (p["state"] == "read" and e["state"] == "received"):
                    p["state"] = e["state"]
                if e["state"] == "read" and p["back"]:
                    self.told_away = False      # (what was kept has gone in: a later absence is told again)
        elif k == "hold":
            self.holding += [u for u in e["us"] if u not in self.holding]
        elif k == "closed" and e.get("u") in self.utterances:
            self.utterances[e["u"]] = {**self.utterances[e["u"]], "more": False}    # (its turn ended with it)
        elif k == "me":
            self.pid_seq = max(self.pid_seq, e.get("piece", 0))
            if e.get("kind") == "back":
                for uid in e.get("refs", ()):
                    self.owed.pop(uid, None)
        elif k in ("cut",) and e.get("piece"):
            self.pid_seq = max(self.pid_seq, e["piece"])
        elif k == "unsaid" and e.get("pieces"):
            self.pid_seq = max(self.pid_seq, *e["pieces"])
        elif k == "event":
            w = e["what"]
            if w == "call_start":
                self.call = e["call"]
            elif w == "call_end":
                self.call = None
            elif w == "presence":
                self.there = e["there"]
                if e["there"]:
                    self.told_away = False
            elif w == "told_away":
                self.told_away = True
            elif w == "owed":
                self.owed[e["uid"]] = e["line"]

    def _append(self, k, **f):
        e = {"n": len(self.entries) + 1, "at": round(self._at, 3), "k": k, **f}
        if self.call and "call" not in e:
            e["call"] = self.call
        self._fold(e)
        self._out.append(Append(e))
        return e

    # ------------------------------------------------------------------------------------------------- the step
    def step(self, inp, at=0.0):
        self._out, self._at = [], at
        name = type(inp).__name__
        if name == "CallerVoiceOn":
            if at - self.caller_last > LONG_TURN_QUIET_S:
                self.talk_from = at         # (a new stretch of the caller's talk; a shorter gap continues the one before)
            self.caller_last = at
            self.voice_on_at = at
        elif name == "CallerTurnEnd" or (name == "HearingUncertain" and caller_sound(inp.evidence)):
            # the quiet runs from the caller's last VOICE, which the audio shell reports (the turn end comes after the endpoint
            # hold and the recognisers: ~1.4 s later); CallerVoiced is not used, it ticks through the caller's silent hold
            ago = float((inp.evidence or {}).get("voice_ended_ago") or 0.0)
            self.caller_last = max(self.caller_last, at - ago)
        getattr(self, "_on_" + type(inp).__name__)(inp)
        self._reconcile()
        self._flush()
        out, self._out = self._out, None
        return out

    def _signal(self, sig):
        self.floor, act = FLOOR[(self.floor, sig)]
        if act == "duck" and not self.ducked:
            self.ducked = True
            self._out.append(Duck())
        elif act == "unduck" and self.ducked:
            self.ducked = False
            self._out.append(Unduck())

    def _speaking(self):
        return any(p.state != "held" for p in self.pieces)

    # ----- calls
    def _reset_call_state(self):
        self.floor, self.ducked, self.pieces, self.over = OPEN, False, [], False
        self.paused, self.near_cut_at = False, None
        self.false_cut, self.false_cut_open = [], False
        self.prepared, self.long_turn, self.dc_owed = None, False, False
        self.talk_from, self.caller_last, self.voice_on_at, self.last_post_at = None, -1e9, -1e9, None

    def _on_CallStart(self, i):
        if self.call:
            return
        self._reset_call_state()
        self._append("event", what="call_start", call=i.call)
        for uid, line in list(self.owed.items()):
            self._speak(line, [uid], kind="back")

    def _on_CallEnd(self, i):
        if not self.call:
            return
        if self.pieces:
            if self._speaking():
                self._out.append(Cut("the call ended"))
            self._stop_speech("the call ended")
        if self.ducked:
            self.ducked = False
            self._out.append(Unduck())
        self._reset_call_state()
        pending = [u for u in self.utterances if u not in self.ended]
        self._append("event", what="call_end", why=i.why, pending=pending)

    # ----- the caller's voice
    def _on_CallerVoiceOn(self, i):
        if not self.call:
            return
        if self.floor in (MINE, BOTH):
            self.over = True
        self._signal("caller_on")

    def _on_TalkerSays(self, i):
        """A sentence of the copy's reply, spoken in order as it streams (one turn of the mouth per reply)."""
        if self.call and i.text.strip():
            self._say_text(i.text, [f"t{i.turn}"], kind="talk")

    def _on_ReadBack(self, i):
        """The line's read-back of an approval, in the platform's own words: one piece of its own kind, so it is played whole or
        not at all (a "me" line of kind read_back says it played to its end; a cut or unsaid line says it did not)."""
        if self.call and i.text.strip():
            self._say_text(i.text, [i.ref], kind="read_back")

    def _on_NearVoice(self, i):
        """Round 5: near-end voice (the canceller's output) while I speak: my voice pauses at once. The cut is provisional
        (_resume_false_cut): the gate's hearing settles it, or with no turn of the caller's it resumes after NEAR_RESUME_S."""
        if self.call and self._speaking() and not self.paused:
            # round 8: PAUSE, not cut: if it proves to be nothing of the caller's, the same sentence continues from where it stopped
            self._out.append(Pause("near-end voice"))
            self.paused, self.near_cut_at = True, self._at
            self._append("event", what="paused", why="near-end voice")

    def _on_CallerVoiced(self, i):
        """Design rule: the gate alone (its confirmation over my voice) never stops my voice; it confirmed my own echo on
        the loud paths. The stop is NearVoice (the near-end signal, fast with the gate's agreement, slow without), or the caller's
        admitted words over mine (_on_HisTurnEnd)."""
        return

    def _on_CallerVoiceOff(self, i):
        if not self.call:
            return
        self._pause_was_callers("the caller's voice")
        self._settle_cut()                  # (the caller's voice ended: the cut it caused was the caller's)
        self._signal("caller_off")
        self.over = False

    def _on_CallerTurnEnd(self, i):
        if not self.call:
            return
        if is_confirmation(i.text):
            if self.paused:
                self._unpause("backchannel")
        else:
            self._pause_was_callers("the caller's words")
            self._settle_cut()              # (the caller's words: the cut was real)
        # (2026-12-04) a long turn is the caller's stretch of talk, not the last piece of it: a long answer is cut into pieces at
        # every 0.6 s pause, each under LONG_TURN_S, so the long quiet never applied inside it and, once the caller's words were
        # read sooner, the line started speaking in the caller's thinking pauses (3 Dec bench: 5 of 30 long turns, was 2 of 30)
        span = self.caller_last - self.talk_from if self.talk_from is not None else 0.0
        self.long_turn = max(i.secs or 0.0, span) >= LONG_TURN_S
        self.dc_owed = False                # the caller was understood: a "didn't catch" not yet said is moot
        self.pieces = [p for p in self.pieces if not (p.kind == "didnt_catch" and p.state == "held")]
        if self.floor == BOTH and self._speaking() and not is_confirmation(i.text):
            # The caller's admitted words over my voice took the floor even when their voiced time stayed under yield_secs ("Stop.":
            # the bench missed the cut in 3 of 6): my voice stops, as for any cut.
            # A bare reaction ("yes", "okay") is a backchannel and my voice carries on (design 11-14 §2.4).
            self._out.append(Cut("the caller's words over mine"))
            self._cut_air("the caller's words over mine")
            self._settle_cut()
        ev = i.evidence or {}
        uncertain = ev.get("lexical_uncertain") is True and bool(i.other) and not near_same(i.text, i.other)
        self._utterance(text=i.text, other=i.other if uncertain else "", uncertain=uncertain, more=i.more,
                        over=self.over or self.floor in (MINE, BOTH))
        if not i.more:
            self._signal("caller_off")
            self.over = False

    def _unpause(self, why):
        self.paused, self.near_cut_at = False, None
        self._out.append(Resume())
        self._append("event", what="resumed_in_place", why=why)

    def _pause_was_callers(self, why):
        """A pause the caller's voice or words settle as real: it becomes a cut."""
        if self.paused:
            self.paused, self.near_cut_at = False, None
            self._out.append(Cut(why))
            self._cut_air(why)
            self._settle_cut()

    def _on_HearingUncertain(self, i):
        if not self.call:
            return
        if caller_sound(i.evidence):
            self._pause_was_callers("the caller's sound")
            self._settle_cut()
            self.u_seq += 1
            u = f"u{self.u_seq}"
            self._append("caller", u=u, text="", unread=True, reason=str((i.evidence or {}).get("reason", "")))
            self._end(u, "said_back", "the caller's sound, no words made out")
            if not self.dc_owed:                # at most once until the caller is understood again; never twice in a row
                self.dc_owed = True
                self._speak("didnt_catch", [u], kind="didnt_catch")
        else:
            self._append("noise", reason=str((i.evidence or {}).get("reason", "")))
        if not i.more:
            self._close_open(str((i.evidence or {}).get("reason", "")))
            self._signal("caller_off")
            self.over = False
            if self.false_cut_open and not caller_sound(i.evidence):
                self._resume_false_cut()
            if self.paused and not caller_sound(i.evidence):
                self._unpause("not the caller's: " + str((i.evidence or {}).get("reason", ""))[:60])

    def _close_open(self, why):
        """(2026-12-09) The caller's turn split at a pause (`more`) ends in a sound that is not words of the caller's (a
        distant sound, an echo, nothing readable): the words before it are the whole turn, and go in now. Before, they
        waited for the caller's next words: 72 s of silence on the 9 Dec call, when the continuation was a distant sound."""
        for u, e in self.utterances.items():
            if e.get("more") and u not in self.ended and u not in self.posted and u not in self.holding:
                self._append("closed", u=u, why=why[:80] or "its continuation was no words of the caller's")

    def _on_Typed(self, i):
        if self.call:
            self._utterance(text=i.text, typed=True)

    def _utterance(self, **f):
        """A new utterance of the caller's. (No say-back: rule R2 is withdrawn; a doubtful reading goes to the copy at once.)"""
        self.u_seq += 1
        u = f"u{self.u_seq}"
        self._append("caller", u=u, **{k: v for k, v in f.items() if v not in (None, "", False)})

    # ----- the groups: consecutive utterances joined while the recording was cut at its longest (more)
    def _groups(self):
        """Utterances not ended, not posted and not held, as groups ready to go (the last one closed) or still open."""
        out, cur = [], []
        for u, e in self.utterances.items():
            if u in self.ended or u in self.posted or u in self.holding or e.get("unread"):
                continue
            cur.append(u)
            if not e.get("more"):
                out.append(cur)
                cur = []
        return out              # (an open group, still `more`, is not ready)

    def _uncertain(self, g):
        return any(self.utterances[u].get("uncertain") for u in g)

    # ----- the caller's words to the copy
    def _reconcile(self):
        # R6: on return (the working session there and a copy running), what was kept goes in, in order, as one post.
        if self.there and self.copy_up and self.holding:
            us = list(self.holding)
            self._post(us, back=True)
        for g in self._groups():
            self._post(g, how="unsure" if self._uncertain(g) else "")

    def _post(self, us, how="", back=False, words_of=None):
        words = [self.utterances[u] for u in (words_of or us)]
        if (self.there is False or not self.copy_up) and not back:
            self._hold(us)
            return
        first = words[0]
        if not back and self.last_post_at is not None and 0 <= self.voice_on_at - self.last_post_at <= CONTINUE_S:
            how = "continued" + (" · " + how if how else "")
        if not back:
            self.last_post_at = self._at
        text = label(first["at"], typed=bool(first.get("typed")), how=how) + "\n" + "\n".join(w["text"] for w in words if w.get("text"))
        others = [w.get("other") or w["text"] for w in words if w.get("text")]
        if "unsure" in how:
            text += "\n(second reading: " + " ".join(others) + ")"
        self.post_seq += 1
        uid = f"p{self.post_seq}"
        self._supersede_talk()
        self._append("post", uid=uid, us=list(us), text=text, **({"back": True} if back else {}), to="talker")
        self._out.append(ToTalker(uid, text))

    def _supersede_talk(self):
        """(2026-11-29) The caller's new words supersede whatever of the copy's earlier replies has not sounded
        yet; it is never spoken after a later turn of the caller's has started. A reply that had begun to sound is told as a cut (what
        the caller heard, what not); one that never sounded is written as not said (the line tells the copy)."""
        held = [q for q in self.pieces if q.kind == "talk" and q.state == "held"]
        for refs in {tuple(q.refs) for q in held}:
            group = [q for q in held if tuple(q.refs) == refs]
            if any(q.kind == "talk" and tuple(q.refs) == refs and q.state != "held" for q in self.pieces):
                continue                    # (a sentence of it is in the air: the cut path decides)
            self.pieces = [q for q in self.pieces if q not in group]
            heard = self._heard_this_call(list(refs))
            if heard:
                self._append("cut", text=group[0].text, piece=group[0].pid, kind="talk", refs=list(refs), why="the caller's next words")
                self._gone(group[1:], "cut")
                self._out.append(TalkerCut(heard, tuple(q.text for q in group)))
            else:
                self._append("unsaid", texts=[q.text for q in group], pieces=[q.pid for q in group], why="the caller's next words came first")

    def _heard_this_call(self, refs):
        """The copy's sentences of the reply `refs` that sounded ON THIS CALL. A reply's refs are its turn on the copy
        ("t8"), and the copy's turns are counted from 1 again at every call while the thread keeps every call: matched
        over the whole thread, a reply that never sounded took a sentence of an earlier call's turn 8 as "the caller heard"."""
        return tuple(e["text"] for e in self.entries if e["k"] == "me" and e.get("kind") == "talk" and e.get("refs") == list(refs)
                     and e.get("call") == self.call)

    def _hold(self, us, told=False):
        self._append("hold", us=list(us))
        if self.call and not told:
            if not self.told_away:
                self._append("event", what="told_away")
                self._speak("away", list(us))
            else:
                self._speak("kept", list(us))

    def _end(self, u, how, detail=""):
        if u not in self.ended:
            self._append("end", u=u, how=how, **({"detail": detail} if detail else {}))

    def _on_Presence(self, i):
        if i.there != self.there:
            self._append("event", what="presence", there=i.there, **({"why": i.why} if i.why else {}))

    def _on_Copy(self, i):
        self.copy_up = i.up

    def _on_Read(self, i):
        p = self.posts.get(i.uid)
        if p is None or p["state"] not in ("posted", "received"):
            return
        if p["state"] == "posted":
            self._append("got", uid=i.uid, state="received")
        self._append("got", uid=i.uid, state="read")
        for u in p["us"]:
            self._end(u, "typed")           # (R1: the copy took it in)
        if p["back"]:
            self._append("event", what="owed", uid=i.uid, line="back")
            if self.call:
                self._speak("back", [i.uid], kind="back")

    def _on_PostFailed(self, i):
        p = self.posts.get(i.uid)
        if p is None or p["state"] != "posted":
            return
        self._append("got", uid=i.uid, state="failed", why=i.why)
        self.copy_up = False                # (the copy is down; the working session's presence is the door's alone)
        self._hold([u for u in p["us"] if u not in self.ended], told=p["back"])     # (kept words kept again: nothing new to say)

    def _on_Lost(self, i):
        """The caller's words the copy had taken in, lost with it before any answer sounded: kept as when the copy could not take them
        (their single ending stays; they go in again when a copy runs)."""
        p = self.posts.get(i.uid)
        if p is None or p["state"] != "read":
            return
        self._append("got", uid=i.uid, state="failed", why=i.why or "the copy stopped before answering")
        self.copy_up = False
        self._hold(list(p["us"]), told=p["back"])

    def _on_Tick(self, i):
        if not self.call:
            return
        if (self.floor not in (CALLER, BOTH) and self._at - self.caller_last >= OPEN_TURN_S
                and any(e.get("more") for u, e in self.utterances.items()
                        if u not in self.ended and u not in self.posted and u not in self.holding)):
            self._close_open(f"no more of the caller's voice for {OPEN_TURN_S:g} s")     # (the safety net)
        if (self.near_cut_at is not None and self.false_cut_open and self._at - self.near_cut_at >= NEAR_RESUME_S
                and self.floor not in (CALLER, BOTH)):
            self._resume_false_cut()        # (near-end voice, but no turn of the caller's opened: not the caller)
        if (self.paused and self.near_cut_at is not None and self._at - self.near_cut_at >= NEAR_RESUME_S
                and self.floor not in (CALLER, BOTH)):
            self._unpause("no turn of the caller's opened")

    # ----- my voice
    def _speak(self, key, refs, kind="line"):
        self._say_text(LINES[key], refs, kind)

    def _say_text(self, text, refs, kind):
        if not self.call:
            return
        self.pid_seq += 1
        self.pieces.append(Piece(self.pid_seq, text, kind, list(refs)))

    def _quiet(self):
        """How long the caller's voice must have been quiet before anything of mine starts (after a long turn: the long quiet)."""
        return max(self.quiet_s, LONG_TURN_QUIET_S) if self.quiet_s and self.long_turn else self.quiet_s

    def floor_free(self, at):
        """The floor is free on both sides: nothing of mine in the mouth or waiting, no voice or turn of the caller's (a turn of the caller's
        holds the floor until its reading is in), and the caller's quiet time since the caller's last voice has passed. (Design rule: what
        results from the working session waits for this, in a queue; it never goes in over either of us.)"""
        return bool(self.call) and self.floor == OPEN and not self.pieces and at - self.caller_last >= self._quiet()

    def held_until(self):
        """When a sentence of mine held only by the caller's quiet time may start (the caller's last voice + the quiet), else None. The line
        ticks the core at that moment (2026-12-05: it waited for the next poll of the session, up to session.poll_s more)."""
        if (not self.call or self.floor in (CALLER, BOTH) or self._speaking()
                or not any(p.state == "held" for p in self.pieces)):
            return None
        return self.caller_last + self._quiet()

    def _flush(self):
        """One sentence in the mouth at a time; a new one starts only when the floor is not the caller's."""
        if not self.call or self.floor in (CALLER, BOTH) or self._speaking():
            return
        if self._at - self.caller_last < self._quiet():
            # only the caller's quiet time holds it: its voice is made now, so it sounds when the time is up (nothing is heard
            # sooner; the mouth plays nothing until Say)
            p = next((p for p in self.pieces if p.state == "held"), None)
            if p is not None and p.kind == "talk" and self.prepared != p.pid:
                self.prepared = p.pid
                self._out.append(Prepare(p.pid, p.pid, p.text))
            return
        p = next((p for p in self.pieces if p.state == "held"), None)
        if p is None:
            return
        group = [p]
        if p.kind == "talk":
            # round 9: the reply's sentences go to the mouth as ONE turn: the first is made and played at once, the rest is
            # made behind it on the same voice stream (no gap of a fresh synthesis between sentences)
            i = self.pieces.index(p) + 1
            while i < len(self.pieces) and self.pieces[i].state == "held" and self.pieces[i].kind == p.kind \
                    and self.pieces[i].refs == p.refs:
                group.append(self.pieces[i])
                i += 1
        self._signal("my_on")
        for q in group:
            q.state = "sent"
            self._out.append(Say(q.pid, p.pid, q.text))
        self._out.append(CloseSpeech(p.pid))

    def _on_PiecePlaying(self, i):
        for p in self.pieces:
            if p.pid == i.pid and p.state == "sent":
                p.state = "playing"

    def _on_PiecePlayed(self, i):
        p = next((p for p in self.pieces if p.pid == i.pid and p.state != "held"), None)
        if p is None:
            return
        self.pieces.remove(p)
        self._append("me", text=p.text, piece=p.pid, kind=p.kind, refs=p.refs)
        if not self._speaking():
            self._signal("my_off")

    def _on_PieceFailed(self, i):
        p = next((p for p in self.pieces if p.pid == i.pid), None)
        if p is None:
            return
        self._append("event", what="piece_failed", piece=p.pid, reason=i.reason)
        self._gone([p], "unsaid")
        self.pieces.remove(p)
        if not self._speaking():
            self._signal("my_off")

    def _cut_air(self, why):
        """The caller's voice took the floor: the sentence in the air is cut, and the copy is told what the caller heard of its reply."""
        air = [p for p in self.pieces if p.state != "held"]
        for p in air:
            if p not in self.pieces:
                continue                    # (a reply's later sentences in the mouth already went with its rest)
            was_playing = (p.state == "playing")
            self.pieces.remove(p)
            self._append("cut", text=p.text, piece=p.pid, kind=p.kind, refs=p.refs, why=why,
                         **({"was_playing": True} if was_playing else {}))
            if p.kind == "talk":            # the copy is told what the caller heard of its reply and what not
                heard = self._heard_this_call(p.refs)
                rest = [q for q in self.pieces if q.kind == "talk" and q.refs == p.refs]
                unheard = (p.text,) + tuple(q.text for q in rest)
                self._gone(rest, "cut")
                self.pieces = [q for q in self.pieces if not (q.kind == "talk" and q.refs == p.refs)]
                self._out.append(TalkerCut(heard, unheard, interrupted_mid=was_playing))
        if air:
            self._signal("my_off")
            # Until the caller's words arrive this cut is provisional: if the hearing says the sound was not the caller's (my own echo, a
            # noise), what was in the air is said again (_resume_false_cut).
            self.false_cut = [(p.text, p.kind, list(p.refs)) for p in air]
            self.false_cut_open = True

    def _gone(self, pieces, how):
        """(view only) Sentences that leave the mouth with no line of their own: shown under the thread's last entry."""
        if pieces and self.entries:
            self.gone.setdefault(self.entries[-1]["n"], []).extend((q.pid, q.text, how) for q in pieces)

    def _resume_false_cut(self):
        """The sound that took the floor was not the caller's: no "didn't catch"; the cut sentence goes on."""
        front = []
        for text, kind, refs in self.false_cut:
            self.pid_seq += 1
            front.append(Piece(self.pid_seq, text, kind, refs))
        self.pieces[:0] = front
        if front:
            self._append("event", what="false_cut_resumed", sentences=[t for t, _, _ in self.false_cut])
        self._settle_cut()

    def _settle_cut(self):
        self.false_cut, self.false_cut_open, self.near_cut_at = [], False, None

    def _stop_speech(self, why):
        air = [p for p in self.pieces if p.state != "held"]
        rest = [p for p in self.pieces if p.state == "held"]
        for p in air:
            self._append("cut", text=p.text, piece=p.pid, kind=p.kind, refs=p.refs, why=why)
        if rest:
            self._append("unsaid", texts=[p.text for p in rest], pieces=[p.pid for p in rest], why=why)
        was = bool(air)
        self.pieces = []
        if was:
            self._signal("my_off")

    # ------------------------------------------------------------------------------------------------- views (pure)
    def ledger(self):
        """Every utterance of the caller's with its ending (None = still owed: held while away)."""
        return [{"u": u, "text": e.get("text", ""), "other": e.get("other", ""), "ending": (self.ended.get(u) or {}).get("how"),
                 "detail": (self.ended.get(u) or {}).get("detail", "")} for u, e in self.utterances.items()]

    def screen(self, tail=40):
        """The page's view. My sentences are shown as soon as they are written, ahead of the voice: each row of mine carries
        `said`: ahead (written, not sounding yet), playing (sounding now), said (it sounded to its end), cut (it was in the
        air or waiting behind one that was when the caller's voice cut in: "I was cut before saying"), unsaid (it never sounded:
        "I did not say"). The row of a sentence keeps its id (p<piece>) through all of these."""
        rows = []
        hidden, last_cut = set(), {}
        for e in self.entries:          # (a cut that proved not the caller's: the sentence was said again, the cut row is not shown)
            if e["k"] == "cut":
                last_cut[e.get("text")] = e["n"]
            elif e["k"] == "event" and e.get("what") == "false_cut_resumed":
                hidden.update(last_cut.pop(t) for t in e.get("sentences") or () if t in last_cut)
        for e in self.entries:
            k = e["k"]
            pid = e.get("piece")
            if k == "caller":
                rows.append({"id": e["n"], "who": "caller", "text": e.get("text") or "(not made out)", "typed": bool(e.get("typed")),
                             "unsure": bool(e.get("uncertain"))})
            elif k == "me":
                rows.append({"id": f"p{pid}" if pid else e["n"], "who": "me", "text": e["text"], "said": "said"})
            elif k == "cut" and e["n"] not in hidden and e.get("text"):
                rows.append({"id": f"p{pid}" if pid else e["n"], "who": "me", "text": e["text"], "said": "cut"})
            elif k == "unsaid":
                pids = e.get("pieces") or []
                for j, t in enumerate(e.get("texts") or ()):
                    rows.append({"id": f"p{pids[j]}" if j < len(pids) else f"{e['n']}.{j}", "who": "me", "text": t, "said": "unsaid"})
            elif k == "event" and e["what"] in ("call_start", "call_end"):
                rows.append({"id": e["n"], "who": "call", "text": "Call began" if e["what"] == "call_start" else "Call ended", "at": e["at"]})
            for gpid, t, how in self.gone.get(e["n"], ()):
                rows.append({"id": f"p{gpid}", "who": "me", "text": t, "said": how})
        for p in self.pieces:
            rows.append({"id": f"p{p.pid}", "who": "me", "text": p.text, "said": "playing" if p.state == "playing" else "ahead"})
        return {"type": "view", "call": self.call, "floor": self.floor, "rows": rows[-tail:], "base": max(0, len(rows) - tail),
                "items": [], "reads": [], "thinking": False, "speaking": self._speaking(),
                "queued_speech": sum(p.state == "held" for p in self.pieces), "there": self.there}
