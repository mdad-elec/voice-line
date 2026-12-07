"""Privacy-safe regression fixtures for the hearing and playback contract.

Run: python -m unittest discover -s tests -p test_hearing.py
No model downloads, call gateways, live ports or original recordings.
"""
import asyncio
import collections
from dataclasses import replace
import pathlib
import struct
import sys
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line.hearing import AcousticEvidence, Reading, agreement_tokens, decide  # noqa: E402


def acoustic(*, confirmed=True, caller=5, ref=8, echoes=0, origin="gate", speech=.16, clip=.85):
    return AcousticEvidence(origin, confirmed, 1, 15, caller, ref, echoes, speech, clip,
                            "Smart Turn endpoint")


class HearingBoundary(unittest.TestCase):
    def test_pinned_nov23_false_no(self):
        # Original log: provisional gate, no confirmed cut, 0.16 s of VAD
        # voice. Its endpoint and primary candidate were not speaker proof.
        result = decide(acoustic(confirmed=False), (Reading("parakeet", "No.", -1.110),))
        self.assertFalse(result.accepted)
        self.assertEqual(result.text, "")
        self.assertFalse(result.evidence["clarify"])
        self.assertEqual(result.evidence["recognizers"][0]["text"], "No.")

    def test_pinned_nov23_false_enough_incomplete_historical_evidence(self):
        # The longer false utterance caused a cut, so the old gate did mark
        # it confirmed. An older build's transcript compressed empty and agreeing
        # second readings into the same form; no original audio/window log
        # is retained. Incomplete overlap evidence must not admit the text.
        result = decide(acoustic(confirmed=True, caller=10, ref=18, speech=.54, clip=1.2),
                        (Reading("parakeet", "Enough to remember.", -.555),
                         Reading("moonshine", verdict="historical witness unknown")))
        self.assertFalse(result.accepted)
        self.assertTrue(result.evidence["clarify"])
        self.assertIn("one textual witness", result.evidence["reason"])

    def test_echo_only_even_if_gate_latched(self):
        result = decide(acoustic(confirmed=True, caller=0, echoes=8),
                        (Reading("parakeet", "Yes."), Reading("moonshine", "Yes")))
        self.assertFalse(result.accepted)
        self.assertFalse(result.evidence["clarify"])

    def test_capture_loss_cannot_be_verified_by_matching_text(self):
        for incomplete in (replace(acoustic(), lost_frames=1), replace(acoustic(), clock_hole_ms=80)):
            result = decide(incomplete, (Reading("parakeet", "Yes."), Reading("moonshine", "Yes")))
            self.assertFalse(result.accepted)
            self.assertIn("lost frames", result.evidence["reason"])

    def test_verified_short_yes_and_no_are_not_filtered_by_duration(self):
        for word in ("Yes", "No"):
            with self.subTest(word=word):
                result = decide(acoustic(), (Reading("parakeet", word + ".", -.8),
                                            Reading("moonshine", word.lower(), -.4, "short_candidate")))
                self.assertTrue(result.accepted)
                self.assertEqual(result.text, word + ".")
                self.assertEqual(len(result.evidence["recognizers"]), 2)

    def test_clean_short_single_available_witness(self):
        result = decide(acoustic(origin="clean_vad", confirmed=False, ref=0),
                        (Reading("parakeet", "No."), Reading("moonshine", verdict="nothing")))
        self.assertTrue(result.accepted)

    def test_unverified_short_wrapper_text_is_not_sole_witness(self):
        result = decide(acoustic(origin="clean_vad", confirmed=False, ref=0),
                        (Reading("moonshine", "Yes", verdict="short_candidate"),))
        self.assertFalse(result.accepted)
        self.assertTrue(result.evidence["clarify"])

    def test_different_readings_cannot_be_used_as_a_yes_or_no(self):
        result = decide(acoustic(), (Reading("parakeet", "Yes"), Reading("moonshine", "No")))
        self.assertFalse(result.accepted)
        self.assertTrue(result.evidence["clarify"])

    def test_short_readings_sharing_no_word_are_noise_not_the_caller(self):
        # Call c18ef02392a3f1958 (2026-12-07): a far-off sound in a quiet room, read as unrelated short phrases.
        clean = acoustic(origin="clean_vad", confirmed=False, ref=0)
        for first, other in (("Thanks.", "East east east east"), ("Yeah.", "Earting."), ("Everything.", "They're great"),
                             ("That'll be hit.", "You can have a date"), ("Mm-hmm.", "Please leave.")):
            with self.subTest(first=first):
                result = decide(clean, (Reading("parakeet", first), Reading("moonshine", other)))
                self.assertFalse(result.accepted)
                self.assertFalse(result.evidence["clarify"])      # (no "didn't catch that" for noise)
                self.assertIn("noise", result.evidence["reason"])

    def test_misheard_speech_and_short_answers_still_reach_the_call(self):
        clean = acoustic(origin="clean_vad", confirmed=False, ref=0)
        for first, other in (("Has it started?", "Heather started"), ("Yeah.", "Yep."), ("Yeah.", "Right"),
                             ("No.", "Nope."), ("I'm not sure if I can do it.", "So, I'm going to give you a little bit more.")):
            with self.subTest(first=first):
                self.assertTrue(decide(clean, (Reading("parakeet", first), Reading("moonshine", other))).accepted)

    def test_reordered_words_are_not_the_same_witness(self):
        result = decide(acoustic(), (Reading("parakeet", "Do not approve"), Reading("moonshine", "Do approve")))
        self.assertFalse(result.accepted)

    def test_presentation_equivalence_with_verified_overlap(self):
        first = "Uh, I'll check the speech-to-text in Build K."
        other = "I will check the speech to text in build_k."
        result = decide(acoustic(), (Reading("parakeet", first), Reading("moonshine", other)))
        self.assertTrue(result.accepted)
        self.assertFalse(result.evidence["lexical_uncertain"])
        self.assertEqual(result.evidence["lexical_status"], "presentation_equivalent")
        self.assertEqual(result.evidence["recognizers"][1]["text"], other)

    def test_compound_spacing_has_two_distinct_explicit_readings(self):
        for first, other in (("Check the back end", "Check the backend"),
                             ("We are nowhere", "We are now here"),
                             ("Mock-ups", "Mockups")):
            with self.subTest(first=first):
                result = decide(acoustic(), (Reading("parakeet", first), Reading("moonshine", other)))
                self.assertTrue(result.accepted)
                self.assertTrue(result.evidence["lexical_uncertain"])
                self.assertEqual(result.evidence["lexical_status"], "word_boundary_alternative")
                self.assertEqual(result.text, first)
                self.assertEqual(result.other, other)
                self.assertNotEqual(agreement_tokens(first), agreement_tokens(other))

    def test_clean_audio_with_different_wording_preserves_both_alternatives(self):
        clean = acoustic(origin="clean_vad", confirmed=False, ref=0)
        for first, other in (("Put it in D S S", "Put it in the S S"), ("Approve it", "Do not approve it")):
            with self.subTest(first=first):
                result = decide(clean, (Reading("parakeet", first), Reading("moonshine", other)))
                self.assertTrue(result.accepted)
                self.assertEqual((result.text, result.other), (first, other))
                self.assertTrue(result.evidence["lexical_uncertain"])
                self.assertEqual(result.evidence["lexical_status"], "different_readings")

    def test_clean_two_unverified_readings_do_not_create_an_utterance(self):
        clean = acoustic(origin="clean_vad", confirmed=False, ref=0)
        result = decide(clean, (Reading("parakeet", "Yes", verdict="unsure"),
                                Reading("moonshine", "No", verdict="nothing")))
        self.assertFalse(result.accepted)

    def test_ambiguous_contractions_and_negation_do_not_collide(self):
        for first, other in (("We'd approve", "We would approve"),
                             ("She's done", "She has done"),
                             ("Don't approve", "Do approve"), ("Uh huh", "Huh")):
            with self.subTest(first=first):
                result = decide(acoustic(), (Reading("parakeet", first), Reading("moonshine", other)))
                self.assertFalse(result.accepted)

    def test_unconfirmed_candidate_never_uses_normalization_to_admit(self):
        result = decide(acoustic(confirmed=False), (Reading("parakeet", "Uh, I'll check"),
                                                     Reading("moonshine", "I will check")))
        self.assertFalse(result.accepted)
        self.assertFalse(result.evidence["clarify"])


