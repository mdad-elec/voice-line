"""The early reading and the early end of turn (2026-12-03): only the time the caller's words are ready changes.

  early reading: at the caller's first short pause both recognisers read the caller's turn so far; the caller goes on: that reading is dropped (or,
                 a long turn, kept as a closed part); the turn ends with no voice after it: it is the turn's reading.
  early end:     the end-of-turn model, asked from early_end_s, ends a turn it is sure of; unsure, the 0.6 s rule ends it;
                 a sound over my voice is never ended early and my own voice never opens a turn.

No models: a scripted VAD, a scripted Smart Turn and scripted recognisers drive the real TurnDetector, the real
EarlyRead and the real Audio glue (its _vad, _early_step and _turn_readings).
Run: python3 -m unittest tests.test_early_read
"""
import asyncio
import collections
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import audio as A  # noqa: E402
from voice_line import config  # noqa: E402
from voice_line import early_read as ER  # noqa: E402
from voice_line import hearing as K  # noqa: E402
from test_audio_endpoint import ScriptedTurn, ScriptedVad, audio_with  # noqa: E402

WIN = A.E.WIN_SECS
WIN_B = A.E.WIN * 2


class Recognisers:
    """Both recognisers, scripted: every reading is counted with the length of audio it was given."""

    def __init__(self, text="the small boat waited", first_verdict="ok"):
        self.calls, self.text, self.first_verdict = [], text, first_verdict

    def second(self, pcm):
        self.calls.append(("second", len(pcm)))
        return K.Reading("parakeet tdt int8", self.text, -0.1, "read")

    def first(self, pcm, speech_secs):
        self.calls.append(("first", len(pcm)))
        return K.Reading("moonshine base", self.text, -0.2, self.first_verdict)


class Line:
    """The Audio glue on a scripted VAD, Smart Turn and recognisers, with the early reading on."""

    def __init__(self, turn=None, rec=None, read_s=0.2, segment_s=6.0, early_end_s=0.2, prob=0.97):
        self.vad = ScriptedVad()
        self.audio = a = audio_with(self.vad)
        a.det.early_end_secs, a.det.early_end_prob = early_end_s, prob
        a.early = ER.EarlyRead(read_s, segment_s, 0.3)
        a.turn_early = collections.deque()
        a.ended = False
        self.turn = turn or ScriptedTurn(complete=False, prob=0.2)
        self.rec = rec or Recognisers()
        self.window = 0

    async def speak(self, pattern, conf_quiet=0.02):
        """pattern: [(voiced, seconds)]. Each window goes through the detector, then the early reading's step (as feed)."""
        a = self.audio
        with patch.object(A.E, "ENGINE", "moonshine"), patch.object(A, "SMART", self.turn), \
                patch.object(A, "second_candidate", self.rec.second), patch.object(A, "first_candidate", self.rec.first):
            for voiced, secs in pattern:
                for _ in range(int(round(secs / WIN))):
                    self.vad.conf = 0.9 if voiced is True else (conf_quiet if voiced is False else voiced)
                    self.window += 1
                    a.window = self.window
                    for ev in a.det.feed(b"\1\0" * A.E.WIN, self.window * WIN):
                        await a._vad(ev)
                    a._early_step()
                    await asyncio.sleep(0)
            for _ in range(20):                         # let the readings' threads finish
                await asyncio.sleep(0.01)

    async def ended_turn(self):
        """The reader's view of the first ended turn: (readings, how), as _reader gets them."""
        a = self.audio
        audio_bytes, acoustic, t_end, more = a.readings.get_nowait()
        plan = a.turn_early.popleft()
        with patch.object(A.E, "ENGINE", "moonshine"), patch.object(A, "second_candidate", self.rec.second), \
                patch.object(A, "first_candidate", self.rec.first):
            readings, _, how = await a._turn_readings(audio_bytes, round(a.ends[0][2], 3), plan)
        return readings, how, audio_bytes


