"""The live way into a session an OpenCode TUI runs (ocserver.py: its local server found from its process), and the
messages kept on disk across a restart (orchestrator.py). With stand-ins: tests/fake_ocserver.py for the TUI's
server, the fake CLIs, stores written here. Run: python3 -m unittest discover -s tests -p 'test_orchestra_live_ways.py'"""
import json
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from orchestra_util import env_log, fake_bin, logged, wait  # noqa: E402
from test_orchestra_stores import CID, claude_rows, write_jsonl  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import ocserver  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402

SID = "ses_fakeopencodesession01"


class StandIn:
    """The platform layer as the orchestra sees it (system.py), for one stand-in TUI: its listening port, no children."""

    def __init__(self, pid, port):
        self.pid, self.port = pid, port

    def parents(self):
        return {}

    def listening_ports(self, pid):
        return [self.port] if pid == self.pid else []

    def processes(self):
        return [(self.pid, f"opencode -s {SID}")]


def on(platform):
    """Use a stand-in platform in ocserver for a with-block."""
    class _Ctx:
        def __enter__(self):
            self.old = ocserver._plat
            ocserver._plat = lambda: platform

        def __exit__(self, *a):
            ocserver._plat = self.old
    return _Ctx()


def start_server(d, locked=False):
    log = pathlib.Path(d) / "oc.log"
    p = subprocess.Popen([sys.executable, str(HERE / "fake_ocserver.py"), str(log), SID]
                         + (["locked"] if locked else []) + ["opencode", "-s", SID],
                         stdout=subprocess.PIPE, text=True)
    port = int(p.stdout.readline())
    return p, port, log


class TheServer(unittest.TestCase):
    def test_its_port_is_found_from_the_process_and_it_takes_a_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            p, port, log = start_server(d)
            ctx = on(StandIn(p.pid, port))
            ctx.__enter__()
            try:
                self.assertEqual(ocserver.ports(p.pid), [port])
                srv = ocserver.find(p.pid, SID)
                self.assertIsNotNone(srv)
                self.assertIsNone(ocserver.find(p.pid, "ses_not_there"))
                self.assertEqual(srv.prompt(SID, "run the tests"), (True, ""))
                self.assertEqual(srv.abort(SID), (True, ""))
                rows = [json.loads(x) for x in log.read_text().splitlines()]
                self.assertEqual(rows[0], {"path": f"/session/{SID}/prompt_async",
                                           "body": {"parts": [{"type": "text", "text": "run the tests"}]}})
                self.assertEqual(rows[1]["path"], f"/session/{SID}/abort")
            finally:
                ctx.__exit__()
                p.kill()
                p.wait()

    def test_a_server_with_a_password_is_not_used(self):
        with tempfile.TemporaryDirectory() as d:
            p, port, log = start_server(d, locked=True)
            try:
                with on(StandIn(p.pid, port)):
                    self.assertIsNone(ocserver.find(p.pid, SID))
            finally:
                p.kill()
                p.wait()


@unittest.skipUnless(sys.platform.startswith("linux"), "the real platform layer, on Linux")
class TheServerOnThisLinux(unittest.TestCase):
    def test_the_real_platform_finds_its_port(self):
        with tempfile.TemporaryDirectory() as d:
            p, port, log = start_server(d)
            try:
                self.assertIn(port, ocserver.ports(p.pid))
                self.assertIsNotNone(ocserver.find(p.pid, SID))
            finally:
                p.kill()
                p.wait()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.home = self.dir / "home"
        self.bins = fake_bin(self.dir / "bin")
        self.log = self.dir / "cli.log"
        env_log(self.log)
        self.updates, self.posts = [], []
        self.oc_rows = []

    def make(self):
        oc_rows = self.oc_rows
        stores = {"claude": S.ClaudeStore(self.home), "codex": S.CodexStore(self.home),
                  "opencode": S.OpenCodeStore(self.bins["opencode"], lambda argv, timeout=30: (
                      oc_rows if argv[1:3] == ["session", "list"] else
                      {"info": {"title": "t"}, "messages": [{"info": {"role": "assistant", "time": {"completed": 1}},
                                                             "parts": []}]})),
                  "agy": S.AgyStore(self.bins["agy"], lambda a, timeout=30: "", home=self.home)}
        return O.Orchestrator(self.dir / "state", stores=stores, adapters={c: C.adapter(c, self.bins[c]) for c in C.CLIS},
                              on_update=self.updates.append,
                              inbox_post=lambda sid, t, priority=None: (self.posts.append((sid, t)) or (True, "")),
                              typer=lambda pid: None)

    def tearDown(self):
        self.tmp.cleanup()


