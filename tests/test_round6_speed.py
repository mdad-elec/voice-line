"""Round 6, design rule: the voice path must be fast.
- a confident Smart Turn 'complete' (p >= FAST_PROB) ends a turn of any length at the first ask (0.5 s);
- the quiet before my acknowledgement is 0.3 s of no voice of the caller's after the caller's last voice, not 1.5 s;
- words the caller adds within CONTINUE_S of a post go in as a continuation of it ("· continued"), never dropped or merged silently.
Run: python3 -m unittest discover -s tests -p 'test_round6_speed.py'"""
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import core as C  # noqa: E402
from test_audio_endpoint import Endpoint, ScriptedTurn  # noqa: E402
from test_core import Sim  # noqa: E402


class Fast_end(Endpoint):
    async def test_a_confident_complete_ends_a_long_turn_at_half_a_second(self):
        ends = await self.run_pattern([(True, 6.0), (False, 2.0)], ScriptedTurn(complete=True, prob=0.97))
        self.assertEqual(len(ends), 1, ends)
        self.assertLessEqual((ends[0][0] - int(round(6.0 / 0.032))) * 0.032, 0.55, ends)


del Endpoint


class Quick_ack(unittest.TestCase):
    def test_quiet_before_my_voice_is_a_third_of_a_second(self):
        self.assertLessEqual(C.QUIET_AFTER_CALLER_S, 0.3)


class Continued(unittest.TestCase):
    def test_words_added_soon_after_a_post_go_in_as_its_continuation(self):
        s = Sim()
        s.caller("check the backups on box three")
        s.caller("and the ones on box four", dt=0.5)
        self.assertEqual(len(s.posts), 2)
        self.assertIn("· continued", s.posts[1][1].splitlines()[0])

    def test_a_later_utterance_is_a_new_message(self):
        s = Sim()
        s.caller("check the backups on box three")
        s.caller("now look at the logs", dt=C.CONTINUE_S + 1.0)
        self.assertNotIn("continued", s.posts[1][1].splitlines()[0])


class No_ack_in_callers_pause(unittest.TestCase):
    """Conversation check (round 6, runs 1-2): after a long answer ended at a 0.5 s pause, my first sentence started 0.9 s
    after the caller's last voice, in the caller's thinking pause, and the caller spoke on over it. After a long turn the quiet before my voice is
    LONG_TURN_QUIET_S; after a short one, QUIET_AFTER_HIM_S."""

    def test_after_a_long_turn_nothing_starts_in_callers_pause(self):
        s = Sim(quiet=C.QUIET_AFTER_CALLER_S)
        s.hold_mouth = True
        s.feed(C.CallerVoiceOn())
        s.feed(C.CallerTurnEnd("a long answer " * 8, secs=9.0, evidence={"lexical_uncertain": False, "voice_ended_ago": 0.6}), 9.6)
        out = s.feed(C.TalkerSays("It is a calm day.", 1), 0.3)
        self.assertFalse(any(isinstance(e, C.Say) for e in out), out)
        out = s.feed(C.Tick(), C.LONG_TURN_QUIET_S)
        self.assertTrue(any(isinstance(e, C.Say) for e in out), out)


if __name__ == "__main__":
    unittest.main()
