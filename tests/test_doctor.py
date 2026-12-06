"""voice-line doctor: one line per check, ok / warn / FAIL, with what to do; exit 1 only on a failure. A stand-in machine
(tests/fake_machine.py), a temporary home and configuration. Run: python3 -m unittest tests.test_doctor"""
import io
import json
import os
import pathlib
import sys
import tempfile
import time
import tomllib
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from voice_line import doctor  # noqa: E402
from voice_line import pick  # noqa: E402
from fake_machine import FakeMachine  # noqa: E402

SID = "00000000-0000-4000-8000-0000000000d1"
NEWER = "00000000-0000-4000-8000-0000000000d2"


class Doctor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.home = self.d / "home"
        self.cfg = self.d / "voice-line.toml"
        self.key = self.d / "key"
        self.key.write_text("k" * 43 + "\n")
        os.chmod(self.key, 0o600)
        self.models = self.d / "models"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, extra=""):
        self.cfg.write_text(f"""[line]
key_file = "{self.key}"
caller_name = ""
[session]
provider = "claude"
[copy]
model = "sonnet"
[orchestra]
on = true
[handoff]
attest = true
[models]
hf_home = "{self.models}/hf"
parakeet_dir = "{self.models}/parakeet"
{extra}""")

    def with_id(self):
        self.cfg.write_text(self.cfg.read_text().replace('provider = "claude"', f'provider = "claude"\nid = "{SID}"'))

    def record(self, sid, rows=(), age_s=0.0, folder="/w/app"):
        d = self.home / ".claude/projects" / pick.folder_slug(folder)
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{sid}.jsonl"
        p.write_text("".join(json.dumps(r) + "\n" for r in [{"type": "user", "cwd": folder}, *rows]))
        t = time.time() - age_s
        os.utime(p, (t, t))
        return p

    def run_doctor(self, machine=None, fix=False):
        out = io.StringIO()
        m = machine or FakeMachine(self.home, installed={"claude": "2.1.337"}, services={"voice-line": True,
                                                                                         "voice-line-rtc": True})
        code = doctor.run(self.cfg, machine=m, env={}, fix=fix, out=lambda s: out.write(s + "\n"))
        return code, out.getvalue()

    def models_present(self):
        from voice_line import fetch_models as M
        for repo in (M.MOONSHINE[0], M.POCKET[0]):
            (self.models / "hf/hub" / f"models--{repo.replace('/', '--')}").mkdir(parents=True)
        (self.models / "parakeet").mkdir(parents=True)
        for n in M.PARAKEET[2]:
            (self.models / "parakeet" / n).write_text("x")

    def test_a_healthy_line_has_no_failure(self):
        self.write()
        self.models_present()
        code, text = self.run_doctor()
        self.assertEqual(code, 0, text)
        self.assertIn("ok   orchestra mode is on", text)
        self.assertIn("Claude Code 2.1.337", text)

    def test_an_old_file_without_orchestra_on_is_told_and_fix_adds_it_after_a_backup(self):
        self.cfg.write_text(f'[line]\nkey_file = "{self.key}"\n[session]\nprovider = "claude"\nid = "{SID}"\n'
                            '[copy]\nmodel = "sonnet"\n')
        self.record(SID)
        code, text = self.run_doctor()
        self.assertIn("orchestra.on is not in your file", text)
        self.assertIn("orchestra mode is off", text)
        code, text = self.run_doctor(fix=True)
        self.assertIn("added", text)
        self.assertIn("on", tomllib.loads(self.cfg.read_text())["orchestra"])
        self.assertTrue(list(self.d.glob("voice-line.toml.bak-*")))

    def test_an_unknown_setting_is_a_failure_naming_it(self):
        self.write('[speech]\ncolour = "blue"\n')
        code, text = self.run_doctor()
        self.assertEqual(code, 1)
        self.assertIn("speech.colour", text)

    def test_a_stale_fixed_session_id_is_told_with_the_newer_session(self):
        self.write()
        self.with_id()
        self.record(SID, age_s=5 * 86400)
        self.record(NEWER)
        code, text = self.run_doctor()
        self.assertIn("session.id", text)
        self.assertIn("newer session", text)
        self.assertIn("session.pick", text)

    def test_a_fixed_id_no_process_holds_while_a_newer_session_is_live_is_told(self):
        self.write()
        self.with_id()
        self.record(SID, age_s=3 * 3600)
        self.record(NEWER)
        m = FakeMachine(self.home, installed={"claude": "2.1.337"}, services={"voice-line": True, "voice-line-rtc": True})
        code, text = self.run_doctor(machine=m)
        self.assertNotIn("may be stale", text)                       # (three hours apart, neither live: nothing to say)
        m.live = {NEWER}
        code, text = self.run_doctor(machine=m)
        self.assertIn("may be stale", text)
        self.assertIn(NEWER, text)

    def test_held_messages_in_the_session_s_record_are_told(self):
        self.write()
        self.with_id()
        held = {"type": "system", "subtype": "informational", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                "content": "Held peer message — from an unidentified session; preview: «hello» — not delivered "
                           "to Claude (1 held). The sender did not attest its permission mode."}
        self.record(SID, rows=[held])
        code, text = self.run_doctor()
        self.assertIn("held 1 message", text)
        self.assertIn("hello", text)

    def test_missing_pieces_say_what_to_run(self):
        self.write()
        self.key.unlink()
        m = FakeMachine(self.home, installed={}, services={"voice-line": False, "voice-line-rtc": False})
        code, text = self.run_doctor(machine=m)
        self.assertEqual(code, 1)
        self.assertIn("voice-line make-key", text)
        self.assertIn("voice-line fetch-models", text)
        self.assertIn("claude is not installed", text)
        self.assertIn("not running", text)

    def test_the_page_answers_when_the_service_runs(self):
        self.write()
        m = FakeMachine(self.home, installed={"claude": "2.1.337"}, services={"voice-line": True, "voice-line-rtc": True},
                        page_up=True)
        code, text = self.run_doctor(machine=m)
        self.assertIn("the page answers", text)
        self.assertTrue(m.urls and m.urls[0].startswith("http://127.0.0.1:8820/api/state?k="))
        self.assertNotIn("k" * 43, text)                                 # (the key is never printed)


if __name__ == "__main__":
    unittest.main()
