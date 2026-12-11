"""The line under the orb while work goes on (mdad 2026-12-11: a sound in a long silence, and nothing on screen to tell
thinking from a tool call): the talker's latest thinking, else nothing (the page then says "Thinking"); tool calls have
their own rows under the orb."""
import pathlib
import sys
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from voice_line import line as L  # noqa: E402


def stub(running=False):
    s = types.SimpleNamespace(tools=[], thinking_text="", thinking_at=-1e9)
    s.tools_running = lambda now=None: running
    s.note_thinking = types.MethodType(L.Line.note_thinking, s)
    s.activity = types.MethodType(L.Line.activity, s)
    return s


class ActivityLine(unittest.TestCase):
    def test_nothing_known_says_nothing(self):
        self.assertIsNone(stub().activity(100.0))

    def test_tool_calls_are_not_repeated_in_the_line_they_have_their_own_rows(self):
        # (on screen 2026-12-11 the tool's words showed twice under the orb: its row and this line)
        s = stub(running=True)
        s.tools.append({"id": 1, "kind": "read", "text": "Reading rtc.py", "seen": 99.0})
        self.assertIsNone(s.activity(100.0))
        s.note_thinking("weighing it up", now=99.5)
        self.assertEqual(s.activity(100.0), "Thinking: weighing it up")

    def test_otherwise_the_latest_thinking_ending_on_a_whole_word(self):
        s = stub()
        s.note_thinking("I should check the open pull requests, ", now=50.0)
        s.note_thinking("then whether the Mac runs main " * 4, now=51.0)
        a = s.activity(52.0)
        self.assertTrue(a.startswith("Thinking: …"))
        self.assertLessEqual(len(a), len("Thinking: …") + L.ACTIVITY_CHARS)
        self.assertNotIn("  ", a)
        self.assertIsNone(s.activity(51.0 + L.THINKING_FRESH_S + 0.1))

    def test_a_new_thought_after_a_pause_starts_fresh(self):
        s = stub()
        s.note_thinking("old idea", now=10.0)
        s.note_thinking("new idea", now=10.0 + L.THINKING_FRESH_S + 1)
        self.assertEqual(s.activity(10.0 + L.THINKING_FRESH_S + 2), "Thinking: new idea")


if __name__ == "__main__":
    unittest.main()
