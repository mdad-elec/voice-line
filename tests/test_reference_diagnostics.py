"""Read-only STT diagnostics; no speech models, live calls, or private audio."""
from dataclasses import replace
import collections
import numpy as np
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A
from voice_line.hearing import AcousticEvidence, Reading, decide, diagnostic_suffix, reference_diagnostics


def make(*, confirmed=True, caller=20, ref=5, echoes=0):
    return AcousticEvidence("gate", confirmed, 1, 25, caller, ref, echoes, .64, .8, "fixture endpoint")


class ReferenceDiagnostics(unittest.TestCase):
    def test_direct_residual_and_suffix_positions(self):
        # Two direct reference windows, then three held by the acoustic gate;
        # remaining measured windows are independent of playback reference.
        gates = [(i, i <= 5, i > 2, i > 2) for i in range(1, 26)]
        direct = [(i, i <= 2) for i in range(1, 26)]
        d = reference_diagnostics(1, 25, gates, direct)
        self.assertTrue(d["complete"])
        self.assertEqual(d["direct_reference_windows"], 2)
        self.assertEqual(d["residual_reference_windows"], 3)
        self.assertEqual(d["caller_after_reference_windows"], 20)
        self.assertEqual(d["first_direct_window"], 1)
        self.assertEqual(d["last_reference_window"], 5)
        self.assertEqual(d["post_reference_windows"], 20)
        # Fixture PCM encodes each window with a distinct byte marker. The
        # exact slice must exclude the entire overlap prefix, including tail.
        pcm = b"".join(bytes([i]) * 1024 for i in range(1, 26))
        a = replace(make(), reference_diagnostics=d)
        self.assertEqual(diagnostic_suffix(pcm, a), pcm[5 * 1024:])
        # Any known bad attribution/capture cannot be salvaged by slicing.
        for bad in (replace(a, gate_confirmed=False), replace(a, caller_windows=0),
                    replace(a, lost_frames=1), replace(a, capture_restarts=1), replace(a, clock_hole_ms=80)):
            self.assertIsNone(diagnostic_suffix(pcm, bad))
        self.assertIsNone(diagnostic_suffix(pcm[:-1], a))
        self.assertIsNone(diagnostic_suffix(pcm[:-1024], a))

    def test_wiring_logs_actual_reference_energy_without_pcm(self):
        class VAD:
            @staticmethod
            def voice_confidence(_):
                return .8

        class Gate:
            n = 0
            log = collections.deque()

            def window(self, *_):
                self.n += 1
                self.log.append((self.n, True, True, True))

        h = object.__new__(A.Hearing)
        h.gate, h.vad_raw, h.vad_can = Gate(), VAD(), VAD()
        h.raw = h.can = b""
        h.far = []
        h.reference_history = collections.deque()
        pcm = b"\0\0" * (2 * 512)
        far = np.concatenate([np.full(512, .1, dtype=np.float32), np.zeros(512, dtype=np.float32)])
        windows = list(h.windows(pcm, pcm, far, 1.0))
        self.assertEqual([w.reference_active for w in windows], [True, True])
        self.assertEqual(list(h.reference_history), [(1, True), (2, False)])

    def test_tail_only_not_claimed_as_direct(self):
        gates = [(i, i <= 5, True, True) for i in range(1, 26)]
        d = reference_diagnostics(1, 25, gates, [(i, False) for i in range(1, 26)])
        self.assertTrue(d["complete"])
        self.assertEqual(d["direct_reference_windows"], 0)
        self.assertEqual(d["residual_reference_windows"], 5)
        self.assertEqual(d["post_reference_windows"], 20)

    def test_last_reference_including_later_island(self):
        gates = [(i, i <= 2 or i == 24, True, True) for i in range(1, 26)]
        d = reference_diagnostics(1, 25, gates, [(i, i in (1, 24)) for i in range(1, 26)])
        self.assertEqual(d["last_reference_window"], 24)
        self.assertEqual(d["post_reference_windows"], 1)
        self.assertIsNone(diagnostic_suffix(b"\0\0" * (25 * 512), replace(make(), reference_diagnostics=d)))

    def test_missing_history_is_unknown_and_not_salvage(self):
        gates = [(i, i <= 5, True, True) for i in range(1, 26)]
        d = reference_diagnostics(1, 25, gates, [(i, i == 1) for i in range(1, 25)])
        self.assertFalse(d["complete"])
        self.assertEqual(d["missing_windows"], 1)
        self.assertIsNone(d["post_reference_windows"])
        self.assertIsNone(diagnostic_suffix(b"\0\0" * (25 * 512), replace(make(), reference_diagnostics=d)))

    def test_diagnostics_do_not_relax_any_admission(self):
        gates = [(i, i <= 5, True, True) for i in range(1, 26)]
        d = reference_diagnostics(1, 25, gates, [(i, False) for i in range(1, 26)])
        agree = (Reading("one", "Hello"), Reading("two", "Hello"))
        disagree = (Reading("one", "Do approve"), Reading("two", "Do not approve"))
        missing = (Reading("one", "Hello"),)
        for a, readings, expected in ((make(), disagree, False), (make(), missing, False),
                                      (make(), agree, True), (make(confirmed=False), agree, False),
                                      (make(caller=0, echoes=5), agree, False),
                                      (replace(make(), lost_frames=1), agree, False),
                                      (replace(make(), capture_restarts=1), agree, False),
                                      (replace(make(), clock_hole_ms=80), agree, False)):
            self.assertEqual(decide(a, readings).accepted, expected)
            self.assertEqual(decide(replace(a, reference_diagnostics=d), readings).accepted, expected)


if __name__ == "__main__":
    unittest.main()
