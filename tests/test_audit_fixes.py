"""Regression tests for the 7 voice-line audit fixes:
1. Antigravity talker self-leak exclusion (OWN_MARKS, ignore_ids persistence, digester eviction)
2. Freshness corpus bag caching & incremental tokenization + AgyStore O(1) find
3. Antigravity MCP tool schema cheatsheet in agent.md + schema read suppression in page_state
4. Antigravity auto-mode permission detection & live screen verification for maybe-permission
5. Antigravity structured tool error parsing (no false failures from stdout/MCP body text)
6. AgyTalker SIGINT interrupt race (immediate process detach, no retry into dying pipe, early-interrupt re-seed)
7. WebRTC waitIceGathering() waits through stale 'complete' state on ICE restart (tested in node)
"""
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

from orchestra_util import fake_bin  # noqa: E402
from test_orchestra_digest import H, NOW, caller, end, result, say, tool  # noqa: E402
from test_orchestra_stores import write_jsonl  # noqa: E402
from voice_line import page_state as P  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import freshness as F  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import tools_schema  # noqa: E402
from voice_line.orchestra import transcript as X  # noqa: E402
from voice_line.orchestra import waiting as W  # noqa: E402
from voice_line.providers import agy as agy_prov  # noqa: E402

PAGE = ROOT / "voice_line" / "web" / "page.html"


def _write_agy_log(home, sid, rows):
    p = home / "brain" / sid / ".system_generated" / "logs" / "transcript_full.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return p


