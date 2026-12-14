"""Structural enforcement of first-person session messages (no 'From <name> (voice):' prefix, no caller name).

Run: python3 -m unittest tests/test_first_person_relay.py
"""
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from voice_line import caller  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import relay  # noqa: E402
from voice_line.orchestra import talker as T  # noqa: E402
from voice_line.orchestra import tools_schema as TS  # noqa: E402


class _FakeStore:
    def installed(self): return True
    def available(self): return True
    def list(self, limit=400): return []
    def find(self, sid): return None
    def writers(self, own=()): return {}


class _FakeAdapter:
    def __init__(self, name, label):
        self.name = name
        self.label = label
        self.letter = name[0]
        self.live_input = True
        self.efforts = ("low", "medium", "high")
        self.permissions = ("default", "acceptEdits", "bypassPermissions")

    def installed(self): return True
    def available(self): return True
    def check(self, s): return None
    def start_argv(self, folder, prompt, s, title=None, new_id=None): return ["echo", prompt]
    def resume_argv(self, sid, prompt, s, folder=None): return ["echo", prompt]
    def fork_argv(self, sid, prompt, s, folder=None): return ["echo", prompt]


class OutgoingRelayValidationTests(unittest.TestCase):
    def test_rejects_prefixes_and_caller_name_mentions(self):
        bad_cases = [
            "From mdad (voice): Look at the Codex session running on the server.",
            "From mdad (voice, cleaned): Fix the window opening bug.",
            "From mdad (voice). Three jobs on the repo.",
            "From mdad on the call, fold these issues into the branch.",
            "From mdad: check the tests now.",
            "Correction from mdad: drop the old draft.",
            "Correction from mdad on my last relay (point 1): he does not want that.",
            "From the caller (voice): run the build.",
            "From the user: restart the service.",
            "(voice): fix the parser bug.",
            "Voice note: check the staging logs.",
            "The caller thinks the cache is stale and wants it cleared.",
            "We are NOT resuming it. But mdad thinks the live Rust trader is best.",
            "Please fix this and tell mdad when it is live.",
            "Update mdad's local settings file.",
        ]
        for text in bad_cases:
            with self.subTest(text=text):
                err = relay.validate_outgoing(text, caller_name="mdad")
                self.assertIsNotNone(err, f"expected rejection for: {text!r}")
                with self.assertRaises(LookupError):
                    relay.assert_outgoing(text, caller_name="mdad")

    def test_rejects_multiword_caller_name_and_first_name_prefix(self):
        self.assertIsNotNone(relay.validate_outgoing("From Sam: check the deploy.", caller_name="Sam Lee"))
        self.assertIsNotNone(relay.validate_outgoing("Sam Lee wants the tests run.", caller_name="Sam Lee"))
        self.assertIsNotNone(relay.validate_outgoing("Check Sam Lee's branch.", caller_name="Sam Lee"))

    def test_allows_clean_first_person_and_repo_slugs_or_paths(self):
        good_cases = [
            "I want you to look at the Codex session on pm-ams and tell me where it stands.",
            "We are not resuming that session. I think the live Rust trader is our best engine.",
            "Three jobs on mdad-elec/voice-line: fix CI and add CLI icons to the call page.",
            "Read /Users/mdad/repo/app.py and check why it times out.",
            "From the logs in /var/log/app.log, I see a timeout on line 42. Please fix it.",
            "Correction: drop the old draft and focus on the launch post.",
        ]
        for text in good_cases:
            with self.subTest(text=text):
                self.assertIsNone(relay.validate_outgoing(text, caller_name="mdad"))
                self.assertEqual(relay.assert_outgoing(text, caller_name="mdad"), text)


