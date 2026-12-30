"""Tests for selectable default task/worker CLI (config, catalog, persistence, orchestrator, server/RTC, and call-page UI).

Run: .venv/bin/python -m unittest tests/test_worker_cli_picker.py
"""
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from voice_line import config  # noqa: E402
from voice_line import server  # noqa: E402
from voice_line import talker_catalog as TC  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import talker as TK  # noqa: E402
from voice_line.orchestra import tools_schema as TS  # noqa: E402


class _Store:
    def available(self): return True
    def list(self, limit=400): return []
    def find(self, sid): return None
    def writers(self, own=()): return {}
    def turn_state(self, sid): return (True, None, "")


class _InstalledAdapter:
    def __init__(self, real, ok=True):
        self._real = real
        self._ok = ok

    def __getattr__(self, k):
        return getattr(self._real, k)

    def installed(self):
        return self._ok


class _FakeDesk:
    def __init__(self):
        self.opened = []

    def ready(self): return True
    def has(self, cli, sid): return False
    def has_name(self, name): return False
    def pane_pid(self, cli, sid): return None
    def pane_pid_name(self, name): return None

    def open(self, cli, sid, argv, folder, title):
        self.opened.append((cli, sid, folder, list(argv)))
        return "opened it in a Terminal window"

    def open_named(self, name, argv, folder, title):
        self.opened.append((name, folder, list(argv)))
        return "opened it in a Terminal window"

    def rename(self, old, cli, sid): return True
    def close(self, cli, sid): return True