class Fix1AgySelfLeakTests(unittest.TestCase):
    def test_agy_store_filters_own_marks_without_history_jsonl(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            u_talker = "aaaa1111-1111-1111-1111-111111111111"
            u_real = "bbbb2222-2222-2222-2222-222222222222"
            # No history.jsonl entry for either session (headless stream-json never writes history.jsonl)
            _write_agy_log(home, u_talker, [{
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                "created_at": "2026-12-26T19:24:00Z",
                "content": f"<USER_REQUEST>\n{agy_prov.TALKER_MARK}\n\nThe caller is mdad...\n</USER_REQUEST>",
            }])
            _write_agy_log(home, u_real, [{
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                "created_at": "2026-12-26T19:24:05Z",
                "content": "<USER_REQUEST>\nCheck on Juniper deployment\n</USER_REQUEST>",
            }])
            listing = (
                "ID                                    SIZE    MODIFIED          STATUS  TITLE\n"
                f"{u_talker}  12 KB   2026-12-26 19:24  active  Voice Call\n"
                f"{u_real}  14 KB   2026-12-26 19:25  idle    Check On Juniper\n"
            )
            st = S.AgyStore(binary="agy", run_text=lambda argv: listing, home=home)
            self.assertEqual([s.id for s in st.list()], [u_real])
            self.assertIsNone(st.find(u_talker))
            self.assertEqual(st.find(u_real).id, u_real)
            self.assertEqual(set(st.paths().keys()), {u_real})

    def test_orchestrator_ignore_talker_session_persists_and_evicts_digester(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            home = d / "agy_home"
            u_talker = "cccc3333-3333-3333-3333-333333333333"
            u_real = "dddd4444-4444-4444-4444-444444444444"
            p_t = _write_agy_log(home, u_talker, [{
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                "created_at": "2026-12-26T19:24:00Z", "content": "<USER_REQUEST>\nUnmarked legacy talker\n</USER_REQUEST>",
            }])
            p_r = _write_agy_log(home, u_real, [{
                "step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                "created_at": "2026-12-26T19:24:05Z", "content": "<USER_REQUEST>\nReal work\n</USER_REQUEST>",
            }])
            os.utime(p_t, (NOW - 10, NOW - 10))
            os.utime(p_r, (NOW - 5, NOW - 5))
            listing = (
                "ID                                    SIZE    MODIFIED          STATUS  TITLE\n"
                f"{u_talker}  12 KB   2026-12-26 19:24  idle    Legacy Talker\n"
                f"{u_real}  14 KB   2026-12-26 19:25  idle    Real Work\n"
            )
            bins = fake_bin(d / "bin")
            st1 = S.AgyStore(binary="agy", run_text=lambda argv: listing, home=home)
            orch1 = O.Orchestrator(d / "state", clis=("agy",), stores={"agy": st1},
                                   adapters={"agy": C.adapter("agy", bins["agy"])}, clock=lambda: NOW)
            dig = DG.Digester(orch1, hours=24)
            orch1.digester = dig
            dig.refresh()
            self.assertIn(("agy", u_talker), dig.followers)

            # Ignoring immediately evicts from digester and store and persists to disk
            orch1.ignore_talker_session("agy", u_talker)
            self.assertNotIn(("agy", u_talker), dig.followers)
            self.assertEqual([s.id for s in st1.list()], [u_real])
            orch1.close()

            # A new Orchestrator after restart loads talker_ids.json and keeps u_talker excluded
            st2 = S.AgyStore(binary="agy", run_text=lambda argv: listing, home=home)
            orch2 = O.Orchestrator(d / "state", clis=("agy",), stores={"agy": st2},
                                   adapters={"agy": C.adapter("agy", bins["agy"])}, clock=lambda: NOW)
            self.assertEqual([s.id for s in st2.list()], [u_real])
            orch2.close()


class Fix2FreshnessCacheTests(unittest.TestCase):
    def test_bag_caches_and_incrementally_tokenizes_appended_events(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            home = d / "home"
            s1, s2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
            p1 = home / ".claude/projects/-w-a" / f"{s1}.jsonl"
            p2 = home / ".claude/projects/-w-b" / f"{s2}.jsonl"
            write_jsonl(p1, [caller(NOW - 600, "Fix juniper gateway restart bug"),
                             say(NOW - 590, "Checking juniper gateway config."), end(NOW - 589)])
            write_jsonl(p2, [caller(NOW - 300, "Deploy juniper gateway restart fix"),
                             tool(NOW - 290, "t1", "Bash", {"command": "git commit -am 'Fix juniper gateway restart'"}),
                             result(NOW - 289, "t1", "ok"), end(NOW - 288)])
            os.utime(p1, (NOW - 589, NOW - 589))
            os.utime(p2, (NOW - 288, NOW - 288))
            bins = fake_bin(d / "bin")
            orch = O.Orchestrator(d / "state", clis=("claude",), stores={"claude": S.ClaudeStore(home)},
                                  adapters={"claude": C.adapter("claude", bins["claude"])}, clock=lambda: NOW)
            dig = DG.Digester(orch, hours=24)
            dig.refresh()

            orig_terms = F.terms
            calls = [0]

            def counted_terms(txt):
                calls[0] += 1
                return orig_terms(txt)

            F.terms = counted_terms
            try:
                # Cold build tokenizes events across both sessions
                b1 = F.bag(dig)
                cold_calls = calls[0]
                self.assertGreater(cold_calls, 0)

                # Repeated bag() / check() with unchanged digester does ZERO event re-tokenization
                calls[0] = 0
                b2 = F.bag(dig)
                self.assertIs(b1, b2)
                self.assertEqual(calls[0], 0)

                # Appending 1 event to s1 only tokenizes the newly appended event (not all prior events)
                with p1.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(say(NOW - 10, "Juniper gateway verified clean.")) + "\n")
                os.utime(p1, (NOW - 10, NOW - 10))
                dig.refresh()
                calls[0] = 0
                b3 = F.bag(dig)
                self.assertEqual(calls[0], 1)
                self.assertIsNot(b3, b2)
            finally:
                F.terms = orig_terms
                orch.close()


class Fix3SchemaPromptAndPageStateTests(unittest.TestCase):
    def test_agent_md_includes_all_sessions_tool_signatures(self):
        with tempfile.TemporaryDirectory() as td:
            ws = agy_prov._prepare_workspace("c1", [sys.executable, "-m", "voice_line.orchestra.mcp_server"], root=td)
            agent_md = (ws / ".agents" / "agents" / "voice-talker" / "agent.md").read_text(encoding="utf-8")
            self.assertIn("Never call `read_file` on `~/.gemini/antigravity-cli/mcp/sessions/*.json`", agent_md)
            for name, spec in tools_schema.TOOLS.items():
                self.assertIn(f"- `{name}(", agent_md)
                for req in spec.get("required") or ():
                    self.assertIn(f"{req}*:", agent_md)

    def test_page_state_hides_internal_agy_mcp_schema_reads(self):
        self.assertIsNone(P.tool_line(
            "read_file", {"Path": "/Users/test/.gemini/antigravity-cli/mcp/sessions/send_message.json"}
        ))
        self.assertEqual(
            P.tool_line("read_file", {"Path": "/tmp/app.py"}),
            ("read", "/tmp/app.py"),
        )


class Fix4AgyAutoModeAndScreenWaitTests(unittest.TestCase):
    def test_agy_permission_extraction_from_cmd_and_settings(self):
        self.assertEqual(S._agy_cmd_permission("antigravity --dangerously-skip-permissions --model x"), "bypass")
        self.assertEqual(S._agy_cmd_permission("antigravity --mode auto --conversation abc"), "auto")
        self.assertEqual(S._agy_cmd_permission("antigravity --mode=accept-edits"), "accept-edits")
        self.assertEqual(S._agy_cmd_permission("antigravity --conversation abc"), "")
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td)
            (home / "settings.json").write_text(json.dumps({"agentMode": "auto"}), encoding="utf-8")
            st = S.AgyStore(binary="agy", run_text=lambda argv: "", home=home)
            self.assertEqual(st._default_permission(), "auto")

    def test_waits_of_suppresses_auto_mode_running_command_and_catches_real_prompt(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            home = d / "agy_home"
            sid = "eeee5555-5555-5555-5555-555555555555"
            p = _write_agy_log(home, sid, [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                 "created_at": X.iso(NOW - 90), "content": "<USER_REQUEST>\nUpgrade node\n</USER_REQUEST>"},
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                 "created_at": X.iso(NOW - 60), "content": "",
                 "tool_calls": [{"name": "run_command", "args": {"CommandLine": "brew upgrade node"}}]},
            ])
            os.utime(p, (NOW - 60, NOW - 60))
            listing = (
                "ID                                    SIZE    MODIFIED          STATUS  TITLE\n"
                f"{sid}  14 KB   2026-12-26 19:25  active  Upgrade Node\n"
            )
            bins = fake_bin(d / "bin")
            screen_box = [""]

            class FakeTyper:
                def screen(self):
                    return screen_box[0]

            st = S.AgyStore(binary="agy", run_text=lambda argv: listing, home=home)
            orch = O.Orchestrator(d / "state", clis=("agy",), stores={"agy": st},
                                  adapters={"agy": C.adapter("agy", bins["agy"])}, clock=lambda: NOW,
                                  typer=lambda pid: FakeTyper() if screen_box[0] is not None else None)
            dig = DG.Digester(orch, hours=24)
            orch.digester = dig
            dig.refresh()

            # 1. Active Antigravity screen in auto mode at chat input -> NO false maybe-permission!
            screen_box[0] = (
                "  ○ Running command (brew upgrade node)\n"
                "  ────────────────────────────────────────────────────────\n"
                "  >\n"
                "  ────────────────────────────────────────────────────────\n"
                "  ? for shortcuts      auto · Gemini Neon · xhigh\n"
            )
            w = S.Writer(1234, "terminal", "active", "agy list + presence lock")
            self.assertEqual(orch.waits_of("agy", sid, writer=w), [])

            # 2. Screen shows an actual permission prompt -> upgraded to definite 'permission'!
            orch._wait_screen_cache.clear()
            screen_box[0] = (
                "  Run this command?\n"
                "    rm -rf /tmp/old\n"
                "  ❯ 1. Allow once\n"
                "    2. Always allow\n"
                "    3. Deny\n"
                "  ↑/↓ to navigate · enter to confirm · esc to cancel\n"
            )
            waits = orch.waits_of("agy", sid, writer=w)
            self.assertEqual(len(waits), 1)
            self.assertEqual(waits[0].kind, "permission")
            self.assertNotIn("or still running", waits[0].what)

            # 3. No readable screen + writer.permission == "auto" -> suppressed
            orch._wait_screen_cache.clear()
            screen_box[0] = None
            w_auto = S.Writer(1234, "background", "active", "agy list + presence lock", permission="auto")
            self.assertEqual(orch.waits_of("agy", sid, writer=w_auto), [])

            # 4. No readable screen + unknown permission -> preserves maybe-permission
            orch._wait_screen_cache.clear()
            w_plain = S.Writer(1234, "background", "active", "agy list + presence lock", permission="")
            waits = orch.waits_of("agy", sid, writer=w_plain)
            self.assertEqual(len(waits), 1)
            self.assertEqual(waits[0].kind, "maybe-permission")
            orch.close()


