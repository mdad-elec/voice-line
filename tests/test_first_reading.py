"""The first recogniser alone is measured beside the current way, on the same turns, and never acted on.
No models: scripted readings and the line's real reader with stand-in recognisers.
Run: python -m unittest discover -s tests -p 'test_first_reading.py'"""
import asyncio
import collections
import pathlib
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import first_reading as NF  # noqa: E402
from voice_line.hearing import AcousticEvidence, Reading  # noqa: E402

CLEAN = AcousticEvidence("clean_vad", True, 1, 100, 90, 0, 0, 3.0, 3.2, "smart turn", clean_caller_secs=3.0)
OVER = AcousticEvidence("gate", True, 1, 100, 40, 60, 0, 1.2, 3.2, "smart turn", clean_caller_secs=0.1)
P, M = "parakeet tdt int8", "moonshine base"


def r(name, text, verdict="read"):
    return Reading(name, text, -0.2, verdict)


class Shadow(unittest.TestCase):
    def test_same_words_saves_the_gap_and_changes_nothing(self):
        m = NF.shadow(CLEAN, (r(P, "Check the open pull requests."), r(M, "check the open pull requests", "ok")), [1.1, 0.3],
                      C.YIELD_SECS)
        self.assertEqual((m["first"], m["saved_s"], m["changed"]), (M, 0.8, False))
        self.assertEqual(m["per_recogniser_s"], {P: 1.1, M: 0.3})

    def test_different_words_are_a_change(self):
        m = NF.shadow(CLEAN, (r(P, "Merge the rest."), r(M, "Merge the test.", "ok")), [0.9, 0.2], C.YIELD_SECS)
        self.assertTrue(m["changed"])
        self.assertEqual((m["words_now"], m["words_alone"]), ("Merge the rest.", "Merge the test."))

    def test_a_digit_for_its_word_is_a_change_only_of_spelling(self):
        m = NF.shadow(CLEAN, (r(P, "Yes to number 5."), r(M, "Yes, to number five.", "ok")), [0.9, 0.2], C.YIELD_SECS)
        self.assertEqual((m["changed"], m["changed_beyond_spelling"]), (True, False))

    def test_fillers_and_punctuation_are_not_a_change(self):
        m = NF.shadow(CLEAN, (r(P, "Um, yes, go on."), r(M, "yes go on", "ok")), [0.9, 0.2], C.YIELD_SECS)
        self.assertFalse(m["changed"])

    def test_over_my_voice_one_reading_alone_is_not_admitted_a_change_of_admission(self):
        m = NF.shadow(OVER, (r(P, "Stop."), r(M, "Stop.", "ok")), [0.5, 0.1], C.YIELD_SECS)
        self.assertTrue(m["over_my_voice"])
        self.assertEqual((m["accepted_now"], m["accepted_alone"], m["changed"]), (True, False, True))

    def test_an_errored_reading_never_counts_as_first(self):
        m = NF.shadow(CLEAN, (r(P, "Go on."), Reading(M, verdict="error", reason="X")), [0.6, 0.01], C.YIELD_SECS)
        self.assertEqual(m["first"], P)
        self.assertEqual(m["saved_s"], 0.0, "the line waited for the reading that worked")

    def test_the_log_keeps_no_words(self):
        m = NF.shadow(CLEAN, (r(P, "Merge the rest."), r(M, "Merge the test.", "ok")), [0.9, 0.2], C.YIELD_SECS)
        self.assertNotIn("Merge", repr(NF.public(m)))

    def test_summary(self):
        ms = [NF.shadow(CLEAN, (r(P, "a b c"), r(M, "a b c", "ok")), [1.0, 0.4], C.YIELD_SECS),
              NF.shadow(CLEAN, (r(P, "a b c"), r(M, "a b d", "ok")), [0.5, 0.3], C.YIELD_SECS)]
        s = NF.summary(ms)
        self.assertEqual((s["turns"], s["changed"], s["first_by"]), (2, 1, {M: 2}))
        self.assertAlmostEqual(s["saved_s_mean"], 0.4)


