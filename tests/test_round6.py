"""Round 6 (design rules).
1. The stop, in two speeds: pause at once (NEAR_WINS) only when the near-end signal AND the gate's waveform/canceller test
   agree it is not my own sound; on the near-end signal alone, pause only after NEAR_SLOW_WINS.
2. Whose sound: a sound that began over my voice (or its tail) is the caller's only if the near-end signal fired during it. If it
   did not, it is my echo whatever the readings say: silence. If it did, it is the caller's: typed at once (unsure + the second
   reading when they differ); "I didn't catch that" only for the caller's sound with no words.
Run: python3 -m unittest discover -s tests -p 'test_round6.py'
"""
import pathlib
import sys
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from voice_line.hearing import AcousticEvidence, Reading  # noqa: E402
from test_hearing import bare_audio  # noqa: E402


def over_playback():
    return AcousticEvidence("gate", True, 1, 40, 20, 40, 0, 1.0, 1.3, "smart turn: complete", clean_caller_secs=0.0)


def heard(rs, near):
    audio, _, emitted = bare_audio()
    audio.det = type("D", (), {"open": False})()
    audio.said_log = [(time.monotonic() - 2.0, "Three tests failed in the hearing module, and the rest passed.")]
    audio._emit_hearing(over_playback(), rs, near=near)
    (e,) = emitted
    return e


GARBLED = (Reading("parakeet tdt int8", "the failures are the overlap", -0.4), Reading("moonshine base", "the failure is the over lap", -0.9, "ok"))


class Whose_sound(unittest.TestCase):
    def test_garbled_echo_with_no_near_end_voice_is_silence(self):
        # round 5's traced reply: readings disagreeing during my playback, not my exact words: "I didn't catch that." was said
        e = heard(GARBLED, near=False)
        self.assertEqual(type(e).__name__, "HearingUncertain")
        self.assertIs(e.evidence.get("clarify"), False)

    def test_with_near_end_voice_disagreeing_readings_are_callers_typed_unsure(self):
        e = heard(GARBLED, near=True)
        self.assertEqual(type(e).__name__, "CallerTurnEnd")
        self.assertEqual(e.text, "the failures are the overlap")
        self.assertEqual(e.other, "the failure is the over lap")
        self.assertIs(e.evidence.get("lexical_uncertain"), True)

    def test_callers_sound_with_no_words_is_didnt_catch(self):
        e = heard((Reading("parakeet tdt int8", ""), Reading("moonshine base", "")), near=True)
        self.assertEqual(type(e).__name__, "HearingUncertain")
        self.assertIs(e.evidence.get("clarify"), True)


class The_gate_alone_never_stops(unittest.TestCase):
    def test_confirmed_gate_voice_without_near_end_does_not_cut(self):
        from test_core import Sim
        from test_round3 import replying
        from voice_line import core as C
        s = Sim()
        replying(s)
        s.feed(C.CallerVoiceOn())
        out = s.feed(C.CallerVoiced(0.6))
        self.assertFalse(any(isinstance(e, C.Cut) for e in out), out)


class Two_speed_stop(unittest.TestCase):
    def run_windows(self, near, is_caller, n):
        audio = object.__new__(A.Audio)
        audio.near_run = audio.near_caller_run = 0
        audio.near_paused, audio.near_voice_at, audio.near_fired_at = False, -1e9, -1e9
        return [audio._near_window(near, is_caller, i * 0.032) for i in range(n)]

    def test_agreeing_signals_pause_fast(self):
        out = self.run_windows(True, True, A.NEAR_WINS)
        self.assertEqual(out.index(True), A.NEAR_WINS - 1)

    def test_canceller_alone_pauses_only_after_the_long_run(self):
        out = self.run_windows(True, False, A.NEAR_SLOW_WINS + 2)
        self.assertEqual(out.index(True), A.NEAR_SLOW_WINS - 1)
        self.assertEqual(sum(out), 1)


if __name__ == "__main__":
    unittest.main()