class OverlapIsPerWindow(unittest.TestCase):
    """Overlap belongs to the windows my playback covered, not to the whole turn."""

    def long_turn(self, clean):
        # A cut over my voice, then the caller's voice runs on alone: 84 of 755 windows held reference.
        return replace(acoustic(caller=755, ref=84, speech=24.5, clip=28.0), clean_caller_secs=clean)

    def test_turn_that_continues_after_my_voice_is_callers_with_uncertain_wording(self):
        result = decide(self.long_turn(21.5), (Reading("parakeet", "we should move the box to the second floor today"),
                                               Reading("moonshine", "we should move the box to a second floor today")))
        self.assertTrue(result.accepted)
        self.assertTrue(result.evidence["lexical_uncertain"])
        self.assertTrue(result.other)  # both readings kept for the talker

    def test_all_caller_evidence_inside_my_playback_still_needs_agreement(self):
        result = decide(replace(acoustic(caller=28, ref=41, speech=1.3, clip=1.65), clean_caller_secs=0.0),
                        (Reading("parakeet", "send it"), Reading("moonshine", "spend it")))
        self.assertFalse(result.accepted)
        self.assertIn("overlapping playback", result.evidence["reason"])

    def test_clean_evidence_below_the_floor_is_still_overlap(self):
        result = decide(replace(acoustic(caller=20, ref=30, speech=.9, clip=1.3), clean_caller_secs=.32),
                        (Reading("parakeet", "Enough to remember."),))
        self.assertFalse(result.accepted)
        self.assertIn("one textual witness", result.evidence["reason"])

    def test_threshold_is_the_conversation_yield(self):
        ev = replace(acoustic(caller=40, ref=30, speech=1.5, clip=2.0), clean_caller_secs=C.YIELD_SECS)
        readings = (Reading("parakeet", "stop that one"), Reading("moonshine", "stop the one"))
        self.assertTrue(decide(ev, readings, caller_floor_secs=C.YIELD_SECS).accepted)
        self.assertFalse(decide(ev, readings, caller_floor_secs=C.YIELD_SECS + .01).accepted)

    def test_unmeasured_clean_time_keeps_the_strict_rule(self):
        result = decide(self.long_turn(None), (Reading("parakeet", "we should move the box"),
                                               Reading("moonshine", "we should prove the box")))
        self.assertFalse(result.accepted)

    def test_acoustic_rejections_are_unchanged(self):
        for ev in (replace(self.long_turn(21.5), origin="gate", gate_confirmed=False),
                   replace(self.long_turn(21.5), caller_windows=0),
                   replace(self.long_turn(21.5), lost_frames=1)):
            with self.subTest(ev=ev):
                self.assertFalse(decide(ev, (Reading("parakeet", "yes"), Reading("moonshine", "yes"))).accepted)


