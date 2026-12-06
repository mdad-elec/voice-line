"""The working sounds: silence when nothing is happening; one short sound when
the caller's words are being read (once per turn); one sound per tool call, when it starts, never stacked; a thinking sound that
repeats while the line thinks and changes over a long think; one sound at a time, never over a voice; each sound a file of
the caller's choosing, read locally, never taken for the caller's voice by the line's own voice detector.
Run: python3 -m unittest tests.test_working_sound"""
import os
import pathlib
import random
import subprocess
import sys
import tempfile
import unittest
import wave
from types import SimpleNamespace

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_line import config  # noqa: E402
from voice_line import working_sound as WS  # noqa: E402

LEN = {"hearing": 0.1, "tool": 0.2, "tool_end": 0.22, "thinking": 0.24, "thinking_1": 0.3, "thinking_2": 0.36}
STEPS = ((0.0, "thinking"), (8.0, "thinking_1"), (20.0, "thinking_2"))


def conductor(**kw):
    return WS.Conductor(kw.pop("lengths", LEN), **{"think_steps": STEPS, "think_every_s": 5.0, **kw})


def run(c, until, dt=0.05, **inputs):
    """Steps a conductor every dt to `until`. Each input is a function of t (quiet defaults to always). -> [(t, act, name)]."""
    f = {"quiet": lambda t: True, "hearing": lambda t: False, "tool_starts": lambda t: 0,
         "tools_running": lambda t: False, "thinking": lambda t: False, **inputs}
    out = []
    for k in range(int(round(until / dt)) + 1):
        t = round(k * dt, 3)
        act = c.step(t, **{n: g(t) for n, g in f.items()})
        if act:
            out.append((t, *act))
    return out


def plays(acts, name=None):
    return [t for t, a, n in acts if a == "play" and (name is None or n == name)]


def between(a, b):
    return lambda t: a <= t < b


def starts(*at):
    return lambda t: sum(1 for x in at if t >= x)


class Silence(unittest.TestCase):
    def test_silence_when_nothing_happens(self):
        self.assertEqual(run(conductor(), 60), [])


class Hearing(unittest.TestCase):
    def test_one_sound_once_per_turn_while_callers_words_are_read(self):
        acts = run(conductor(), 20, hearing=lambda t: 1.0 <= t < 2.5 or 9.0 <= t < 9.4)
        self.assertEqual(plays(acts), [1.0, 9.0])
        self.assertEqual({n for _, _, n in acts}, {"hearing"})

    def test_it_waits_for_the_quiet_after_callers_voice_and_is_dropped_when_stale(self):
        acts = run(conductor(), 10, hearing=between(1.0, 1.5), quiet=lambda t: t >= 1.3)
        self.assertEqual(plays(acts), [1.3])                     # (played after the reading ended: within STALE_S)
        acts = run(conductor(), 10, hearing=between(1.0, 1.5), quiet=lambda t: t >= 1.0 + WS.STALE_S + 0.5)
        self.assertEqual(acts, [])

    def test_no_other_sound_while_callers_words_are_read(self):
        acts = run(conductor(), 6, hearing=between(1.0, 3.0), thinking=lambda t: t >= 0.5, tool_starts=starts(1.5))
        self.assertEqual([n for t, a, n in acts if 1.0 <= t < 3.0], ["hearing"])

    def test_off_means_none(self):
        lengths = {k: v for k, v in LEN.items() if k != "hearing"}
        self.assertEqual(run(conductor(lengths=lengths), 5, hearing=between(1.0, 2.0)), [])


