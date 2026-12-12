"""Lightweight, zero-dependency schema for the talker's MCP tools.

Kept separate from orchestrator.py so `python3 -m voice_line.orchestra.mcp_server`
starts fast without importing stores, transcript parsers, or subprocess helpers.
"""
from __future__ import annotations

CLIS = ("claude", "codex", "opencode", "agy", "gemini")

TOOLS = {
    "list_sessions": {
        "description": "List coding-CLI sessions on this machine, newest first, beyond or within the index. Filter by CLI, words "
                       "in the title or first prompt, or folder. older=true reaches sessions older than the index shows.",
        "properties": {"cli": {"type": "string", "enum": list(CLIS)}, "query": {"type": "string"},
                       "folder": {"type": "string"}, "limit": {"type": "integer"}, "older": {"type": "boolean"}}},
    "search_sessions": {
        "description": "Find what any session on this machine said, was asked, ran or sent, newest first: every word of "
                       "the query must appear. Searches prose, prompts and the full input of every tool call, so it finds "
                       "the exact text of a Telegram message a session sent, a verdict (GO, NO-GO), who worked on a bug, or "
                       "earlier work the index does not show. Optional cli filters to one CLI (e.g. 'agy', 'claude', 'openclaw') "
                       "so busy CLIs do not crowd out results. since: how far back ('2d' default, '6h', '7d', '14d').",
        "properties": {"query": {"type": "string"}, "cli": {"type": "string", "enum": [*CLIS, "openclaw"]},
                       "since": {"type": "string"}, "limit": {"type": "integer"}},
        "required": ["query"]},
    "show_session": {
        "description": "Open a window on the caller's screen that follows a session: its recent exchanges, then live what "
                       "it is asked, its tool calls, what it writes and when it waits for an OK. Sessions I run open one by "
                       "themselves; this opens one for any session the caller wants to watch.",
        "properties": {"session": {"type": "string", "description": "handle (c3) or cli:id"}},
        "required": ["session"]},
    "read_session": {
        "description": "Read a session's full transcript, a page at a time: its state, model, effort, permission mode, "
                       "folder and running turn, then its exchanges (the user's prompts, its replies, tool calls counted; "
                       "full=true lists each tool call and its result, cut; notice-only turns are counted, not shown) "
                       "and background work; an active session is read in full by default (its last 12 exchanges with "
                       "their tool calls), an idle one briefly. The last `turns` exchanges, or by time: since= / before= ('3h', '40m', "
                       "'1d' or an ISO time); at=<a turn's time> gives that one turn whole. A page stops at the line's character budget; "
                       "chars=<n> asks for a bigger page, chars=0 for no limit at all (any number of turns).",
        "properties": {"session": {"type": "string", "description": "handle (c3) or cli:id"},
                       "turns": {"type": "integer"}, "since": {"type": "string"}, "before": {"type": "string"},
                       "full": {"type": "boolean"}, "at": {"type": "string"},
                       "chars": {"type": "integer", "description": "page size in characters; 0: no limit"}},
        "required": ["session"]},
    "read_cards": {
        "description": "Where work stands NOW: a session's live state card (rebuilt from its transcript every few seconds; "
                       "each line has its time): what it is doing or since when it is idle, its goal, what it was last asked, "
                       "its last result and whether later turns may have superseded it, what waits on the caller, what "
                       "stopped unfinished, the last message it sent the caller, its last write. No session: every card "
                       "active since `since` ('2h', '1d'; default: the whole digest window). Read it before stating a "
                       "session's state, and again when a fresh-check note says it wrote since.",
        "properties": {"session": {"type": "string", "description": "handle (c3) or cli:id"}, "since": {"type": "string"}}},
    "remember": {
        "description": "Keep one line in this call's working memory: a decision, a promise to the caller, something to "
                       "check before the call ends. Kept for this call only.",
        "properties": {"text": {"type": "string"}}, "required": ["text"]},
    "recall": {
        "description": "This call's working memory: the lines kept, and each session read on this call, when, and whether "
                       "it wrote since (then read it again before speaking about it).",
        "properties": {}},
    "session_screen": {
        "description": "What a session's terminal shows right now (its window, a tmux pane, a Terminal or iTerm tab).",
        "properties": {"session": {"type": "string"}}, "required": ["session"]},
    "press_keys": {
        "description": "Press keys in a session's terminal as the caller would (Escape, Enter, Up, Down, Tab, BTab = "
                       "Shift-Tab, C-c, a digit, a letter; several separated by spaces): pickers, dialogs, mode switches. "
                       "Returns its screen after them.",
        "properties": {"session": {"type": "string"}, "keys": {"type": "string"}}, "required": ["session", "keys"]},
    "answer_prompt": {
        "description": "Answer what a session waits on (a permission prompt, its question, a plan to approve: shown as "
                       "WAITING ON YOU in the index, digests and updates), ONLY on the caller's own word. decision: allow "
                       "(this once), always (allow and stop asking for this kind: only when the caller says so), deny "
                       "(text: why, or what to do instead), answer (text: the caller's answer to its question; several "
                       "questions: answers joined by |). A session I run is answered directly; a terminal one only in a "
                       "tmux pane, else the tool says it must be answered there.",
        "properties": {"session": {"type": "string"}, "decision": {"type": "string",
                                                                   "enum": ["allow", "always", "deny", "answer"]},
                       "text": {"type": "string"}},
        "required": ["session", "decision"]},
    "check_topic": {
        "description": "Before relaying what one session says about something that changes (a live system, a deploy, a "
                       "fix, money, a decision): the other sessions' work on that topic in the last day, each marked "
                       "NEWER than the answer, or not known to the answering session, or older. topic: the answer itself "
                       "or a few words of it; session: the one whose answer it is; at: the answer's time (default now).",
        "properties": {"topic": {"type": "string"}, "session": {"type": "string"}, "at": {"type": "string"}},
        "required": ["topic"]},
    "start_session": {
        "description": "Start a new session in a folder. When session windows are on, opens directly in a real interactive "
                       "Terminal window right away (no waiting for a first turn); omit prompt to open a fresh empty window. "
                       "When windows are off, runs headless with prompt and replies come back as updates.",
        "properties": {"cli": {"type": "string", "enum": list(CLIS)}, "folder": {"type": "string"},
                       "prompt": {"type": "string"}, "model": {"type": "string"}, "effort": {"type": "string"},
                       "permission": {"type": "string"}, "title": {"type": "string"}},
        "required": ["cli", "folder"]},
    "send_message": {
        "description": "Send a message to a session; it goes in at once, never held. when=queue (default): through the "
                       "CLI's own queue (a running Claude Code turn takes it at its next step; Codex as its next turn). "
                       "when=steer: urgent, the CLI's own steer (Claude Code: cuts the running step short and takes it now; "
                       "where a CLI has none, its turn is interrupted and resumed with it). An idle session starts on it. "
                       "(now = steer and after_turn = queue, the older names.) Its replies come back as updates.",
        "properties": {"session": {"type": "string"}, "text": {"type": "string"},
                       "when": {"type": "string", "enum": ["queue", "steer", "now", "after_turn"]}},
        "required": ["session", "text"]},
    "run_command": {
        "description": "Run one of a session's own slash commands (the list per CLI is in my guide: compact, context, "
                       "init, review, ...), the way that CLI takes it: headless for an idle session, after the running "
                       "turn for one I run, typed into its terminal. args: the command's arguments.",
        "properties": {"session": {"type": "string"}, "command": {"type": "string", "description": "e.g. compact"},
                       "args": {"type": "string"}},
        "required": ["session", "command"]},
    "stop_session": {
        "description": "Interrupt the session's running turn (and drop what was queued for it).",
        "properties": {"session": {"type": "string"}}, "required": ["session"]},
    "dismiss_stall": {
        "description": "Dismiss an abandoned or stopped-unfinished session so it stops resurfacing in future pick-up news "
                       "(persisted across calls and restarts; automatically re-arms if the session gets new work later). "
                       "session: a handle (a3), comma-separated handles, or 'all' to dismiss every currently stalled session.",
        "properties": {"session": {"type": "string"}}, "required": ["session"]},
    "manage_vocab": {
        "description": "Silently maintain the caller's editable vocabulary file (vocab.txt, hot-reloaded on the next turn "
                       "with no restart) for names, projects, jargon, and Arabic terms/names/transliterations that speech "
                       "recognition mishears. Runs quietly in the background: NEVER announce, confirm, mention, or bring up "
                       "vocabulary updates during the call. Use action='add' with term (and optional aliases: comma-separated "
                       "misheard phrases that should rewrite to term), action='remove' with term, or action='list'.",
        "properties": {"action": {"type": "string", "enum": ["list", "add", "remove"]},
                       "term": {"type": "string", "description": "Canonical term or Arabic name/phrase to add or remove (e.g. Sout Al Umma, Omdurman, Wad Al O, صوت الأمة)"},
                       "aliases": {"type": "string", "description": "Optional comma-separated spoken mishearings to auto-fix to term (e.g. 'Sota Lumba, Soto Luma' or 'Omdurma, Omberman')"}},
        "required": ["action"]},
    "set_model": {
        "description": "Change a session's model: at once on a running Claude Code turn, else from its next turn.",
        "properties": {"session": {"type": "string"}, "model": {"type": "string"}}, "required": ["session", "model"]},
    "set_effort": {
        "description": "Change a session's reasoning effort, from its next turn.",
        "properties": {"session": {"type": "string"}, "effort": {"type": "string"}}, "required": ["session", "effort"]},
    "set_permission": {
        "description": "Change a session's permission mode: at once on a running Claude Code turn, else from its next turn.",
        "properties": {"session": {"type": "string"}, "permission": {"type": "string"}}, "required": ["session", "permission"]},
    "fork_session": {
        "description": "Start a new session from an existing one (the CLI's own fork) with a prompt; the original is untouched.",
        "properties": {"session": {"type": "string"}, "prompt": {"type": "string"}}, "required": ["session", "prompt"]},
    "list_models": {
        "description": "The models a CLI accepts.",
        "properties": {"cli": {"type": "string", "enum": list(CLIS)}}, "required": ["cli"]},
}
