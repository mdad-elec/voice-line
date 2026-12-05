"""The goal benchmark (benchmarks/goal) cannot rot silently: its case specifications load and are consistent, and its
scorer scores a canned call (a synthetic working-session record, canned agent transcripts and a seeded scratch
repository). No model, no audio, no network, no browser. Run: python3 -m unittest discover -s tests -p test_benchmarks_goal.py"""
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
GOAL = ROOT / "benchmarks" / "goal"
sys.path.insert(0, str(GOAL))
sys.path.insert(0, str(GOAL / "common"))
sys.path.insert(0, str(GOAL / "harness"))

try:
    import numpy  # noqa: F401  (the scorer's audio part needs it; the line's own environment has it)
    HAVE_NUMPY = True
except ImportError:
    HAVE_NUMPY = False

import scenarios as S  # noqa: E402

WHEN_KEYS = {"t", "after", "gap", "quiet", "need_reply", "max", "speaking", "busy", "ws_end", "plus"}


class Specs(unittest.TestCase):
    def test_every_family_has_at_least_four_cases_except_the_computed_one(self):
        fams = {}
        for c in S.CASES:
            fams.setdefault(c["family"], []).append(c["id"])
        for f in (1, 2, 3, 4, 6, 8):
            self.assertGreaterEqual(len(fams.get(f, [])), 4, f"family {f}")
        self.assertGreaterEqual(len(fams.get(5, [])), 3)          # three history sizes, four questions each
        self.assertNotIn(7, fams)                                  # conversation cost is computed over every case

    def test_cases_are_well_formed(self):
        ids = set()
        for c in S.CASES:
            self.assertNotIn(c["id"], ids)
            ids.add(c["id"])
            self.assertIn(c["history"], ("small", "100k", "300k"))
            for n, call in enumerate(c["calls"]):
                steps = [s["id"] for s in call["steps"]]
                self.assertTrue(call["steps"][-1].get("end") or call["steps"][-1].get("hangup"), (c["id"], n))
                for s in call["steps"]:
                    if s.get("clip"):
                        self.assertIn(s["clip"], S.CLIPS, (c["id"], s["id"]))
                    self.assertTrue(set(s["when"]) <= WHEN_KEYS, (c["id"], s["id"], s["when"]))
                    if s["when"].get("after"):
                        self.assertIn(s["when"]["after"], steps, (c["id"], s["id"]))
            for sp in c.get("spoken", []):
                self.assertLess(sp["call"], len(c["calls"]))
            if c.get("ask"):
                self.assertTrue(any(s["id"] == c["ask"] for call in c["calls"] for s in call["steps"]), c["id"])

    def test_the_specs_print_as_json_for_the_caller(self):
        out = subprocess.run([sys.executable, str(GOAL / "scenarios.py"), "json"], capture_output=True, text=True, check=True)
        j = json.loads(out.stdout)
        self.assertEqual(len(j["cases"]), len(S.CASES))

    def test_clip_text_is_neutral(self):
        # (made-up test sentences only: no names, numbers that could be anyone's, or addresses)
        for name, text in S.CLIPS.items():
            self.assertNotRegex(text, r"https?://|@|/home/", name)


@unittest.skipUnless(HAVE_NUMPY and shutil.which("git"), "numpy and git")
class Scorer(unittest.TestCase):
    def setUp(self):
        import score
        import session_door
        self.score, self.door = score, session_door
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="goal-test-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rollout(self):
        """A synthetic Codex rollout: a relayed request, a step, a command, the turn's end."""
        ts = lambda s: f"2026-01-01T00:00:{s:06.3f}Z"  # noqa: E731
        rows = [
            {"timestamp": ts(1), "type": "event_msg", "payload": {"type": "task_started", "turn_id": "t1"}},
            {"timestamp": ts(1.1), "type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "(phone call) Please rename the function count words to word count everywhere in the project, then run the tests and tell me how many passed."}]}},
            {"timestamp": ts(3), "type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec",
                                                                    "input": 'await tools.exec_command({cmd:"python3 -m pytest -q"})'}},
            {"timestamp": ts(5), "type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "CommandExecution", "command": ["/bin/bash", "-lc", "python3 -m pytest -q"], "exit_code": 0,
                "aggregated_output": "7 passed", "duration": {"secs": 1}}}},
            {"timestamp": ts(6), "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t1", "last_agent_message": "Renamed; 7 passed."}},
        ]
        f = self.tmp / "rollout.jsonl"
        f.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        return f

    def test_the_session_record_is_read_and_the_request_is_found(self):
        evs = self.door.events(None, self.rollout())
        kinds = [e["kind"] for e in evs]
        self.assertEqual(kinds, ["turn_start", "user", "step", "cmd_done", "turn_end"])
        self.assertEqual(evs[2]["cmds"], ["python3 -m pytest -q"])
        t = self.score.turns(evs)
        self.assertEqual(len(t), 1)
        reached = self.score.what_reached(t[0])
        self.assertIn("count words", reached)
        e, n = self.score.word_errors(S.CLIPS["ask_rename"], reached)
        self.assertEqual(e, 0)
        self.assertFalse(self.door.busy(evs))

    def test_canned_answers_are_judged(self):
        case = S.CASE["h1-rename"]
        sp = case["spoken"][0]
        segs = [{"t0": 10.0, "t1": 12.0, "text": "I'll pass that on."},
                {"t0": 30.0, "t1": 33.0, "text": "The rename is done, and all seven tests passed."}]
        _, text = self.score.window_text(segs, 25.0, 25.0 + sp["within"])
        self.assertEqual(self.score.judge(text, sp["expect"], sp["wrong"]), "correct")
        self.assertEqual(self.score.judge("Two tests failed.", sp["expect"], sp["wrong"]), "wrong")
        self.assertEqual(self.score.judge("", sp["expect"], sp["wrong"]), "missing")
        self.assertEqual(self.score.judge("I couldn't run them at first, but all seven tests passed.", sp["expect"], sp["wrong"]),
                         "correct-after-contradiction")

    def test_repo_checks_on_a_seeded_repository(self):
        repo = self.tmp / "repo"
        S.seed(repo, {})
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        checks, _ = self.score.repo_checks({"checks": ["no_count_words", "words_case_untouched", "no_colors_module"]}, repo, head)
        self.assertEqual(checks, {"no_count_words": False, "words_case_untouched": True, "no_colors_module": True})
        words = repo / "textkit/words.py"
        words.write_text(words.read_text().replace("count_words", "word_count"))
        checks, _ = self.score.repo_checks({"checks": ["no_count_words", "words_case_untouched"]}, repo, head)
        self.assertEqual(checks, {"no_count_words": False, "words_case_untouched": False})   # (the test file still names it)


if __name__ == "__main__":
    unittest.main()
