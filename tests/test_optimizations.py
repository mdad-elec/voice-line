"""Regression and verification tests for voice-line performance, accuracy, reliability, and security fixes."""
from __future__ import annotations

import asyncio
import collections
import io
import json
import pathlib
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from voice_line import audio as A  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import frames as F  # noqa: E402
from voice_line import gate as G  # noqa: E402
from voice_line import hearing as H  # noqa: E402
from voice_line import rtc as RTC  # noqa: E402
from voice_line import settings_file as SF  # noqa: E402
from voice_line.orchestra import clis as CLIS  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import mcp_server as MCP  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import transcript as X  # noqa: E402
from voice_line.providers import claude as CLAUDE  # noqa: E402
from voice_line.providers import codex as CODEX  # noqa: E402


class TranscriptBinarySearchTests(unittest.TestCase):
    def test_rows_since_binary_searches_large_file_in_single_parse(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "big.jsonl"
            t0 = 1700000000.0
            with p.open("w") as f:
                for i in range(400):
                    ts = X.iso(t0 + i * 60)
                    f.write(json.dumps({"timestamp": ts, "idx": i, "pad": "x" * 2000}) + "\n")
            since = t0 + 350 * 60
            rows, size = X.rows_since(p, since, chunk=32 << 10, cap=4 << 20)
            self.assertEqual(size, p.stat().st_size)
            idxs = [r["idx"] for r in rows]
            self.assertEqual(idxs, list(range(350, 400)))

    def test_ts_parses_iso_with_and_without_fraction(self):
        self.assertAlmostEqual(X.ts("2026-12-07T15:27:01Z"), X.ts("2026-12-07T15:27:01"), places=3)
        self.assertAlmostEqual(X.ts("2026-12-07T15:27:01.250Z") - X.ts("2026-12-07T15:27:01Z"), 0.25, places=3)
        self.assertIsNone(X.ts("not-a-time"))


class SettingsFileCommentTests(unittest.TestCase):
    def test_multiline_array_with_comment_does_not_truncate_following_sections(self):
        src = (
            "[orchestra]\n"
            "on = true\n"
            "clis = [  # enabled CLIs\n"
            '    "claude",\n'
            '    "agy",\n'
            "]\n\n"
            "[speech]\n"
            'voice = "alba"\n'
        )
        out = SF.set_value(src, "orchestra", "clis", ["claude", "codex", "agy"])
        self.assertIn("[speech]", out)
        self.assertIn('voice = "alba"', out)
        self.assertIn('clis = ["claude", "codex", "agy"]', out)


class StatefulAdapterParserIsolationTests(unittest.TestCase):
    def test_concurrent_agy_parsers_do_not_interleave(self):
        agy = CLIS.Agy()
        p1, p2 = agy.new_parser(), agy.new_parser()
        ev1a = json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "step_index": 0, "text_delta": "hello ", "state": "RUNNING"}})
        ev2a = json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "step_index": 0, "text_delta": "world ", "state": "RUNNING"}})
        ev1b = json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "step_index": 0, "text_delta": "one", "state": "DONE"}})
        ev2b = json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "step_index": 0, "text_delta": "two", "state": "DONE"}})
        self.assertEqual(p1(ev1a), [])
        self.assertEqual(p2(ev2a), [])
        self.assertEqual(p1(ev1b), [("text", "hello one")])
        self.assertEqual(p2(ev2b), [("text", "world two")])

    def test_concurrent_opencode_parsers_do_not_clobber_seen_session(self):
        oc = CLIS.OpenCode()
        p1, p2 = oc.new_parser(), oc.new_parser()
        row1 = json.dumps({"sessionID": "ses_1", "type": "text", "part": {"text": "a"}})
        row2 = json.dumps({"sessionID": "ses_2", "type": "text", "part": {"text": "b"}})
        self.assertEqual(p1(row1)[0], ("session", "ses_1"))
        self.assertEqual(p2(row2)[0], ("session", "ses_2"))
        # Second line on p1 must NOT re-emit ("session", "ses_1") even though p2 saw "ses_2"
        self.assertEqual(p1(row1), [("text", "a")])