class ConfigAndCatalogWorkerTests(unittest.TestCase):
    def test_config_accepts_and_validates_orchestra_default_cli(self):
        cfg_empty = config.build({}, env={})
        self.assertEqual(cfg_empty.orchestra.default_cli, "")

        cfg_codex = config.build({"orchestra": {"default_cli": "codex"}}, env={})
        self.assertEqual(cfg_codex.orchestra.default_cli, "codex")

        cfg_env = config.build({"orchestra": {"default_cli": "claude"}}, env={"VOICE_LINE_ORCHESTRA_DEFAULT_CLI": "agy"})
        self.assertEqual(cfg_env.orchestra.default_cli, "agy")
        self.assertEqual(cfg_empty.orchestra.default_model, "")
        self.assertEqual(cfg_empty.orchestra.default_effort, "")
        cfg_full = config.build(
            {"orchestra": {"default_cli": "codex", "default_model": "gpt-6.3-astra", "default_effort": "xhigh"}},
            env={},
        )
        self.assertEqual((cfg_full.orchestra.default_cli, cfg_full.orchestra.default_model, cfg_full.orchestra.default_effort),
                         ("codex", "gpt-6.3-astra", "xhigh"))

        with self.assertRaises(config.ConfigError):
            config.build({"orchestra": {"default_cli": "bogus"}}, env={})

    def test_worker_catalog_snapshot_order_and_installed_flags(self):
        installed = {"claude", "codex", "agy"}
        cat = TC.TalkerCatalog(which=lambda name: f"/usr/bin/{name}" if name in installed else None, run=lambda argv: "")
        snap = cat.worker_snapshot(
            "codex",
            ("claude", "codex", "opencode", "agy", "gemini"),
            active_model="gpt-6.3-astra",
            active_effort="xhigh",
            selectable=True,
        )
        self.assertEqual(snap["cli"], "codex")
        self.assertEqual(snap["cli_label"], "Codex")
        self.assertEqual(snap["model"], "gpt-6.3-astra")
        self.assertEqual(snap["model_label"], "GPT-6.3-Astra")
        self.assertEqual(snap["effort"], "xhigh")
        self.assertTrue(snap["selectable"])
        self.assertEqual([c["id"] for c in snap["clis"]], ["claude", "codex", "agy", "opencode", "gemini"])
        by_id = {c["id"]: c for c in snap["clis"]}
        self.assertTrue(by_id["claude"]["installed"])
        self.assertTrue(by_id["agy"]["installed"])
        self.assertFalse(by_id["opencode"]["installed"])
        self.assertFalse(by_id["gemini"]["installed"])
        self.assertEqual(by_id["codex"]["efforts"], ["minimal", "low", "medium", "high", "xhigh"])
        self.assertEqual(by_id["gemini"]["efforts"], [])
        self.assertTrue(any(m["id"] == "gpt-6.3-astra" for m in by_id["codex"]["models"]))
        self.assertEqual(cat.default_worker_cli(("opencode", "agy", "gemini")), "agy")

    def test_saved_worker_cli_persists_and_respects_env_override(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            server.save_saved_worker_cli(d, "agy", "gemini-4-neon-high", "high")
            cfg = config.build({"orchestra": {"on": True}}, env={})
            self.assertEqual(
                server.load_saved_worker_cli(d, cfg=cfg, allowed=("claude", "codex", "agy"), which=lambda x: f"/bin/{x}"),
                "agy",
            )
            self.assertEqual(
                server.load_saved_worker(d, cfg=cfg, allowed=("claude", "codex", "agy"), which=lambda x: f"/bin/{x}"),
                ("agy", "gemini-4-neon-high", "high"),
            )
            # Env override wins over saved UI selection
            cfg_env = config.build({"orchestra": {"on": True}}, env={"VOICE_LINE_ORCHESTRA_DEFAULT_CLI": "codex"})
            self.assertIsNone(
                server.load_saved_worker_cli(d, cfg=cfg_env, allowed=("claude", "codex", "agy"), which=lambda x: f"/bin/{x}")
            )
            # Uninstalled CLI is ignored on restore
            self.assertIsNone(
                server.load_saved_worker_cli(d, cfg=cfg, allowed=("claude", "codex", "agy"), which=lambda x: None)
            )


class OrchestratorDefaultCliTests(unittest.TestCase):
    def test_start_session_uses_default_cli_when_omitted_and_mid_call_change_notifies_talker(self):
        with tempfile.TemporaryDirectory() as td:
            repo1 = pathlib.Path(td) / "repo1"
            repo2 = pathlib.Path(td) / "repo2"
            repo1.mkdir()
            repo2.mkdir()
            clis = ("claude", "codex", "agy", "opencode", "gemini")
            adapters = {c: _InstalledAdapter(C.adapter(c), ok=(c in ("claude", "codex", "agy"))) for c in clis}
            stores = {c: _Store() for c in clis}
            desk = _FakeDesk()
            o = O.Orchestrator(
                pathlib.Path(td) / "state",
                clis=clis,
                adapters=adapters,
                stores=stores,
                desk=desk,
                default_cli="codex",
                default_model="gpt-6.3-astra",
                default_effort="xhigh",
            )
            o.call_start()
            try:
                self.assertEqual(o.get_default_cli(), "codex")
                self.assertEqual(o.get_default_worker(), ("codex", "gpt-6.3-astra", "xhigh"))
                # Schema allows omitting cli
                self.assertNotIn("cli", TS.TOOLS["start_session"]["required"])
                self.assertIn("folder", TS.TOOLS["start_session"]["required"])

                # Omitting cli/model/effort spins up Codex with default model & effort!
                res1 = o.call("start_session", {"folder": str(repo1), "prompt": ""})
                self.assertIn("Codex", res1)
                argv1 = desk.opened[-1][-1]
                self.assertIn("gpt-6.3-astra", argv1)
                self.assertIn('model_reasoning_effort="xhigh"', argv1)

                # Explicit DIFFERENT cli override does NOT leak Codex's model/effort!
                res_override = o.call("start_session", {"cli": "claude", "folder": str(repo2), "prompt": ""})
                self.assertTrue(any(item[0] == "claude" for item in desk.opened), res_override)
                argv2 = desk.opened[-1][-1]
                self.assertNotIn("gpt-6.3-astra", argv2)
                self.assertNotIn("xhigh", argv2)

                # Seed mentions the active default task CLI, model, and effort
                seed_text = TK.seed(o, prompt_file=ROOT / "voice_line" / "prompts" / "orchestra-v2.md")
                self.assertIn("Default CLI for new tasks", seed_text)
                self.assertIn("Codex", seed_text)
                self.assertIn('cli="codex"', seed_text)
                self.assertIn("gpt-6.3-astra", seed_text)
                self.assertIn("xhigh", seed_text)

                # Mid-call UI switch notifies talker on the very next caller turn and takes effect immediately
                o.set_default_worker("agy", "gemini-4-neon-high", "high")
                note = o.on_caller_turn()
                self.assertIn("Antigravity", note)
                self.assertIn('cli="agy"', note)
                self.assertIn("gemini-4-neon-high", note)
                self.assertIn("high", note)
                # Next turn does not repeat the change note
                self.assertNotIn('cli="agy"', o.on_caller_turn())

                repo3 = pathlib.Path(td) / "repo3"
                repo3.mkdir()
                res3 = o.call("start_session", {"folder": str(repo3), "prompt": ""})
                self.assertIn("Antigravity", res3)
                argv3 = desk.opened[-1][-1]
                self.assertIn("gemini-4-neon-high", argv3)
                self.assertIn("--effort", argv3)
                self.assertIn("high", argv3)
            finally:
                o.close()

    def test_server_select_worker_cli_validates_updates_broadcasts_and_persists(self):
        with tempfile.TemporaryDirectory() as td:
            clis = ("claude", "codex", "agy", "opencode", "gemini")
            adapters = {c: _InstalledAdapter(C.adapter(c), ok=(c in ("claude", "codex", "agy"))) for c in clis}
            stores = {c: _Store() for c in clis}
            o = O.Orchestrator(pathlib.Path(td) / "state", clis=clis, adapters=adapters, stores=stores, default_cli="claude")
            try:
                posted = []

                class _FakePage:
                    def post(self, msg):
                        posted.append(msg)

                srv = object.__new__(server.Server)
                srv.orch = o
                srv.stand_in = ""
                srv.worker_cli = o.get_default_cli()
                srv.pages = {_FakePage()}
                srv.catalog = TC.TalkerCatalog(
                    which=lambda name: f"/usr/bin/{name}" if name in ("claude", "codex", "agy") else None,
                    run=lambda argv: "",
                )
                old_state, old_orch = server.STATE, server.ORCHESTRA
                server.STATE, server.ORCHESTRA = pathlib.Path(td), True
                try:
                    # Selecting an uninstalled CLI is refused cleanly
                    ok_no, err_no, _ = srv.select_worker_cli("opencode")
                    self.assertFalse(ok_no)
                    self.assertIn("not installed", err_no)
                    self.assertEqual(o.get_default_cli(), "claude")

                    # Selecting an installed CLI with model & effort updates orchestrator, broadcasts, and saves worker_cli.json
                    ok, err, payload = srv.select_worker_cli("agy", "gemini-4-neon-high", "high")
                    self.assertTrue(ok, err)
                    self.assertEqual(o.get_default_worker(), ("agy", "gemini-4-neon-high", "high"))
                    self.assertEqual(payload["cli"], "agy")
                    self.assertEqual(payload["cli_label"], "Antigravity")
                    self.assertEqual(payload["model"], "gemini-4-neon-high")
                    self.assertEqual(payload["effort"], "high")
                    self.assertEqual(posted[-1]["type"], "worker")
                    self.assertEqual(posted[-1]["cli"], "agy")
                    self.assertEqual(posted[-1]["model"], "gemini-4-neon-high")
                    self.assertEqual(posted[-1]["effort"], "high")
                    self.assertEqual(
                        server.load_saved_worker(td, allowed=clis, which=lambda x: f"/bin/{x}"),
                        ("agy", "gemini-4-neon-high", "high"),
                    )

                    # Invalid effort for the CLI is rejected cleanly
                    ok_bad, err_bad, _ = srv.select_worker_cli("claude", "opus", "bogus-effort")
                    self.assertFalse(ok_bad)
                    self.assertIn("effort", err_bad.lower())
                finally:
                    server.STATE, server.ORCHESTRA = old_state, old_orch
            finally:
                o.close()


class PageWorkerPickerTests(unittest.TestCase):
    def test_page_has_distinct_voice_and_tasks_pickers_and_valid_js(self):
        html = (ROOT / "voice_line" / "web" / "page.html").read_text(encoding="utf-8")
        for needle in (
            'id="talkerPicker"',
            'id="workerPicker"',
            'id="workerBtn"',
            'id="workerMenu"',
            'id="workerTabs"',
            'id="workerEfforts"',
            'id="workerList"',
            'id="workerCliIcon"',
            'id="workerCli"',
            'id="workerEffortTag"',
            "Voice line",
            "New sessions only",
            "Existing sessions keep their current CLI",
            "j.type === 'worker'",
            "type: 'set_worker'",
            "api/worker",
            "worker: rtcWorker",
        ):
            self.assertIn(needle, html)
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertGreaterEqual(len(scripts), 2)
        for i, code in enumerate(scripts):
            r = subprocess.run(["node", "--check", "-"], input=code, text=True, capture_output=True)
            self.assertEqual(r.returncode, 0, f"script[{i}] JS syntax error: {r.stderr}")

    def test_prompts_and_schema_suggest_resuming_idle_session_before_starting_new(self):
        v2 = (ROOT / "voice_line" / "prompts" / "orchestra-v2.md").read_text(encoding="utf-8").lower()
        v1 = (ROOT / "voice_line" / "prompts" / "orchestra.md").read_text(encoding="utf-8").lower()
        for doc in (v2, v1):
            self.assertIn("idle", doc)
            self.assertIn("resume", doc)
        self.assertIn("idle", TK.TURN_RULE.lower())
        self.assertIn("resume", TK.TURN_RULE.lower())
        self.assertIn("idle", TS.TOOLS["start_session"]["description"].lower())
        self.assertIn("resume", TS.TOOLS["start_session"]["description"].lower())


if __name__ == "__main__":
    unittest.main()