class Tool(unittest.TestCase):
    def test_one_sound_per_tool_call_at_its_start_not_repeated_while_it_runs(self):
        acts = run(conductor(lengths={"tool": 0.2}), 60, tool_starts=starts(1.0), tools_running=between(1.0, 50.0))
        self.assertEqual(acts, [(1.0, "play", "tool")])

    def test_calls_one_after_another_each_get_their_sound(self):
        at = (1.0, 3.0, 4.5, 10.0)
        run_ = lambda t: any(x <= t < x + 0.8 for x in at)
        acts = run(conductor(lengths={"tool": 0.2}), 20, tool_starts=starts(*at), tools_running=run_)
        self.assertEqual(plays(acts, "tool"), list(at))

    def test_calls_that_start_together_play_one_after_another_never_stacked(self):
        c = conductor(lengths={"tool": 0.2}, max_queued=3)
        acts = run(c, 5, tool_starts=starts(1.0, 1.0, 1.0), tools_running=between(1.0, 3.0))
        ts = plays(acts, "tool")
        self.assertEqual(len(ts), 3)
        self.assertTrue(all(b - a >= 0.2 + WS.GAP_S - 1e-9 for a, b in zip(ts, ts[1:])), ts)

    def test_a_burst_beyond_max_queued_is_skipped(self):
        c = conductor(lengths={"tool": 0.2}, max_queued=2)
        acts = run(c, 5, tool_starts=starts(*([1.0] * 7)), tools_running=between(1.0, 3.0))
        self.assertEqual(len(plays(acts, "tool")), 3)            # (one at once, two waiting)
        self.assertEqual(c.skipped, 4)

    def test_a_waiting_sound_is_dropped_when_stale(self):
        acts = run(conductor(lengths={"tool": 0.2}), 10, tool_starts=starts(1.0), quiet=lambda t: t >= 1.0 + WS.STALE_S + 0.5)
        self.assertEqual(acts, [])

    def test_the_end_sound_only_after_a_long_run(self):
        long_ = run(conductor(end_after_s=4.0), 20, tool_starts=starts(1.0), tools_running=between(1.0, 7.0))
        self.assertEqual([(t, n) for t, a, n in long_], [(1.0, "tool"), (7.0, "tool_end")])
        short = run(conductor(end_after_s=4.0), 20, tool_starts=starts(1.0), tools_running=between(1.0, 2.0))
        self.assertEqual([n for _, _, n in short], ["tool"])
        no_end = run(conductor(lengths={"tool": 0.2}), 20, tool_starts=starts(1.0), tools_running=between(1.0, 7.0))
        self.assertEqual([n for _, _, n in no_end], ["tool"])


class Thinking(unittest.TestCase):
    def test_at_once_then_every_every_s(self):
        acts = run(conductor(think_steps=((0.0, "thinking"),)), 14, thinking=between(1.0, 12.0))
        self.assertEqual(plays(acts), [1.0, 6.0, 11.0])

    def test_it_evolves_over_a_long_think(self):
        acts = run(conductor(), 40, thinking=between(0.0, 36.0))
        self.assertEqual([(t, n) for t, a, n in acts],
                         [(0.0, "thinking"), (5.0, "thinking"), (10.0, "thinking_1"), (15.0, "thinking_1"),
                          (20.0, "thinking_2"), (25.0, "thinking_2"), (30.0, "thinking_2"), (35.0, "thinking_2")])

    def test_a_new_piece_of_work_starts_from_the_first_sound(self):
        acts = run(conductor(), 60, thinking=lambda t: 0.0 <= t < 24.0 or 40.0 <= t < 44.0)
        self.assertEqual([n for t, a, n in acts if t >= 40.0], ["thinking"])

    def test_tool_calls_keep_the_works_clock_and_space_the_thinking(self):
        """Work with tool calls inside it is one piece of work: the steps go on counting; after a tool sound the thinking
        sound waits every_s (the end sound does not count: it marks the tool calls' end)."""
        tools = between(9.0, 13.0)
        acts = run(conductor(), 30, thinking=lambda t: 0.0 <= t < 30.0 and not tools(t), tools_running=tools,
                   tool_starts=starts(9.0))
        self.assertEqual([(t, n) for t, a, n in acts],
                         [(0.0, "thinking"), (5.0, "thinking"), (9.0, "tool"), (13.0, "tool_end"), (14.0, "thinking_1"),
                          (19.0, "thinking_1"), (24.0, "thinking_2"), (29.0, "thinking_2")])


