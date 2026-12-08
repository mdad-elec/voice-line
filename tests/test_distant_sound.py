"""A distant sound is not the caller (8 Dec): the line opened turns, showed words and answered on a voice across the room, a
television, people nearby. The voice detector hears speech in them all; their loudness at the phone does not match the caller's
own close voice. Call c18ef57712bc355e0 (5 s mic peaks): the caller's turns -0.3 to -8 dBFS, the distant ones -15 to -27.
Run: python3 -m unittest discover -s tests -p 'test_distant_sound.py'
"""
import collections
import pathlib
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from voice_line.hearing import AcousticEvidence, Reading  # noqa: E402
from test_hearing import bare_audio  # noqa: E402


def clean(level_db):
    return AcousticEvidence("clean_vad", False, 1, 40, 30, 0, 0, 1.0, 1.3, "smart turn: complete", clean_caller_secs=1.0,
                            voiced_rms_db=level_db, snr_db=20.0, vad_max=0.95)


def over_my_voice(level_db):
    return AcousticEvidence("gate", True, 1, 40, 20, 40, 0, 1.0, 1.3, "smart turn: complete", clean_caller_secs=0.0,
                            voiced_rms_db=level_db, snr_db=20.0, vad_max=0.95)


def readings(text):
    return (Reading("parakeet tdt int8", text, -0.1), Reading("moonshine base", text, -0.1, "ok"))


class TheCallersLevel(unittest.TestCase):
    def test_unknown_until_three_turns_then_the_median(self):
        lv = A.CallerLevel(margin_db=12.0)
        lv.add(-20.0)
        lv.add(-22.0)
        self.assertIsNone(lv.ref())
        self.assertFalse(lv.too_far(-60.0))          # (not known yet: nothing is held back)
        lv.add(-60.0)                                 # (one odd turn does not move the median far)
        self.assertEqual(lv.ref(), -22.0)
        self.assertTrue(lv.too_far(-34.5))
        self.assertFalse(lv.too_far(-33.0))

    def test_zero_margin_turns_it_off_and_none_is_never_far(self):
        lv = A.CallerLevel(margin_db=0.0)
        for db in (-20.0, -20.0, -20.0):
            lv.add(db)
        self.assertFalse(lv.too_far(-80.0))
        lv.margin_db = 12.0
        self.assertFalse(lv.too_far(None))
        lv.add(None)
        lv.add(float("nan"))
        self.assertEqual(len(lv.levels), 3)

    def test_voiced_level_uses_the_voiced_windows(self):
        quiet, loud = 10 ** (-50 / 10), 10 ** (-20 / 10)
        self.assertAlmostEqual(A.voiced_level_db([(1, quiet, 0.1), (2, loud, 0.9), (3, loud, 0.9)], vad_on=0.5), -20.0, places=1)
        self.assertAlmostEqual(A.voiced_level_db([(1, quiet, 0.1)], vad_on=0.5), -50.0, places=1)
        self.assertIsNone(A.voiced_level_db([]))


class TurnsAgainstIt(unittest.TestCase):
    def setUp(self):
        self.level = A.CallerLevel(margin_db=12.0)
        self.p = patch.object(A, "CALLER_LEVEL", self.level)
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def hear(self, acoustic, text="check the backups on box three"):
        audio, _, emitted = bare_audio()
        audio.det = type("D", (), {"open": False})()
        audio._emit_hearing(acoustic, readings(text))
        return emitted

    def test_the_callers_turns_teach_the_level_then_a_distant_voice_is_not_taken(self):
        for db in (-24.0, -22.0, -26.0):
            self.assertEqual([type(e).__name__ for e in self.hear(clean(db))], ["CallerTurnEnd"])
        self.assertEqual(self.level.ref(), -24.0)
        far = self.hear(clean(-40.0), "I just want to get a drink, I'm waiting for someone")
        self.assertEqual([type(e).__name__ for e in far], ["HearingUncertain"])
        self.assertIs(far[0].evidence["clarify"], False)            # (no "I didn't catch that" for a sound across the room)
        self.assertIn("distant sound", far[0].evidence["reason"])
        self.assertEqual(len(self.level.levels), 3)                 # (a distant sound never teaches the level)

    def test_a_quieter_turn_within_the_margin_is_still_the_callers(self):
        for db in (-24.0, -24.0, -24.0):
            self.hear(clean(db))
        self.assertEqual([type(e).__name__ for e in self.hear(clean(-33.0))], ["CallerTurnEnd"])

    def test_nothing_is_held_back_before_the_level_is_known(self):
        self.assertEqual([type(e).__name__ for e in self.hear(clean(-50.0))], ["CallerTurnEnd"])

    def test_over_my_voice_neither_teaches_nor_is_judged_by_the_level(self):
        for db in (-24.0, -24.0, -24.0):
            self.hear(clean(db))
        audio, _, emitted = bare_audio()
        audio.det = type("D", (), {"open": False})()
        audio.said_log = [(time.monotonic() - 2.0, "The failures are in the overlap rule.")]
        audio._emit_hearing(over_my_voice(-5.0), readings("stop and check the backups"))
        self.assertEqual(len(self.level.levels), 3)


class NotOnThePage(unittest.TestCase):
    def test_a_distant_open_turn_shows_no_words(self):
        level = A.CallerLevel(margin_db=12.0)
        for db in (-20.0, -20.0, -20.0):
            level.add(db)
        audio, _, _ = bare_audio()
        audio.by_gate = None
        hist = collections.deque([(n, 10 ** (-45 / 10), 0.9) for n in range(40)])
        audio.hearing = type("H", (), {"acoustic_history": hist})()
        with patch.object(A, "CALLER_LEVEL", level):
            self.assertTrue(audio._open_turn_far(len(hist) * A.E.WIN * 2))
            hist.extend((n, 10 ** (-21 / 10), 0.9) for n in range(40, 80))
            self.assertFalse(audio._open_turn_far(40 * A.E.WIN * 2))


if __name__ == "__main__":
    unittest.main()
