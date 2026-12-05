"""A turn of the copy whose process dies before any of its reply was spoken is not lost in silence.

Codex (one process per turn): the same turn is run once more with the same words; if that also fails, the copy is down and
the caller's words are kept (the existing sentences, as when the copy could not start). A turn that dies after part of its reply was
said is not run again. Claude Code (one process per call): a turn in flight when the process dies, with nothing of it said,
leaves the caller's words kept, as for a copy that died between turns. Stand-ins only: a fake `codex` on PATH, the fake fork.
Run: python3 -m unittest discover -s tests -p 'test_turn_dies.py'"""
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent))
from voice_line.providers import codex  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_copy_down import Mouth  # noqa: E402
from test_talker import FAKE, wait  # noqa: E402

# one invocation of the fake codex per line of the plan: die (exit 1, no output), ok (a whole turn), part (one message, then
# exit 1), slow (a whole turn after two seconds), talkslow (one message, then the turn's end two seconds later),
# diesaved (thread started and the caller's words saved, then exit 1), hang (thread started, then silent without dying)
FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, sys
plan = os.environ["FAKE_CODEX_PLAN"]
modes = open(plan).read().split()
n = int(open(plan + ".n").read()) if os.path.exists(plan + ".n") else 0
open(plan + ".n", "w").write(str(n + 1))
with open(plan + ".log", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
mode = modes[min(n, len(modes) - 1)]


def history(role, text):          # (FAKE_CODEX_SESSIONS: the copy's saved session, as Codex writes it)
    if os.environ.get("FAKE_CODEX_SESSIONS"):
        d = os.path.join(os.environ["FAKE_CODEX_SESSIONS"], "2026", "01", "01")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "rollout-2026-01-01T00-00-00-copy-1.jsonl")
        try:
            with open(path, "a") as f:
                kind = "input_text" if role == "user" else "output_text"
                f.write(json.dumps({"type": "response_item", "payload": {"type": "message", "role": role,
                                                                         "content": [{"type": kind, "text": text}]}}) + "\n")
        except PermissionError:
            pass
        if os.environ.get("FAKE_CODEX_UNREADABLE"):
            os.chmod(path, 0)


if mode == "die":
    sys.exit(1)
if mode == "hang":               # (starts, then goes silent without dying)
    import time
    print(json.dumps({"type": "thread.started", "thread_id": "copy-1"}), flush=True)
    time.sleep(600)
    sys.exit(0)
if mode == "diesaved":            # (dies after its words were saved, before any reply)
    print(json.dumps({"type": "thread.started", "thread_id": "copy-1"}), flush=True)
    history("user", sys.argv[-1])
    sys.exit(1)
history("user", sys.argv[-1])
if mode == "ok":
    history("assistant", "It is a calm day.")
if mode == "slow":
    import time
    time.sleep(2)
print(json.dumps({"type": "thread.started", "thread_id": "copy-1"}), flush=True)
if mode == "talkslow":
    import time
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "One part."}}), flush=True)
    time.sleep(2)
    print(json.dumps({"type": "turn.completed", "usage": {}}), flush=True)
    sys.exit(0)
if mode == "part":
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "One part."}}), flush=True)
    sys.exit(1)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "It is a calm day."}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {}}), flush=True)