class NeverOverAVoiceOneAtATime(unittest.TestCase):
    def test_a_voice_stops_it_at_once_and_a_due_play_waits_for_quiet(self):
        quiet = lambda t: not (2.0 <= t < 5.0)
        acts = run(conductor(lengths={"thinking": 4.0}, think_steps=((0.0, "thinking"),)), 12, thinking=between(1.0, 10.0),
                   quiet=quiet)
        self.assertEqual(acts[:3], [(1.0, "play", "thinking"), (2.0, "stop", "thinking"), (6.0, "play", "thinking")])

    def test_a_play_goes_to_its_end_after_the_work_ends(self):
        c = conductor(lengths={"thinking": 4.0}, think_steps=((0.0, "thinking"),))
        self.assertEqual(c.step(0.0, quiet=True, thinking=True), ("play", "thinking"))
        self.assertIsNone(c.step(0.5, quiet=True, thinking=False))       # (no stop: the sound plays to its end)
        self.assertTrue(c.sounding(3.9))
        self.assertIsNone(c.step(9.0, quiet=True, thinking=False))       # (and no new play)

    def test_random_work_never_overlaps_and_never_sounds_over_a_voice(self):
        rnd = random.Random(7)
        for trial in range(40):
            with self.subTest(trial=trial):
                def spans(n, top=60.0, w=6.0):
                    out = []
                    for _ in range(n):
                        a = rnd.uniform(0, top)
                        out.append((a, a + rnd.uniform(0.1, w)))
                    return lambda t: any(a <= t < b for a, b in out)
                voice, hear, think, tools = spans(6, w=3.0), spans(4, w=1.0), spans(5, w=12.0), spans(4, w=8.0)
                tstarts = sorted(rnd.uniform(0, 60) for _ in range(rnd.randint(0, 20)))
                c = conductor(max_queued=2)
                acts = run(c, 70, quiet=lambda t: not voice(t), hearing=hear, thinking=think, tools_running=tools,
                           tool_starts=starts(*tstarts))
                ends = []
                for t, a, n in acts:
                    if a == "play":
                        self.assertFalse(voice(t), (t, n))
                        self.assertTrue(all(t >= e + WS.GAP_S - 1e-9 for e in ends), (t, n))   # (never stacked)
                        ends.append(t + LEN[n])
                    else:
                        ends[-1] = t                                        # (stopped: by a voice only)
                        self.assertTrue(voice(t), t)
                for t, n in c.plays:                                    # (never over a voice while it sounds)
                    end = next((x for x, a, m in acts if x > t and a == "stop"), t + LEN[n])
                    end = min(end, t + LEN[n])
                    self.assertFalse(any(voice(round(t + k * 0.05, 3)) for k in range(int((end - t) / 0.05))), (t, n))
                self.assertLessEqual(len(plays(acts, "tool")) + c.skipped, len(tstarts))   # (never more than one per call)

    def test_allowed(self):
        clear = dict(floor_open=True, speaking=False, caller_open=False, caller_quiet_s=WS.QUIET_AFTER_CALLER_S)
        self.assertTrue(WS.allowed(**clear))
        for k, v in (("floor_open", False), ("speaking", True), ("caller_open", True), ("caller_quiet_s", 0.0)):
            with self.subTest(k):
                self.assertFalse(WS.allowed(**{**clear, k: v}))


def neutral_wav(path, secs=0.3, rate=44100):
    """A neutral generated test sound (two soft noise ticks), written as a WAV file."""
    x = np.zeros(int(rate * secs), np.float32)
    for at in (0.0, 0.15):
        i = int(rate * at)
        n = int(rate * 0.01)
        x[i:i + n] = np.random.default_rng(int(at * 100)).standard_normal(n) * np.exp(-np.linspace(0, 6, n)) * 0.3
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(np.repeat((x * 32767).astype("<i2"), 2).tobytes())


