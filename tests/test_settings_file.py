"""The user's configuration file edited in place (voice_line/settings_file.py): one setting changed, every comment and other
line kept; a backup before the first change; what an older file lacks or holds that the line no longer knows.
Run: python3 -m unittest tests.test_settings_file"""
import os
import pathlib
import sys
import tempfile
import tomllib
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line import config  # noqa: E402
from voice_line import settings_file as F  # noqa: E402

OLD = """# my line
[session]
provider = "claude"   # the talker's CLI
id = "abc"

[copy]
model = "sonnet"

[orchestra]
clis = [
  "claude",
  "codex",
]
"""


class Edit(unittest.TestCase):
    def test_a_setting_is_replaced_in_place_and_comments_stay(self):
        t = F.set_value(OLD, "copy", "model", "haiku")
        self.assertIn('model = "haiku"', t)
        self.assertIn("# my line", t)
        self.assertIn("# the talker's CLI", t)
        self.assertEqual(tomllib.loads(t)["copy"]["model"], "haiku")

    def test_a_new_setting_goes_into_its_section_and_a_new_section_at_the_end(self):
        t = F.set_value(OLD, "orchestra", "on", True)
        t = F.set_value(t, "line", "caller_name", 'Sam "the" Lee')
        v = tomllib.loads(t)
        self.assertIs(v["orchestra"]["on"], True)
        self.assertEqual(v["orchestra"]["clis"], ["claude", "codex"])
        self.assertEqual(v["line"]["caller_name"], 'Sam "the" Lee')

    def test_a_multi_line_value_is_replaced_whole(self):
        t = F.set_value(OLD, "orchestra", "clis", ["claude"])
        self.assertEqual(tomllib.loads(t)["orchestra"]["clis"], ["claude"])
        self.assertNotIn('"codex"', t)

    def test_tables_and_numbers(self):
        t = F.set_value("", "thinking_sound", "steps", [{"after_s": 8.0, "file": "builtin:x"}])
        t = F.set_value(t, "line", "port", 8899)
        v = tomllib.loads(t)
        self.assertEqual(v["thinking_sound"]["steps"], [{"after_s": 8.0, "file": "builtin:x"}])
        self.assertEqual(v["line"]["port"], 8899)

    def test_a_commented_out_line_is_not_taken_for_the_setting(self):
        t = F.set_value('[copy]\n# model = "x"\n', "copy", "model", "y")
        self.assertEqual(tomllib.loads(t)["copy"]["model"], "y")
        self.assertIn('# model = "x"', t)


class File(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.tmp.name) / "voice-line.toml"

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_first_change_backs_the_file_up_and_the_file_stays_private(self):
        self.path.write_text(OLD)
        f = F.SettingsFile(self.path)
        self.assertFalse(f.set("copy", "model", "sonnet"))             # (unchanged: nothing written, no backup)
        self.assertEqual(list(self.path.parent.glob("*.bak-*")), [])
        self.assertTrue(f.set("copy", "model", "haiku"))
        f.set("orchestra", "on", True)
        f.save()
        backups = list(self.path.parent.glob("voice-line.toml.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), OLD)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(config.read(self.path, env={}).copy.model, "haiku")

    def test_a_missing_file_starts_from_the_annotated_example(self):
        f = F.SettingsFile(self.path)
        f.set("session", "provider", "claude")
        f.save()
        self.assertIn("Every other line shows the default", self.path.read_text())
        self.assertEqual(config.read(self.path, env={}).session.provider, "claude")


class Migration(unittest.TestCase):
    def test_what_an_older_file_lacks_that_decides_how_the_line_works(self):
        missing = F.missing(tomllib.loads(OLD))
        self.assertIn(("orchestra", "on"), missing)
        self.assertIn(("line", "caller_name"), missing)
        self.assertNotIn(("copy", "model"), missing)
        self.assertNotIn(("gate", "vad"), missing)                      # (tuning: the default is meant)

    def test_what_the_line_no_longer_knows_is_named(self):
        unknown = F.unknown({"session": {"provider": "claude", "colour": "red"}, "nosuch": {"a": 1},
                             "floor": {"quiet_after_him_s": 0.3}})
        self.assertIn("session.colour", unknown)
        self.assertIn("[nosuch]", unknown)
        self.assertNotIn("floor.quiet_after_him_s", unknown)            # (an old name still accepted)

    def test_adding_the_missing_ones_writes_their_defaults_after_a_backup(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "line.toml"
            p.write_text(OLD)
            added = F.add_missing(p)
            self.assertIn(("orchestra", "on"), added)
            v = tomllib.loads(p.read_text())
            self.assertIs(v["orchestra"]["on"], False)
            self.assertTrue(list(pathlib.Path(d).glob("line.toml.bak-*")))
            self.assertEqual(F.add_missing(p), [])                       # (idempotent)
            os.chmod(p, 0o600)


if __name__ == "__main__":
    unittest.main()
