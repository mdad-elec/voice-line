# Voice line: the talker as orchestrator

The second way the line runs (`orchestra.on = true`). The talker no longer is a fork of one working session. It starts
fresh on every call and is the orchestrator of the coding-CLI sessions on this machine: Claude Code, Codex, OpenCode and
Antigravity (`agy`). It lists them, reads them, starts them, sends to them, stops them and changes their settings, all
headless, with each CLI's own commands. The sessions' answers come back into the call as updates.

Scope: this machine only. No other machines, no platform sessions.

## 1. Parts

| Part | Source | Does |
|---|---|---|
| CLI adapters | `voice_line/orchestra/clis.py` | Per CLI: the headless command lines (start, resume, fork), the output parser (events), the settings flags, interrupt. |
| stores | `voice_line/orchestra/stores.py` | Per CLI, read only: list sessions from the CLI's own store, read one session (recent turns, model, effort, folder, mode), and detect a writer (a process holding the session). |
| runs | `voice_line/orchestra/runs.py` | One headless turn of one session: the process, its reader, steer (Claude), interrupt, live settings (Claude). |
| orchestrator | `voice_line/orchestra/orchestrator.py` | The talker's tools, the session handles, the lock per session, the queue per session, the events as update lines. |
| index | `voice_line/orchestra/index.py` | The compact index of recent and historical sessions, within a token budget. |
| bridge, MCP server | `voice_line/orchestra/bridge.py`, `voice_line/orchestra/mcp_server.py` | The tools reach the talker as an MCP server (stdio, started by the talker's CLI) that forwards each call over a unix socket to the orchestrator in the line's process. |
| instructions | `voice_line/prompts/orchestra.md` | The talker's phone manner, its tools, and its judgement (urgent or wait, read back or not). |

The orchestrator lives in the line's process, not in the talker's: runs outlive a talker turn (and the Codex talker is
one process per turn), the lock is held in one place, and the line delivers the runs' events between turns, on the
floor rules every update follows (design.md, section 4).

## 2. The tools

| Tool | Arguments | Does |
|---|---|---|
| `list_sessions` | `cli`, `query`, `folder`, `limit`, `older` | Sessions from the CLIs' own stores, newest first; `older` reaches past the index. |
| `read_session` | `session`, `turns`, `since`, `before`, `full`, `at` | A page of its full transcript (section 5), its state, model, effort, permission mode, folder, running turn. |
| `start_session` | `cli`, `folder`, `prompt`, `model`, `effort`, `permission`, `title`, `allow_duplicate`, `confirm` | A new session (refuses duplicates if another session is already open in `folder` unless `allow_duplicate=true`; critical prompts require the second approval gate). |
| `send_message` | `session`, `text`, `when` = `queue` (default) or `steer` (older names: `after_turn`, `now`), `confirm` | Goes in at once, never held by the line (critical/irreversible actions require a turn-bound second approval gate with `confirm=<token>` after read-back). Open in a terminal: see section 4. |
| `run_command` | `session`, `command`, `args` | One of the session's CLI slash commands (`guide.COMMANDS`), the way that CLI takes it: headless for an idle session, after the running turn for a Claude Code run here, through OpenCode's server, typed into a terminal. Ones that need the CLI's screen are refused with that reason. |
| `stop_session` | `session`, `close` | Interrupts the running turn (and drops what was kept for its next turn and any kept goal loop); works on managed desk windows, tmux, and iTerm2 via `Escape`, and `close=true` closes/exits the terminal session cleanly. |
| `set_model`, `set_effort`, `set_permission` | `session`, value | Applied at once where the CLI allows it on a running turn (Claude Code: model, permission mode) or live in open terminal windows (Shift+Tab / `/permissions` picker, or clean in-place resume in the same window for modes like Antigravity `bypass`), else from the session's next turn. |
| `manage_memory` | `action`, `kind`, `topic`, `text`, `keywords`, `sessions` | Persist, update, list, or remove cross-call caller directives (`ignore` topics, standing `preference`s, cross-call `note`s) in `<state>/orchestra/memory.json`. |
| `fork_session` | `session`, `prompt` | A new session from an existing one, with the CLI's own fork. |
| `list_models` | `cli` | The models the CLI accepts. |

A session is named by its handle from the index (`c3`, `x12`, `o2`, `a1`: the CLI's letter and a number, fixed for the
line's life), or by `cli:id`.

## 3. Per CLI

| | Claude Code | Codex | OpenCode | Antigravity (`agy`) |
|---|---|---|---|---|
| Store (list) | `~/.claude/projects/*/<id>.jsonl` | `~/.codex/session_index.jsonl` and `~/.codex/sessions/**/rollout-*.jsonl` | `opencode session list --format json` | `agy conversations list --sort age --limit 0` |
| Read | the session file (its last 2 MB) | the rollout file (its last 2 MB) | `opencode export <id>` | the list row and the line's own record of its runs (no export command) |
| Start | `claude -p --session-id <new> --input-format stream-json --output-format stream-json`, prompt on stdin, cwd = folder | `codex exec --json -C <folder> <prompt>` | `opencode run --format json --dir <folder> <prompt>` | `agy -p <prompt> --output-format stream-json`, cwd = folder |
| Resume (send to idle) | `claude -p --resume <id> …stream-json` | `codex exec resume <id> --json <text>` | `opencode run --session <id> --format json <text>` | `agy -p <text> --conversation <id> --output-format stream-json` |
| Fork | `--resume <id> --fork-session` | `codex exec fork <id> --json <prompt>` | `--session <id> --fork` | none headless |
| Queue a message (`queue`) | a user message written into the run's stdin, no priority: taken in at the turn's next step (measured) | `codex queue --thread <id>`: Codex takes it as its next turn (if it refuses: the next turn) | its server's prompt when found, else the next turn | the next turn (no queue from outside) |
| Steer (`steer`) | the same with `priority: "now"`: the running step is cut short and it is taken at once, same process (measured) | interrupt, then resume with the text (a `codex exec` turn takes no steer from outside) | its server's abort + prompt when found, else interrupt and resume | interrupt, then resume with the text |
| Slash commands | `/name` on stdin (headless runs it; after a running turn) | none headless (`codex exec` reads plain text) | `opencode run --command`, server `/command` | `agy -p "/name"` |
| Resume settings | what was set here, else the session's own last model, effort and permission mode from its record (a headless resume would take the CLI's defaults) | same (model, effort, sandbox) | the CLI's own | the CLI's own |
| Interrupt | stream-json `control_request` `interrupt` | SIGINT to the run's process group | SIGINT | SIGINT (`INTERRUPTED` status) |
| Model | `--model`; on a running turn `control_request` `set_model` | `-m` | `-m provider/model` | `--model` |
| Effort | `--effort low…max` | `-c model_reasoning_effort="…"` | `--variant …` | `--effort low…max` |
| Permission | `--permission-mode` (`acceptEdits`, `auto`, `bypassPermissions`, `manual`, `dontAsk`, `plan`); on a running turn `control_request` `set_permission_mode`; `--permission-prompts none` always (nothing can wait for a click) | `-c sandbox_mode=` `read-only`, `workspace-write`, `danger-full-access` | `--agent plan` or `build`; `--auto` for `auto` | `--mode accept-edits`, `auto`, `plan`; `--dangerously-skip-permissions` for `bypass` |
| Title | `-n` | none | `--title` | none |
| Writer detection | `~/.claude/sessions/<pid>.json` naming the id, pid alive with the same start time (the door's rule) | a live process holding the rollout file open, or naming the id on its command line | a live process naming the id on its command line, or an `opencode` process in the session's folder while its last reply is unfinished | the list's `STATUS active` |
| Message into a terminal session | typed (tmux), else its inbox socket (the door's post; steer: `priority: "now"`) | `codex queue --thread <id> --message …` (steer: typed, Enter steers in its TUI) | its server, else typed | typed (tmux) |
| Stop a terminal session | `claude stop <id>` for a background session; `Escape` in managed desk windows / tmux / iTerm2 (`close=true` closes/exits); refused only for uncontrollable terminals | `Escape` in managed desk windows / tmux / iTerm2 (`close=true` closes/exits); refused for desktop app / uncontrollable terminals | OpenCode server abort, or `Escape` in tmux / iTerm2 | `Escape` in managed desk windows / tmux / iTerm2 (`close=true` closes/exits) |

Slash commands: `run_command`, those that run without a screen (docs/cli-commands.md); pickers and dialogs are marked
as needing the CLI's screen. Not exposed: anything that needs a person at the terminal (sign-in, permission prompts).

## 4. One writer per session

- A lock per session: the orchestrator's own (one run at a time, in this process) and a file lock under the line's
  state folder (`orchestra/locks/<cli>-<id>.lock`, `flock`) held for the run's life, so a second line on the machine
  cannot run the same session.
- A running session not run by this line counts as a writer: a terminal (interactive or background) process, or
  another orchestrator. It is detected before every send, start-from-fork and stop (section 3, writer detection).
  Then nothing is resumed: the message goes in through that session's own way in (below), and the session's own
  process writes it; where there is none, the tool says so.
- **Busy means a turn is running**, as the session's own transcript shows it: the caller's message or a tool loop with no turn
  end yet (Claude Code `turn_duration`, Codex `task_complete`, OpenCode a completed reply). It never comes from a
  process being alive or from the CLI's own status word: a terminal session whose turn has ended stays "busy" there
  while background shells and subagents run, and takes a message at once (it can act on it: run, start subagents).
  Process liveness only says WHO holds the session. A message for a session whose turn runs goes in at once all the
  same: the CLI's own queue takes it (or its steer, for `steer`).

### Passing the caller's words into a session the caller already runs

The constraint: people keep using their CLIs however they start them (any terminal, an IDE, an app); the line adds
ears and hands without restarting, stopping, wrapping or reconfiguring a session. So it uses, in this order: the CLI's
own channel into the running process; typing into the terminal only where the terminal itself offers that to other
programs; else, for an idle session, nothing (a session held by a process is never resumed beside it).

| Way in | Live into a running session? | Needs | Limits |
|---|---|---|---|
| Claude Code: its inbox socket (`~/.claude/sessions/<pid>.json` → `messagingSocketPath`, the peer-message channel) | yes: an idle session starts a turn at once, a running one takes it at its next step, as typed text does | nothing | shown to it as a message from another session, not as the caller's own typing |
| Claude Code: Remote Control | yes | the caller turns it on in that session (`/remote-control` or `--remote-control`); goes through the vendor's cloud | not local; a change to the caller's session |
| Claude Code: `--input-format stream-json`, hooks, IDE MCP | no | a process started with it / config changes / the IDE's side | not for a session already running |
| Codex: `codex queue --thread <id>` | at its next turn; with `--resume`, tried on the shared local app-server the TUI uses | nothing | a turn already running keeps going; live start depends on the TUI being on the shared daemon (to verify per version) |
| OpenCode: its local server (`POST /session/<id>/prompt_async`, `/abort`) | yes: the turn runs on the server and the caller's TUI shows it as it runs (verified on a throwaway session, 1.18.31) | a TUI that serves on a port: started with `--port`, attached to `opencode serve`, or a shared OpenCode service; found from the processes' listening sockets, confirmed by `GET /session/<id>` | built (`ocserver.py`). A plain `opencode` TUI of 1.18 serves no port: then not live (no way in while it holds the session); a server with a password: not used |
| Antigravity: `agy remote-control` | yes, when on | the caller turns it on | not on this machine yet |
| tmux / screen pane | yes, exactly as typed | the caller already works in tmux | only those sessions (built: `keys.py`) |
| macOS Terminal (`do script … in tab`), iTerm2 (`write text`) | yes, as typed | automation permission once | macOS only (not built) |
| Windows Terminal / ConPTY (incl. WSL in it) | no API to write a tab's input from outside | — | none without a wrapper (ruled out) |
| TIOCSTI on the caller's terminal | yes, as typed | root: `sysctl dev.tty.legacy_tiocsti=1` (off by default since Linux 6.2) AND CAP_SYS_ADMIN for a terminal not the line's own | weakens the whole system's terminal security: not used |
| OS keystroke injection (xdotool, SendInput, AppleScript keystroke) | only into the focused window | — | steals focus, mixes with the caller's own typing: not used |

Built now: the transcript busy rule; per CLI and per `queue` / `steer`, the order in docs/cli-commands.md ("What the
line does"): OpenCode's own server, tmux typing, Claude Code's inbox (with `priority: "now"` to steer), `codex queue`;
else the tool says it found no way in. A session whose lock another line holds goes the same way, through whatever runs it.

What is kept for a run's next turn (where its CLI takes nothing from outside mid-turn) is kept on disk
(`orchestra/pending.json`, 0600 in the line's state folder) as well as in memory. After a restart it goes in at once:
into the process holding the session, or, with none, as a headless resume.

## 5. Seeding and the index

The talker starts each call with its instructions (`prompts/orchestra.md`), then how each CLI and each tool works
(`orchestra.guide()`), then the index. Session details are loaded only by `read_session`, as the talk turns to them.

The index, one line per session, newest first:

    c3 claude 12m running-terminal ~/work/app "Fix the login redirect" model=opus
    x12 codex 3h idle ~/work/api "Add the rate limit" model=gpt-6.2-sol effort=high

handle, CLI, last activity (age), state (`idle`, `running` (here), `running-terminal`, `running?` (seems busy, no
process seen)), folder (home as `~`), title or first prompt (cut to 60 characters), model and effort when known.
Sessions of the last `orchestra.recent_days` days first, all of them up to the budget; then older ones, newest first,
while the budget lasts; the last line says how many more exist (`list_sessions older=true` reaches them).
The budget is `orchestra.index_tokens` (default 2500 tokens, counted as characters / 4). The line's own talker
sessions are left out. The index is built off the call path (refreshed in the background every 60 s, files read again
only when they changed), so a call never waits for it.

### Digests: what the active and recent sessions did

Beside the index the talker is seeded with a digest of every session (all four CLIs, whoever started it) that is
running now or was active since the previous call ended (at most `orchestra.digest_hours` back, default 24 h).
Sessions with nothing new keep only their index line. Each digest comes from the session's OWN transcript in its CLI's
store, nothing else:

    c3 claude "Fix the login redirect" (~/work/app), running in a terminal for 12 min: running Bash (run the tests)
      aim: «Fix the login redirect» · lately: «and the logout too»
      since 14:02Z: 4 exchanges, 6 files edited (auth.py, …), 9 commands, 1 commit, 1 PR, 2 failures, 1 background result
      [15:40Z] PR: gh pr create --title "Fix login redirect"
      [15:38Z] failed: Bash (pytest) — 2 failed, 31 passed
      [15:20Z] background completed: Agent "review the diff" — no blocking issues
      [15:10Z] wrote «The redirect now keeps the next= target …»

- What it is trying to do: its title, its first prompt, and the caller's last prompts in the window.
- What it did: the caller's prompts and its replies; consequential tool calls: file edits and writes, shell commands, commits,
  pushes, merges, PRs, deploys and restarts, every failed tool call; subagents it launched and background work whose
  result came back (task notifications in Claude Code; Codex subagents are their own sessions).
- Its running turn in one line: what it is doing now and since when.
- Newest and most consequential first; at most 8 lines per session; all digests within `orchestra.digest_tokens`
  (default 4000 tokens); the rest by `read_session`.

How: deterministic extraction from the transcript rows, no model: zero tokens, nothing to pay or wait for. Kept warm:
a digester follows each recent session's file by byte offset and parses only what was appended. The first pass runs in
the background when the line starts (measured on a busy machine: about 6 s for a day of sessions); after it, the line
refreshes every 30 s, and at pick-up one incremental refresh and the render take well under a second (measured 0.06 s).
A call that comes before the first pass ends gets "still being read" and uses `read_session`; the first words never
wait on a full pass.

**At pick-up, unasked.** The line checks the sessions itself at the start of every call: the pick-up note tells the
talker to open with the delta, before the caller asks: a greeting and, from the digests, what the sessions did since the last
call, most important first (finished, failed, a PR, a commit or deploy, background work that came back, a session
waiting for the caller, what is running now), in two or three spoken sentences, then an offer of more; or, briefly, that
nothing happened.

### New since the last call you heard (the seed's head)

The seed opens with what is new since the last call the caller heard, by what it means for him: work waiting on him,
work that stopped unfinished, what finished, what is running now (`Digester.news`). "The last call" is the last call in
which a substantive sentence of mine sounded (`talker.was_heard`, skipping calls that dropped before pick-up or only
emitted `"I didn't catch that."`), anchored to when that last spoken turn actually ran (and pulled back over any unspoken
or undelivered updates queued after it) rather than the file's hang-up or crash-recovery mtime. A silent tail on the line
before hang-up, or a long Antigravity reply whose `created_at` predated hang-up but flushed to disk afterward, is never
swallowed as already heard. (2026-12-09 22:44Z: a dropped 10 s call shortened the window to 2 min; 2026-12-31 03:35Z: a
6-minute silent tail before the 03:22Z hang-up plus an Antigravity `created_at` at 03:21:52Z flushed at 03:22:26Z hid
a finished scan result.)

Stopped unfinished (`digest.unfinished`) is either a turn with work of its own (a prompt, words, a tool call) that has
been quiet over 15 minutes without an end (the process died, hung or was stopped mid-work), or background work the
session launched (`Async agent launched … agentId`, `running in background with ID`) that never came back: no task
notification, or only progress notices ("waiting on its own background work" with no report), and no hand-back
message. Claude Code sessions run headless write no `turn_duration`; a reply with `stop_reason` `end_turn` ends the turn
there. It is told at every pick-up until it changes, and once per call as an update when a session stops during the call.

### What the line heard, said and did (/calls)

`/calls/?k=…` (the call page's "Log" link), on the phone or a computer: every call's record row by row (heard, said, not
said, the tools I called, each update the computer gave me with its entries), live during a call; what my own work runs
now, where, and how to open it; and the head of the last pick-up. Read only, key-protected like the page, secrets masked.

### Reading a whole session

`read_session` reads the full transcript, not only replies: by time (`since`, `before`) or the last `turns`
exchanges, with `full=true` for each turn's tool calls and their results (results cut at 300 characters, a turn's
whole text with `at=<its time>`), background work, and its running turn. Turns of notices only (markers, background
notices that said nothing) are counted, not shown, and never crowd out real exchanges. Each page ends with how to get
the one before it.

### During a call: fetched, never pushed

The line only reads. Sessions never write anything for it, have no hooks, and never know a call is on. During a call
the line re-reads the active sessions every `orchestra.watch_s` (default 20 s) and gives the talker what changed
since the last look, as updates between turns: their replies, consequential tool calls, failures, background
results, turn ends. (Sessions the line itself runs report through their runs instead, section 6.)

### Waiting on the caller (waiting.py)

A session can stop on the caller: a permission prompt, a question (AskUserQuestion), a plan to approve (ExitPlanMode).

- Runs the line drives (Claude Code) start with `--permission-prompt-tool stdio`: the CLI sends a `can_use_tool` control
  request and waits for the line's `control_response` (probed on 2.1.339). The run holds it (its quiet watchdog pauses
  meanwhile) and the talker gets an update at once, with the "needs you" sound.
- Other sessions: Claude Code's own registry status `waiting` says a prompt shows; an open AskUserQuestion or
  ExitPlanMode call waits by its nature; with no status, a tool call left open for 20 s in a session that asks for
  permission is a likely prompt (a shell command may also just be running long, and the words say so).
- Shown as `WAITING ON YOU` in the index row, at the top of the digest, and once per prompt per call as an update.
- `answer_prompt` (allow, always, deny, answer) answers a run directly; a terminal session only in a tmux pane, after
  reading the prompt's numbered options off the screen; anywhere else the talker is told it must be answered there.
- The talker answers only on the caller's own word; "always" only when the caller says so.

### Where work runs

Work the line runs (a start, or a message to an idle session) runs headless in the background, with no window. When a
run of the line's gets its session, the call page shows a line saying so and how to open it at a terminal (no tool
sound: it is not a tool call); `read_session` has a `where:` line.

### Is an answer still current? (freshness.py)

Sessions do not see each other's work: one can answer about a live bot while another has just hot-fixed it, and the
talker would relay a stale answer as current. So before an answer is relayed, the line looks at what the other sessions
did on the same topic, from the digester's events (the last `orchestra.digest_hours`):

- matching is deterministic: the answer's rarest words against each event's words (the caller's prompts, replies, tool
  calls, background results, failures), weighted by how rare each word is across the window, long dumps discounted,
  and a match must cover a fair share of the topic's rarest words;
- each finding is marked NEWER (after the answer), not known to the answering session (it shows none of the finding's
  distinctive words since it happened), or older;
- automatically: when a session's answer comes back (a run's text, or a terminal session's reply in the watch) and
  another session made a consequential change on that topic (commit, push, merge, PR, deploy, edit, background result,
  failure) that the answer shows no sign of, a `(freshness)` update follows it, once per finding per call;
- on demand: the `check_topic` tool (topic, whose answer, its time), also for answers the talker read itself.

The talker's rule (prompts/orchestra.md, "What is true"): newer facts first, say the answer came before them, offer to
have it checked again, and on the caller's word send the newer fact to the session that answered.

## 5b. Live state, the call's memory, restarts (2026-12-12)

- **State cards** (`cards.py`, `orchestra.cards`, `cards_every_s`): one short card per followed session, rebuilt from its
  transcript every few seconds and written to `<state>/orchestra/cards/` (0600). Every line carries its time: what it is
  doing or since when it is idle, its goal, what it was last asked, its last result (marked `SUPERSEDED?` when later turns
  came after it), what waits on the caller, what stopped unfinished, the last message it sent the caller, its last write.
  `read_cards` reads them; `orchestra.seed = "cards"` puts them in the seed in place of the longer digests.
- **Verify before speaking** (`orchestra.verify`): the line remembers, per call, when the talker last read each session
  (`read_session`, `read_cards`). Before each of the caller's messages it checks those sessions' last write; any that
  wrote since are named in a `(call note: fresh check: …)` ahead of the caller's words (`TalkerConfig.pre_turn`).
- **Working & cross-call memory** (`orchestra.memory`): `remember` / `recall` keep call-scoped notes and read timestamps, while `manage_memory` (backed by `<state>/orchestra/memory.json` + conservative fallback sync from completed calls) persists ignored/deferred topics, standing caller preferences, and cross-call notes across calls and restarts. Pick-up carries a compact continuity recap of the last call instead of dumping raw transcripts, and `digest.py` collapses ignored-topic activity into a brief ask-before-briefing heads-up.
- **Restart adoption** (`orchestra.adopt_runs`): a run's output goes to spool files (`<state>/orchestra/spool/`, 0600)
  and the run is listed in `<state>/orchestra/runs.json`. A run is its own process session, so a restart of the line
  (launchd included) leaves it running; its input closes with the old line, so it finishes the turn it is on. The next
  start replays what it wrote meanwhile and follows it to its end (`runs.Adopted`), or tells its end when it finished
  while the line was down. A message for an adopted run goes in when its turn ends.
- **Session windows** (`orchestra.windows`: real | log | off): `real` opens each session's own interactive screen in
  tmux with a Terminal window (`desk.py`); without tmux it falls back to `log`.
- **Limits** (`[limits]`, `tuning.py`): every size and time the tools and the seed use comes from the configuration;
  `read_max_chars = 0` and `read_session chars=0` read with no limit. `search_sessions` also searches the OpenClaw agent
  database when `orchestra.openclaw_db` is set (read-only).
- **Prompt** (`orchestra.prompt_file`): empty is the packaged `orchestra.md`; `orchestra-v2.md` is the redesign's draft.

## 6. Answers back into the call

Every run's events become update lines for the talker, delivered between turns when the floor is free (as the working
session's updates are in the fork mode): each whole message a session writes (cut at 600 characters, with where to read
the rest), its turn's end (`finished`, `stopped`, `failed: why`) with the tools it used counted, a queued message sent,
a message handed to a terminal session. The talker decides what to say (its instructions).

## 7. Failure handling

| Failure | What happens |
|---|---|
| CLI not installed | Its sessions are absent from the index; its tools answer "not installed on this machine". |
| Store unreadable, a session file damaged | That session is skipped; the rest are listed. |
| A run's process fails to start | The tool answers the error; the lock is released. |
| A run dies or ends with an error | Update `failed: <why>` (exit status, the CLI's error text cut short); the lock is released; its queue is kept and told. |
| A run puts out nothing for `copy.silent_turn_s` | Killed as hung; update `failed: no output`. |
| Unknown handle or id | The tool answers so, and suggests `list_sessions`. |
| The bridge socket is gone | The MCP server answers each tool call with the error; the talker tells the caller it cannot reach the sessions. |
| The call ends | Runs go on (they are the sessions' own work); their later events are not delivered (no talker); the next call's index shows their state. |
| The line stops | Its runs are stopped (interrupt, then kill) and their locks go with the process. |
| The talker's provider reaches its usage limit | With `copy.fallback` set (for example `["codex:gpt-6.2-sol"]`), the next talker takes the call over mid-way, with the call record so far and the caller's last words, and says it switched; calls start on it for `copy.fallback_hold_s` (1 h). Without one, the call record says no fallback is left. |
