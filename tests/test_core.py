"""The rules R1, R4, R6 of docs/design.md, on the pure core. Run: python3 -m unittest discover -s tests -p test_core.py"""
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import core as C  # noqa: E402

T0 = 1795788000.0           # 2026-11-27 (a fixed clock: the label's time is derived from it)
AGREE = {"lexical_uncertain": False}
DISAGREE = {"lexical_uncertain": True}


class Sim:
    """The core with a mouth that plays every sentence at once (unless `hold_mouth`), and a record of what went to the copy."""

    def __init__(self, entries=(), there=True, call=True, quiet=0.0, copy=True):
        self.core = C.Core(entries, quiet_s=quiet)      # (quiet after the caller's voice: tests/test_round3.py; 0 here)
        self.at = T0
        self.said, self.posts, self.entries = [], [], list(entries)
        self.hold_mouth = False
        self.in_mouth = []
        if there is not None:
            self.feed(C.Presence(there))
        if copy:
            self.feed(C.Copy(True))
        if call:
            self.feed(C.CallStart("c1"))

    def feed(self, inp, dt=0.0):
        self.at += dt
        out = self.core.step(inp, self.at)
        for e in out:
            if isinstance(e, C.Append):
                self.entries.append(e.entry)
            elif isinstance(e, C.Say):
                self.said.append(e.text)
                self.in_mouth.append(e.pid)
            elif isinstance(e, C.ToTalker):
                self.posts.append((e.uid, e.text))
        if not self.hold_mouth:
            while self.in_mouth:
                pid = self.in_mouth.pop(0)
                self.feed(C.PiecePlaying(pid))
                self.feed(C.PiecePlayed(pid))
        return out

    def caller(self, text, other="", ev=AGREE, more=False, dt=0.5):
        self.feed(C.CallerVoiceOn(), dt)
        self.feed(C.CallerTurnEnd(text, other, evidence=ev, more=more), 0.8)

    def receive_all(self):
        for uid, _ in list(self.posts):
            self.feed(C.Read(uid), 0.02)

    def endings(self):
        return {r["u"]: r["ending"] for r in self.core.ledger()}


def asked(s, text):
    """The caller's words passed to the copy and taken in; what was said so far is cleared."""
    n = len(s.posts)
    s.caller(text)
    uid = s.posts[n][0]
    s.feed(C.Read(uid), 0.05)
    s.said.clear()
    return uid


def talk(s, text, turn=1):
    """The copy's reply, its sentences arriving while the caller's voice is still on; when it goes off they go to the mouth as one
    turn. -> the effects of that release."""
    s.feed(C.CallerVoiceOn())
    for sentence in re.findall(r"[^.!?]+[.!?]", text):
        s.feed(C.TalkerSays(sentence.strip(), turn))
    return s.feed(C.CallerVoiceOff())


class R1_every_sentence_ends_once(unittest.TestCase):
    def test_admitted_words_end_typed_once_read(self):
        s = Sim()
        s.caller("the blue folder is on the left shelf")
        self.assertEqual(s.endings(), {"u1": None})          # passed on, not yet taken in by the copy: still owed
        s.feed(C.Read(s.posts[0][0]))
        self.assertEqual(s.endings(), {"u1": "typed"})
        ends = [e for e in s.entries if e["k"] == "end"]
        self.assertEqual(len(ends), 1)

    def test_callers_unreadable_sound_is_said_back_not_dropped(self):
        s = Sim()
        s.feed(C.CallerVoiceOn())
        s.feed(C.HearingUncertain({"reason": "no recognizer produced words for confirmed sound", "clarify": True}))
        self.assertEqual(s.endings(), {"u1": "said_back"})
        self.assertIn(C.LINES["didnt_catch"], s.said)

    def test_lost_frames_are_callers_sound(self):
        s = Sim()
        s.feed(C.HearingUncertain({"reason": "capture changed or lost frames during the candidate", "clarify": False}))
        self.assertEqual(s.endings(), {"u1": "said_back"})

    def test_echo_is_noise_not_a_sentence(self):
        s = Sim()
        s.feed(C.HearingUncertain({"reason": "no caller-attributed window while playback reference was present", "clarify": False}))
        self.assertEqual(s.endings(), {})
        self.assertEqual([e["k"] for e in s.entries if e["k"] == "noise"], ["noise"])
        self.assertEqual(s.said, [])

    def test_no_utterance_gets_two_endings_in_a_mixed_call(self):
        s = Sim()
        s.caller("check the backups")
        s.caller("skip the docs", "skip the dogs", DISAGREE)
        s.feed(C.Tick(), 3.0)
        s.feed(C.HearingUncertain({"reason": "x", "clarify": True}))
        s.receive_all()
        ends = [e["u"] for e in s.entries if e["k"] == "end"]
        self.assertEqual(sorted(ends), sorted(set(ends)))
        self.assertTrue(all(v is not None for v in s.endings().values()), s.endings())


