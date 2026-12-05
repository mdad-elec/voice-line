"""deploy/windows (these checks read the files only; a real call on Windows is in deploy/windows/README.md). The start script runs the installed package
with the one configuration file, names only settings that exist, uses the test hooks only in its audio test, and holds no
concrete local address."""
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_line import config  # noqa: E402

WIN = ROOT / "deploy" / "windows"


class Start_script(unittest.TestCase):
    def setUp(self):
        self.text = (WIN / "Start-VoiceLine.ps1").read_text()

    def test_every_variable_it_sets_is_a_setting(self):
        known = {config.env_name(s, k) for s, keys in config.SECTIONS.items() for k in keys}
        used = set(re.findall(r"\bVOICE_LINE_[A-Z_]+", self.text))
        self.assertTrue(used)
        self.assertEqual(used - known, set())
        self.assertNotRegex(self.text, r"\b(L|LAB|J)_[A-Z0-9_]+\s*=")

    def test_both_processes_run_the_package_with_the_configuration(self):
        self.assertIn("'-m', 'voice_line'", self.text)
        self.assertIn("@('serve', 'rtc')", self.text)
        self.assertIn("PYTHONUTF8", self.text)
        self.assertNotIn("l_server.py", self.text)

    def test_a_child_that_exits_reports_its_exit_code(self):
        """Seen on Windows 11: a process from Start-Process -PassThru whose handle was never read has an empty ExitCode,
        so the script said "exited with ;". Reading .Handle right after the start keeps the code."""
        start = self.text.index("Start-Process -FilePath $Python")
        self.assertRegex(self.text[start:start + 600], r"\$null = \$child\.Handle")

    def test_the_test_hooks_only_in_the_audio_test(self):
        serve, audio = self.text.split("} else {", 1)[0], self.text.split("} else {", 1)[1]
        self.assertNotIn("VOICE_LINE_TEST_", serve)
        self.assertIn("VOICE_LINE_TEST_TALKER_COMMAND", audio)
        self.assertIn("VOICE_LINE_RTC_MODE = 'loopback'", audio)


class No_local_details(unittest.TestCase):
    def test_no_concrete_address_or_home_folder(self):
        for p in WIN.iterdir():
            text = p.read_text()
            hits = [ip for ip in re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text) if ip != "127.0.0.1"]
            self.assertEqual(hits, [], p.name)
            self.assertNotRegex(text, r"C:\\Users\\[A-Za-z]", p.name)


if __name__ == "__main__":
    unittest.main()
