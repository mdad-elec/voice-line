"""The CLIs' session stores, read only (stores.py): listing, reading a session, and the writers holding one, on stores
written here in a temporary home (Claude Code, Codex) and on the list/export output of OpenCode and Antigravity.
Run: python3 -m unittest discover -s tests -p 'test_orchestra_stores.py'"""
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
from orchestra_util import wait  # noqa: E402
from voice_line import door as doors  # noqa: E402
from voice_line.orchestra import stores as S  # noqa: E402

CID = "aaaaaaaa-1111-2222-3333-444444444444"
XID = "bbbbbbbb-1111-2222-3333-444444444444"


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def claude_rows(prompt="Fix the login redirect", ended=True, titled=True):
    rows = [{"type": "user", "cwd": "/w/app", "sessionId": CID, "message": {"role": "user", "content": prompt}},
            {"type": "assistant", "message": {"model": "claude-opus-5-5", "stop_reason": "tool_use", "content": [
                {"type": "text", "text": "Looking."}, {"type": "tool_use", "name": "Read", "id": "t1", "input": {}}]}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
                                                                       "content": "file"}]}},
            {"type": "assistant", "message": {"model": "claude-opus-5-5", "stop_reason": "end_turn",
                                              "content": [{"type": "text", "text": "Fixed it."}]}},
            {"type": "permission-mode", "permissionMode": "acceptEdits"}]
    if titled:
        rows += [{"type": "ai-title", "aiTitle": "Login redirect fix"}, {"type": "custom-title", "customTitle": "Login fix"}]
    if ended:
        rows.append({"type": "system", "subtype": "turn_duration"})
    else:
        rows.append({"type": "user", "message": {"role": "user", "content": "and the logout too"}})
    return rows


def codex_rows():
    return [{"type": "session_meta", "payload": {"id": XID, "cwd": "/w/api", "base_instructions": {"text": "x" * 70000}}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "<environment_context>...</environment_context>"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "Add the rate limit"}]}},
            {"type": "event_msg", "payload": {"type": "task_started"}},
            {"type": "turn_context", "payload": {"model": "gpt-small", "cwd": "/w/api", "sandbox_policy": {
                "type": "workspace-write"}, "collaboration_mode": {"settings": {"reasoning_effort": "high"}}}},
            {"type": "response_item", "payload": {"type": "function_call", "name": "shell", "arguments": "{}"}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "Done: limit added."}]}},
            {"type": "event_msg", "payload": {"type": "task_complete"}}]