class Fix5AgyErrorParsingTests(unittest.TestCase):
    def test_agy_failed_only_checks_structured_header_not_stdout_or_mcp_body(self):
        # Succeeded command whose stdout quotes "Command exited with code 1."
        self.assertFalse(X._agy_failed(
            "DONE",
            "Created At: 2026-12-26T22:20:00+03:00\nCompleted At: 2026-12-26T22:20:01+03:00\n"
            "Command exited with code 0.\n\nCommand output:\nCommand exited with code 1.\n",
        ))
        # Truncated succeeded command whose preview body mentions "exit code 1"
        self.assertFalse(X._agy_failed(
            "DONE",
            "Created At: 2026-12-26T22:20:00+03:00\nCompleted At: 2026-12-26T22:20:01+03:00\n"
            "The tool's output was truncated due to being too long.\n\n"
            "Here is a preview with the middle of the output truncated:\n"
            "Command exited with code 0.\n\nCommand output:\nfoo exit code 1 bar\n",
        ))
        # Succeeded call_mcp_tool (read_cards) whose card text contains "exited with code 1"
        self.assertFalse(X._agy_failed(
            "DONE",
            "Created At: 2026-12-26T22:26:00+03:00\nCompleted At: 2026-12-26T22:26:00+03:00\n"
            'a2 agy "Check On Juniper" (~) — card at 19:26Z\nrecent:\n  [19:20Z] command exited with code 1\n',
        ))
        # Background running tool is not a failure
        self.assertFalse(X._agy_failed("RUNNING", "Created At: ...\nTool is running as a background task"))

        # Genuine failures ARE caught:
        self.assertTrue(X._agy_failed(
            "DONE",
            "Created At: 2026-12-26T22:20:18+03:00\nCompleted At: 2026-12-26T22:20:31+03:00\n"
            "Command exited with code 1.\n\nCommand output:\nerror\n",
        ))
        self.assertTrue(X._agy_failed(
            "DONE",
            "Created At: 2026-12-26T22:20:21+03:00\nCompleted At: 2026-12-26T22:20:40+03:00\n"
            "The tool's output was truncated due to being too long.\n\n"
            "Here is a preview with the middle of the output truncated:\n"
            "Command exited with code 2.\n\nCommand output:\nboom\n",
        ))
        self.assertTrue(X._agy_failed("ERROR", "Created At: ...\nEncountered error in step execution: boom"))
        self.assertTrue(X._agy_failed("INVALID", "Created At: ...\nError invalid tool call: missing Path"))


