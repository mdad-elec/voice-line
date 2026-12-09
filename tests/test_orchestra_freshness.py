"""Before one session's answer is relayed, the other sessions' newer work on its topic (freshness.py): the trading session
answers about restarting the halted live bot while another session has just hot-fixed that bot's exit sell.
Run: python3 -m unittest discover -s tests -p 'test_orchestra_freshness.py'"""
import json
import os
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from orchestra_util import fake_bin  # noqa: E402
from test_orchestra_digest import H, NOW, caller, end, result, say, tool  # noqa: E402
from test_orchestra_stores import write_jsonl  # noqa: E402
from voice_line.orchestra import clis as C  # noqa: E402
from voice_line.orchestra import digest as DG  # noqa: E402
from voice_line.orchestra import freshness as F  # noqa: E402
from voice_line.orchestra import orchestrator as O  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402

TRADE = "11111111-aaaa-2222-3333-444444444444"
HOTFIX = "22222222-aaaa-2222-3333-444444444444"
OTHER = "33333333-aaaa-2222-3333-444444444444"
ANSWER = ("The live taker bot halted on the stop rule. Restarting it is safe: the exit logic is unchanged since the "
          "review, so I can restart the taker bot whenever you say.")


def trading():
    return [caller(NOW - 6 * H, "Why did the live taker bot halt?"),
            say(NOW - 6 * H + 30, "It hit the daily stop rule on the taker bot."), end(NOW - 6 * H + 31),
            caller(NOW - 10 * 60, "Can we restart the halted live taker bot?"),
            say(NOW - 10 * 60 + 40, ANSWER), end(NOW - 10 * 60 + 41)]


def hotfix():
    return [caller(NOW - 2 * H, "The live taker bot's exit sell is selling at the wrong price, hotfix it"),
            tool(NOW - 2 * H + 60, "h1", "Edit", {"file_path": "/w/bot/exit_sell.py", "old_string": "a", "new_string": "b"}),
            result(NOW - 2 * H + 61, "h1", "ok"),
            tool(NOW - 2 * H + 90, "h2", "Bash", {"command": "git commit -am 'Hotfix exit-sell price on the live taker bot'"}),
            result(NOW - 2 * H + 91, "h2", "[main 9f9f9f] Hotfix exit-sell price"),
            tool(NOW - 2 * H + 120, "h3", "Bash", {"command": "launchctl kickstart -k gui/501/taker-bot",
                                                   "description": "Restart the taker bot with the exit-sell hotfix"}),
            result(NOW - 2 * H + 121, "h3", "ok"),
            say(NOW - 2 * H + 130, "Exit-sell hotfix is deployed on the live taker bot; the bot is halted until you restart it."),
            end(NOW - 2 * H + 131)]


def unrelated():
    return [caller(NOW - 3 * H, "Make the landing page hero darker"),
            tool(NOW - 3 * H + 20, "u1", "Bash", {"command": "git commit -am 'Darker hero on the landing page'"}),
            result(NOW - 3 * H + 21, "u1", "[main 1] Darker hero"), say(NOW - 3 * H + 30, "Done, the hero is darker."),
            end(NOW - 3 * H + 31)]


