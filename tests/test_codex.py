"""The Codex side of the seam, without running Codex: argv shapes, the rollout parser, the sentence cut, the door's command."""
import json
import pathlib
import sys
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from voice_line.providers import codex  # noqa: E402


class Codex_seam(unittest.TestCase):
    def test_first_turn_forks_later_turns_resume_the_copy_never_the_parent(self):
        t = codex.CodexForkTalker("PARENT", "gpt-6-luna", "P", lambda s: None, lambda s: None)
        a = t.argv("hi")
        self.assertEqual(a[:4], ["codex", "exec", "fork", "PARENT"])
        self.assertIn("--ignore-user-config", a)
        self.assertIn('sandbox_mode="read-only"', a)
        t.session_id = "COPY"
        b = t.argv("again")
        self.assertEqual(b[:4], ["codex", "exec", "resume", "COPY"])
        self.assertEqual(b[-1], "again")

    def test_whole_messages_are_cut_into_sentences_and_silence_is_dropped(self):
        said = []
        t = codex.CodexForkTalker("P", "m", "", said.append, lambda s: None)
        t._say("[silent]")
        t._say("I made two files. Want more? ok")
        self.assertEqual(said, ["I made two files.", "Want more?", "ok"])

    def test_rollout_lines_become_follower_facts(self):
        rows = [{"type": "response_item", "timestamp": "T", "payload": {"type": "message", "role": "assistant",
                                                                          "content": [{"type": "output_text", "text": "Done."}]}},
                {"type": "response_item", "timestamp": "T", "payload": {"type": "function_call", "name": "shell",
                                                                          "arguments": json.dumps({"cmd": "ls"}), "call_id": "c1"}},
                {"type": "response_item", "timestamp": "T", "payload": {"type": "function_call_output", "call_id": "c1", "output": "a"}},
                {"type": "event_msg", "timestamp": "T", "payload": {"type": "task_complete"}}]
        kinds = [f[0] for r in rows for f in codex.facts(r)]
        self.assertEqual(kinds, ["said", "step", "result", "turn_end"])

    def test_the_door_posts_by_codex_queue(self):
        with mock.patch("subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0, stderr="")
            ok, _ = codex.CodexDoor("W").post("[my phone call x · do · read r lines 1-2]")
        self.assertTrue(ok)
        self.assertEqual(run.call_args[0][0][:5], ["codex", "queue", "--thread", "W", "--message"])


if __name__ == "__main__":
    unittest.main()
