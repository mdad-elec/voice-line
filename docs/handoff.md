# The hand-off

How what the line passes on reaches the working session: the copy's `[flag: …]` markers and a call's started and ended
markers; in orchestra mode, the talker's messages to the working session (`session.id` or `session.pick`) while that session is open in a terminal. One module,
`voice_line/handoff.py`, with three drivers and a watch over every hand-off. The settings are the `[handoff]` section of
`voice-line.toml` (see `voice-line.example.toml`).

## Why

On a call in November 2026 the working session was a Claude Code session wrapped by another program (a gateway that drives it
over the SDK for a chat app). The copy worked. Its `do` flags went in through the session's inbox socket and each one started
a turn. But every tool call in those turns came back

    PreToolUse:Bash hook error: The … run is no longer active.

with `permissionDecision: reject (hook)` in the record: that program allows tools only inside a run it started itself, and a
message through the inbox does not start one. The work was lost three times without a word. Two things were wrong: the
inbox is not a universal way in, and nothing checked that a hand-off turned into work.

## The drivers

`handoff.driver = "auto" | "inbox" | "headless" | "command"`. Empty (the default) is the platform's own: `inbox` on Linux and
macOS, which is what the line did before this module; `headless` on Windows, where the line has no inbox transport
(`voice_line/system.py`).

| Driver | How | The turn runs with | Fits |
|---|---|---|---|
| `inbox` | the session's inbox socket (`door.ClaudeCodeDoor`), or `codex queue` for Codex | the permissions of the process that holds the session | a session open in a terminal |
| `headless` | the session's CLI, one process per turn, against the session itself | that CLI's own settings and permission mode | a saved session no process holds |
| `command` | `handoff.command`, the text on its stdin, `$HANDOFF_SESSION_ID` = the session id | whatever the command starts | a session another program wraps |

**auto:** `handoff.command` set → `command`; a live process holds the session → `inbox`; otherwise → `headless` when the CLI
and the session's record are there; otherwise `inbox` (its refusal is held, as before). The choice is made per hand-off. For
Codex the inbox rule is skipped: a Codex door says only that the thread is saved.

### headless

- Claude Code: `claude -p --resume <session> --output-format stream-json --verbose [handoff.args]`, the text on stdin. Never
  `--fork-session`: the turn belongs in the session's own record. `handoff.args` may not hold `--fork-session`, `--continue`,
  `--session-id` or another `--resume`; the line refuses to start.
- It runs **in the session's own folder** (the last `cwd` in its record). Resumed from elsewhere, Claude Code moves the
  session to the folder it was started in. No known folder: it fails and says so.
- Codex: `codex exec resume <session> --json [handoff.args] <text>`, in `session.working_dir` when set.
- **One writer.** Two processes resuming one session both write to one transcript. So one hand-off turn runs at a time; one
  that comes while a turn the line started runs goes in as the next turn, and everything that came meanwhile goes in as
  one turn, in order. A session held by another live process is never resumed beside it: the hand-off goes in through
  that process at once (Claude Code: its inbox). Only when that process takes nothing from outside does the hand-off wait
  up to `handoff.hold_s` (600 s) for it to let go, then it is told as not gone in, with the process's own reason.
- The CLI's own messages are the confirmation: `system/init` under the same session id = started; another id = a copy
  (failure); `result` with `is_error` or a subtype other than `success` = failure with its text; an exit without a result =
  failure with the CLI's last words.
- Plain `subprocess` on every system. Children start in their own process group (`system.child_options`). A hand-off's turn
  is not stopped when the line stops: the work goes on.

### command

`handoff.command` is split as the system's shell would split it (`system.split_command`: POSIX rules on Linux and macOS,
cmd.exe quoting on Windows); no shell runs it. Name programs by full path: a service's `PATH` is short. One run per
hand-off, one at a time, in order. Exit 0 means it was handed over; a non-zero exit is a failure with its exit status and the
last two lines of its stderr. `check-config` masks the command (it may hold a key).

## The watch: never silent

`handoff.watch_s` (0: off, the default). With a watch, every hand-off is confirmed or reported. **Started** = the CLI's start
message (headless); or the record showing the text taken in (a peer message read, a prompt row, typed); or, for a command,
any turn in the record after it ran (its exit 0 when there is no record to follow). Then:

- no start within `watch_s` → **failed** "no turn started on it within N s"; a start after that → **late**;
- a tool call refused in the turn it started (`record.py`'s `refused` fact) → **failed**, told once, with the refusal's own
  words; under the inbox it also says what would work;
- the driver's own errors (exit status, the CLI's words, a copy, a session held elsewhere) → **failed**, with or without the
  watch;
