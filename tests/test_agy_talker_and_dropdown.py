"""Tests for Antigravity (`agy`) talker provider, live talker catalog, runtime switching, and call-page dropdown."""
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from voice_line import config  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line import talker_catalog as TC  # noqa: E402
from voice_line.orchestra import stores  # noqa: E402
from voice_line.providers import agy as agy_prov  # noqa: E402
from voice_line.providers import claude  # noqa: E402
from test_talker import FAKE, Mouth, wait  # noqa: E402


FAKE_AGY = """#!{py}
import json, os, signal, sys, time

argv = sys.argv[1:]
cid = "conv-test-123"
if "--conversation" in argv:
    cid = argv[argv.index("--conversation") + 1]

# Record argv and workspace files for assertions
log_path = os.environ.get("FAKE_AGY_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps({{
            "argv": argv,
            "cwd": os.getcwd(),
            "has_mcp": os.path.isfile(os.path.join(os.getcwd(), ".agents", "mcp_config.json")),
            "has_agent": os.path.isfile(os.path.join(os.getcwd(), ".agents", "agents", "voice-talker", "agent.md")),
        }}) + "\\n")

def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

emit({{"event": "init", "conversation_id": cid, "init": {{"cwd": os.getcwd(), "tools": ["call_mcp_tool"]}}}})

cum_in, cum_cache, cum_out, turns = 0, 0, 0, 0
interrupted = False

def on_sigint(signum, frame):
    global interrupted
    interrupted = True

signal.signal(signal.SIGINT, on_sigint)

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    content = str(((msg.get("message") or {{}}).get("content")) or "")
    turns += 1
    if "hitlimit" in content:
        emit({{"event": "result", "result": {{"conversation_id": cid, "status": "ERROR", "error": "You exceeded your current quota (429)", "num_turns": turns, "usage": {{"input_tokens": cum_in, "cache_read_tokens": cum_cache, "output_tokens": cum_out}}}}}})
        continue
    if "slowturn" in content:
        emit({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_index": 2, "state": "ACTIVE", "step_type": "agent_response", "text_delta": "Starting slow "}}}})
        for _ in range(50):
            if interrupted:
                break
            time.sleep(0.05)
        emit({{"event": "result", "result": {{"conversation_id": cid, "status": "ERROR", "error": "interrupted", "finished_reason": "interrupted", "num_turns": turns, "usage": {{"input_tokens": cum_in + 100, "cache_read_tokens": cum_cache, "output_tokens": cum_out + 5}}}}}})
        sys.exit(1)
    # Tool step + streaming deltas + tag
    emit({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_index": 1, "state": "ACTIVE", "step_type": "tool", "tool_name": "call_mcp_tool", "tool_info": {{"name": "call_mcp_tool", "parameters": {{"ServerName": "sessions", "ToolName": "read_session", "Arguments": "{{\\"session\\": \\"c1\\"}}"}}}}}}}})
    emit({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_index": 1, "state": "DONE", "step_type": "tool", "tool_name": "call_mcp_tool", "tool_info": {{"name": "call_mcp_tool", "parameters": {{"ServerName": "sessions", "ToolName": "read_session", "Arguments": "{{\\"session\\": \\"c1\\"}}"}}}}}}}})
    if turns == 1 and "--conversation" not in argv:
        cum_in += 1000
        cum_cache += 200
        cum_out += 20
        emit({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_index": 2, "state": "ACTIVE", "step_type": "agent_response", "text_delta": "Hello from "}}}})
        emit({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_index": 2, "state": "DONE", "step_type": "agent_response", "text_delta": "Antigravity. [flag: do]\\n"}}}})
    else:
        cum_in += 120
        cum_cache += 900
        cum_out += 15
        emit({{"event": "step_update", "step_update": {{"conversation_id": cid, "step_index": 4, "state": "DONE", "step_type": "agent_response", "text_delta": "Second turn works.\\n"}}}})
    emit({{"event": "result", "result": {{"conversation_id": cid, "status": "SUCCESS", "response": "ok", "num_turns": turns, "usage": {{"input_tokens": cum_in, "cache_read_tokens": cum_cache, "output_tokens": cum_out}}}}}})
"""


