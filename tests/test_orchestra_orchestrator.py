"""The orchestrator's tools (orchestrator.py) over fake CLI processes and stores written here: start, send (idle; queue and
steer the CLI's own way: Claude Code's priority, codex queue, interrupt-and-resume where a CLI has no steer), slash commands
(run_command), a session open in a terminal, stop, settings, one writer per session, the index and its budget, list and
read. Run: python3 -m unittest discover -s tests -p 'test_orchestra_orchestrator.py'"""
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from orchestra_util import env_log, fake_bin, logged, wait  # noqa: E402
from test_orchestra_stores import CID, XID, claude_rows, codex_rows, write_jsonl  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import index as ix  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.home = self.dir / "home"
        write_jsonl(self.home / ".claude/projects/-w-app" / f"{CID}.jsonl", claude_rows())
        write_jsonl(self.home / f".codex/sessions/2026/12/01/rollout-2026-12-01T10-00-00-{XID}.jsonl", codex_rows())
        self.bins = fake_bin(self.dir / "bin")
        self.log = self.dir / "cli.log"
        env_log(self.log)
        self.updates, self.posts, self.prios = [], [], []
        self.orch = self.make()

    def make(self, state=None):
        stores = {"claude": S.ClaudeStore(self.home), "codex": S.CodexStore(self.home),
                  "opencode": S.OpenCodeStore(self.bins["opencode"], lambda argv, timeout=30: []),
                  "agy": S.AgyStore(self.bins["agy"], lambda argv, timeout=30: "", home=self.home)}
        adapters = {c: C.adapter(c, self.bins[c]) for c in C.CLIS}
        return O.Orchestrator(state or self.dir / "state", stores=stores, adapters=adapters,
                              on_update=self.updates.append, inbox_post=self._post,
                              typer=lambda pid: None, oc_find=lambda pid, sid: None)

    def _post(self, sid, text, priority=None):
        self.posts.append((sid, text))
        self.prios.append(priority)
        return True, ""

    def tearDown(self):
        self.orch.close()
        self.tmp.cleanup()

    def prompts(self):
        return [x["prompt"] for x in logged(self.log) if "prompt" in x]

    def updated(self, pattern, secs=15):
        return wait(lambda: any(re.search(pattern, u) for u in self.updates), secs)