class Early_reading(unittest.IsolatedAsyncioTestCase):
    async def test_a_pause_starts_the_reading_and_the_end_reuses_it(self):
        line = Line()
        await line.speak([(True, 2.0), (False, 1.0)])
        self.assertEqual(len(line.audio.ends), 1, line.audio.ends)
        # read once, at the pause: what was read is the turn up to early_read_s of silence, not the whole recording
        reads = [n for who, n in line.rec.calls]
        self.assertEqual(len(reads), 2, line.rec.calls)
        readings, how, audio_bytes = await line.ended_turn()
        self.assertEqual(how, "the early reading")
        self.assertEqual(len(line.rec.calls), 2, "the end read nothing again")
        self.assertLess(reads[0], len(audio_bytes))
        self.assertEqual(readings[0].text, "the small boat waited")

    async def test_caller_goes_on_the_early_reading_is_dropped_and_the_whole_turn_is_read(self):
        # 1.5 s, a 0.35 s breath (read at 0.2 s), 1.5 s more, then the end: the reading of the first half is not the turn's
        line = Line()
        await line.speak([(True, 1.5), (False, 0.35), (True, 1.5), (False, 1.0)])
        self.assertEqual(len(line.audio.ends), 1, line.audio.ends)
        first_read = line.rec.calls[0][1]
        readings, how, audio_bytes = await line.ended_turn()
        self.assertEqual(how, "the early reading")          # (the second pause's reading, of the whole turn)
        self.assertGreater(line.rec.calls[-1][1], first_read)
        self.assertGreater(line.rec.calls[-1][1], len(audio_bytes) - int(0.6 * 32000) - 1)

    async def test_a_soft_word_after_the_reading_is_read_with_the_turn(self):
        # after the reading, something reaches 0.4 voice activity (under the turn's 0.5): the turn is read whole at its end
        line = Line(early_end_s=0)
        await line.speak([(True, 1.5), (False, 0.25), (0.4, 0.1), (False, 1.0)])
        self.assertEqual(len(line.audio.ends), 1, line.audio.ends)
        readings, how, audio_bytes = await line.ended_turn()
        self.assertEqual(how, "the whole turn")
        self.assertEqual(line.rec.calls[-1][1], len(audio_bytes))

    async def test_off_the_turn_is_read_at_its_end_as_before(self):
        line = Line(read_s=0, early_end_s=0)
        await line.speak([(True, 2.0), (False, 1.0)])
        self.assertEqual(line.rec.calls, [])
        readings, how, audio_bytes = await line.ended_turn()
        self.assertEqual(how, "the whole turn")
        self.assertEqual([n for _, n in line.rec.calls], [len(audio_bytes)] * 2)

    async def test_a_long_turn_keeps_its_clean_parts_and_reads_only_the_rest(self):
        # 7 s, a 0.3 s pause (read: 7 s, clean, kept when the caller goes on), 3 s more, then the end
        line = Line(early_end_s=0)
        await line.speak([(True, 7.0), (False, 0.3), (True, 3.0), (False, 1.0)])
        readings, how, audio_bytes = await line.ended_turn()
        self.assertEqual(how, "1 kept parts and the early reading")
        self.assertEqual(readings[0].text, "the small boat waited the small boat waited")
        self.assertEqual((readings[0].verdict, readings[1].verdict), ("read", "ok"))
        self.assertLess(line.rec.calls[-1][1], 4.0 * 32000, "the end read only the rest")

    async def test_a_part_read_with_doubt_is_not_kept(self):
        line = Line(early_end_s=0, rec=Recognisers(first_verdict="unsure"))
        await line.speak([(True, 7.0), (False, 0.3), (True, 3.0), (False, 1.0)])
        readings, how, audio_bytes = await line.ended_turn()
        self.assertNotIn("kept", how)
        self.assertGreater(line.rec.calls[-1][1], 9.0 * 32000, "the last reading is of the whole turn")

    async def test_one_reading_at_a_time(self):
        er = ER.EarlyRead(0.2, 0, 0.3)

        class Det:
            open, turn, speech_wins, silence, quiet_confs = True, b"\0" * 64000, 10, 0.25, [0.0] * 8

        class Running:
            def done(self):
                return False
        det = Det()
        s, e, _ = er.step(det)
        er.started(det, s, e, 0.3, Running())
        self.assertIsNone(er.step(det), "the same pause is not read twice")
        det.speech_wins, det.silence = 20, 0.3                 # the caller went on and paused again while it still runs
        self.assertIsNone(er.step(det), "a second reading waits for the first")