class CleanCallerMeasure(unittest.TestCase):
    def measure(self, log, history):
        audio, _, _ = bare_audio()
        gate = FakeGate()
        gate.log = collections.deque(log)
        gate.n = log[-1][0]
        audio.hearing = type("Hear", (), {"gate": gate, "reference_history": collections.deque(history)})()
        audio.candidate = {"origin": "gate", "first": 1, "lost": 0, "restarts": 0, "hole": 0.0}
        audio.by_gate = {"confirmed": True, "cut": True}
        audio.rx = type("RX", (), {"lost": 0, "restarts": [], "hole_ms": 0.0})()
        return audio._acoustic_evidence(b"\0\0" * 16000, 1.0, "smart turn: complete").clean_caller_secs

    def test_counts_only_caller_windows_outside_direct_and_held_reference(self):
        # windows 1-4 held reference, 5 direct-only, 6-10 caller alone
        log = [(n, n <= 4, True, True) for n in range(1, 11)]
        history = [(n, n == 5) for n in range(1, 11)]
        self.assertAlmostEqual(self.measure(log, history), 5 * A.E.WIN_SECS, places=3)

    def test_missing_reference_history_is_not_clean_sound(self):
        log = [(n, False, True, True) for n in range(1, 11)]
        self.assertIsNone(self.measure(log, [(n, False) for n in range(1, 9)]))


class FakeGate:
    def __init__(self):
        self.n = 5
        self.log = collections.deque((n, True, True, True) for n in range(1, 6))

    def done(self):
        pass

    def ears_clean(self):
        return False


class FakeDetector:
    def __init__(self):
        self.open = True
        self.turn = b"\0\0" * 4000
        self.speech_wins = 5
        self.max_pause_secs = .7
        self.conf = 0.0

    def feed(self, _audio, at):
        if not self.open:
            return []
        audio = self.turn
        self.reset()
        return [("end", audio, .16, at, "smart turn: complete")]

    def reset(self):
        self.open = False
        self.turn = None


def bare_audio():
    audio = object.__new__(A.Audio)
    audio.q, audio.ref, audio.lat = [], {}, {}
    audio.gen, audio.ended, audio.tail_until = 0, False, 0.0
    audio.wake, audio.readings = asyncio.Event(), asyncio.Queue()
    audio.reader_busy, audio.frames, audio.closed = False, 0, set()
    audio.said_log = []
    audio.chunk_secs, audio.placed, audio.placed_end, audio.made = {}, {}, None, {}
    audio.near_voice_at, audio.near_run = -1e9, 0
    audio.near_caller_run, audio.near_paused, audio.near_fired_at, audio.turn_near = 0, False, -1e9, __import__("collections").deque(); audio.near_both_at = -1e9
    audio.partial_len, audio.partial_job, audio.partial_cost = 0, None, []
    audio.p_frozen, audio.p_seg, audio.p_last, audio.p_last_len = [], 0, "", 0
    audio.cand_at, audio.candidate = 0.0, None
    posted, emitted = [], []
    audio.post, audio.emit, audio.log = posted.append, emitted.append, lambda *_: None
    audio.info = {"ctx_rate": 24000}
    return audio, posted, emitted


