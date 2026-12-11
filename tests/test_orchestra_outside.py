import os
import pathlib
import tempfile
import time
import unittest

from voice_line.orchestra import digest as DG
from voice_line.orchestra import outside as OU


def turn(user, said, at=0.0):
    return {"user": user, "said": said, "tools": [], "results": {}, "bg": [], "notices": 0, "ended": True, "at": at,
            "last": at}


class Headline(unittest.TestCase):
    def test_the_result_is_not_buried_under_replies_to_the_lines_own_nudges(self):
        nudge = "Your background work (1 task) is still running, and this process ends when your turn ends"
        ex = [turn("<task-notification>", ["Codex's verdict is NO-GO: six blockers."]),
              turn(nudge, ["There is no background task left running."]),
              turn(nudge, []),
              turn("", ["Nothing I started is still running."])]
        _t, words = DG.headline(ex)
        self.assertIn("NO-GO", words)

    def test_a_plain_last_reply_is_the_headline(self):
        _t, words = DG.headline([turn("do it", ["first"]), turn("again", ["second"])])
        self.assertEqual(words, "second")

    def test_a_verdict_is_recognised(self):
        self.assertTrue(DG.VERDICT.search("Codex's verdict is NO-GO"))
        self.assertFalse(DG.VERDICT.search("Nothing I started is still running."))


class Folders(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.now = [time.time()]
        self.o = OU.Outside([self.dir], clock=lambda: self.now[0], ps=lambda: [])

    def test_a_reply_file_written_after_the_first_look_is_told_once_settled(self):
        self.assertEqual(self.o.poll(), [])
        p = self.dir / "2026-12-11-reply-review1.md"
        p.write_text("# Review\n\n**Do not deploy.** Six blockers remain open.\n")
        old = self.now[0] - 60
        os.utime(p, (old, old))
        lines = self.o.poll()
        self.assertEqual(len(lines), 1)
        self.assertIn("reply-review1.md", lines[0])
        self.assertIn("Do not deploy. Six blockers remain open.", lines[0])
        self.assertEqual(self.o.poll(), [])

    def test_a_file_still_being_written_waits(self):
        self.o.poll()
        p = self.dir / "r.md"
        p.write_text("partial words here and more")
        self.assertEqual(self.o.poll(), [])         # (written just now)
        self.now[0] += 30
        self.assertEqual(len(self.o.poll()), 1)

    def test_logs_are_not_replies(self):
        self.o.poll()
        p = self.dir / "run.log"
        p.write_text("progress line that is long enough")
        os.utime(p, (self.now[0] - 60,) * 2)
        self.assertEqual(self.o.poll(), [])

    def test_the_pick_up_lists_files_written_since_the_last_call(self):
        p = self.dir / "reply.md"
        p.write_text("The verdict is GO with two notes to follow.\n")
        lines = self.o.news(since=self.now[0] - 3600)
        self.assertTrue(lines and "reply.md" in lines[1])
        self.assertEqual(self.o.news(since=self.now[0] + 10), [])


class Runs(unittest.TestCase):
    def test_an_outside_codex_run_that_ends_is_told_with_its_answer_file(self):
        d = pathlib.Path(tempfile.mkdtemp())
        out = d / "answer.md"
        rows = [[f"4242 /opt/codex exec -o {out} --full-auto review this"]]
        o = OU.Outside([], ps=lambda: rows[0])
        self.assertEqual(o.poll(), [])
        out.write_text("Verdict: NO-GO, three blockers in the order path.\n")
        rows[0] = []
        lines = o.poll()
        self.assertEqual(len(lines), 1)
        self.assertIn(str(out), lines[0])
        self.assertIn("NO-GO", lines[0])

    def test_the_lines_own_runs_and_shell_mentions_are_not_counted(self):
        o = OU.Outside([], own_pids=lambda: {7}, ps=lambda: ["7 codex exec resume x -", "8 zsh -c echo codex exec"])
        self.assertEqual(o._codex_runs(), {})


if __name__ == "__main__":
    unittest.main()
