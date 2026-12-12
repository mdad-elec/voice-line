"""The orchestrator mode on the line and over MCP: the bridge socket, the MCP server the talker's CLI starts (a real
subprocess speaking JSON-RPC), the talker's command lines, and the line delivering the runs' updates in a call (with the
stand-in fork, tests/fake_fork.py). Run: python3 -m unittest discover -s tests -p 'test_orchestra_line.py'"""
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from orchestra_util import wait  # noqa: E402
from test_talker import Mouth  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.orchestra import bridge as B  # noqa: E402
from voice_line.orchestra import guide as G  # noqa: E402
from voice_line.orchestra import mcp_server as M  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import talker as T  # noqa: E402
from voice_line.providers import claude, codex  # noqa: E402

FAKE = [sys.executable, str(HERE / "fake_fork.py")]


class Stub:
    def __init__(self):
        self.calls = []

    def call(self, tool, args):
        self.calls.append((tool, args))
        return f"{tool} done with {json.dumps(args, sort_keys=True)}"


class BridgeAndMcp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sock = pathlib.Path(self.tmp.name) / "o" / "tools.sock"
        self.stub = Stub()
        self.bridge = B.Bridge(self.stub, self.sock).start()

    def tearDown(self):
        self.bridge.close()
        self.tmp.cleanup()

    def test_the_socket_is_the_users_only_and_answers(self):
        self.assertEqual(stat.S_IMODE(self.sock.stat().st_mode) & 0o077, 0)
        self.assertEqual(B.ask(self.sock, "stop_session", {"session": "c1"}), 'stop_session done with {"session": "c1"}')

    def test_a_missing_socket_is_said_not_raised(self):
        self.assertIn("cannot be reached", B.ask(pathlib.Path(self.tmp.name) / "none.sock", "list_sessions", {}))

    def test_every_tool_has_its_method(self):
        for name in O.TOOLS:
            self.assertTrue(callable(getattr(O.Orchestrator, "t_" + name, None)), name)
        self.assertEqual({t["name"] for t in M.tool_list()}, set(O.TOOLS))

    def test_the_mcp_server_as_the_cli_starts_it(self):
        env = dict(os.environ, **T.mcp_env())
        p = subprocess.Popen(T.mcp_argv(self.sock), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env,
                             cwd=self.tmp.name)
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "send_message", "arguments": {"session": "x2", "text": "hi", "when": "after_turn"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "rm_rf", "arguments": {}}}]
        out, _ = p.communicate("".join(json.dumps(m) + "\n" for m in msgs), timeout=30)
        res = {r["id"]: r for r in map(json.loads, out.splitlines())}
        self.assertEqual(res[1]["result"]["serverInfo"]["name"], "sessions")
        self.assertEqual(len(res[2]["result"]["tools"]), len(O.TOOLS))
        self.assertEqual(res[3]["result"]["content"][0]["text"],
                         'send_message done with {"session": "x2", "text": "hi", "when": "after_turn"}')
        self.assertIn("error", res[4])
        self.assertEqual(self.stub.calls, [("send_message", {"session": "x2", "text": "hi", "when": "after_turn"})])