class Early_end(unittest.IsolatedAsyncioTestCase):
    async def test_a_sure_short_turn_ends_at_the_early_ask(self):
        line = Line(turn=ScriptedTurn(complete=True, prob=0.99))
        await line.speak([(True, 1.0), (False, 1.0)])
        (window, why, _), = line.audio.ends
        silence = (window - int(round(1.0 / WIN))) * WIN
        self.assertIn("complete early", why)
        self.assertLessEqual(silence, 0.2 + WIN + 1e-6)
        readings, how, _ = await line.ended_turn()
        self.assertEqual(how, "the early reading")

    async def test_a_longer_turn_is_never_ended_early_however_sure(self):
        # (measured: inside a turn of several sentences the model is sure at each sentence's end; past early_end_max_voice_s
        # the 0.5 s ask decides)
        turn = ScriptedTurn(complete=True, prob=0.99)
        line = Line(turn=turn)
        await line.speak([(True, 5.0), (False, 1.0)])
        (window, why, _), = line.audio.ends
        self.assertNotIn("early", why)
        self.assertEqual(turn.asked, 1)
        self.assertGreaterEqual((window - int(round(5.0 / WIN))) * WIN, A.E.PAUSE_SECS - 1e-6)

    async def test_the_voice_limit_counts_callers_stretch_of_talk(self):
        # 3 s ended by the silence wait (the model unsure), the caller goes on 0.3 s later with 1.5 s, then the model is sure:
        # 4.5 s of talk in the stretch, so no early end; after a 2 s gap, a new stretch, the early end is back
        turn = ScriptedTurn(complete=False, prob=0.3)
        line = Line(turn=turn, early_end_s=0.2)
        line.audio.det.early_end_max_voice = 4.0
        await line.speak([(True, 3.0), (False, 0.9)])
        turn.answer = (True, 0.99)
        await line.speak([(True, 1.5), (False, 1.0)])
        self.assertNotIn("early", line.audio.ends[1][1], line.audio.ends)
        await line.speak([(False, 1.5), (True, 1.0), (False, 1.0)])
        self.assertIn("early", line.audio.ends[2][1], line.audio.ends)

    async def test_an_unsure_model_keeps_todays_rule(self):
        for complete, prob in ((True, 0.9), (False, 0.3)):
            line = Line(turn=ScriptedTurn(complete=complete, prob=prob))
            await line.speak([(True, 1.0), (False, 1.0)])
            (window, why, _), = line.audio.ends
            silence = (window - int(round(1.0 / WIN))) * WIN
            self.assertTrue(why.endswith("s of silence"), why)
            self.assertAlmostEqual(silence, 0.6, delta=WIN + 1e-6)

    async def test_a_mid_thought_breath_is_not_cut_by_a_sure_but_not_sure_enough_model(self):
        line = Line(turn=ScriptedTurn(complete=True, prob=0.96))
        await line.speak([(True, 1.0), (False, 0.45), (True, 2.0), (False, 1.0)])
        self.assertEqual(len(line.audio.ends), 1, line.audio.ends)

    async def test_caller_starts_again_while_the_model_thinks(self):
        det = A.E.TurnDetector(vad=ScriptedVad())
        det.vad.conf = 0.9
        for i in range(40):
            det.feed(b"\0\0" * A.E.WIN, i * WIN)
        det.vad.conf = 0.02
        evs = []
        i = 40
        while not evs:
            evs = det.feed(b"\0\0" * A.E.WIN, i * WIN)
            i += 1
        self.assertEqual(evs[0][2], "early")
        det.vad.conf = 0.9
        det.feed(b"\0\0" * A.E.WIN, i * WIN)              # the caller's voice again before the answer
        self.assertIsNone(det.pause_verdict(True, 0.99))

    async def test_my_own_voice_never_opens_a_turn_and_the_model_is_never_asked(self):
        line = Line(turn=ScriptedTurn(complete=True, prob=0.99))
        a = line.audio
        a.det.voice_playing, a.det.vad_on_voice = True, 1.01     # (as on the line: only the gate opens a turn over my voice)
        await line.speak([(True, 3.0), (False, 1.0), (True, 2.0), (False, 1.0)])
        self.assertEqual(a.ends, [])
        self.assertEqual(line.turn.asked, 0)
        self.assertEqual(line.rec.calls, [])

    async def test_a_sound_over_my_voice_the_gate_has_not_confirmed_is_never_ended_or_read_early(self):
        line = Line(turn=ScriptedTurn(complete=True, prob=0.99))
        a = line.audio
        a.by_gate = {"confirmed": False, "cut": False}
        a.det.turn, a.det.pre = b"", b""
        a.det.speech_wins, a.det.silence, a.det.asked, a.det.last_voice_t = 0, 0.0, 0, 0.0
        await line.speak([(True, 1.0), (False, 1.0)])
        (window, why, _), = a.ends
        self.assertNotIn("early", why)                     # ended by the asks and silence of today, then judged as before
        self.assertEqual(line.rec.calls, [], "not read before its end")

    async def test_off_no_early_ask(self):
        line = Line(turn=ScriptedTurn(complete=True, prob=0.99), early_end_s=0)
        await line.speak([(True, 1.0), (False, 1.0)])
        (window, why, _), = line.audio.ends
        self.assertNotIn("early", why)