SLOW_EXIT_AGY = """#!__PY__
import json, os, signal, sys, time

argv = sys.argv[1:]
cid = argv[argv.index("--conversation") + 1] if "--conversation" in argv else "conv-race-1"
log_path = os.environ["RACE_LOG"]
def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

interrupted = False
signal.signal(signal.SIGINT, lambda *a: globals().__setitem__("interrupted", True))
emit({"event": "init", "conversation_id": cid})

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    msg = json.loads(raw)
    content = str(((msg.get("message") or {}).get("content")) or "")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"pid": os.getpid(), "argv": argv, "content": content}) + "\\n")
        f.flush()
    if "slowturn" in content:
        emit({"event": "step_update", "step_update": {"conversation_id": cid, "step_index": 1,
              "state": "ACTIVE", "step_type": "agent_response", "text_delta": "Working... "}})
        for _ in range(150):
            if interrupted:
                break
            time.sleep(0.02)
        emit({"event": "result", "result": {"conversation_id": cid, "status": "ERROR",
              "error": "interrupted", "finished_reason": "interrupted", "num_turns": 1}})
        # Simulate real `agy` staying alive briefly after emitting interrupted result before exiting 1
        time.sleep(0.25)
        sys.stderr.write("error: interrupted\\n")
        sys.stderr.flush()
        sys.exit(1)
    emit({"event": "step_update", "step_update": {"conversation_id": cid, "step_index": 2,
          "state": "DONE", "step_type": "agent_response", "text_delta": "Recovered cleanly.\\n"}})
    emit({"event": "result", "result": {"conversation_id": cid, "status": "SUCCESS", "num_turns": 1}})
"""