class TalkerCatalogTests(unittest.TestCase):
    def test_parse_agy_models_handles_spinner_and_ansi(self):
        raw = (
            "\r⠋ Fetching available models...\r⠙ Fetching available models...\r"
            "gemini-4-neon-high            Gemini Neon (High)\n"
            "\x1b[32mgemini-4-carbon-medium\x1b[0m\tGemini Carbon (Medium)\n"
            "claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)\n"
        )
        got = TC.parse_agy_models(raw)
        self.assertEqual([m["id"] for m in got], [
            "gemini-4-neon-high", "gemini-4-carbon-medium", "claude-sonnet-5-5-high"
        ])
        self.assertEqual(got[0]["label"], "Gemini Neon (High)")
        self.assertEqual(got[1]["label"], "Gemini Carbon (Medium)")

    def test_parse_codex_models_filters_hidden(self):
        raw = json.dumps({
            "models": [
                {"slug": "gpt-6.3-astra", "display_name": "GPT-6.3-Astra", "visibility": "list"},
                {"slug": "gpt-reserve", "display_name": "GPT-Reserve", "visibility": "hide"},
                {"slug": "gpt-6.2-sol", "display_name": "GPT-6.2-Sol", "visibility": "list"},
            ]
        })
        got = TC.parse_codex_models(raw)
        self.assertEqual(got, [
            {"id": "gpt-6.3-astra", "label": "GPT-6.3-Astra"},
            {"id": "gpt-6.2-sol", "label": "GPT-6.2-Sol"},
        ])

    def test_catalog_refresh_and_snapshot_order(self):
        def fake_which(name):
            return f"/usr/bin/{name}" if name in ("claude", "codex", "agy") else None

        def fake_run(argv):
            if argv[0].endswith("agy"):
                return "gemini-4-neon-xhigh  Gemini Neon (XHigh)\ngemini-4-hydrogen-low  Gemini Hydrogen (Low)\n"
            if argv[0].endswith("codex"):
                return json.dumps({"models": [{"slug": "gpt-6.2-sol", "display_name": "GPT-6.2-Sol", "visibility": "list"}]})
            return ""

        cat = TC.TalkerCatalog(which=fake_which, run=fake_run)
        self.assertTrue(cat.refresh(force=True))
        snap = cat.snapshot("agy", "gemini-4-neon-xhigh", selectable=True)
        self.assertEqual([p["id"] for p in snap["providers"]], ["claude", "codex", "agy"])
        self.assertEqual([p["label"] for p in snap["providers"]], ["Claude Code", "Codex", "Antigravity"])
        self.assertEqual(snap["provider"], "agy")
        self.assertEqual(snap["model_label"], "Gemini Neon (XHigh)")
        agy_entry = snap["providers"][2]
        self.assertEqual([m["id"] for m in agy_entry["models"]], ["gemini-4-neon-xhigh", "gemini-4-hydrogen-low"])


class AgyTalkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        self.bin = self.d / "fake_agy.py"
        self.bin.write_text(FAKE_AGY.format(py=sys.executable), encoding="utf-8")
        os.chmod(self.bin, stat.S_IRWXU)
        self.log_file = self.d / "agy_invocations.jsonl"
        self._old_env = os.environ.get("FAKE_AGY_LOG")
        os.environ["FAKE_AGY_LOG"] = str(self.log_file)

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop("FAKE_AGY_LOG", None)
        else:
            os.environ["FAKE_AGY_LOG"] = self._old_env
        self.tmp.cleanup()

    def test_unwrap_mcp_tool(self):
        name, inp = agy_prov.unwrap_tool("call_mcp_tool", {
            "name": "call_mcp_tool",
            "parameters": {"ServerName": "sessions", "ToolName": "send_message", "Arguments": '{"session": "c2", "text": "hi"}'},
        })
        self.assertEqual(name, "mcp__sessions__send_message")
        self.assertEqual(inp, {"session": "c2", "text": "hi"})

    def test_stream_turns_tools_usage_interrupt_respawn_and_limit(self):
        sentences, ends, tools, usages, tags = [], [], [], [], []
        end_ev = threading.Event()

        def on_end(sub):
            ends.append(sub)
            end_ev.set()

        t = agy_prov.AgyTalker(
            "gemini-4-neon-medium",
            "SEED INSTRUCTIONS",
            sentences.append,
            on_end,
            mcp_argv=[sys.executable, "-m", "voice_line.orchestra.mcp_server", "--socket", "/tmp/x.sock"],
            mcp_env={"PYTHONPATH": str(ROOT)},
            workspace_root=self.d / "ws",
            call_id="c1",
            on_tool=lambda n, i: tools.append((n, i)),
            on_usage=lambda u, c: usages.append(u),
            on_tag=tags.append,
            binary=str(self.bin),
            cleanup_conversation=False,
        )
        t.start()
        try:
            ws_dir = t._ws
            self.assertTrue(ws_dir.is_dir())

            # Turn 1
            end_ev.clear()
            t.send("pick up")
            self.assertTrue(end_ev.wait(5))
            self.assertEqual(ends[-1], "success")
            self.assertEqual(sentences, ["Hello from Antigravity."])
            self.assertEqual(tags, ["flag: do"])
            self.assertEqual(tools, [("mcp__sessions__read_session", {"session": "c1"})])
            self.assertEqual(usages[-1], {"input_tokens": 1000, "cache_read_input_tokens": 200, "output_tokens": 20})
            self.assertEqual(t.session_id, "conv-test-123")

            # Turn 2 on same process: delta usage computed cleanly
            end_ev.clear()
            t.send("follow up")
            self.assertTrue(end_ev.wait(5))
            self.assertEqual(ends[-1], "success")
            self.assertEqual(sentences[-1], "Second turn works.")
            self.assertEqual(usages[-1], {"input_tokens": 120, "cache_read_input_tokens": 900, "output_tokens": 15})

            # Turn 3 interrupted by SIGINT: stays alive and respawns with --conversation on Turn 4
            end_ev.clear()
            t.send("slowturn")
            self.assertTrue(wait(lambda: t.in_turn, 2.0))
            import time
            time.sleep(0.15)
            t.interrupt()
            self.assertTrue(end_ev.wait(5))
            self.assertEqual(ends[-1], "interrupted")
            self.assertTrue(t.alive)

            # Turn 4 respawns with --conversation conv-test-123
            end_ev.clear()
            t.send("after interrupt")
            self.assertTrue(end_ev.wait(5))
            self.assertEqual(ends[-1], "success")
            self.assertEqual(sentences[-1], "Second turn works.")

            # Turn 5 quota limit -> "limited"
            end_ev.clear()
            t.send("hitlimit")
            self.assertTrue(end_ev.wait(5))
            self.assertEqual(ends[-1], "limited")

            invocations = [json.loads(ln) for ln in self.log_file.read_text().splitlines()]
            self.assertEqual(len(invocations), 2)
            self.assertTrue(invocations[0]["has_mcp"])
            self.assertTrue(invocations[0]["has_agent"])
            self.assertIn("--conversation", invocations[1]["argv"])
            self.assertIn("conv-test-123", invocations[1]["argv"])
        finally:
            t.stop()
            self.assertFalse(ws_dir.exists())


