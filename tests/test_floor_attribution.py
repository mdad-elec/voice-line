"""Synthetic gate/VAD evidence only; no original PCM, devices or models.

The false-cut fixture matches the aggregate counts from call event 1165,
not its unretained waveform or exact sequence of individual windows.
"""
import collections
import pathlib
import sys
import time
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A
from voice_line import core as C
from voice_line.hearing import Reading
from test_hearing import bare_audio


class VAD:
    def voice_confidence(self, pcm):
        return 1.0 if pcm[0] else 0.0


class Gate:
    def __init__(self):
        self.n, self.log = 0, collections.deque(maxlen=2000)

    def done(self):
        pass

    def ears_clean(self):
        return False


class Fixture:
    def __init__(self):
        self.audio, _, _ = bare_audio()
        self.audio.det = A.E.TurnDetector(vad=VAD())
        self.audio.det.vad_on_voice = 1.01
        self.audio.det.pause_secs = self.audio.det.max_pause_secs = 10
        self.audio.by_gate = self.audio.candidate = None
        self.gate = Gate()
        self.audio.rx = type("RX", (), {"lost": 0, "restarts": [], "hole_ms": 0.0,
                                        "feed": lambda *_: bytes(1024)})()
        self.audio.hearing = type("Hearing", (), {
            "gate": self.gate,
            "reference_history": collections.deque(maxlen=2000),
            "process": lambda *_: (bytes(1024), np.zeros(512)),
            "windows": lambda *_: iter([self.window]),
        })()
        self.core, self.effects, self.voiced = C.Core(quiet_s=0.0), [], []
        self.step(C.CallStart("synthetic"))       # (a sentence of mine in the air: the line's own fixed line)
        pid = next(e.pid for e in self.step(C.HearingUncertain({"clarify": True})) if isinstance(e, C.Say))
        self.step(C.PiecePlaying(pid))
        self.audio.q = [{"pid": pid}]
        self.audio.emit = self.emit

    def step(self, event):
        effects = self.core.step(event, time.monotonic())
        self.effects.extend(effects)
        return effects

    def emit(self, event):
        if isinstance(event, C.CallerVoiced):
            self.voiced.append(event.secs)
        for effect in self.step(event):
            if isinstance(effect, C.Cut):
                self.audio.cut()

    async def feed(self, *, caller, detector, raw_voice, direct, ref=True, act=None):
        self.gate.n += 1
        self.gate.log.append((self.gate.n, ref, raw_voice, caller))
        self.audio.hearing.reference_history.append((self.gate.n, direct))
        pcm = bytes([int(detector)]) + bytes(1023)
        self.window = A.SoundWindow(pcm, pcm, act, ref, time.monotonic())
        with patch.object(A.A, "parse", return_value=()):
            await self.audio.feed(b"synthetic frame")

    async def end(self, readings):
        await self.audio._vad(self.audio.det._end("synthetic endpoint"))
        _, evidence, _, _ = self.audio.readings.get_nowait()
        self.audio._emit_hearing(evidence, tuple(readings))
        return evidence

    @property
    def cuts(self):
        return [e for e in self.effects if isinstance(e, C.Cut)]