class Fix6AgyInterruptRaceTests(unittest.TestCase):
    def test_interrupt_detaches_dying_process_with_no_retry_and_marks_seed(self):
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            fake = d / "slow_exit_agy.py"
            fake.write_text(SLOW_EXIT_AGY.replace("__PY__", sys.executable), encoding="utf-8")
            os.chmod(fake, stat.S_IRWXU)
            race_log = d / "race.jsonl"
            old = os.environ.get("RACE_LOG")
            os.environ["RACE_LOG"] = str(race_log)
            logs, ends, sentences = [], [], []
            end_ev = threading.Event()

            def on_end(sub):
                ends.append(sub)
                end_ev.set()

            t = agy_prov.AgyTalker(
                "gemini-4-neon-medium", "MY SEED", sentences.append, on_end,
                workspace_root=d / "ws", call_id="race", log=logs.append,
                binary=str(fake), cleanup_conversation=False,
            )
            try:
                t.start()
                # Turn 1 gets interrupted after fake `agy` enters slowturn, while process #1 lingers 250ms before exit(1)
                end_ev.clear()
                t.send("slowturn")
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and not (race_log.exists() and t.session_id):
                    time.sleep(0.02)
                self.assertTrue(race_log.exists() and t.session_id)
                t.interrupt()
                self.assertTrue(end_ev.wait(5))
                self.assertEqual(ends[-1], "interrupted")

                # Immediately send turn 2 while process #1 is still alive in its 250ms shutdown window!
                end_ev.clear()
                t.send("next question")
                self.assertTrue(end_ev.wait(5))
                self.assertEqual(ends[-1], "success")
                self.assertEqual(sentences[-1], "Recovered cleanly.")
                # Must NEVER have written into the dying process or retried!
                self.assertFalse(any("running it once more" in ln for ln in logs), logs)
                entries = [json.loads(ln) for ln in race_log.read_text().splitlines()]
                self.assertEqual(len(entries), 2)
                self.assertTrue(entries[0]["content"].startswith(agy_prov.TALKER_MARK))
                self.assertNotEqual(entries[0]["pid"], entries[1]["pid"])
                self.assertIn("--conversation", entries[1]["argv"])
            finally:
                t.stop()
                if old is None:
                    os.environ.pop("RACE_LOG", None)
                else:
                    os.environ["RACE_LOG"] = old


