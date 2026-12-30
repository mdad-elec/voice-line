"""Regression tests for the 4 end-to-end call latency fixes:
1. Speaker verification window capping (speaker.best_window / Model.embed) & parallel execution in audio._reader.
2. Non-blocking Parakeet partial lock yield + adaptive partial backoff & cooldown.
3. RAM residency helpers (Mouth.touch, audio.rewarm touching Pocket-TTS + speaker gate).
4. Long-call context trimming: digest.watch() suppressing undriven mid-turn chatter + line._trim_updates() burst cap.
"""
import asyncio
import collections
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from voice_line import audio as A  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import line as L  # noqa: E402
from voice_line import speaker as SP  # noqa: E402
from voice_line import voice as V  # noqa: E402
from voice_line.hearing import AcousticEvidence, Reading  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402


def _tone_pcm(hz, secs, amp=8000):
    t = np.arange(int(SP.RATE * secs)) / SP.RATE
    return (np.sin(2 * np.pi * hz * t) * amp).astype(np.int16).tobytes()


class SpeakerWindowAndWarmTests(unittest.TestCase):
    def test_best_window_keeps_short_audio_and_picks_loudest_4s_from_long_turn(self):
        short = _tone_pcm(300, 2.5)
        self.assertEqual(SP.best_window(short), short)

        # 20 s buffer: 10 s silence + 4 s loud 440 Hz tone + 6 s silence
        loud = _tone_pcm(440, 4.0, amp=12000)
        long_pcm = (b"\0\0" * (SP.RATE * 10)) + loud + (b"\0\0" * (SP.RATE * 6))
        picked = SP.best_window(long_pcm, max_s=4.0)
        self.assertEqual(len(picked), int(4.0 * SP.RATE * 2))
        x = np.frombuffer(picked, dtype=np.int16).astype(np.float32)
        self.assertGreater(float(np.sqrt(np.mean(x * x))), 7000.0)

    def test_model_embed_caps_frames_on_22s_audio(self):
        seen_shapes = []

        class FakeSession:
            def run(self, _out, feed):
                arr = next(iter(feed.values()))
                seen_shapes.append(arr.shape)
                return [np.ones((1, 256), dtype=np.float32)]

        m = object.__new__(SP.Model)
        m.s = FakeSession()
        m.name = "feats"
        m.mu = threading.Lock()

        long_pcm = _tone_pcm(260, 22.0)
        emb = m.embed(long_pcm)
        self.assertIsNotNone(emb)
        self.assertEqual(len(seen_shapes), 1)
        # 4.0 s at 16 kHz -> (1, 398, 80), never ~2200 frames
        self.assertLessEqual(seen_shapes[0][1], 400)
        self.assertEqual(seen_shapes[0][2], SP.MEL)

    def test_gate_warm_skips_when_unenrolled_and_touches_when_enrolled(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp)
            g = SP.Gate(d / "model.onnx", d / "voices", d / "collect")
            calls = []

            class FakeModel:
                def embed(self, pcm):
                    calls.append(len(pcm))
                    return np.ones(8, dtype=np.float32)

            g.model = FakeModel()
            self.assertFalse(g.warm())
            self.assertEqual(calls, [])

            g.voices.enroll("mdad", [np.ones(8, dtype=np.float32)])
            self.assertTrue(g.warm())
            self.assertEqual(len(calls), 1)


class ParallelSpeakerAndPartialLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_reader_runs_speaker_check_concurrently_with_stt(self):
        barrier = threading.Barrier(2, timeout=2.0)

        def fake_stt(_pcm, _secs=None):
            barrier.wait()          # would deadlock if speaker_gate ran AFTER STT
            return Reading("parakeet tdt int8", "Check the server logs.", -0.1)

        class BarrierGate:
            def check(self, _pcm, _secs):
                barrier.wait()      # runs concurrently with fake_stt
                return True, "mdad (0.72)"

        audio = object.__new__(A.Audio)
        audio.readings = asyncio.Queue()
        audio.turn_near = collections.deque([(False, False)])
        audio.reader_busy = False
        audio.partial_pause_until = time.monotonic() + 15.0
        logs, emitted = [], []
        audio.log, audio.emit = logs.append, emitted.append
        audio.det = type("D", (), {"open": False})()
        audio.q = []
        audio.said_log = []
        audio._echo_unread = lambda *a: False
        audio._own_words = lambda *a: False

        clean = AcousticEvidence("detector", True, 1, 20, 20, 0, 0, 1.2, 1.4, "smart turn: complete", clean_caller_secs=1.2)
        audio.readings.put_nowait((_tone_pcm(240, 1.4), clean, time.monotonic(), False))

        with patch.object(A.E, "ENGINE", "parakeet"), \
                patch.object(A, "second_candidate", fake_stt), \
                patch.object(A, "speaker_gate", lambda log: BarrierGate()):
            task = asyncio.ensure_future(audio._reader())
            for _ in range(100):
                if emitted:
                    break
                await asyncio.sleep(0.02)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        turns = [e for e in emitted if isinstance(e, C.CallerTurnEnd)]
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0].text, "Check the server logs.")
        # Fast final STT clears any prior partial cooldown
        self.assertEqual(audio.partial_pause_until, 0.0)
        self.assertTrue(any("speaker: mdad (0.72)" in ln for ln in logs), logs)

    def test_parakeet_partial_yields_immediately_when_second_lock_is_held(self):
        held = threading.Event()
        release = threading.Event()

        def hold_lock():
            with A._SECOND_LOCK:
                held.set()
                release.wait(timeout=3.0)

        t = threading.Thread(target=hold_lock)
        t.start()
        try:
            self.assertTrue(held.wait(timeout=2.0))
            t0 = time.monotonic()
            with patch.object(A.E, "ENGINE", "parakeet"):
                got = A.partial_reading(b"\0\0" * 8000)
            elapsed = time.monotonic() - t0
            self.assertEqual(got, "")
            self.assertLess(elapsed, 0.1)
        finally:
            release.set()
            t.join(timeout=2.0)

        with patch.object(A.E, "ENGINE", "parakeet"), \
                patch.object(A, "second_reading", return_value=("live preview", -0.1)):
            self.assertEqual(A.partial_reading(b"\0\0" * 8000), "live preview")

    async def test_partial_adaptive_backoff_and_cooldown(self):
        from test_hearing import bare_audio

        audio, posted, _ = bare_audio()
        audio.by_gate = None
        audio.det = type("D", (), {"open": True, "silence": 0.0, "turn": b"\1\0" * 32000})()
        audio.partial_pause_until = 0.0

        with patch.object(A.E, "ENGINE", "parakeet"):
            # Fast partial -> normal cadence
            audio.partial_cost = [0.12]
            self.assertEqual(audio._partial_every_s(), A.PARTIAL_EVERY_S)
            # Slow partial (0.6 s) -> backs off to 1.8 s
            audio.partial_cost = [0.60]
            self.assertAlmostEqual(audio._partial_every_s(), 1.8, places=2)
            # With partial_len = 0.5 s ago (16000 B < 1.8 s * 32000), _maybe_partial does not fire yet
            audio.partial_len = len(audio.det.turn) - 16000
            with patch.object(A, "partial_reading", lambda pcm: "should not run"):
                audio._maybe_partial()
            self.assertIsNone(audio.partial_job)

            # During cooldown, _maybe_partial stays silent even with lots of new audio
            audio.partial_len = 0
            audio.partial_pause_until = time.monotonic() + 10.0
            with patch.object(A, "partial_reading", lambda pcm: "should not run"):
                audio._maybe_partial()
            self.assertIsNone(audio.partial_job)


class ResidencyHelpersTests(unittest.TestCase):
    def test_mouth_touch_nonblocking_yields_when_locked_and_stops_after_one_chunk(self):
        m = V.Mouth()
        chunks_yielded = []

        class FakeModel:
            def generate_audio_stream(self, _state, _text, stop=None):
                for i in range(5):
                    if stop is not None and stop.is_set():
                        break
                    chunks_yielded.append(i)
                    yield np.zeros(160, dtype=np.float32)

        m.model = FakeModel()
        m.states["marius"] = object()

        # When lock is held by another thread, nonblocking touch returns False immediately
        held = threading.Event()
        release = threading.Event()

        def hold():
            with m.lock:
                held.set()
                release.wait(timeout=2.0)

        t = threading.Thread(target=hold)
        t.start()
        try:
            self.assertTrue(held.wait(timeout=1.0))
            self.assertFalse(m.touch("marius", nonblocking=True))
        finally:
            release.set()
            t.join(timeout=2.0)

        # When free, touches exactly one chunk and stops
        self.assertTrue(m.touch("marius", nonblocking=True))
        self.assertEqual(chunks_yielded, [0])

    def test_rewarm_touches_mouth_and_speaker_gate(self):
        touched = []
        fake_gate = type("G", (), {"warm": lambda self: touched.append("speaker") or True})()
        with patch.object(A.E, "ENGINE", "parakeet"), \
                patch.object(A, "second_reading", lambda pcm: ("", None)), \
                patch.object(A.SMART, "complete", lambda pcm: (True, 1.0)), \
                patch.object(A.B.MOUTH, "touch", lambda voice, nonblocking=False: touched.append("mouth") or True), \
                patch.object(A, "speaker_gate", lambda log: fake_gate):
            A.rewarm()
        self.assertEqual(touched, ["mouth", "speaker"])


