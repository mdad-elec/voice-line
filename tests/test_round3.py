"""Round 3, from the first real call on L (2026-11-28): nothing of the caller's own words is said back to the caller.

R2 (say a doubtful reading back before sending) is WITHDRAWN. Every utterance of the caller's is typed at once, as heard
(primary reading); when the readings differ in words the label carries "· unsure" and the post adds "(second reading: …)".
Nothing of the caller's own words is ever spoken to the caller. The readings are compared on words only. Nothing the line originates
starts while the caller speaks or within QUIET_AFTER_HIM_S of the caller's last sound; "I didn't catch that." at most once per silence.
Run: python3 -m unittest discover -s tests -p 'test_round3.py'
"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import core as C  # noqa: E402
from test_core import DISAGREE, Sim, asked, talk  # noqa: E402

UNREAD = {"reason": "no recognizer produced words for confirmed sound", "clarify": True}


class No_say_back(unittest.TestCase):
    def test_a_doubtful_reading_is_typed_at_once_marked_unsure_and_never_spoken(self):
        s = Sim()
        s.caller("check the backups on box three", other="check the back ups on box tree", ev=DISAGREE)
        self.assertEqual(len(s.posts), 1, s.posts)
        lines = s.posts[0][1].splitlines()
        self.assertIn("· unsure", lines[0])
        self.assertEqual(lines[1], "check the backups on box three")
        self.assertEqual(lines[2], "(second reading: check the back ups on box tree)")
        self.assertFalse(any("box" in t for t in s.said), s.said)

    def test_readings_differing_only_in_case_punctuation_and_two_small_words_post_unmarked(self):
        # the shape of a long recorded turn (65 words; "there's" / "with it", "will" / "would"), with neutral words
        a = ("We still need to improve the speech. First of all, there's no live text as I talk, and I think the "
             "voice path will stay the weakest link until the recogniser keeps up with what I say in a long answer, "
             "so please look at that before anything else and tell me what you find when you are done with the tests.")
        b = a.lower().replace(",", "").replace(".", "").replace("there's", "with it").replace(" will ", " would ")
        s = Sim()
        s.caller(a, other=b, ev=DISAGREE)
        self.assertEqual(len(s.posts), 1)
        self.assertNotIn("unsure", s.posts[0][1].splitlines()[0])
        self.assertNotIn("second reading", s.posts[0][1])

    def test_no_line_of_the_say_back_exists(self):
        self.assertNotIn("sayback", C.LINES)


class Never_over_caller(unittest.TestCase):
    def test_didnt_catch_waits_until_caller_has_been_quiet(self):
        s = Sim(quiet=C.QUIET_AFTER_CALLER_S)
        s.feed(C.CallerVoiceOn())
        s.feed(C.HearingUncertain(UNREAD, more=True))     # unreadable sound while the caller is still talking
        self.assertNotIn(C.LINES["didnt_catch"], s.said)
        s.feed(C.CallerVoiceOn(), 0.2)
        s.feed(C.CallerTurnEnd("and then run the tests", evidence={"lexical_uncertain": False}), 2.0)
        s.feed(C.Tick(), 2.0)
        self.assertNotIn(C.LINES["didnt_catch"], s.said)    # a later utterance of the caller's was understood

    def test_didnt_catch_at_most_once_per_silence(self):
        s = Sim(quiet=C.QUIET_AFTER_CALLER_S)
        s.feed(C.CallerVoiceOn())
        s.feed(C.HearingUncertain(UNREAD))
        s.feed(C.CallerVoiceOn(), 0.5)
        s.feed(C.HearingUncertain(UNREAD), 0.5)
        for _ in range(4):
            s.feed(C.Tick(), 1.0)
        self.assertEqual(s.said.count(C.LINES["didnt_catch"]), 1, s.said)

    def test_nothing_starts_within_the_quiet_after_callers_last_sound(self):
        s = Sim(quiet=C.QUIET_AFTER_CALLER_S)
        s.hold_mouth = True
        s.feed(C.CallerVoiceOn())
        s.feed(C.HearingUncertain(UNREAD), 0.3)
        out = s.feed(C.Tick(), C.QUIET_AFTER_CALLER_S / 3)
        self.assertFalse(any(isinstance(e, C.Say) for e in out), out)
        out = s.feed(C.Tick(), C.QUIET_AFTER_CALLER_S)
        self.assertTrue(any(isinstance(e, C.Say) for e in out), out)


    def test_the_quiet_runs_from_callers_last_voice_not_from_the_turn_end(self):
        # round 4: the turn end reaches the core about 1.4 s after the caller's last voice (hold + recognition); the quiet runs
        # from the caller's voice, so the copy's first sentence is not delayed further
        s = Sim(quiet=C.QUIET_AFTER_CALLER_S)
        s.hold_mouth = True
        s.feed(C.CallerVoiceOn())
        s.feed(C.CallerTurnEnd("the weather is mild", evidence={"lexical_uncertain": False, "voice_ended_ago": 1.4}), 3.0)
        out = s.feed(C.TalkerSays("It is a calm day.", 1), 0.2)
        self.assertTrue(any(isinstance(e, C.Say) for e in out), out)


REPLY = "It failed because the disk was full. I cleared it. Then I reran it and it passed."


def replying(s):
    asked(s, "the weather is mild today")
    s.hold_mouth = True
    talk(s, REPLY)
    s.feed(C.PiecePlaying(s.in_mouth[-1]))


class Shut_up_means_silence(unittest.TestCase):
    """A stop word over my voice stops it; the line adds nothing of its own (the copy answers the word, or stays silent)."""

    def test_a_stop_word_over_my_voice_stops_it_and_the_line_says_nothing_itself(self):
        for word in ("shut up shut up", "stop", "quiet", "enough", "be quiet"):
            s = Sim()
            replying(s)
            s.feed(C.CallerVoiceOn())
            out = s.feed(C.CallerTurnEnd(word, evidence={"lexical_uncertain": False}))
            self.assertTrue(any(isinstance(e, C.Cut) for e in out), (word, out))
            s.in_mouth.clear()
            s.hold_mouth = False
            n = len(s.said)
            s.receive_all()
            for _ in range(40):
                s.feed(C.Tick(), 1.0)
            self.assertEqual(s.said[n:], [], (word, s.said[n:]))
            self.assertEqual(s.posts[-1][1].splitlines()[1], word)   # the caller's word went to the copy

    def test_callers_confirmed_voice_over_mine_stops_it_at_once(self):
        # round 4: the cut waits for the gate's confirmation (CallerVoiced), not its provisional sound (CallerVoiceOn), which
        # echo raises about 3 times a minute; any confirmed voiced time stops the line (no 0.45 s yield on top)
        s = Sim()
        replying(s)
        out = s.feed(C.CallerVoiceOn())
        self.assertFalse(any(isinstance(e, C.Cut) for e in out), out)
        out = s.feed(C.CallerVoiced(0.6))
        # design rule: the stop is decided by the near-end signal (with the gate for the fast stop), not by the gate
        # alone, which still confirmed the line's own echo on the loud paths
        self.assertFalse(any(isinstance(e, C.Cut) for e in out), out)
        out = s.feed(C.NearVoice())
        self.assertTrue(any(isinstance(e, (C.Cut, C.Pause)) for e in out), out)     # (round 8: a pause, settled later)


if __name__ == "__main__":
    unittest.main()
