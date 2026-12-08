"""Tests for graceful restart, Gemini CLI support, and dynamic arrow-key setup wizard."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from voice_line import cli as CLI  # noqa: E402
from voice_line import config  # noqa: E402
from voice_line import machine as M  # noqa: E402
from voice_line import service as SVC  # noqa: E402
from voice_line import system as SYS  # noqa: E402
from voice_line import wizard as W  # noqa: E402
from voice_line.orchestra import clis as CLIS  # noqa: E402
from voice_line.orchestra import guide as G  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import tools_schema as TS  # noqa: E402
from voice_line.orchestra import transcript as X  # noqa: E402

from tests.fake_machine import FakeMachine  # noqa: E402
from tests import orchestra_util as OU  # noqa: E402


class GracefulRestartTests(unittest.TestCase):
    def _cfg_with_key(self, tmp):
        kf = pathlib.Path(tmp) / "key"
        kf.write_text("secret-key\n")
        return config.build({"line": {"port": 9012, "key_file": str(kf)}}, env={})

    def test_active_call_reads_state_and_handles_errors(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self._cfg_with_key(d)
            self.assertEqual(SVC.active_call(cfg, fetch=lambda _u: {"call": "call-42"}), "call-42")
            self.assertIsNone(SVC.active_call(cfg, fetch=lambda _u: {"call": None}))
            self.assertIsNone(SVC.active_call(cfg, fetch=lambda _u: None))

    def test_wait_for_idle_polls_until_call_ends(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self._cfg_with_key(d)
            states = iter([{"call": "c1"}, {"call": "c1"}, {"call": None}])
            sleeps = []
            logs = []
            ok = SVC.wait_for_idle(cfg, poll_s=0.5, timeout_s=10.0, fetch=lambda _u: next(states),
                                   sleep=sleeps.append, out=logs.append)
            self.assertTrue(ok)
            self.assertEqual(len(sleeps), 2)
            self.assertTrue(any("call c1 is active" in s for s in logs))
            self.assertTrue(any("call c1 ended" in s for s in logs))

    def test_wait_for_idle_times_out_when_call_stays_active(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self._cfg_with_key(d)
            logs = []
            ok = SVC.wait_for_idle(cfg, poll_s=0.05, timeout_s=0.05, fetch=lambda _u: {"call": "c9"},
                                   sleep=lambda _s: None, out=logs.append)
            self.assertFalse(ok)
            self.assertTrue(any("timed out" in s for s in logs))

    def test_restart_launchd_waits_then_kickstarts_loaded_services(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self._cfg_with_key(d)
            states = iter([{"call": "c7"}, {"call": None}])
            cmds = []

            def fake_run(argv, timeout=20):
                cmds.append(argv)
                if argv[1] == "print" and "voice-line-rtc" in argv[2]:
                    return 1, "not loaded"
                return 0, ""

            logs = []
            rc = SVC.restart(cfg, wait=True, poll_s=0.2, platform=SYS.MacOS(), run=fake_run,
                             fetch=lambda _u: next(states), sleep=lambda _s: None, out=logs.append)
            self.assertEqual(rc, 0)
            self.assertTrue(any(a[:3] == ["launchctl", "kickstart", "-k"] and "local.voice-line" in a[3] for a in cmds))
            self.assertFalse(any(a[:3] == ["launchctl", "kickstart", "-k"] and "voice-line-rtc" in a[3] for a in cmds))

    def test_restart_systemd_and_wait_only_and_cli_wiring(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self._cfg_with_key(d)
            cmds = []
            rc = SVC.restart(cfg, wait=False, platform=SYS.Linux(),
                             run=lambda argv, timeout=20: (cmds.append(argv) or (0, "")), out=lambda _s: None)
            self.assertEqual(rc, 0)
            self.assertIn(["systemctl", "--user", "restart", "voice-line"], cmds)
            self.assertIn(["systemctl", "--user", "restart", "voice-line-rtc"], cmds)

            # --wait-only does not restart anything
            cmds.clear()
            rc2 = SVC.restart(cfg, wait=True, wait_only=True, platform=SYS.MacOS(),
                              run=lambda argv, timeout=20: (cmds.append(argv) or (0, "")),
                              fetch=lambda _u: {"call": None}, out=lambda _s: None)
            self.assertEqual(rc2, 0)
            self.assertEqual(cmds, [])

            # CLI subcommand `voice-line restart --wait-only`
            cfg_file = pathlib.Path(d) / "voice-line.toml"
            cfg_file.write_text(f'[line]\nport = 9012\nkey_file = "{d}/key"\n')
            with patch.object(SVC, "restart", return_value=0) as mock_r:
                rc3 = CLI.main(["--config", str(cfg_file), "restart", "--wait-only", "--poll", "1.5", "--timeout", "30"])
                self.assertEqual(rc3, 0)
                mock_r.assert_called_once()
                _, kw = mock_r.call_args
                self.assertTrue(kw["wait"])
                self.assertTrue(kw["wait_only"])
                self.assertEqual(kw["poll_s"], 1.5)
                self.assertEqual(kw["timeout_s"], 30.0)


class GeminiCliIntegrationTests(unittest.TestCase):
    def test_gemini_registered_across_schema_config_and_guide(self):
        self.assertIn("gemini", CLIS.CLIS)
        self.assertIn("gemini", TS.CLIS)
        self.assertIn("gemini", config.SECTIONS["orchestra"]["clis"].default)
        self.assertIn("gemini", S.STORES)
        self.assertIn("gemini", CLIS.ADAPTERS)
        self.assertIn("gemini", G.COMMANDS)
        self.assertIn("gemini", M.CLIS)

    def test_gemini_adapter_argv_and_stateful_stream_json_parser(self):
        gem = CLIS.Gemini()
        start = gem.start_argv("/tmp", "say hi", CLIS.Settings(model="gemini-2.5-pro", permission="auto_edit"))
        self.assertEqual(start[:4], ["gemini", "-p", "say hi", "-o"])
        self.assertIn("stream-json", start)
        self.assertIn("--model", start)
        self.assertIn("gemini-2.5-pro", start)
        self.assertIn("--approval-mode", start)
        self.assertIn("auto_edit", start)

        res = gem.resume_argv("ses-1", "next step", CLIS.Settings(model="gemini-2.5-flash"), "/tmp")
        self.assertIn("--resume", res)
        self.assertIn("ses-1", res)
        self.assertEqual(gem.models_argv(), ["gemini", "--list-models"])

        p1, p2 = gem.new_parser(), gem.new_parser()
        self.assertEqual(p1(json.dumps({"type": "init", "session_id": "g-1"})), [("session", "g-1")])
        self.assertEqual(p2(json.dumps({"type": "init", "session_id": "g-2"})), [("session", "g-2")])
        # Delta assistant chunks buffer independently per parser
        self.assertEqual(p1(json.dumps({"type": "message", "role": "assistant", "content": "Hello ", "delta": True})), [])
        self.assertEqual(p2(json.dumps({"type": "message", "role": "assistant", "content": "Other", "delta": True})), [])
        self.assertEqual(p1(json.dumps({"type": "message", "role": "assistant", "content": "world", "delta": True})), [])
        # tool_use flushes buffered text then emits tool
        self.assertEqual(
            p1(json.dumps({"type": "tool_use", "tool_name": "read_file", "parameters": {"path": "a.py"}})),
            [("text", "Hello world"), ("tool", "read_file", {"path": "a.py"})],
        )
        # result flushes p2's buffer and emits end
        self.assertEqual(
            p2(json.dumps({"type": "result", "status": "success"})),
            [("text", "Other"), ("end", "finished", "")],
        )
        self.assertEqual(
            p1(json.dumps({"type": "result", "status": "error", "error": {"message": "rate limit"}})),
            [("end", "failed", "rate limit")],
        )

    def test_gemini_store_and_transcript_follower(self):
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d)
            gdir = home / ".gemini"
            gdir.mkdir(parents=True)
            (gdir / "projects.json").write_text(json.dumps({"projects": {"/Users/dev/app": "app"}}))
            chats = gdir / "tmp" / "app" / "chats"
            chats.mkdir(parents=True)
            sf = chats / "session-2026-12-08-abc.json"
            doc = {
                "sessionId": "gem-uuid-123",
                "startTime": "2026-12-08T10:00:00.000Z",
                "lastUpdated": "2026-12-08T10:01:00.000Z",
                "messages": [
                    {"id": "1", "timestamp": "2026-12-08T10:00:00.000Z", "type": "user", "content": "fix tests"},
                    {
                        "id": "2",
                        "timestamp": "2026-12-08T10:00:30.000Z",
                        "type": "gemini",
                        "content": "Checking files now.",
                        "toolCalls": [{"name": "replace", "args": {"file_path": "/Users/dev/app/x.py"}}],
                    },
                ],
            }
            sf.write_text(json.dumps(doc))

            st = S.GeminiStore(home=home)
            items = st.list()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0].id, "gem-uuid-123")
            self.assertEqual(items[0].folder, "/Users/dev/app")
            self.assertEqual(items[0].first, "fix tests")
            self.assertIsNotNone(st.find("gem-uuid-123"))

            view = st.read("gem-uuid-123")
            self.assertEqual(view["id"], "gem-uuid-123")
            self.assertEqual(len(view["turns"]), 1)
            self.assertEqual(view["turns"][0]["user"], "fix tests")
            self.assertIn("Checking files now.", view["turns"][0]["said"])
            self.assertEqual(view["turns"][0]["tools"], 1)

            # Transcript events & incremental Follower
            evs = X.events("gemini", sf, 0.0)
            self.assertEqual([e["k"] for e in evs], ["user", "tool", "said", "end"])
            self.assertEqual(evs[1]["kind"], "edit")
            self.assertEqual(evs[1]["path"], "/Users/dev/app/x.py")

            fol = X.Follower("gemini", sf, 0.0)
            self.assertEqual(len(fol.events), 4)
            self.assertEqual(fol.poll(), [])
            doc["messages"].append({"id": "3", "timestamp": "2026-12-08T10:02:00.000Z", "type": "gemini", "content": "All green."})
            sf.write_text(json.dumps(doc))
            more = fol.poll()
            self.assertEqual([e["k"] for e in more], ["said", "end"])
            self.assertEqual(more[0]["text"], "All green.")

    def test_orchestrator_runs_gemini_session_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            bins = OU.fake_bin(tmp / "bin")
            stores = {"gemini": S.GeminiStore(home=tmp / "gemini_home")}
            adapters = {"gemini": CLIS.Gemini(bins["gemini"])}
            updates = []
            orch = O.Orchestrator(state_dir=tmp / "state", clis=("gemini",), stores=stores, adapters=adapters,
                                  on_update=updates.append)
            try:
                out = orch.call("start_session", {"cli": "gemini", "folder": str(tmp), "prompt": "hello gemini"})
                self.assertIn("started", out.lower())
                ok = OU.wait(lambda: any("echo: hello gemini" in u for u in updates), 10)
                self.assertTrue(ok, f"updates={updates}")
                self.assertTrue(OU.wait(lambda: any("finished its turn" in u for u in updates), 10))
            finally:
                orch.close()


class DynamicArrowWizardTests(unittest.TestCase):
    def _fake_machine(self, tmp, *, clis=("claude", "gemini"), ram_gb=16, tailscale="my-mac.ts.net", keychain=True,
                      git_name="Alex Dev"):
        home = pathlib.Path(tmp) / "home"
        home.mkdir(parents=True, exist_ok=True)
        installed = {c: "1.2.3" for c in clis}
        if keychain:
            installed["security"] = "1.0"
        return FakeMachine(
            home,
            installed=installed,
            ram_gb=ram_gb,
            tailscale=tailscale,
            lan="192.168.1.50",
            page_up=True,
            rc={"git config": (0, git_name + "\n")},
            platform=SYS.MacOS(),
        )

    def test_select_one_many_and_confirm_tui_primitives(self):
        out = []
        keys = iter(["down", "down", "up", "enter"])
        got = W._select_one("Pick one", ["a", "b", "c"], "a", read_key=lambda: next(keys), write=out.append)
        self.assertEqual(got, "b")

        # Digit shortcut & Esc returns default
        keys2 = iter(["3", "enter"])
        self.assertEqual(W._select_one("Pick", ["a", "b", "c"], "a", read_key=lambda: next(keys2), write=out.append), "c")
        keys3 = iter(["down", "esc"])
        self.assertEqual(W._select_one("Pick", ["a", "b", "c"], "a", read_key=lambda: next(keys3), write=out.append), "a")

        # Multi-select: toggle first off, move down, toggle second on, confirm
        keys4 = iter(["space", "down", "space", "enter"])
        got_m = W._select_many("Pick many", ["claude", "codex", "gemini"], ["claude"],
                               read_key=lambda: next(keys4), write=out.append)
        self.assertEqual(got_m, ["codex"])

        # Multi-select 'a' toggles all
        keys5 = iter(["a", "enter"])
        self.assertEqual(W._select_many("All", ["a", "b"], [], read_key=lambda: next(keys5), write=out.append), ["a", "b"])

        # Confirm inline toggle
        keys6 = iter(["right", "enter"])
        self.assertTrue(W._confirm_tui("Proceed?", default=False, read_key=lambda: next(keys6), write=out.append))
        keys7 = iter(["n"])
        self.assertFalse(W._confirm_tui("Proceed?", default=True, read_key=lambda: next(keys7), write=out.append))

    def test_wizard_detect_and_express_tui_flow_minimal_questions(self):
        with tempfile.TemporaryDirectory() as d:
            cfg_path = pathlib.Path(d) / "voice-line.toml"
            m = self._fake_machine(d, clis=("claude", "gemini"), ram_gb=16, tailscale="box.ts.net", git_name="Alex Dev")

            # Express flow with cached models:
            # 1) setup_mode -> Enter (express)
            # 2) name -> "" (uses git_name "Alex")
            # 3) tailscale_serve -> n
            # 4) start_service -> n
            # 5) self_test -> n
            tui_keys = iter(["enter", "n", "n", "n"])
            prompts_asked = []

            def fake_inp(prompt):
                prompts_asked.append(prompt)
                return ""

            logs = []
            tui_buf = []
            ans = W.Answers(interactive=True, inp=fake_inp, out=logs.append, use_tui=True,
                            read_key=lambda: next(tui_keys), tui_write=tui_buf.append)
            with patch.object(W.Wizard, "_models_cached", return_value=True):
                w = W.Wizard(cfg_path, ans, machine=m, out=logs.append, service_folder=pathlib.Path(d) / "svc",
                             sleep=lambda _s: None)
                env = w.detect()
                self.assertEqual(env["have"], ["claude", "gemini"])
                self.assertEqual(env["talkers"], ["claude"])
                self.assertEqual(env["git_name"], "Alex")
                self.assertTrue(env["models_ready"])

                rc = w.run()
            self.assertEqual(rc, 0)
            # Only 1 text prompt (name) was asked; all TUI menus + redundant questions skipped!
            self.assertEqual(len(prompts_asked), 1)
            data = tomllib.loads(cfg_path.read_text())
            self.assertEqual(data["line"]["caller_name"], "Alex")
            self.assertEqual(data["orchestra"]["clis"], ["claude", "gemini"])
            self.assertEqual(data["session"]["provider"], "claude")
            self.assertEqual(data["copy"]["model"], "sonnet")
            self.assertEqual(data["rtc"]["mode"], "live")
            self.assertTrue(any("Gemini CLI:" in ln for ln in logs))

    def test_custom_tui_skips_redundant_prompts_when_auto_detected(self):
        with tempfile.TemporaryDirectory() as d:
            cfg_path = pathlib.Path(d) / "voice-line.toml"
            # Only 1 CLI installed (claude), 16 GB RAM, no keychain, models cached -> skips install, clis, talker,
            # two_recognisers, fetch_models, and keychain questions!
            m = self._fake_machine(d, clis=("claude",), ram_gb=16, tailscale=None, keychain=False)
            logs = []
            tui_buf = []
            # Step talker asks only model (Enter -> sonnet), step models asks nothing, step reach asks reach (Enter -> local)
            tui_keys = iter(["enter", "enter"])
            ans = W.Answers(interactive=True, inp=lambda _p: "", out=logs.append, use_tui=True,
                            read_key=lambda: next(tui_keys), tui_write=tui_buf.append)
            with patch.object(W.Wizard, "_models_cached", return_value=True):
                w = W.Wizard(cfg_path, ans, machine=m, out=logs.append, sleep=lambda _s: None)
                rc = w.run(steps=["talker", "models", "reach"])
            self.assertEqual(rc, 0)
            with self.assertRaises(StopIteration):
                next(tui_keys)
            self.assertTrue(any("auto-detected" in ln for ln in logs))
            self.assertTrue(any("already downloaded" in ln for ln in logs))


if __name__ == "__main__":
    unittest.main()
