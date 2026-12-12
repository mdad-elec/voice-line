"""The 2026-12-12 redesign: configurable limits (tuning), live state cards, the call's working memory and the fresh check
before speaking, runs that outlive a restart (spool + adopt), and the packaged prompt choice."""
import json
import os
import pathlib
import sys
import tempfile
import time
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from orchestra_util import env_log, fake_bin, wait  # noqa: E402
import test_orchestra_digest as TD  # noqa: E402
from test_orchestra_digest import NOW, caller, end, iso, say, tool  # noqa: E402
from test_orchestra_stores import CID, write_jsonl  # noqa: E402
from voice_line import config as CFG  # noqa: E402
from voice_line.orchestra import cards as CD  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import runs as R  # noqa: E402
from voice_line.orchestra import search as SR  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402
from voice_line.orchestra import talker as T  # noqa: E402
from voice_line.orchestra import transcript as X  # noqa: E402
from voice_line.orchestra import tuning  # noqa: E402
from voice_line.orchestra.tools_schema import TOOLS  # noqa: E402

H = 3600


class Tuning(unittest.TestCase):
    NAMES = [(DG, "READ_MAX_CHARS"), (DG, "STALL_S"), (DG, "RESULT_CUT"), (DG, "TURN_CUT"), (SR, "MAX_HITS"),
             (SR, "SINCE"), (CD, "ITEMS"), (O, "ACTIVE_TURNS"), (O, "DESK_WAIT_S"), (S, "TEXT_CUT"), (X, "RUNNING_FRESH_S")]

    def setUp(self):
        self.saved = [(m, n, getattr(m, n)) for m, n in self.NAMES]

    def tearDown(self):
        for m, n, v in self.saved:
            setattr(m, n, v)

    def test_every_limit_comes_from_the_configuration(self):
        cfg = CFG.build({}, env={})
        cfg.limits.read_max_chars = 0              # (0: no limit)
        cfg.limits.stall_s = 120.0
        cfg.limits.search_max = 40
        cfg.limits.search_since = "5d"
        cfg.limits.card_items = 3
        cfg.limits.result_cut = 999
        cfg.orchestra.window_wait_s = 7.0
        out = tuning.apply(cfg)
        self.assertGreaterEqual(DG.READ_MAX_CHARS, 10 ** 9)
        self.assertEqual((DG.STALL_S, X.RUNNING_FRESH_S), (120.0, 120.0))
        self.assertEqual((SR.MAX_HITS, SR.SINCE, CD.ITEMS, DG.RESULT_CUT, O.DESK_WAIT_S), (40, "5d", 3, 999, 7.0))
        self.assertEqual(out["search.MAX_HITS"], 40)

    def test_the_defaults_keep_the_old_values(self):
        tuning.apply(CFG.build({}, env={}))
        self.assertEqual((DG.READ_MAX_CHARS, DG.STALL_S, SR.MAX_HITS, DG.RESULT_CUT, DG.TURN_CUT), (16000, 900.0, 25, 300, 4000))

    def test_the_new_tools_are_offered(self):
        for name in ("read_cards", "remember", "recall", "session_screen", "press_keys"):
            self.assertIn(name, TOOLS)
            self.assertTrue(hasattr(O.Orchestrator, "t_" + name))
        self.assertIn("chars", TOOLS["read_session"]["properties"])

    def test_the_prompt_file_setting(self):
        self.assertIsNone(T.prompt_path(""))
        self.assertEqual(T.prompt_path("orchestra-v2.md"), T.PROMPT.parent / "orchestra-v2.md")
        self.assertTrue(T.prompt_path("orchestra-v2.md").exists())
        self.assertEqual(T.prompt_path("/x/y.md"), pathlib.Path("/x/y.md"))
        self.assertIn("DRAFT", (T.PROMPT.parent / "orchestra-v2.md").read_text())

    def test_a_packaged_prompt_resolved_against_the_config_folder_is_still_found(self):
        self.assertEqual(T.prompt_path("/no/such/config/folder/orchestra-v2.md"), T.PROMPT.parent / "orchestra-v2.md")

    def test_a_card_dates_another_days_times_and_counts_only_real_sends(self):
        day = 86400
        self.assertEqual(CD._at(NOW, NOW), f"[{X.hm(NOW)}]")
        self.assertRegex(CD._at(NOW - day, NOW), r"^\[\d\d-\d\d \d\d:\d\dZ?\]$")
        tool = lambda cmd: {"k": "tool", "cmd": cmd, "what": "", "name": "Bash"}
        self.assertIsNone(CD._sent(tool("rm -f a.js && echo 'no Telegram goes out'")))
        self.assertEqual(CD._sent(tool('openclaw message send --channel telegram --message "Deploy done"')), "Deploy done")
        self.assertTrue(CD._sent(tool("curl -s https://api.telegram.org/bot123:abc/sendMessage -d text=hi")))
        self.assertIsNone(CD._sent(tool('git commit -m "only real sends (openclaw message send, the Bot API)"')))
        self.assertIsNone(CD._sent(tool("cat > t.py <<'EOF'\nx = 'openclaw message send --message hi'\nEOF")))
        self.assertEqual(CD._sent(tool('cd /w && /opt/bin/openclaw message send --message "ok"')), "ok")
        self.assertIsNone(CD._sent(tool("cd /w && openclaw message send --help 2>&1 | head -30")))


