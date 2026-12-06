# The CLIs' slash commands, queues and steers

What the orchestra (`voice_line/orchestra/`) relies on when the talker sends a message or runs a slash command in a
session: for each CLI, which slash commands run without a screen, how a message is **queued** behind a running turn, and
how a running turn is **steered** (or interrupted) with a message. Every line here has its source: the CLI's own binary or
help on a machine (with the version), its documentation, or its public source at a fixed commit. Where something could
not be checked it says so.

Sources at a glance:

- Claude Code **2.1.337**: the installed binary (`claude --version`, `claude --help`, the stream-json it speaks, the
  strings it ships), measured with throwaway sessions in an empty temporary folder on the cheapest model; the Agent SDK
  documentation, <https://code.claude.com/docs/en/agent-sdk/skills#commands-in-agent-sdk-sessions>.
- Codex: `openai/codex` at commit `4a7cc49a2350e06aed1fcda8125a043bc18ed36b` (below, `codex@4a7cc49`); not installed on
  the machine this was written on.
- OpenCode: `anomalyco/opencode` (formerly `sst/opencode`), v1.19.6 (`f4e363c8295fa90a03dddc451882fffe8fbce357`, below
  `oc-v1`) and v2.4.5 (`891bb1ba27226896e237752663fa4d9e5067ed1d`, below `oc-v2`); not installed either.
- Antigravity: its documentation, <https://antigravity.google/docs/cli/reference/>, `/cli/headless/`, `/settings/`,
  `/cli/using/`.

## Summary

| | Slash commands without a screen | Queue a message behind a running turn | Steer a running turn | What the line does |
|---|---|---|---|---|
| Claude Code | `-p` with stream-json input runs `/name` (built-ins in `system/init`'s `slash_commands`, skills, custom commands) | a user message with no `priority` (the session's default) is taken in at the running turn's **next step**; `"later"` waits for the turn's end | a user message with `priority: "now"` cuts the running step short and is taken at once | queue: stdin / inbox / typed, no priority; steer: `priority: "now"` |
| Codex | none in `codex exec` (plain text); its TUI only | `codex queue --thread <id> --message <text>`: the holder takes it as its **next turn** | app-server `turn/steer` (Enter in the TUI); none reaches a `codex exec` run | queue: `codex queue`; steer: typed into its TUI, else interrupt and resume (a run the line started) |
| OpenCode | v1: `opencode run --command <name>`, `POST /session/:id/command`; v2: `POST /api/session/:id/command` | v1: a prompt to a busy session joins its running loop; v2: inbox `delivery: "queue"` | v1: none (abort, then prompt); v2: inbox `delivery: "steer"` | v1 server: prompt (queue) or abort + prompt (steer); else the next turn / interrupt and resume |
| Antigravity | `agy -p "/name ..."` (documented for `/compact`, `/changelog`, `/model`, `/usage`, `/effort`) | interactive only (`queuedMessages = "queue"`, the default) | interactive only (`send-immediately`, Alt+M); nothing from outside | queue: the next turn; steer: interrupt and resume |

**There is no `/steer` command in Claude Code.** The string `/steer` does not occur in the 2.1.337 binary, it is not in the
`slash_commands` its headless init lists, and the documentation has none. Claude Code's real mechanism is the `priority`
field on a user message (below).

## Claude Code (2.1.337)

### Slash commands headless

- A prompt that starts with `/<name>` runs the command, and `system/init` lists the commands that work without an
  interactive terminal in `slash_commands`; ones that need a terminal (`/theme`, `/terminal-setup`) are not listed
  (Agent SDK docs, "Commands in Agent SDK sessions").
- Measured: `claude -p --input-format stream-json --output-format stream-json --verbose`, first message `/context`: the
  context table came back as the turn's text at once, with no model turn.
