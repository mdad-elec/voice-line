"""(2026-12-05) Nothing the caller hears changes but timing: a reply held only by the caller's quiet time is made ahead (Prepare) and starts
when that time is up (held_until), not at the next poll of the session.
Run: python3 -m unittest tests.test_parity"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import core as C  # noqa: E402
from test_core import Sim  # noqa: E402


def long_turn_reply(s):
    """The caller's long turn is read; the copy's first sentence arrives 0.4 s after the caller's last voice (inside the long quiet)."""
    s.core.long_turn = True
    s.hold_mouth = True
    out = []
    out += s.feed(C.CallerVoiceOn(), 0.5)
    out += s.feed(C.CallerTurnEnd("the small boat waited", evidence={"lexical_uncertain": False, "voice_ended_ago": 0.0},
                               secs=6.0), 0.2)
    out += s.feed(C.TalkerSays("A small boat drifted past the bridge.", 1), 0.4)
    return out


class Held_reply(unittest.TestCase):
    def test_a_reply_held_by_the_long_quiet_is_prepared_once_and_said_when_the_quiet_is_up(self):
        s = Sim(quiet=C.QUIET_AFTER_CALLER_S)
        out = long_turn_reply(s)
        self.assertTrue(s.core.long_turn)
        preps = [e for e in out if isinstance(e, C.Prepare)]
        self.assertEqual(len(preps), 1, out)
        self.assertFalse(any(isinstance(e, C.Say) for e in out), "nothing sounds before the caller's quiet time is up")
        due = s.core.held_until()
        self.assertAlmostEqual(due, s.core.caller_last + C.LONG_TURN_QUIET_S, places=6)
        out = s.feed(C.Tick(), 0.3)                       # still inside the quiet: no second Prepare, no Say
        self.assertEqual([e for e in out if isinstance(e, (C.Prepare, C.Say))], [])
        s.at = due - 0.001
        self.assertFalse(any(isinstance(e, C.Say) for e in s.feed(C.Tick())))
        says = [e for e in s.feed(C.Tick(), 0.002) if isinstance(e, C.Say)]
        self.assertEqual([e.pid for e in says], [preps[0].pid])
        self.assertIsNone(s.core.held_until())

    def test_a_reply_not_held_is_said_at_once_with_no_prepare(self):
        s = Sim(quiet=C.QUIET_AFTER_CALLER_S)
        s.hold_mouth = True
        s.feed(C.CallerVoiceOn(), 0.5)
        s.feed(C.CallerTurnEnd("stop", evidence={"lexical_uncertain": False, "voice_ended_ago": 0.0}, secs=1.0), 0.2)
        out = s.feed(C.TalkerSays("Stopped.", 1), 1.0)
        self.assertTrue(any(isinstance(e, C.Say) for e in out), out)
        self.assertFalse(any(isinstance(e, C.Prepare) for e in out))


if __name__ == "__main__":
    unittest.main()
