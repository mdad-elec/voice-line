"""voice-line setup (voice_line/wizard.py) in its scripted mode (an answers file, or --yes): every step writes the user's
configuration in place, re-running changes nothing, and nothing outside the configuration is changed or run without a yes
(installing a CLI, Claude Code's settings, the models, `tailscale serve`, the keychain, the service, the self-test). A
stand-in machine (tests/fake_machine.py), a temporary home. Run: python3 -m unittest tests.test_setup"""
import io
import json
import pathlib
import sys
import tempfile
import tomllib
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from voice_line import wizard as W  # noqa: E402
from fake_machine import FakeMachine  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.home = self.d / "home"
        (self.home / ".claude").mkdir(parents=True)
        self.cfg = self.d / "cfg" / "voice-line.toml"
        self.out = io.StringIO()
        self.fetched, self.tests = [], []

    def tearDown(self):
        self.tmp.cleanup()

    def machine(self, **kw):
        kw.setdefault("installed", {"claude": "2.1.337"})
        return FakeMachine(self.home, **kw)

    def wizard(self, answers=None, machine=None, steps=None, yes=False):
        self.m = machine or self.machine()
        w = W.Wizard(self.cfg, W.Answers(answers or {}, yes=yes, out=self.say), machine=self.m, out=self.say,
                     fetch=lambda cfg, yes: self.fetched.append(yes) or 0,
                     self_test=lambda cli, model: (self.tests.append((cli, model)) or (True, ["sent: confirmed",
                                                                                              "steered: confirmed"])),
                     service_folder=self.d / "agents", sleep=lambda s: None)
        code = w.run(steps)
        return code, w

    def say(self, text=""):
        self.out.write(str(text) + "\n")

    def values(self):
        return tomllib.loads(self.cfg.read_text())

    def backups(self):
        return sorted(self.cfg.parent.glob("voice-line.toml.bak-*"))


class Name_and_talker(Base):
    def test_the_name_goes_into_the_configuration_only(self):
        self.wizard({"name": "Sam"}, steps=["name"])
        self.assertEqual(self.values()["line"]["caller_name"], "Sam")
        self.assertEqual(self.cfg.stat().st_mode & 0o777, 0o600)

    def test_a_second_run_with_the_same_answers_changes_nothing(self):
        a = {"name": "Sam", "provider": "claude", "model": "sonnet", "orchestra": True, "clis": ["claude"]}
        self.wizard(a, steps=["name", "clis", "talker"])
        before = self.cfg.read_text()
        self.wizard(a, steps=["name", "clis", "talker"])
        self.assertEqual(self.cfg.read_text(), before)
        self.assertEqual(self.backups(), [])

    def test_an_old_file_is_backed_up_once_and_gets_what_it_lacked(self):
        self.cfg.parent.mkdir(parents=True)
        self.cfg.write_text('[session]\nprovider = "claude"\nid = "abc"\n[copy]\nmodel = "sonnet"\n')
        code, _ = self.wizard({"orchestra": True}, steps=["clis"])
        self.assertTrue(self.values()["orchestra"]["on"])
        self.assertEqual(len(self.backups()), 1)
        self.assertIn("orchestra.on", self.out.getvalue())                # (what was missing is said)

    def test_a_full_run_leaves_no_decisive_setting_missing(self):
        # (doctor warns about each one a file lacks: right after a setup it has nothing to warn about)
        from voice_line import settings_file as F
        self.wizard(yes=True)
        self.assertEqual(F.missing(self.values()), [])
        before = self.cfg.read_text()
        self.wizard(yes=True)
        self.assertEqual(self.cfg.read_text(), before)

    def test_the_talker_and_its_model(self):
        self.wizard({"provider": "claude", "model": "haiku"}, steps=["talker"])
        v = self.values()
        self.assertEqual((v["session"]["provider"], v["copy"]["model"]), ("claude", "haiku"))
        self.assertIn(["/fake/bin/claude", "auth", "status"], self.m.ran)  # (the CLI's own login is checked)