class CardsAndMemory(unittest.TestCase):
    tearDown = TD.WithStores.tearDown

    def setUp(self):
        TD.WithStores.setUp(self)
        self.d.refresh()
        self.orch.digester = self.d
        self.cards = CD.Cards(self.d, self.orch, self.dir / "cards")
        self.orch.cards = self.cards

    def test_a_card_says_where_the_work_stands_each_line_with_its_time(self):
        c = self.cards.card(("claude", CID), NOW)
        self.assertIn("doing now: running for 10 min", c)
        self.assertIn("goal: «Fix the login redirect»", c)
        self.assertIn("last asked: «and the logout too»", c)
        self.assertIn("last write: pr gh pr create --title 'Fix login redirect'", c)
        self.assertIn("recent:", c)
        for ln in c.splitlines()[1:]:
            if ln != "recent:":
                self.assertRegex(ln.strip(), r"^\[\d\d:\d\dZ?\]")

    def test_cards_are_written_private_and_a_superseded_verdict_is_marked(self):
        n = self.cards.write(NOW)
        self.assertGreaterEqual(n, 2)
        files = list((self.dir / "cards").glob("*.md"))
        self.assertEqual(len(files), n)
        self.assertEqual(oct((self.dir / "cards").stat().st_mode & 0o777), "0o700")
        self.assertEqual(oct(files[0].stat().st_mode & 0o777), "0o600")
        fake = types.SimpleNamespace(events=lambda k: [], meta=lambda k: None, keys=lambda: [])
        self.assertIsNone(CD.Cards(fake, self.orch).card(("claude", "nope"), NOW))

    def test_read_cards_marks_the_read_and_the_fresh_check_tells_a_newer_write(self):
        self.orch.call_start()
        self.assertEqual(self.orch.fresh_check(), "")
        text = self.orch.t_read_cards(f"claude:{CID}")
        self.assertIn("doing now", text)
        key = ("claude", CID)
        self.assertEqual(self.orch.wm_read[key], NOW)
        self.assertEqual(self.orch.fresh_check(), "")           # (nothing written since)
        self.orch.wm_read[key] = NOW - 2 * H                    # (read long ago: it wrote since)
        note = self.orch.fresh_check()
        self.assertIn("fresh check", note)
        self.assertIn(self.orch.handle(*key), note)
        self.assertEqual(self.orch.fresh_check(), "")           # (told once per newer write)
        self.orch.verify_on = False
        self.orch.wm_told.clear()
        self.assertEqual(self.orch.fresh_check(), "")

    def test_remember_and_recall_for_this_call_only(self):
        self.orch.call_start()
        self.assertIn("kept (1", self.orch.t_remember("promised to check the deploy at 14:00"))
        self.orch.t_read_session(f"claude:{CID}", turns=1)
        r = self.orch.t_recall()
        self.assertIn("promised to check the deploy", r)
        self.assertIn(self.orch.handle("claude", CID) + " read at", r)
        self.orch.call_start()
        self.assertIn("nothing yet", self.orch.t_recall())
        self.orch.memory_on = False
        self.assertIn("off", self.orch.t_remember("x"))

    def test_the_seed_can_carry_the_cards(self):
        text = T.seed(self.orch, since=NOW - 4 * H, digester=self.d, cards=self.cards)
        self.assertIn("their state cards", text)
        self.assertIn("goal: «Fix the login redirect»", text)
        self.assertIn("## New since the last call you heard", text)
        plain = T.seed(self.orch, since=NOW - 4 * H, digester=self.d)
        self.assertIn("what each did since the last call", plain)

    def test_a_read_with_no_limit_cuts_nothing(self):
        long = "y" * 5000
        rec = self.home / ".claude/projects/-w-long" / "bbbbbbbb-1111-2222-3333-444444444444.jsonl"
        write_jsonl(rec, [caller(NOW - 300, "go"), tool(NOW - 290, "t1", "Bash", {"command": "cat big"}),
                          {"type": "user", "timestamp": iso(NOW - 280), "message": {"role": "user", "content": [
                              {"type": "tool_result", "tool_use_id": "t1", "content": long}]}},
                          say(NOW - 270, "done"), end(NOW - 269)])
        os.utime(rec, (NOW - 269, NOW - 269))
        ref = "claude:bbbbbbbb-1111-2222-3333-444444444444"
        cut = self.orch.t_read_session(ref, full=True)
        whole = self.orch.t_read_session(ref, full=True, chars=0)
        self.assertNotIn(long, cut)
        self.assertIn(long, whole)


