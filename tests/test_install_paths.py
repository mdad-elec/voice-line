"""An installed line (pip, pipx, uv: no checkout) finds its configuration in the user's file, and `voice-line init-config`
writes the annotated example there; orchestra mode starts without a session id.
Run: python3 -m unittest tests.test_install_paths"""
import io
import os
import pathlib
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line import cli, config  # noqa: E402


class Install_paths(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp(prefix="vlinst"))
        self.user = self.d / "home" / ".config" / "voice-line" / "voice-line.toml"
        patches = [mock.patch.object(config, "user_file", lambda: self.user),
                   mock.patch.object(config, "ROOT_FILE", self.d / "no-checkout" / "voice-line.toml")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_no_file_anywhere_is_none(self):
        self.assertIsNone(config.find(env={}))

    def test_the_user_file_is_found_last(self):
        self.user.parent.mkdir(parents=True)
        self.user.write_text("[line]\nport = 8999\n")
        self.assertEqual(config.find(env={}), self.user)
        self.assertEqual(config.read(None, env={}).line.port, 8999)
        other = self.d / "other.toml"
        self.assertEqual(config.find(env={"VOICE_LINE_CONFIG": str(other)}), other)     # (the variable still wins)

    def test_init_config_writes_the_example_once(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["init-config"]), 0)
        self.assertEqual(self.user.read_text(), config.example())
        if os.name == "posix":
            self.assertEqual(self.user.stat().st_mode & 0o777, 0o600)
        tomllib.loads(self.user.read_text())
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cli.main(["init-config"]), 1)                              # (never overwritten silently)
        self.assertIn("--force", err.getvalue())
        target = self.d / "elsewhere" / "line.toml"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["--config", str(target), "init-config"]), 0)
        self.assertTrue(target.exists())

    def test_orchestra_mode_needs_no_session_id(self):
        cfg = config.build({"session": {"provider": "claude"}, "copy": {"model": "m"}, "orchestra": {"on": True}}, env={})
        self.assertIsNone(cli.check(cfg))
        cfg = config.build({"session": {"provider": "claude"}, "copy": {"model": "m"}}, env={})
        self.assertIn("session.id", cli.check(cfg))

    def test_session_pick_stands_for_a_fixed_session_id(self):
        cfg = config.build({"session": {"provider": "claude", "pick": "latest"}, "copy": {"model": "m"}}, env={})
        self.assertIsNone(cli.check(cfg))


if __name__ == "__main__":
    unittest.main()