class Reader(unittest.IsolatedAsyncioTestCase):
    """The line's real reader: what it emits is the current way's (both readings), and the measure is only logged."""

    async def test_the_reader_acts_on_both_readings_and_logs_the_measure(self):
        audio = object.__new__(A.Audio)
        audio.readings = asyncio.Queue()
        audio.turn_near = collections.deque()
        audio.reader_busy = False
        logs, emitted = [], []
        audio.log, audio.emit = logs.append, emitted.append
        audio.det = type("D", (), {"open": False})()
        audio.q = []
        audio._echo_unread = lambda *a: False
        audio._own_words = lambda *a: False

        def slow(pcm):
            time.sleep(0.3)
            return r(P, "Merge the rest.")

        def fast(pcm, secs):
            return r(M, "Merge the test.", "ok")

        with patch.object(A.E, "ENGINE", "moonshine"), patch.object(A, "second_candidate", slow), \
                patch.object(A, "first_candidate", fast):
            task = asyncio.ensure_future(audio._reader())
            audio.readings.put_nowait((b"\0\0" * 16000, CLEAN, time.monotonic(), False))
            for _ in range(200):
                await asyncio.sleep(0.01)
                if any(x.startswith("first-reading measure") for x in logs):
                    break
            task.cancel()
        turns = [e for e in emitted if isinstance(e, C.CallerTurnEnd)]
        self.assertEqual(len(turns), 1)
        self.assertEqual((turns[0].text, turns[0].other), ("Merge the rest.", "Merge the test."), "the current way acts")
        line = next(x for x in logs if x.startswith("first-reading measure: "))
        self.assertIn('"first": "moonshine base"', line)
        self.assertIn('"changed": true', line)
        self.assertNotIn("Merge", line)
        saved = float(line.split('"saved_s": ')[1].split(",")[0])
        self.assertGreater(saved, 0.25)

    async def test_solo_parakeet_default_never_runs_moonshine(self):
        audio = object.__new__(A.Audio)
        audio.readings = asyncio.Queue()
        audio.turn_near = collections.deque()
        audio.reader_busy = False
        logs, emitted = [], []
        audio.log, audio.emit = logs.append, emitted.append
        audio.det = type("D", (), {"open": False})()
        audio.q = []
        audio._echo_unread = lambda *a: False
        audio._own_words = lambda *a: False

        moonshine_calls = []

        def parakeet_only(pcm):
            return r(P, "Check the speech to text.")

        def fail_if_called(pcm, secs):
            moonshine_calls.append(1)
            return r(M, "Should never run", "ok")

        with patch.object(A.E, "ENGINE", "parakeet"), patch.object(A, "second_candidate", parakeet_only), \
                patch.object(A, "first_candidate", fail_if_called):
            task = asyncio.ensure_future(audio._reader())
            audio.readings.put_nowait((b"\0\0" * 16000, CLEAN, time.monotonic(), False))
            for _ in range(200):
                await asyncio.sleep(0.01)
                if any(x.startswith("first-reading measure") for x in logs):
                    break
            task.cancel()
        self.assertEqual(moonshine_calls, [], "Moonshine must never run in solo Parakeet mode")
        turns = [e for e in emitted if isinstance(e, C.CallerTurnEnd)]
        self.assertEqual(len(turns), 1)
        self.assertEqual((turns[0].text, turns[0].other), ("Check the speech to text.", ""))
        self.assertFalse(turns[0].evidence.get("lexical_uncertain"))
        # Early-read clean/merge works cleanly with 1 ear
        from voice_line import early_read as ER
        self.assertTrue(ER.clean((r(P, "hello"),)))
        self.assertFalse(ER.clean((r(P, "hello", "unsure"),)))
        merged = ER.merge([ER.Job(0, 16000, 10, 0.5, 0)], 16000, [(r(P, "part one"),), (r(P, "part two"),)])
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0].text, merged[0].verdict), ("part one part two", "read"))
        # partial_reading reuses Parakeet directly without touching Moonshine
        with patch.object(A.E, "ENGINE", "parakeet"), patch.object(A, "second_reading", return_value=("live preview", -0.1)):
            self.assertEqual(A.partial_reading(b"\0\0" * 16000), "live preview")


if __name__ == "__main__":
    unittest.main()