@unittest.skipIf(shutil.which("node") is None, "node")
class Fix7IceRestartGatheringTests(unittest.TestCase):
    def test_wait_ice_gathering_does_not_short_circuit_on_stale_complete(self):
        html = PAGE.read_text(encoding="utf-8")
        m_cands = re.search(r"function sdpCandidates\(sdp\) \{[^\n]+\}", html)
        m_wait = re.search(r"function waitIceGathering\(pc, capMs\) \{.*?\n\}", html, re.S)
        self.assertIsNotNone(m_cands)
        self.assertIsNotNone(m_wait)
        js = f"""
{m_cands.group(0)}
{m_wait.group(0)}
function makePc() {{
    const listeners = {{}};
    return {{
        iceGatheringState: 'complete', // stale state from previous offer!
        localDescription: {{ sdp: 'v=0\\r\\nm=audio 9 UDP/TLS/RTP/SAVPF 111\\r\\n' }}, // 0 candidates yet
        addEventListener(ev, fn) {{ (listeners[ev] = listeners[ev] || []).push(fn); }},
        removeEventListener(ev, fn) {{ listeners[ev] = (listeners[ev] || []).filter(x => x !== fn); }},
        emit(ev, payload) {{ (listeners[ev] || []).slice().forEach(fn => fn(payload || {{}})); }},
        listenerCount(ev) {{ return (listeners[ev] || []).length; }},
    }};
}}
(async () => {{
    const pc = makePc();
    const p = waitIceGathering(pc, 2000);
    setTimeout(() => {{
        pc.iceGatheringState = 'gathering';
        pc.emit('icegatheringstatechange');
    }}, 15);
    setTimeout(() => {{
        pc.localDescription.sdp += 'a=candidate:1 1 udp 1 192.168.1.2 50000 typ host\\r\\n';
        pc.emit('icecandidate', {{ candidate: {{ candidate: 'candidate:1' }} }});
    }}, 30);
    setTimeout(() => {{
        pc.iceGatheringState = 'complete';
        pc.emit('icegatheringstatechange');
    }}, 45);
    const why = await p;
    const out = {{
        why,
        cands: sdpCandidates(pc.localDescription.sdp),
        leftState: pc.listenerCount('icegatheringstatechange'),
        leftCand: pc.listenerCount('icecandidate'),
    }};
    process.stdout.write(JSON.stringify(out));
}})();
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual(got["why"], "complete")
        self.assertEqual(got["cands"], 1)
        self.assertEqual(got["leftState"], 0)
        self.assertEqual(got["leftCand"], 0)


class Fix8DropdownPersistenceTests(unittest.TestCase):
    def test_save_and_load_saved_talker_roundtrip_and_env_override(self):
        from voice_line import config, server
        with tempfile.TemporaryDirectory() as td:
            d = pathlib.Path(td)
            cfg_plain = config.build({"session": {"provider": "claude"}, "copy": {"model": "sonnet"}}, env={})
            self.assertIsNone(server.load_saved_talker(d, cfg=cfg_plain, which=lambda p: f"/usr/bin/{p}"))
            server.save_saved_talker(d, "agy", "gemini-4-neon-medium")
            p = d / "talker.json"
            self.assertTrue(p.is_file())
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
            self.assertEqual(
                server.load_saved_talker(d, cfg=cfg_plain, which=lambda pr: f"/usr/bin/{pr}"),
                ("agy", "gemini-4-neon-medium"),
            )
            # Missing CLI binary is not restored
            self.assertIsNone(server.load_saved_talker(d, cfg=cfg_plain, which=lambda pr: None))
            # Explicit env override wins over persisted dropdown selection
            cfg_env_p = config.build({}, env={"VOICE_LINE_SESSION_PROVIDER": "claude"})
            cfg_env_m = config.build({}, env={"VOICE_LINE_COPY_MODEL": "sonnet"})
            self.assertIsNone(server.load_saved_talker(d, cfg=cfg_env_p, which=lambda pr: f"/usr/bin/{pr}"))
            self.assertIsNone(server.load_saved_talker(d, cfg=cfg_env_m, which=lambda pr: f"/usr/bin/{pr}"))


class Fix9PhantomSttOverPlaybackTests(unittest.TestCase):
    def test_phantom_over_playback_echo_residuals_are_dropped_silently(self):
        from unittest.mock import patch
        from voice_line import audio as A
        from voice_line.hearing import AcousticEvidence, Reading
        from test_hearing import bare_audio

        def run_turn(level_db, speech_secs, text, *, caller_levels=(), verdict="read", conf=-0.2):
            lv = A.CallerLevel(margin_db=12.0)
            for db in caller_levels:
                lv.add(db)
            ac = AcousticEvidence(
                "gate", True, 1, 40, 20, 40, 0, speech_secs, max(1.1, speech_secs + 0.5),
                "smart turn: complete", clean_caller_secs=0.0,
                voiced_rms_db=level_db, snr_db=35.0, vad_max=0.999,
            )
            rs = (Reading("parakeet tdt int8", text, conf, verdict, "low confidence" if verdict == "unsure" else ""),)
            audio, _, emitted = bare_audio()
            audio.det = type("D", (), {"open": False})()
            audio.said_log = [(time.monotonic() - 1.5, "Want me to pop a window open on your screen for it?")]
            with patch.object(A, "CALLER_LEVEL", lv):
                audio._emit_hearing(ac, rs, near=True, near_any=True)
            return emitted

        # 1. Replays "Screen camera?" (19:38:16Z): -36.6 dBFS over playback while caller is at -20.0 dBFS -> silent drop
        em = run_turn(-36.6, 0.48, "Screen camera?", caller_levels=(-20.0, -19.8, -20.2))
        self.assertEqual([type(e).__name__ for e in em], ["HearingUncertain"])
        self.assertIs(em[0].evidence["clarify"], False)
        self.assertIn("distant sound", em[0].evidence["reason"])

        # 2. Replays "This is dominant." (19:24:39Z): -33.0 dBFS, 0.58s over playback before caller level is known -> silent drop
        em = run_turn(-33.0, 0.58, "This is dominant.", caller_levels=())
        self.assertEqual([type(e).__name__ for e in em], ["HearingUncertain"])
        self.assertIs(em[0].evidence["clarify"], False)
        self.assertIn("faint short sound", em[0].evidence["reason"])

        # 3. Unverified ("unsure") Parakeet reading over playback is never admitted as CallerTurnEnd
        em = run_turn(-20.0, 0.70, "weird hallucination", caller_levels=(-20.0, -20.0, -20.0), verdict="unsure", conf=-1.8)
        self.assertEqual([type(e).__name__ for e in em], ["HearingUncertain"])
        self.assertIs(em[0].evidence["clarify"], False)
        self.assertIn("unverified reading", em[0].evidence["reason"])

        # 4. Real barge-ins STILL pass:
        #    (a) normal phone barge-in (-25.2 vs -20.0)
        em = run_turn(-25.2, 0.70, "Yeah, I dropped it.", caller_levels=(-20.0, -20.0, -20.0))
        self.assertEqual([type(e).__name__ for e in em], ["CallerTurnEnd"])
        #    (b) quiet headset calibrated at -32.0 speaking at -34.2
        em = run_turn(-34.2, 0.70, "Open AnyDesk.", caller_levels=(-32.0, -31.8, -32.2))
        self.assertEqual([type(e).__name__ for e in em], ["CallerTurnEnd"])
        #    (c) quiet headset speaking a full sentence (>= 0.8 s) before calibration
        em = run_turn(-33.5, 1.20, "Hold on, check the other branch first.", caller_levels=())
        self.assertEqual([type(e).__name__ for e in em], ["CallerTurnEnd"])


if __name__ == "__main__":
    unittest.main()