class OrchestratorStructuralEnforcementTests(unittest.TestCase):
    def _make_orch(self, td, caller_name="mdad"):
        delivered = []
        events = []

        def fake_inbox(sid, text, priority=None):
            delivered.append(("inbox", sid, text))
            return True, ""

        o = O.Orchestrator(
            pathlib.Path(td) / "state",
            clis=("claude",),
            stores={"claude": _FakeStore()},
            adapters={"claude": _FakeAdapter("claude", "Claude Code")},
            inbox_post=fake_inbox,
            held_of=lambda sid: [],
            on_event=events.append,
            caller_name=caller_name,
        )
        o.verify_s = 0.0
        # Pretend claude:s1 is held in a terminal so _deliver_terminal routes to inbox cleanly
        writer = type("W", (), {"pid": 0, "kind": "terminal", "status": "idle", "how": "registry"})()
        o._writers = lambda cli: {"s1": writer}
        o.typer = lambda pid: None
        return o, delivered, events

    def test_send_message_structurally_blocks_prefix_and_caller_name_and_delivers_clean_first_person(self):
        with tempfile.TemporaryDirectory() as td:
            o, delivered, events = self._make_orch(td, caller_name="mdad")

            # Direct method call raises LookupError and delivers nothing
            with self.assertRaises(LookupError):
                o.t_send_message("claude:s1", "From mdad (voice): Check the tests.")
            with self.assertRaises(LookupError):
                o.t_send_message("claude:s1", "I agree, and mdad thinks we should refactor it.")
            # Through MCP call() dispatcher: returns refusal text, delivers nothing, fires no 'sent' event
            refused = o.call("send_message", {"session": "claude:s1", "text": "From mdad (voice): Run pytest."})
            self.assertIn("Refused", refused)
            self.assertEqual(delivered, [])
            self.assertEqual(events, [])

            # Clean first-person message goes straight through with no prefix and no caller name
            ok_msg = o.t_send_message("claude:s1", "I want you to run the tests and fix any failures.")
            self.assertIn("sent to", ok_msg)
            self.assertEqual(len(delivered), 1)
            sent_text = delivered[0][2]
            self.assertEqual(sent_text, "I want you to run the tests and fix any failures.")
            self.assertNotIn("From mdad", sent_text)
            self.assertNotIn("mdad", sent_text.lower())
            self.assertEqual(events, ["sent"])

    def test_start_session_and_fork_session_structurally_block_prefix_and_name(self):
        with tempfile.TemporaryDirectory() as td:
            o, _, _ = self._make_orch(td, caller_name="mdad")
            launched = []
            o._launch = lambda cli, sid, argv, folder, prompt, s, fresh=False: (
                launched.append(prompt) or type("Run", (), {
                    "got_id": type("E", (), {"wait": lambda self, t: True})(),
                    "done": type("E", (), {"is_set": lambda self: False})(),
                    "session_id": "new-1",
                    "end": None,
                })()
            )

            with self.assertRaises(LookupError):
                o.t_start_session("claude", td, prompt="From mdad (voice): Build the new CLI.")
            with self.assertRaises(LookupError):
                o.t_start_session("claude", td, prompt="Start working on mdad's feature.")
            with self.assertRaises(LookupError):
                o.t_fork_session("claude:s1", "From mdad (voice): Try the alternative fix.")
            self.assertEqual(launched, [])

            o.t_start_session("claude", td, prompt="I want to build the new CLI cleanly.")
            o.t_fork_session("claude:s1", "I want to try the alternative fix on a separate branch.")
            self.assertEqual(launched, [
                "I want to build the new CLI cleanly.",
                "I want to try the alternative fix on a separate branch.",
            ])
            for text in launched:
                self.assertIsNone(relay.validate_outgoing(text, "mdad"))

    def test_prompts_caller_note_and_tool_schemas_enforce_first_person(self):
        note = caller.note("mdad")
        self.assertIn("first person", note.lower())
        self.assertIn("never", note.lower())

        v2 = (ROOT / "voice_line" / "prompts" / "orchestra-v2.md").read_text()
        self.assertIn("first person", v2.lower())
        self.assertIn("From ...", v2)

        v1 = (ROOT / "voice_line" / "prompts" / "orchestra.md").read_text()
        self.assertNotIn("arrive marked as from the call", v1)
        self.assertIn("first person", v1.lower())

        self.assertIn("first person", TS.TOOLS["send_message"]["description"].lower())
        self.assertIn("first person", TS.TOOLS["start_session"]["description"].lower())
        self.assertIn("first person", T.TURN_RULE.lower())


if __name__ == "__main__":
    unittest.main()
