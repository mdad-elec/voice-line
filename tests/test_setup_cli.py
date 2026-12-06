"""The setup and doctor commands on the voice-line command line, and an older configuration file told what it lacks when it
is loaded (check-config, the line's start). Run: python3 -m unittest tests.test_setup_cli"""
import contextlib
import io
import pathlib
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from voice_line import cli  # noqa: E402
from voice_line import config  # noqa: E402
from voice_line import doctor  # noqa: E402
from voice_line import wizard  # noqa: E402
from fake_machine import FakeMachine  # noqa: E402

OLD = '[session]\nprovider = "claude"\nid = "abc"\n[copy]\nmodel = "sonnet"\n'


class Commands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.f = self.d / "voice-line.toml"

    def tearDown(self):
        self.tmp.cleanup()

    def test_an_older_file_is_told_what_it_lacks_by_check_config(self):
        self.f.write_text(OLD)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            cli.main(["--config", str(self.f), "check-config"])
        self.assertIn("not in your file: orchestra.on", err.getvalue())
        self.assertIn("voice-line doctor --fix", err.getvalue())
        self.assertEqual(config.read(self.f, env={}).lacking, ["orchestra.on", "line.caller_name", "handoff.attest"])

    def test_setup_with_an_answers_file_writes_the_configuration(self):
        answers = self.d / "answers.toml"
        answers.write_text('[answers]\nname = "Sam"\nprovider = "claude"\nmodel = "haiku"\n')
        fake = FakeMachine(self.d / "home", installed={"claude": "2.1.337"})      # (never the real machine's CLIs)
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(wizard, "Machine", lambda: fake):
            code = cli.main(["--config", str(self.f), "setup", "--answers", str(answers), "--steps", "name,talker"])
        self.assertEqual(code, 0)
        v = tomllib.loads(self.f.read_text())
        self.assertEqual((v["line"]["caller_name"], v["copy"]["model"]), ("Sam", "haiku"))

    def test_setup_does_not_need_a_loadable_configuration(self):
        self.f.write_text(OLD + '[speech]\ncolour = "blue"\n')      # (config.load would refuse it; setup reads it raw)
        with mock.patch.object(wizard, "main", return_value=0) as m:
            self.assertEqual(cli.main(["--config", str(self.f), "setup", "--yes"]), 0)
        m.assert_called_once()

    def test_doctor_runs_and_fix_is_passed_on(self):
        self.f.write_text(OLD)
        with mock.patch.object(doctor, "run", return_value=1) as m:
            self.assertEqual(cli.main(["--config", str(self.f), "doctor", "--fix"]), 1)
        self.assertTrue(m.call_args.kwargs["fix"])


if __name__ == "__main__":
    unittest.main()
