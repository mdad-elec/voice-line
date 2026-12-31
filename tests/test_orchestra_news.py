"""What is new since the last call the caller heard: stopped-unfinished work, finished work, and heard calls."""
import json
import os
import pathlib
import tempfile
import unittest

from voice_line.orchestra import digest as DG
from voice_line.orchestra import talker as T
from voice_line.orchestra import transcript as X

NOW = 1_800_000_000.0
H = 3600.0


def ev(k, at, **kw):
    return dict(k=k, at=at, **kw)


def tool(at, tid, name="Bash", what="cargo build"):
    return ev("tool", at, id=tid, name=name, what=what, cmd=what if name == "Bash" else None, path=None, kind="command")


class Unfinished(unittest.TestCase):
    def test_a_turn_quiet_without_an_end_has_stopped(self):
        evs = [ev("user", NOW - 9 * H, text="build the Rust rewrite"), tool(NOW - 9 * H + 60, "t1")]
        got = DG.unfinished(evs, NOW)
        self.assertEqual(len(got), 1)
        self.assertIn("stopped mid-work 8 h 59 min ago", got[0])
        self.assertIn("build the Rust rewrite", got[0])
        self.assertIn("Bash (cargo build)", got[0])

    def test_an_ended_or_fresh_turn_has_not(self):
        ended = [ev("user", NOW - 9 * H, text="x"), ev("said", NOW - 9 * H + 5, text="done"), ev("end", NOW - 9 * H + 6)]
        fresh = [ev("user", NOW - 120, text="x"), tool(NOW - 60, "t1")]
        self.assertEqual(DG.unfinished(ended, NOW), [])
        self.assertEqual(DG.unfinished(fresh, NOW), [])

    def test_background_work_that_never_came_back(self):
        launch = "Async agent launched successfully.\nagentId: a1b2c3 (internal ID)"
        evs = [ev("user", NOW - 5 * H, text="sweep"), tool(NOW - 5 * H, "t1", "Agent", "Sweep the makers"),
               ev("result", NOW - 5 * H + 1, id="t1", text=launch, error=False),
               ev("said", NOW - 5 * H + 2, text="started"), ev("end", NOW - 5 * H + 3)]
        got = DG.unfinished(evs, NOW)
        self.assertEqual(len(got), 1)
        self.assertIn("«Sweep the makers»", got[0])
        self.assertIn("never reported finished", got[0])
        progress = ev("bg", NOW - 4 * H, task="a1b2c3", status="completed",
                      summary='Agent "Sweep" is waiting on its own background work', result="still going")
        self.assertIn("last heard from 4 h 0 min ago", DG.unfinished(evs + [progress], NOW)[0])
        report = dict(progress, result="R" * 2000)              # (the same notice carrying its full report: done)
        self.assertEqual(DG.unfinished(evs + [report], NOW), [])
        done = ev("bg", NOW - 3 * H, task="a1b2c3", status="completed", summary="Agent finished", result="ok")
        self.assertEqual(DG.unfinished(evs + [done], NOW), [])
        handback = ev("notice", NOW - 3 * H, text='<agent-message from="a1b2c3">report</agent-message>')
        self.assertEqual(DG.unfinished(evs + [handback], NOW), [])

    def test_launch_text_quoted_in_a_result_is_not_a_launch(self):
        # 2026-12-10: a grep over another transcript printed «running in background with ID: …»; it was told as stalled.
        quoted = '/x/s.jsonl:"content":"Command running in background with ID: b35mehynk. Output is being written'
        evs = [ev("user", NOW - 5 * H, text="x"), tool(NOW - 5 * H, "t1", what="grep -o … s.jsonl"),
               ev("result", NOW - 5 * H + 1, id="t1", text=quoted, error=False), ev("end", NOW - 5 * H + 2)]
        self.assertEqual(DG.unfinished(evs, NOW), [])
        real = "Command running in background with ID: b35mehynk. Output is being written to: /tmp/x.output"
        evs[2] = dict(evs[2], text=real)
        self.assertIn("never reported finished", DG.unfinished(evs, NOW)[0])

    def test_a_finished_agents_id_is_not_a_launch(self):
        sync = "the report…\nagentId: a1b2c3 (use SendMessage with to: 'a1b2c3' to continue this agent)"
        evs = [ev("user", NOW - 5 * H, text="x"), tool(NOW - 5 * H, "t1", "Agent", "Look"),
               ev("result", NOW - 5 * H + 1, id="t1", text=sync, error=False), ev("end", NOW - 5 * H + 2)]
        self.assertEqual(DG.unfinished(evs, NOW), [])

    def test_the_same_stall_is_one_tag_as_it_ages(self):
        evs = [ev("user", NOW - 9 * H, text="x"), tool(NOW - 9 * H, "t1")]
        self.assertEqual(DG._stall_tag(DG.unfinished(evs, NOW)[0]), DG._stall_tag(DG.unfinished(evs, NOW + 7200)[0]))


