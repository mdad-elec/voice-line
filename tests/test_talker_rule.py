"""Prompt step 2: the short phone rule rides on each of the caller's messages to the fork (not only in the system prompt), and stays
out of the call transcript. Also the run guard for live smoke runs (tools/replay_guard.py): caps, preflight, fork-record removal."""
import json
import os
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent)); sys.path.insert(0, str(HERE.parent / "tools"))
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402
import replay_guard as G  # noqa: E402
from test_talker import FAKE, Mouth, wait  # noqa: E402


class Phone_rule(unittest.TestCase):
    def run_call(self, rule=None):
        d = pathlib.Path(self.tmp.name)
        log = d / "in.jsonl"
        os.environ["FAKE_FORK_LOG"] = str(log)
        door = doors.FileDoor(d / "door")
        line = runtime.Line(runtime.Transcript(d / "t.jsonl"), door, records.Follower(door.record),
                           talker=claude.TalkerConfig(command=lambda c: FAKE, calls_dir=d / "calls", turn_rule=rule))
        m = Mouth(); m.line, line.mouth = line, m
        line.boot()
        line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (line.pump(), len(m.said))[1] >= 2))
        line.feed(C.CallerTurnEnd("what is the state of the build", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: (line.pump(), log.exists() and len(log.read_text().splitlines()) == 2)[1]))
        self.assertTrue(wait(lambda: (line.pump(), m.said[-1:])[1] == ["Here is my answer."]))
        line.feed(C.CallEnd("over"))
        sent = [json.loads(x)["content"] for x in log.read_text().splitlines()]
        return sent, next(d.glob("calls/*.txt")).read_text()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        os.environ.pop("FAKE_FORK_LOG", None)
        self.tmp.cleanup()

    def test_each_of_callers_messages_carries_the_rule_after_callers_words(self):
        sent, transcript = self.run_call()
        caller = sent[1]
        self.assertIn("what is the state of the build", caller)
        self.assertTrue(caller.endswith(runtime.PHONE_RULE))
        self.assertLess(caller.index("what is the state"), caller.index("(phone rule:"))
        self.assertNotIn(runtime.PHONE_RULE, sent[0], "the pick-up turn has its own rule")
        self.assertTrue(sent[0].endswith(runtime.PICKUP_RULE), "the greeting's own short rule closes the call-start note")
        self.assertNotIn("phone rule", transcript, "the call transcript holds the caller's words only")

    def test_the_rule_names_what_it_must(self):
        r = runtime.PHONE_RULE
        for s in ("one short sentence", "first sentence comes before any look-up", "\"I\"", "never name another party",
                  "[flag: do]", "[flag: decided]", "[flag: direction]", "[flag: direction from N]", "is not a flag",
                  "never promise a change to how I myself behave", "noted for the design", "square brackets and is never spoken",
                  "[silent]", "never to a decision"):
            self.assertIn(s, r)
        self.assertNotIn("you", r.lower().replace("your", "").split("(phone rule:")[1].split())  # (first person only)
        self.assertIn("one or two short sentences", runtime.PICKUP_RULE)

    def test_the_rule_can_be_turned_off_for_a_comparison(self):
        sent, _ = self.run_call(rule="")
        self.assertNotIn("phone rule", sent[1])


class Guard(unittest.TestCase):
    def test_turn_cap_stops_before_the_next_turn(self):
        b = G.Budget(max_turns=2, max_tokens=10**9)
        b.check(); b.add({"input_tokens": 5}); b.check(); b.add({})
        with self.assertRaises(G.CapHit) as x:
            b.check()
        self.assertIn("turn cap hit", str(x.exception))

    def test_token_cap_counts_input_cache_read_and_cache_write(self):
        b = G.Budget(max_turns=100, max_tokens=1000)
        b.add({"input_tokens": 10, "cache_read_input_tokens": 600, "cache_creation_input_tokens": 300, "output_tokens": 999})
        self.assertEqual(b.tokens, 910)
        b.check()
        b.add({"cache_read_input_tokens": 90})
        with self.assertRaises(G.CapHit) as x:
            b.check()
        self.assertIn("token cap hit", str(x.exception))

    def test_preflight_refuses_low_disk_and_an_open_call(self):
        with tempfile.TemporaryDirectory() as d:
            th = pathlib.Path(d) / "thread.jsonl"
            self.assertIn("GB free", G.preflight(min_free_gb=10**9, disk=d, thread=th))
            th.write_text(json.dumps({"k": "event", "what": "call_start"}) + "\n")
            self.assertEqual(G.preflight(min_free_gb=0, disk=d, thread=th), "refused: a call is open on the live line")
            with th.open("a") as f:
                f.write(json.dumps({"k": "event", "what": "call_end"}) + "\n")
            self.assertIsNone(G.preflight(min_free_gb=0, disk=d, thread=th))

    def test_fork_record_removal_never_touches_the_parent_or_strangers(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            fork, parent = "11111111-2222-3333-4444-555555555555", "00000000-0000-4000-8000-0000000000aa"
            (d / f"{fork}.jsonl").write_text("x" * 10)
            (d / f"{parent}.jsonl").write_text("y")
            self.assertEqual(G.remove_fork_record(parent, projects=d, parent=parent), 0)
            self.assertEqual(G.remove_fork_record("../etc/passwd", projects=d, parent=parent), 0)
            self.assertEqual(G.remove_fork_record(None, projects=d, parent=parent), 0)
            self.assertEqual(G.remove_fork_record(fork, projects=d, parent=parent), 10)
            self.assertFalse((d / f"{fork}.jsonl").exists())
            self.assertTrue((d / f"{parent}.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
