"""Regression tests for:
1. Clean-speech clock-hole tolerance in hearing.AcousticEvidence.rejection (fixes the 02:17Z dropped transcription bug
   where a 94 ms WebRTC clock hole in a 22.19 s clean utterance discarded all 19.81 s of speech unread).
2. Antigravity talker (`agy`) full built-in tool grants + Chrome DevTools MCP (`chrome_devtools`) browser wiring and
   call-page formatting.
"""
import json
import pathlib
import sys
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from voice_line import config  # noqa: E402
from voice_line import page_state as PS  # noqa: E402
from voice_line.hearing import AcousticEvidence, Reading, decide  # noqa: E402
from voice_line.providers import agy  # noqa: E402


def _clean_ev(*, clip=22.19, speech=19.81, hole=0.0, lost=0, restarts=0, ref=0):
    return AcousticEvidence(
        origin="clean_vad",
        gate_confirmed=False,
        first_window=1,
        last_window=690,
        caller_windows=620,
        reference_windows=ref,
        echo_voice_windows=0,
        detector_speech_secs=speech,
        clip_secs=clip,
        ended_by="the turn reached its longest length (split at the caller's pause)",
        lost_frames=lost,
        capture_restarts=restarts,
        clock_hole_ms=hole,
        clean_caller_secs=speech if ref == 0 else 0.0,
    )


class CleanClockHoleTests(unittest.TestCase):
    def test_clean_turn_with_minor_webrtc_clock_jitter_is_admitted(self):
        # Exact 02:17Z bug: 94 ms clock hole in a 22.19 s clean turn with 0 lost frames and 0 playback reference
        ev = _clean_ev(clip=22.19, speech=19.81, hole=94.0)
        self.assertIsNone(ev.rejection)
        res = decide(ev, (Reading("parakeet tdt int8", "I was talking about moving my ExampleApp domain off the old registrar.", -0.08),))
        self.assertTrue(res.accepted)
        self.assertIn("ExampleApp", res.text)

    def test_clean_long_turn_survives_1s_webrtc_reanchor_jump(self):
        # Historical 12-12 / 12-27 drops: ~1110 ms media-anchor jump in a 20 s clean turn, 0 lost frames
        ev = _clean_ev(clip=20.02, speech=15.84, hole=1110.0)
        self.assertIsNone(ev.rejection)
        res = decide(ev, (Reading("parakeet tdt int8", "Keep going with that plan and let me know when it finishes.", -0.05),))
        self.assertTrue(res.accepted)

    def test_clean_turn_still_rejects_severe_hole_or_lost_frames_or_restart(self):
        # 2000 ms hole in a 5 s clip exceeds max(1500 ms, 15% of clip)
        for bad in (
            _clean_ev(clip=5.0, speech=3.5, hole=2000.0),
            _clean_ev(clip=22.19, speech=19.81, lost=1),
            _clean_ev(clip=22.19, speech=19.81, restarts=1),
        ):
            self.assertIsNotNone(bad.rejection, bad)
            res = decide(bad, (Reading("parakeet tdt int8", "Check the server.", -0.05),))
            self.assertFalse(res.accepted)
            self.assertIn("lost frames", res.evidence["reason"])

    def test_playback_overlap_still_rejects_any_clock_hole(self):
        # Over playback (reference_windows > 0), even an 80 ms hole must stay rejected to prevent AEC3 echo drift
        over = replace(_clean_ev(clip=1.2, speech=0.8, hole=80.0, ref=10), origin="gate", gate_confirmed=True)
        self.assertIsNotNone(over.rejection)
        res = decide(over, (Reading("parakeet tdt int8", "Yes.", -0.1), Reading("moonshine", "Yes.", -0.1)))
        self.assertFalse(res.accepted)