class CLIs(Base):
    def test_installed_clis_are_found_with_their_versions_and_attached(self):
        m = self.machine(installed={"claude": "2.1.337", "codex": "0.99.0"})
        self.wizard({"clis": ["claude", "codex"], "orchestra": True}, machine=m, steps=["clis"])
        self.assertEqual(self.values()["orchestra"]["clis"], ["claude", "codex"])
        text = self.out.getvalue()
        self.assertIn("Claude Code 2.1.337", text)
        self.assertIn("Codex 0.99.0", text)
        self.assertIn(["/fake/bin/codex", "queue", "--help"], m.ran)     # (Codex: its queue is checked)

    def test_a_missing_cli_s_install_command_is_shown_and_run_only_on_yes(self):
        self.wizard({}, steps=["clis"])
        self.assertIn("npm install -g @openai/codex", self.out.getvalue())
        self.assertFalse(any(isinstance(r, str) and "codex" in r for r in self.m.ran))
        self.wizard({"install": ["codex"]}, steps=["clis"])
        self.assertIn("npm install -g @openai/codex", self.m.ran)

    def test_claude_s_settings_are_left_alone_without_an_explicit_yes(self):
        s = self.home / ".claude/settings.json"
        s.write_text(json.dumps({"model": "opus", "permissions": {"allow": ["Bash(ls)"]}}))
        self.wizard({}, steps=["clis"], yes=True)                         # (--yes never opts in)
        self.assertEqual(json.loads(s.read_text()), {"model": "opus", "permissions": {"allow": ["Bash(ls)"]}})
        self.assertIn("crossSessionInbound", self.out.getvalue())          # (explained)

    def test_cross_session_inbound_is_merged_after_a_backup_on_yes(self):
        s = self.home / ".claude/settings.json"
        s.write_text(json.dumps({"model": "opus"}))
        self.wizard({"claude_accept_inbound": True}, steps=["clis"])
        self.assertEqual(json.loads(s.read_text()), {"model": "opus", "crossSessionInbound": "accept"})
        self.assertEqual(len(list(s.parent.glob("settings.json.bak-*"))), 1)


class Models_and_reach(Base):
    def test_a_small_machine_hears_with_one_recogniser_and_models_come_only_on_yes(self):
        self.wizard({}, machine=self.machine(ram_gb=6), steps=["models"])
        self.assertEqual(self.values()["models"]["parakeet_dir"], "")
        self.assertEqual(self.fetched, [])
        self.wizard({"fetch_models": True}, steps=["models"])
        self.assertEqual(self.fetched, [True])

    def test_tailscale_gives_the_https_address_and_a_qr_code(self):
        m = self.machine(tailscale="box.example-net.ts.net")
        self.wizard({"reach": "tailscale"}, machine=m, steps=["reach"])
        v = self.values()
        self.assertEqual(v["rtc"]["mode"], "live")
        key = pathlib.Path(v["line"]["key_file"]).read_text().strip()     # (made, since there was none)
        text = self.out.getvalue()
        self.assertIn(f"https://box.example-net.ts.net:8443/rtc/?k={key}", text)
        self.assertIn("\x1b[30;47m", text)                                  # (the QR code)
        self.assertIn("tailscale serve --bg --https=8443 --set-path /rtc http://127.0.0.1:8821/rtc", text)
        self.assertFalse(any("tailscale" in str(r) for r in m.ran))          # (shown, not run, without a yes)

    def test_on_this_machine_only(self):
        self.wizard({"reach": "local"}, steps=["reach"])
        self.assertIn("http://127.0.0.1:8820/?k=", self.out.getvalue())

    def test_the_page_key_can_live_in_the_keychain(self):
        m = self.machine(installed={"claude": "2.1.337", "security": "1"})          # (macOS's keychain tool)
        self.wizard({"reach": "local", "keychain": True}, machine=m, steps=["reach"])
        v = self.values()
        self.assertTrue(v["line"]["key_command"].startswith("security find-generic-password"))
        key = pathlib.Path(v["line"]["key_file"]).read_text().strip()
        self.assertTrue(any(key in i for i in self.m.inputs))              # (given on stdin ...)
        self.assertFalse(any(key in " ".join(map(str, r)) for r in self.m.ran if isinstance(r, list)))   # (... never argv)


    def test_linux_keeps_it_with_secret_tool_and_with_no_keychain_the_key_stays_in_its_file(self):
        m = self.machine(installed={"claude": "2.1.337", "secret-tool": "1"})
        self.wizard({"reach": "local", "keychain": True}, machine=m, steps=["reach"])
        self.assertTrue(self.values()["line"]["key_command"].startswith("secret-tool lookup"))
        self.cfg.unlink()
        self.wizard({"reach": "local", "keychain": True}, steps=["reach"])
        self.assertNotIn("key_command", self.values()["line"])
        self.assertIn("no system keychain found", self.out.getvalue())