class DigestAndUpdateTrimTests(unittest.TestCase):
    def test_watch_suppresses_undriven_midturn_chatter_but_keeps_high_signal_and_driven(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            proj = home / ".claude" / "projects" / "-w-bg"
            proj.mkdir(parents=True)
            sid = "aaaaaaaa-0000-4000-8000-000000000001"
            rec = proj / f"{sid}.jsonl"
            now = 1_750_000_000.0

            def write_rec(rows):
                with rec.open("a", encoding="utf-8") as fh:
                    for r in rows:
                        fh.write(json.dumps(r) + "\n")

            ts = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))  # noqa: E731
            write_rec([
                {"type": "user", "timestamp": ts(now - 20), "cwd": "/w/bg",
                 "message": {"role": "user", "content": "Run full sweep"}},
            ])
            os.utime(rec, (now - 20, now - 20))

            clock = [now]
            orch = O.Orchestrator(
                root / "state",
                clis={"claude"},
                stores={"claude": S.ClaudeStore(home)},
                adapters={},
                clock=lambda: clock[0],
            )
            self.addCleanup(orch.close)
            d = DG.Digester(orch, hours=24)
            d.refresh()
            d.start_call()
            self.assertEqual(d.watch(), [])

            # 1. Undriven session emits routine mid-turn `wrote «...»` chatter (no `end`) -> suppressed!
            write_rec([
                {"type": "assistant", "timestamp": ts(now + 5),
                 "message": {"role": "assistant", "content": [{"type": "text", "text": "Checking file 3 of 12 now..."}]}},
            ])
            os.utime(rec, (now + 5, now + 5))
            clock[0] = now + 6
            self.assertEqual(d.watch(), [])

            # 2. Undriven session hits a tool failure mid-turn -> MUST pass!
            write_rec([
                {"type": "assistant", "timestamp": ts(now + 10),
                 "message": {"role": "assistant", "content": [
                     {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest", "description": "Run tests"}}
                 ]}},
                {"type": "user", "timestamp": ts(now + 11),
                 "message": {"role": "user", "content": [
                     {"type": "tool_result", "tool_use_id": "t1", "content": "2 failed", "is_error": True}
                 ]}},
            ])
            os.utime(rec, (now + 11, now + 11))
            clock[0] = now + 12
            got_fail = d.watch()
            self.assertTrue(any("failed:" in ln for ln in got_fail), got_fail)

            # 3. Driven session emits mid-turn `wrote «...»` -> passes!
            orch.driven.add(("claude", sid))
            write_rec([
                {"type": "assistant", "timestamp": ts(now + 15),
                 "message": {"role": "assistant", "content": [{"type": "text", "text": "Patching the retry loop now."}]}},
            ])
            os.utime(rec, (now + 15, now + 15))
            clock[0] = now + 16
            got_driven = d.watch()
            self.assertTrue(any("wrote «Patching the retry loop now.»" in ln for ln in got_driven), got_driven)

            # 4. Turn ends with a verdict/long result -> WITH A RESULT emitted WITHOUT duplicate `wrote «...»`
            orch.driven.discard(("claude", sid))
            long_answer = ("VERDICT: GO. All 42 tests pass after fixing the lock contention and "
                           "capping the speaker verification window to the loudest four seconds of audio "
                           "so long utterances never stall the reader thread.")
            write_rec([
                {"type": "assistant", "timestamp": ts(now + 20),
                 "message": {"role": "assistant", "content": [{"type": "text", "text": long_answer}]}},
                {"type": "system", "subtype": "turn_duration", "timestamp": ts(now + 21), "durationMs": 40000},
            ])
            os.utime(rec, (now + 21, now + 21))
            clock[0] = now + 22
            got_res = d.watch()
            self.assertTrue(any("WITH A RESULT" in ln for ln in got_res), got_res)
            self.assertFalse(any("wrote «VERDICT: GO." in ln for ln in got_res), got_res)

    def test_trim_updates_caps_bursts_and_preserves_urgent_lines(self):
        small = [f"[10:00:{i:02d}Z] routine {i}" for i in range(10)]
        self.assertEqual(L._trim_updates(small), small)

        burst = [f"[10:00:{i:02d}Z] routine {i}" for i in range(30)]
        burst[1] = "[10:00:01Z] codex-1 is WAITING ON YOU: allow deploy"
        burst[3] = "[10:00:03Z] claude-2: failed: Bash — exit 1"
        trimmed = L._trim_updates(burst, limit=10)
        self.assertEqual(len(trimmed), 10)
        self.assertIn("earlier routine update entries omitted", trimmed[0])
        self.assertIn(burst[1], trimmed)
        self.assertIn(burst[3], trimmed)
        self.assertEqual(trimmed[-1], burst[-1])
        # Preserves chronological order
        indices = [burst.index(ln) for ln in trimmed[1:]]
        self.assertEqual(indices, sorted(indices))


if __name__ == "__main__":
    unittest.main()