class AgyTalkerBrowserAndToolsTests(unittest.TestCase):
    def test_voice_talker_workspace_grants_full_tools_and_browser_mcp(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = agy._prepare_workspace(
                "call-browser-test",
                mcp_argv=[sys.executable, "-m", "voice_line.orchestra.mcp_server", "--socket", "/tmp/s.sock"],
                mcp_env={"PYTHONPATH": "/tmp/pkg"},
                root=tmp,
                browser_mcp={"command": "node", "args": ["/tmp/chrome-devtools-mcp.js", "--autoConnect"]},
            )
            agent_md = (ws / ".agents" / "agents" / "voice-talker" / "agent.md").read_text(encoding="utf-8")
            for required in ("mainAgent: true", "- run_command", "- invoke_subagent", "- define_subagent",
                             "chrome_devtools", "list_pages", "take_snapshot"):
                self.assertIn(required, agent_md)
            for forbidden in ("- edit_file", "- write_file", "- schedule"):
                self.assertNotIn(forbidden, agent_md)

            mcp_cfg = json.loads((ws / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
            self.assertIn("sessions", mcp_cfg["mcpServers"])
            self.assertIn("chrome_devtools", mcp_cfg["mcpServers"])
            self.assertEqual(mcp_cfg["mcpServers"]["chrome_devtools"]["command"], "node")

    def test_agy_talker_argv_keeps_agent_and_allows_slash_commands(self):
        t = agy.AgyTalker(
            "gemini-4-hydrogen-medium",
            "SEED",
            lambda s: None,
            lambda sub: None,
            binary="/usr/local/bin/agy",
            browser_mcp={"command": "node", "args": ["/tmp/chrome-devtools-mcp.js", "--autoConnect"]},
        )
        t._ws = pathlib.Path("/tmp/fake-ws")
        argv = t._argv()
        self.assertIn("--agent", argv)
        self.assertIn("voice-talker", argv)
        self.assertNotIn("--disable-slash-commands", argv)

    def test_browser_mcp_server_prefers_cached_js_then_falls_back_to_npx(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = pathlib.Path(tmp)
            cached = fake_home / ".npm" / "_npx" / "abc123" / "node_modules" / "chrome-devtools-mcp" / "out" / "Default" / "gen" / "src" / "bin" / "chrome-devtools-mcp.js"
            cached.parent.mkdir(parents=True)
            cached.write_text("// stub", encoding="utf-8")

            with patch.object(agy.pathlib.Path, "home", return_value=fake_home), \
                    patch.object(agy.shutil, "which", side_effect=lambda name: f"/opt/bin/{name}" if name in ("node", "npx") else None):
                cfg = agy.browser_mcp_server()
            self.assertIsNotNone(cfg)
            self.assertEqual(cfg["command"], "/opt/bin/node")
            self.assertEqual(cfg["args"][0], str(cached))
            self.assertIn("--autoConnect", cfg["args"])

            # Without cached JS, falls back to npx
            with tempfile.TemporaryDirectory() as empty_tmp:
                with patch.object(agy.pathlib.Path, "home", return_value=pathlib.Path(empty_tmp)), \
                        patch.object(agy.shutil, "which", side_effect=lambda name: "/opt/bin/npx" if name == "npx" else None):
                    cfg2 = agy.browser_mcp_server()
                self.assertEqual(cfg2["command"], "/opt/bin/npx")
                self.assertEqual(cfg2["args"][:2], ["-y", "chrome-devtools-mcp@latest"])
                self.assertIn("--autoConnect", cfg2["args"])

    def test_orchestra_browser_config_defaults_true(self):
        cfg = config.build({"session": {"provider": "agy"}, "copy": {"model": "gemini-4-hydrogen-medium"}, "orchestra": {"on": True}}, env={})
        self.assertTrue(cfg.orchestra.browser)

    def test_page_state_formats_chrome_devtools_and_agy_native_tools(self):
        self.assertEqual(PS.tool_line("mcp__chrome_devtools__list_pages", {}), ("web", "Listing browser tabs"))
        self.assertEqual(PS.tool_line("mcp__chrome_devtools__select_page", {"pageId": 3}), ("web", "Switching to browser tab 3"))
        self.assertEqual(PS.tool_line("mcp__chrome_devtools__navigate_page", {"type": "url", "url": "https://ap.www.namecheap.com"}),
                         ("web", "Opening https://ap.www.namecheap.com"))
        self.assertEqual(PS.tool_line("mcp__chrome_devtools__take_snapshot", {}), ("web", "Reading browser page"))
        self.assertEqual(PS.tool_line("mcp__chrome_devtools__click", {"uid": "btn-1"}), ("web", "Clicking in browser"))
        self.assertEqual(PS.tool_line("run_command", {"CommandLine": "git status"}), ("git", "git status"))
        self.assertEqual(PS.tool_line("search_web", {"query": "Namecheap .io price"}), ("web", "Namecheap .io price"))
        self.assertEqual(PS.tool_line("invoke_subagent", {"Role": "Browser Checker", "TypeName": "browser"}), ("agent", "Browser Checker"))
        self.assertIsNone(PS.tool_line("read_file", {"Path": "/Users/x/.gemini/antigravity-cli/mcp/chrome_devtools/list_pages.json"}))


if __name__ == "__main__":
    unittest.main()
