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
once. The session shows it framed as "Another Claude session sent a message". A session running with permission prompts
bypassed **holds** such a message for approval ("Held peer message … the sender did not attest its permission mode")
unless its `crossSessionInbound` setting is `accept`. A slash command posted this way arrives as a message, not typed
input, so the line types commands into the terminal (tmux) instead and does not send them through the inbox (not tested
further).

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
| Claude Code open elsewhere | typed (tmux), else its inbox | its inbox with `priority: "now"`, else typed |
| Codex open elsewhere | `codex queue`, else typed | typed (Enter steers in its TUI), else `codex queue` |
| OpenCode open elsewhere | its server, else typed | abort + prompt through its server, else typed |
| Antigravity open elsewhere | typed | typed |
| idle | a headless turn of its own | the same |
| run by another line (its lock is held) | through whatever runs it, as "open elsewhere" | the same |

`run_command(session, command, args)`: an idle session runs it headless (`adapter.command_argv`); a Claude Code turn the
line runs gets it on stdin (it runs right after the turn); OpenCode through its server's `/command`; a terminal gets it
typed. Commands marked as needing the screen are refused with that reason, never faked.