class FailedEnd(unittest.TestCase):
    def test_a_turn_that_ended_on_a_failed_call_is_failed(self):
        evs = [ev("user", NOW - H, text="run the backtest"), tool(NOW - H + 1, "t1", what="python bt.py"),
               ev("result", NOW - H + 2, id="t1", text="Traceback: KeyError 'px'", error=True),
               ev("said", NOW - H + 3, text="The backtest crashed."), ev("end", NOW - H + 4)]
        got = DG.failed_end(X.turns(evs)[-1])
        self.assertIn("ended on a failed Bash (python bt.py)", got)
        self.assertIn("KeyError", got)

    def test_a_failure_it_recovered_from_is_not(self):
        evs = [ev("user", NOW - H, text="x"), tool(NOW - H + 1, "t1"),
               ev("result", NOW - H + 2, id="t1", text="boom", error=True), tool(NOW - H + 3, "t2"),
               ev("result", NOW - H + 4, id="t2", text="ok", error=False), ev("end", NOW - H + 5)]
        self.assertIsNone(DG.failed_end(X.turns(evs)[-1]))
        self.assertIsNone(DG.failed_end(X.turns([ev("user", NOW, text="x"), ev("end", NOW + 1)])[-1]))


class HeadlessTurnsEnd(unittest.TestCase):
    def test_a_reply_that_ends_its_turn_is_an_end(self):
        rows = [{"type": "user", "timestamp": "2026-12-09T10:00:00Z", "message": {"content": "go"}},
                {"type": "assistant", "timestamp": "2026-12-09T10:00:05Z",
                 "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Done."}]}}]
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "s.jsonl"
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            evs = X.events("claude", p, 0)
        self.assertEqual([e["k"] for e in evs][-1], "end")
        self.assertTrue(X.turns(evs)[-1]["ended"])


