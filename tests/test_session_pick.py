"""The working session found by a selector instead of a fixed id that goes stale (voice_line/pick.py): a program that wraps
Claude Code (a gateway, say) starts a new session under a new id whenever it restarts its own. session.id, when set, is
the fixed override. Synthetic records only. Run: python3 -m unittest tests.test_session_pick"""
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line import config  # noqa: E402
from voice_line import pick as P  # noqa: E402

A = "00000000-0000-4000-8000-00000000000a"
B = "00000000-0000-4000-8000-00000000000b"
C = "00000000-0000-4000-8000-00000000000c"


class Pick(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.projects = pathlib.Path(self.tmp.name) / "projects"
        self.work = "/srv/work/.gateway/workspace"
        self.t = time.time() - 1000

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, sid, folder, head="", age=0.0, name=None):
        d = self.projects / P.folder_slug(folder)
        d.mkdir(parents=True, exist_ok=True)
        f = d / (name or f"{sid}.jsonl")
        f.write_text(json.dumps({"type": "user", "cwd": folder, "message": {"role": "user", "content": head}}) + "\n")
        self.t += 10
        os.utime(f, (self.t - age, self.t - age))
        return f

    def cfg(self, **session):
        return config.build({"session": dict({"provider": "claude"}, **session)}, env={}).session

    def test_a_fixed_id_is_the_override(self):
        self.session(B, self.work)
        self.assertEqual(P.resolve(self.cfg(id=A, pick="latest", pick_folder=self.work), projects=self.projects), (A, ""))

    def test_latest_is_the_record_written_last_in_the_folder(self):
        self.session(A, self.work)
        self.session(B, self.work)
        self.session(C, "/elsewhere")
        self.assertEqual(P.resolve(self.cfg(pick="latest", pick_folder=self.work), projects=self.projects)[0], B)

    def test_the_record_must_hold_the_given_text_near_its_start(self):
        self.session(A, self.work, head='{"channel": "chat-a"}')
        self.session(B, self.work, head='{"channel": "chat-b"}')
        sid, _ = P.resolve(self.cfg(pick="latest", pick_folder=self.work, pick_contains='"channel": "chat-a"'),
                           projects=self.projects)
        self.assertEqual(sid, A)

    def test_records_of_subagents_are_not_sessions(self):
        self.session(A, self.work)
        self.session(B, self.work, name="agent-1234.jsonl")
        self.assertEqual(P.resolve(self.cfg(pick="latest", pick_folder=self.work), projects=self.projects)[0], A)

    def test_nothing_found_says_what_was_looked_for(self):
        sid, why = P.resolve(self.cfg(pick="latest", pick_folder=self.work, pick_contains="xyz"), projects=self.projects)
        self.assertEqual(sid, "")
        self.assertIn(self.work, why)
        self.assertIn("xyz", why)

    def test_no_id_and_no_pick_is_nothing(self):
        self.assertEqual(P.resolve(self.cfg(), projects=self.projects)[0], "")

    def test_pick_is_for_claude_code(self):
        cfg = config.build({"session": {"provider": "codex", "pick": "latest"}}, env={}).session
        sid, why = P.resolve(cfg, projects=self.projects)
        self.assertEqual(sid, "")
        self.assertIn("Claude Code", why)

    def test_the_folder_slug_is_claude_codes_own(self):
        self.assertEqual(P.folder_slug("/private/tmp/vlattest.q3R1"), "-private-tmp-vlattest-q3R1")
        self.assertEqual(P.folder_slug("/home/u/.gw/workspace"), "-home-u--gw-workspace")


if __name__ == "__main__":
    unittest.main()