class RuntimeSwitchingAndConfigTests(unittest.TestCase):
    def test_config_accepts_agy_provider(self):
        cfg = config.build({"session": {"provider": "agy"}, "copy": {"model": "gemini-4-neon-medium"}, "orchestra": {"on": True}}, env={})
        self.assertEqual(cfg.session.provider, "agy")
        self.assertEqual(cfg.copy.model, "gemini-4-neon-medium")

    def test_page_title_reflects_selected_provider(self):
        from voice_line import server
        cfg = config.build({"session": {"provider": "claude"}, "copy": {"model": "sonnet"}, "orchestra": {"on": True}}, env={})
        self.assertEqual(server.page_title(None, cfg), "Claude Code")
        self.assertEqual(server.page_title(None, cfg, provider="agy"), "Antigravity")
        self.assertEqual(server.page_title(None, cfg, provider="codex"), "Codex")
        titled = config.build({"session": {"provider": "claude"}, "line": {"title": "My desk"}}, env={})
        self.assertEqual(server.page_title(None, titled, provider="agy"), "My desk")

    def test_line_set_talker_switches_before_and_during_call(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            door = doors.FileDoor(d / "door")
            created = []

            def make_for(prov, mdl):
                def make(call, on_sentence, on_end, lg, on_tool, on_usage, on_tag, on_text=None, on_thinking=None):
                    created.append((prov, mdl, call))
                    return claude.ForkTalker(FAKE, on_sentence, on_end, log=lg, on_tool=on_tool, on_usage=on_usage, on_tag=on_tag)
                return make

            changes = []
            ln = runtime.Line(
                runtime.Transcript(d / "thread.jsonl"),
                door,
                records.Follower(door.record),
                talker=claude.TalkerConfig(
                    command=None,
                    calls_dir=d / "calls",
                    provider="claude",
                    model="sonnet",
                    make_for=make_for,
                ),
            )
            ln.on_talker_change = lambda: changes.append((ln.active_provider, ln.active_model))
            m = Mouth()
            m.line, ln.mouth = ln, m
            ln.boot()

            # Switch before call starts
            ok, err = ln.set_talker("agy", "gemini-4-neon-medium")
            self.assertTrue(ok, err)
            self.assertEqual((ln.active_provider, ln.active_model), ("agy", "gemini-4-neon-medium"))

            ln.feed(C.CallStart("c1"))
            self.assertTrue(wait(lambda: (ln.pump(), len(m.said))[1] >= 1))
            self.assertEqual(created[0], ("agy", "gemini-4-neon-medium", "c1"))

            # Switch live mid-call to codex
            ok, err = ln.set_talker("codex", "gpt-6.2-sol")
            self.assertTrue(ok, err)
            self.assertEqual(created[1], ("codex", "gpt-6.2-sol", "c1"))
            rec = next(d.glob("calls/*.txt")).read_text()
            self.assertIn("caller switched to codex:gpt-6.2-sol", rec)
            ln.feed(C.CallEnd("done"))

    def test_agy_store_excludes_talker_workspace(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            u_talker = "11111111-1111-1111-1111-111111111111"
            u_real = "22222222-2222-2222-2222-222222222222"
            (home / "history.jsonl").write_text(
                json.dumps({"conversationId": u_talker, "workspace": "/tmp/state/orchestra/agy-talker/c1-abc"}) + "\n"
                + json.dumps({"conversationId": u_real, "workspace": "/Users/test/proj"}) + "\n",
                encoding="utf-8",
            )
            listing = (
                "ID                                    SIZE    MODIFIED          STATUS  TITLE\n"
                f"{u_talker}  10 KB   2026-12-26 20:00  idle    Voice call\n"
                f"{u_real}  20 KB   2026-12-26 20:01  idle    Real project\n"
            )
            st = stores.AgyStore(binary="agy", run_text=lambda argv: listing, home=home)
            ids = [s.id for s in st.list()]
            self.assertEqual(ids, [u_real])


class PageDropdownTests(unittest.TestCase):
    def test_page_has_dropdown_and_valid_js(self):
        html = (ROOT / "voice_line" / "web" / "page.html").read_text(encoding="utf-8")
        for needle in (
            'id="talkerPicker"',
            'id="modelBtn"',
            'id="talkerMenu"',
            'id="providerTabs"',
            'id="modelList"',
            "j.type === 'talker'",
            "type: 'set_talker'",
            "talker: rtcTalker",
        ):
            self.assertIn(needle, html)
        # Validate every inline <script> parses cleanly in node
        import re
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertGreaterEqual(len(scripts), 2)
        for i, code in enumerate(scripts):
            r = subprocess.run(["node", "--check", "-"], input=code, text=True, capture_output=True)
            self.assertEqual(r.returncode, 0, f"script[{i}] JS syntax error: {r.stderr}")


if __name__ == "__main__":
    unittest.main()
