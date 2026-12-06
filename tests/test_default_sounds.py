"""The default state sounds: with no sound file set, the line uses the sounds packaged with it (the retro set), at the levels of the
line it was tuned on; a file of the user's still replaces any of them; the wheel carries them; the generator in
tools/sounds regenerates them; and nothing personal is in them.
Run: python3 -m unittest tests.test_default_sounds"""
import importlib.util
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_line import config  # noqa: E402
from voice_line import working_sound as WS  # noqa: E402
from voice_line import sound_sets as SS  # noqa: E402

SOUNDS = ROOT / "voice_line" / "sounds"
# the mapping: sound name in the plan -> (packaged file, level_db)
DEFAULTS = {"hearing": ("hearing-tick", -17.0), "tool": ("tool-blip", -17.0), "tool_end": ("tool-end-chirp", -20.0),
            "thinking": ("thinking-boop", -20.0), "thinking_1": ("thinking-bubble", -20.0),
            "thinking_2": ("thinking-arpeggio", -20.0)}


def plan(values=None, env=None):
    return WS.plan_of(config.build(values or {}, env=env or {}))


class Defaults(unittest.TestCase):
    def test_no_file_set_means_the_packaged_files_at_the_tuned_levels(self):
        p = plan()
        self.assertEqual([n for n in p.sounds if n in SS.WORKING], list(DEFAULTS))     # (then the event sounds)
        for name, (stem, level) in DEFAULTS.items():
            with self.subTest(name):
                self.assertEqual(p.sounds[name].file, str(SOUNDS / f"{stem}.ogg"))
                self.assertTrue(pathlib.Path(p.sounds[name].file).is_file())
                self.assertEqual(p.sounds[name].level_db, level)

    def test_the_hearing_sound_is_on_by_default(self):
        self.assertTrue(config.build({}, env={}).hearing_sound.on)
        self.assertNotIn("hearing", plan({"hearing_sound": {"on": False}}).sounds)

    def test_the_packaged_sounds_are_not_git_ignored_and_other_audio_still_is(self):
        paths = [f"voice_line/sounds/{s}.ogg" for s, _ in DEFAULTS.values()]
        r = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "--no-index", *paths, "recording.ogg", "voice_line/x.ogg",
                            "voice_line/sounds/extra.wav"], capture_output=True, text=True)
        if r.returncode == 128:
            self.skipTest("not a git checkout")
        self.assertEqual(sorted(r.stdout.split()), ["recording.ogg", "voice_line/sounds/extra.wav", "voice_line/x.ogg"])

    def test_the_packaged_sounds_are_exactly_the_sets_sounds_and_the_defaults_are_retro(self):
        self.assertEqual(sorted(p.name for p in SOUNDS.iterdir()), sorted(f"{s}.ogg" for s in SS.every()))
        self.assertEqual({n: s for n, (s, _) in DEFAULTS.items()}, {n: SS.SETS["retro"][n] for n in DEFAULTS})

    def test_they_decode_and_none_is_taken_for_speech(self):
        """The line's own check at start (working_sound.check_not_speech), for each default at its default level."""
        from voice_line import ears as E
        for name, sound in plan().sounds.items():
            with self.subTest(name):
                x = WS.decode(sound.file)
                self.assertLess(len(x) / WS.RATE, 0.5)
                top, opened = WS.voice_confidence(WS.render(sound, 16000))
                self.assertFalse(opened)
                self.assertLess(top, E.VAD_ON - 0.15)

    def test_they_render_at_their_levels_and_are_not_the_generated_tick(self):
        for name, sound in plan().sounds.items():
            with self.subTest(name):
                y = WS.render(sound)
                self.assertAlmostEqual(20 * np.log10(np.abs(y).max() / 32767), sound.level_db, places=1)
                self.assertFalse(np.allclose(y[:200], WS.render(WS.Sound("x", "tool_sound", "", 0.0, sound.level_db))[:200]))

    def test_the_example_config_shows_the_packaged_names(self):
        text = (ROOT / "voice-line.example.toml").read_text()
        for stem, _ in DEFAULTS.values():
            self.assertIn(f"builtin:{stem}", text)