class FloorAttribution(unittest.IsolatedAsyncioTestCase):
    @unittest.skip("superseded 2026-11-28 by the design rule: the caller's voice over mine stops it at once (tests/test_round3.py)")
    async def test_false_cut_aggregate_reproduction(self):
        f = Fixture()
        for n in range(1, 28):
            await f.feed(caller=n <= 9, detector=n <= 15,
                         raw_voice=n <= 14, direct=(3 <= n <= 8 or 15 <= n <= 21),
                         act={3: "duck", 15: "confirm"}.get(n))
        self.assertTrue(any(isinstance(e, C.Duck) for e in f.effects))
        self.assertEqual(f.audio.det.speech_wins * A.E.WIN_SECS, .48)
        self.assertEqual(f.cuts, [])
        self.assertAlmostEqual(max(f.voiced), .288)
        evidence = await f.end([Reading("primary", "synthetic uncertain reading"), Reading("secondary", verdict="nothing")])
        self.assertEqual((evidence.caller_windows, evidence.reference_windows, evidence.echo_voice_windows), (9, 27, 5))
        self.assertEqual(evidence.reference_diagnostics["direct_reference_windows"], 13)
        self.assertEqual(evidence.reference_diagnostics["first_direct_window"], 3)
        self.assertEqual(evidence.reference_diagnostics["last_direct_window"], 21)
        self.assertEqual(evidence.reference_diagnostics["caller_direct_windows"], 6)
        self.assertEqual(evidence.reference_diagnostics["caller_residual_windows"], 3)
        self.assertTrue(any(isinstance(e, C.Unduck) for e in f.effects))
        self.assertEqual(f.cuts, [])
        self.assertFalse(any((e["k"] == "caller" and e.get("text")) or e["k"] == "cut" for e in f.core.entries))

    @unittest.skip("superseded 2026-11-28 by the design rule: the caller's voice over mine stops it at once (tests/test_round3.py)")
    async def test_sustained_overlap_still_cuts_at_unchanged_threshold_and_reads(self):
        f = Fixture()
        for n in range(1, 27):
            await f.feed(caller=True, detector=True, raw_voice=True, direct=n <= 10,
                         act={3: "duck", 10: "confirm"}.get(n))
            self.assertEqual(len(f.cuts), int(n >= 15))
        evidence = await f.end([Reading("primary", "What is next?"), Reading("secondary", "What is next?")])
        self.assertEqual(evidence.caller_windows, 26)
        self.assertTrue(any(e["k"] == "caller" and e.get("text") for e in f.core.entries))
        self.assertEqual(len(f.cuts), 1)

    @unittest.skip("superseded 2026-11-28 by the design rule: the caller's voice over mine stops it at once (tests/test_round3.py)")
    async def test_short_confirmed_word_still_read_without_cut(self):
        f = Fixture()
        for n in range(1, 12):
            await f.feed(caller=n <= 5, detector=n <= 5, raw_voice=n <= 5, direct=True,
                         act={3: "duck", 11: "confirm"}.get(n))
        evidence = await f.end([Reading("primary", "Yes."), Reading("secondary", "yes")])
        self.assertTrue(evidence.gate_confirmed)
        self.assertTrue(any(e["k"] == "caller" and e.get("text") for e in f.core.entries))
        self.assertEqual(f.cuts, [])

    async def test_missing_gate_history_never_counts_as_caller_voice(self):
        f = Fixture()
        f.audio.by_gate, f.audio.candidate = {"confirmed": True}, {"first": 1}
        f.audio.det.speech_wins = 50
        f.gate.n = 17
        f.gate.log.extend((n, True, True, True) for n in range(2, 18))
        self.assertEqual(f.audio._floor_voice_secs(), 0.0)

    @unittest.skip("superseded 2026-11-28 by the design rule: the caller's voice over mine stops it at once (tests/test_round3.py)")
    async def test_unconfirmed_gate_does_not_cut_or_admit_words(self):
        f = Fixture()
        for n in range(1, 19):
            await f.feed(caller=n <= 4, detector=True, raw_voice=True, direct=True,
                         act={3: "duck"}.get(n))
        self.assertEqual(f.cuts, [])
        await f.audio._vad(f.audio.det._end("synthetic endpoint"))
        self.assertTrue(f.audio.readings.empty())
        self.assertFalse(any(e["k"] == "caller" and e.get("text") for e in f.core.entries))
        self.assertTrue(any(isinstance(e, C.Unduck) for e in f.effects))

    @unittest.skip("superseded 2026-11-28 by the design rule: the caller's voice over mine stops it at once (tests/test_round3.py)")
    async def test_capture_damage_still_prevents_admission(self):
        f = Fixture()
        for n in range(1, 12):
            await f.feed(caller=n <= 5, detector=n <= 5, raw_voice=n <= 5, direct=True,
                         act={3: "duck", 11: "confirm"}.get(n))
        f.audio.rx.lost += 1
        await f.audio._vad(f.audio.det._end("synthetic endpoint"))
        self.assertTrue(f.audio.readings.empty())
        self.assertFalse(any(e["k"] == "caller" and e.get("text") for e in f.core.entries))
        self.assertEqual(f.cuts, [])

    async def test_clean_vad_timing_is_unmodified(self):
        f = Fixture()
        f.audio.det.speech_wins = 18
        self.assertEqual(f.audio._floor_voice_secs(), 18 * A.E.WIN_SECS)


if __name__ == "__main__":
    unittest.main()
