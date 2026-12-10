"""The four CLIs, headless: their command lines and parsers (clis.py), and one run of each against a fake CLI process
(runs.py): a turn, steering, interrupt, failure, a hung turn, the session lock.
Run: python3 -m unittest discover -s tests -p 'test_orchestra_runs.py'"""
import json
import os
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from orchestra_util import env_log, fake_bin, logged, wait  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import runs as R  # noqa: E402

S = C.Settings


class CommandLines(unittest.TestCase):
    def test_claude_start_resume_fork(self):
        a = C.adapter("claude")
        cmd = a.start_argv("/w", "hi", S("haiku", "low", "plan"), "T", "id-1")
        for x in (["--model", "haiku"], ["--effort", "low"], ["--permission-mode", "plan"], ["--session-id", "id-1"],
                  ["-n", "T"], ["--permission-prompt-tool", "stdio"], ["--input-format", "stream-json"],
                  ["--allow-dangerously-skip-permissions"]):
            self.assertIn(x, [cmd[i:i + len(x)] for i in range(len(cmd))])
        self.assertNotIn("hi", cmd)                         # (the prompt goes on stdin)
        self.assertEqual(a.resume_argv("s1", "x", S())[-2:], ["--resume", "s1"])
        self.assertEqual(a.fork_argv("s1", "x", S())[-3:], ["--resume", "s1", "--fork-session"])
        self.assertNotIn("--model", a.resume_argv("s1", "x", S()))     # (nothing set: the session's own)

    def test_codex_prompt_is_on_stdin_and_settings_are_config(self):
        a = C.adapter("codex")
        cmd = a.resume_argv("s1", "-rf", S("gpt-small", "low", "read-only"))
        self.assertEqual(cmd[:3], ["codex", "exec", "resume"])
        self.assertEqual(cmd[-2:], ["s1", "-"])
        self.assertNotIn("-rf", cmd)
        self.assertIn('model_reasoning_effort="low"', cmd)
        self.assertIn('sandbox_mode="read-only"', cmd)
        self.assertEqual(a.start_argv("/w", "p", S())[-3:], ["-C", "/w", "-"])
        self.assertEqual(a.fork_argv("s1", "p", S())[:3], ["codex", "exec", "fork"])

    def test_opencode_and_agy(self):
        o = C.adapter("opencode")
        cmd = o.resume_argv("ses_1", "--hi", S("p/m", "high", "auto"))
        self.assertEqual(cmd[-2:], ["--", "--hi"])
        for x in ("--session", "--variant", "--auto"):
            self.assertIn(x, cmd)
        self.assertIn("--fork", o.fork_argv("ses_1", "p", S()))
        # (its folder by --dir: OpenCode reads $PWD, not the working folder a process is started in)
        self.assertEqual(o.resume_argv("ses_1", "x", S(), "/w")[-4:], ["--dir", "/w", "--", "x"])
        g = C.adapter("agy")
        cmd = g.resume_argv("c1", "hi", S("m", "max", "bypass"))
        self.assertEqual(cmd[:3], ["agy", "-p", "hi"])
        self.assertIn("--dangerously-skip-permissions", cmd)
        self.assertEqual(cmd[cmd.index("--conversation") + 1], "c1")
        self.assertIsNone(g.fork_argv("c1", "p", S()))
        self.assertIn("--mode", g.start_argv("/w", "p", S(permission="plan")))

    def test_settings_are_checked_per_cli(self):
        self.assertIsNone(C.adapter("claude").check(S(effort="max", permission="acceptEdits")))
        self.assertIn("takes effort", C.adapter("codex").check(S(effort="max")))
        self.assertIn("takes permission", C.adapter("claude").check(S(permission="read-only")))
        self.assertIsNone(C.adapter("opencode").check(S(effort="whatever-variant")))

    def test_claude_controls(self):
        a = C.adapter("claude")
        self.assertEqual(json.loads(a.control_line("interrupt"))["request"], {"subtype": "interrupt"})
        self.assertEqual(json.loads(a.control_line("model", "opus"))["request"], {"subtype": "set_model", "model": "opus"})
        self.assertEqual(json.loads(a.control_line("permission", "plan"))["request"]["subtype"], "set_permission_mode")
        self.assertIsNone(a.control_line("effort", "low"))
        self.assertIsNone(C.adapter("codex").control_line("model", "x"))


