"""The one configuration file: typed, validated, unknown keys refused by name, overrides by VOICE_LINE_<SECTION>_<KEY>,
secrets masked when printed, and the committed example and migration table generated from the declared settings."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from voice_line import config  # noqa: E402


class Loader(unittest.TestCase):
    def test_the_defaults_are_todays_values(self):
        cfg = config.build({}, env={})
        self.assertEqual(cfg.line.port, 8820)
        self.assertEqual(cfg.hearing.max_pause_s, 0.6)
        self.assertEqual(cfg.hearing.max_turn_s, 28.0)
        self.assertEqual(cfg.gate.near_slow_wins, 20)
        self.assertEqual(cfg.speech.threads, 1)
        self.assertIs(cfg.models.offline, True)
        self.assertEqual((cfg.copy.silent_turn_s, cfg.copy.turn_end_wait_s, cfg.copy.saved_check_s), (180.0, 5.0, 2.0))

    def test_an_unknown_key_is_refused_by_name(self):
        with self.assertRaises(config.ConfigError) as e:
            config.build({"copy": {"modle": "m"}}, env={})
        self.assertIn("copy.modle", str(e.exception))
        with self.assertRaises(config.ConfigError) as e:
            config.build({"talker": {}}, env={})
        self.assertIn("[talker]", str(e.exception))

    def test_an_unknown_variable_is_refused_by_name(self):
        with self.assertRaises(config.ConfigError) as e:
            config.build({}, env={"VOICE_LINE_LINE_PROT": "1"})
        self.assertIn("VOICE_LINE_LINE_PROT", str(e.exception))
        config.build({}, env={"VOICE_LINE_CONFIG": "x.toml"})       # (the file's own variable is not a setting)
        config.build({}, env={"VOICE_LINE_REAL_STORES": ""})        # (test opt-in variable is not a setting)
        config.build({}, env={"VOICE_LINE_REAL_STORES": "1"})

    def test_a_value_of_the_wrong_type_is_refused_by_name(self):
        with self.assertRaises(config.ConfigError) as e:
            config.build({"line": {"port": "eighty"}}, env={})
        self.assertIn("line.port", str(e.exception))
        with self.assertRaises(config.ConfigError) as e:
            config.build({"session": {"provider": "other"}}, env={})
        self.assertIn("session.provider", str(e.exception))

    def test_a_variable_overrides_the_file_and_is_typed(self):
        cfg = config.build({"line": {"port": 9000}}, env={"VOICE_LINE_LINE_PORT": "9100", "VOICE_LINE_LINE_NO_AUDIO": "1",
                                                          "VOICE_LINE_RTC_TURN_URLS": "turn:a,turn:b"})
        self.assertEqual(cfg.line.port, 9100)
        self.assertIs(cfg.line.no_audio, True)
        self.assertEqual(cfg.rtc.turn_urls, ["turn:a", "turn:b"])

    def test_relative_paths_are_taken_from_the_files_folder(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "voice-line.toml"
            f.write_text('[line]\nstate_dir = "state"\nkey_file = "~/k"\n')
            cfg = config.read(f, env={})
        self.assertEqual(cfg.line.state_dir, str(pathlib.Path(d).resolve() / "state"))  # (/var is /private/var on macOS)
        self.assertEqual(cfg.line.key_file, str(pathlib.Path.home() / "k"))

    def test_the_file_is_found_by_its_variable(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "elsewhere.toml"
            f.write_text("[line]\nport = 8999\n")
            self.assertEqual(config.read(None, env={"VOICE_LINE_CONFIG": str(f)}).line.port, 8999)

    def test_an_unusable_file_exits_78_with_one_message(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "voice-line.toml"
            f.write_text("[line]\nprot = 1\n")
            env = {k: v for k, v in os.environ.items() if not k.startswith("VOICE_LINE_")}
            r = subprocess.run([sys.executable, "-m", "voice_line", "--config", str(f), "check-config"], cwd=d,
                               env={**env, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, config.EX_CONFIG, r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertIn("line.prot", r.stderr)


class Printed(unittest.TestCase):
    def test_check_config_masks_the_secrets(self):
        cfg = config.build({"line": {"key_command": "print-the-key"}, "session": {"id": "a-session-id"},
                            "rtc": {"turn_secret_command": "print-the-secret"}}, env={})
        text = config.render(cfg)
        for secret in ("print-the-key", "a-session-id", "print-the-secret"):
            self.assertNotIn(secret, text)
        self.assertIn('key_command = "<set>"', text)

    def test_the_committed_example_is_the_declared_settings(self):
        self.assertEqual((ROOT / "voice-line.example.toml").read_text(), config.example(),
                         "run python tools/config_docs.py")

    def test_the_example_is_a_valid_configuration(self):
        import tomllib
        config.build(tomllib.loads((ROOT / "voice-line.example.toml").read_text()), env={})

    def test_every_setting_has_a_meaning(self):
        for section, title, keys in config.SCHEMA:
            self.assertTrue(title)
            for key, s in keys.items():
                self.assertTrue(s.help.strip(), f"{section}.{key}")


class OneReader(unittest.TestCase):
    def test_no_module_reads_the_environment_for_a_setting(self):
        hits = []
        for p in (ROOT / "voice_line").rglob("*.py"):
            if p.name == "config.py":
                continue
            for n, line in enumerate(p.read_text().splitlines(), 1):
                if "os.environ" in line or "os.getenv" in line:
                    hits.append(f"{p.relative_to(ROOT)}:{n}")
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()


class OldNames(unittest.TestCase):
    """floor.quiet_after_him_s was renamed floor.quiet_after_caller_s: the old name still works, with a note; both is an error."""

    def test_the_new_name(self):
        cfg = config.build({"floor": {"quiet_after_caller_s": 0.5}}, env={})
        self.assertEqual(cfg.floor.quiet_after_caller_s, 0.5)
        self.assertEqual(cfg.deprecated, [])

    def test_the_old_name_is_accepted_with_a_note(self):
        cfg = config.build({"floor": {"quiet_after_him_s": 0.4}}, env={})
        self.assertEqual(cfg.floor.quiet_after_caller_s, 0.4)
        self.assertEqual(len(cfg.deprecated), 1)
        self.assertIn("floor.quiet_after_him_s is the old name of floor.quiet_after_caller_s", cfg.deprecated[0])
        env = config.build({}, env={"VOICE_LINE_FLOOR_QUIET_AFTER_HIM_S": "0.7"})
        self.assertEqual(env.floor.quiet_after_caller_s, 0.7)
        self.assertIn("VOICE_LINE_FLOOR_QUIET_AFTER_CALLER_S", env.deprecated[0])

    def test_both_names_is_an_error_naming_both(self):
        with self.assertRaises(config.ConfigError) as e:
            config.build({"floor": {"quiet_after_him_s": 0.4, "quiet_after_caller_s": 0.5}}, env={})
        self.assertIn("floor.quiet_after_him_s", str(e.exception))
        self.assertIn("floor.quiet_after_caller_s", str(e.exception))
        with self.assertRaises(config.ConfigError):
            config.build({}, env={"VOICE_LINE_FLOOR_QUIET_AFTER_HIM_S": "1", "VOICE_LINE_FLOOR_QUIET_AFTER_CALLER_S": "2"})

    def test_check_config_prints_the_note(self):
        import contextlib
        import io
        import tempfile
        from voice_line import cli
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "voice-line.toml"
            f.write_text("[floor]\nquiet_after_him_s = 0.4\n")
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                cli.main(["--config", str(f), "check-config"])
            self.assertIn("deprecated: ", err.getvalue())
            self.assertIn("quiet_after_caller_s", err.getvalue())