class AudioEndpoint(unittest.IsolatedAsyncioTestCase):
    def setup_candidate(self, act):
        audio, posted, emitted = bare_audio()
        audio.det = FakeDetector()
        audio.by_gate = {"confirmed": False, "cut": False}
        audio.candidate = {"origin": "gate", "first": 1, "lost": 0, "restarts": 0, "hole": 0.0}
        audio.rx = type("RX", (), {"lost": 0, "restarts": [], "hole_ms": 0.0, "feed": lambda *_: b"\0\0" * 512})()
        audio.hearing = type("Hear", (), {
            "gate": FakeGate(),
            "process": lambda *_: (b"\0\0" * 512, np.zeros(512)),
            "windows": lambda *_: iter([A.SoundWindow(b"\0\0" * 512, b"\0\0" * 512, act, True, time.monotonic())]),
        })()
        return audio, posted, emitted

    async def test_confirmation_on_same_window_precedes_endpoint(self):
        audio, _, emitted = self.setup_candidate("confirm")
        with patch.object(A.A, "parse", return_value=()):
            await audio.feed(b"frame")
        _, evidence, _, _ = audio.readings.get_nowait()
        self.assertTrue(evidence.gate_confirmed)
        self.assertFalse(any(isinstance(e, C.HearingUncertain) for e in emitted))

    async def test_endpoint_cannot_confirm_provisional_gate(self):
        audio, _, emitted = self.setup_candidate(None)
        with patch.object(A.A, "parse", return_value=()):
            await audio.feed(b"frame")
        self.assertTrue(audio.readings.empty())
        self.assertIsInstance(emitted[-1], C.HearingUncertain)
        self.assertFalse(emitted[-1].evidence["acoustic"]["gate_confirmed"])

    async def test_released_gate_cannot_be_read_by_later_endpoint(self):
        audio, _, emitted = self.setup_candidate("release")
        with patch.object(A.A, "parse", return_value=()):
            await audio.feed(b"frame")
        self.assertTrue(audio.readings.empty())
        self.assertEqual(sum(isinstance(e, C.HearingUncertain) for e in emitted), 1)
        self.assertFalse(audio.det.open)


class SynthesisFailure(unittest.IsolatedAsyncioTestCase):
    async def check_stream(self, chunks, fail=False, expected_failure=True):
        audio, posted, emitted = bare_audio()
        audio.q = [{"pid": 1, "turn": 2, "text": "test", "sent": False, "complete": False}]
        audio.on_page({"type": "played", "pid": 1})
        self.assertFalse(any(isinstance(e, C.PiecePlayed) for e in emitted))

        class Stream:
            rate, secs = 24000, 0

            def __init__(self, *_a, **_kw):
                self.stop = threading.Event()

            def segment(self, *_a, **_kw):
                yield from chunks
                if fail:
                    raise RuntimeError("fixture synthesis failure")

        with patch.object(A.MO, "Stream", Stream), patch.object(A.B.MOUTH, "rate", 24000):
            task = asyncio.create_task(audio._mouth())
            try:
                async def wait_for_completion():
                    while True:
                        terminal = [p for p in posted if isinstance(p, bytes) and struct.unpack_from("<I", p, 8)[0] & 0x80000000]
                        if terminal or any(isinstance(e, C.PieceFailed) for e in emitted):
                            return terminal
                        await asyncio.sleep(.001)

                terminal = await asyncio.wait_for(wait_for_completion(), 2)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(bool(terminal), not expected_failure)
        self.assertEqual(any(isinstance(e, C.PieceFailed) for e in emitted), expected_failure)
        self.assertEqual(any(isinstance(p, dict) and p.get("type") == "piece_failed" for p in posted), expected_failure)
        # A late/forged browser playback callback cannot change the outcome.
        audio.on_page({"type": "played", "pid": 1})
        self.assertEqual(any(isinstance(e, C.PiecePlayed) for e in emitted), not expected_failure)

    async def test_no_chunks(self):
        await self.check_stream([])

    async def test_silence_only(self):
        await self.check_stream([np.zeros(1600, dtype=np.float32)])

    async def test_error_after_partial_audio(self):
        await self.check_stream([np.ones(1600, dtype=np.float32) * .1], fail=True)

    async def test_success_still_yields_playback_receipt(self):
        await self.check_stream([np.ones(1600, dtype=np.float32) * .1], expected_failure=False)


if __name__ == "__main__":
    unittest.main()