class R2_withdrawn_doubtful_reading_typed_at_once(unittest.TestCase):
    """R2 was withdrawn on 2026-11-28 (design rule: nothing of the caller's own words is spoken back to the caller). tests/test_round3.py."""

    def test_a_doubtful_reading_ends_typed_once_received(self):
        s = Sim()
        s.caller("check the backups", "check the back ups now", DISAGREE)
        s.receive_all()
        self.assertEqual(s.endings(), {"u1": "typed"})


class R4_callers_words_and_one_label_line(unittest.TestCase):
    def test_post_is_label_plus_callers_words_verbatim(self):
        s = Sim()
        s.caller("  why did the test fail?  ")
        uid, text = s.posts[0]
        first, *rest = text.split("\n")
        self.assertRegex(first, r"^\[voice line · as heard · \d\d:\d\d:\d\dZ\]$")
        self.assertEqual(rest, ["  why did the test fail?  "])

    def test_continued_recording_goes_in_as_one_post(self):
        s = Sim()
        s.caller("after that check the", more=True)
        self.assertEqual(s.posts, [])
        s.caller("ERP backups")
        self.assertEqual(s.posts[0][1].splitlines()[1:], ["after that check the", "ERP backups"])

    def test_a_split_turn_whose_rest_is_not_the_callers_goes_in_at_once(self):
        # 9 Dec call: the caller's words, split at a pause, then a distant sound dropped by the gate: the words waited 72 s
        for ev in ({"reason": "a distant sound: -41.0 dBFS", "clarify": False}, {"reason": "unread", "clarify": True}):
            s = Sim()
            s.caller("where is the session you worked on", more=True)
            self.assertEqual(s.posts, [])
            s.feed(C.HearingUncertain(ev))
            self.assertEqual(len(s.posts), 1, ev)
            self.assertEqual(s.posts[0][1].splitlines()[1:], ["where is the session you worked on"])
            s.caller("and what happened to my asks")
            self.assertEqual(s.posts[1][1].splitlines()[1:], ["and what happened to my asks"])

    def test_a_split_turn_with_nothing_after_it_goes_in_after_the_quiet(self):
        s = Sim()
        s.caller("where is the session", more=True)
        s.feed(C.CallerVoiceOff())
        s.feed(C.Tick(), dt=1.0)
        self.assertEqual(s.posts, [])               # (the caller may go on)
        s.feed(C.Tick(), dt=4.0)
        self.assertEqual(s.posts[0][1].splitlines()[1:], ["where is the session"])

    def test_a_closed_turn_stays_closed_when_the_thread_is_read_again(self):
        s = Sim()
        s.caller("check the", more=True)
        s.feed(C.HearingUncertain({"reason": "echo", "clarify": False}))
        again = C.Core([e for e in s.core.entries if e["k"] in ("caller", "closed")])
        self.assertFalse(next(iter(again.utterances.values())).get("more"))

    def test_typed_on_the_call_page_is_labelled_typed(self):
        s = Sim()
        s.feed(C.Typed("run the tests"))
        self.assertIn("· typed ·", s.posts[0][1])

    def test_stop_goes_in_as_callers_word_and_the_line_stays_silent(self):
        s = Sim()
        s.caller("stop")
        self.assertEqual(s.posts[0][1].splitlines()[1:], ["stop"])
        s.receive_all()
        self.assertEqual(s.said, [])            # round 3: a stop word asks for silence (no "Sent. I see that...")