class Settings(unittest.TestCase):
    def test_the_new_settings_and_todays_rule(self):
        cfg = config.build({}, env={})
        h = cfg.hearing
        self.assertEqual((h.pause_s, h.hold_s, h.fast_prob, h.max_pause_s, h.long_max_pause_s), (0.5, 1.0, 0.95, 0.6, 0.6))
        self.assertGreater(h.early_end_prob, 0.92)        # (above what the endpoint tests' mid-thought pause scores)
        self.assertGreater(h.early_read_s, 0)
        self.assertGreater(h.early_end_s, 0)
        self.assertLessEqual(h.early_end_max_voice_s, cfg.floor.long_turn_s)

    def test_an_older_file_loads_and_each_can_be_switched_off(self):
        cfg = config.build({"hearing": {"pause_s": 0.5, "max_pause_s": 0.6, "fast_prob": 0.95}}, env={})
        self.assertEqual(cfg.hearing.max_pause_s, 0.6)
        cfg = config.build({"hearing": {"early_read_s": 0, "early_end_s": 0}},
                           env={"VOICE_LINE_HEARING_EARLY_END_PROB": "0.99"})
        self.assertEqual((cfg.hearing.early_read_s, cfg.hearing.early_end_s, cfg.hearing.early_end_prob), (0.0, 0.0, 0.99))
        self.assertFalse(ER.EarlyRead(cfg.hearing.early_read_s).on)
        with self.assertRaises(config.ConfigError):
            config.build({"hearing": {"early_read_s": "soon"}}, env={})


if __name__ == "__main__":
    unittest.main()


