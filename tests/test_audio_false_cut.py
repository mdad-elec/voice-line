"""A cut that turns out to be no voice of the caller's (my own echo, a noise) resumes by itself and says nothing odd.

The call journal (11-25..28): of 35 cuts "the caller took the floor", 20 were followed by no admissible words (readings disagreeing during
my playback, one witness, lost frames). Now, when the hearing after a pause is noise (the gate's sound was not the caller's), my
voice continues in place, with no "I didn't catch that". A real interruption (the caller's words) cuts it, and the copy is told what
the caller did not hear.
Run: python3 -m unittest discover -s tests -p 'test_audio_*.py'
"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import core as C  # noqa: E402
from test_core import Sim, asked, talk  # noqa: E402

REPLY = "It failed because the disk was full. I cleared it. Then I reran it and it passed."
ECHO = {"reason": "acoustic gate never confirmed the caller", "clarify": False}


def cut_reply(s, sentences_played=1):
    asked(s, "the weather is mild today")
    s.hold_mouth = True
    talk(s, REPLY)
    for _ in range(sentences_played - 1):
        pid = s.in_mouth.pop(0)
        s.feed(C.PiecePlaying(pid))
        s.feed(C.PiecePlayed(pid))
    s.feed(C.PiecePlaying(s.in_mouth[-1]))
    s.feed(C.CallerVoiceOn())
    s.feed(C.NearVoice())                           # (round 6: the near-end signal stops my voice)
    s.in_mouth.clear()
    s.hold_mouth = False
    n = len(s.said)
    return n


class False_cut_resumes(unittest.TestCase):
    def test_a_cut_followed_by_no_voice_of_callers_resumes_from_the_cut_sentence(self):
        s = Sim()
        n = cut_reply(s, sentences_played=2)
        out = s.feed(C.HearingUncertain(ECHO))     # it was not the caller's voice
        s.feed(C.Tick())
        after = s.said[n:]
        # round 8: the paused sentence continues in place (Resume); nothing is said again from its start
        self.assertTrue(any(isinstance(e, C.Resume) for e in out), out)
        self.assertEqual(after, [], after)
        self.assertNotIn(C.LINES["didnt_catch"], s.said)

    def test_a_cut_fixed_line_is_said_again_after_a_false_cut(self):
        s = Sim()
        s.feed(C.Presence(False))
        s.hold_mouth = True
        s.caller("the weather is mild today")         # the working session is away: its fixed line goes into the mouth
        s.feed(C.PiecePlaying(s.in_mouth[-1]))
        s.feed(C.CallerVoiceOn())
        s.feed(C.NearVoice())
        s.in_mouth.clear()
        s.hold_mouth = False
        n = len(s.said)
        out = s.feed(C.HearingUncertain(ECHO))
        self.assertTrue(any(isinstance(e, C.Resume) for e in out), out)     # (round 8: the fixed line continues in place)
        self.assertEqual(s.said[n:], [], s.said)

    def test_a_real_interruption_cuts_and_the_copy_is_told_what_caller_did_not_hear(self):
        s = Sim()
        n = cut_reply(s)
        out = s.feed(C.CallerTurnEnd("a moment please", evidence={"lexical_uncertain": False}))
        s.feed(C.Tick())
        self.assertNotIn("I cleared it.", s.said[n:])
        self.assertTrue(any(isinstance(e, C.TalkerCut) for e in out), out)


class Short_words_over_my_voice_stop_it(unittest.TestCase):
    """The bench (barge, an earlier build's settings): "Stop." said over a reply missed the cut in 3 of 6 cases: its voiced time is under
    YIELD_SECS, so the floor never passed to the caller; the word went in, but my voice talked on over it."""

    def test_callers_admitted_words_over_my_voice_stop_it(self):
        s = Sim()
        asked(s, "the weather is mild today")
        s.hold_mouth = True
        talk(s, REPLY)
        s.feed(C.PiecePlaying(s.in_mouth[-1]))
        out = s.feed(C.CallerVoiceOn())
        out += s.feed(C.CallerTurnEnd("the logs are long", evidence={"lexical_uncertain": False}))
        self.assertTrue(any(isinstance(e, C.Cut) for e in out), out)


if __name__ == "__main__":
    unittest.main()
