"""L audio, the second net: words that are my own sentence coming back are noise, not the caller's (R1).

The bench (tools/audio/line_bench.py echo, nobody speaking) admitted 15 words of the line's own speech as the caller's with an earlier
build's settings. Whatever the sound gate lets through, a reading made while my voice was playing (or its tail) whose words are a
run of what I said in the last seconds is my echo, however short.
Run: python3 -m unittest discover -s tests -p 'test_audio_*.py'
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
    # caller-attributed windows exist, all inside my playback (no clean caller sound)
    return AcousticEvidence("gate", True, 1, 40, 20, 40, 0, 1.0, 1.3, "smart turn: complete", clean_caller_secs=0.0)


def readings(text):
    return (Reading("parakeet tdt int8", text, -0.1), Reading("moonshine base", text, -0.1, "ok"))


class OwnWordsAreNoise(unittest.TestCase):
    def hear(self, said, heard, acoustic=None):
        audio, _, emitted = bare_audio()
        audio.det = type("D", (), {"open": False})()
        audio.said_log = [(time.monotonic() - 2.0, said)]
        audio._emit_hearing(acoustic or over_playback(), readings(heard))
        return [type(e).__name__ for e in emitted]

    def test_my_sentence_read_back_over_my_voice_is_noise(self):
        self.assertEqual(self.hear("The failures are in the overlap rule, where two readings disagree.",
                                   "where two readings disagree"), ["HearingUncertain"])

    def test_my_words_across_two_sentences_are_noise(self):
        # round 2 bench: two of my sentences in one reading went in as the caller's
        audio, _, emitted = bare_audio()
        audio.det = type("D", (), {"open": False})()
        now = time.monotonic()
        audio.said_log = [(now - 4.0, "I'm editing the sound gate now."), (now - 2.5, "The change keeps the reference on one clock.")]
        audio._emit_hearing(over_playback(), readings("editing the sound gate now. The change"))
        self.assertEqual([type(e).__name__ for e in emitted], ["HearingUncertain"])

    def test_callers_own_words_over_my_voice_still_go_in(self):
        self.assertEqual(self.hear("The failures are in the overlap rule.", "stop and check the backups"), ["CallerTurnEnd"])

    def test_two_words_i_was_saying_are_my_own(self):
        self.assertEqual(self.hear("I can go on with that later.", "go on"), ["HearingUncertain"])

    def test_my_words_said_by_caller_in_the_clear_are_callers(self):
        clean = AcousticEvidence("clean_vad", False, 1, 40, 30, 0, 0, 1.0, 1.3, "smart turn: complete", clean_caller_secs=1.0)
        self.assertEqual(self.hear("Three tests failed in the hearing module.", "three tests failed", clean), ["CallerTurnEnd"])


class NoProvisionalDuck(unittest.TestCase):
    """An earlier build made the WebRTC leg lower the voice -15 dB at every provisional sound. Its calls: 61
    ducks, 35 ending in a cut, in 48.5 min of my voice; the bench with nobody speaking: 20 ducks in 3.8 min, each an
    audible dip in my voice. The voice now stays level until the floor passes to the caller (a cut)."""

    def test_a_provisional_sound_does_not_lower_my_voice(self):
        audio, posted, _ = bare_audio()
        audio.duck(True)
        audio.duck(False)
        self.assertEqual(posted, [])


class NoReplyToMyOwnEcho(unittest.TestCase):
    """Round 2: a confirmed sound over my voice (or its tail) whose readings are empty, or my own words, gets no "I didn't
    catch that" (clarify False: the core logs noise and resumes a cut). The bench with nobody speaking: 21 hearings were
    not admitted, and the core answered most of them with "I didn't catch that"."""

    def outcome(self, rs, acoustic=None, said="The failures are in the overlap rule, where two readings disagree."):
        audio, _, emitted = bare_audio()
        audio.det = type("D", (), {"open": False})()
        audio.said_log = [(time.monotonic() - 2.0, said)]
        audio._emit_hearing(acoustic or over_playback(), rs)
        (e,) = emitted
        return type(e).__name__, (getattr(e, "evidence", None) or {}).get("clarify")

    def test_no_words_over_my_voice_is_silent(self):
        self.assertEqual(self.outcome((Reading("parakeet tdt int8", ""), Reading("moonshine base", "")))[1], False)

    def test_disagreeing_readings_of_my_own_words_are_silent(self):
        rs = (Reading("parakeet tdt int8", "two readings disagree", -0.2), Reading("moonshine base", "two ratings this agree", -0.9, "ok"))
        self.assertEqual(self.outcome(rs)[1], False)

    def test_one_witness_of_my_own_words_is_silent(self):
        rs = (Reading("parakeet tdt int8", "in the overlap rule", -0.2), Reading("moonshine base", "", verdict="nothing"))
        self.assertEqual(self.outcome(rs)[1], False)

    def test_callers_words_that_disagree_over_my_voice_are_still_said_back(self):
        rs = (Reading("parakeet tdt int8", "check the backups now", -0.2), Reading("moonshine base", "check the back ups", -0.5, "ok"))
        self.assertEqual(self.outcome(rs), ("HearingUncertain", True))

    def test_no_words_in_the_clear_is_still_didnt_catch(self):
        clean = AcousticEvidence("clean_vad", False, 1, 40, 30, 0, 0, 1.0, 1.3, "smart turn: complete", clean_caller_secs=1.0)
        self.assertEqual(self.outcome((Reading("parakeet tdt int8", ""), Reading("moonshine base", "")), clean), ("HearingUncertain", True))


if __name__ == "__main__":
    unittest.main()
