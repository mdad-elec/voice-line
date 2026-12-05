"""A Codex turn that died unspoken is run once more; if the copy had already saved the caller's words, they are not sent again.

Before the retry the copy's saved session is read (bounded, on the copy's own reader thread): when its last message from
the caller already holds the words, the turn is resumed with providers.codex.RETRY_NOTE instead, so the caller's message is in its history once.
When they were not saved, or the saved session cannot be read, the words are sent again as before.
Run: python3 -m unittest discover -s tests -p 'test_retry_saved.py'"""
import json
import os
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
from voice_line.providers import codex  # noqa: E402
from test_talker import wait  # noqa: E402
from test_turn_dies import Fake_codex  # noqa: E402

WORDS = "[voice line · as heard · 10:00:00Z]\nthe weather is mild today"


class Retry_after_saved_words(Fake_codex):
    def setUp(self):
        super().setUp()
        self.sessions = self.d / "sessions"
        os.environ["FAKE_CODEX_SESSIONS"] = str(self.sessions)
        self.old_root, codex.SESSIONS = codex.SESSIONS, self.sessions

    def tearDown(self):
        codex.SESSIONS = self.old_root
        super().tearDown()

    def history(self):
        f = next(self.sessions.glob("*/*/*/rollout-*-copy-1.jsonl"))
        rows = [json.loads(x)["payload"] for x in f.read_text().splitlines()]
        return [(r["role"], r["content"][0]["text"]) for r in rows]

    def test_words_saved_before_the_death_are_not_sent_again(self):
        t = self.talker(["diesaved", "ok"])
        t.send(WORDS)
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual(self.ends, ["success"])
        self.assertEqual(self.said, ["It is a calm day."])
        self.assertEqual([x for x in self.history() if x[0] == "user"], [("user", WORDS), ("user", codex.RETRY_NOTE)])
        self.assertEqual(self.runs()[1][-1], codex.RETRY_NOTE)
        self.assertEqual(self.runs()[1][:3], ["exec", "resume", "copy-1"])

    def test_words_not_saved_are_sent_once_more(self):
        t = self.talker(["die", "ok"])
        t.send(WORDS)
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual((self.ends, self.said), (["success"], ["It is a calm day."]))
        self.assertEqual([x for x in self.history() if x[0] == "user"], [("user", WORDS)])
        self.assertEqual(self.runs()[1][-1], WORDS)

    def test_an_unreadable_saved_session_falls_back_to_sending_the_words_again(self):
        t = self.talker(["diesaved", "ok"])
        os.environ["FAKE_CODEX_UNREADABLE"] = "1"
        t.send(WORDS)
        self.assertTrue(wait(lambda: self.ends))
        f = next(self.sessions.glob("*/*/*/rollout-*-copy-1.jsonl"))
        f.chmod(0o600)
        self.assertEqual((self.ends, self.said), (["success"], ["It is a calm day."]))
        self.assertEqual(self.runs()[1][-1], WORDS)


if __name__ == "__main__":
    unittest.main()