class Parsers(unittest.TestCase):
    def test_claude(self):
        a = C.adapter("claude")
        self.assertEqual(a.parse('{"type":"system","subtype":"init","session_id":"s"}'), [("session", "s")])
        ev = a.parse(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "text", "text": "hello"}, {"type": "tool_use", "name": "Bash"}]}}))
        self.assertEqual(ev, [("text", "hello"), ("tool", "Bash", {})])
        self.assertEqual(a.parse(json.dumps({"type": "assistant", "parent_tool_use_id": "t",
                                             "message": {"content": [{"type": "text", "text": "sub"}]}})), [])
        self.assertEqual(a.parse('{"type":"result","subtype":"success"}'), [("end", "finished", "")])
        self.assertEqual(a.parse('{"type":"result","subtype":"error_max_turns","is_error":true}')[0][1], "failed")
        self.assertEqual(a.parse("not json"), [])

    def test_codex(self):
        a = C.adapter("codex")
        self.assertEqual(a.parse('{"type":"thread.started","thread_id":"t"}'), [("session", "t")])
        self.assertEqual(a.parse('{"type":"item.completed","item":{"type":"agent_message","text":"hi"}}'), [("text", "hi")])
        self.assertEqual(a.parse('{"type":"item.started","item":{"type":"command_execution","command":"ls"}}'),
                         [("tool", "shell", {"command": "ls"})])
        self.assertEqual(a.parse('{"type":"turn.completed"}'), [("end", "finished", "")])
        self.assertEqual(a.parse('{"type":"turn.failed","error":{"message":"quota"}}'), [("end", "failed", "quota")])

    def test_opencode_names_its_session_once(self):
        a = C.adapter("opencode")
        self.assertEqual(a.parse('{"type":"step_start","sessionID":"ses_1","part":{}}'), [("session", "ses_1")])
        self.assertEqual(a.parse('{"type":"text","sessionID":"ses_1","part":{"type":"text","text":" hi "}}'),
                         [("text", "hi")])
        self.assertEqual(a.parse('{"type":"tool_use","sessionID":"ses_1","part":{"tool":"bash"}}'), [("tool", "bash", {})])
        self.assertEqual(a.parse('{"type":"error","sessionID":"ses_1","error":{"name":"E","data":{"message":"m"}}}'),
                         [("end", "failed", "m")])

    def test_agy_documented_stream(self):
        a = C.adapter("agy")
        doc = [  # (the documented example, antigravity.google/docs/cli/headless, shortened)
            '{"event":"init","conversation_id":"c3","init":{"cwd":"/w"}}',
            '{"event":"step_update","step_update":{"conversation_id":"c3","step_index":0,"state":"DONE","step_type":"user_input"}}',
            '{"event":"step_update","step_update":{"conversation_id":"c3","step_index":2,"state":"ACTIVE","step_type":"agent_response","text_delta":"app"}}',
            '{"event":"step_update","step_update":{"conversation_id":"c3","step_index":2,"state":"DONE","step_type":"agent_response","text_delta":"le\\n"}}',
            '{"event":"step_update","step_update":{"conversation_id":"c3","step_index":4,"state":"DONE","step_type":"tool","tool_name":"run_command"}}',
            '{"event":"result","result":{"conversation_id":"c3","status":"SUCCESS","response":"apple\\n"}}']
        evs = [e for ln in doc for e in a.parse(ln)]
        self.assertEqual(evs, [("session", "c3"), ("text", "apple"), ("tool", "run_command", {}), ("end", "finished", "")])
        self.assertEqual(a.parse('{"event":"result","result":{"status":"INTERRUPTED"}}'), [("end", "stopped", "")])


