"""Round 5 (design rule): ONE signal decides "the caller's voice is present" wherever a sentence may start or must stop: the
microphone AFTER the echo canceller (round 2: on my own echo the canceller removed a median 35.8 dB and its voice detector
read 0.0; on the caller's barge-ins it removed ~0 dB). Near-end voice pauses my voice at once; the sentence resumes only if the gate
then says the sound was not the caller's (or no turn of the caller's opens). No sentence starts until there has been no near-end voice for
NEAR_QUIET_S. The final reading has priority over partial readings.
Run: python3 -m unittest discover -s tests -p 'test_round5.py'
"""
import pathlib
import sys
import time
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from voice_line import core as C  # noqa: E402
from test_core import Sim  # noqa: E402
from test_round3 import replying  # noqa: E402

NOISE = {"reason": "acoustic gate released", "clarify": False}


class Near_end_voice_pauses_at_once(unittest.TestCase):
    """Round 8: near-end voice PAUSES my voice in place; if it proves to be nothing of the caller's the same sentence continues from
    where it stopped (Resume), never said again from its start and never re-queued behind something else."""

    def test_near_end_voice_over_mine_pauses_it(self):
        s = Sim()
        replying(s)
        out = s.feed(C.NearVoice())
        self.assertTrue(any(isinstance(e, C.Pause) for e in out), out)
        self.assertFalse(any(isinstance(e, C.Cut) for e in out), out)

    def test_if_it_was_not_callers_the_sentence_resumes_in_place(self):
        s = Sim()
        replying(s)
        s.feed(C.NearVoice())
        n = len(s.said)
        out = s.feed(C.HearingUncertain(NOISE), 0.3)
        self.assertTrue(any(isinstance(e, C.Resume) for e in out), out)
        self.assertEqual(s.said[n:], [], "nothing is said again from its start")

    def test_if_no_turn_of_callers_opens_the_sentence_resumes_in_place(self):
        s = Sim()
        replying(s)
        s.feed(C.NearVoice())
        out = s.feed(C.Tick(), C.NEAR_RESUME_S + 0.05)
        self.assertTrue(any(isinstance(e, C.Resume) for e in out), out)

    def test_callers_words_make_the_pause_a_cut(self):
        s = Sim()
        replying(s)
        s.feed(C.NearVoice())
        s.feed(C.CallerVoiceOn(), 0.1)
        out = s.feed(C.CallerTurnEnd("wait a moment", evidence={"lexical_uncertain": False}), 1.0)
        self.assertTrue(any(isinstance(e, C.Cut) for e in out), out)


def window(near):
    return A.SoundWindow(b"\0\0" * 512, b"\0\0" * 512, None, False, time.monotonic(), near)


class Near_end_signal(unittest.TestCase):
    def test_near_end_is_voice_the_canceller_did_not_remove(self):
        rng = np.random.default_rng(1)
        x = (rng.standard_normal(512) * 0.05).astype(np.float32)
        self.assertTrue(A.near_end(0.9, float(np.mean(x ** 2)), float(np.mean(x ** 2)) * 0.8))     # the caller's voice: ~1 dB removed
        self.assertFalse(A.near_end(0.9, float(np.mean(x ** 2)), float(np.mean(x ** 2)) * 1e-3))   # my echo: 30 dB removed
        self.assertFalse(A.near_end(0.1, float(np.mean(x ** 2)), float(np.mean(x ** 2))))          # no voice after the canceller


class Sentence_hold(unittest.TestCase):
    def test_no_sentence_starts_within_the_near_quiet(self):
        audio = object.__new__(A.Audio)
        audio.near_voice_at = time.monotonic()
        self.assertTrue(audio._hold_start())
        audio.near_voice_at = time.monotonic() - A.NEAR_QUIET_S - 0.05
        self.assertFalse(audio._hold_start())


class Final_reading_first(unittest.IsolatedAsyncioTestCase):
    """A partial reading in flight when the caller's turn ends holds the recogniser's lock (Moonshine reads one at a time), so the
    final reading waited up to 0.66 s (round 4). Partials are read only while the caller is actually voicing (not in a pause that
    may be the caller's turn's end: the end needs >= 0.5 s of silence, a partial takes <= 0.66 s), and never when switched off."""

    async def test_no_partial_reading_starts_in_a_pause(self):
        from test_hearing import bare_audio
        from test_round4 import OpenTurn
        from unittest.mock import patch
        import asyncio
        audio, posted, _ = bare_audio()
        audio.by_gate = None
        audio.det = OpenTurn(1.2)
        audio.det.silence = 0.4
        with patch.object(A, "partial_reading", lambda pcm: "words"):
            audio._maybe_partial()
            await asyncio.sleep(0.05)
        self.assertEqual([p for p in posted if isinstance(p, dict) and p.get("type") == "partial"], [])


class Never_start_on_stale_hearing(unittest.TestCase):
    """Round 7 page check, run 4 of 10 (a loaded PC): a sentence started 381 ms into the caller's voice: the line's hearing was
    behind the microphone, so it had not yet seen the caller's voice. No sentence starts while the last processed window is older
    than MIC_FRESH_S."""

    def test_a_start_waits_while_the_mic_is_unprocessed(self):
        audio = object.__new__(A.Audio)
        audio.near_voice_at = -1e9
        audio.last_window_at = time.monotonic() - 0.5
        self.assertTrue(audio._hold_start())
        audio.last_window_at = time.monotonic()
        self.assertFalse(audio._hold_start())


class Never_start_a_new_line_over_a_raw_voice(unittest.TestCase):
    """Round 8 page check: a fixed line started 233 ms into the caller's voice, right after another had played: the canceller
    was still suppressing at the end of my sentence, so the near-end signal had not fired. A NEW start (not the next
    sentence of a reply played back to back) also waits for the raw microphone's voice to have been quiet MIC_QUIET_S."""

    def audio(self):
        audio = object.__new__(A.Audio)
        audio.near_voice_at, audio.last_window_at = -1e9, time.monotonic()
        return audio

    def test_a_new_start_waits_for_a_raw_voice(self):
        audio = self.audio()
        audio.raw_voice_at, audio.last_played_at = time.monotonic(), time.monotonic() - 1.0
        self.assertTrue(audio._hold_start())

    def test_the_next_sentence_of_a_reply_does_not_wait_for_my_own_echo(self):
        audio = self.audio()
        audio.raw_voice_at, audio.last_played_at = time.monotonic(), time.monotonic() - 0.05
        self.assertFalse(audio._hold_start())


class Hold_is_checked_at_the_first_sound(unittest.IsolatedAsyncioTestCase):
    """Round 8 page check on d888584: 'Noted.' started 324-415 ms into the caller's voice: the hold was checked before synthesis,
    which takes ~0.3 s; the caller began meanwhile. The hold is checked again right before the first chunk goes out."""

    async def test_the_first_chunk_waits_while_caller_speaks(self):
        import asyncio
        audio = object.__new__(A.Audio)
        audio.near_voice_at, audio.last_window_at, audio.gen, audio.ended = time.monotonic(), time.monotonic(), 1, False
        task = asyncio.ensure_future(audio._clear_to_start(1))
        await asyncio.sleep(0.1)
        self.assertFalse(task.done())
        audio.near_voice_at = -1e9
        await asyncio.wait_for(task, 1.0)


if __name__ == "__main__":
    unittest.main()
