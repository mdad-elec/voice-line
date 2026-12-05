"""Measure only: during a call, one log line every few seconds on what the microphone delivered (frames, peak level, lost
frames, holes, capture restarts), so a microphone lost on the phone's side shows as no frames or as silence."""
import asyncio
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from test_hearing import bare_audio  # noqa: E402


def audio():
    a, _, _ = bare_audio()
    a.rx = type("RX", (), {"lost": 0, "restarts": [], "hole_ms": 0.0})()
    return a


class Mic_line(unittest.TestCase):
    def test_no_frames_reads_as_silence(self):
        a = audio()
        self.assertEqual(a.mic_line(), "mic: 0 frames in the last 5 s, peak silence, lost 0, holes 0 ms, restarts 0")

    def test_frames_peak_and_losses_since_the_last_line(self):
        a = audio()
        a.frames, a.mic_peak = 250, 16384
        a.rx.lost, a.rx.hole_ms = 3, 40.0
        a.rx.restarts.append((0, 1, 2, 3))
        self.assertEqual(a.mic_line(), "mic: 250 frames in the last 5 s, peak -6.0 dBFS, lost 3, holes 40 ms, restarts 1")
        a.frames += 10
        self.assertEqual(a.mic_line(), "mic: 10 frames in the last 5 s, peak silence, lost 0, holes 0 ms, restarts 0")


class Mic_lines_task(unittest.IsolatedAsyncioTestCase):
    async def test_a_line_comes_while_the_call_is_open_and_stops_at_its_end(self):
        a = audio()
        lines = []
        a.log = lines.append
        A.MIC_LINE_S, keep = 0.01, A.MIC_LINE_S
        try:
            t = asyncio.ensure_future(a._mic_lines())
            await asyncio.sleep(0.05)
            a.ended = True
            await asyncio.sleep(0.03)
            self.assertTrue(t.done())
        finally:
            A.MIC_LINE_S = keep
        self.assertTrue(lines and all(x.startswith("mic: ") for x in lines))


if __name__ == "__main__":
    unittest.main()