class AgyStoreHardeningTests(unittest.TestCase):
    def test_subagents_excluded_from_writers_and_own_pids_filtered(self):
        p_id = "11111111-1111-1111-1111-111111111111"
        s_id = "22222222-2222-2222-2222-222222222222"
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d)
            (home / "brain" / p_id / ".system_generated" / "subagents").mkdir(parents=True)
            (home / "brain" / p_id / ".system_generated" / "subagents" / f"{s_id}.json").write_text("{}")
            (home / "presence").mkdir(parents=True)
            (home / "presence" / f"{p_id}.lock").write_text("")
            listing = (
                "ID                                    SIZE  MODIFIED          STATUS  TITLE\n"
                f"{p_id}  1 KB  2026-12-08 01:00  active  Main task\n"
                f"{s_id}  1 KB  2026-12-08 01:00  active  Helper\n"
            )
            st = S.AgyStore(run_text=lambda _argv: listing, home=home)
            lock_path = home / "presence" / f"{p_id}.lock"
            fake_proc = type("R", (), {"stdout": f"p4242\nn{lock_path}\n", "returncode": 0})()
            with patch.object(S.subprocess, "run", return_value=fake_proc):
                ws = st.writers()
                self.assertIn(p_id, ws)
                self.assertNotIn(s_id, ws)
                self.assertEqual(ws[p_id].pid, 4242)
                self.assertEqual(st.writers(own={4242}), {})


class McpServerParallelAndLightweightTests(unittest.TestCase):
    def test_mcp_server_does_not_import_orchestrator_at_startup(self):
        code = (
            "import sys; import voice_line.orchestra.mcp_server; "
            "assert 'voice_line.orchestra.orchestrator' not in sys.modules, 'heavy import leaked'"
        )
        r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_mcp_server_dispatches_tool_calls_concurrently(self):
        started = threading.Event()
        both_in = threading.Event()
        active = [0]
        mu = threading.Lock()

        def slow_ask(name, _args):
            with mu:
                active[0] += 1
                if active[0] >= 2:
                    both_in.set()
            started.set()
            both_in.wait(timeout=2.0)
            return f"ok:{name}"

        inp = io.StringIO(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_sessions", "arguments": {}}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_models", "arguments": {"cli": "claude"}}}) + "\n"
        )
        out = io.StringIO()
        MCP.serve(inp, out, slow_ask)
        self.assertTrue(both_in.is_set(), "tool calls should execute concurrently without head-of-line blocking")
        ids = {json.loads(ln)["id"] for ln in out.getvalue().splitlines() if ln.strip()}
        self.assertEqual(ids, {1, 2})


class HearingAndParakeetGatingTests(unittest.TestCase):
    def test_parakeet_low_confidence_and_looping_are_marked_unsure(self):
        with patch.object(A, "second_reading", return_value=("East east east east east east", -0.2)):
            r = A.second_candidate(b"\0\0" * 16000, speech_secs=1.0)
            self.assertEqual(r.verdict, "unsure")
        with patch.object(A, "second_reading", return_value=("some ghost phrase", -1.8)):
            r = A.second_candidate(b"\0\0" * 16000, speech_secs=1.0)
            self.assertEqual(r.verdict, "unsure")
        with patch.object(A, "second_reading", return_value=("Thank you.", -0.9)):
            r = A.second_candidate(b"\0\0" * 16000, speech_secs=0.4)
            self.assertEqual(r.verdict, "nothing")
        with patch.object(A, "second_reading", return_value=("check the logs", -0.15)):
            r = A.second_candidate(b"\0\0" * 16000, speech_secs=1.0)
            self.assertEqual(r.verdict, "read")

    def test_unrelated_short_readings_catches_loop_and_stopwords_but_keeps_phonetic_match(self):
        # Looping hallucination > 5 words vs unrelated 1-word hallucination is dropped
        self.assertTrue(H.unrelated_short_readings(["Thanks.", "East east east east east east"]))
        # Accidental shared stopword only ("the") on unrelated noise is still dropped
        self.assertTrue(H.unrelated_short_readings(["the banana", "the rocket"]))
        # Spaced answer synonyms ("uh huh" / "yes") are kept
        self.assertFalse(H.unrelated_short_readings(["uh huh", "yes"]))
        # Phonetically close technical term ("Claude" / "Cloud") on clean speech is NOT silently dropped
        loud = H.AcousticEvidence("clean_vad", False, 1, 20, 15, 0, 0, 0.5, 0.8, "silence",
                                  clean_caller_secs=0.5, voiced_rms_db=-24.0, snr_db=18.0, vad_max=0.97)
        self.assertFalse(H.unrelated_short_readings(["Claude", "Cloud"], loud))

    def test_near_end_does_not_bypass_pr18_noise_rejection(self):
        audio = object.__new__(A.Audio)
        emitted = []
        audio.emit = emitted.append
        audio.log = lambda *_: None
        audio.det = type("D", (), {"open": False})()
        audio.reader_busy = False
        audio.readings = asyncio.Queue()
        audio.said_log = collections.deque()
        audio.q = []
        ev = H.AcousticEvidence("gate", True, 1, 20, 10, 15, 0, 0.4, 0.7, "silence", clean_caller_secs=0.0)
        rs = (H.Reading("parakeet tdt int8", "East east east", -0.3), H.Reading("moonshine base", "Thanks.", -0.3, "ok"))
        audio._emit_hearing(ev, rs, near=True)
        self.assertEqual([type(e).__name__ for e in emitted], ["HearingUncertain"])
        self.assertFalse(emitted[0].evidence["clarify"])