class Freshness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.home = self.dir / "home"
        self.recs = {}
        for sid, rows, folder in ((TRADE, trading(), "-w-trade"), (HOTFIX, hotfix(), "-w-bot"),
                                  (OTHER, unrelated(), "-w-site")):
            p = self.home / ".claude/projects" / folder / f"{sid}.jsonl"
            write_jsonl(p, rows)
            last = max(json_at(r) for r in rows)
            os.utime(p, (last, last))
            self.recs[sid] = p
        bins = fake_bin(self.dir / "bin")
        self.updates = []
        self.clock = [NOW]
        self.orch = O.Orchestrator(
            self.dir / "state", clis=("claude",), stores={"claude": S.ClaudeStore(self.home)},
            adapters={c: C.adapter(c, bins[c]) for c in C.CLIS}, clock=lambda: self.clock[0],
            on_update=self.updates.append)
        self.d = DG.Digester(self.orch, hours=24)
        self.orch.digester = self.d
        self.d.refresh()
        self.trade, self.fix, self.other = (("claude", s) for s in (TRADE, HOTFIX, OTHER))

    def tearDown(self):
        self.orch.close()
        self.tmp.cleanup()

    def test_the_hotfix_elsewhere_is_found_and_marked_unknown_to_the_answering_session(self):
        fs = F.check(self.d, ANSWER, self.trade, NOW - 10 * 60 + 40)
        self.assertTrue(fs)
        self.assertTrue(all(f.key == self.fix for f in fs), [(f.key, f.what) for f in fs])
        self.assertTrue(any("Hotfix exit-sell" in f.what for f in fs))
        self.assertTrue(all(f.unknown and not f.newer for f in fs))
        text = F.render(self.orch, fs, self.trade, NOW - 10 * 60 + 40)
        self.assertIn(f"not known to {self.orch.handle(*self.trade)}", text)
        self.assertIn("do not relay the answer as current", text)

    def test_unrelated_work_and_the_answering_session_itself_are_left_out(self):
        fs = F.check(self.d, ANSWER, self.trade)
        keys = {f.key for f in fs}
        self.assertNotIn(self.other, keys)
        self.assertNotIn(self.trade, keys)
        self.assertEqual(F.check(self.d, "the weather in Paris tomorrow", self.trade), [])

    def test_work_the_answering_session_already_knows_is_not_flagged_as_unknown(self):
        with self.recs[TRADE].open("a") as fh:
            for r in [caller(NOW - 60, "Note: the exit-sell hotfix price fix is deployed on the taker bot"),
                      say(NOW - 50, "Understood, the exit-sell hotfix is in."), end(NOW - 49)]:
                fh.write(json.dumps(r) + "\n")
        os.utime(self.recs[TRADE], (NOW - 49, NOW - 49))
        self.d.refresh()
        fs = F.check(self.d, ANSWER, self.trade, NOW - 10 * 60 + 40)
        self.assertTrue(fs)
        self.assertFalse(any(f.unknown for f in fs if "commit" in f.what), [(f.what, f.sig) for f in fs])

    def test_check_topic_tool_and_newer_work_after_the_answer(self):
        text = self.orch.call("check_topic", {"topic": "restart the halted live taker bot",
                                              "session": self.orch.handle(*self.trade), "at": "3h"})
        self.assertIn("NEWER than the answer", text)
        self.assertIn("exit-sell", text)

    def test_an_answer_coming_back_gets_one_freshness_update_once(self):
        self.orch._freshness(self.trade, ANSWER)
        self.orch._freshness(self.trade, ANSWER)
        notes = [u for u in self.updates if u.startswith("(freshness)")]
        self.assertEqual(len(notes), 1, self.updates)
        self.assertIn(self.orch.handle(*self.fix), notes[0])
        self.assertIn("check_topic", notes[0])

    def test_a_terminal_sessions_answer_in_the_watch_gets_the_note(self):
        self.d.start_call()
        with self.recs[TRADE].open("a") as fh:
            for r in [caller(NOW + 5, "And restart the live taker bot now?"), say(NOW + 20, ANSWER), end(NOW + 21)]:
                fh.write(json.dumps(r) + "\n")
        os.utime(self.recs[TRADE], (NOW + 21, NOW + 21))
        self.clock[0] = NOW + 30
        got = self.d.watch()
        self.assertTrue(any(g.startswith("(freshness)") and "exit-sell" in g.lower() for g in got), got)

    def test_the_check_shows_on_the_call_page(self):
        from voice_line import page_state as P
        self.assertEqual(P.tool_line("mcp__sessions__check_topic", {"topic": "restart the live taker bot"}),
                         ("session-list", "Checking other work on: restart the live taker bot"))


def json_at(r):
    import calendar
    import time as _t
    return calendar.timegm(_t.strptime(r["timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))


if __name__ == "__main__":
    unittest.main()
