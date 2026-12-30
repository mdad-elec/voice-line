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
        "description": "Keep one line in this call's working memory (a decision, promise, or something to check before "
                       "the call ends). Pass persist=true (or kind='ignore'|'preference'|'note') to persist it across "
                       "calls in caller memory (equivalent to manage_memory action='save').",
        "properties": {"text": {"type": "string"},
                       "persist": {"type": "boolean", "description": "If true, save persistently across calls in caller memory"},
                       "kind": {"type": "string", "enum": ["ignore", "preference", "note"],
                                "description": "Optional persistent memory kind (implies persist=true)"},
                       "topic": {"type": "string", "description": "Optional short topic label (required for kind='ignore')"},
                       "keywords": {"type": "string", "description": "Optional comma-separated extra matching keywords/aliases"}},
        "required": ["text"]},
    "manage_memory": {
        "description": "Persist, update, list, or clear durable cross-call caller memory (saved across calls and restarts "
                       "in memory.json instead of injecting raw previous call transcripts). Use action='save' with: "
                       "kind='ignore' when the caller asks to ignore, mute, or skip updates on a topic/workstream "
                       "(e.g. topic='fleet work', optional keywords='dublin', optional sessions='a42') so future calls "
                       "collapse its updates into a brief heads-up asking whether to get back on it or keep ignoring it; "
                       "kind='preference' for standing caller preferences; kind='note' for cross-call open threads or "
                       "decisions. Use action='remove' with topic (or entry id like 'm1') when the caller wants to get "
                       "back on an ignored topic or clear a directive. Use action='list' to inspect all saved directives.",
        "properties": {"action": {"type": "string", "enum": ["save", "remove", "list"]},
                       "kind": {"type": "string", "enum": ["ignore", "preference", "note"]},
                       "topic": {"type": "string", "description": "Short topic label or entry id (e.g. 'fleet work', 'trading work', 'm1')"},
                       "text": {"type": "string", "description": "Concise directive, preference, or cross-call note"},
                       "keywords": {"type": "string", "description": "Optional comma-separated extra matching keywords/aliases for ignore directives"},
                       "sessions": {"type": "string", "description": "Optional comma-separated session handles or cli:id refs tied to an ignore directive"}},
        "required": ["action"]},
    "recall": {
        "description": "This call's working memory (plus persistent cross-call caller memory when present), and each "
                       "session read on this call, when, and whether it wrote since.",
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
        "description": "Start a new worker session in a folder. When no active session fits a task, check the brief/index for a "
                       "relevant idle session first, suggest resuming it (via send_message), and ask whether to resume it "
                       "before calling start_session — only start fresh if the caller prefers a new session or no relevant "
                       "idle session exists. Omit cli/model/effort (or pass the defaults shown in your seed / call notes) unless the "
                       "caller explicitly asks for another CLI/model/effort. Refuses by default when another "
                       "session is already open or running in that folder (reuse it via send_message, close it first via "
                       "stop_session(close=true), or set allow_duplicate=true only when the caller explicitly wants a "
                       "parallel session). When session windows are on, opens directly in a real interactive Terminal window "
                       "right away; omit prompt to open a fresh empty window. Write prompt strictly in first person as the "
                       "user typing directly (\"I want...\", \"I think...\"), with NO \"From ...\" or \"(voice)\" prefix "
                       "and NO caller name (enforced by the tool). Critical/irreversible prompts require the second approval "
                       "gate (confirm=<token> on a new turn after read-back).",
        "properties": {"cli": {"type": "string", "enum": list(CLIS),
                               "description": "Optional coding CLI; omit to use the caller's selected default CLI for new tasks"},
                       "folder": {"type": "string"},
                       "prompt": {"type": "string", "description": "First-person prompt as the user typing directly; no 'From ...' prefix, no '(voice)' tag, and no caller name"},
                       "model": {"type": "string", "description": "Optional model override; omit to use the caller's selected default model for new tasks"},
                       "effort": {"type": "string", "description": "Optional reasoning effort override; omit to use the caller's selected default effort for new tasks"},
                       "permission": {"type": "string"}, "title": {"type": "string"},
                       "allow_duplicate": {"type": "boolean", "description": "Set true ONLY when the caller explicitly wants a second parallel session in a folder that already has one open"},
                       "confirm": {"type": "string", "description": "One-time second-approval gate token returned on the previous turn after reading back a critical/irreversible action to the caller"}},
        "required": ["folder"]},
    "send_message": {
        "description": "Send a message to a session; it goes in at once, never held. Write text strictly in first person "
                       "as the user typing directly (\"I want...\", \"I think...\", \"Fix...\"), NEVER in third person, "
                       "with NO \"From ...\" or \"(voice)\" prefix and NO caller name (enforced by the tool). "
                       "NEVER use send_message to fake session controls like a goal loop, slash commands (/goal, /compact, "
                       "/plan, /review, /rename, /rewind, /clear), or model/effort/permission changes — use run_command, "
                       "set_model, set_effort, or set_permission instead (the tool rejects faked goal-loop prose and "
                       "leading slash commands). Critical or irreversible actions (sending emails/DMs/external outreach or "
                       "submissions, live money/trades, destructive deletes/force-push, production deploys) are structurally "
                       "held at a second approval gate: read back exact recipients, content summary, or destructive effect "
                       "to the caller first, wait for explicit confirmation on a NEW turn (never vague praise like 'good ideas'), "
                       "then retry with confirm=<token>. when=queue (default): through the CLI's own queue; when=steer: urgent.",
        "properties": {"session": {"type": "string"},
                       "text": {"type": "string", "description": "First-person message as the user typing directly; no 'From ...' prefix, no '(voice)' tag, no caller name, and no faked /commands or goal-loop prose"},
                       "when": {"type": "string", "enum": ["queue", "steer", "now", "after_turn"]},
                       "confirm": {"type": "string", "description": "One-time second-approval gate token returned on the previous turn after reading back a critical/irreversible action to the caller"}},
        "required": ["session", "text"]},
    "run_command": {
        "description": "Run a session's real slash command or control (NEVER fake it in send_message text). Use command='goal' "
                       "with args='<objective>' to put a session into real goal mode / goal loop (native /goal on Claude "
                       "Code and interactive Antigravity terminals; orchestrator-managed goal loop on Codex or headless "
                       "Antigravity; plainly refused on CLIs with no /goal like OpenCode/Gemini; args='off' clears a kept "
                       "goal loop). Also runs compact, compress, review, code-review, plan, boost, grill-me, rename, rewind, "
                       "clear, context, init, etc. per the CLI guide. If a CLI or window cannot run a command, this tool "
                       "says so plainly so you can tell the caller honestly.",
        "properties": {"session": {"type": "string"},
                       "command": {"type": "string", "description": "Slash command name without leading slash (e.g. goal, compact, plan, review, rename, rewind, clear, context)"},
                       "args": {"type": "string", "description": "Command arguments (for goal: the first-person objective with completion criteria, or 'off' to clear a kept loop)"}},
        "required": ["session", "command"]},
    "stop_session": {
        "description": "Interrupt a session's running turn (and drop queued messages and kept goal loops). Works on runs "
                       "here, OpenCode servers, background Claude Code sessions, and interactive terminal sessions in "
                       "managed windows, tmux panes, or iTerm2 (sends Escape). Set close=true to also close/exit the "
                       "terminal session cleanly AND close its macOS Terminal window (e.g. when finished, abandoning, "
                       "or transferring work to another CLI).",
        "properties": {"session": {"type": "string"},
                       "close": {"type": "boolean", "description": "Also close/exit the terminal session and its macOS Terminal window cleanly"}},
        "required": ["session"]},
    "cleanup_sessions": {
        "description": "Clean up closed, exited, or finished idle terminal session windows on the caller's Mac so they "
                       "do not pile up open. Always sweeps dead [Process completed] voice-line Terminal windows and "
                       "managed windows that have been finished/idle past the idle threshold; set include_idle=true "
                       "to immediately close ALL finished idle managed terminal windows right now (never closes "
                       "running turns, active goal loops, or sessions waiting on a prompt; transcripts stay saved on disk).",
        "properties": {"include_idle": {"type": "boolean",
                                        "description": "When true, immediately close all currently finished/idle managed session windows (not just those past the idle timeout)"}}},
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
                       "term": {"type": "string", "description": "Canonical term, name, or phrase to add or remove"},
                       "aliases": {"type": "string", "description": "Optional comma-separated spoken mishearings to auto-fix to term"}},
        "required": ["action"]},
    "set_model": {
        "description": "Change a session's model via its real control (never fake it in send_message): live on a running "
                       "Claude Code turn, restarts a running headless turn on other CLIs, types /model into a typeable "
                       "Claude Code or Antigravity terminal, or applies from the next turn when idle. Reports plainly when "
                       "an already-open terminal cannot be changed remotely.",
        "properties": {"session": {"type": "string"}, "model": {"type": "string"}}, "required": ["session", "model"]},
    "set_effort": {
        "description": "Change a session's reasoning effort via its real control (never fake it in send_message): types "
                       "/effort into a typeable Claude Code or Antigravity terminal, applies on the next turn for idle or "
                       "Claude headless runs, restarts other headless runs, and refuses plainly on CLIs that do not support "
                       "effort (e.g. Gemini CLI) or untypeable terminals.",
        "properties": {"session": {"type": "string"}, "effort": {"type": "string"}}, "required": ["session", "effort"]},
    "set_permission": {
        "description": "Change a session's permission mode via its real control (never fake it in send_message): live on a "
                       "running Claude Code headless turn; live in-place in open terminal windows (Shift+Tab cycle on "
                       "Claude Code and Antigravity, /permissions picker on Codex) or by cleanly restarting the exact "
                       "same session inside its Terminal/tmux/iTerm window with the new permission flag when in-place "
                       "switching cannot reach that mode (e.g. Antigravity bypass / --dangerously-skip-permissions, "
                       "Claude launched without --allow-dangerously-skip-permissions, or Terminal.app); restarts other "
                       "headless runs; applies on the next turn when idle; and reports plainly for desktop apps or "
                       "uncontrollable terminals.",
        "properties": {"session": {"type": "string"}, "permission": {"type": "string"}}, "required": ["session", "permission"]},
    "fork_session": {
        "description": "Start a new session from an existing one (the CLI's own fork) with a first-person prompt (no 'From ...' "
                       "prefix, no '(voice)' tag, no caller name); the original is untouched. Critical/irreversible prompts "
                       "require the second approval gate (confirm=<token> on a new turn after read-back).",
        "properties": {"session": {"type": "string"},
                       "prompt": {"type": "string", "description": "First-person prompt as the user typing directly; no prefix or caller name"},
                       "confirm": {"type": "string", "description": "One-time second-approval gate token returned on the previous turn after reading back a critical/irreversible action to the caller"}},
        "required": ["session", "prompt"]},
    "list_models": {
        "description": "The models a CLI accepts.",
        "properties": {"cli": {"type": "string", "enum": list(CLIS)}}, "required": ["cli"]},
}
