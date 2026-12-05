"""Round 6, design rule: the transcription is streamed in place and quickly. Partial readings every 0.3 s from the caller's first
0.3 s of sound, on their own recogniser (the final readings never wait), in segments so earlier words stay put, never for my
own echo (the near-end signal decides, as for whose sound it was).
Run: python3 -m unittest discover -s tests -p 'test_round6_transcript.py'"""
import asyncio
import pathlib
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from voice_line import core as C  # noqa: E402
from test_hearing import bare_audio  # noqa: E402


class Turn:
    def __init__(self, secs):
        self.open, self.turn, self.speech_wins, self.silence = True, b"\0\0" * int(16000 * secs), int(secs / A.E.WIN_SECS), 0.0


def partials(posted):
    return [p["text"] for p in posted if isinstance(p, dict) and p.get("type") == "partial"]


class Streamed(unittest.IsolatedAsyncioTestCase):
    async def test_first_words_from_the_first_third_of_a_second_then_every_third(self):
        self.assertLessEqual(A.PARTIAL_EVERY_S, 0.3)
        audio, posted, _ = bare_audio()
        audio.by_gate = audio.candidate = None
        audio.det = Turn(0.35)
        with patch.object(A, "partial_reading", lambda pcm: "check"):
            audio._maybe_partial()
            await asyncio.sleep(0.02)
        self.assertEqual(partials(posted), ["check"])

    async def test_no_partials_for_my_echo(self):
        audio, posted, _ = bare_audio()
        audio.by_gate = {"confirmed": True, "cut": False}
        audio.candidate = {"origin": "gate"}
        audio.cand_at = time.monotonic()
        audio.near_fired_at = -1e9
        audio.det = Turn(1.0)
        with patch.object(A, "partial_reading", lambda pcm: "the overlap rule"):
            audio._maybe_partial()
            await asyncio.sleep(0.02)
        self.assertEqual(partials(posted), [])
        audio.near_fired_at = time.monotonic()
        with patch.object(A, "partial_reading", lambda pcm: "wait"):
            audio._maybe_partial()
            await asyncio.sleep(0.02)
        self.assertEqual(partials(posted), ["wait"])

    async def test_earlier_words_stay_put_in_a_long_turn(self):
        audio, posted, _ = bare_audio()
        audio.by_gate = audio.candidate = None
        audio.det = Turn(1.0)
        said = iter(["one two", "three four", "five", "five six"])
        with patch.object(A, "partial_reading", lambda pcm: next(said)):
            for secs in (0.0, A.PARTIAL_SEG_S, 0.4, 0.4):
                audio.det.turn += b"\0\0" * int(16000 * secs)
                audio._maybe_partial()
                await asyncio.sleep(0.02)
        shown = partials(posted)
        self.assertEqual(shown[-1], "one two three four five six", shown)
        self.assertTrue(all(s.startswith("one two") for s in shown), shown)


if __name__ == "__main__":
    unittest.main()
