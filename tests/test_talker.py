"""The fork talker, step 1 (2026-11-28): A the fork process, B the caller's words to it, C its text to speech,
D the call transcript, E the flag. With a stand-in fork (tests/fake_fork.py) and a stand-in working session (door.FileDoor).
Run: python3 -m unittest discover -s tests -p 'test_talker.py'"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from voice_line import call_record  # noqa: E402
from voice_line import core as C  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line import line as runtime  # noqa: E402
from voice_line import record as records  # noqa: E402
from voice_line.providers import claude  # noqa: E402

FAKE = [sys.executable, str(HERE / "fake_fork.py")]


def wait(cond, secs=5.0):
    t0 = time.monotonic()
    while not cond() and time.monotonic() - t0 < secs:
        time.sleep(0.01)
    return cond()


class Fork_process(unittest.TestCase):
    def setUp(self):
        self.said, self.ends = [], []
        self.t = claude.ForkTalker(FAKE, on_sentence=self.said.append, on_turn_end=self.ends.append)
        self.t.start()

    def tearDown(self):
        self.t.stop()

    def test_the_reply_comes_sentence_by_sentence(self):
        # (sent at once, before the fork's start-up results: those are not the end of this turn)
        self.t.send("hello there")
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual(self.said, ["I heard you.", "Here is my answer."])

    def test_the_opening_line_is_spoken_before_a_slow_tool_not_after_it(self):
        # (mdad 2026-12-09: "Let me check." came out only after the tool, glued to the status: a block's last sentence has no
        # space after its full stop, so it waited in the splitter for the next block's text)
        at = []
        self.t.speech.on_sentence = lambda s: (self.said.append(s), at.append(time.monotonic()))
        self.t.send("checkfirst please")
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual(self.said, ["Let me check.", "Two sessions are running."])
        self.assertGreater(at[1] - at[0], 0.8)          # (the first was said before the 1 s tool ran, not with the answer)

    def test_a_tool_call_before_any_word_is_acknowledged_while_it_runs_and_not_again_after(self):
        # (mdad 2026-12-11: "on it" came only after the work, together with the result)
        at = []
        self.t._say_sentence = lambda s: (self.said.append(s), at.append(time.monotonic()))
        self.t.send("toolnow please")
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual(self.said, ["On it.", "I sent that to the build."])
        self.assertGreater(at[1] - at[0], 0.8)      # (said as the tool started, not with the result a second later)

    def test_the_thinking_is_passed_on_and_never_spoken(self):
        thought = []
        self.t.on_thinking = thought.append
        self.t.send("thinksfirst please")
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual("".join(thought), "I should read the open pull requests first.")
        self.assertEqual(self.said, ["I heard you.", "Here is my answer."])

    def test_a_turn_with_no_text_says_nothing(self):
        self.t.send("stay silent please")
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual(self.said, [])

    def test_interrupt_stops_the_turn_and_the_next_message_is_answered(self):
        self.t.send("a long one")
        self.assertTrue(wait(lambda: len(self.said) >= 2))
        self.t.interrupt()
        self.assertTrue(wait(lambda: self.ends))
        self.assertEqual(self.ends[-1], "interrupted")
        n = len(self.said)
        self.t.send("hello again")
        self.assertTrue(wait(lambda: len(self.ends) == 2))
        self.assertEqual(self.said[n:], ["I heard you.", "Here is my answer."])

    def test_the_command_line_always_forks(self):
        cmd = claude.fork_command("abc", model="claude-haiku-5-5", prompt_file=None)
        self.assertIn("--fork-session", cmd)
        self.assertEqual(cmd[cmd.index("--resume") + 1], "abc")

    def test_the_fork_has_exactly_the_read_tools_and_no_mcp_server(self):
        cmd = claude.fork_command("abc", model="m")
        self.assertEqual(cmd[cmd.index("--tools") + 1].split(","), ["Read", "Grep", "Glob", "WebSearch", "WebFetch"])
        self.assertEqual(cmd[cmd.index("--allowedTools") + 1].split(","), ["Read", "Grep", "Glob", "WebSearch", "WebFetch"])
        self.assertIn("--strict-mcp-config", cmd)
        self.assertEqual(json.loads(cmd[cmd.index("--mcp-config") + 1]), {"mcpServers": {}})
        self.assertNotIn("flag_session", " ".join(cmd))

    def test_the_prompt_goes_with_the_snapshot_off(self):
        # (with the default snapshot a resumed fork sends its parent's recorded prompt: the appended text never arrives)
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "prompt.md"
            p.write_text("# I am on a phone call now\n")
            cmd = claude.fork_command("abc", model="m", prompt_file=p)
        self.assertEqual(cmd[cmd.index("--system-prompt-snapshot") + 1], "off")
        self.assertEqual(cmd[cmd.index("--append-system-prompt") + 1], "# I am on a phone call now\n")
        self.assertEqual(cmd.count("--system-prompt-snapshot"), 1)
        self.assertIn("--fork-session", cmd)


class Call_record(unittest.TestCase):
    def test_plain_lines_numbered_append_only(self):
        with tempfile.TemporaryDirectory() as d:
            r = call_record.CallRecord(pathlib.Path(d) / "call.txt")
            self.assertEqual(r.add("call", "started"), 1)
            self.assertEqual(r.add("caller", "check the backups"), 2)
            self.assertEqual(r.lines, 2)
            text = (pathlib.Path(d) / "call.txt").read_text().splitlines()
            self.assertTrue(text[1].endswith("caller: check the backups"), text)


class Mouth:
    """Plays every sentence at once (the core's PiecePlaying / PiecePlayed)."""

    def __init__(self):
        self.line, self.said = None, []

    def say(self, e):
        self.said.append(e.text)
        self.line.feed(C.PiecePlaying(e.pid))
        self.line.feed(C.PiecePlayed(e.pid))

    def close(self, turn):
        pass

    def cut(self):
        pass

    def pause(self):
        pass

    def resume(self):
        pass

    def duck(self, on):
        pass


class End_to_end(unittest.TestCase):
    def test_caller_speaks_the_fork_answers_aloud_a_flag_reaches_the_session_and_the_transcript_is_right(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            door = doors.FileDoor(d / "door")
            line = runtime.Line(runtime.Transcript(d / "thread.jsonl"), door, records.Follower(door.record),
                               talker=claude.TalkerConfig(command=lambda call: FAKE, calls_dir=d / "calls"))
            mouth = Mouth()
            mouth.line, line.mouth = line, mouth
            line.boot()
            line.feed(C.CallStart("c1"))
            line.feed(C.CallerTurnEnd("hello, what is going on", evidence={"lexical_uncertain": False}))
            self.assertTrue(wait(lambda: (line.pump(), mouth.said[-2:])[1] == ["I heard you.", "Here is my answer."]), mouth.said)
            line.feed(C.CallerTurnEnd("please flag this to the work", evidence={"lexical_uncertain": False}))
            self.assertTrue(wait(lambda: (line.pump(), any("· do · read " in t for t in door.posted()))[1]))
            line.feed(C.CallEnd("the caller hung up"))
            posts = door.posted()
            self.assertTrue(posts[0].startswith("[my phone call c1 · started ·"), posts)
            self.assertTrue(posts[-1].startswith("[my phone call c1 · ended ·"), posts)
            self.assertFalse(any("hello" in t or "flag this" in t for t in posts), "no words of the call in the session")
            path = next(d.glob("calls/*.txt"))
            text = path.read_text()
            for piece in ("I heard: hello, what is going on", "I said: I heard you.", "flag raised: do", "call: ended"):
                self.assertIn(piece, text)


if __name__ == "__main__":
    unittest.main()
