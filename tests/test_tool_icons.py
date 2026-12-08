"""Tool calls under the orb: every tool (the talker's own sessions tools and the CLIs' tools) maps to a kind with its own
icon on the page, and the talker's tools name the session they act on by its title.
Run: python3 -m unittest discover -s tests -p 'test_tool_icons.py'"""
import json
import pathlib
import re
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
from voice_line import page_state as P  # noqa: E402

PAGE = (HERE.parent / "voice_line" / "web" / "page.html").read_text()
TITLES = {"c1": "Orchestrator B", "x3": "Add the rate limit to the public API and document every limit in the README"}


def line(name, inp):
    return P.tool_lines(name, inp, TITLES.get)[0]


class Mapping(unittest.TestCase):
    def test_the_talkers_own_tools_name_the_session_by_its_title(self):
        self.assertEqual(line("mcp__sessions__read_session", {"session": "c1"}), ("session-read", "Reading Orchestrator B"))
        self.assertEqual(line("mcp__sessions__send_message", {"session": "c1", "text": "go on"}),
                         ("session-send", "Sending to Orchestrator B"))
        self.assertEqual(line("mcp__sessions__stop_session", {"session": "c1"}), ("session-stop", "Stopping Orchestrator B"))
        self.assertEqual(line("mcp__sessions__fork_session", {"session": "c1", "prompt": "p"}),
                         ("session-fork", "Forking Orchestrator B"))
        self.assertEqual(line("mcp__sessions__set_model", {"session": "c1", "model": "opus"}),
                         ("session-settings", "Model of Orchestrator B: opus"))
        self.assertEqual(line("mcp__sessions__set_effort", {"session": "c1", "effort": "high"})[0], "session-settings")
        self.assertEqual(line("mcp__sessions__start_session", {"cli": "codex", "folder": "/w/api", "prompt": "p"}),
                         ("session-start", "Starting Codex in api"))
        self.assertEqual(line("mcp__sessions__list_sessions", {"query": "login"}), ("session-list", "Listing sessions: login"))
        self.assertEqual(line("mcp__sessions__list_models", {"cli": "claude"}), ("models", "Models of Claude Code"))

    def test_a_long_title_is_shortened_and_an_unknown_session_named_as_given(self):
        kind, text = line("mcp__sessions__read_session", {"session": "x3"})
        self.assertTrue(text.startswith("Reading Add the rate limit"))
        self.assertTrue(text.endswith("…"))
        self.assertLessEqual(len(text), len("Reading ") + 48)
        self.assertEqual(line("mcp__sessions__read_session", {"session": "o9"}), ("session-read", "Reading o9"))
        self.assertEqual(P.tool_lines("mcp__sessions__read_session", {"session": "c1"})[0], ("session-read", "Reading c1"))

    def test_the_clis_tools(self):
        self.assertEqual(line("Bash", {"command": "pytest -q"}), ("shell", "pytest -q"))
        self.assertEqual(line("Bash", {"command": "git commit -m 'x'"})[0], "git")
        self.assertEqual(line("Bash", {"command": "gh pr create --fill"})[0], "git")
        self.assertEqual(line("Read", {"file_path": "/w/a.py"})[0], "read")
        self.assertEqual(line("Edit", {"file_path": "/w/a.py"})[0], "edit")
        self.assertEqual(line("Write", {"file_path": "/w/a.py"})[0], "edit")
        self.assertEqual(line("apply_patch", {"input": "*** Update File: a.py"})[0], "edit")
        self.assertEqual(line("Grep", {"pattern": "TODO"})[0], "search")
        self.assertEqual(line("WebFetch", {"url": "https://example.invalid"})[0], "web")
        self.assertEqual(line("WebSearch", {"query": "q"})[0], "web")
        self.assertEqual(line("Agent", {"description": "Review the diff"}), ("agent", "Review the diff"))
        self.assertEqual(line("spawn_agent", {"task_name": "check_limits"}), ("agent", "check_limits"))
        self.assertEqual(line("exec_command", {"cmd": "ls -la"})[0], "shell")
        self.assertEqual(line("SomethingNew", {"x": "y"})[0], "other")


class Icons(unittest.TestCase):
    def test_every_kind_has_its_own_inline_icon(self):
        block = PAGE[PAGE.index("var TOOL_ICON = {"):PAGE.index("};", PAGE.index("var TOOL_ICON = {"))]
        keys = re.findall(r"^\s*'?([a-z-]+)'?\s*:\s*'<", block, re.M)
        self.assertEqual(set(keys), set(P.KINDS))
        bodies = re.findall(r":\s*'(<[^']+)'", block)
        self.assertEqual(len(bodies), len(set(bodies)))         # (no two kinds share an icon)
        self.assertNotIn('<rect x="6" y="6" width="12" height="12" rx="2"/>', block)   # (the old generic square)
        self.assertNotRegex(block, r"https?://")                # (inline, no icon CDN)
        self.assertIn('stroke="currentColor"', PAGE[PAGE.index("function drawTools"):][:1200])   # (follows light/dark)


class TheLine(unittest.TestCase):
    def test_the_line_names_the_session_through_its_talker_config(self):
        import tempfile
        from voice_line import line as runtime
        from voice_line import record as records
        from voice_line.orchestra import talker as T
        from voice_line.providers import claude
        with tempfile.TemporaryDirectory() as d:
            door = T.NoDoor()
            ln = runtime.Line(runtime.Transcript(pathlib.Path(d) / "thread.jsonl"), door, records.Follower(door.record),
                              talker=claude.TalkerConfig(command=lambda call: [], calls_dir=pathlib.Path(d) / "calls",
                                                         show_own_tools=True, session_title=TITLES.get))
            ln.add_tool("mcp__sessions__send_message", {"session": "c1", "text": json.dumps("x")})
            ln._take_inbox()
            self.assertEqual([(t["kind"], t["text"]) for t in ln.tools], [("session-send", "Sending to Orchestrator B")])


class AfterARestart(unittest.TestCase):
    def test_a_hello_forgets_the_rows_seen_before_so_restarted_ids_show(self):
        # Row ids start again at 1 when the line restarts; a page left open across the restart had seen those ids an hour
        # earlier, took the new rows for old ones and never showed them (2026-12-07). Every hello (each socket open) resets.
        hello = PAGE[PAGE.index("if (j.type === 'hello')"):PAGE.index("} else if (j.type === 'ready')")]
        self.assertLess(hello.index("toolSeen.clear()"), hello.index("onTools(j.tools.rows)"))
        self.assertIn("toolRows = []", hello)


class OnlyTheCallsOwn(unittest.TestCase):
    def test_other_sessions_tool_calls_stay_off_the_orb_by_default(self):
        # mdad, 2026-12-07: file writes of sessions the talker had sent work to (a review, an Antigravity plan) showed under
        # the orb as if the call made them. The orb is the call's own tool calls unless orchestra.session_tools is on.
        from voice_line import config
        self.assertFalse(config.build({}, env={}).orchestra.session_tools)
        server = (HERE.parent / "voice_line" / "server.py").read_text()
        self.assertIn("if CFG.orchestra.session_tools else None", server)


if __name__ == "__main__":
    unittest.main()