- to go in as the next turn after one the line started, or held by a process that takes nothing from outside → **waiting**.

The line writes each into the call record (`hand-off: taken in (headless)`, `hand-off: failed: …`) and gives failed, waiting
and late to the copy as an update, at its next free moment, as its own memory: "what I passed on to my work at the computer did
not go through: <reason>. Nothing of it is being done there." A failure with no call open is told at the next pick-up.

A session that bypasses permission prompts may **hold** a hand-off that came through its inbox for approval in its
terminal (docs/cli-commands.md, "Held messages and the sender's permission mode"). The line attests its messages so that
does not happen; when it does anyway, the session's own held notice is read from its record and told at once, with or
without the watch: **held** "<session> is holding my message for approval in its terminal; its own words: «…»". An
approval later is told as taken in after all; a held hand-off never times out as failed.

The watch reads the working session's record. If the program that wraps the session gives it a new Claude Code id (a
reset, a restart), a fixed `session.id` goes stale: the watch sees no turn and reports a hand-off as failed while it runs.
Leave `session.id` empty and let the line find the session instead (below).

## Finding the session: session.pick

`session.id` is a fixed id. A program that wraps Claude Code starts a new session under a new id whenever it restarts its
own, so the line can look the session up instead, when it starts and again at the start of every call (`voice_line/pick.py`):

```toml
[session]
provider = "claude"
id = ""                                       # (a fixed id here overrides the lookup)
pick = "latest"
pick_folder = "/path/to/the/wrapper's/workspace"
pick_contains = "a marker the wrapper puts in each session's first prompt"
```

`latest` is the session whose record (`~/.claude/projects/<folder>/<id>.jsonl`) was written to last among those in
`pick_folder` whose first 512 KB hold `pick_contains` (a text inside a prompt is matched as it was typed, its quotes
escaped as the record stores them). When a call starts on a different session than the last, the line logs it and moves
its door, the record it follows, the copy it forks and the hand-off to the new one (in orchestra mode, the hand-off). A
lookup that finds nothing keeps the session the line had; at the line's start it refuses with what was looked for.

## Orchestra mode

With `orchestra.on = true` the line has no working session of its own, so its markers do not go through the hand-off. When
`session.id` is set, the hand-off carries the talker's `send_message` to that one session while it is open in a terminal
(`orchestrator.inbox_post`); other sessions open in a terminal get their inbox, as before. The record is not followed there:
a command's exit 0 confirms it. With `session.pick` the hand-off's session is the one found at the call's start.

## A session another program wraps

If the working session is driven by a program that keeps a Claude Code process open (an SDK host, a gateway), the inbox's
turns may have their tools refused. Point the line at that program's own way to start a turn:

```toml
[handoff]
driver = "command"
command = "/full/path/to/the-program send --session <its key for that session> --message-file /dev/stdin"
watch_s = 30.0
```

For an OpenClaw gateway, the command is `<node> <openclaw> agent --session-key <the gateway's key for that session>
--message-file /dev/stdin --timeout 3600`: a real gateway run in the same session, with its tools, and the reply not
delivered to the chat app (no `--deliver`). The gateway gives the Claude Code session a new id when it restarts its own
session, so name it with `session.pick` (above) rather than a fixed `session.id`: for example `pick_folder` = the gateway's
workspace and `pick_contains` = the channel marker the gateway writes into each session's first prompt. The copy forks
that session and the line follows its record.

## Tests

`tests/test_handoff.py` (drivers, the watch, the choice, the settings, the platform seam; fake CLIs in
`tests/fake_harness.py`), `tests/test_handoff_facts.py` (the record's `refused` and `prompt` facts),
`tests/test_line_handoff.py` (a failure reaches the copy and is said; refused tools under the inbox; a failure with no call
open is told at the next pick-up; a held hand-off is told; the defaults change nothing; orchestra mode),
`tests/test_server_handoff.py` (and `session.pick` followed at a call's start), `tests/test_session_pick.py`,
`tests/test_door_attest.py` (the attestation and the held notices).

## Seen on a Mac

Against a throwaway Claude Code session in a scratch folder (headless, a small model), through the WebRTC leg with
`tools/rtc_call.py`: a spoken "run the date command and write proof.txt" was flagged, the headless turn started 2.6 s later,
the file was written, and the copy said so 17 s after the flag. Two flags 7 s apart: the second waited, then went in when the
first turn ended. A command that exits 2 was told in the call 10 s later. The command driver against a throwaway OpenClaw
session key gave a gateway run with its tools. Not seen: Codex headless against a real Codex CLI; Windows.
