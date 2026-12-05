"""A long passage is split at a short pause once the recording passes its soft length; the split part goes to the core as
`more` so the parts stay one group. When the caller stops right there, no later part comes: the caller's turn must still end, within the
silence wait plus the recognisers' time, and not wait for the caller's next word. When the caller goes on, the part stays `more`."""
import asyncio
import pathlib
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from voice_line.hearing import Reading  # noqa: E402
from test_audio_endpoint import ScriptedTurn, ScriptedVad, audio_with, speak  # noqa: E402


class Acoustic:
    rejection = None
    detector_speech_secs = 22.0
    caller_windows = 0


async def read_split(pattern_after):
    """22 s of voice, a 0.3 s pause (the split), then `pattern_after`; the split part is read by the real reader."""
    vad = ScriptedVad()
    audio = audio_with(vad)
    audio.reader_busy, audio.log = False, lambda *_: None
    emitted = []
    audio._emit_hearing = lambda acoustic, readings=(), more=False, t_end=None, **k: emitted.append(more)
    with patch.object(A, "SMART", ScriptedTurn(complete=False, prob=0.2)):
        ends = await speak(audio, vad, [(True, 22.0), (False, 0.3)])
        assert ends and ends[0][1].startswith("the turn reached"), ends
        _, _, t_end, more = audio.readings.get_nowait()
        assert more
        await speak(audio, vad, pattern_after)
    # (the recognisers took their time: the reading comes back well after the silence wait)
    audio.readings.put_nowait((b"\0\0" * 16000, Acoustic(), time.monotonic() - 3.0, more))
    read = lambda *_: Reading("stand-in", "some words of the caller's", -0.2)       # noqa: E731
    with patch.object(A, "second_candidate", read), patch.object(A, "first_candidate", read):
        task = asyncio.ensure_future(audio._reader())
        for _ in range(200):
            if emitted:
                break
            await asyncio.sleep(0.01)
        task.cancel()
    return emitted


class Split_turn(unittest.IsolatedAsyncioTestCase):
    async def test_caller_stops_at_the_split_and_callers_turn_ends(self):
        self.assertEqual(await read_split([(False, 3.0)]), [False])

    async def test_caller_goes_on_after_the_split_and_the_part_stays_more(self):
        self.assertEqual(await read_split([(True, 2.0)]), [True])


if __name__ == "__main__":
    unittest.main()
