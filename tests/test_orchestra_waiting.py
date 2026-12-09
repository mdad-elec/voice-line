"""A session waiting on the caller (waiting.py): seen in the index, digests and updates, answered on the caller's word.
Run: python3 -m unittest discover -s tests -p 'test_orchestra_waiting.py'"""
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
from test_orchestra_digest import H, NOW, caller, end, result, say, tool  # noqa: E402
from test_orchestra_stores import write_jsonl  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import index as ix  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import transcript as X  # noqa: E402
from voice_line.orchestra import waiting as W  # noqa: E402

ASKS = "44444444-aaaa-2222-3333-444444444444"
SCREEN = """Bash command
  rm -rf build
Do you want to proceed?
❯ 1. Yes
  2. Yes, and don't ask again for rm commands in /w/app
  3. No, and tell Claude what to do differently (esc)
"""


def evs_of(rows, tmp):
    p = pathlib.Path(tmp) / "x.jsonl"
    write_jsonl(p, rows)
    return X.events("claude", p, 0)


class Pending(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_question_and_a_plan_wait_at_once(self):
        q = evs_of([caller(NOW - 5, "pick"), tool(NOW - 4, "q1", "AskUserQuestion", {"questions": [
            {"question": "Which colour?", "options": [{"label": "Red"}, {"label": "Blue"}]}]})], self.tmp.name)
        w = W.pending(q, NOW, "bypassPermissions")
        self.assertEqual(w.kind, "question")
        self.assertIn("Which colour? (options: Red, Blue)", w.what)
        p = evs_of([caller(NOW - 5, "plan it"), tool(NOW - 4, "p1", "ExitPlanMode", {"plan": "1. do a"})], self.tmp.name)
        self.assertEqual(W.pending(p, NOW).kind, "plan")

    def test_the_clis_own_status_decides_before_the_silence(self):
        rows = [caller(NOW - 100, "build"), tool(NOW - 90, "b1", "Bash", {"command": "make all"})]
        evs = evs_of(rows, self.tmp.name)
        self.assertEqual(W.pending(evs, NOW, "", "waiting").kind, "permission")
        self.assertIsNone(W.pending(evs, NOW, "", "busy"))          # (it runs: no prompt)
        self.assertEqual(W.pending(evs, NOW, "").kind, "maybe-permission")
        self.assertIsNone(W.pending(evs, NOW, "bypassPermissions"))
        self.assertIsNone(W.pending(evs, NOW - 80, ""))             # (too fresh to tell)

    def test_an_instant_tool_left_open_is_a_permission_prompt(self):
        evs = evs_of([caller(NOW - 100, "fix"), tool(NOW - 90, "e1", "Edit", {"file_path": "/w/a.py"})], self.tmp.name)
        w = W.pending(evs, NOW, "default")
        self.assertEqual((w.kind, w.what), ("permission", "Edit /w/a.py"))
        done = evs_of([caller(NOW - 100, "fix"), tool(NOW - 90, "e1", "Edit", {"file_path": "/w/a.py"}),
                       result(NOW - 89, "e1", "ok")], self.tmp.name)
        self.assertIsNone(W.pending(done, NOW, "default"))

    def test_a_turn_that_ended_on_a_question(self):
        evs = evs_of([caller(NOW - 50, "status?"), say(NOW - 40, "Two tests fail. Should I fix them now?"),
                      end(NOW - 39)], self.tmp.name)
        self.assertEqual(W.asked_you(evs), "Should I fix them now?")

    def test_the_options_on_a_terminal_screen(self):
        opts = W.options(SCREEN)
        self.assertEqual([n for n, _l in opts], ["1", "2", "3"])
        self.assertEqual([W.choose(opts, d) for d in ("allow", "always", "deny")], ["1", "2", "3"])
        self.assertIsNone(W.choose(W.options("no prompt here"), "allow"))


class FakeTmux:
    def __init__(self, screen):
        self.shown, self.pressed, self.typed = screen, [], []

    def screen(self):
        return self.shown

    def press(self, *keys):
        self.pressed += keys
        return True, ""

    def type(self, text, paste=True):
        self.typed.append(text)
        return True, ""


class WithOrchestra(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.home = self.dir / "home"
        self.rec = self.home / ".claude/projects/-w-app" / f"{ASKS}.jsonl"
        write_jsonl(self.rec, [caller(NOW - 300, "pick a colour"), say(NOW - 290, "Let me ask."),
                               tool(NOW - 280, "q1", "AskUserQuestion", {"questions": [
                                   {"question": "Which colour?", "options": [{"label": "Red"}, {"label": "Blue"}]}]})])
        os.utime(self.rec, (NOW - 280, NOW - 280))
        self.bins = fake_bin(self.dir / "bin")
        self.log = self.dir / "cli.log"
        env_log(self.log)
        self.updates, self.clock, self.target = [], [NOW], None
        self.orch = O.Orchestrator(
            self.dir / "state", clis=("claude",), stores={"claude": S.ClaudeStore(self.home)},
            adapters={c: C.adapter(c, self.bins[c]) for c in C.CLIS}, on_update=self.updates.append,
            clock=lambda: self.clock[0], typer=lambda pid: self.target, inbox_post=lambda *a, **k: None)
        self.d = DG.Digester(self.orch, hours=24)
        self.orch.digester = self.d
        self.d.refresh()

    def tearDown(self):
        self.orch.close()
        self.tmp.cleanup()

    def test_a_waiting_terminal_session_in_the_index_digest_and_once_in_the_updates(self):
        h = self.orch.handle("claude", ASKS)
        self.orch._writers = lambda cli: {ASKS: S.Writer(4242, "terminal", "waiting", "registry")}
        self.assertIn("WAITING ON YOU: question", self.orch.index_text() if hasattr(self.orch, "index_text") else "")
        text = self.d.render(NOW - H, 4000)
        self.assertIn("WAITING ON YOU: waiting for your answer", text)
        self.assertIn("Which colour?", text)
        news = self.d.waits_news()
        self.assertEqual(len(news), 1)
        self.assertTrue(news[0].startswith(f"{h} is waiting for your answer"))
        self.assertEqual(self.d.waits_news(), [])

    def test_a_terminal_prompt_is_answered_in_its_tmux_pane_or_said_to_wait_there(self):
        h = self.orch.handle("claude", ASKS)
        self.orch._writers = lambda cli: {ASKS: S.Writer(4242, "terminal", "waiting", "registry")}
        with self.rec.open("a") as fh:
            fh.write(json.dumps(result(NOW - 200, "q1", "Blue")) + "\n")
            fh.write(json.dumps(tool(NOW - 100, "b1", "Bash", {"command": "rm -rf build"})) + "\n")
        os.utime(self.rec, (NOW - 100, NOW - 100))
        self.d.refresh()
        self.assertIn("cannot type into", self.orch.call("answer_prompt", {"session": h, "decision": "allow"}))
        self.target = FakeTmux(SCREEN)
        self.assertIn("answered", self.orch.call("answer_prompt", {"session": h, "decision": "deny",
                                                                    "text": "keep the build folder"}))
        self.assertEqual(self.target.pressed, ["3"])
        self.assertEqual(self.target.typed, ["keep the build folder"])

    def test_a_run_of_mine_holds_its_permission_prompt_until_the_caller_answers(self):
        self.clock[0] = __import__("time").time()
        self.orch.call("start_session", {"cli": "claude", "folder": str(self.dir), "prompt": "ask to touch a file"})
        self.assertTrue(wait(lambda: any("waiting for your permission" in u for u in self.updates)), self.updates)
        line = next(u for u in self.updates if "waiting for your permission" in u)
        self.assertIn("run «touch probe.txt» (Make a file)", line)
        key = next(iter(self.orch.runs))
        self.assertEqual(self.orch.waits_of(*key)[0].source, "run")
        h = self.orch.handle(*key)
        row = {"cli": key[0], "id": key[1], "name": "touch a file", "folder": str(self.dir), "last": self.clock[0],
               "state": "running", "model": "", "effort": ""}
        self.assertIn(f"{h} claude 1m running WAITING ON YOU: permission ", ix.line(self.orch, row))
        self.assertEqual(self.orch.call("answer_prompt", {"session": h, "decision": "always"}), f"answered {h}: always")
        self.assertTrue(wait(lambda: any("answered: allow" in u for u in self.updates)), self.updates)
        ans = [r["answer"] for r in logged(self.log) if "answer" in r]
        self.assertEqual(ans[-1]["response"]["behavior"], "allow")
        self.assertTrue(ans[-1]["response"]["updatedPermissions"])

    def test_a_run_of_mines_question_gets_the_callers_answer(self):
        self.orch.call("start_session", {"cli": "claude", "folder": str(self.dir), "prompt": "ask a question"})
        self.assertTrue(wait(lambda: any("waiting for your answer" in u for u in self.updates)), self.updates)
        h = self.orch.handle(*next(iter(self.orch.runs)))
        self.assertIn("needs the caller's answer", self.orch.call("answer_prompt", {"session": h, "decision": "answer"}))
        self.orch.call("answer_prompt", {"session": h, "decision": "answer", "text": "Blue"})
        self.assertTrue(wait(lambda: any('"Which one?": "Blue"' in u for u in self.updates)), self.updates)


class WhereItRuns(WithOrchestra):
    def test_a_start_says_where_it_runs_and_how_to_open_it_and_the_page_shows_it(self):
        rows = []
        self.orch.on_tool = lambda name, inp: rows.append((name, inp))
        said = self.orch.call("start_session", {"cli": "claude", "folder": str(self.dir), "prompt": "slow work"})
        self.assertTrue(wait(lambda: any(n == "mcp__sessions__where" for n, _i in rows)), rows)
        how, opener = self.orch.where(*next(iter(self.orch.runs)))
        self.assertTrue(how.startswith("in the background on this computer, with no window"))
        self.assertIn("claude --resume ", opener)
        where = [inp for name, inp in rows if name == "mcp__sessions__where"]
        self.assertEqual(len(where), 1)
        from voice_line import page_state as P
        kind, text = P.tool_line("mcp__sessions__where", where[0])
        self.assertIn("runs in the background", text)
        self.assertIn("open it: cd ", text)

    def test_a_terminal_session_is_said_to_take_it_in_its_terminal(self):
        self.orch._writers = lambda cli: {ASKS: S.Writer(4242, "terminal", "busy", "registry")}
        how, opener = self.orch.where("claude", ASKS)
        self.assertTrue(how.startswith("in its open terminal or app"))
        self.assertEqual(opener, "")


if __name__ == "__main__":
    unittest.main()
