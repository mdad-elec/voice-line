"""The setup's self-test (voice_line/selftest.py): a throwaway headless session; a queued message and a steered one, each
confirmed by the CLI's own replay. A stand-in CLI (tests/fake_claude_selftest.py). Run: python3 -m unittest tests.test_selftest"""
import os
import pathlib
import sys
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line import selftest  # noqa: E402

FAKE = [sys.executable, str(HERE / "fake_claude_selftest.py")]


class Selftest(unittest.TestCase):
    def test_both_messages_are_confirmed(self):
        ok, lines = selftest.run(FAKE, "haiku", timeout=20, first_wait=0.2)
        self.assertTrue(ok, lines)
        self.assertTrue(any("queued" in x and "confirmed" in x for x in lines), lines)
        self.assertTrue(any("steered" in x and "confirmed" in x for x in lines), lines)

    def test_a_message_never_taken_in_fails_the_test(self):
        with mock.patch.dict(os.environ, {"FAKE_DROP": "steer"}):
            ok, lines = selftest.run(FAKE, "haiku", timeout=3, first_wait=0.2)
        self.assertFalse(ok)
        self.assertTrue(any("steered" in x and "not confirmed" in x for x in lines), lines)

    def test_the_command_is_a_throwaway_session_on_the_given_model(self):
        argv = selftest.command("/bin/claude", "haiku")
        for flag in ("--replay-user-messages", "--no-session-persistence", "--input-format", "--model"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")


if __name__ == "__main__":
    unittest.main()