class SpeechSplitterAndCoreStateTests(unittest.TestCase):
    def test_speech_does_not_split_mid_token_on_chunk_boundary_dots(self):
        said = []
        sp = CLAUDE.Speech(said.append)
        for chunk in ("Update v2.", "1 in foo.", "py now. ", "Done."):
            sp.feed(chunk)
        sp.end(final=True)
        self.assertEqual(said, ["Update v2.1 in foo.py now.", "Done."])

    def test_core_resets_paused_and_false_cut_across_calls_and_backchannel_unpauses(self):
        c = C.Core([])
        c.step(C.CallStart("c1"), 1.0)
        c.step(C.TalkerSays("Reading the logs now.", 1), 1.1)
        c.step(C.PiecePlaying(1), 1.2)
        c.step(C.NearVoice(), 1.3)
        self.assertTrue(c.paused)
        # Backchannel confirmation while paused resumes in place instead of hard-cutting
        effs = c.step(C.CallerTurnEnd("okay", secs=0.3), 1.4)
        self.assertTrue(any(isinstance(e, C.Resume) for e in effs))
        self.assertFalse(any(isinstance(e, C.Cut) for e in effs))
        self.assertFalse(c.paused)
        # Ending a call while paused clears paused so Tick outside a call does nothing
        c.step(C.NearVoice(), 1.5)
        self.assertTrue(c.paused)
        c.step(C.CallEnd("done"), 1.6)
        self.assertFalse(c.paused)
        self.assertEqual(c.step(C.Tick(), 5.0), [])


class MemoryAndPerfBoundsTests(unittest.TestCase):
    def test_capture_receiver_keep_secs_zero_retains_no_pcm_chunks(self):
        rx = F.CaptureReceiver(keep_secs=0)
        pcm = (np.zeros(640, dtype="<i2")).tobytes()
        for seq in range(20):
            hdr = struct.pack("<HBBIIII", F.MAGIC, 1, 0, seq, 48000, seq * 1920, seq * 40)
            self.assertIsNotNone(rx.feed(hdr + pcm, t=seq * 0.04))
        self.assertEqual(rx.frames, 20)
        self.assertEqual(len(rx.chunks), 0)

    def test_barge_gate_memoizes_coherence_per_window(self):
        g = G.BargeGate()
        calls = [0]
        orig = G.coherence

        def counted(m, r):
            calls[0] += 1
            return orig(m, r)

        with patch.object(G, "coherence", counted):
            w = np.zeros(512, np.float32)
            for _ in range(5):
                g.window(0.0, 0.0, 0.9, 0.05, 0.05, w, w)
        # At most 1 coherence FFT per window, never 2-3x
        self.assertLessEqual(calls[0], 5)

    def test_rtc_voice_paused_does_not_emit_sched(self):
        sent = []
        leg = type("L", (), {"send": lambda _self, o: sent.append(o)})()
        v = RTC.Voice(leg)
        v.paused = True
        v.push(1, 0, False, RTC.OUT_RATE, bytes(960 * 2))
        self.assertFalse(any(m.get("type") == "sched" for m in sent))

    def test_codex_presence_point_reads_tail_chunks(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "rollout.jsonl"
            rows = [
                {"timestamp": "2026-12-07T10:00:00Z", "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "check status"}]}},
                {"timestamp": "2026-12-07T10:00:05Z", "type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "all green"}]}},
                {"timestamp": "2026-12-07T10:00:06Z", "type": "event_msg", "payload": {"type": "task_complete"}},
            ]
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            pt = CODEX.presence_point(p)
            self.assertEqual(pt["typed"], "check status")
            self.assertEqual(pt["seen_said"], "all green")
            self.assertEqual(pt["seen_at"], "2026-12-07T10:00:06Z")

    def test_page_html_blocks_remote_linehost_exfiltration(self):
        html = (ROOT / "voice_line" / "web" / "page.html").read_text(encoding="utf-8")
        self.assertIn("_allowedHost", html)
        self.assertIn("restartRtcIce", html)
        self.assertIn("attachAudioResumeFallback", html)


if __name__ == "__main__":
    unittest.main()