'''


class Fake_codex(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        (self.d / "bin").mkdir()
        exe = self.d / "bin" / "codex"
        exe.write_text(FAKE_CODEX)
        exe.chmod(0o755)
        self.plan = self.d / "plan"
        self.old = dict(os.environ)
        os.environ["PATH"] = f"{self.d / 'bin'}{os.pathsep}{os.environ['PATH']}"
        os.environ["FAKE_CODEX_PLAN"] = str(self.plan)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        self.tmp.cleanup()

    def runs(self):
        log = pathlib.Path(str(self.plan) + ".log")
        return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

    def talker(self, plan):
        self.plan.write_text(" ".join(plan))
        self.said, self.ends = [], []
        t = codex.CodexForkTalker("parent-1", "m", "prompt", self.said.append, self.ends.append)
        t.start()
        return t


class Codex_turn(Fake_codex):
    def test_a_turn_that_dies_unspoken_is_run_once_more_with_the_same_words(self):
        t = self.talker(["die", "ok"])
        t.send("the weather is mild today")
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual(self.ends, ["success"])
        self.assertEqual(self.said, ["It is a calm day."])
        runs = self.runs()
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[0][-1], runs[1][-1])
        self.assertTrue(t.alive)

    def test_two_failures_put_the_copy_down(self):
        t = self.talker(["die", "die"])
        t.send("the weather is mild today")
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual(self.ends, ["lost"])
        self.assertEqual(self.said, [])
        self.assertEqual(len(self.runs()), 2)
        self.assertFalse(t.alive)

    def test_a_turn_that_dies_after_part_was_said_is_not_run_again(self):
        t = self.talker(["part", "ok"])
        t.send("the weather is mild today")
        self.assertTrue(wait(lambda: self.ends))
        time.sleep(0.3)
        self.assertEqual(self.said, ["One part."])
        self.assertEqual(self.ends, ["exited"])
        self.assertEqual(len(self.runs()), 1)
        self.assertTrue(t.alive)


class Line_keeps_callers_words(Fake_codex):
    """The line, with the Codex copy: a turn lost twice keeps the caller's words (first-absence sentence once), nothing re-sent."""

    def test_codex_turn_lost_keeps_callers_words(self):
        self.plan.write_text("ok die die")       # (the pick-up turn answers; the caller's turn fails twice)
        door = doors.FileDoor(self.d / "door")
        cfg = claude.TalkerConfig(command=None, calls_dir=self.d / "calls",
                                    make=lambda call, s, e, lg, tool, usage, tag: codex.CodexForkTalker(
                                        "parent-1", "m", "prompt", s, e, log=lg, on_tool=tool, on_usage=usage, on_tag=tag))
        line = runtime.Line(runtime.Transcript(self.d / "thread.jsonl"), door, records.Follower(door.record), talker=cfg)
        m = Mouth()
        m.line, line.mouth = line, m
        line.boot()
        line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (line.pump(), "It is a calm day." in m.said)[1]))
        line.feed(C.CallerTurnEnd("the weather is mild today", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (line.pump(), line.poll(), C.LINES["away"] in m.said)[2]))
        for _ in range(20):
            line.poll()
            line.pump()
        self.assertEqual([t for t in m.said if t in C.LINES.values()], [C.LINES["away"]])
        self.assertEqual(line.core.holding, ["u1"])
        self.assertEqual(len(self.runs()), 3)


class Claude_turn(unittest.TestCase):
    def test_a_turn_in_flight_when_the_process_dies_keeps_callers_words(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            door = doors.FileDoor(d / "door")
            line = runtime.Line(runtime.Transcript(d / "thread.jsonl"), door, records.Follower(door.record),
                               talker=claude.TalkerConfig(command=lambda c: FAKE, calls_dir=d / "calls"))
            m = Mouth()
            m.line, line.mouth = line, m
            line.boot()
            line.feed(C.CallStart("c1"))
            self.assertTrue(wait(lambda: (line.pump(), line.fork.alive and not line.fork.in_turn and len(m.said) >= 2)[1]))
            line.feed(C.CallerTurnEnd("the slow river bends twice", evidence={"lexical_uncertain": False}))
            self.assertTrue(line.fork.in_turn)
            line.fork.p.kill()                   # (before any of the reply: the stand-in waits a second for "slow")
            self.assertTrue(wait(lambda: (line.pump(), line.poll(), C.LINES["away"] in m.said)[2]))
            for _ in range(20):
                line.poll()
                line.pump()
            self.assertEqual([t for t in m.said if t in C.LINES.values()], [C.LINES["away"]])
            self.assertEqual(line.core.holding, ["u1"])


if __name__ == "__main__":
    unittest.main()