class Claude(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        write_jsonl(self.home / ".claude/projects/-w-app" / f"{CID}.jsonl", claude_rows())
        self.store = S.ClaudeStore(self.home)
        self._real_processes, S._processes = S._processes, lambda: []    # (this machine's own Claude processes are not the test's)

    def tearDown(self):
        S._processes = self._real_processes
        self.tmp.cleanup()

    def test_list_reads_name_folder_model_and_state(self):
        [s] = self.store.list()
        self.assertEqual((s.cli, s.id, s.title, s.first, s.folder), ("claude", CID, "Login fix", "Fix the login redirect", "/w/app"))
        self.assertEqual((s.model, s.permission, s.ended), ("claude-opus-5-5", "acceptEdits", True))

    def test_read_gives_turns_with_tools_counted(self):
        v = self.store.read(CID, 4)
        self.assertEqual(v["turns"], [{"user": "Fix the login redirect", "said": "Looking. Fixed it.", "tools": 1}])
        self.assertEqual(v["title"], "Login fix")

    def test_the_lines_own_talker_sessions_and_unfinished_turns(self):
        sid = "cccccccc-1111-2222-3333-444444444444"
        write_jsonl(self.home / ".claude/projects/-w" / f"{sid}.jsonl", claude_rows("(call note: the call has started)"))
        self.assertEqual([s.id for s in self.store.list()], [CID])
        write_jsonl(self.home / ".claude/projects/-w-app" / f"{CID}.jsonl", claude_rows(ended=False))
        self.assertFalse(self.store.find(CID).ended)

    def test_a_process_resuming_a_session_holds_it_with_no_registry_file(self):
        # (2026-12-11: an interactive window wrote no registry file; the line ran the session headless beside it)
        S._processes = lambda: [(4242, f"claude --resume {CID} --dangerously-skip-permissions"),
                                                    (4243, f"claude -p --verbose --resume=bbbbbbbb-1111-2222-3333-444444444444"),
                                (4244, f"claude -p --resume {CID} --fork-session")]
        w = self.store.writers()
        self.assertEqual((w[CID].pid, w[CID].kind), (4242, "terminal"))
        self.assertEqual(w["bbbbbbbb-1111-2222-3333-444444444444"].kind, "background")

    def test_a_registry_file_counts_only_with_a_live_matching_process(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            reg = self.home / ".claude/sessions"
            reg.mkdir(parents=True)
            (reg / f"{p.pid}.json").write_text(json.dumps({"pid": p.pid, "sessionId": CID, "kind": "interactive",
                                                            "status": "busy", "procStart": doors._proc_start(p.pid)}))
            (reg / "1.json").write_text(json.dumps({"pid": 1, "sessionId": "gone", "procStart": "0"}))
            (reg / f"{p.pid}.secret.key").write_text("never read")
            w = self.store.writers()
            self.assertEqual(list(w), [CID])
            self.assertEqual((w[CID].kind, w[CID].status, w[CID].pid), ("terminal", "busy", p.pid))
            self.assertEqual(self.store.writers(own={p.pid}), {})      # (the line's own run is not a foreign writer)
        finally:
            p.kill()
            p.wait()


class Codex(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self.tmp.name)
        self.path = self.home / f".codex/sessions/2026/12/01/rollout-2026-12-01T10-00-00-{XID}.jsonl"
        write_jsonl(self.path, codex_rows())
        write_jsonl(self.home / ".codex/session_index.jsonl",
                    [{"id": XID, "thread_name": "old name"}, {"id": XID, "thread_name": "Rate limit"}])
        self.store = S.CodexStore(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_list_and_read(self):
        [s] = self.store.list()
        self.assertEqual((s.title, s.first, s.folder, s.model, s.effort, s.permission, s.ended),
                         ("Rate limit", "Add the rate limit", "/w/api", "gpt-small", "high", "workspace-write", True))
        v = self.store.read(XID)
        self.assertEqual(v["turns"], [{"user": "Add the rate limit", "said": "Done: limit added.", "tools": 1}])

    def test_subagent_sessions_are_not_listed(self):
        sub = "dddddddd-1111-2222-3333-444444444444"
        write_jsonl(self.home / f".codex/sessions/2026/12/01/rollout-2026-12-01T11-00-00-{sub}.jsonl",
                    [{"type": "session_meta", "payload": {"id": sub, "cwd": "/w", "thread_source": "subagent"}}])
        self.assertEqual([s.id for s in self.store.list()], [XID])

    def test_a_process_holding_the_rollout_open_is_a_writer(self):
        code = "import os, time; f = open(os.environ['ROLLOUT'], 'a'); time.sleep(30)"     # (the id not on its command line)
        p = subprocess.Popen([sys.executable, "-c", code, "codex"], env=dict(os.environ, ROLLOUT=str(self.path)))
        try:
            self.assertTrue(wait(lambda: XID in self.store.writers(), 5))
            self.assertEqual(self.store.writers()[XID].how, "open file")
            self.assertEqual(self.store.writers(own={p.pid}), {})
        finally:
            p.kill()
            p.wait()

    def test_long_rollout_reads_turn_context_approval_and_open_turn_beyond_512kb(self):
        long_id = "eeeeeeee-1111-2222-3333-444444444444"
        long_path = self.home / f".codex/sessions/2026/12/27/rollout-2026-12-27T10-00-00-{long_id}.jsonl"
        rows = [
            {"type": "session_meta", "payload": {"id": long_id, "cwd": "/w/trading", "originator": "Codex Desktop"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "Keep both canaries live"}]}},
            {"type": "event_msg", "payload": {"type": "task_started"}},
            {"type": "turn_context", "payload": {
                "model": "gpt-6.3-astra", "effort": "ultra", "cwd": "/w/trading",
                "approval_policy": "never", "approvals_reviewer": "user",
                "sandbox_policy": {"type": "danger-full-access"},
                "permission_profile": {"type": "disabled"},
                "active_permission_profile": {"id": ":danger-full-access"},
            }},
        ]
        # Push turn_context and task_started > 650 KB before EOF, as in long active trading sessions
        pad = "x" * 20000
        for i in range(35):
            rows.append({"type": "response_item", "payload": {
                "type": "custom_tool_call_output", "call_id": f"c{i}", "output": pad}})
        rows.append({"type": "response_item", "payload": {
            "type": "custom_tool_call", "name": "exec", "call_id": "c_open",
            "input": 'await eval(load("p"))(52068,26500,205)\n'}})
        write_jsonl(long_path, rows)
        self.assertGreater(long_path.stat().st_size, 650_000)
        s = self.store.find(long_id)
        self.assertEqual(s.model, "gpt-6.3-astra")
        self.assertEqual(s.effort, "ultra")
        self.assertEqual(s.permission, "danger-full-access")
        self.assertEqual(s.approval, "never")
        self.assertIs(s.ended, False)

    def test_thread_settings_applied_and_approval_policy_are_parsed(self):
        sid = "ffffffff-1111-2222-3333-444444444444"
        p = self.home / f".codex/sessions/2026/12/27/rollout-2026-12-27T11-00-00-{sid}.jsonl"
        base = [
            {"type": "session_meta", "payload": {"id": sid, "cwd": "/w/app"}},
            {"type": "turn_context", "payload": {
                "model": "gpt-6.3-astra", "cwd": "/w/app",
                "approval_policy": "never", "sandbox_policy": {"type": "workspace-write"}}},
        ]
        write_jsonl(p, base)
        s = self.store.find(sid)
        self.assertEqual((s.permission, s.approval), ("workspace-write", "never"))

        # Mid-session thread_settings_applied switches to auto_review
        rows_auto = base + [{"type": "event_msg", "payload": {
            "type": "thread_settings_applied", "thread_id": sid,
            "thread_settings": {
                "model": "gpt-6.3-astra", "approval_policy": "on-request",
                "approvals_reviewer": "auto_review",
                "permission_profile": {"type": "managed"},
                "active_permission_profile": {"id": ":workspace"},
            },
        }}]
        write_jsonl(p, rows_auto)
        os.utime(p, (time.time() + 1, time.time() + 1))
        s2 = self.store.find(sid)
        self.assertEqual((s2.permission, s2.approval), ("workspace-write", "auto_review"))

        # Mid-session switch to Full Access (disabled sandbox + never approval)
        rows_full = rows_auto + [{"type": "event_msg", "payload": {
            "type": "thread_settings_applied", "thread_id": sid,
            "thread_settings": {
                "model": "gpt-6.3-astra", "approval_policy": "never",
                "approvals_reviewer": "user",
                "permission_profile": {"type": "disabled"},
                "active_permission_profile": {"id": ":danger-full-access"},
            },
        }}]
        write_jsonl(p, rows_full)
        os.utime(p, (time.time() + 2, time.time() + 2))
        s3 = self.store.find(sid)
        self.assertEqual((s3.permission, s3.approval), ("danger-full-access", "never"))

    def test_config_toml_approval_policy_fallback_and_turn_context_override(self):
        (self.home / ".codex" / "config.toml").write_text(
            'model = "gpt-6.3-astra"\napproval_policy = "never"\n\n[profiles.strict]\napproval_policy = "on-request"\n',
            encoding="utf-8",
        )
        # Session whose turn_context omits approval_policy inherits top-level config.toml ("never")
        self.store.cache.d.clear()
        s = self.store.find(XID)
        self.assertEqual((s.permission, s.approval), ("workspace-write", "never"))

        # Explicit turn_context approval_policy ("on-request") overrides config.toml ("never")
        ask_id = "99999999-1111-2222-3333-444444444444"
        ask_path = self.home / f".codex/sessions/2026/12/27/rollout-2026-12-27T13-00-00-{ask_id}.jsonl"
        write_jsonl(ask_path, [
            {"type": "session_meta", "payload": {"id": ask_id, "cwd": "/w/textkit"}},
            {"type": "turn_context", "payload": {
                "model": "gpt-6.3-astra", "approval_policy": "on-request",
                "sandbox_policy": {"type": "workspace-write"}}},
        ])
        s_ask = self.store.find(ask_id)
        self.assertEqual((s_ask.permission, s_ask.approval), ("workspace-write", "on-request"))

    def test_writers_classifies_app_server_background_exec_and_cmd_flags(self):
        id_app = XID
        id_bg = "11111111-aaaa-2222-3333-444444444444"
        id_yolo = "22222222-aaaa-2222-3333-444444444444"
        id_ask = "33333333-aaaa-2222-3333-444444444444"
        for sid in (id_bg, id_yolo, id_ask):
            write_jsonl(self.home / f".codex/sessions/2026/12/27/rollout-2026-12-27T12-00-00-{sid}.jsonl",
                        [{"type": "session_meta", "payload": {"id": sid, "cwd": "/w"}}])
        real_procs, real_open = S._processes, S.system.HERE.open_files
        try:
            S._processes = lambda: [
                (5001, "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex -c features.code_mode_host=true app-server"),
                (5002, f"codex exec resume --json {id_bg} -"),
                (5003, f"codex --dangerously-bypass-approvals-and-sandbox resume {id_yolo}"),
                (5004, f"codex -s workspace-write -a on-request resume {id_ask}"),
            ]
            S.system.HERE.open_files = lambda pid: [os.path.realpath(str(self.path))] if pid == 5001 else []
            w = self.store.writers()
            self.assertEqual((w[id_app].pid, w[id_app].kind, w[id_app].how), (5001, "app", "open file"))
            self.assertEqual((w[id_bg].pid, w[id_bg].kind, w[id_bg].approval), (5002, "background", "never"))
            self.assertEqual((w[id_yolo].kind, w[id_yolo].permission, w[id_yolo].approval),
                             ("terminal", "danger-full-access", "never"))
            self.assertEqual((w[id_ask].kind, w[id_ask].permission, w[id_ask].approval),
                             ("terminal", "workspace-write", "on-request"))
        finally:
            S._processes = real_procs
            S.system.HERE.open_files = real_open


class OpenCodeAndAgy(unittest.TestCase):
    def test_opencode_list_read_and_writer(self):
        rows = [{"id": "ses_a", "title": "Port the plan", "updated": 1_790_000_000_000, "directory": "/w/oc"}]
        export = {"info": {"title": "Port the plan", "directory": "/w/oc", "time": {"updated": 1_790_000_000_000}},
                  "messages": [
                      {"info": {"role": "user", "agent": "build", "model": {"providerID": "p", "modelID": "m"}},
                       "parts": [{"type": "text", "text": "Port it"}]},
                      {"info": {"role": "assistant", "providerID": "p", "modelID": "m", "time": {"created": 1}},
                       "parts": [{"type": "tool"}, {"type": "text", "text": "Porting."}]}]}

        def run_json(argv, timeout=30):
            return rows if argv[1:3] == ["session", "list"] else export
        st = S.OpenCodeStore("opencode", run_json)
        [s] = st.list()
        self.assertEqual((s.id, s.title, s.folder), ("ses_a", "Port the plan", "/w/oc"))
        v = st.read("ses_a")
        self.assertEqual((v["model"], v["permission"], v["ended"]), ("p/m", "build", False))
        self.assertEqual(v["turns"], [{"user": "Port it", "said": "Porting.", "tools": 1}])
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "opencode", "-s", "ses_a"])
        try:
            self.assertTrue(wait(lambda: "ses_a" in st.writers(), 5))
        finally:
            p.kill()
            p.wait()

    def test_agy_list_from_its_documented_table(self):
        text = ("Saved conversations: 2 (total 102.9 MB)\n\nID SIZE MODIFIED STATUS TITLE\n"
                "3c587aa5-f234-4b1e-9d04-3a1f8c2b9e41 81.3 MB 2026-11-20 14:30 idle (untitled)\n"
                "9b2a4c11-e081-4f3d-a516-2e8c4b7d1a93 14.2 MB 2026-11-27 09:15 active Fix cache miss\n")
        st = S.AgyStore("agy", lambda argv, timeout=30: text)
        ls = st.list()
        self.assertEqual([(s.id[:8], s.title) for s in ls], [("9b2a4c11", "Fix cache miss"), ("3c587aa5", "")])
        self.assertEqual(list(st.writers()), ["9b2a4c11-e081-4f3d-a516-2e8c4b7d1a93"])
        v = st.read("3c587aa5-f234-4b1e-9d04-3a1f8c2b9e41")
        self.assertIn("no export", v["note"])

    def test_agy_sessions_read_from_their_step_logs_and_subagents_are_not_listed(self):
        from voice_line.orchestra import transcript as X
        parent, sub = "1b165986-3279-4b48-a791-0ad1522cc9d3", "a59b7acb-b50b-4fea-a0b9-08509a64ed32"
        text = ("Saved conversations: 2\n\nID SIZE MODIFIED STATUS TITLE\n"
                f"{parent}  2.2 MB  2026-12-07 20:20  active  Optimize Voice Repository Code\n"
                f"{sub}  2.3 MB  2026-12-07 20:18  idle    (untitled)\n")
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d)
            gen = home / "brain" / parent / ".system_generated"
            (gen / "logs").mkdir(parents=True)
            (gen / "subagents").mkdir()
            (gen / "subagents" / f"{sub}.json").write_text(json.dumps(
                {"conversationId": sub, "workspaceUris": ["file:///Users/someone/repo"]}))
            steps = [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                 "created_at": "2026-12-07T17:10:15Z",
                 "content": "<USER_REQUEST>\nAudit the voice repo\n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"},
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                 "created_at": "2026-12-07T17:10:20Z", "content": "",
                 "tool_calls": [{"name": "run_command", "args": {"CommandLine": "git status"}},
                                {"name": "write_file", "args": {"Path": "/tmp/audit.md", "Content": "x"}}]},
                {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE",
                 "created_at": "2026-12-07T17:10:21Z", "content": "Command exited with code 0."},
                {"step_index": 3, "source": "MODEL", "type": "GENERIC", "status": "DONE",
                 "created_at": "2026-12-07T17:10:22Z", "content": "written"},
                {"step_index": 4, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                 "created_at": "2026-12-07T17:10:30Z", "content": "The audit is in audit.md."},
            ]
            (gen / "logs" / "transcript_full.jsonl").write_text("".join(json.dumps(x) + "\n" for x in steps))
            st = S.AgyStore("agy", lambda argv, timeout=30: text, home=home)
            ls = st.list()
            self.assertEqual([s.id for s in ls], [parent])                  # (the subagent is part of its parent)
            self.assertEqual(ls[0].folder, "/Users/someone/repo")
            self.assertTrue(ls[0].path.endswith("transcript_full.jsonl"))
            evs = X.events("agy", ls[0].path, 0)
            self.assertEqual([e["k"] for e in evs], ["user", "tool", "tool", "result", "result", "said", "end"])
            self.assertEqual(evs[0]["text"], "Audit the voice repo")
            self.assertEqual((evs[1]["cmd"], evs[2]["path"], evs[2]["kind"]), ("git status", "/tmp/audit.md", "edit"))
            self.assertEqual([e["id"] for e in evs if e["k"] == "result"], ["1.0", "1.1"])
            self.assertEqual(evs[-2]["text"], "The audit is in audit.md.")

    def test_a_missing_cli_lists_nothing(self):
        st = S.OpenCodeStore("opencode", lambda argv, timeout=30: None)
        self.assertEqual(st.list(), [])
        self.assertIsNone(st.read("ses_x"))


@unittest.skipUnless(os.environ.get("VOICE_LINE_REAL_STORES") == "1", "real stores: set VOICE_LINE_REAL_STORES=1")
class RealStoresReadOnly(unittest.TestCase):
    """This machine's own stores, read only: every installed CLI lists, a session reads, nothing is written."""

    def test_each_installed_store_lists_and_reads(self):
        for cli, cls in S.STORES.items():
            st = cls()
            if not st.available():
                continue
            with self.subTest(cli=cli):
                t0 = time.monotonic()
                rows = st.list(200)
                self.assertIsInstance(rows, list)
                if rows and cli in ("claude", "codex"):
                    named = next((s for s in rows if s.first or s.title), None)
                    if named is not None:
                        self.assertIsNotNone(st.read(named.id, 2))
                self.assertLess(time.monotonic() - t0, 60)
                st.writers()


if __name__ == "__main__":
    unittest.main()