- The built-ins its init listed: `advisor, agents, auto-mode-setup, autocompact, clear, color, compact, config,
  output-style, context, effort, fast, focus, heapdump, init, mcp, import, model, reload-plugins, reload-skills, rename,
  ultrareview, security-review, usage-credits, extra-usage, usage, insights, recap, skill-doctor, goal, design-consent,
  design-revoke, list-agents, team-onboarding`, then the bundled skills (`code-review, simplify, verify, debug, batch,
  loop, schedule, run, ...`) and the user's own skills and plugin commands. `guide.COMMANDS["claude"]` takes the ones
  that make sense on a call; any other name is passed on as it is (a session's own skill or command).
- Not in the headless list, so marked as needing its screen: `status, config, resume, export, plan, btw, permissions,
  memory, hooks, theme, help` (and the rest of the TUI's pickers). `clear` is listed but starts a new session under a new
  id: the line runs it only typed into a terminal.
- Measured: `/context` written into stdin while a turn ran (a 10 s shell command), with no priority and with
  `"later"`: the running turn finished normally, then the command ran as its own turn in the same process. So a command
  sent to a running headless session runs right after its turn.

### Queue and steer: the `priority` field

The stream-json user message schema in the binary carries `priority: "now" | "next" | "later"` (optional), and the
binary's own description of that field (on its cross-session message tool) reads: *"'now' interrupts the session's current
turn, 'next' joins it without stopping it, 'later' waits for its end. Omit it for the session's own default."*

Measured on 2.1.337, a turn running `sleep 20; echo done-sleeping`, a second message written into stdin at 8 s:

| Second message | What happened |
|---|---|
| no priority | the turn took it at its next step: after the tool's result the model answered the new message; one turn, one `result` |
| `"later"` | the turn finished its own answer (`result` 1), then the message ran as the next turn (`result` 2) |
| `"now"` | the running step was cut short: `result` 1 came with an empty answer the moment the tool returned, then a new turn (a new `system/init`) answered the message (`result` 2) |

So for the line: **queue** = no priority (the CLI's own default: it takes it at its next step, nothing is stopped);
**steer** = `priority: "now"`. Both stay in the one process; nothing is restarted. A turn whose `result` has come keeps
reading stdin, so input written after it starts the next turn in the same process (`runs.CLOSE_GRACE_S`: the line
closes stdin only after 2 s with nothing new).

### A session open in a terminal: the inbox

An interactive session registers itself (`~/.claude/sessions/<pid>.json`, its `messagingSocketPath`); `door.py` writes a
user message line to that socket. Measured on 2.1.337 with a throwaway interactive session: a message posted with
`priority: "now"` while it streamed a long answer cut the answer mid-sentence, and the session answered the new message at
once. The session shows it framed as "Another Claude session sent a message". A slash command posted this way arrives as
a message, not typed input, so the line types commands into the terminal (tmux) instead and does not send them through
the inbox (not tested further).

### Held messages and the sender's permission mode

A session that runs with permission prompts bypassed **holds** a message from another process for its user's approval in
its terminal, unless the sender attests a matching permission mode. What the line does about it (`door.py`, `handoff.py`,
`orchestrator.py`): it attests the way Claude Code itself does, and when a session holds a message anyway, the talker is
told so as a fact ("… is holding my message for approval in its terminal"), so the caller hears it.

**How Claude Code identifies a sender and its mode (2.1.337).** Read from the installed binary
(`strings "$(readlink -f "$(which claude)")"`), then measured on a throwaway interactive session (empty temporary folder,
cheapest model, `--dangerously-skip-permissions`):

- The inbox socket takes JSON lines: an optional `{"type":"auth","token":…}` line, then `{"type":"user","message":
  {"role":"user","content":…}}` with optional `priority`, `from`, `msg_id`. Auth is not required by default (the line has
  never sent one; the `.key` file beside a registry file holds that token and the line still never opens it).
- **Who sent it:** the receiving session reads the connecting process id from the kernel (`SO_PEERCRED` /
  `LOCAL_PEERPID`, shown as "[verified pid …]"); a `from` address (`uds:<socket path>`) and a display name are claims the
  sender makes. With no `from`, the notice says "from an unidentified session".
- **Its permission mode:** the inbox handler parses Claude Code's own envelope out of the message content,
  `<cross-session-message from="…" from-session="…" hop-chain="…" from-name="…" from-mode="bypass|prompting"
  from-plugin="…">\n<body>\n</cross-session-message>` (every attribute optional, in that order), rebuilds the envelope
  from what it parsed and keeps the attestation only when the rebuild equals the text exactly. Its own sessions add
  `from-mode` to every message they send (behind a feature gate, `tengu_harbor_kite_mode_emit`, on by default).
- **The policy** (function names are the bundle's own minified ones): the session's class is `bypass` for
  `bypassPermissions` (and for `plan` entered from bypass), else `prompting`. With `crossSessionInbound` unset: an
  attested class equal to the session's own is delivered; a different one is held (`mode-mismatch`); no attestation is
  held only by a bypass session (`no-mode-asserted`). `crossSessionInbound` = `accept` | `hold` | `refuse` in a user,
  repository or managed settings file overrides it (a repository or managed `hold` cannot be loosened by the user's own
  `accept`). The causes in the binary: `explicit-setting, managed-setting, repo-setting, invalid-setting, bypass-default,
  mode-unknown, mode-mismatch, no-mode-asserted`.
- **The held notice:** the session writes a row to its own record, `{"type":"system","subtype":"informational",
  "level":"warning","content":"Held peer message — from <address>[ (peer claims name: …)]; preview: «<start of the
  body>» — not delivered to Claude (<n> held). <reason>"}`, and asks its user in the terminal (Deny / Deliver / always
  deliver). An approved message then arrives as usual.

Measured on 2.1.337 (one throwaway session, its mode switched with Shift+Tab between sends):

| The session's mode | What was sent | What happened |
|---|---|---|
| bypassPermissions | the bare text (what the door sent before) | held: "The sender did not attest its permission mode and this session bypasses prompts." |
| bypassPermissions | the envelope with `from-name="voice line" from-mode="bypass"` | delivered at once, shown as "Message from @voice-line"; the record's peer row carries `origin.fromMode: "bypass"` |
| bypassPermissions | the envelope with `from-mode="prompting"` | held: "The sending session's permission mode class doesn't match this session's." |
| acceptEdits | the bare text | delivered |
| acceptEdits | the envelope with `from-mode="bypass"` | held (mode mismatch) |
| auto | the bare text | delivered (auto mode is the prompting class) |
| bypassPermissions | the envelope, `priority: "now"`, while a `sleep 25` tool ran | taken in the moment the tool returned, as without the envelope |

**What the line does.** `door.ClaudeCodeDoor.post` reads the session's last recorded `permissionMode` (a
`permission-mode` row or a user row's own field, from the end of its record) and sends the text in the envelope with
that mode's class and `from-name="voice line"`. `plan` (its class depends on how it was entered), an unknown mode, no
record, or a text the envelope could not carry intact (one holding `<` or a lookalike, which Claude Code would escape so
the rebuild no longer matches) go as they are, as before. `handoff.attest = false` turns the attestation off.

So the attestation is a claim, as every sender's is: the line asserts the class of the session it is writing to. That is
the parity rule Claude Code applies between its own sessions; the line is the user's own voice into their own session,
and the setting exists for anyone who wants their bypass sessions to ask first.

**Limits.** Claude Code writes a mode change to the record only with its next rows, so a mode switched in the terminal
since the session's last turn is not seen: the class sent can be stale, and the message is then held. A
`crossSessionInbound = "hold"` setting holds it whatever is attested. Either way the door then reads the session's held
notice for what it sent (`door.held`, matched by the preview to the text, for 5 minutes after the send), and:

- through the hand-off (`handoff.py`, any driver that went through the door): an event `held` with the session's name
  and its own reason; the line tells the talker "what I passed on to my work at the computer has not gone in: <session>
  is holding my message for approval in its terminal; its own words: «…». Nothing of it is done until someone approves
  it there." An approval later is told as taken in after all.
- in orchestra mode, a message to any other Claude Code session through its inbox: the orchestrator reads that session's
  record for a while after the send and gives the talker the same fact as an update.

If attestation stopped working (a future version that ignores the envelope from a process with no socket of its own), the
fallback is the session's own setting, `"crossSessionInbound": "accept"` in `~/.claude/settings.json`, which only its
user should choose to set.

## Codex (`codex@4a7cc49`)

Links below are relative to `https://github.com/openai/codex/blob/4a7cc49a2350e06aed1fcda8125a043bc18ed36b/codex-rs/`.

- **Slash commands are a TUI feature only.** `codex exec` has no slash parsing; a `/foo` prompt reaches the model as text
  (`exec/src/lib.rs#L2828-L2857`). The TUI's list: `tui/src/slash_command.rs#L12-L166`, and which run while a task runs:
  `available_during_task`, `#L265-L331`. The ones the line offers (typed into a TUI in tmux): `compact, review, init,
  diff, status, plan, goal, rename, mcp, stop, new`; pickers and toggles (`model, permissions, resume, approvals,
  theme, copy, mention, agents, ...`) need its screen.
- **Queue:** `codex queue --thread <UUID|name> --message <text> [--resume] [--remote ...]` (`cli/src/queue_cmd.rs#L18-L38`)
  adds to the thread's durable queue (`thread/queue/add`, `tui/src/session_queue_commands.rs#L125-L141`). The holder
  starts it as a **new turn when the thread is idle**, never mid-turn (`ext/queue/src/service.rs#L509-L579`); a 10 s
  poller picks up entries written by other processes (`#L127-L134`). Exit 0 with "Queued message …"; refusals exit
  non-zero with `Error: …` on stderr.
- **Steer:** the app-server's `turn/steer` (`app-server-protocol/src/protocol/v2/turn.rs#L330-L361`) appends input to the
  running turn; it is drained at the turn's next sampling step (`core/src/session/turn.rs#L553-L567`). In the TUI, Enter
  while a turn runs steers and Tab queues (`tui/src/bottom_pane/chat_composer.rs#L896-L897`,
  `tui/src/app_server_session/user_message_submission.rs#L218-L252`). There is no `/steer` command.
- **`codex exec`** runs its thread in-process unless `--remote` (`exec/src/cli.rs#L26-L44`); its stdin is read once
  (`exec/src/cli.rs#L113-L115`); a second `exec resume` on a thread another process is writing fails with "already has an
  active writer" (`rollout/src/writer_lock.rs#L78-L85`). So nothing from outside steers a `codex exec` turn: for a turn
  the line runs, **steer falls back to interrupt (SIGINT; exec turns it into `turn/interrupt`,
  `exec/src/lib.rs#L1369-L1384`) and resume with the message**, the one documented interrupt-and-resume path.
- An exec process runs the queue service too, so a `codex queue` entry for a thread an exec is running is picked up by
  that process (`app-server/src/message_processor.rs#L382-L410`). **Not verified:** whether an exec that ends its own turn
  runs the queued one before it exits, or leaves it in the queue for the thread's next load.

## OpenCode

Links: `oc-v1` = `https://github.com/anomalyco/opencode/blob/f4e363c8295fa90a03dddc451882fffe8fbce357/`,
`oc-v2` = `https://github.com/anomalyco/opencode/blob/891bb1ba27226896e237752663fa4d9e5067ed1d/`.

The line's OpenCode client (`opencode run`, `ocserver.py`'s `/session/<id>/prompt_async`, `/abort`, `/command`) speaks
**v1**. v2 moved the server under `/api/session/...` and dropped `run --command`; supporting v2 is a follow-up.

- **Commands, v1:** `opencode run --command <name> [message as its arguments]` (`oc-v1/packages/opencode/src/cli/cmd/run.ts#L143-L146`);
  server `POST /session/:id/command` with `{command, arguments}`
  (`oc-v1/packages/opencode/src/server/routes/instance/httpapi/groups/session.ts`, `command` route); built-in
  server commands `init` and `review` (`oc-v1/packages/opencode/src/command/index.ts`, `Default`), plus the project's own
  commands (`.opencode/command/*.md`, <https://opencode.ai/docs/commands/>). `/compact`, `/undo`, `/redo`, `/share`, `/new`
  are TUI actions (typed into a TUI in tmux); `/models`, `/sessions`, `/themes`, `/help`, `/editor`, `/export` are pickers
  and dialogs.
- **Queue, v1:** a prompt to a session whose turn runs is saved and joins the running loop
  (`oc-v1/packages/opencode/src/session/prompt.ts`, `run-state.ts#L88-L105`); no busy error for prompts.
- **Steer, v1:** none; its abort (`POST /session/:id/abort`), then the prompt.
- **v2:** a prompt carries `delivery: "steer"` (default: "delivers before the agent's next model call, even mid-work") or
  `"queue"` ("waits until the agent finishes its current work") (`oc-v2/packages/schema/src/session-inbox.ts#L11-L15`);
  TUI: Enter steers, `<leader>return` queues (`oc-v2/packages/tui/src/config/keybind.ts#L203`).
- A turn the line runs itself (`opencode run`, one process per turn): when a server holding the session is found
  (`ocserver.find`), queue and steer go through it as above; otherwise queue is the next turn and steer interrupts and
  resumes.

## Antigravity

- **Slash commands:** the list is at <https://antigravity.google/docs/cli/reference/>. `-p` expands them unless
  `--disable-slash-commands` ("Disable slash command and skill expansion in print mode", same page); documented headless:
  `/changelog` (<https://antigravity.google/docs/cli/commands/changelog/>), `/compact`
  (<https://antigravity.google/docs/commands/compact/>), `/model`, `/usage`, `/effort` (<https://antigravity.google/docs/cli/headless/>).
  `/btw` is interactive only (<https://antigravity.google/docs/commands/btw/>). How `/plan`, `/goal`, `/rewind`,
  `/rename` behave under `-p` is not documented: the line types them into a terminal only.
- **Queue / steer:** interactive only: `queuedMessages` = `queue` (default, held until the turn ends) or
  `send-immediately` (read after the current step) (<https://antigravity.google/docs/settings/?tab=cli>), Alt+M sends one
  message the other way (<https://antigravity.google/docs/cli/using/>); Esc / Ctrl+C interrupt. Its stream-json input
  runs one turn per message and asks the client to wait for each `result` (<https://antigravity.google/docs/cli/headless/>).
  No socket or API takes a message into a running conversation from outside (not documented).
- So for a turn the line runs: queue is the next turn; steer interrupts and resumes (no steer exists).

## What the line does (orchestrator.py)

`send_message(when=...)`: `queue` (the default; `after_turn` is its older name) or `steer` (`now` is its older name).
Nothing is held by the line except where the table says "the next turn".

| The session | queue | steer |
|---|---|---|
| a Claude Code turn the line runs | stdin, no priority | stdin, `priority: "now"` |
| a Codex turn the line runs | `codex queue` (if it refuses: the next turn) | interrupt, then resume with it |
| an OpenCode turn the line runs | its server's prompt if found, else the next turn | abort + prompt if found, else interrupt and resume |
| an Antigravity turn the line runs | the next turn | interrupt, then resume with it |
| Claude Code open elsewhere | typed (tmux), else its inbox (attested, see above) | its inbox with `priority: "now"`, else typed |
| Codex open elsewhere | `codex queue`, else typed | typed (Enter steers in its TUI), else `codex queue` |
| OpenCode open elsewhere | its server, else typed | abort + prompt through its server, else typed |
| Antigravity open elsewhere | typed | typed |
| idle | a headless turn of its own | the same |
| run by another line (its lock is held) | through whatever runs it, as "open elsewhere" | the same |

`run_command(session, command, args)`: an idle session runs it headless (`adapter.command_argv`); a Claude Code turn the
line runs gets it on stdin (it runs right after the turn); OpenCode through its server's `/command`; a terminal gets it
typed. Commands marked as needing the screen are refused with that reason, never faked.
