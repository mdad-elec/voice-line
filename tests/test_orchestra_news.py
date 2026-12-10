"""What is new since the last call the caller heard: stopped-unfinished work, finished work, and heard calls."""
import json
import os
import pathlib
import tempfile
import unittest

from voice_line.orchestra import digest as DG
from voice_line.orchestra import talker as T
from voice_line.orchestra import transcript as X

NOW = 1_800_000_000.0
H = 3600.0


def ev(k, at, **kw):
    return dict(k=k, at=at, **kw)


def tool(at, tid, name="Bash", what="cargo build"):
    return ev("tool", at, id=tid, name=name, what=what, cmd=what if name == "Bash" else None, path=None, kind="command")


class Unfinished(unittest.TestCase):
    def test_a_turn_quiet_without_an_end_has_stopped(self):
        evs = [ev("user", NOW - 9 * H, text="build the Rust rewrite"), tool(NOW - 9 * H + 60, "t1")]
        got = DG.unfinished(evs, NOW)
        self.assertEqual(len(got), 1)
        self.assertIn("stopped mid-work 8 h 59 min ago", got[0])
        self.assertIn("build the Rust rewrite", got[0])
        self.assertIn("Bash (cargo build)", got[0])

    def test_an_ended_or_fresh_turn_has_not(self):
        ended = [ev("user", NOW - 9 * H, text="x"), ev("said", NOW - 9 * H + 5, text="done"), ev("end", NOW - 9 * H + 6)]
        fresh = [ev("user", NOW - 120, text="x"), tool(NOW - 60, "t1")]
        self.assertEqual(DG.unfinished(ended, NOW), [])
        self.assertEqual(DG.unfinished(fresh, NOW), [])

    def test_background_work_that_never_came_back(self):
        launch = "Async agent launched successfully.\nagentId: a1b2c3 (internal ID)"
        evs = [ev("user", NOW - 5 * H, text="sweep"), tool(NOW - 5 * H, "t1", "Agent", "Sweep the makers"),
               ev("result", NOW - 5 * H + 1, id="t1", text=launch, error=False),
               ev("said", NOW - 5 * H + 2, text="started"), ev("end", NOW - 5 * H + 3)]
        got = DG.unfinished(evs, NOW)
        self.assertEqual(len(got), 1)
        self.assertIn("«Sweep the makers»", got[0])
        self.assertIn("never reported finished", got[0])
        progress = ev("bg", NOW - 4 * H, task="a1b2c3", status="completed",
                      summary='Agent "Sweep" is waiting on its own background work', result="still going")
        self.assertIn("last heard from 4 h 0 min ago", DG.unfinished(evs + [progress], NOW)[0])
        report = dict(progress, result="R" * 2000)              # (the same notice carrying its full report: done)
        self.assertEqual(DG.unfinished(evs + [report], NOW), [])
        done = ev("bg", NOW - 3 * H, task="a1b2c3", status="completed", summary="Agent finished", result="ok")
        self.assertEqual(DG.unfinished(evs + [done], NOW), [])
        handback = ev("notice", NOW - 3 * H, text='<agent-message from="a1b2c3">report</agent-message>')
        self.assertEqual(DG.unfinished(evs + [handback], NOW), [])

    def test_launch_text_quoted_in_a_result_is_not_a_launch(self):
        # 2026-12-10: a grep over another transcript printed «running in background with ID: …»; it was told as stalled.
        quoted = '/x/s.jsonl:"content":"Command running in background with ID: b35mehynk. Output is being written'
        evs = [ev("user", NOW - 5 * H, text="x"), tool(NOW - 5 * H, "t1", what="grep -o … s.jsonl"),
               ev("result", NOW - 5 * H + 1, id="t1", text=quoted, error=False), ev("end", NOW - 5 * H + 2)]
        self.assertEqual(DG.unfinished(evs, NOW), [])
        real = "Command running in background with ID: b35mehynk. Output is being written to: /tmp/x.output"
        evs[2] = dict(evs[2], text=real)
        self.assertIn("never reported finished", DG.unfinished(evs, NOW)[0])

    def test_a_finished_agents_id_is_not_a_launch(self):
        sync = "the report…\nagentId: a1b2c3 (use SendMessage with to: 'a1b2c3' to continue this agent)"
        evs = [ev("user", NOW - 5 * H, text="x"), tool(NOW - 5 * H, "t1", "Agent", "Look"),
               ev("result", NOW - 5 * H + 1, id="t1", text=sync, error=False), ev("end", NOW - 5 * H + 2)]
        self.assertEqual(DG.unfinished(evs, NOW), [])

    def test_the_same_stall_is_one_tag_as_it_ages(self):
        evs = [ev("user", NOW - 9 * H, text="x"), tool(NOW - 9 * H, "t1")]
        self.assertEqual(DG._stall_tag(DG.unfinished(evs, NOW)[0]), DG._stall_tag(DG.unfinished(evs, NOW + 7200)[0]))


class FailedEnd(unittest.TestCase):
    def test_a_turn_that_ended_on_a_failed_call_is_failed(self):
        evs = [ev("user", NOW - H, text="run the backtest"), tool(NOW - H + 1, "t1", what="python bt.py"),
               ev("result", NOW - H + 2, id="t1", text="Traceback: KeyError 'px'", error=True),
               ev("said", NOW - H + 3, text="The backtest crashed."), ev("end", NOW - H + 4)]
        got = DG.failed_end(X.turns(evs)[-1])
        self.assertIn("ended on a failed Bash (python bt.py)", got)
        self.assertIn("KeyError", got)

    def test_a_failure_it_recovered_from_is_not(self):
        evs = [ev("user", NOW - H, text="x"), tool(NOW - H + 1, "t1"),
               ev("result", NOW - H + 2, id="t1", text="boom", error=True), tool(NOW - H + 3, "t2"),
               ev("result", NOW - H + 4, id="t2", text="ok", error=False), ev("end", NOW - H + 5)]
        self.assertIsNone(DG.failed_end(X.turns(evs)[-1]))
        self.assertIsNone(DG.failed_end(X.turns([ev("user", NOW, text="x"), ev("end", NOW + 1)])[-1]))


class HeadlessTurnsEnd(unittest.TestCase):
    def test_a_reply_that_ends_its_turn_is_an_end(self):
        rows = [{"type": "user", "timestamp": "2026-12-09T10:00:00Z", "message": {"content": "go"}},
                {"type": "assistant", "timestamp": "2026-12-09T10:00:05Z",
                 "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Done."}]}}]
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "s.jsonl"
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            evs = X.events("claude", p, 0)
        self.assertEqual([e["k"] for e in evs][-1], "end")
        self.assertTrue(X.turns(evs)[-1]["ended"])


class HeardCalls(unittest.TestCase):
    def test_a_call_that_sounded_nothing_is_not_the_last_call(self):
        with tempfile.TemporaryDirectory() as d:
            calls = pathlib.Path(d)
            (calls / "call-a-c1.txt").write_text("10:00:01.000Z  I said: Hi.\n10:00:02.000Z  I heard: hello\n")
            os.utime(calls / "call-a-c1.txt", (NOW - 8 * H, NOW - 8 * H))
            (calls / "call-b-c2.txt").write_text("17:00:01.000Z  I did not say: Hi.\n")
            os.utime(calls / "call-b-c2.txt", (NOW - 120, NOW - 120))
            self.assertEqual(T.last_call_end(calls, "c3", 3600, now=NOW), NOW - 8 * H)
            self.assertIn("I heard: hello", T.pickup("c3", calls))


if __name__ == "__main__":
    unittest.main()
