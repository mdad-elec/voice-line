"""The session record's two facts the hand-off watch reads (voice_line/record.py): a tool call the session's own permissions or
hooks refused, and a turn's prompt as `claude -p --resume` writes it. Rows are in Claude Code's own format (2.1.332), with
made-up ids. Run: python3 -m unittest tests.test_handoff_facts"""
import json
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line import record as R  # noqa: E402

REFUSED_ROW = {"type": "user", "isSidechain": False, "timestamp": "2026-01-01T00:00:02.000Z",
               "message": {"role": "user", "content": [{"type": "tool_result", "is_error": True, "tool_use_id": "toolu_1",
                                                        "content": "PreToolUse:Bash hook error: The run is no longer active."}]},
               "toolUseResult": "Error: PreToolUse:Bash hook error: The run is no longer active.",
               "toolDenialKind": "permission-rule",
               "permissionDecision": {"decision": "reject", "source": "hook", "reasonType": "hook", "reasonCode": "hook:PreToolUse"}}
STEP_ROW = {"type": "assistant", "isSidechain": False, "timestamp": "2026-01-01T00:00:01.000Z",
            "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash",
                                                          "input": {"command": "ls"}}]}}
PROMPT_ROW = {"type": "user", "isSidechain": False, "promptId": "p1", "timestamp": "2026-01-01T00:00:00.000Z",
              "cwd": "/somewhere/work", "message": {"role": "user", "content": "[my phone call c1 · do · read x lines 1-4]"}}


class Facts(unittest.TestCase):
    def test_a_refused_tool_is_its_own_fact_beside_its_result(self):
        f = R.facts(REFUSED_ROW)
        self.assertIn(("refused", "toolu_1", "PreToolUse:Bash hook error: The run is no longer active.",
                       "2026-01-01T00:00:02.000Z"), f)
        self.assertEqual([x[0] for x in f], ["refused", "result"])

    def test_an_ordinary_error_is_not_a_refusal(self):
        row = json.loads(json.dumps(REFUSED_ROW))
        del row["permissionDecision"], row["toolDenialKind"]
        row["message"]["content"][0]["content"] = "Exit code 1"
        self.assertEqual([x[0] for x in R.facts(row)], ["result"])

    def test_a_denial_by_the_permission_rules_is_a_refusal(self):
        row = json.loads(json.dumps(REFUSED_ROW))
        row["permissionDecision"] = {"decision": "deny", "source": "rule"}
        self.assertEqual(R.facts(row)[0][0], "refused")

    def test_a_headless_prompt_is_a_prompt_fact(self):
        self.assertEqual(R.facts(PROMPT_ROW), [("prompt", "[my phone call c1 · do · read x lines 1-4]", "2026-01-01T00:00:00.000Z")])

    def test_a_meta_row_is_not_a_prompt(self):
        row = dict(PROMPT_ROW, isMeta=True)
        self.assertEqual(R.facts(row), [])

    def test_the_follower_names_the_refused_tool(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "s.jsonl"
            p.write_text("")
            fo = R.Follower(lambda: p)
            fo.poll()
            p.write_text("\n".join(json.dumps(r) for r in (PROMPT_ROW, STEP_ROW, REFUSED_ROW)) + "\n")
            got = fo.poll()
            refused = [f for f in got if f[0] == "refused"]
            self.assertEqual(refused[0][1], "Bash")
            self.assertEqual([f for f in got if f[0] == "result"][0][1], "Bash")   # (the result still names it)


if __name__ == "__main__":
    unittest.main()