class UserFilesOverride(unittest.TestCase):
    def test_a_user_file_replaces_one_sound_and_the_rest_stay(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "voice-line.toml"
            f.write_text('[tool_sound]\nfile = "mine.ogg"\nlevel_db = -25.0\n')
            p = WS.plan_of(config.read(f, env={}))
        self.assertEqual((p.sounds["tool"].file, p.sounds["tool"].level_db),
                         (str(pathlib.Path(d).resolve() / "mine.ogg"), -25.0))
        for name in set(DEFAULTS) - {"tool"}:
            self.assertEqual(p.sounds[name].file, str(SOUNDS / f"{DEFAULTS[name][0]}.ogg"), name)

    def test_the_variables_override_too(self):
        p = plan(env={"VOICE_LINE_HEARING_SOUND_FILE": "/x/h.ogg", "VOICE_LINE_TOOL_SOUND_END_FILE": "/x/e.ogg",
                      "VOICE_LINE_THINKING_SOUND_FILE": "/x/t.ogg"})
        self.assertEqual((p.sounds["hearing"].file, p.sounds["tool_end"].file, p.sounds["thinking"].file),
                         ("/x/h.ogg", "/x/e.ogg", "/x/t.ogg"))

    def test_empty_and_steps_turn_the_extras_off_and_an_empty_file_is_the_generated_tick(self):
        p = plan({"tool_sound": {"end_file": ""}, "thinking_sound": {"steps": []}, "hearing_sound": {"file": ""}})
        self.assertEqual([n for n in p.sounds if n in SS.WORKING], ["hearing", "tool", "thinking"])
        self.assertEqual(p.sounds["hearing"].file, "")
        self.assertEqual(p.think_steps, ((0.0, "thinking"),))

    def test_builtin_names_work_in_a_users_own_steps_and_an_unknown_one_is_refused(self):
        p = plan({"thinking_sound": {"steps": [{"after_s": 4.0, "file": "builtin:tool-blip"},
                                                {"after_s": 9.0, "file": "/x/mine.ogg"}]}})
        self.assertEqual(p.sounds["thinking_1"].file, str(SOUNDS / "tool-blip.ogg"))
        self.assertEqual(p.sounds["thinking_2"].file, "/x/mine.ogg")
        for values, key in (({"tool_sound": {"file": "builtin:nope"}}, "tool_sound.file"),
                            ({"tool_sound": {"end_file": "builtin:../tool-blip"}}, "tool_sound.end_file"),
                            ({"thinking_sound": {"steps": [{"after_s": 4.0, "file": "builtin:"}]}},
                             "thinking_sound.steps[1].file")):
            with self.subTest(key):
                with self.assertRaises(WS.SoundError) as e:
                    plan(values)
                self.assertIn(key, str(e.exception))
                self.assertIn("no packaged sound", str(e.exception))

    def test_a_user_file_is_what_the_line_decodes(self):
        with tempfile.TemporaryDirectory() as d:
            mine = pathlib.Path(d) / "mine.ogg"
            shutil.copy(SOUNDS / "thinking-bubble.ogg", mine)
            s = plan({"tool_sound": {"file": str(mine)}}).sounds["tool"]
            np.testing.assert_array_equal(WS.decode(s.file), WS.decode(SOUNDS / "thinking-bubble.ogg"))


class Wheel(unittest.TestCase):
    def test_package_data_names_the_sounds(self):
        data = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["voice_line"]
        self.assertIn("sounds/*.ogg", data)
        self.assertEqual(len(list((ROOT / "voice_line").glob("sounds/*.ogg"))), len(SS.every()))

    @unittest.skipUnless(importlib.util.find_spec("setuptools"), "setuptools is not installed here")
    def test_a_wheel_build_includes_the_sound_files(self):
        import setuptools
        if int(setuptools.__version__.split(".")[0]) < 77:
            self.skipTest("the build needs setuptools 77 or later")
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            src = d / "src"
            shutil.copytree(ROOT / "voice_line", src / "voice_line", ignore=shutil.ignore_patterns("__pycache__"))
            for f in ("pyproject.toml", "README.md", "LICENSE", "NOTICE"):
                shutil.copy(ROOT / f, src / f)
            out = d / "out"
            out.mkdir()
            r = subprocess.run([sys.executable, "-c", "import setuptools.build_meta as b; print(b.build_wheel(%r))" % str(out)],
                               cwd=src, capture_output=True, text=True, timeout=300)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            with zipfile.ZipFile(out / r.stdout.strip().splitlines()[-1]) as z:
                names = set(z.namelist())
                for stem, _ in DEFAULTS.values():
                    self.assertIn(f"voice_line/sounds/{stem}.ogg", names)
                    self.assertEqual(z.read(f"voice_line/sounds/{stem}.ogg"), (SOUNDS / f"{stem}.ogg").read_bytes())


class Generator(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("scipy"), "scipy is not installed here (pip install scipy)")
    def test_the_synthesis_is_deterministic_and_is_what_is_packaged(self):
        spec = importlib.util.spec_from_file_location("make_state_sounds", ROOT / "tools" / "sounds" / "make_state_sounds.py")
        gen = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gen)
        first, second = gen.synthesise(), gen.synthesise()
        self.assertEqual(sorted(first), SS.every())
        for name, x in first.items():
            with self.subTest(name):
                np.testing.assert_array_equal(x, second[name])                      # (seeded: the same every time)
                self.assertEqual(x[0], 0.0)
                self.assertEqual(x[-1], 0.0)
                self.assertAlmostEqual(20 * np.log10(np.abs(x).max()), gen.PEAK_DB, places=2)
                y = WS.decode(SOUNDS / f"{name}.ogg")                              # (the file is the opus encoding of it)
                self.assertLessEqual(abs(len(x) - len(y)), 1)
                n = min(len(x), len(y))
                self.assertGreater(float(np.corrcoef(x[:n], y[:n])[0, 1]), 0.99)


class Nothing_personal(unittest.TestCase):
    PERSONAL = re.compile(rb"/home/|/Users/|working-owner|candidates|\bowner\b|mdad", re.I)

    def test_the_sounds_the_generator_and_the_docs_name_nothing_personal(self):
        files = [*SOUNDS.glob("*.ogg"), ROOT / "tools" / "sounds" / "make_state_sounds.py", ROOT / "docs" / "sounds.md"]
        for f in files:
            with self.subTest(f.name):
                m = self.PERSONAL.search(f.read_bytes())
                self.assertIsNone(m, m and m.group())


if __name__ == "__main__":
    unittest.main()