class TalkerCommands(unittest.TestCase):
    def test_the_claude_talker_is_fresh_unsaved_with_the_sessions_server(self):
        cmd = claude.orchestra_command("haiku", "SEED", ["py", "-m", "srv", "--socket", "/s"], env={"PYTHONPATH": "/p"})
        self.assertNotIn("--resume", cmd)
        self.assertNotIn("--fork-session", cmd)
        self.assertIn("--no-session-persistence", cmd)
        mcp = json.loads(cmd[cmd.index("--mcp-config") + 1])["mcpServers"]["sessions"]
        self.assertEqual((mcp["command"], mcp["args"], mcp["env"]), ("py", ["-m", "srv", "--socket", "/s"], {"PYTHONPATH": "/p"}))
        self.assertIn("mcp__sessions", cmd[cmd.index("--allowedTools") + 1].split(","))
        self.assertEqual(cmd[cmd.index("--append-system-prompt") + 1], "SEED")

    def test_the_codex_talker_starts_fresh_then_resumes_its_own(self):
        t = codex.CodexForkTalker(None, "gpt-small", "SEED", print, print,
                                  extra=codex.mcp_config("sessions", ["py", "-m", "srv"], {"PYTHONPATH": "/p"}))
        first = t.argv("hello")
        self.assertEqual(first[:2], ["codex", "exec"])
        self.assertNotIn("fork", first[:3])
        self.assertIn('mcp_servers.sessions.command="py"', first)
        self.assertIn('mcp_servers.sessions.args=["-m", "srv"]', first)
        self.assertIn('mcp_servers.sessions.env.PYTHONPATH="/p"', first)
        self.assertIn('mcp_servers.sessions.default_tools_approval_mode="approve"', first)
        t.session_id = "own"
        self.assertEqual(t.argv("again")[:4], ["codex", "exec", "resume", "own"])

    def test_the_seed_holds_instructions_guide_and_index(self):
        with tempfile.TemporaryDirectory() as d:
            o = O.Orchestrator(d, stores={c: _Empty() for c in O.C.CLIS})
            text = T.seed(o)
        self.assertIn("# I am on a phone call now", text)
        self.assertIn("## How the sessions work", text)
        self.assertIn("## The sessions now", text)
        for cli in ("Claude Code", "Codex", "OpenCode", "Antigravity"):
            self.assertIn(cli, G.guide(o.adapters))


class _Empty:
    def available(self):
        return True

    def list(self, limit=None):
        return []

    def writers(self, own=()):
        return {}


