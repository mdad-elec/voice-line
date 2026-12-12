"""Regression & feature tests for 2026-12-13 voice-line polish pass:
1. Pick-up seed latency: writers fetched once per CLI (parallel), never re-fetched per idle session.
2. Multi-tool silence breaker: ForkTalker emits brief spoken milestones during long silent tool chains.
3. Persistent dismissed & heard stale stalls (dismiss_stall tool + auto-ack across calls + auto-rearm on new work).
4. Freshness check: no false warnings on PRs/commits merged before the answering session started or before git sync.
"""
import io
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from test_orchestra_digest import H, NOW, caller, end, result, say, tool  # noqa: E402
from test_orchestra_stores import write_jsonl  # noqa: E402
from voice_line.orchestra import cards as CD  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import freshness as F  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import talker as TK  # noqa: E402
from voice_line.providers import claude as PC  # noqa: E402


class PolishPass20261213(unittest.TestCase):
    def test_seed_fetches_writers_once_per_cli_not_per_idle_session(self):
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d) / "home"
            for i in range(6):
                sid = f"11111111-aaaa-2222-3333-44444444440{i}"
                p = home / ".claude/projects/-w-app" / f"{sid}.jsonl"
                write_jsonl(p, [caller(NOW - 600 + i, f"task {i}"), say(NOW - 590 + i, f"done {i}"), end(NOW - 589 + i)])
                os.utime(p, (NOW - 589 + i, NOW - 589 + i))
            store = S.ClaudeStore(home)
            calls = []
            orig_writers = store.writers
            def counting_writers(own=()):
                calls.append(1)
                return {}
            store.writers = counting_writers
            o = O.Orchestrator(pathlib.Path(d) / "state", clis=("claude",), stores={"claude": store}, clock=lambda: NOW)
            dg = DG.Digester(o, hours=24)
            o.digester = dg
            cd = CD.Cards(dg, o)
            o.refresh()
            dg.refresh()
            calls.clear()
            text = TK.seed(o, since=NOW - 3600, digester=dg, digest_tokens=8000, cards=cd)
            self.assertIn("task 5", text)
            # Must fetch writers ONCE for the entire seed pass (start_call + digest + news + 6 cards), not 18+ times!
            self.assertEqual(len(calls), 1, f"expected 1 writers() call, got {len(calls)}")
            o.close()

    def test_tool_progress_for_and_fork_talker_breaks_long_tool_silence(self):
        self.assertEqual(PC.progress_for("Bash", {"description": "Check key files on server"}),
                         "Still working: Check key files on server.")
        self.assertEqual(PC.progress_for("Bash", {"command": "ssh pm-ams 'ls /root'"}),
                         "Still checking on the remote server.")
        self.assertEqual(PC.progress_for("mcp__sessions__search_sessions", {"query": "wallet"}),
                         "Still searching earlier sessions.")
        said = []
        ft = PC.ForkTalker(["true"], on_sentence=said.append, on_turn_end=lambda *a: None)
        ft.started_at = time.monotonic()
        ft.progress_s = 0.05
        ft.in_turn = True
        ft._last_spoke_at = time.monotonic() - 0.1  # simulate elapsed silence
        ev1 = json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"description": "Find wallet address"}}
        ]}})
        ev2 = json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"description": "Find wallet address"}}
        ]}})
        class FakeProc:
            def __init__(self, lines):
                self.stdout = io.StringIO("\n".join(lines) + "\n")
                self.stdin = io.StringIO()
            def poll(self): return None
        ft.p = FakeProc([ev1, ev2])
        ft._events()
        self.assertEqual(said, ["Still working: Find wallet address."])
        # After another silence window with the same description, falls back to varied phrase instead of repeating verbatim
        ft._last_spoke_at = time.monotonic() - 0.1
        ft.p = FakeProc([ev2])
        ft._events()
        self.assertEqual(said[-1], "Still working on it.")

    def test_dismiss_stall_persists_across_restarts_and_rearms_on_new_work_plus_auto_ack(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            home, state, calls_dir = root / "home", root / "state", root / "calls"
            calls_dir.mkdir(parents=True)
            sid = "22222222-bbbb-3333-4444-555555555555"
            rec = home / ".claude/projects/-w-app" / f"{sid}.jsonl"
            write_jsonl(rec, [caller(NOW - 3 * H, "catch up report"),
                              tool(NOW - 3 * H + 10, "t1", "Read", {"file_path": "/w/a.md"}),
                              result(NOW - 3 * H + 11, "t1", "contents")])
            os.utime(rec, (NOW - 3 * H + 11, NOW - 3 * H + 11))
            o1 = O.Orchestrator(state, clis=("claude",), stores={"claude": S.ClaudeStore(home)}, clock=lambda: NOW)
            d1 = DG.Digester(o1, hours=24)
            o1.digester = d1
            c1 = CD.Cards(d1, o1)
            d1.refresh()
            # Initially the stall appears in news() and card()
            head = "\n".join(d1.news(d1.keys(), NOW - 300, NOW, writers={"claude": {}}))
            self.assertIn("Stopped unfinished:", head)
            self.assertIn("UNFINISHED:", c1.card(("claude", sid), NOW, writers={"claude": {}}))
            # Dismiss via tool -> hidden immediately AND persisted across restart
            h = o1.handle("claude", sid)
            res = o1.call("dismiss_stall", {"session": h})
            self.assertIn("dismissed", res)
            self.assertNotIn("Stopped unfinished:", "\n".join(d1.news(d1.keys(), NOW - 300, NOW, writers={"claude": {}})))
            self.assertNotIn("UNFINISHED:", c1.card(("claude", sid), NOW, writers={"claude": {}}))
            o1.close()

            # Fresh Orchestrator after restart still remembers the dismissal
            o2 = O.Orchestrator(state, clis=("claude",), stores={"claude": S.ClaudeStore(home)}, clock=lambda: NOW)
            d2 = DG.Digester(o2, hours=24)
            o2.digester = d2
            d2.refresh()
            self.assertNotIn("Stopped unfinished:", "\n".join(d2.news(d2.keys(), NOW - 300, NOW, writers={"claude": {}})))
            # Append a brand-new unfinished turn later -> stall automatically re-arms!
            with rec.open("a") as fh:
                fh.write(json.dumps(caller(NOW - 40 * 60, "try again")) + "\n")
                fh.write(json.dumps(tool(NOW - 39 * 60, "t2", "Read", {"file_path": "/w/b.md"})) + "\n")
                fh.write(json.dumps(result(NOW - 39 * 60 + 1, "t2", "contents2")) + "\n")
            os.utime(rec, (NOW - 39 * 60 + 1, NOW - 39 * 60 + 1))
            d2.refresh()
            self.assertIn("Stopped unfinished:", "\n".join(d2.news(d2.keys(), NOW - 300, NOW, writers={"claude": {}})))

            # Auto-ack across heard calls: record call A's shown stalls, write a call log where talker spoke about them
            TK._record_news_stalls(o2, "callA", d2.news_stalls)
            # Case 1: callA hung up before speaking about unfinished work -> NOT auto-dismissed
            (calls_dir / "call-20261212T193000Z-callA.txt").write_text("19:30:01Z  I said: Hi mdad.\n")
            TK._ack_heard_stalls(o2, calls_dir, "callB")
            self.assertIn("Stopped unfinished:", "\n".join(d2.news(d2.keys(), NOW - 300, NOW, writers={"claude": {}})))
            # Case 2: callA DID speak about unfinished work -> auto-dismissed on callB
            (calls_dir / "call-20261212T193000Z-callA.txt").write_text(
                "19:30:01Z  I said: Hi mdad.\n19:30:05Z  I said: One piece of work stopped unfinished.\n"
            )
            TK._ack_heard_stalls(o2, calls_dir, "callB")
            self.assertNotIn("Stopped unfinished:", "\n".join(d2.news(d2.keys(), NOW - 300, NOW, writers={"claude": {}})))
            o2.close()

    def test_freshness_does_not_flag_prs_merged_before_session_started_or_before_git_sync(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            home = root / "home"
            s_old = "33333333-aaaa-1111-2222-333333333333"
            s_new = "44444444-aaaa-1111-2222-333333333333"
            s_synced = "55555555-aaaa-1111-2222-333333333333"
            # c3 merged PR #46 on voice-line 7 hours ago
            r_old = [
                caller(NOW - 7 * H, "merge PR 46 for voice-line cards"),
                tool(NOW - 7 * H + 30, "p1", "Bash", {"command": "gh pr merge 46 --squash && git checkout origin/main"}),
                result(NOW - 7 * H + 31, "p1", "Merged #46"),
                say(NOW - 7 * H + 40, "PR 46 for voice-line cards is merged and installed."),
                end(NOW - 7 * H + 41),
            ]
            # a1 started 2 hours ago (5h AFTER PR #46 merged) and committed new voice-line fixes
            r_new = [
                caller(NOW - 2 * H, "fix voice-line regressions"),
                tool(NOW - 2 * H + 60, "e1", "Bash", {"command": "git commit -m 'Fix voice-line cards and modals'"}),
                result(NOW - 2 * H + 61, "e1", "ok"),
                say(NOW - 60, "Committed and installed the voice-line cards and modals fix."),
                end(NOW - 59),
            ]
            # long-lived session started 10h ago, ran git fetch 3h ago (AFTER PR #46), then answered
            r_sync = [
                caller(NOW - 10 * H, "work on voice-line"),
                say(NOW - 10 * H + 10, "ok"), end(NOW - 10 * H + 11),
                caller(NOW - 3 * H, "sync and check voice-line cards"),
                tool(NOW - 3 * H + 10, "g1", "Bash", {"command": "git fetch origin && git log -n 3"}),
                result(NOW - 3 * H + 11, "g1", "ok"),
                say(NOW - 30, "Voice-line cards are synced and clean."),
                end(NOW - 29),
            ]
            for sid, rows in ((s_old, r_old), (s_new, r_new), (s_synced, r_sync)):
                p = home / ".claude/projects/-w-vl" / f"{sid}.jsonl"
                write_jsonl(p, rows)
                os.utime(p, (NOW - 20, NOW - 20))
            o = O.Orchestrator(root / "state", clis=("claude",), stores={"claude": S.ClaudeStore(home)}, clock=lambda: NOW)
            dg = DG.Digester(o, hours=24)
            o.digester = dg
            dg.refresh()
            # Neither the newer session (started after PR #46) nor the git-synced session gets a false warning on 7h-old PR #46
            self.assertIsNone(F.note(o, dg, ("claude", s_new),
                                     "Committed and installed the voice-line cards and modals fix.", NOW - 60, set()))
            # s_synced ran git fetch at -3h: must NOT flag 7h-old PR #46, while STILL catching s_new's post-sync -2h commit!
            note_sync = F.note(o, dg, ("claude", s_synced),
                               "Voice-line cards are synced and clean.", NOW - 30, set())
            self.assertIsNotNone(note_sync)
            self.assertNotIn("pr merge 46", note_sync.lower())
            self.assertIn("fix voice-line cards and modals", note_sync.lower())
            o.close()

    def test_compaction_handoff_not_unfinished_and_superseded_stall_suppressed_from_news(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            home = root / "home"
            s_compact = "66666666-aaaa-1111-2222-666666666666"
            s_stalled = "77777777-aaaa-1111-2222-777777777777"
            s_deployed = "88888888-aaaa-1111-2222-888888888888"
            # 1. Finished formatter session followed by Claude's synthetic /compact continuation row
            write_jsonl(home / ".claude/projects/-w-sau" / f"{s_compact}.jsonl", [
                caller(NOW - 3 * H, "build sout al umma formatter v2"),
                say(NOW - 3 * H + 30, "Formatter v2 built and tested."), end(NOW - 3 * H + 31),
                caller(NOW - 2 * H, "This session is being continued from a previous conversation that ran out of context. Summary follows."),
            ])
            os.utime(home / ".claude/projects/-w-sau" / f"{s_compact}.jsonl", (NOW - 2 * H, NOW - 2 * H))
            # 2. Old abandoned Sout Al Umma formatter session genuinely stopped mid-turn 4h ago
            write_jsonl(home / ".claude/projects/-w-sau" / f"{s_stalled}.jsonl", [
                caller(NOW - 4 * H, "deploy sout al umma article formatter v2"),
                tool(NOW - 4 * H + 10, "t1", "Read", {"file_path": "/w/sau/formatter_v2.php"}),
                result(NOW - 4 * H + 11, "t1", "ok"),
            ])
            os.utime(home / ".claude/projects/-w-sau" / f"{s_stalled}.jsonl", (NOW - 4 * H + 11, NOW - 4 * H + 11))
            # 3. Newer session deployed Sout Al Umma formatter v2 1h ago
            write_jsonl(home / ".claude/projects/-w-sau" / f"{s_deployed}.jsonl", [
                caller(NOW - H, "deploy sout al umma article formatter v2 to prod"),
                tool(NOW - H + 10, "d1", "Bash", {"command": "git commit -m 'Deploy sout al umma article formatter v2' && ./deploy.sh"}),
                result(NOW - H + 11, "d1", "Deployed formatter v2"),
                say(NOW - H + 20, "Sout Al Umma article formatter v2 is deployed on prod."),
                end(NOW - H + 21),
            ])
            os.utime(home / ".claude/projects/-w-sau" / f"{s_deployed}.jsonl", (NOW - H + 21, NOW - H + 21))
            o = O.Orchestrator(root / "state", clis=("claude",), stores={"claude": S.ClaudeStore(home)}, clock=lambda: NOW)
            dg = DG.Digester(o, hours=24)
            o.digester = dg
            cd = CD.Cards(dg, o)
            dg.refresh()
            # Compaction-only trailing user row must NOT produce an unfinished stall
            self.assertEqual(DG.unfinished(dg.events(("claude", s_compact)), NOW), [])
            # Full render() must not deadlock AND must NOT flag s_stalled under Stopped unfinished (superseded by s_deployed)
            rendered = dg.render(NOW - 1800, 8000, now=NOW, card_of=cd.card, writers={"claude": {}})
            self.assertNotIn("Stopped unfinished:", rendered)
            # The stalled session's own card annotates the superseding session
            card_txt = cd.card(("claude", s_stalled), NOW, writers={"claude": {}})
            self.assertIn("SUPERSEDED by", card_txt)
            o.close()

    def test_silent_internal_tools_do_not_blurt_let_me_check(self):
        said = []
        ft = PC.ForkTalker(["true"], on_sentence=said.append, on_turn_end=lambda *a: None)
        ft.started_at = time.monotonic()
        ft.in_turn = True
        ev_remember = json.dumps({"type": "stream_event", "event": {
            "type": "content_block_start", "content_block": {"type": "tool_use", "name": "mcp__sessions__remember"}
        }})
        ev_read = json.dumps({"type": "stream_event", "event": {
            "type": "content_block_start", "content_block": {"type": "tool_use", "name": "mcp__sessions__read_session"}
        }})
        class FakeProc:
            def __init__(self, lines):
                self.stdout = io.StringIO("\n".join(lines) + "\n")
                self.stdin = io.StringIO()
            def poll(self): return None
        ft.p = FakeProc([ev_remember])
        ft._events()
        self.assertEqual(said, [])
        self.assertFalse(ft.acked)
        # Slow read tool still gets its opener on caller turns
        ft.p = FakeProc([ev_read])
        ft._events()
        self.assertEqual(said, ["Let me check."])
        # Never blurt "Let me check." on pickup or background update turns
        for kind in ("pickup", "update"):
            said.clear()
            ft.acked = False
            ft.text_seen = False
            ft.turn_kind = kind
            ft.p = FakeProc([ev_read])
            ft._events()
            self.assertEqual(said, [], f"must not auto-ack on {kind} turn")
        # Multiline markdown bullets inside a sentence are stripped cleanly
        self.assertEqual(PC.clean_spoken("I did two things:\n- First item here."), "I did two things: First item here.")


class _StubFork:
    """Synchronous stand-in for ForkTalker to deterministically test Line coalescing and silent-nudge logic."""
    queues_mid_turn = True

    def __init__(self, on_sentence, on_end):
        self.on_sentence = on_sentence
        self.on_end = on_end
        self.alive = False
        self.in_turn = False
        self.sent = []
        self.interrupts = 0

    def start(self):
        self.alive = True

    def stop(self):
        self.alive = False
        self.in_turn = False

    def send(self, text):
        self.sent.append(text)
        self.in_turn = True

    def interrupt(self):
        self.interrupts += 1

    def finish(self, *sentences, subtype="success"):
        for s in sentences:
            self.on_sentence(s)
        self.in_turn = False
        self.on_end(subtype)


class _InstantMouth:
    def __init__(self, line, core_mod):
        self.line = line
        self.core_mod = core_mod
        self.said = []

    def say(self, e):
        self.said.append(e.text)
        self.line.feed(self.core_mod.PiecePlaying(e.pid))
        self.line.feed(self.core_mod.PiecePlayed(e.pid))

    def close(self, turn): pass
    def cut(self): pass
    def pause(self): pass
    def resume(self): pass
    def duck(self, on): pass


class LineArchitectureFixes(unittest.TestCase):
    def _make_line(self, tmpdir):
        from voice_line import core as C_mod
        from voice_line import line as L
        from voice_line import record as records
        self.C = C_mod
        self.L = L
        d = pathlib.Path(tmpdir)
        holder = []

        def make(call, sentence, end, log, tool, usage, tag):
            f = _StubFork(sentence, end)
            holder.append(f)
            return f

        door = TK.NoDoor()
        cfg = PC.TalkerConfig(
            command=None,
            make=make,
            calls_dir=d / "calls",
            turn_rule=TK.TURN_RULE,
            pickup=lambda call: f"(call note: pickup {call})",
            update_head=TK.UPDATE_HEAD,
            update_rule=TK.UPDATE_RULE,
        )
        now = [1000.0]
        line = L.Line(L.Transcript(d / "thread.jsonl"), door, records.Follower(door.record), clock=lambda: now[0], talker=cfg)
        mouth = _InstantMouth(line, C_mod)
        line.mouth = mouth
        line.boot()
        line.feed(C_mod.CallStart("c1"))
        fork = holder[-1]
        fork.finish("Hi there.")
        line.pump()
        return line, fork, mouth, now

    def test_multi_fragment_unanswered_coalescing_preserves_all_fragments(self):
        with tempfile.TemporaryDirectory() as td:
            line, fork, mouth, now = self._make_line(td)
            C_mod = self.C
            # Fragment 1 sent; before any reply sounds, fragments 2 and 3 arrive while turn is interrupting
            line.feed(C_mod.CallerTurnEnd("first thought about pacing", evidence={"lexical_uncertain": False}))
            line.feed(C_mod.CallerTurnEnd("second thought about pauses", evidence={"lexical_uncertain": False}))
            line.feed(C_mod.CallerTurnEnd("third thought about briefings", evidence={"lexical_uncertain": False}))
            self.assertEqual(len(line.caller_waiting), 2)
            # Turn 1 finishes interrupted -> queued fragments 2 & 3 flush together with fragment 1 in unanswered note
            fork.finish(subtype="interrupted")
            line.pump()
            sent_turn = fork.sent[-1]
            self.assertIn("before this I heard «first thought about pacing» and my answer to it never sounded", sent_turn)
            self.assertIn("second thought about pauses", sent_turn)
            self.assertIn("third thought about briefings", sent_turn)
            self.assertEqual(sent_turn.count(TK.TURN_RULE), 1)
            # Before THIS reply sounds either, fragment 4 arrives -> ALL THREE earlier fragments must remain preserved!
            line.feed(C_mod.CallerTurnEnd("fourth thought to finish it", evidence={"lexical_uncertain": False}))
            fork.finish(subtype="interrupted")
            line.pump()
            sent_turn2 = fork.sent[-1]
            self.assertIn("first thought about pacing", sent_turn2)
            self.assertIn("second thought about pauses", sent_turn2)
            self.assertIn("third thought about briefings", sent_turn2)
            self.assertIn("fourth thought to finish it", sent_turn2)
            self.assertIn("my answer to it never sounded; I answer all of it at once", sent_turn2)
            # Once a spoken reply sounds (after quiet floor passes), unanswered buffer clears on the next turn
            now[0] += 1.0
            fork.finish("Got all four points.")
            line.pump()
            self.assertIn("Got all four points.", mouth.said)
            now[0] += 1.0
            line.feed(C_mod.CallerTurnEnd("next topic now", evidence={"lexical_uncertain": False}))
            self.assertNotIn("my answer to it never sounded", fork.sent[-1])
            line.feed(C_mod.CallEnd("done"))

    def test_silent_direct_caller_turn_nudges_once_never_loops(self):
        with tempfile.TemporaryDirectory() as td:
            line, fork, mouth, now = self._make_line(td)
            C_mod = self.C
            # Plain caller turn gets an empty / [silent] completion -> runtime nudges once
            line.feed(C_mod.CallerTurnEnd("make the briefing punchier", evidence={"lexical_uncertain": False}))
            n_before = len(fork.sent)
            fork.finish(subtype="success")
            line.pump()
            self.assertEqual(len(fork.sent), n_before + 1)
            self.assertEqual(fork.sent[-1], self.L.SILENT_NUDGE)
            self.assertEqual(line.fork_kind, "silent_nudge")
            # Even if the nudge itself stays silent, it MUST NOT loop
            fork.finish(subtype="success")
            line.pump()
            self.assertEqual(len(fork.sent), n_before + 1)
            # Next plain caller turn that gets answered after one nudge speaks aloud cleanly
            now[0] += 1.0
            line.feed(C_mod.CallerTurnEnd("also check the logs", evidence={"lexical_uncertain": False}))
            n2 = len(fork.sent)
            fork.finish(subtype="success")
            line.pump()
            self.assertEqual(len(fork.sent), n2 + 1)
            now[0] += 1.0
            fork.finish("Checking the logs now.")
            line.pump()
            self.assertIn("Checking the logs now.", mouth.said)
            line.feed(C_mod.CallEnd("done"))

    def test_explicit_quiet_request_and_updates_stay_silent(self):
        with tempfile.TemporaryDirectory() as td:
            line, fork, mouth, now = self._make_line(td)
            C_mod = self.C
            for phrase in ("be quiet", "hold on", "stop", "stay silent please"):
                line.feed(C_mod.CallerTurnEnd(phrase, evidence={"lexical_uncertain": False}))
                n_before = len(fork.sent)
                fork.finish(subtype="success")
                line.pump()
                self.assertEqual(len(fork.sent), n_before, f"should not nudge on {phrase!r}")
            # Background update replying silent must NEVER nudge
            line._send_fork(TK.UPDATE_HEAD + "\n[10:00:00Z] step Read\n" + TK.UPDATE_RULE, "update")
            n_upd = len(fork.sent)
            fork.finish(subtype="success")
            line.pump()
            self.assertEqual(len(fork.sent), n_upd)
            # Channel separation: TURN_RULE does not invite [silent], UPDATE_RULE does
            self.assertNotIn("[silent]", TK.TURN_RULE)
            self.assertIn("[silent]", TK.UPDATE_RULE)
            line.feed(C_mod.CallEnd("done"))


if __name__ == "__main__":
    unittest.main()
