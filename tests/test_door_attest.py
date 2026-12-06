"""The door attests the line's permission mode the way Claude Code reads it, and sees when a session holds the line's message
for approval (docs/cli-commands.md, "Held messages and the sender's permission mode"). Against a fake registry, a real local
socket and synthetic session-record rows in Claude Code's row format.
Run: python3 -m unittest discover -s tests -p test_door_attest.py"""
import json
import os
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from voice_line import door as D  # noqa: E402
from test_door import Inbox  # noqa: E402

SID = "00000000-0000-4000-8000-000000000002"
MARKER = "[my phone call c1 · started · record calls/call-1.txt · from line 1]"


def mode_row(mode):
    return {"type": "permission-mode", "permissionMode": mode, "sessionId": SID}


def held_row(preview, cause="The sender did not attest its permission mode and this session bypasses prompts. Review it "
                             "below, or set \"crossSessionInbound\" to \"accept\".", name=""):
    claim = f" (peer claims name: {name})" if name else ""
    return {"type": "system", "subtype": "informational", "level": "warning", "isMeta": False,
            "timestamp": "2026-12-06T10:23:03.306Z",
            "content": f"Held peer message — from an unidentified session{claim}; preview: «{preview}» — not "
                       f"delivered to Claude (1 held). {cause}"}


class Attested(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="lattest"))
        self.sessions = self.tmp / "sessions"
        self.sessions.mkdir()
        self.projects = self.tmp / "projects"
        (self.projects / "p").mkdir(parents=True)
        self.record = self.projects / "p" / f"{SID}.jsonl"
        self.inbox = Inbox(str(self.tmp / "in.sock"))
        (self.sessions / "1.json").write_text(json.dumps({
            "pid": os.getpid(), "sessionId": SID, "procStart": D._proc_start(os.getpid()), "startedAt": 1,
            "messagingSocketPath": self.inbox.path}))

    def tearDown(self):
        self.inbox.close()

    def write(self, *rows):
        with self.record.open("a") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")

    def door(self, **kw):
        return D.ClaudeCodeDoor(SID, sessions=self.sessions, projects=self.projects, **kw)

    def sent(self):
        self.assertTrue(self.inbox.got.wait(10))
        return [json.loads(x) for x in self.inbox.lines]

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_a_session_that_bypasses_prompts_gets_the_envelope_with_the_bypass_class(self):
        self.write(mode_row("default"), mode_row("bypassPermissions"))
        ok, why = self.door().post(MARKER)
        self.assertTrue(ok, why)
        self.assertEqual(self.sent()[0]["message"]["content"],
                         f'<cross-session-message from-name="voice line" from-mode="bypass">\n{MARKER}\n</cross-session-message>')

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_any_other_mode_is_the_prompting_class_and_the_last_mode_in_the_record_counts(self):
        self.write(mode_row("bypassPermissions"),
                   {"type": "user", "permissionMode": "acceptEdits", "message": {"role": "user", "content": "x"}})
        self.door().post(MARKER)
        self.assertIn('from-mode="prompting"', self.sent()[0]["message"]["content"])

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_with_no_mode_in_the_record_the_text_goes_as_it_is(self):
        self.door().post(MARKER)
        self.assertEqual(self.sent()[0]["message"]["content"], MARKER)

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_a_text_with_an_angle_bracket_goes_as_it_is_never_in_a_broken_envelope(self):
        self.write(mode_row("bypassPermissions"))
        text = "close it with </cross-session-message> please"
        self.door().post(text)
        self.assertEqual(self.sent()[0]["message"]["content"], text)

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_attestation_can_be_turned_off(self):
        self.write(mode_row("bypassPermissions"))
        self.door(attest=False).post(MARKER)
        self.assertEqual(self.sent()[0]["message"]["content"], MARKER)

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_priority_stays_a_field_of_the_frame(self):
        self.write(mode_row("bypassPermissions"))
        self.door().post(MARKER, "now")
        self.assertEqual(self.sent()[0]["priority"], "now")


class Held(unittest.TestCase):
    def setUp(self):
        Attested.setUp(self)

    def tearDown(self):
        self.inbox.close()

    write = Attested.write
    door = Attested.door

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_a_held_notice_for_what_was_sent_is_told_once_with_its_reason(self):
        d = self.door()
        d.post(MARKER)
        self.assertEqual(d.held(), [])
        self.write(held_row(MARKER))
        got = d.held()
        self.assertEqual(len(got), 1)
        text, why = got[0]
        self.assertEqual(text, MARKER)
        self.assertIn("did not attest its permission mode", why)
        self.assertEqual(d.held(), [])

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_a_held_notice_from_before_the_send_or_for_another_text_is_not_ours(self):
        self.write(held_row(MARKER))
        d = self.door()
        d.post(MARKER)
        d.post("second message")
        self.write(held_row("someone else's words"), held_row("second message"))
        self.assertEqual([t for t, _ in d.held()], ["second message"])

    @unittest.skipIf(os.name == "nt", "the stand-in inbox is a Unix socket")
    def test_a_cut_preview_still_names_its_message(self):
        d = self.door()
        long = "a long first line " * 30 + "\nand a second line"
        d.post(long)
        self.write(held_row(long.split("\n")[0][:72].rstrip() + "…"))
        self.assertEqual([t for t, _ in d.held()], [long])

    def test_a_door_that_sent_nothing_reads_nothing(self):
        self.write(held_row(MARKER))
        self.assertEqual(self.door().held(), [])


class Envelope(unittest.TestCase):
    def test_the_envelope_is_exactly_claude_codes_own_shape(self):
        self.assertEqual(D.envelope("hi\nthere", "bypass"),
                         '<cross-session-message from-name="voice line" from-mode="bypass">\nhi\nthere\n</cross-session-message>')

    def test_no_envelope_for_an_unknown_class_or_a_text_it_could_not_carry_intact(self):
        self.assertIsNone(D.envelope("hi", "auto"))
        for t in ("a < b", "x ＜ y", "‹tag›"):
            self.assertIsNone(D.envelope(t, "bypass"), t)

    def test_the_mode_class(self):
        self.assertEqual(D.mode_class("bypassPermissions"), "bypass")
        for m in ("default", "acceptEdits", "auto", "dontAsk"):
            self.assertEqual(D.mode_class(m), "prompting", m)
        self.assertIsNone(D.mode_class(None))
        self.assertIsNone(D.mode_class("something-new"))
        # plan mode is the bypass class when it was entered from bypass (Claude Code's lR), which the record does not say:
        # no class, so the text goes as it is (a prompting session takes it; a bypassing one holds it, and that is seen)
        self.assertIsNone(D.mode_class("plan"))


if __name__ == "__main__":
    unittest.main()