class R6_presence_from_the_door(unittest.TestCase):
    def test_away_words_are_held_and_caller_is_told_once(self):
        s = Sim(there=False)
        s.caller("check the backups")
        s.caller("and the mail queue")
        self.assertEqual(s.posts, [])
        self.assertEqual(s.said.count(C.LINES["away"]), 1)
        self.assertEqual(s.said.count(C.LINES["kept"]), 1)
        self.assertFalse(any(t.startswith("Received") for t in s.said))

    def test_held_words_survive_a_restart_and_go_in_on_return_told_once(self):
        s = Sim(there=False)
        s.caller("check the backups")
        s.caller("and the mail queue")
        s.feed(C.CallEnd("the caller hung up"))
        r = Sim(entries=s.entries, there=None, call=False)   # L restarted
        r.feed(C.Presence(True))
        self.assertEqual(len(r.posts), 1)
        self.assertEqual(r.posts[0][1].splitlines()[1:], ["check the backups", "and the mail queue"])
        r.receive_all()
        self.assertEqual(r.endings(), {"u1": "typed", "u2": "typed"})
        r.feed(C.CallStart("c2"))                             # told at the next call, once
        r.feed(C.CallEnd("x"))
        r.feed(C.CallStart("c3"))
        self.assertEqual(r.said.count(C.LINES["back"]), 1)

    def test_a_refused_post_is_held_not_lost_and_waits_for_a_copy(self):
        s = Sim(there=True)
        s.caller("check the backups")
        s.feed(C.PostFailed(s.posts[0][0], "the talker is not running"))
        self.assertIn(C.LINES["away"], s.said)
        self.assertEqual(s.endings(), {"u1": None})
        self.assertFalse([e for e in s.entries if e.get("what") == "presence" and e.get("there") is False])
        for _ in range(5):
            s.feed(C.Presence(True))
            s.feed(C.Tick(), 0.2)
        self.assertEqual(len(s.posts), 1)                   # the copy is down: nothing is re-sent
        s.feed(C.Copy(True))
        self.assertEqual(len(s.posts), 2)
        self.assertEqual(s.posts[1][1].splitlines()[1:], ["check the backups"])

    def test_a_new_absence_is_told_again(self):
        s = Sim(there=False)
        s.caller("one")
        s.feed(C.Presence(True))
        s.receive_all()
        s.feed(C.Presence(False))
        s.caller("two")
        self.assertEqual(s.said.count(C.LINES["away"]), 2)


class Only_its_own_few_lines(unittest.TestCase):
    def test_everything_the_line_says_by_itself_is_one_of_its_few_fixed_lines(self):
        s = Sim()
        s.caller("a")
        s.caller("b", "bee", DISAGREE)
        s.feed(C.Tick(), 3)
        s.receive_all()
        s.feed(C.HearingUncertain({"reason": "x", "clarify": True}))
        s.feed(C.Presence(False))
        s.caller("c")
        self.assertTrue(set(s.said) <= set(C.LINES.values()), set(s.said) - set(C.LINES.values()))

    def test_nothing_is_said_when_callers_words_are_taken_in(self):
        s = Sim()
        s.caller("the kettle is on the counter")
        s.receive_all()
        self.assertEqual(s.said, [])


class Older_thread_files(unittest.TestCase):
    """A thread file written before the caller's rows were named "caller" names them "he": it still loads, the same way."""

    def test_old_he_rows_fold_as_the_callers_words(self):
        old = [{"n": 1, "at": 0.0, "k": "event", "what": "call_start", "call": "c1"},
               {"n": 2, "at": 1.0, "k": "he", "u": "u1", "text": "check the backups", "call": "c1"},
               {"n": 3, "at": 2.0, "k": "hold", "us": ["u1"], "call": "c1"}]
        core = C.Core(old)
        self.assertEqual([e["k"] for e in core.entries], ["event", "caller", "hold"])
        self.assertEqual(core.ledger(), [{"u": "u1", "text": "check the backups", "other": "", "ending": None, "detail": ""}])
        self.assertEqual(core.u_seq, 1)
        self.assertEqual([r["who"] for r in core.screen()["rows"] if r["who"] != "call"], ["caller"])


if __name__ == "__main__":
    unittest.main()
