"""voice-line sounds: the sets listed with the sound of every state (the one in use marked), and a preview that plays each
at the level the line would play it, on a stand-in machine. Run: python3 -m unittest tests.test_sounds_cli"""
import contextlib
import io
import pathlib
import sys
import tempfile
import unittest
import wave
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from voice_line import cli  # noqa: E402
from voice_line import config  # noqa: E402
from voice_line import sound_sets as SS  # noqa: E402
from voice_line import sounds_cmd  # noqa: E402
from fake_machine import FakeMachine  # noqa: E402


class Player(FakeMachine):
    """Keeps each preview's peak (the WAV is gone once play returns)."""
    def __init__(self, home):
        super().__init__(home)
        self.peaks = []

    def play(self, path):
        import numpy as np
        with wave.open(str(path)) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), "<i2")
        self.peaks.append(20 * np.log10(np.abs(x).max() / 32767))
        return super().play(path)


class Listing(unittest.TestCase):
    def test_every_set_and_state_is_listed_and_the_one_in_use_marked(self):
        out = []
        sounds_cmd.listing(config.build({"sounds": {"set": "warm"}}, env={}), out.append)
        text = "\n".join(out)
        for name in SS.SETS:
            self.assertIn(name, text)
        self.assertIn("* warm", text)
        for state in SS.STATES:
            self.assertIn(state, text)
        self.assertIn("warm-needs-you", text)


class Preview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.m = Player(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_set_is_played_state_by_state_at_the_lines_levels(self):
        cfg = config.build({"event_sound": {"held_level_db": -25.0}}, env={})
        n = sounds_cmd.preview(cfg, "minimal", None, self.m, out=lambda *a: None, sleep=lambda s: None)
        self.assertEqual(n, len(self.m.peaks))
        self.assertEqual(n, len(SS.STATES))
        held = SS.STATES.index("held")
        self.assertAlmostEqual(self.m.peaks[held], -25.0, places=1)

    def test_one_state_only_and_an_unknown_one_is_refused(self):
        cfg = config.build({}, env={})
        self.assertEqual(sounds_cmd.preview(cfg, None, ["error"], self.m, out=lambda *a: None, sleep=lambda s: None), 1)
        with self.assertRaises(SystemExit):
            sounds_cmd.preview(cfg, None, ["lunch"], self.m, out=lambda *a: None, sleep=lambda s: None)


class Command(unittest.TestCase):
    def test_the_command_lists_and_plays(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "voice-line.toml"
            f.write_text('[session]\nprovider = "claude"\n[copy]\nmodel = "haiku"\n')
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["--config", str(f), "sounds"]), 0)
            self.assertIn("* retro", out.getvalue())
            with mock.patch.object(sounds_cmd, "preview", return_value=3) as p, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["--config", str(f), "sounds", "--play", "--set", "warm", "--state", "held,error"]),
                                 0)
            self.assertEqual(p.call_args.args[1:3], ("warm", ["held", "error"]))


if __name__ == "__main__":
    unittest.main()