class LineDelivers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = pathlib.Path(self.tmp.name)
        self.busy, self.picked = [False], []
        door = T.NoDoor()
        self.line = runtime.Line(runtime.Transcript(d / "thread.jsonl"), door, records.Follower(door.record),
                                 talker=claude.TalkerConfig(
                                     command=lambda call: FAKE, calls_dir=d / "calls", turn_rule=T.TURN_RULE,
                                     pickup=lambda call: self.picked.append(call) or f"(call note: pick-up {call})",
                                     update_head=T.UPDATE_HEAD, update_rule=T.UPDATE_RULE, work_busy=lambda: self.busy[0],
                                     show_own_tools=True))
        self.mouth = Mouth()            # (every sentence plays at once: the floor comes free)
        self.mouth.line, self.line.mouth = self.line, self.mouth
        self.line.boot()

    def tearDown(self):
        if self.line.core.call:
            self.line.feed(C.CallEnd("test over"))
        self.tmp.cleanup()

    def look(self):
        self.line.pump()
        self.line.observe(self.line.door.present(), [])

    def test_tool_calls_show_under_the_orb_the_driven_sessions_and_the_talkers_own(self):
        # (the regression of 5 Dec: in this mode nothing reached the page's tool lines)
        self.line.add_tool("Bash", {"command": "pytest -q"})
        self.look()
        self.assertEqual([(t["kind"], t["text"]) for t in self.line.tools], [("shell", "pytest -q")])
        self.line.feed(C.CallStart("c1"))
        self.line.from_fork.put(("tool", ("Read", {"file_path": "/w/app/auth.py"}, self.line.clock())))
        self.look()
        self.assertEqual([t["kind"] for t in self.line.tools], ["shell", "read"])
        self.assertGreaterEqual(self.line.tool_starts, 2)

    def test_the_talkers_own_tool_call_wakes_the_line_as_it_happens(self):
        # (8 Dec: the talker's tool calls waited in the queue until its first sentence woke the line, so the lines under
        # the orb and the tool sound came with the answer instead of while it looked things up)
        wakes = []
        self.line.talker.wake = lambda: wakes.append(1)
        self.line.feed(C.CallStart("c1"))
        before = len(wakes)
        self.line.fork.on_tool("Read", {"file_path": "/w/app/auth.py"})
        self.assertGreater(len(wakes), before)
        self.line.pump()
        self.assertEqual([t["kind"] for t in self.line.tools][-1:], ["read"])

    def test_updates_go_to_the_talker_in_a_call_and_are_dropped_outside(self):
        self.line.add_update("x1 wrote: before the call")
        self.look()
        self.assertEqual(self.line.updates, [])
        self.line.feed(C.CallStart("c1"))
        self.assertEqual(self.picked, ["c1"])
        sent = []
        real = self.line.fork.send
        self.line.fork.send = lambda text: (sent.append(text), real(text))[1]
        self.assertTrue(wait(lambda: (self.look(), not self.line.turn_open)[1]))     # (the pick-up turn ends)
        self.line.add_update("x1 wrote: the tests pass")
        self.line.add_update("x1 finished its turn.")
        self.assertTrue(wait(lambda: (self.look(), sent)[1], 10))
        self.assertTrue(sent[0].startswith(T.UPDATE_HEAD))
        self.assertIn("x1 wrote: the tests pass", sent[0])
        self.assertIn("x1 finished its turn.", sent[0])
        self.assertTrue(sent[0].rstrip().endswith(T.UPDATE_RULE))
        self.assertNotIn("before the call", sent[0])

    def test_runs_in_the_background_are_not_thinking(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.look(), not self.line.turn_open)[1]))
        self.assertFalse(self.line.thinking())
        self.busy[0] = True
        # (work running in the background is shown, never thinking: it kept the orb and the sound on all call long)
        self.assertFalse(self.line.thinking())
        self.assertTrue(self.line.background())

    def test_callers_words_carry_the_orchestra_rule(self):
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.look(), not self.line.turn_open)[1]))
        sent = []
        real = self.line.fork.send
        self.line.fork.send = lambda text: (sent.append(text), real(text))[1]
        self.line.feed(C.CallerTurnEnd("what is the codex one doing", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: sent))
        self.assertTrue(sent[0].endswith(T.TURN_RULE))
        self.assertNotIn("[flag:", sent[0])

    def test_the_fresh_check_goes_before_the_callers_words_and_never_on_updates(self):
        notes = ["(call note: fresh check: c1 wrote at 10:05, after I last read it at 10:00. read it again)"]
        self.line.talker.pre_turn = lambda: notes.pop() if notes else ""
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.look(), not self.line.turn_open)[1]))
        sent = []
        real = self.line.fork.send
        self.line.fork.send = lambda text: (sent.append(text), real(text))[1]
        self.line.feed(C.CallerTurnEnd("is the deploy done", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: sent))
        self.assertTrue(sent[0].startswith("(call note: fresh check: c1 wrote at 10:05"))
        self.assertIn("is the deploy done", sent[0])
        self.assertEqual(self.line.last_caller[1], "is the deploy done")    # (the note is not the caller's words)

    def test_a_failing_fresh_check_never_holds_the_callers_words(self):
        self.line.talker.pre_turn = lambda: 1 / 0
        self.line.feed(C.CallStart("c1"))
        self.assertTrue(wait(lambda: (self.look(), not self.line.turn_open)[1]))
        sent = []
        real = self.line.fork.send
        self.line.fork.send = lambda text: (sent.append(text), real(text))[1]
        self.line.feed(C.CallerTurnEnd("hello", evidence={"lexical_uncertain": False}))
        self.assertTrue(wait(lambda: sent))
        self.assertIn("hello", sent[0])


if __name__ == "__main__":
    unittest.main()


class PageSteps(unittest.TestCase):
    def test_the_loading_steps_speak_of_his_sessions_in_this_mode(self):
        from voice_line import page_state as P
        r = P.readiness(models="ready", there=True, call="c1", copy="up", pickup="reading", labels=P.ORCHESTRA_LABELS)
        self.assertEqual([s["label"] for s in r["steps"]], ["speech models", "your sessions", "call audio", "starting up",
                                                           "reading your sessions"])
        old = P.readiness(models="ready", there=True, call="c1", copy="up", pickup="reading")
        self.assertIn("reading the session", [s["label"] for s in old["steps"]])