class Sounds_service_selftest(Base):
    def test_a_sound_per_state_with_a_preview(self):
        self.wizard({"preview": True, "sound.tool": "builtin:thinking-boop"}, steps=["sounds"])
        self.assertEqual(self.values()["tool_sound"]["file"], "builtin:thinking-boop")
        self.assertEqual(len(self.m.played), len(set(self.m.played)))      # (each sound once)
        self.assertTrue(self.m.played)

    def test_a_set_is_chosen_and_only_a_state_that_differs_from_it_is_written(self):
        self.wizard({"sound_set": "warm", "sound.held": "builtin:retro-none-such", "sound.error": "builtin:error-drop",
                     "sound.tool": "builtin:warm-tool"}, steps=["sounds"])
        v = self.values()
        self.assertEqual(v["sounds"]["set"], "warm")
        self.assertEqual(v["event_sound"]["error"], "builtin:error-drop")         # (differs from warm's: written)
        self.assertNotIn("file", v.get("tool_sound", {}))                         # (warm's own: left to the set)
        self.assertNotIn("held", v.get("event_sound", {}))                        # (not a packaged sound: the default)
        before = self.cfg.read_text()
        self.wizard({"sound_set": "warm", "sound.error": "builtin:error-drop"}, steps=["sounds"])
        self.assertEqual(self.cfg.read_text(), before)

    def test_a_sound_per_state_is_asked_only_on_a_yes(self):
        asked = []

        def inp(prompt):
            asked.append(prompt)
            return ""

        self.m = self.machine()
        w = W.Wizard(self.cfg, W.Answers(interactive=True, inp=inp, out=lambda *a: None), machine=self.m,
                     out=lambda *a: None)
        w.run(["sounds"])
        self.assertEqual([p for p in asked if p.startswith("The sound when")], [])     # (Enter: the set covers it)
        self.assertTrue(any(p.startswith("Pick a different sound for single states?") for p in asked))
        asked.clear()
        w = W.Wizard(self.cfg, W.Answers({"sound_states": True}, interactive=True, inp=inp, out=lambda *a: None),
                     machine=self.m, out=lambda *a: None)
        w.run(["sounds"])
        states = [p for p in asked if p.startswith("The sound when")]
        self.assertEqual(len(states), len(W.SOUND_STATES))
        self.assertTrue(all("builtin:error-drop/" not in p for p in states))       # (the hint, not 35 names)

    def test_the_service_is_written_and_started_only_on_yes_then_its_health_is_checked(self):
        self.wizard({}, steps=["reach", "service"])
        self.assertTrue((self.d / "agents").exists())
        self.assertFalse(any(r and r[0] in ("launchctl", "systemctl") for r in self.m.ran if isinstance(r, list)))
        m = self.machine(page_up=True)
        self.wizard({"start_service": True}, machine=m, steps=["service"])
        self.assertTrue(any(r and r[0] in ("launchctl", "systemctl") for r in m.ran if isinstance(r, list)))
        self.assertIn("the line answers", self.out.getvalue())

    def test_the_self_test_runs_only_on_yes_and_reports_both_messages(self):
        self.wizard({}, steps=["selftest"], yes=True)
        self.assertEqual(self.tests, [])
        self.wizard({"self_test": True}, steps=["selftest"])
        self.assertEqual(len(self.tests), 1)
        self.assertIn("steered: confirmed", self.out.getvalue())

    def test_everything_with_yes_never_touches_the_outside(self):
        code, _ = self.wizard({}, yes=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.fetched, [])
        self.assertEqual(self.tests, [])
        self.assertEqual(self.m.played, [])                                 # (no sound played)
        self.assertFalse([r for r in self.m.ran if isinstance(r, str)])     # (no install, no shell line run)


class Interactive(Base):
    def test_questions_are_asked_at_the_terminal_with_their_defaults(self):
        replies = iter(["Sam", "", "", "", "", "carrier-pigeon", "codex", "o4-mini"])   # (name, install, orchestra, clis,
        #   Claude settings, the talker twice, its model)
        asked = []

        def inp(q):
            asked.append(q)
            return next(replies)
        a = W.Answers({}, interactive=True, inp=inp, out=self.say)
        w = W.Wizard(self.cfg, a, machine=self.machine(installed={"claude": "2.1.337", "codex": "0.99.0"}), out=self.say)
        w.run(["name", "clis", "talker"])
        v = self.values()
        self.assertEqual((v["line"]["caller_name"], v["session"]["provider"], v["copy"]["model"]), ("Sam", "codex", "o4-mini"))
        self.assertTrue(any("[Y/n]" in q for q in asked))                  # (orchestra: on by default)
        self.assertIn("one of: claude, codex", self.out.getvalue())       # (an answer that is not an option is asked again)


if __name__ == "__main__":
    unittest.main()