class Runs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.bins = fake_bin(self.dir / "bin")
        self.log = self.dir / "cli.log"
        env_log(self.log)
        self.events = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_of(self, cli, argv_fn, prompt, session=None, **kw):
        a = C.adapter(cli, self.bins[cli])
        run = R.Run(a, argv_fn(a), str(self.dir), prompt, lambda r, e: self.events.append(e), locks=self.dir / "locks",
                    session=session, **kw)
        run.start()
        return run

    def done(self, run, secs=15):
        self.assertTrue(run.done.wait(secs))
        return [e for e in self.events if e[0] == "done"][-1]

    def test_each_cli_runs_a_turn(self):
        for cli in C.CLIS:
            with self.subTest(cli=cli):
                self.events = []
                run = self.run_of(cli, lambda a: a.start_argv(self.dir, "hello there", S(), None,
                                                              "11111111-2222-3333-4444-555555555555"), "hello there")
                self.assertEqual(self.done(run)[1], "finished")
                kinds = [e[0] for e in self.events]
                self.assertEqual(kinds[0], "session")
                self.assertIn(("text", "echo: hello there"), self.events)
                self.assertIn("tool", kinds)
                self.assertTrue(run.session_id)
                self.assertIsNone(run.lock_fd)          # (released at its end)

    def test_claude_takes_a_message_into_the_running_turn(self):
        run = self.run_of("claude", lambda a: a.resume_argv("s-steer", "slow", S()), "slow please", session="s-steer")
        self.assertTrue(wait(lambda: any(e[0] == "tool" for e in self.events)))
        self.assertTrue(run.steer("also this"))
        self.assertEqual(self.done(run)[1], "finished")
        self.assertIn(("text", "slow done steered: also this"), self.events)
        self.assertFalse(run.steer("too late"))

    def test_claude_interrupt_and_live_model(self):
        run = self.run_of("claude", lambda a: a.resume_argv("s-int", "slow", S()), "slow", session="s-int")
        self.assertTrue(wait(lambda: any(e[0] == "tool" for e in self.events)))
        self.assertEqual(run.control("model", "opus"), (True, ""))
        run.interrupt()
        self.assertEqual(self.done(run)[1], "stopped")
        controls = [x["control"] for x in logged(self.log) if "control" in x]
        self.assertEqual([c["subtype"] for c in controls], ["set_model", "interrupt"])

    def test_live_bypass_is_confirmed_and_a_refusal_is_reported(self):
        # 2026-12-10: set_permission bypassPermissions said "now" while Claude Code had refused it (the session was not
        # launched to allow bypass), and the prompts kept coming. The line launches it allowed, and reads the reply.
        run = self.run_of("claude", lambda a: a.resume_argv("s-perm", "slow", S()), "slow", session="s-perm")
        self.assertTrue(wait(lambda: any(e[0] == "tool" for e in self.events)))
        self.assertEqual(run.control("permission", "bypassPermissions"), (True, ""))
        run.interrupt()
        self.done(run)
        self.events = []
        a = C.adapter("claude", self.bins["claude"])
        argv = [x for x in a.resume_argv("s-perm2", "slow", S()) if x != "--allow-dangerously-skip-permissions"]
        run = R.Run(a, argv, str(self.dir), "slow", lambda r, e: self.events.append(e), locks=self.dir / "locks",
                    session="s-perm2")
        run.start()
        self.assertTrue(wait(lambda: any(e[0] == "tool" for e in self.events)))
        ok, why = run.control("permission", "bypassPermissions")
        self.assertFalse(ok)
        self.assertIn("not launched with --dangerously-skip-permissions", why)
        run.interrupt()
        self.done(run)

    def test_one_process_per_turn_clis_stop_on_sigint(self):
        for cli in ("codex", "opencode", "agy"):
            with self.subTest(cli=cli):
                self.events = []
                run = self.run_of(cli, lambda a: a.start_argv(self.dir, "slow", S()), "slow")
                self.assertTrue(wait(lambda: any(e[0] == "tool" for e in self.events)))
                self.assertFalse(run.steer("x"))       # (no live input: the orchestrator interrupts and resumes)
                run.interrupt()
                self.assertEqual(self.done(run)[1], "stopped")

    def test_a_failing_process_says_why(self):
        run = self.run_of("codex", lambda a: a.start_argv(self.dir, "fail", S()), "fail now")
        st, detail = self.done(run)[1:]
        self.assertEqual(st, "failed")
        self.assertIn("boom", detail)

    def test_a_hung_turn_is_killed(self):
        run = self.run_of("codex", lambda a: a.start_argv(self.dir, "hang", S()), "hang", quiet_s=1.0)
        st, detail = self.done(run, 20)[1:]
        self.assertEqual(st, "failed")
        self.assertIn("no output", detail)

    def test_the_session_lock_keeps_a_second_writer_out(self):
        fd = R._lock(self.dir / "locks" / "claude-held.lock")
        try:
            a = C.adapter("claude", self.bins["claude"])
            run = R.Run(a, a.resume_argv("held", "x", S()), str(self.dir), "x", lambda r, e: None,
                        locks=self.dir / "locks", session="held")
            with self.assertRaises(R.Busy):
                run.start()
            self.assertIsNone(run.p)                    # (no process was started)
        finally:
            os.close(fd)


if __name__ == "__main__":
    unittest.main()