class HeardCalls(unittest.TestCase):
    def test_a_call_that_sounded_nothing_is_not_the_last_call(self):
        with tempfile.TemporaryDirectory() as d:
            calls = pathlib.Path(d)
            (calls / "call-a-c1.txt").write_text("10:00:01.000Z  I said: Hi.\n10:00:02.000Z  I heard: hello\n")
            os.utime(calls / "call-a-c1.txt", (NOW - 8 * H, NOW - 8 * H))
            (calls / "call-b-c2.txt").write_text("17:00:01.000Z  I did not say: Hi.\n")
            os.utime(calls / "call-b-c2.txt", (NOW - 120, NOW - 120))
            # Last heard speech was at 10:00:01Z, 1 s before the trailing 10:00:02Z `I heard:` line.
            self.assertEqual(T.last_call_end(calls, "c3", 3600, now=NOW), NOW - 8 * H - 1.0)
            self.assertIn("I heard: hello", T.pickup("c3", calls))

    def test_silent_tail_before_hangup_does_not_drop_finished_result(self):
        """Regression: caller last heard speech at 03:15:40Z (turn triggered at 03:15:22Z), stayed silently on the
        line until hanging up at 03:22:03Z. Worker a3 finished at 03:21:52Z (flushed at 03:22:26Z). Next call at
        03:35:37Z must NOT use 03:22:03Z (st_mtime) as the cutoff and drop the 03:21Z/03:22Z result."""
        base = X.ts("2026-12-31T03:13:44Z")
        with tempfile.TemporaryDirectory() as d:
            calls = pathlib.Path(d)
            rec = calls / "call-20261231T031344Z-c001.txt"
            rec.write_text(
                "03:13:44.539Z  call: started (call c001)\n"
                "03:13:45.130Z  pick-up: begun\n"
                "03:13:57.225Z  I said: Morning, pulling up the report.\n"
                "03:15:16.486Z  I heard: Nudge the network scan to continue.\n"
                "03:15:22.347Z  my tool: mcp__sessions__send_message {\"session\": \"a3\", \"text\": \"Keep going\"}\n"
                "03:15:40.061Z  I said: Got it, I nudged the network scan to pick back up.\n"
                "03:15:46.133Z  update from the computer: 1 entries, 4 of my sentences beside them\n"
                "03:15:46.133Z  update entry: [03:15:45Z] a3: the user asked «Keep going»\n"
                "03:17:33.061Z  update from the computer: 1 entries, 4 of my sentences beside them\n"
                "03:17:33.061Z  update entry: [03:17:31Z] a3: failed: read_file (/tmp/x.log)\n"
                "03:22:03.533Z  call: ended (the caller ended it)\n"
            )
            hangup = X.ts("2026-12-31T03:22:03.533Z")
            os.utime(rec, (hangup, hangup))
            since = T.last_call_end(calls, "c002", 24 * H, now=X.ts("2026-12-31T03:35:37Z"))
            # Must be anchored near the 03:15Z last spoken turn (<= 03:15:40Z), never the 03:22:03Z hangup!
            self.assertGreaterEqual(since, base)
            self.assertLessEqual(since, X.ts("2026-12-31T03:15:41Z"))
            # A result finishing at 03:21:52Z is well after `since` (not dropped).
            self.assertLess(since, X.ts("2026-12-31T03:21:52Z"))

    def test_unspoken_update_after_last_said_pulls_cutoff_back_to_cover_result(self):
        """When a2 finished at 19:33:51Z, update was delivered at 19:34:32.050Z right after an unrelated `I said:`
        at 19:34:32.020Z, and the caller hung up before any reply sounded."""
        with tempfile.TemporaryDirectory() as d:
            calls = pathlib.Path(d)
            rec = calls / "call-20261230T192911Z-c003.txt"
            rec.write_text(
                "19:29:11.977Z  call: started (call c003)\n"
                "19:29:12.738Z  pick-up: begun\n"
                "19:29:24.400Z  I said: Hey, checking the test fix.\n"
                "19:31:45.728Z  update from the computer: 1 entries, 4 of my sentences beside them\n"
                "19:31:45.728Z  update entry: [19:30:44Z] a2: wrote «Running tests.»\n"
                "19:32:14.442Z  I said: For fine-tuning you want an RTX GPU.\n"
                "19:34:15.674Z  my tool: mcp__sessions__start_session {\"folder\": \"/tmp\", \"prompt\": \"scan\"}\n"
                "19:34:32.020Z  I said: Started a fresh window to scan lab-host.\n"
                "19:34:32.050Z  update from the computer: 1 entries, 4 of my sentences beside them\n"
                "19:34:32.050Z  update entry: [19:33:54Z] a2 finished its turn in its window: All tests passed.\n"
                "19:34:32.856Z  I did not say: (a reply was still being written when the call ended)\n"
                "19:34:33.895Z  call: ended (the caller ended it)\n"
            )
            hangup = X.ts("2026-12-30T19:34:33.895Z")
            os.utime(rec, (hangup, hangup))
            since = T.last_call_end(calls, "nextcall", 24 * H, now=X.ts("2026-12-30T19:45:00Z"))
            # Earlier update (19:30:44Z, before 19:31:45Z update + later `I said:`) must NOT repeat.
            self.assertGreater(since, X.ts("2026-12-30T19:30:44Z"))
            # Unspoken update (a2 finished at 19:33:51Z, queued at 19:33:54Z) MUST be included.
            self.assertLessEqual(since, X.ts("2026-12-30T19:33:51Z"))

    def test_pickup_only_call_does_not_drop_work_finishing_during_greeting(self):
        """If a session finishes while the pick-up greeting is still playing, and the caller hangs up right after
        the greeting, the next call must include it while not repeating work already in that greeting's seed."""
        with tempfile.TemporaryDirectory() as d:
            calls = pathlib.Path(d)
            rec = calls / "call-20261231T031344Z-c1.txt"
            rec.write_text(
                "03:13:44.500Z  call: started (call c1)\n"
                "03:13:45.000Z  pick-up: begun\n"
                "03:13:57.000Z  I said: Morning, a1 finished earlier.\n"
                "03:14:22.000Z  I said: Want to hear more?\n"
                "03:14:24.000Z  call: ended (the caller ended it)\n"
            )
            hangup = X.ts("2026-12-31T03:14:24.000Z")
            os.utime(rec, (hangup, hangup))
            since = T.last_call_end(calls, "c2", 24 * H, now=X.ts("2026-12-31T03:20:00Z"))
            # Work already finished before 03:13:45Z (seed) is NOT repeated.
            self.assertGreater(since, X.ts("2026-12-31T03:10:00Z"))
            # Work finishing at 03:14:00Z during greeting playback IS included.
            self.assertLessEqual(since, X.ts("2026-12-31T03:14:00Z"))

    def test_didnt_catch_and_recovered_crash_and_midnight_rollover(self):
        """1. Mechanical `I didn't catch that.` is not substantive speech (doesn't advance cutoff or make a dropped
              call count as heard).
           2. A crashed call whose `call: ended (the line restarted mid-call)` was appended hours later still uses
              the original last-heard timestamp, not the restart mtime.
           3. A call crossing UTC midnight computes the exact next-day timestamp."""
        with tempfile.TemporaryDirectory() as d:
            calls = pathlib.Path(d)
            # Call 1: real heard call crossing UTC midnight
            c1 = calls / "call-20261230T235500Z-c1.txt"
            c1.write_text(
                "23:55:00.100Z  call: started (call c1)\n"
                "23:55:01.000Z  pick-up: begun\n"
                "23:55:10.000Z  I said: Evening!\n"
                "00:02:00.000Z  I heard: Status?\n"
                "00:02:05.000Z  I said: Everything is green.\n"
                "00:07:50.000Z  I heard: (sound, no words made out)\n"
                "00:07:52.000Z  I said: I didn't catch that.\n"
                "05:10:00.000Z  call: ended (the line restarted mid-call)\n"
            )
            recovered_at = X.ts("2026-12-31T05:10:00Z")
            os.utime(c1, (recovered_at, recovered_at))
            # Call 2: dropped call that ONLY said "I didn't catch that."
            c2 = calls / "call-20261231T051500Z-c2.txt"
            c2.write_text(
                "05:15:00.000Z  call: started (call c2)\n"
                "05:15:01.000Z  pick-up: begun\n"
                "05:15:08.000Z  I heard: (sound, no words made out)\n"
                "05:15:09.000Z  I said: I didn't catch that.\n"
                "05:15:12.000Z  call: ended (the caller ended it)\n"
            )
            c2_end = X.ts("2026-12-31T05:15:12Z")
            os.utime(c2, (c2_end, c2_end))

            self.assertFalse(T.was_heard(c2))
            self.assertTrue(T.was_heard(c1))
            since = T.last_call_end(calls, "c3", 24 * H, now=X.ts("2026-12-31T05:20:00Z"))
            # Anchored to 00:02:00Z on Dec 31 (NOT 00:07:52Z, NOT 05:10:00Z, NOT 05:15:12Z).
            self.assertAlmostEqual(since, X.ts("2026-12-31T00:02:00Z"), delta=1.0)

    def test_unpolled_watch_gap_caught_via_last_watch_at(self):
        """If a background session finishes after the previous call's last `watch()` sweep and the caller hangs up
        after a quick unrelated reply (no session read tools) before the next watch tick, `last_watch_at` prevents
        dropping that unseen result."""
        with tempfile.TemporaryDirectory() as d:
            calls = pathlib.Path(d)
            rec = calls / "call-20261231T030000Z-c1.txt"
            rec.write_text(
                "03:00:00.000Z  call: started (call c1)\n"
                "03:00:01.000Z  pick-up: begun\n"
                "03:00:05.000Z  I said: Morning, nothing new.\n"
                "03:00:28.000Z  I heard: Remind me to buy milk.\n"
                "03:00:32.000Z  I said: Got it, buy milk.\n"
                "03:00:34.000Z  call: ended (the caller ended it)\n"
            )
            os.utime(rec, (X.ts("2026-12-31T03:00:34Z"), X.ts("2026-12-31T03:00:34Z")))
            last_watch = X.ts("2026-12-31T03:00:20Z")
            since = T.last_call_end(calls, "c2", 24 * H, now=X.ts("2026-12-31T03:05:00Z"),
                                    last_watch_at=last_watch, watch_window_s=60.0)
            self.assertEqual(since, last_watch)
            self.assertLess(since, X.ts("2026-12-31T03:00:25Z"))

            # If the talker DID call read_session after last_watch_at, do NOT pull back before that read.
            rec2 = calls / "call-20261231T030600Z-c2.txt"
            rec2.write_text(
                "03:06:00.000Z  call: started (call c2)\n"
                "03:06:01.000Z  pick-up: begun\n"
                "03:06:28.000Z  my tool: mcp__sessions__read_session {\"session\": \"a3\"}\n"
                "03:06:32.000Z  I said: The scan finished.\n"
                "03:06:34.000Z  call: ended (the caller ended it)\n"
            )
            os.utime(rec2, (X.ts("2026-12-31T03:06:34Z"), X.ts("2026-12-31T03:06:34Z")))
            lw2 = X.ts("2026-12-31T03:06:20Z")
            since2 = T.last_call_end(calls, "c3", 24 * H, now=X.ts("2026-12-31T03:10:00Z"),
                                     last_watch_at=lw2, watch_window_s=60.0)
            self.assertAlmostEqual(since2, X.ts("2026-12-31T03:06:28Z"), delta=1.0)


