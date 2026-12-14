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


class CliBadgesAndDiscoverability(unittest.TestCase):
    def test_every_cli_has_its_own_inline_icon_on_the_page(self):
        block = PAGE[PAGE.index("var CLI_ICON = {"):PAGE.index("};", PAGE.index("var CLI_ICON = {"))]
        keys = re.findall(r"^\s*'?([a-z-]+)'?\s*:\s*'<", block, re.M)
        self.assertEqual(set(keys), set(P.CLIS))
        bodies = re.findall(r":\s*'(<[^']+)'", block)
        self.assertEqual(len(bodies), len(set(bodies)))     # every CLI has a distinct icon
        self.assertNotRegex(block, r"https?://")            # inline SVG, no external CDN

    def test_tool_session_resolves_cli_and_name_for_sends_starts_and_child_tools(self):
        info = {"a4": ("agy", "Voice line fixes"), "c1": ("claude", "Orchestrator B"),
                "o2": ("opencode", "API server"), "x3": ("codex", "Trading engine")}.get
        self.assertEqual(
            P.tool_session("mcp__sessions__send_message", {"session": "a4", "text": "fix it"}, session_info=info),
            ("agy", "Voice line fixes"),
        )
        self.assertEqual(
            P.tool_session("mcp__sessions__send_message", {"session": "c1", "text": "go"}, title_of=TITLES.get),
            ("claude", "Orchestrator B"),
        )
        self.assertEqual(
            P.tool_session("mcp__sessions__start_session", {"cli": "opencode", "folder": "/w/api", "title": "API v2"}),
            ("opencode", "API v2"),
        )
        self.assertEqual(
            P.tool_session("mcp__sessions__start_session", {"cli": "codex", "folder": "/w/trading"}),
            ("codex", "trading"),
        )
        self.assertEqual(
            P.tool_session("Bash", {"command": "pytest -q"}, session={"cli": "agy", "name": "Voice line fixes"}),
            ("agy", "Voice line fixes"),
        )

    def test_line_and_server_carry_cli_and_session_on_sends_and_child_tool_calls(self):
        import tempfile
        from voice_line import line as runtime
        from voice_line import record as records
        from voice_line import server as srv
        from voice_line.orchestra import talker as T
        from voice_line.providers import claude

        info = {"a4": ("agy", "Voice line fixes"), "c1": ("claude", "Orchestrator B")}.get
        with tempfile.TemporaryDirectory() as d:
            door = T.NoDoor()
            ln = runtime.Line(
                runtime.Transcript(pathlib.Path(d) / "thread.jsonl"), door, records.Follower(door.record),
                talker=claude.TalkerConfig(
                    command=lambda call: [], calls_dir=pathlib.Path(d) / "calls",
                    show_own_tools=True, session_title=lambda r: info(r)[1] if info(r) else None,
                    session_info=info,
                ),
            )
            # 1. Talker send_message to Antigravity session
            ln.add_tool("mcp__sessions__send_message", {"session": "a4", "text": "check it"})
            # 2. Child Claude Code session running Bash
            ln.add_tool("Bash", {"command": "pytest -q"}, session={"cli": "claude", "name": "Orchestrator B"})
            ln._take_inbox()

            self.assertEqual(len(ln.tools), 2)
            self.assertEqual((ln.tools[0]["kind"], ln.tools[0]["cli"], ln.tools[0]["session"]),
                             ("session-send", "agy", "Voice line fixes"))
            self.assertEqual((ln.tools[1]["kind"], ln.tools[1]["cli"], ln.tools[1]["session"], ln.tools[1]["text"]),
                             ("shell", "claude", "Orchestrator B", "pytest -q"))

            # Server.tools_message() forwards cli + session over WebSocket
            fake_server = object.__new__(srv.Server)
            fake_server.line = ln
            msg = fake_server.tools_message()
            self.assertEqual(msg["rows"][0]["cli"], "agy")
            self.assertEqual(msg["rows"][0]["session"], "Voice line fixes")
            self.assertEqual(msg["rows"][1]["cli"], "claude")
            self.assertEqual(msg["rows"][1]["session"], "Orchestrator B")

    def test_page_draw_tools_renders_cli_icon_and_session_name_next_to_sends_and_tools(self):
        import subprocess
        # Extract the real tool-row code straight out of voice_line/web/page.html and execute it in Node
        start = PAGE.index("var TOOL_SHOWN = ")
        end = PAGE.index("setInterval(function () { if (toolRows.length) drawTools(); }", start)
        snippet = PAGE[start:end]
        driver = f"""
function makeEl(tag, cls, text) {{
  return {{
    tag, className: cls || '', textContent: text == null ? '' : String(text),
    innerHTML: '', dataset: {{}}, style: {{}}, title: '', children: [],
    append: function() {{ for (var i = 0; i < arguments.length; i++) this.children.push(arguments[i]); }},
    appendChild: function(c) {{ this.children.push(c); }},
    replaceChildren: function() {{ this.children = []; }}
  }};
}}
var work = makeEl('div', 'vo-work');
function $(id) {{ if (id === 'work') return work; return makeEl('div'); }}
function el(tag, cls, text) {{ return makeEl(tag, cls, text); }}
var call = {{ on: true }};
var document = {{ documentElement: {{ style: {{ setProperty: function() {{}} }} }} }};
{snippet}
onTools([
  {{ id: 1, kind: 'session-send', cli: 'agy', session: 'Voice line fixes', text: 'Sending to Voice line fixes', age_s: 0.1 }},
  {{ id: 2, kind: 'shell', cli: 'claude', session: 'Trading engine', text: 'pytest -q', age_s: 0.1 }},
  {{ id: 3, kind: 'edit', cli: 'opencode', session: 'API server', text: 'src/app.ts', age_s: 0.1 }},
  {{ id: 4, kind: 'read', cli: 'codex', session: 'Forecaster', text: 'README.md', age_s: 0.1 }}
]);
console.log(JSON.stringify(work.children));
"""
        try:
            out = subprocess.run(["node", "-e", driver], capture_output=True, text=True, timeout=15)
        except FileNotFoundError:
            self.skipTest("node")
        self.assertEqual(out.returncode, 0, out.stderr)
        rows = json.loads(out.stdout)
        # Newest first: codex, opencode, claude, agy
        self.assertEqual(len(rows), 4)
        by_cli = {}
        for row in rows:
            ses = [c for c in row["children"] if c["className"] == "ses"][0]
            txt = [c for c in row["children"] if c["className"] == "c"][0]["textContent"]
            ci = [c for c in ses["children"] if c["className"] == "ci"][0]
            sn = [c for c in ses["children"] if c["className"] == "sn"][0]["textContent"]
            self.assertIn("<svg ", ci["innerHTML"])
            by_cli[ses["dataset"]["cli"]] = (sn, txt, ses["title"])
        self.assertEqual(by_cli["agy"], ("Voice line fixes", "Sending", "Antigravity · Voice line fixes"))
        self.assertEqual(by_cli["claude"], ("Trading engine", "pytest -q", "Claude Code · Trading engine"))
        self.assertEqual(by_cli["opencode"], ("API server", "src/app.ts", "OpenCode · API server"))
        self.assertEqual(by_cli["codex"], ("Forecaster", "README.md", "Codex · Forecaster"))

    def test_orchestrator_emit_tool_passes_session_meta_and_preserves_two_arg_callbacks(self):
        import tempfile
        from voice_line.orchestra import orchestrator as O
        from voice_line.orchestra import stores as S

        class _Store:
            def available(self): return True
            def list(self, limit=400): return [S.Session("agy", "s-1", title="Voice line fixes")]
            def find(self, sid): return S.Session("agy", "s-1", title="Voice line fixes") if sid == "s-1" else None
            def writers(self, own=()): return {}

        with tempfile.TemporaryDirectory() as td:
            o = O.Orchestrator(pathlib.Path(td) / "state", clis=("agy",), stores={"agy": _Store()})
            got3 = []
            o.on_tool = lambda name, inp, session=None: got3.append((name, inp, session))
            o._emit_tool("Edit", {"file_path": "/w/a.py"}, cli="agy", sid="s-1")
            self.assertEqual(got3, [("Edit", {"file_path": "/w/a.py"}, {"cli": "agy", "name": "Voice line fixes"})])
            self.assertEqual(o.session_info("agy:s-1"), ("agy", "Voice line fixes"))

            got2 = []
            o.on_tool = lambda name, inp: got2.append((name, inp))
            o._emit_tool("Read", {"file_path": "/w/b.py"}, cli="agy", sid="s-1")
            self.assertEqual(got2, [("Read", {"file_path": "/w/b.py"})])

    def test_digester_poll_driven_attaches_cli_and_sid_while_driven_tools_stays_two_tuple(self):
        import tempfile
        from voice_line.orchestra import digest as DG
        from voice_line.orchestra import orchestrator as O
        from voice_line.orchestra import stores as S

        class _Store:
            def available(self): return True
            def list(self, limit=400): return [S.Session("claude", "s-9", title="Trading engine")]
            def find(self, sid): return S.Session("claude", "s-9", title="Trading engine") if sid == "s-9" else None
            def writers(self, own=()): return {}

        with tempfile.TemporaryDirectory() as td:
            o = O.Orchestrator(pathlib.Path(td) / "state", clis=("claude",), stores={"claude": _Store()})
            o.driven.add(("claude", "s-9"))
            d = DG.Digester(o, hours=24, active_tokens=2000)
            events = [[{"k": "tool", "name": "Bash", "kind": "shell", "cmd": "pytest -q", "path": "", "text": ""}]]
            d.followers[("claude", "s-9")] = type("F", (), {"poll": lambda self: events.pop(0) if events else []})()
            rows, urgent = d.poll_driven()
            self.assertFalse(urgent)
            self.assertEqual(rows, [("Bash", {"command": "pytest -q"}, ("claude", "s-9"))])
            # driven_tools() remains backwards-compatible 2-tuple [(name, input)]
            events.append([{"k": "tool", "name": "Edit", "kind": "edit", "cmd": "", "path": "/w/x.py", "what": ""}])
            self.assertEqual(d.driven_tools(), [("Edit", {"file_path": "/w/x.py"})])


if __name__ == "__main__":
    unittest.main()