class Tools(Base):
    def test_start_a_session_and_hear_its_answer(self):
        work = self.dir / "work"
        work.mkdir()
        ans = self.orch.call("start_session", {"cli": "codex", "folder": str(work), "prompt": "make a plan"})
        h = re.search(r"started: (x\d+)", ans).group(1)
        self.assertTrue(self.updated(rf"^{h} finished its turn, 1 tool calls\."))
        self.assertIn(f"{h} wrote: echo: make a plan", self.updates)
        self.assertFalse(self.orch.busy())

    def test_the_tool_calls_of_a_session_it_runs_go_to_the_page(self):
        seen = []
        self.orch.on_tool = lambda name, inp: seen.append(name)
        self.orch.call("start_session", {"cli": "claude", "folder": str(self.dir), "prompt": "hello"})
        self.assertTrue(wait(lambda: "Read" in seen))
        self.assertEqual(seen, ["mcp__sessions__where", "Read"])     # (where it runs, then its own tool call)

    def test_start_refuses_a_missing_folder_and_a_bad_setting(self):
        self.assertIn("no folder", self.orch.call("start_session", {"cli": "claude", "folder": "/nope/x", "prompt": "p"}))
        self.assertIn("takes effort", self.orch.call("start_session", {"cli": "codex", "folder": str(self.dir),
                                                                       "prompt": "p", "effort": "max"}))

    def test_a_message_sent_and_a_turn_finished_are_events_with_a_sound(self):
        events = []
        self.orch._on_event = events.append
        h = self.orch.handle("claude", CID)
        self.orch.call("send_message", {"session": h, "text": "carry on"})
        self.assertTrue(self.updated(rf"^{h} finished"))
        self.assertTrue(wait(lambda: "finished" in events))
        self.assertEqual(events[0], "sent")
        self.orch.call("send_message", {"session": "z99", "text": "nobody"})          # (refused: no sound)
        self.assertEqual(events.count("sent"), 1)

    def test_send_to_an_idle_session_resumes_it(self):
        h = self.orch.handle("claude", CID)
        self.assertIn("sent to", self.orch.call("send_message", {"session": h, "text": "carry on"}))
        self.assertTrue(self.updated(rf"^{h} finished"))
        run = [x for x in logged(self.log) if x.get("prompt") == "carry on"][0]
        self.assertEqual(run["argv"][run["argv"].index("--resume") + 1], CID)
        # (it runs on as it last ran, by its own record: a headless resume would otherwise take the CLI's defaults)
        self.assertEqual(run["argv"][run["argv"].index("--model") + 1], "claude-opus-5-5")
        self.assertEqual(run["argv"][run["argv"].index("--permission-mode") + 1], "acceptEdits")

    def test_a_new_sessions_settings_carry_to_its_next_turns(self):
        ans = self.orch.call("start_session", {"cli": "codex", "folder": str(self.dir), "prompt": "first",
                                               "model": "gpt-small", "permission": "workspace-write"})
        h = re.search(r"started: (x\d+)", ans).group(1)
        self.assertTrue(self.updated(rf"^{h} finished"))
        self.orch.call("send_message", {"session": h, "text": "second"})
        self.assertTrue(wait(lambda: "second" in self.prompts()))
        argv = [x for x in logged(self.log) if x.get("prompt") == "second"][0]["argv"]
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-small")
        self.assertIn('sandbox_mode="workspace-write"', argv)

    def steers(self):
        return [(x["steer"], x["priority"]) for x in logged(self.log) if "steer" in x]

    def test_queue_goes_into_a_running_claude_turn_at_its_next_step(self):
        h = self.orch.handle("claude", CID)
        self.orch.call("send_message", {"session": h, "text": "slow work"})
        self.assertTrue(wait(lambda: self.orch.busy()))
        time.sleep(0.5)
        ans = self.orch.call("send_message", {"session": h, "text": "use the other file"})
        self.assertEqual(ans, f"sent to {h}: it takes it at its next step.")
        self.assertTrue(self.updated(rf"^{h} wrote: slow done steered: use the other file"))
        self.assertTrue(self.updated(rf"^{h} finished"))
        self.assertEqual(self.prompts(), ["slow work"])         # (one process: nothing was resumed)
        self.assertEqual(self.steers(), [("use the other file", None)])     # (the CLI's own default: no priority)

    def test_a_message_for_a_run_whose_input_closed_waits_for_its_end_without_holding_the_caller(self):
        # (mdad 2026-12-11: sends to a lingering run blocked 60 s each, then failed "kept starting and ending")
        h = self.orch.handle("claude", CID)
        self.orch.call("send_message", {"session": h, "text": "slow work"})
        self.assertTrue(wait(lambda: self.orch.busy()))
        run = self.orch.runs[("claude", CID)]
        run.steer = lambda text, priority=None: False       # (its input has closed: the process is ending)
        t0 = time.monotonic()
        ans = self.orch.call("send_message", {"session": h, "text": "then the tests"})
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(ans, f"sent to {h}: it is finishing its turn and takes this as its next one.")
        self.assertTrue(wait(lambda: "then the tests" in self.prompts(), 15))
        self.assertEqual(self.prompts(), ["slow work", "then the tests"])

    def test_a_goal_for_a_cli_without_a_remote_goal_is_kept_by_me_and_sends_it_on(self):
        # (mdad 2026-12-11: no goal could be set on Antigravity / Codex sessions from the call)
        h = self.orch.handle("codex", XID)
        old = O.GOAL_MAX_TURNS
        O.GOAL_MAX_TURNS = 2
        try:
            ans = self.orch.call("run_command", {"session": h, "command": "goal", "args": "make the tests pass"})
            self.assertTrue(ans.startswith(f"{h} is on that goal now"), ans)
            self.assertTrue(self.updated(rf"^{h} took 2 turns on its goal"), self.updates)
        finally:
            O.GOAL_MAX_TURNS = old
        goal_turns = [x for x in self.prompts() if x.startswith("Keep going toward this goal: make the tests pass")]
        self.assertEqual(len(goal_turns), 2)
        self.assertNotIn(("codex", XID), self.orch.goals)

    def test_a_kept_goal_ends_when_the_session_leads_with_goal_done_and_off_clears_it(self):
        class Run:
            texts = ["Not yet, the GOAL DONE marker comes later."]
        key = ("codex", XID)
        self.orch.goals[key] = ["ship it", 1]
        sent = []
        self.orch._goal_turn = lambda cli, sid: sent.append(sid) or "sent"
        self.orch._goal_after(Run(), key, "x1", "finished")      # (a quote of the marker is not the end)
        self.assertEqual(sent, [XID])
        Run.texts = ["GOAL DONE: all 40 tests pass, checked twice."]
        self.orch._goal_after(Run(), key, "x1", "finished")
        self.assertNotIn(key, self.orch.goals)
        self.assertTrue(self.updated(r"^x1 says its goal is done: ship it"))
        self.orch.goals[key] = ["again", 0]
        self.assertIn("cleared", self.orch.call("run_command", {"session": self.orch.handle("codex", XID),
                                                                 "command": "goal", "args": "off"}))
        self.assertNotIn(key, self.orch.goals)

    def test_each_session_i_run_gets_one_window_that_follows_what_it_does(self):
        # (mdad 2026-12-11: the sessions run in the background with no window; open them where he can follow along)
        from voice_line.orchestra import follow as FW
        opened = []
        self.orch.follow = FW.Follow(self.dir / "follow", opener=lambda path, title: opened.append((path, title)))
        h = self.orch.handle("claude", CID)
        self.orch.call("send_message", {"session": h, "text": "first job"})
        self.assertTrue(self.updated(rf"^{h} finished"))
        self.orch.call("send_message", {"session": h, "text": "second job"})
        self.assertTrue(wait(lambda: "second job" in self.prompts()))
        self.assertTrue(wait(lambda: "turn finished" in (self.dir / "follow" / f"claude-{CID}.log").read_text().split("second job", 1)[-1]))
        log = (self.dir / "follow" / f"claude-{CID}.log").read_text()
        self.assertEqual(len(opened), 1)                        # (one window per session, however many turns)
        self.assertEqual(opened[0][0], self.dir / "follow" / f"claude-{CID}.log")
        self.assertTrue(opened[0][1].startswith(h))
        self.assertIn("▶ asked: first job", log)
        self.assertIn("▶ asked: second job", log)
        self.assertIn("echo: first job", log)                   # (what it wrote)
        self.assertIn("· ", log)                                # (its tool call)
        self.assertEqual(log.count("■ turn finished"), 2)

    def test_search_sessions_finds_a_message_a_session_sent_in_a_tool_call_newest_first(self):
        # (mdad 2026-12-12: the line could not read out the Telegram message a trading session had sent him)
        rows = [{"type": "user", "timestamp": "2026-12-11T20:00:00Z", "message": {"role": "user", "content": "push the runner"}},
                {"type": "assistant", "timestamp": "2026-12-11T20:01:00Z", "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "name": "Bash", "input": {"command": "openclaw message send --message 'Shadow GO for the minimal core'"}}]}},
                {"type": "api-request-blob", "timestamp": "2026-12-11T20:02:00Z", "content": "a raw copy: GO for the minimal core"}]
        write_jsonl(self.home / ".claude/projects/-w-bot" / "11111111-2222-3333-4444-555555555555.jsonl", rows)
        ans = self.orch.call("search_sessions", {"query": "minimal core", "since": "30d"})
        self.assertIn("1 match", ans)
        self.assertIn("Shadow GO for the minimal core", ans)
        self.assertIn("tool call Bash", ans)
        self.assertIn("nothing", self.orch.call("search_sessions", {"query": "zebra quokka"}))

    def test_show_session_opens_a_window_for_any_session_once_with_its_recent_exchanges(self):
        from voice_line.orchestra import follow as FW
        opened = []
        h = self.orch.handle("codex", XID)
        self.assertIn("off", self.orch.call("show_session", {"session": h}))      # (no windows when the setting is off)
        self.orch.follow = FW.Follow(self.dir / "follow", opener=lambda path, title: opened.append(title))
        self.assertIn("opened a window", self.orch.call("show_session", {"session": h}))
        self.assertIn("already has its window", self.orch.call("show_session", {"session": h}))
        self.assertEqual(len(opened), 1)
        self.assertIn("--- recent ---", (self.dir / "follow" / f"codex-{XID}.log").read_text())

    def test_a_window_that_cannot_open_never_stops_the_work(self):
        from voice_line.orchestra import follow as FW
        def boom(path, title):
            raise OSError("no terminal")
        self.orch.follow = FW.Follow(self.dir / "follow", opener=boom)
        h = self.orch.handle("claude", CID)
        self.assertIn("sent to", self.orch.call("send_message", {"session": h, "text": "carry on"}))
        self.assertTrue(self.updated(rf"^{h} finished"))

    def test_steer_cuts_a_running_claude_turn_short_with_its_own_priority_now(self):
        h = self.orch.handle("claude", CID)
        self.orch.call("send_message", {"session": h, "text": "slow work"})
        self.assertTrue(wait(lambda: self.orch.busy()))
        time.sleep(0.5)
        self.assertEqual(self.orch.call("send_message", {"session": h, "text": "stop, wrong file", "when": "steer"}),
                         f"steered {h}: it takes it now.")
        self.assertTrue(self.updated(rf"^{h} wrote: echo: stop, wrong file"))
        self.assertTrue(self.updated(rf"^{h} finished"))
        self.assertEqual(self.prompts(), ["slow work"])         # (the same process took it: no interrupt, no restart)
        self.assertEqual(self.steers(), [("stop, wrong file", "now")])
        self.assertFalse([x for x in logged(self.log) if "control" in x])

    def test_steer_on_a_running_codex_turn_interrupts_and_resumes_with_it(self):
        # (a `codex exec` turn takes no steer from outside: the documented fallback; "now" is the older name of steer)
        h = self.orch.handle("codex", XID)
        self.orch.call("send_message", {"session": h, "text": "slow job"})
        self.assertTrue(wait(lambda: len(self.prompts()) == 1))
        ans = self.orch.call("send_message", {"session": h, "text": "stop, wrong file", "when": "now"})
        self.assertIn(f"steered {h}", ans)
        self.assertTrue(self.updated(rf"^{h} stopped"))
        self.assertTrue(self.updated(rf"^{h} wrote: echo: stop, wrong file"))
        self.assertEqual(self.prompts(), ["slow job", "stop, wrong file"])

    def test_queue_on_a_running_codex_turn_goes_into_codex_queue_at_once(self):
        h = self.orch.handle("codex", XID)
        self.orch.call("send_message", {"session": h, "text": "slow job"})
        self.assertTrue(wait(lambda: len(self.prompts()) == 1))
        ans = self.orch.call("send_message", {"session": h, "text": "then the tests", "when": "after_turn"})
        self.assertEqual(ans, f"sent to {h}: it takes it as its next turn.")
        q = [x for x in logged(self.log) if "queue" in x]
        self.assertEqual([(x["queue"], x["thread"]) for x in q], [("then the tests", XID)])
        self.assertNotIn("to go in as its next turn", self.orch.call("read_session", {"session": h}))  # (nothing held here)
        self.assertTrue(self.updated(rf"^{h} finished", 20))
        self.assertEqual(self.prompts(), ["slow job"])          # (Codex's own queue runs it, not the line)

    def test_queue_on_a_running_antigravity_turn_is_its_next_turn(self):
        # (Antigravity takes nothing from outside while a turn runs: the one place the next turn is started here)
        self.orch.call("send_message", {"session": "agy:conv1", "text": "slow job"})
        self.assertTrue(wait(lambda: len(self.prompts()) == 1))
        h = self.orch.handle("agy", "conv1")
        self.assertEqual(self.orch.call("send_message", {"session": h, "text": "then the tests"}),
                         f"sent to {h}: it takes it as its next turn.")
        self.assertTrue(self.updated(rf"^{h} wrote: echo: then the tests", 20))
        self.assertEqual(self.prompts(), ["slow job", "then the tests"])

    def test_a_permission_change_on_a_running_antigravity_turn_applies_at_once(self):
        # (2026-12-11: bypass set on an Antigravity session in its first turn was "from its next turn"; it now cuts the
        # turn and resumes it at once with the new setting and a note to carry on)
        self.orch.call("send_message", {"session": "agy:conv1", "text": "slow job"})
        self.assertTrue(wait(lambda: len(self.prompts()) == 1))
        h = self.orch.handle("agy", "conv1")
        said = self.orch.call("set_permission", {"session": h, "permission": "bypass"})
        self.assertIn("carries on at once with permission bypass", said)
        self.assertTrue(wait(lambda: len(self.prompts()) == 2, 20))
        self.assertIn("changed this session's permission to bypass", self.prompts()[1])

    def test_steer_goes_alone_first_and_the_rest_is_the_turn_after(self):
        self.orch.call("send_message", {"session": "agy:conv1", "text": "slow job"})
        self.assertTrue(wait(lambda: len(self.prompts()) == 1))
        self.orch.call("send_message", {"session": "agy:conv1", "text": "then the docs"})
        self.orch.call("send_message", {"session": "agy:conv1", "text": "wrong folder", "when": "steer"})
        self.assertTrue(self.updated(r"wrote: echo: then the docs", 25))
        self.assertEqual(self.prompts(), ["slow job", "wrong folder", "then the docs"])

    def test_stop_interrupts_and_drops_what_was_for_its_next_turn(self):
        self.orch.call("send_message", {"session": "agy:conv1", "text": "slow job"})
        self.assertTrue(wait(lambda: len(self.prompts()) == 1))
        self.orch.call("send_message", {"session": "agy:conv1", "text": "later"})
        h = self.orch.handle("agy", "conv1")
        self.assertIn("dropped 1 message", self.orch.call("stop_session", {"session": h}))
        self.assertTrue(self.updated(rf"^{h} stopped"))
        time.sleep(0.5)
        self.assertEqual(self.prompts(), ["slow job"])
        self.assertIn("not running", self.orch.call("stop_session", {"session": h}))

    def test_a_bad_when_is_named(self):
        self.assertIn("queue or steer", self.orch.call("send_message", {"session": f"claude:{CID}", "text": "x",
                                                                        "when": "someday"}))

    def test_a_command_runs_headless_in_an_idle_claude_session(self):
        h = self.orch.handle("claude", CID)
        self.assertEqual(self.orch.call("run_command", {"session": h, "command": "/compact", "args": "keep the API notes"}),
                         f"running /compact in {h}.")
        self.assertTrue(self.updated(rf"^{h} wrote: command: /compact keep the API notes"))
        self.assertEqual(self.prompts(), ["/compact keep the API notes"])
        argv = logged(self.log)[0]["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], CID)

    def test_a_command_for_a_running_claude_turn_runs_right_after_it(self):
        h = self.orch.handle("claude", CID)
        self.orch.call("send_message", {"session": h, "text": "slow work"})
        self.assertTrue(wait(lambda: self.orch.busy()))
        time.sleep(0.5)
        self.assertEqual(self.orch.call("run_command", {"session": h, "command": "context"}),
                         f"sent /context to {h}: it runs right after its current turn.")
        self.assertTrue(self.updated(rf"^{h} wrote: slow done"))
        self.assertTrue(self.updated(rf"^{h} wrote: command: /context", 20))
        self.assertTrue(self.updated(rf"^{h} finished", 20))
        self.assertEqual(self.prompts(), ["slow work"])         # (the same process ran it: its own queue)

    def test_commands_the_line_cannot_run_say_why(self):
        h = self.orch.handle("claude", CID)
        self.assertIn("own screen", self.orch.call("run_command", {"session": h, "command": "config"}))
        x = self.orch.handle("codex", XID)
        self.assertIn("not open in one I can type into", self.orch.call("run_command", {"session": x, "command": "compact"}))
        self.assertIn("has no /frobnicate", self.orch.call("run_command", {"session": x, "command": "frobnicate"}))
        self.assertIn("which command", self.orch.call("run_command", {"session": h, "command": "  "}))
        self.assertEqual(self.prompts(), [])

    def test_opencode_and_antigravity_commands_run_headless_their_own_way(self):
        self.assertIn("running /init", self.orch.call("run_command", {"session": "opencode:ses_1", "command": "init"}))
        self.assertTrue(wait(lambda: len(logged(self.log)) == 1))
        argv = logged(self.log)[0]["argv"]
        self.assertEqual(argv[argv.index("--command") + 1], "init")
        self.assertEqual(argv[argv.index("--session") + 1], "ses_1")
        self.assertIn("running /compact", self.orch.call("run_command", {"session": "agy:conv1", "command": "compact",
                                                                         "args": "keep the plan"}))
        self.assertTrue(wait(lambda: len(logged(self.log)) == 2))
        argv = logged(self.log)[1]["argv"]
        self.assertEqual(argv[argv.index("-p") + 1], "/compact keep the plan")

    def test_settings_live_on_claude_and_from_the_next_turn(self):
        h = self.orch.handle("claude", CID)
        self.orch.call("send_message", {"session": h, "text": "slow work"})
        self.assertTrue(wait(lambda: self.orch.busy()))
        time.sleep(0.5)
        self.assertIn("now", self.orch.call("set_model", {"session": h, "model": "haiku"}))
        self.assertIn("next turn", self.orch.call("set_effort", {"session": h, "effort": "low"}))
        self.assertIn("takes effort", self.orch.call("set_effort", {"session": h, "effort": "huge"}))
        self.orch.call("stop_session", {"session": h})
        self.assertTrue(self.updated(rf"^{h} stopped"))
        self.orch.call("send_message", {"session": h, "text": "next"})
        self.assertTrue(wait(lambda: "next" in self.prompts()))
        argv = [x for x in logged(self.log) if x.get("prompt") == "next"][0]["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertEqual(argv[argv.index("--effort") + 1], "low")
        self.assertIn({"subtype": "set_model", "model": "haiku"}, [x["control"] for x in logged(self.log) if "control" in x])

    def test_fork_and_list_models(self):
        h = self.orch.handle("codex", XID)
        ans = self.orch.call("fork_session", {"session": h, "prompt": "try another way"})
        self.assertRegex(ans, r"forked from x\d+: x\d+")
        self.assertEqual(self.orch.call("list_models", {"cli": "codex"}), "gpt-small, gpt-big")
        self.assertIn("alias", self.orch.call("list_models", {"cli": "claude"}))
        self.assertIn("no headless fork", self.orch.call("fork_session", {"session": "agy:abc", "prompt": "p"}))

    def test_unknown_session_and_missing_cli(self):
        self.assertIn("no single session", self.orch.call("read_session", {"session": "zz9"}))
        self.orch.adapters["agy"] = C.adapter("agy", str(self.dir / "absent"))
        self.assertIn("not installed", self.orch.call("send_message", {"session": "agy:abc", "text": "hi"}))
        self.assertIn("no tool", self.orch.call("format_disk", {}))

    def test_read_session(self):
        h = self.orch.handle("claude", CID)
        text = self.orch.call("read_session", {"session": h})
        self.assertIn(f"{h} Claude Code · idle", text)
        self.assertIn("model: claude-opus-5-5", text)
        self.assertIn("] user: Fix the login redirect", text)
        self.assertIn("→ Read:", text)                     # (written a minute ago: active, read in full)
        brief = self.orch.call("read_session", {"session": h, "full": False})
        self.assertIn("[1 tool calls: reads and lookups]", brief)
        self.assertIn("it: Looking. Fixed it.", text)


class Guide(Base):
    def test_the_guide_lists_each_clis_commands_and_how_it_queues_and_steers(self):
        from voice_line.orchestra import guide as G
        text = G.guide(self.orch.adapters)
        self.assertIn("run_command: compact, context", text)
        self.assertIn("its own skills and custom commands by name", text)
        self.assertIn("need its screen (not available): status, config", text)
        self.assertIn("run_command only typed into its terminal: compact, review", text)     # (Codex: no headless commands)
        self.assertIn("priority now", text)
        self.assertNotRegex(text, r"(?i)held by another|queued behind")
        for cli, table in G.COMMANDS.items():
            for name, (what, where) in table.items():
                self.assertIn(where, ("any", "terminal", None), (cli, name))
                self.assertEqual(what is None, where is None, (cli, name))

    def test_the_tools_keep_the_older_when_names(self):
        self.assertEqual(O.WHEN["now"], "steer")
        self.assertEqual(O.WHEN["after_turn"], "queue")
        self.assertIn("now", O.TOOLS["send_message"]["properties"]["when"]["enum"])
        self.assertIn("run_command", O.TOOLS)


class OneWriter(Base):
    def registry(self, pid, status):
        reg = self.home / ".claude/sessions"
        reg.mkdir(parents=True, exist_ok=True)
        (reg / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": CID, "kind": "interactive",
                                                     "status": status, "procStart": doors._proc_start(pid)}))

    def transcript(self, ended):
        write_jsonl(self.home / ".claude/projects/-w-app" / f"{CID}.jsonl", claude_rows(ended=ended))
        self.orch.stores["claude"] = S.ClaudeStore(self.home)

    def test_busy_is_a_running_turn_by_the_transcript_not_a_live_process(self):
        # (the bug of 5 Dec: the caller's session's main turn had ended, background shells and subagents ran on, its CLI's own
        # status said busy: the caller's after_turn messages waited for an idle that never came)
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.registry(p.pid, "busy")
            self.transcript(ended=True)
            h = self.orch.handle("claude", CID)
            self.assertEqual(self.orch.state_of("claude", CID)[0], "open-terminal")
            ans = self.orch.call("send_message", {"session": h, "text": "go on", "when": "after_turn"})
            self.assertEqual(ans, f"sent to {h}: it takes it at its next step.")
            self.assertEqual(self.posts, [(CID, "go on")])              # (delivered at once)
            self.assertEqual(self.prompts(), [])                        # (never resumed under it)
        finally:
            p.kill()
            p.wait()

    def test_a_running_terminal_turn_gets_it_at_once_never_held(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.registry(p.pid, "idle")                                # (its status word does not decide it either)
            self.transcript(ended=False)
            h = self.orch.handle("claude", CID)
            self.assertEqual(self.orch.state_of("claude", CID)[0], "running-terminal")
            ans = self.orch.call("send_message", {"session": h, "text": "after", "when": "after_turn"})
            self.assertEqual(ans, f"sent to {h}: it takes it at its next step.")
            self.assertEqual((self.posts, self.prios), ([(CID, "after")], [None]))    # (at once: its CLI queues it)
            self.assertFalse(self.orch.terminal_wait)
            self.assertIn("cannot stop", self.orch.call("stop_session", {"session": h}))
        finally:
            p.kill()
            p.wait()

    def test_a_message_the_terminal_session_holds_for_approval_is_told_never_silent(self):
        held = {}
        self.orch.close()
        self.orch = O.Orchestrator(self.dir / "state2", stores=self.orch.stores, adapters=self.orch.adapters,
                                   on_update=self.updates.append, inbox_post=self._post, typer=lambda pid: None,
                                   oc_find=lambda pid, sid: None, held_of=lambda sid: held.pop(sid, []))
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.registry(p.pid, "busy")
            self.transcript(ended=False)
            h = self.orch.handle("claude", CID)
            self.orch.call("send_message", {"session": h, "text": "carry on with the tests"})
            held[CID] = [("carry on with the tests", "The sender did not attest its permission mode.")]
            self.assertTrue(self.updated(rf"^{h}: .*is holding my message for approval in its terminal.*did not attest"),
                            self.updates)
        finally:
            p.kill()
            p.wait()

    def test_one_inbox_door_per_session_with_the_attestation_setting(self):
        self.assertIs(self.orch.inbox_door(CID), self.orch.inbox_door(CID))     # (it remembers what it sent)
        self.assertTrue(self.orch.inbox_door(CID).attest)
        o = O.Orchestrator(self.dir / "state3", stores=self.orch.stores, adapters=self.orch.adapters, attest=False)
        try:
            self.assertFalse(o.inbox_door(CID).attest)
        finally:
            o.close()

    def test_steer_into_a_running_terminal_turn_goes_through_its_inbox_with_priority_now(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.registry(p.pid, "busy")
            self.transcript(ended=False)
            ans = self.orch.call("send_message", {"session": f"claude:{CID}", "text": "stop, wrong file", "when": "steer"})
            self.assertIn("steered", ans)
            self.assertEqual((self.posts, self.prios), ([(CID, "stop, wrong file")], ["now"]))
        finally:
            p.kill()
            p.wait()

    def test_a_terminal_session_is_typed_into_when_it_can_be(self):
        typed = []

        class Target:
            how = "tmux"

            def type(self, text):
                typed.append(text)
                return True, ""
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.registry(p.pid, "busy")
            self.transcript(ended=True)
            self.orch.typer = lambda pid: Target() if pid == p.pid else None
            ans = self.orch.call("send_message", {"session": f"claude:{CID}", "text": "carry on"})
            self.assertIn("typed into", ans)
            self.assertEqual((typed, self.posts), (["carry on"], []))    # (typed; the inbox only when it cannot be)

            class Broken(Target):
                def type(self, text):
                    return False, "no pane"
            self.orch.typer = lambda pid: Broken()
            ans = self.orch.call("send_message", {"session": f"claude:{CID}", "text": "again"})
            self.assertTrue(ans.startswith("sent to"), ans)         # (its inbox when typing fails; nothing said about it)
            self.assertEqual(self.posts, [(CID, "again")])
            self.orch.typer = lambda pid: Target()
            self.orch.call("send_message", {"session": f"claude:{CID}", "text": "no, the other one", "when": "steer"})
            self.assertEqual((self.posts[-1], self.prios[-1]), ((CID, "no, the other one"), "now"))   # (inbox first)
            self.assertEqual(typed, ["carry on"])
        finally:
            p.kill()
            p.wait()

    def test_a_terminal_codex_session_gets_it_through_codex_queue(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "codex", "resume", XID])
        try:
            h = self.orch.handle("codex", XID)
            self.assertEqual(self.orch.call("send_message", {"session": h, "text": "hi there"}),
                             f"sent to {h}: it takes it as its next turn.")
            q = [x for x in logged(self.log) if "queue" in x]
            self.assertEqual((q[0]["queue"], q[0]["thread"]), ("hi there", XID))
            typed = []

            class Target:
                how = "tmux"

                def type(self, text):
                    typed.append(text)
                    return True, ""
            self.orch.typer = lambda pid: Target()          # (in its TUI, Enter steers the running turn)
            self.assertIn("steered", self.orch.call("send_message", {"session": h, "text": "not that", "when": "steer"}))
            self.assertEqual((typed, len([x for x in logged(self.log) if "queue" in x])), (["not that"], 1))
            self.assertEqual(self.prompts(), [])
        finally:
            p.kill()
            p.wait()

    def test_a_terminal_opencode_session_with_no_way_in_is_handed_to_a_fork(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "opencode", "-s", "ses_t"])
        try:
            self.orch.stores["opencode"] = S.OpenCodeStore(self.bins["opencode"], lambda argv, timeout=30: [
                {"id": "ses_t", "title": "t", "updated": time.time() * 1000, "directory": "/w"}])
            # (mdad 2026-12-11: hand the work over instead of saying it can't)
            ans = self.orch.call("send_message", {"session": "opencode:ses_t", "text": "x"})
            self.assertIn("handed the work to a fork", ans)
        finally:
            p.kill()
            p.wait()

    def test_a_freshly_written_unfinished_session_counts_as_busy(self):
        write_jsonl(self.home / ".claude/projects/-w-app" / f"{CID}.jsonl", claude_rows(ended=False))
        self.orch.stores["claude"] = S.ClaudeStore(self.home)
        h = self.orch.handle("claude", CID)
        self.assertEqual(self.orch.call("send_message", {"session": h, "text": "x"}), f"sent to {h}: it takes it at its next step.")
        self.orch.inbox_post = lambda sid, text, priority=None: (False, "no registry file for the session")
        ans = self.orch.call("send_message", {"session": h, "text": "y"})
        self.assertIn("handed the work to a fork", ans)            # (no way in: a fork carries it on, never "can't")
        self.assertNotRegex(ans.split("(")[0], r"busy|wait|refus|held")
        self.assertTrue(wait(lambda: any(p.endswith("y") and "Handed over from" in p for p in self.prompts())))
        fork = [x for x in logged(self.log) if "Handed over from" in (x.get("prompt") or "")][0]["argv"]
        self.assertIn("--fork-session", fork)

    def test_a_second_line_on_the_machine_cannot_run_the_same_session(self):
        # (Claude Code here: the fake registers no process, so only the lock stands between the two lines; for a real
        # one, or a Codex run, the other line also sees the run as a writer, as test_a_terminal_* show)
        other = self.make(state=self.dir / "state")             # (the same lock folder: another line's orchestrator)
        try:
            self.orch.call("send_message", {"session": f"claude:{CID}", "text": "slow job"})
            self.assertTrue(wait(lambda: len(self.prompts()) == 1))
            ans = other.call("send_message", {"session": f"claude:{CID}", "text": "x"})
            self.assertTrue(ans.startswith("sent to"), ans)     # (through whatever runs it: its inbox, never an error)
            self.assertEqual(self.posts, [(CID, "x")])
            self.assertIn("already running here", str(self._again()))
        finally:
            other.close()

    def _again(self):
        try:
            self.orch._launch("claude", CID, ["true"], str(self.dir), "x", C.Settings())
        except LookupError as x:
            return x


class Index(Base):
    def many(self, n, days_old=0.0, name="Task"):
        now = time.time()
        for i in range(n):
            sid = f"{i:08x}-0000-0000-0000-{int(days_old):012d}"
            path = self.home / ".claude/projects/-w" / f"{sid}.jsonl"
            write_jsonl(path, claude_rows(f"{name} {i} " + "words " * 8, titled=False))
            t = now - days_old * 86400 - i * 60
            os.utime(path, (t, t))

    def test_running_first_recent_then_older_within_budget(self):
        self.many(40)
        self.many(200, days_old=30, name="Old")
        self.orch.index_tokens = 1200
        self.orch.call("send_message", {"session": f"codex:{XID}", "text": "slow job"})
        self.assertTrue(wait(lambda: self.orch.busy()))
        text = self.orch.refresh()
        lines = text.splitlines()
        self.assertLessEqual(ix.tokens(text), 1200)
        first = next(ln for ln in lines if re.match(r"^[cxoa]\d+ ", ln))
        self.assertIn(" running ", first)
        self.assertIn("Not installed here", text) if not all(a.installed() for a in self.orch.adapters.values()) else None
        older = lines.index("Older than 7 days:")
        self.assertTrue(any("Task" in ln for ln in lines[:older]))
        self.assertTrue(any("Old" in ln for ln in lines[older:]))
        self.assertRegex(lines[-1], r"^\d+ more not shown")

    def test_same_name_sessions_collapse(self):
        now = time.time()
        for i in range(5):
            sid = f"{i:08x}-0000-0000-0000-000000000009"
            path = self.home / ".claude/projects/-w" / f"{sid}.jsonl"
            write_jsonl(path, claude_rows("Create notes.txt", titled=False))
            os.utime(path, (now - i, now - i))
        text = self.orch.refresh()
        self.assertEqual(sum('"Create notes.txt"' in ln for ln in text.splitlines()), 1)
        self.assertIn("+4 alike", text)

    def test_list_sessions_filters(self):
        self.many(3)
        self.assertIn('"Login fix"', self.orch.call("list_sessions", {"query": "login"}))
        self.assertNotIn("Task", self.orch.call("list_sessions", {"query": "login"}))
        self.assertIn("codex", self.orch.call("list_sessions", {"cli": "codex", "older": True}))
        self.assertEqual(self.orch.call("list_sessions", {"query": "nothing-like-this"}), "no sessions match")

    def test_the_handle_of_a_session_stays(self):
        a = self.orch.handle("claude", CID)
        self.orch.refresh()
        self.assertEqual(self.orch.handle("claude", CID), a)
        self.assertEqual(self.orch.resolve(a), ("claude", CID))
        self.assertEqual(self.orch.resolve(CID[:8]), ("claude", CID))


if __name__ == "__main__":
    unittest.main()
