"""A run whose turn ends with its own background work still running (mdad 2026-12-11: sessions "keep stopping
unfinished"; the Rust build's background agent was killed when the run's process closed 8 s after it launched it, and
Claude Code recorded "didn't finish before the previous session ended"). The run is sent on, in the same process, to wait
for that work, and only then ends; told ends of the work count it down."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import runs as R  # noqa: E402


def run():
    r = R.Run(C.adapter("claude", "claude"), ["claude"], "/tmp", "build it", lambda run, ev: None)
    r.sent = []
    r.steer = lambda text, priority=None: r.sent.append(text) or True
    r._close_later = lambda: r.sent.append("<closed>")
    return r


class BackgroundWork(unittest.TestCase):
    def test_a_turn_ending_with_background_work_running_is_sent_on_to_wait_for_it(self):
        r = run()
        r._event(("tool", "Agent", {"description": "Build", "run_in_background": "true"}))
        r._event(("end", "finished", ""))
        self.assertIsNone(r.end)                                # (not over: it waits for its work)
        self.assertEqual(len(r.sent), 1)
        self.assertIn("background work (1 task) is still running", r.sent[0])
        r._event(("bg_note", "completed"))
        r._event(("end", "finished", ""))
        self.assertEqual(r.end, ("finished", ""))               # (its work told its end: the turn may end now)
        self.assertEqual(r.sent[-1], "<closed>")

    def test_no_background_work_ends_as_before_and_the_sending_on_is_bounded(self):
        r = run()
        r._event(("end", "finished", ""))
        self.assertEqual((r.end, r.sent), (("finished", ""), ["<closed>"]))
        r = run()
        r._event(("tool", "Bash", {"command": "make", "run_in_background": True}))
        for _ in range(R.BG_NUDGES + 1):
            r._event(("end", "finished", ""))
        self.assertEqual(sum(1 for x in r.sent if x != "<closed>"), R.BG_NUDGES)
        self.assertEqual(r.end, ("finished", ""))

    def test_the_cli_line_of_a_task_notice_is_seen(self):
        a = C.adapter("claude", "claude")
        line = '{"type":"user","message":{"role":"user","content":"<task-notification> <task-id>b1</task-id> <status>completed</status> </task-notification>"}}'
        self.assertIn(("bg_note", "completed"), a.parse(line))
        self.assertEqual([e for e in a.parse('{"type":"result","subtype":"success","result":"<task-notification>"}')
                          if e[0] == "bg_note"], [])


if __name__ == "__main__":
    unittest.main()