class Settings(unittest.TestCase):
    def test_the_defaults(self):
        """The defaults are the packaged sounds (tests/test_default_sounds.py has the files): all three states on."""
        p = WS.plan_of(config.build({}, env={}))
        self.assertEqual(list(p.sounds), ["hearing", "tool", "tool_end", "thinking", "thinking_1", "thinking_2",
                                          "sent", "finished", "needs_you", "held", "error"])     # (then the event sounds)
        self.assertEqual({n: s.pitch for n, s in p.sounds.items()}, dict.fromkeys(p.sounds, 0.0))
        self.assertEqual({n: s.level_db for n, s in p.sounds.items()},
                         {"hearing": -17.0, "tool": -17.0, "tool_end": -20.0, "thinking": -20.0, "thinking_1": -20.0,
                          "thinking_2": -20.0, "sent": -22.0, "finished": -20.0, "needs_you": -18.0, "held": -19.0,
                          "error": -18.0})
        self.assertEqual(p.events, ("sent", "finished", "needs_you", "held", "error"))
        self.assertEqual(p.think_steps, ((0.0, "thinking"), (8.0, "thinking_1"), (20.0, "thinking_2")))
        self.assertEqual((p.think_every_s, p.max_queued, p.end_after_s), (5.0, 3, 4.0))

    def test_the_two_sections_alone_load(self):
        """An older configuration that sets only the tool and thinking sections still loads: its files and levels are used,
        the states it does not mention keep their defaults."""
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "voice-line.toml"
            f.write_text('[tool_sound]\nfile = "a.ogg"\nlevel_db = -14.0\n\n'
                         '[thinking_sound]\nfile = "a.ogg"\npitch_semitones = 0.0\nlevel_db = -14.0\nevery_s = 16.0\n')
            p = WS.plan_of(config.read(f, env={}))
        self.assertEqual(p.sounds["tool"].file, str(pathlib.Path(d).resolve() / "a.ogg"))       # (the user's file wins)
        self.assertEqual(p.sounds["thinking"].file, str(pathlib.Path(d).resolve() / "a.ogg"))
        self.assertEqual((p.sounds["tool"].level_db, p.sounds["thinking"].pitch, p.think_every_s), (-14.0, 0.0, 16.0))

    def test_all_three_states_and_the_steps(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "voice-line.toml"
            f.write_text('[hearing_sound]\non = true\nfile = "h.ogg"\nlevel_db = -17.0\n\n'
                         '[tool_sound]\nfile = "t.ogg"\nlevel_db = -17.0\nend_file = "e.ogg"\nend_level_db = -20.0\n'
                         'max_queued = 2\n\n'
                         '[thinking_sound]\nfile = "k.ogg"\npitch_semitones = 0.0\nlevel_db = -20.0\nevery_s = 5.0\n'
                         'steps = [{after_s = 8.0, file = "k1.ogg"}, {after_s = 20, file = "/abs/k2.ogg", level_db = -22.0}]\n')
            p = WS.plan_of(config.read(f, env={}))
        self.assertEqual([n for n in p.sounds if not n.startswith(("sent", "finished", "needs", "held", "error"))],
                         ["hearing", "tool", "tool_end", "thinking", "thinking_1", "thinking_2"])
        self.assertEqual(p.think_steps, ((0.0, "thinking"), (8.0, "thinking_1"), (20.0, "thinking_2")))
        self.assertEqual(p.sounds["thinking_1"].file, str(pathlib.Path(d).resolve() / "k1.ogg"))   # (relative to the file's folder)
        self.assertEqual((p.sounds["thinking_1"].level_db, p.sounds["thinking_2"].level_db), (-20.0, -22.0))
        self.assertEqual((p.sounds["tool_end"].level_db, p.max_queued, p.think_every_s), (-20.0, 2, 5.0))
        self.assertEqual(p.sounds["tool_end"].keys(), ("tool_sound.end_file", "tool_sound.end_level_db"))
        self.assertEqual(p.sounds["thinking_2"].keys(), ("thinking_sound.steps[2].file", "thinking_sound.steps[2].level_db"))

    def test_steps_from_the_environment(self):
        cfg = config.build({}, env={"VOICE_LINE_THINKING_SOUND_STEPS": '[{"after_s": 8, "file": "/x/b.ogg"}]'})
        self.assertEqual(WS.plan_of(cfg).think_steps, ((0.0, "thinking"), (8.0, "thinking_1")))

    def test_a_bad_step_is_refused_by_name(self):
        for steps, why in (([{"file": "a.ogg"}], "after_s"), ([{"after_s": 8.0}], "file is required"),
                           ([{"after_s": 8.0, "file": "a"}, {"after_s": 5.0, "file": "b"}], "steps[2]: after_s"),
                           ([{"after_s": 8.0, "file": "a", "loud": 1}], "unknown key loud"),
                           ([{"after_s": 8.0, "file": "a", "level_db": "x"}], "level_db must be a number"),
                           ([{"after_s": i + 1.0, "file": "a"} for i in range(WS.MAX_STEPS + 1)], "at most")):
            with self.subTest(why):
                with self.assertRaises(WS.SoundError) as e:
                    WS.plan_of(config.build({"thinking_sound": {"steps": steps}}, env={}))
                self.assertIn(why, str(e.exception))
                self.assertIn("thinking_sound.steps", str(e.exception))

    def test_each_sound_has_its_own_pid_on_the_pages_path(self):
        self.assertEqual([WS.pid(n) for n in WS.names()], [WS.PID0 + i for i in range(len(WS.names()))])
        self.assertLessEqual(4 + WS.MAX_STEPS, 32)                       # (the page takes PID0 .. PID0 + 31)


class Sound(unittest.TestCase):
    def test_the_generated_default_is_a_soft_tick_no_tone(self):
        x = WS.tick(48000)
        spec = np.abs(np.fft.rfft(x, 48000)) ** 2
        f = np.fft.rfftfreq(48000, 1 / 48000)
        self.assertGreater(spec[(f >= WS.TICK_LO) & (f <= WS.TICK_HI)].sum() / spec.sum(), 0.95)
        peak = spec.max() / spec[(f >= WS.TICK_LO) & (f <= WS.TICK_HI)].mean()
        self.assertLess(peak, 50)                               # (no single tone stands out: not a chime)
        self.assertAlmostEqual(20 * np.log10(np.abs(WS.sample("tool")).max() / 32767), WS.plan().sounds["tool"].level_db,
                               places=1)

    def test_the_level_is_per_sound(self):
        for lvl in (-30.0, -17.0):
            y = WS.render(WS.Sound("x", "tool_sound", "", 0.0, lvl))
            self.assertAlmostEqual(20 * np.log10(np.abs(y).max() / 32767), lvl, places=1)

    def test_lower_is_slower_as_a_tape(self):
        x = np.sin(2 * np.pi * 4000 * np.arange(48000) / 48000).astype(np.float32)
        y = WS.pitched(x, -5)
        self.assertAlmostEqual(len(y) / len(x), 2 ** (5 / 12), places=3)
        f = np.fft.rfftfreq(len(y), 1 / 48000)[np.argmax(np.abs(np.fft.rfft(y)))]
        self.assertAlmostEqual(f, 4000 * 2 ** (-5 / 12), delta=2)

    def test_a_phone_speaker_plays_them(self):
        """A phone's own speaker hardly plays under 300-400 Hz (modelled as a 400 Hz high-pass of 24 dB per octave): the
        sounds keep their level through it."""
        for name in WS.names():
            x = WS.sample(name).astype(float) / 32767
            X = np.fft.rfft(x)
            f = np.fft.rfftfreq(len(x), 1 / 48000)
            y = np.fft.irfft(X * np.minimum(1, (np.maximum(f, 1) / 400) ** 4), len(x))
            self.assertGreater(20 * np.log10(np.abs(y).max()), WS.plan().sounds[name].level_db - 2, name)


class NotHeardAsSpeech(unittest.TestCase):
    """What lets the sounds reach the microphone at all: the line's own voice detector (Silero, through the turn detector
    that opens the caller's turn) neither opens a turn on them nor scores them as voice, at their level and well above it, alone and
    over a quiet room. The line checks every configured sound the same way at start (and refuses to start otherwise)."""

    def test_no_turn_opens_on_them(self):
        from voice_line import ears as E
        rng = np.random.default_rng(3)
        for pitch in (0.0, -5.0):
            x = WS.pitched(WS.tick(16000), pitch)
            for level in (-40.0, -30.0, -10.0):
                for room in (0.0, 10 ** (-60 / 20)):
                    with self.subTest(pitch=pitch, level=level, room=room):
                        y = x / np.abs(x).max() * 10 ** (level / 20)
                        y = np.tile(np.concatenate([y, np.zeros(8000, np.float32)]), 6)
                        y = y + room * rng.standard_normal(len(y)).astype(np.float32)
                        top, opened = WS.voice_confidence((np.clip(y, -1, 1) * 32767).astype("<i2"))
                        self.assertFalse(opened)
                        self.assertLess(top, E.VAD_ON - 0.15)

    def test_the_start_check(self):
        tops = WS.load(check=True)
        self.assertEqual(set(tops), {"hearing", "tool", "tool_end", "thinking", "thinking_1", "thinking_2",
                                     "sent", "finished", "needs_you", "held", "error"})
        self.assertTrue(all(t < 0.5 for t in tops.values()), tops)


class SoundFiles(unittest.TestCase):
    def test_a_file_is_read_locally_to_mono_48k(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "tick.wav"
            neutral_wav(p)
            x = WS.decode(p)
            self.assertAlmostEqual(len(x) / 48000, 0.3, delta=0.01)
            self.assertGreater(np.abs(x).max(), 0.1)

    def test_a_missing_unreadable_or_silent_file_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "notes.ogg").write_text("not a sound")
            with wave.open(str(d / "quiet.wav"), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
                w.writeframes(bytes(3200))
            for name, why in (("missing.ogg", "no such file"), ("notes.ogg", "not a sound"), ("quiet.wav", "silent")):
                with self.subTest(name):
                    with self.assertRaises(WS.SoundError) as e:
                        WS.decode(d / name, key="thinking_sound.steps[1].file")
                    self.assertIn(why, str(e.exception))
                    self.assertIn("thinking_sound.steps[1].file", str(e.exception))

    def _serve(self, d, extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("VOICE_LINE_")}
        (d / "key").write_text("a-test-key\n")
        (d / "door").mkdir(exist_ok=True)
        (d / "none.toml").write_text("")
        env.update({"PYTHONPATH": str(ROOT), "VOICE_LINE_CONFIG": str(d / "none.toml"), "VOICE_LINE_LINE_PORT": "1",
                    "VOICE_LINE_LINE_KEY_FILE": str(d / "key"), "VOICE_LINE_LINE_STATE_DIR": str(d / "state"),
                    "VOICE_LINE_LINE_NO_AUDIO": "1", "VOICE_LINE_TEST_DOOR_DIR": str(d / "door"),
                    "VOICE_LINE_TEST_TALKER_COMMAND": "true", **extra})
        return subprocess.run([sys.executable, "-m", "voice_line", "serve"], env=env, cwd=d, capture_output=True, text=True,
                              timeout=60)

    def test_the_line_will_not_start_on_a_bad_file(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            for extra, why in (({"VOICE_LINE_TOOL_SOUND_FILE": str(d / "missing.ogg")}, "tool_sound.file: no such file"),
                               ({"VOICE_LINE_THINKING_SOUND_STEPS": '[{"after_s": 8, "file": "%s"}]' % (d / "m.ogg")},
                                "thinking_sound.steps[1].file: no such file"),
                               ({"VOICE_LINE_HEARING_SOUND_ON": "1", "VOICE_LINE_HEARING_SOUND_FILE": str(d / "h.ogg")},
                                "hearing_sound.file: no such file"),
                               ({"VOICE_LINE_TOOL_SOUND_END_FILE": str(d / "e.ogg")}, "tool_sound.end_file: no such file")):
                with self.subTest(why):
                    r = self._serve(d, extra)
                    self.assertEqual(r.returncode, 78)
                    self.assertIn(why, r.stderr)


class Leg(unittest.IsolatedAsyncioTestCase):
    """rtc.Voice: one play of a working sound, only in frames with no voice; a sentence takes the track at once; stop fades."""

    def voice(self):
        from voice_line import rtc
        return rtc.Voice(SimpleNamespace(send=lambda m: None))

    async def test_one_play_to_its_end_then_silence(self):
        v = self.voice()
        v.working.play("tool")
        n = len(WS.sample("tool"))
        got = []
        for _ in range(n // 960 + 3):
            got.append((await v.recv()).to_ndarray().reshape(-1))
        x = np.concatenate(got)
        self.assertGreater(np.abs(x[:n]).max(), 100)
        self.assertTrue(np.all(x[n + 960:] == 0))               # (once: it does not loop)

    async def test_a_sentence_takes_the_track_at_once(self):
        v = self.voice()
        v.working.play("thinking")
        await v.recv()
        v.push(10, 1, True, 48000, np.full(960, 5000, dtype="<i2").tobytes())
        np.testing.assert_array_equal((await v.recv()).to_ndarray(), 5000)
        self.assertTrue(np.all((await v.recv()).to_ndarray() == 0))

    async def test_stop_fades_and_a_new_play_replaces_the_old(self):
        v = self.voice()
        v.working.play("thinking")
        await v.recv()
        v.working.stop()
        fade = (await v.recv()).to_ndarray().reshape(-1).astype(float)
        self.assertLess(abs(fade[-1]), 5)
        self.assertTrue(np.all((await v.recv()).to_ndarray() == 0))
        v.working.play("tool")
        self.assertIs(v.working.cur, v.working.samples["tool"])

    async def test_a_sound_not_configured_plays_nothing(self):
        one = WS.OneShot(samples={})
        one.play("tool")
        self.assertIsNone(one.take(960))


if __name__ == "__main__":
    unittest.main()