class Adoption(unittest.TestCase):
    """A run of mine outlives the line: it writes to spool files; the next start follows it on and tells its end."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.bins = fake_bin(self.dir / "bin")
        env_log(self.dir / "cli.log")
        self.home = self.dir / "home"
        (self.home / ".claude/projects").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def orch(self, updates):
        o = O.Orchestrator(self.dir / "state", clis=("claude",), stores={"claude": S.ClaudeStore(self.home)},
                           adapters={"claude": C.adapter("claude", self.bins["claude"])}, on_update=updates.append)
        o.adopt_runs = True
        return o

    def test_a_restart_picks_the_run_back_up_and_tells_its_end(self):
        first = []
        o1 = self.orch(first)
        a = o1.adapters["claude"]
        run = o1._launch("claude", "s-adopt", a.resume_argv("s-adopt", "slow", C.Settings()), str(self.dir), "slow",
                         C.Settings())
        self.assertTrue(wait(lambda: any("Bash" in u or "s-adopt" in str(o1.runs) for u in first) or run.tools, 10))
        reg = json.loads((self.dir / "state" / "runs.json").read_text())
        self.assertEqual([(e["cli"], e["sid"]) for e in reg], [("claude", "s-adopt")])
        self.assertEqual(oct((self.dir / "state" / "runs.json").stat().st_mode & 0o777), "0o600")
        # the line dies: its reader stops, its stdin closes; the process goes on writing to its spool file
        o1.close()
        self.assertTrue(run.alive)
        run.on_event = lambda r, e: None
        run._release()                      # (the dead line's lock goes with it)
        run._close_stdin()                  # (and its end of the run's input: the CLI finishes its turn, then exits)
        second = []
        o2 = self.orch(second)
        self.assertEqual(o2.adopt(), 1)
        self.assertIn(("claude", "s-adopt"), o2.runs)
        self.assertIn(run.pid, o2._own_pids())
        self.assertTrue(any("restarted while it worked" in u for u in second))
        said = o2._send_message("claude:s-adopt", "and then this")
        self.assertIn("next one", said)
        self.assertTrue(wait(lambda: ("claude", "s-adopt") not in o2.runs, 40))
        self.assertTrue(any("finished its turn" in u and "picked back up" in u for u in second), second)
        self.assertTrue(wait(lambda: json.loads((self.dir / "state" / "runs.json").read_text()) == [], 5))
        self.assertFalse(run.out_path.exists())
        o2.close()

    def test_a_run_that_ended_while_the_line_was_down_is_told(self):
        spool = self.dir / "state" / "spool"
        spool.mkdir(parents=True)
        out = spool / "claude-x.out"
        out.write_text("\n".join(json.dumps(x) for x in (
            {"type": "system", "subtype": "init", "session_id": "s-dead"},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Verdict: GO"}]}},
            {"type": "result", "subtype": "success", "is_error": False, "result": "Verdict: GO"})) + "\n")
        (self.dir / "state" / "runs.json").write_text(json.dumps([
            {"cli": "claude", "sid": "s-dead", "pid": 999999, "exe": "claude", "out": str(out), "err": "", "cwd": "",
             "prompt": "review", "started": time.time()}]))
        ups = []
        o = self.orch(ups)
        self.assertEqual(o.adopt(), 0)
        self.assertTrue(wait(lambda: any("WITH A RESULT" in u for u in ups), 5), ups)
        self.assertFalse(out.exists())
        self.assertEqual(json.loads((self.dir / "state" / "runs.json").read_text()), [])
        o.close()

    def test_without_adoption_the_line_stops_its_runs(self):
        o = self.orch([])
        o.adopt_runs = False
        a = o.adapters["claude"]
        run = o._launch("claude", "s-stop", a.resume_argv("s-stop", "slow", C.Settings()), str(self.dir), "slow",
                        C.Settings())
        self.assertIsNone(run.out_path)
        self.assertTrue(wait(lambda: run.tools, 10))
        o.close()
        self.assertTrue(run.done.wait(15))

    def test_pid_alive_checks_the_program(self):
        self.assertTrue(R.pid_alive(os.getpid()))
        self.assertTrue(R.pid_alive(os.getpid(), "python"))
        self.assertFalse(R.pid_alive(os.getpid(), "certainly-not-this-program"))
        self.assertFalse(R.pid_alive(0))


if __name__ == "__main__":
    unittest.main()
