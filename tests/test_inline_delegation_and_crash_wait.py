"""Regression tests for two live voice-line bugs:
1. Inline delegation discipline + runtime safeguard:
   - Prompts (`orchestra-v2.md`, `orchestra.md`, `talker.TURN_RULE`, `agy.AGENT_MD`) explicitly forbid running
     anything taking more than a few seconds inline (disk scans, duplicate-file checks, scripts, tests) and require
     delegating to a coding session.
   - `AgyTalker` runtime safeguard cuts a stuck bare inline `run_command` after `inline_cmd_timeout_s` instead of
     freezing the call for 180 s and killing the talker with `running = False`.
2. Crashed/unfinished turn vs `WAITING ON YOU`:
   - Antigravity `_Agy` parser matches `GENERIC` results by `step_index`, clears stale pending calls on turn
     boundaries, and flags `Command failed to run:` (`no space left on device`) as an error.
   - Uncompleted tool calls on a crashed/idle/dead session (no live writer, crash error in turn, or stalled > 15 min
     with no confirmed terminal prompt) are NEVER miscategorized as `WAITING ON YOU: waiting, maybe for your permission`,
     and instead appear cleanly as a crashed/unfinished turn.
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import textwrap
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from orchestra_util import fake_bin  # noqa: E402
from test_orchestra_digest import NOW, caller, result, tool  # noqa: E402
from test_orchestra_stores import write_jsonl  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import talker as TK  # noqa: E402
from voice_line.orchestra import transcript as X  # noqa: E402
from voice_line.orchestra import waiting as W  # noqa: E402
from voice_line.providers import agy  # noqa: E402


class InlineDelegationTests(unittest.TestCase):
    def test_all_talker_prompts_and_agent_md_forbid_slow_inline_commands(self):
        v2 = (ROOT / "voice_line" / "prompts" / "orchestra-v2.md").read_text(encoding="utf-8").lower()
        v1 = (ROOT / "voice_line" / "prompts" / "orchestra.md").read_text(encoding="utf-8").lower()
        rule = TK.TURN_RULE.lower()
        agent = agy.AGENT_MD.lower()
        for label, doc in (("orchestra-v2.md", v2), ("orchestra.md", v1), ("TURN_RULE", rule), ("AGENT_MD", agent)):
            with self.subTest(doc=label):
                self.assertIn("few seconds", doc)
                self.assertTrue(
                    any(k in doc for k in ("disk", "du ", "`du`", "duplicate")),
                    f"{label} should explicitly warn against inline slow scans/scripts",
                )
                self.assertIn("session", doc)

    def test_all_talker_prompts_enforce_english_only_tts(self):
        docs = (
            ("orchestra-v2.md", (ROOT / "voice_line" / "prompts" / "orchestra-v2.md").read_text(encoding="utf-8").lower()),
            ("orchestra.md", (ROOT / "voice_line" / "prompts" / "orchestra.md").read_text(encoding="utf-8").lower()),
            ("phone.md", (ROOT / "voice_line" / "prompts" / "phone.md").read_text(encoding="utf-8").lower()),
            ("TURN_RULE", TK.TURN_RULE.lower()),
            ("AGENT_MD", agy.AGENT_MD.lower()),
        )
        for label, doc in docs:
            with self.subTest(doc=label):
                self.assertIn("english", doc)
                self.assertIn("arabic", doc)
                self.assertIn("garbled", doc)
                self.assertIn("translate", doc)

    def test_agy_talker_cuts_hung_inline_run_command_and_stays_alive(self):
        """A bare built-in `run_command` that blocks past `inline_cmd_timeout_s` must be stopped cleanly without
        waiting 180 s or leaving `talker.alive == False` ('not at my desk')."""
        with tempfile.TemporaryDirectory() as td:
            fake_agy = pathlib.Path(td) / "fake_agy.py"
            fake_agy.write_text(textwrap.dedent("""\
                #!/usr/bin/env python3
                import json, sys, time
                print(json.dumps({"event": "init", "conversation_id": "conv-inline-1"}), flush=True)
                for line in sys.stdin:
                    print(json.dumps({
                        "event": "step_update",
                        "step_update": {
                            "step_index": 2,
                            "step_type": "tool",
                            "state": "RUNNING",
                            "tool_name": "run_command",
                            "tool_info": {"parameters": {"CommandLine": "du -hd 1 ~ && find ~ -type f"}},
                        },
                    }), flush=True)
                    time.sleep(30)
            """), encoding="utf-8")
            fake_agy.chmod(0o755)

            said, ended, logs = [], [], []
            done_ev = threading.Event()

            def on_end(sub):
                ended.append(sub)
                done_ev.set()

            t = agy.AgyTalker(
                "gemini-4-hydrogen-medium",
                "system prompt",
                on_sentence=said.append,
                on_turn_end=on_end,
                workspace_root=td,
                binary=str(fake_agy),
                cleanup_conversation=False,
                log=logs.append,
                inline_cmd_timeout_s=0.35,
            )
            t.start()
            try:
                t0 = time.monotonic()
                t.send("Check what is eating my disk space.")
                self.assertTrue(done_ev.wait(4.0), f"inline safeguard did not trigger; logs={logs}")
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 3.0)
                self.assertTrue(t.alive, "talker must remain alive after cutting a slow inline command")
                self.assertTrue(any("session" in s.lower() or "inline" in s.lower() for s in said), said)
                self.assertEqual(ended[-1], "success")
            finally:
                t.stop()


class CrashedTurnVsWaitingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_agy_parser_matches_by_step_index_flags_enospc_and_resets_on_new_turn(self):
        """Reproduces the exact 08:06Z `transcript_full.jsonl` sequence: step 1490 called [read_file, run_command,
        run_command], step 1491 was dropped on ENOSPC, steps 1492 & 1493 failed with `Command failed to run: ... no
        space left on device`. Must NOT shift 1492 onto read_file, leave 1490.2 orphaned, or corrupt step 1496."""
        rows = [
            {"step_index": 1484, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": X.iso(NOW - 2400), "content": "<USER_REQUEST>\nFix inline delegation.\n</USER_REQUEST>"},
            {"step_index": 1490, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "created_at": X.iso(NOW - 2380), "content": "",
             "tool_calls": [
                 {"name": "read_file", "args": {"Path": "/w/orchestra.md"}},
                 {"name": "run_command", "args": {"CommandLine": "tail -n 20 call.txt"}},
                 {"name": "run_command", "args": {"CommandLine": "grep -rn run_command voice_line/"}},
             ]},
            # Step 1491 (read_file result) dropped on disk full!
            {"step_index": 1492, "source": "MODEL", "type": "GENERIC", "status": "DONE",
             "created_at": X.iso(NOW - 2370),
             "content": "Created At: 2026-12-30T11:06:26+03:00\nCompleted At: 2026-12-30T11:06:35+03:00\n"
                        "Command failed to run: failed to build host shell injection: open /tmp/x: no space left on device"},
            {"step_index": 1493, "source": "MODEL", "type": "GENERIC", "status": "DONE",
             "created_at": X.iso(NOW - 2370),
             "content": "Created At: 2026-12-30T11:06:26+03:00\nCompleted At: 2026-12-30T11:06:35+03:00\n"
                        "Command failed to run: failed to build host shell injection: open /tmp/y: no space left on device"},
        ]
        p = self.dir / "transcript_full.jsonl"
        write_jsonl(p, rows)
        evs = X.events("agy", p, 0)
        ts = X.turns(evs)
        self.assertEqual(len(ts), 1)
        t = ts[-1]
        # 1492 -> 1490.1 (run_command), 1493 -> 1490.2 (run_command); BOTH marked error=True!
        self.assertIn("1490.1", t["results"])
        self.assertIn("1490.2", t["results"])
        self.assertTrue(t["results"]["1490.1"]["error"])
        self.assertTrue(t["results"]["1490.2"]["error"])
        self.assertNotIn("1490.0", t["results"])  # dropped step 1491 was NOT falsely paired with 1492's error!

        # Must NEVER be misclassified as waiting on permission — it crashed from ENOSPC!
        self.assertIsNone(W.pending(evs, NOW, ""))
        self.assertIsNone(W.pending(evs, NOW - 2300, ""))  # even 70 s after crash!

        # And digest.unfinished() must report it as crashed/unfinished with the disk-space reason
        stalls = DG.unfinished(evs, NOW)
        self.assertTrue(stalls, "crashed unended turn must appear under unfinished")
        self.assertIn("no space left on device", stalls[0].lower())

        # When a new turn starts (step 1494/1496), leftover 1490.0 MUST NOT shift step 1497's result off by one!
        rows2 = rows + [
            {"step_index": 1494, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": X.iso(NOW - 30), "content": "<USER_REQUEST>\nDisk freed, continue.\n</USER_REQUEST>"},
            {"step_index": 1496, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "created_at": X.iso(NOW - 20), "content": "",
             "tool_calls": [
                 {"name": "read_file", "args": {"Path": "/w/cards.py"}},
                 {"name": "run_command", "args": {"CommandLine": "python3 -c 'raise SystemExit(1)'"}},
             ]},
            {"step_index": 1497, "source": "MODEL", "type": "GENERIC", "status": "DONE",
             "created_at": X.iso(NOW - 18), "content": "Showing lines 1-50 of 50\n1: ok"},
            {"step_index": 1498, "source": "MODEL", "type": "GENERIC", "status": "DONE",
             "created_at": X.iso(NOW - 17), "content": "Command exited with code 1.\nTraceback..."},
        ]
        write_jsonl(p, rows2)
        evs2 = X.events("agy", p, 0)
        t2 = X.turns(evs2)[-1]
        self.assertFalse(t2["results"]["1496.0"]["error"])  # read_file succeeded!
        self.assertTrue(t2["results"]["1496.1"]["error"])   # run_command failed!

    def test_uncompleted_run_command_on_stalled_idle_or_dead_session_is_unfinished_not_waiting(self):
        """Even when a session crashes cleanly mid-run_command (leaving the last tool call with NO result at all):
        - If the turn is stalled/idle (> 15 min quiet) with no confirmed terminal blocking prompt -> NOT WAITING ON YOU.
        - If no live writer process holds the session (`writer is None`) -> NOT WAITING ON YOU.
        - If a live terminal DOES show a real blocking prompt on screen even after 20 min -> STILL WAITING ON YOU!"""
        sid = "7039fe86-3cfb-4783-9225-a580541a6d72"
        home = self.dir / "agy_home"
        log_p = home / "brain" / sid / ".system_generated" / "logs" / "transcript_full.jsonl"
        rows = [
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": X.iso(NOW - 2400), "content": "<USER_REQUEST>\nFix bug.\n</USER_REQUEST>"},
            {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "created_at": X.iso(NOW - 2390), "content": "",
             "tool_calls": [{"name": "run_command", "args": {"CommandLine": "grep -rn foo voice_line/"}}]},
            # Process crashed mid-run_command: NO step 3 ever written!
        ]
        write_jsonl(log_p, rows)
        bins = fake_bin(self.dir / "bin")
        mod_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(NOW - 2400))
        listing = f"ID  SIZE  MODIFIED  STATUS  TITLE\n{sid}  10 KB  {mod_str}  idle  Fix Voice Line\n"
        st = S.AgyStore(binary="agy", run_text=lambda argv: listing, home=home)
        orch = O.Orchestrator(
            self.dir / "state", clis=("agy",), stores={"agy": st},
            adapters={"agy": C.adapter("agy", bins["agy"])},
            clock=lambda: NOW, typer=lambda pid: None,
        )
        dig = DG.Digester(orch, hours=24)
        orch.digester = dig
        dig.refresh()
        try:
            # 1. Stalled 40 min ago, no live writer -> NOT waiting, IS unfinished
            self.assertEqual(orch.waits_of("agy", sid, writer=None), [])
            stalls = DG.unfinished(dig.events(("agy", sid)), NOW)
            self.assertTrue(stalls)

            # 2. Stalled 40 min ago, writer open in terminal with NO readable prompt screen -> NOT waiting!
            w_open = S.Writer(4242, "terminal", "active", "agy list + presence lock")
            self.assertEqual(orch.waits_of("agy", sid, writer=w_open), [])

            # 3. Freshly crashed 60 s ago with NO live writer process (`writer=None`) -> NOT waiting!
            evs_fresh = [
                {"k": "user", "at": NOW - 70, "text": "Fix bug."},
                {"k": "tool", "at": NOW - 60, "id": "2.0", "name": "run_command", "what": "grep -rn foo",
                 "cmd": "grep -rn foo", "path": None, "kind": "command"},
            ]
            self.assertEqual(orch.waits_of("agy", sid, evs=evs_fresh, writer=None), [])

            # 4. Real live terminal screen showing an explicit permission prompt EVEN after 40 min -> STILL waiting!
            class _PromptTarget:
                def screen(self):
                    return "Allow execution of: rm -rf ../drafts-old?\n❯ 1. Yes, allow once\n  2. No\nEnter to confirm"

            orch._wait_screen_cache.clear()
            orch.typer = lambda pid: _PromptTarget()
            waits_real = orch.waits_of("agy", sid, writer=w_open)
            self.assertEqual(len(waits_real), 1)
            self.assertEqual(waits_real[0].kind, "permission")
        finally:
            orch.close()


if __name__ == "__main__":
    unittest.main()
