"""L audio: the end of the caller's turn is not a mid-thought pause (design rule: a long answer with thinking pauses
must not be cut into pieces).

Evidence (the call journal 11-25..11-28, timing fields only): 328 of 378 turns were ended by Smart Turn after a 0.35 s pause;
in 34% of those the caller spoke again within 1.5 s (17-64% by length and probability); 10 turns were chopped at 28 s mid-speech.
LiveKit's eot-bench gives Smart Turn v3.2 a 46.8% false cut-off at a 300 ms pause (22.9% at 600 ms).

No models: a scripted VAD and a scripted Smart Turn drive the real TurnDetector and the real pause handling of audio.
Run: python3 -m unittest discover -s tests -p 'test_audio_*.py'
"""
import asyncio
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402

WIN = A.E.WIN_SECS


class ScriptedVad:
    def __init__(self):
        self.conf = 0.0

    def voice_confidence(self, _):
        return self.conf


class ScriptedTurn:
    """Smart Turn's answer, whatever the audio: (complete, probability)."""

    def __init__(self, complete=True, prob=0.92):
        self.answer = (complete, prob)
        self.asked = 0

    def complete(self, _pcm):
        self.asked += 1
        return self.answer


class Gate:
    n = 0
    log = ()

    def done(self):
        pass


class Evidence:
    rejection = None


def audio_with(vad):
    audio = object.__new__(A.Audio)
    audio.det = A.E.TurnDetector(vad=vad)
    audio.by_gate = audio.candidate = None
    audio.readings = asyncio.Queue()
    audio.hearing = type("H", (), {"gate": Gate()})()
    audio.rx = type("RX", (), {"lost": 0, "restarts": [], "hole_ms": 0.0})()
    audio.post = audio.emit = audio.log = lambda *_: None
    audio.ends, audio.window = [], 0
    audio.near_fired_at, audio.turn_near = -1e9, __import__("collections").deque(); audio.near_both_at = -1e9

    def evidence(_pcm, speech_secs, why):
        audio.ends.append((audio.window, why, speech_secs))
        return Evidence()
    audio._acoustic_evidence = evidence
    return audio


async def speak(audio, vad, pattern):
    """pattern: [(voiced, seconds)]. Returns [(window index of the end, why, voiced seconds)] of every ended turn."""
    i = 0
    for voiced, secs in pattern:
        for _ in range(int(round(secs / WIN))):
            vad.conf = 0.9 if voiced else 0.02
            i += 1
            audio.window = i
            for ev in audio.det.feed(b"\0\0" * 512, i * WIN):
                await audio._vad(ev)
    return audio.ends


class Endpoint(unittest.IsolatedAsyncioTestCase):
    async def run_pattern(self, pattern, turn=None):
        vad = ScriptedVad()
        audio = audio_with(vad)
        with patch.object(A, "SMART", turn or ScriptedTurn()):
            return await speak(audio, vad, pattern)

    async def test_mid_thought_pause_does_not_end_the_turn(self):
        # 3 s of speech, a 0.5 s breath, 2 s more, then the caller stops. Smart Turn calls every pause complete (p 0.92).
        ends = await self.run_pattern([(True, 3.0), (False, 0.5), (True, 2.0), (False, 3.0)])
        self.assertEqual(len(ends), 1, ends)
        self.assertGreater(ends[0][2], 4.5)

    async def test_a_pause_of_the_silence_wait_ends_a_long_turn(self):
        # Design rule: 0.6 s of silence ends the caller's turn whatever the turn-end model says, also after a long stretch:
        # 6 s of speech, a 1.6 s pause to think, then more; Smart Turn unsure (incomplete) at the pause. The pause ends the
        # first turn 0.6 s in (the caller can speak over me at any time), the words after it are a turn of their own.
        ends = await self.run_pattern([(True, 6.0), (False, 1.6), (True, 2.0), (False, 3.0)],
                                      ScriptedTurn(complete=False, prob=0.3))
        self.assertEqual(len(ends), 2, ends)
        silence = (ends[0][0] - int(round(6.0 / WIN))) * WIN
        self.assertAlmostEqual(silence, A.E.LONG_MAX_PAUSE_SECS, delta=WIN, msg=ends)
        self.assertTrue(ends[0][1].endswith("s of silence"), ends)

    async def test_the_silence_wait_is_six_tenths_for_short_and_long_turns(self):
        self.assertEqual((A.E.MAX_PAUSE_SECS, A.E.LONG_MAX_PAUSE_SECS), (0.6, 0.6))
        for voiced in (1.2, 6.0, 15.0):
            ends = await self.run_pattern([(True, voiced), (False, 2.0)], ScriptedTurn(complete=False, prob=0.3))
            self.assertEqual(len(ends), 1, (voiced, ends))
            silence = (ends[0][0] - int(round(voiced / WIN))) * WIN
            self.assertLessEqual(silence, 0.6 + WIN, (voiced, ends))
            self.assertGreaterEqual(silence, 0.6 - 1e-6, (voiced, ends))

    async def test_the_turn_end_model_still_ends_a_sure_turn_at_its_first_ask(self):
        # the model that listens alongside is unchanged: sure at its first ask (0.5 s), the turn ends there
        ends = await self.run_pattern([(True, 6.0), (False, 2.0)], ScriptedTurn(complete=True, prob=0.97))
        self.assertEqual(len(ends), 1, ends)
        self.assertTrue(ends[0][1].startswith("smart turn"), ends)
        self.assertLessEqual((ends[0][0] - int(round(6.0 / WIN))) * WIN, A.E.PAUSE_SECS + WIN, ends)

    async def test_short_command_still_ends_promptly(self):
        # "Stop." 0.5 s, then silence; Smart Turn sure: the turn ends within 0.7 s of silence.
        ends = await self.run_pattern([(True, 0.5), (False, 2.0)], ScriptedTurn(complete=True, prob=0.97))
        self.assertEqual(len(ends), 1, ends)
        silence_windows = ends[0][0] - int(round(0.5 / WIN))
        self.assertLessEqual(silence_windows * WIN, 0.7 + 1e-6, ends)

    async def test_a_finished_long_turn_ends_within_its_hold(self):
        ends = await self.run_pattern([(True, 6.0), (False, 3.0)], ScriptedTurn(complete=True, prob=0.9))
        self.assertEqual(len(ends), 1, ends)
        self.assertLessEqual((ends[0][0] - int(round(6.0 / WIN))) * WIN, 0.6 + WIN, ends)

    async def test_the_longest_turn_is_split_at_a_pause_not_mid_word(self):
        # 22 s of speech, a 0.3 s gap, 8 s more: the split falls in the gap (the recording is cut where the caller paused),
        # not at 28 s in the middle of the caller's words.
        ends = await self.run_pattern([(True, 22.0), (False, 0.3), (True, 8.0), (False, 3.0)],
                                      ScriptedTurn(complete=False, prob=0.2))
        first_end_s = ends[0][0] * WIN
        self.assertTrue(ends[0][1].startswith("the turn reached"), ends)
        self.assertLess(first_end_s, 22.6, ends)
        self.assertGreater(first_end_s, 20.0, ends)


if __name__ == "__main__":
    unittest.main()