class OpenCodeTerminal(Base):
    def test_a_message_and_a_stop_go_through_the_tuis_own_server(self):
        p, port, log = start_server(self.dir)
        self.oc_rows[:] = [{"id": SID, "title": "Port the plan", "updated": time.time() * 1000, "directory": str(self.dir)}]
        o = self.make()
        o.oc_find = lambda pid, sid: ocserver.Server(port) if ocserver.Server(port).holds(sid) else None
        try:
            ans = o.call("send_message", {"session": f"opencode:{SID}", "text": "now add the tests"})
            self.assertIn("through its OpenCode server", ans)
            self.assertIn("stopped", o.call("stop_session", {"session": f"opencode:{SID}"}))
            paths = [json.loads(x)["path"] for x in log.read_text().splitlines()]
            self.assertEqual(paths, [f"/session/{SID}/prompt_async", f"/session/{SID}/abort"])
            self.assertEqual([x for x in logged(self.log) if "prompt" in x], [])       # (never resumed beside it)
        finally:
            o.close()
            p.kill()
            p.wait()

    def test_steer_and_commands_go_through_the_tuis_own_server(self):
        p, port, log = start_server(self.dir)
        self.oc_rows[:] = [{"id": SID, "title": "Port the plan", "updated": time.time() * 1000, "directory": str(self.dir)}]
        o = self.make()
        o.oc_find = lambda pid, sid: ocserver.Server(port) if ocserver.Server(port).holds(sid) else None
        try:
            self.assertIn("steered", o.call("send_message", {"session": f"opencode:{SID}", "text": "no, the other file",
                                                             "when": "steer"}))
            self.assertIn("through its OpenCode server", o.call("run_command", {"session": f"opencode:{SID}",
                                                                               "command": "init"}))
            rows = [json.loads(x) for x in log.read_text().splitlines()]
            self.assertEqual([r["path"] for r in rows], [f"/session/{SID}/abort", f"/session/{SID}/prompt_async",
                                                         f"/session/{SID}/command"])
            self.assertEqual(rows[2]["body"], {"command": "init", "arguments": ""})
            self.assertEqual([x for x in logged(self.log) if "prompt" in x], [])
        finally:
            o.close()
            p.kill()
            p.wait()


class PendingAcrossARestart(Base):
    def registry(self, pid):
        reg = self.home / ".claude/sessions"
        reg.mkdir(parents=True, exist_ok=True)
        (reg / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": CID, "kind": "interactive", "status": "busy",
                                                     "procStart": doors._proc_start(pid)}))

    def transcript(self, ended):
        write_jsonl(self.home / ".claude/projects/-w-app" / f"{CID}.jsonl", claude_rows(ended=ended))

    def test_messages_kept_from_before_a_restart_go_in_at_once_through_what_holds_the_session(self):
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            self.registry(holder.pid)
            self.transcript(ended=False)                        # (its turn runs: its CLI queues what comes)
            state = self.dir / "state"
            state.mkdir(parents=True)
            pending = state / "pending.json"
            pending.write_text(json.dumps({"waiting": {f"claude:{CID}": ["then the docs"]}}))
            o = self.make()                                     # (the line starts again)
            try:
                self.assertTrue(wait(lambda: self.posts, 10))
                self.assertEqual(self.posts, [(CID, "then the docs")])
                self.assertTrue(wait(lambda: not pending.exists(), 5))
                self.assertEqual([x for x in logged(self.log) if "prompt" in x], [])     # (never resumed beside it)
                o.call("send_message", {"session": f"claude:{CID}", "text": "and the tests", "when": "after_turn"})
                self.assertEqual(self.posts[-1], (CID, "and the tests"))     # (at once; nothing kept on disk)
                self.assertFalse(pending.exists())
            finally:
                o.close()
        finally:
            holder.kill()
            holder.wait()

    def test_a_queue_for_a_run_that_died_with_the_line_is_resumed_when_idle(self):
        self.transcript(ended=True)
        state = self.dir / "state"
        state.mkdir(parents=True)
        (state / "pending.json").write_text(json.dumps({"queue": {f"claude:{CID}": ["and the changelog"]}}))
        o = self.make()
        try:
            self.assertTrue(wait(lambda: any(x.get("prompt") == "and the changelog" for x in logged(self.log)), 15))
            run = [x for x in logged(self.log) if x.get("prompt") == "and the changelog"][0]
            self.assertEqual(run["argv"][run["argv"].index("--resume") + 1], CID)
        finally:
            o.close()


if __name__ == "__main__":
    unittest.main()