class Callers_talk_is_never_lost_or_cut_into(unittest.TestCase):
    """(2026-12-04) two regressions the 3 Dec bench showed once the caller's words were read sooner."""

    def gate_audio(self, state, caller_quiet=0, by_gate=None, det_open=False):
        a = object.__new__(A.Audio)
        gate = type("G", (), {"state": state, "caller_quiet": caller_quiet})()
        a.hearing = type("H", (), {"gate": gate})()
        a.det = type("D", (), {"open": det_open})()
        a.by_gate = by_gate
        return a

    def test_a_voice_the_gate_called_callers_before_my_sentence_still_opens_callers_turn(self):
        # the gate said start (nothing of mine sounding); my sentence then went into the mouth before the detector opened
        self.assertFalse(self.gate_audio("caller")._detector_waits_for_gate(audible=True))

    def test_otherwise_the_detector_still_waits_for_the_gate_while_my_voice_may_sound(self):
        self.assertTrue(self.gate_audio("idle")._detector_waits_for_gate(audible=True))
        self.assertTrue(self.gate_audio("ducked")._detector_waits_for_gate(audible=True))
        self.assertTrue(self.gate_audio("caller", caller_quiet=10)._detector_waits_for_gate(audible=True),
                        "the gate no longer hears the caller: my own voice must not open a turn")
        self.assertFalse(self.gate_audio("idle")._detector_waits_for_gate(audible=False))

    def test_the_long_quiet_follows_callers_stretch_of_talk_not_its_last_piece(self):
        from test_core import Sim
        s = Sim(quiet=C_QUIET())
        for _ in range(3):                                  # three pieces of 2 s cut at 0.7 s pauses: one 7 s stretch
            s.feed(A.C.CallerVoiceOn(), 0.7)
            s.feed(A.C.CallerTurnEnd("the small boat waited", evidence={"lexical_uncertain": False, "voice_ended_ago": 0.0},
                                  secs=2.6), 2.0)
        self.assertTrue(s.core.long_turn)
        self.assertEqual(s.core._quiet(), A.C.LONG_TURN_QUIET_S)

    def test_a_short_turn_after_a_real_silence_keeps_the_short_quiet(self):
        from test_core import Sim
        s = Sim(quiet=C_QUIET())
        s.feed(A.C.CallerVoiceOn(), 1.0)
        s.feed(A.C.CallerTurnEnd("one", evidence={"lexical_uncertain": False}, secs=2.6), 2.5)
        s.feed(A.C.CallerVoiceOn(), 5.0)                         # (5 s later: a new stretch)
        s.feed(A.C.CallerTurnEnd("two", evidence={"lexical_uncertain": False}, secs=2.6), 2.5)
        self.assertFalse(s.core.long_turn)


def C_QUIET():
    return A.C.QUIET_AFTER_CALLER_S


class Preroll_runs_on(unittest.TestCase):
    def test_a_turn_that_follows_an_early_end_starts_with_the_audio_just_before_callers_voice(self):
        vad = ScriptedVad()
        det = A.E.TurnDetector(vad=vad)
        det.early_end_secs, det.early_end_prob, det.early_end_max_voice = 0.2, 0.97, 4.0
        n, ends = 0, []

        def feed(conf, k):
            nonlocal n
            for _ in range(k):
                vad.conf = conf
                n += 1
                for ev in det.feed(n.to_bytes(2, "little") * A.E.WIN, n * WIN):     # each window marked with its number
                    if ev[0] == "pause" and ev[2] == "early":
                        end = det.pause_verdict(True, 0.99)
                        if end:
                            ends.append(end)
        feed(0.9, 40)
        feed(0.02, 8)                                           # ended early, at 0.2 s of silence
        self.assertEqual(len(ends), 1)
        feed(0.9, 10)                                           # the caller goes on a window later
        self.assertTrue(det.open)
        marks = [int.from_bytes(det.turn[i:i + 2], "little") for i in range(0, len(det.turn), WIN_B)]
        self.assertEqual(marks, list(range(marks[0], n + 1)), "the pre-roll is the audio just before, with no gap")
        self.assertGreaterEqual(len(marks), int(round(0.4 / WIN)))


class Stretch_opened_by_the_gate(unittest.TestCase):
    def test_a_turn_the_gate_opens_long_after_the_last_one_starts_a_new_stretch(self):
        det = A.E.TurnDetector(vad=ScriptedVad())
        det.stretch_secs, det.last_end_t = 3.5, A.time.monotonic() - 10.0
        a = object.__new__(A.Audio)
        a.det, a.by_gate, a.candidate = det, None, None
        a.hearing = type("H", (), {"gate": type("G", (), {"n": 5})()})()
        a.rx = type("RX", (), {"lost": 0, "restarts": [], "hole_ms": 0.0})()
        a.post = a.emit = a.log = lambda *_: None
        a._partials_reset = lambda: None
        a._open_by_gate(confirmed=True)
        self.assertEqual(det.stretch_secs, 0.0)