class AgyCompletionTimestamp(unittest.TestCase):
    """Antigravity stamps PLANNER_RESPONSE `created_at` when generation STARTS, not when the reply finishes writing
    to disk. A 30-60 s final response written AFTER a call ends must not be stamped before the call's cutoff."""

    def test_final_planner_response_uses_file_mtime_when_generation_crossed_cutoff(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "transcript_full.jsonl"
            t_user = X.ts("2026-12-31T03:15:45Z")
            t_gen_start = X.ts("2026-12-31T03:21:52Z")
            t_call_said = X.ts("2026-12-31T03:22:01Z")
            t_flushed = X.ts("2026-12-31T03:22:26Z")
            rows = [
                {"step_index": 73, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                 "created_at": X.iso(t_user), "content": "<USER_REQUEST>\nKeep going.\n</USER_REQUEST>"},
                {"step_index": 76, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                 "created_at": X.iso(t_gen_start), "output_tokens": 5546,
                 "content": "Key Findings: found gpu-node-a (24 GB VRAM) and gpu-node-b (122 GiB unified)."},
            ]
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            os.utime(p, (t_flushed, t_flushed))

            # 1. Cold read via events() and Follower.__init__(): final said/end stamped at flush time (03:22:26Z)
            evs = X.events("agy", p, t_call_said)
            self.assertEqual([e["k"] for e in evs], ["said", "end"])
            self.assertEqual(evs[-1]["at"], t_flushed)
            self.assertEqual(evs[-2]["at"], t_flushed)

            # 2. Live Follower.poll() when the final PLANNER_RESPONSE arrives after hang-up
            p2 = pathlib.Path(d) / "live.jsonl"
            p2.write_text(json.dumps(rows[0]) + "\n")
            os.utime(p2, (t_user, t_user))
            f = X.Follower("agy", p2, t_user - 60)
            with p2.open("a") as fh:
                fh.write(json.dumps(rows[1]) + "\n")
            os.utime(p2, (t_flushed, t_flushed))
            new = f.poll()
            self.assertEqual([e["k"] for e in new], ["said", "end"])
            self.assertEqual(new[-1]["at"], t_flushed)
            ts_ = X.turns(f.events)
            self.assertTrue(ts_[-1]["ended"])
            self.assertGreater(ts_[-1]["last"], t_call_said)

    def test_trailing_system_message_or_stale_mtime_does_not_falsely_bump_old_reply(self):
        with tempfile.TemporaryDirectory() as d:
            t_user = X.ts("2026-12-31T03:10:00Z")
            t_done = X.ts("2026-12-31T03:11:00Z")
            # Case A: trailing SYSTEM_MESSAGE written 5 min later must NOT bump the old PLANNER_RESPONSE
            p_sys = pathlib.Path(d) / "sys.jsonl"
            rows_sys = [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                 "created_at": X.iso(t_user), "content": "<USER_REQUEST>\nDo it.\n</USER_REQUEST>"},
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                 "created_at": X.iso(t_done), "content": "All done."},
                {"step_index": 2, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE",
                 "created_at": X.iso(t_done + 300), "content": "[Notice] server restarted"},
            ]
            p_sys.write_text("\n".join(json.dumps(r) for r in rows_sys) + "\n")
            os.utime(p_sys, (t_done + 300, t_done + 300))
            evs_sys = X.events("agy", p_sys, t_user - 60)
            self.assertEqual(evs_sys[-1]["at"], t_done)

            # Case B: old transcript touched hours later (> AGY_GEN_MAX_S) must NOT bump end timestamp
            p_old = pathlib.Path(d) / "old.jsonl"
            p_old.write_text("\n".join(json.dumps(r) for r in rows_sys[:2]) + "\n")
            os.utime(p_old, (t_done + 7200, t_done + 7200))
            evs_old = X.events("agy", p_old, t_user - 60)
            self.assertEqual(evs_old[-1]["at"], t_done)


class UndeliveredUpdatesAtCallEnd(unittest.TestCase):
    def test_call_end_records_undelivered_updates_so_next_pickup_keeps_them(self):
        from unittest import mock
        from voice_line import call_record, line as LN
        with tempfile.TemporaryDirectory() as d:
            calls = pathlib.Path(d)
            rec = call_record.CallRecord(calls / "call-20261231T031500Z-c1.txt")
            # Build a minimal Line-like instance exercising _call_end's undelivered-update flush
            rec.path.write_text(
                "03:15:00.000Z  call: started (call c1)\n"
                "03:15:01.000Z  pick-up: begun\n"
                "03:15:30.000Z  I heard: Quick question.\n"
                "03:15:40.000Z  I said: Sure, answered.\n"
            )
            rec.lines = 4
            now_t = X.ts("2026-12-31T03:15:42Z")

            class _Stub:
                pass

            ln = _Stub()
            ln.media_wait = None
            ln.call_rec = rec
            ln.call_id = "c1"
            ln.fork = None
            ln.waiting_uids = []
            ln.caller_waiting = []
            ln.updates = ["[03:15:25Z] a3 finished its turn WITH A RESULT: «Found NodeA and NodeB.» (tell the caller now, first)"]
            ln.clock = lambda: now_t
            ln.log = lambda *a: None
            ln._drain_unsaid = lambda: None
            ln._raise_flag = lambda: None
            ln._take_inbox = lambda: None
            ln.feed = lambda *a: None
            ln._copy_level = lambda: None
            ln.telemetry = type("T", (), {"call_end": lambda self, t: None})()
            ln._end_marker = lambda r, c, w: r.add("call", f"ended ({w})")

            with mock.patch.object(call_record.time, "time", return_value=now_t):
                LN.Line._call_end(ln, "the caller ended it")
            text = rec.path.read_text()
            self.assertIn("update not delivered: [03:15:25Z] a3 finished its turn WITH A RESULT:", text)
            os.utime(rec.path, (now_t, now_t))
            since = T.last_call_end(calls, "c2", 24 * H, now=X.ts("2026-12-31T03:25:00Z"))
            self.assertLessEqual(since, X.ts("2026-12-31T03:15:25Z"))

    def test_end_to_end_pickup_includes_unheard_agy_result_and_skips_already_heard_work(self):
        """Full Digester.render() end-to-end check for the exact live incident:
        - Earlier session a1 finished at 03:10Z (already in Call 1's 03:13Z pickup and heard) -> MUST NOT repeat.
        - Worker a3 was nudged at 03:15:22Z, Call 1 last spoke at 03:15:40Z, hung up at 03:22:03Z.
        - a3 started generating its final report at created_at=03:21:52Z and flushed to disk at 03:22:26Z.
        - Call 2 at 03:35:37Z MUST report a3 under `Finished since then:` WITH A RESULT and omit a1."""
        import sys
        import time as _time
        here = pathlib.Path(__file__).resolve().parent
        if str(here) not in sys.path:
            sys.path.insert(0, str(here))
        from orchestra_util import fake_bin
        from voice_line.orchestra import clis as C
        from voice_line.orchestra import orchestrator as O
        from voice_line.orchestra import stores as S

        t_a1_done = X.ts("2026-12-31T03:10:00Z")
        t_a3_nudge = X.ts("2026-12-31T03:15:45Z")
        t_a3_gen = X.ts("2026-12-31T03:21:52Z")
        t_a3_flush = X.ts("2026-12-31T03:22:26Z")
        t_hangup = X.ts("2026-12-31T03:22:03.533Z")
        t_pickup2 = X.ts("2026-12-31T03:35:37Z")

        sid_old = "11111111-1111-1111-1111-111111111111"
        sid_scan = "22222222-2222-2222-2222-222222222222"

        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            home = root / "agy_home"
            calls = root / "calls"
            calls.mkdir()
            bins = fake_bin(root / "bin")

            def write_steps(sid, rows, mtime):
                p = home / "brain" / sid / ".system_generated" / "logs" / "transcript_full.jsonl"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
                os.utime(p, (mtime, mtime))

            write_steps(sid_old, [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                 "created_at": X.iso(t_a1_done - 60), "content": "<USER_REQUEST>\nFix tests.\n</USER_REQUEST>"},
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                 "created_at": X.iso(t_a1_done), "content": "Fixed all unit tests and restarted the service."},
            ], t_a1_done)
            write_steps(sid_scan, [
                {"step_index": 73, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                 "created_at": X.iso(t_a3_nudge), "content": "<USER_REQUEST>\nKeep going on lab-host.\n</USER_REQUEST>"},
                {"step_index": 76, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                 "created_at": X.iso(t_a3_gen), "output_tokens": 5546,
                 "content": "Key Findings: found gpu-node-a (24 GB VRAM + 192 GB RAM) and gpu-node-b (122 GiB unified RAM/VRAM, 60 GiB free) reachable from lab-host."},
            ], t_a3_flush)

            # Call 1 record
            c1 = calls / "call-20261231T031344Z-c001.txt"
            c1.write_text(
                "03:13:44.539Z  call: started (call c001)\n"
                "03:13:45.130Z  pick-up: begun\n"
                "03:14:08.164Z  I said: Wrapped up the test fixes with everything passing.\n"
                "03:15:16.486Z  I heard: Nudge the LabHost scan.\n"
                "03:15:22.347Z  my tool: mcp__sessions__send_message {\"session\": \"a2\", \"text\": \"Keep going\"}\n"
                "03:15:40.061Z  I said: Got it, I nudged the network scan.\n"
                "03:22:03.533Z  call: ended (the caller ended it)\n"
            )
            os.utime(c1, (t_hangup, t_hangup))

            mod_old = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(t_a1_done))
            mod_scan = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(t_a3_flush))
            listing = (
                "ID  SIZE  MODIFIED  STATUS  TITLE\n"
                f"{sid_scan}  1.0 MB  {mod_scan}  idle  LabHost SSH Network and GPU Scan\n"
                f"{sid_old}  1.0 MB  {mod_old}  idle  Unit Test Fixes\n"
            )
            st = S.AgyStore(binary="agy", run_text=lambda argv: listing, home=home)
            orch = O.Orchestrator(
                root / "state", clis=("agy",), stores={"agy": st},
                adapters={"agy": C.adapter("agy", bins["agy"])},
                clock=lambda: t_pickup2,
            )
            try:
                dig = DG.Digester(orch, hours=24)
                dig.refresh(now=t_pickup2)
                since = T.last_call_end(calls, "c002", 24 * H, now=t_pickup2)
                rendered = dig.render(since, 4000, now=t_pickup2)
                head = rendered.split("## Active and recent sessions", 1)[0]
                self.assertIn("Finished since then:", head)
                self.assertIn("LabHost SSH Network and GPU Scan", head)
                self.assertIn("WITH A RESULT", head)
                self.assertIn("gpu-node-a", head)
                self.assertNotIn("Unit Test Fixes", head)
            finally:
                orch.close()


if __name__ == "__main__":
    unittest.main()
