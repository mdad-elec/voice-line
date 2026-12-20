# Changelog

Notable changes, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions
follow [Semantic Versioning](https://semver.org/).

## Unreleased

- Approvals on a call (`[approvals]`, docs/approvals.md): say yes to something waiting on you on your platform (DSS first).
  The line records the call as yours with your own bearer, reads the item back in the platform's own words, and sends your
  plain yes on the platform's answer route only after the read-back played whole and your voice began after it; anything
  else answers nothing. The talker only names the item and hears what the platform recorded.
- The orb shows only the call's own tool calls. The tool calls of sessions the talker sent work to (a review, an
  Antigravity plan) no longer appear under the orb or play tool sounds as if the call made them;
  `orchestra.session_tools = true` brings them back. Their work still reaches the talker between turns.
- Page: tool calls under the orb show again after the line restarts. Row ids start again at 1 on a restart, and a page left
  open across it took the new rows for ones it had seen long ago and never showed them; every hello now resets what it saw.
- Antigravity open in tmux: the line finds the process that has a conversation open (it holds
  `presence/<id>.lock`) and types the message as keys, since Antigravity's input ignores a bracketed paste. Checked on a
  real agy in tmux: the message started a turn.
- Antigravity sessions read like Codex ones: the line reads each conversation's step log on disk
  (`~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript_full.jsonl`), so `read_session`, the call's
  digest and live updates show its prompts, replies, tool calls and results, not only the turns run from the line. Its
  folder comes from `history.jsonl` (or its subagents), and subagent conversations are no longer listed as sessions.
- Hearing: a short sound whose two readings share no word ("Thanks." / "East east east east") is noise the recognisers
  made words of, and is dropped quietly instead of becoming the caller's turn and cutting my answer. A shared word, the
  same short answer in other words ("Yeah." / "Yep.") and a Yes/No conflict still reach the call.
- The talker (orchestra mode) hands long work to the session it belongs to, or starts one, instead of digging through
  transcripts and files itself on the call; when it is not obvious which session should take it, it asks the caller.
- One-line install and update: `curl -fsSL https://raw.githubusercontent.com/mdad-elec/voice-line/main/install.sh | sh`
  installs the command with uv (or pipx) and starts `voice-line setup`; run again, it updates to the latest `main` and
  restarts the line's services when they run this install (services running another copy are named and left alone).
  macOS and Linux; HTTPS, else SSH for a private repository. The README shows the wizard's screens, drawn by
  `docs/assets/make_wizard_screens.py` from a real run on a stand-in machine.
- `voice-line setup`: the sounds step asks for a sound per state only on a yes (`sound_states`), and no longer lists all
  35 packaged sounds in each question.
- Sound sets: `sounds.set` picks `retro` (the default: the original six sounds and five new ones), `minimal` (pure sine
  tones) or `warm` (soft mallet tones) for every state. A state's own setting still wins. All are synthesised by
  `tools/sounds/make_state_sounds.py`, Apache-2.0 like the code, and each is checked against the voice detector.
- Event sounds (`[event_sound]`, a level each): sent, finished, needs you, held and error, played once on a call when the
  hand-off or the orchestrator reports them. `voice-line sounds` lists the sets and plays them at the line's levels;
  `voice-line setup` asks for a set. `docs/sounds.md`.
- `voice-line setup`: the line set up step by step, interactive or from an answers file (`--answers`, `--yes`), and safe
  to run again (an existing file is backed up once before the first change). Your name for the talker, the coding CLIs and
  how each takes a message, the talker and its model, the speech models for this machine's memory, how a phone reaches the
  line (Tailscale, LAN, relay) with the page key (optionally in the system keychain) and a QR code, the sounds, the service
  with a health check, and a self-test against a throwaway Claude Code session. Nothing outside the configuration file is
  changed or run without a yes. Claude Code's `crossSessionInbound` setting is explained and merged into its settings only
  on an explicit yes, after a backup. `docs/setup.md`.
- `voice-line doctor`: one line per check (configuration, orchestra mode, the session and whether it is stale, held
  messages, CLIs, services, models, page key) with what to do; `--fix` adds the settings an older file lacks.
- `line.caller_name`: how the talker addresses you. It is kept in your configuration only and goes into the talker's
  instructions in orchestra and single-session mode. Empty (the default), the talker says "the caller" as before.
- A configuration file that lacks a setting deciding how the line works (`orchestra.on`, `session.provider`, `copy.model`,
  `line.caller_name`, `handoff.attest`) is still loaded with its default, and `check-config` and the line's log name it.
- Claude Code inbox: the line's messages carry Claude Code's own attestation of a permission mode (its
  `<cross-session-message from-mode="…">` envelope, the class of the session's last recorded mode), so a session that
  bypasses permission prompts takes them instead of holding them for approval. When a session holds one anyway, the line
  reads the session's own held notice and the talker is told "<session> is holding my message for approval in its
  terminal", through the hand-off and in orchestra mode alike; never silence. `handoff.attest` turns the attestation off.
  The mechanism and its measurements: `docs/cli-commands.md`.
- `session.pick`: the working session can be found instead of named (the latest session in a folder whose record holds a
  given text), when the line starts and again at every call's start, so a wrapper that restarts its session under a new
  id no longer leaves the line on a stale `session.id`. A fixed `session.id` still overrides it. `docs/handoff.md`.
- Orchestra: the talker's messages go into a session at once, never held by the line and never answered with "busy".
  `send_message` takes `when = queue` (the default: the CLI's own queue) or `steer` (the CLI's own way to cut in:
  Claude Code's `priority: "now"`, OpenCode's abort, an interrupt and resume only where a CLI has no steer); `now` and
  `after_turn` still work. A session another process holds gets the message through that process. A new `run_command`
  tool runs a session's own slash commands the way its CLI takes them; the guide lists them per CLI. Sources and
  measurements: `docs/cli-commands.md`.
- Hand-off: a session another process holds gets the hand-off through that process's inbox at once instead of failing
  after `handoff.hold_s`.
- Default state sounds: six sounds made for the line (synthesised from scratch, Apache-2.0 like the code) are packaged and
  used when no sound file is set, so the line has its sounds out of the box. The hearing sound is now on by default; the
  tool sound ends with a chirp after calls that ran 4 s or more; the thinking sound repeats every 5 s and changes at 8 s and
  20 s; the levels are -17 dBFS (hearing, tool) and -20 dBFS (the rest). A sound file you set still replaces them, and
  `builtin:<name>` names a packaged one. Sound files are now read with PyAV, so no ffmpeg program is needed to start the
  line. `tools/sounds/make_state_sounds.py` regenerates them; `docs/sounds.md` describes them.
- Windows 11 verified: install, models and a call through the WebRTC leg (`deploy/windows/README.md`). The start
  script reports a stopped process's exit code.
- Continuous integration on Linux and macOS for every pull request; the full suite passes on macOS.
- Community files (code of conduct, issue and pull request templates), Dependabot, `.editorconfig`, and the package's
  metadata (authors, keywords, classifiers, project URLs).

## [0.1.0] - 2026-12-05

The first public release.

**Calls**

- Call from a phone or a browser over WebRTC. Echo gate, voice detection, Smart Turn, the Moonshine and Parakeet
  recognisers and the Pocket TTS voice all run on the local CPU; no audio leaves the machine.
- The reply's text shows on the call page ahead of the voice, with a line under the orb for each tool call. One link
  opens the call, and it keeps going behind another app on iOS.
- Short state sounds while it works: one while your words are read, one per tool call, and a thinking sound that changes
  over a long think. They never play over a voice.
- Turn-taking: your words are read at your first short pause, a short turn can end early on Smart Turn, and session
  updates wait until nobody is speaking.

**Sessions**

- Orchestra mode (`orchestra.on = true`): one voice for every Claude Code, Codex, OpenCode and Antigravity session on
  the machine. At pick-up it tells you what each session did since the last call; during the call it lists, reads,
  starts, steers, queues, forks and stops sessions and changes their model, effort and permissions, one writer per
  session (`docs/orchestrator.md`).
- Single-session mode (`orchestra.on = false`): each call talks to a copy of one session, which holds its whole history.
- Hand-off (`docs/handoff.md`): inbox, headless and command drivers for passing work to a session; the caller is told
  when it did not go through.

**Install and platforms**

- One package (`voice_line`), the `voice-line` command and one annotated configuration file
  (`voice-line init-config`); installs with pip, pipx or uv.
- Linux, macOS (Apple silicon) and Windows. `voice-line install-service` writes systemd units, launchd agents or Task
  Scheduler tasks. Orchestra mode is not available on Windows.

**Benchmarks**

- The comparison with LiveKit Agents and Pipecat, and a goal-level pilot (`benchmarks/`).

Licensed under Apache-2.0.

[0.1.0]: https://github.com/mdad-elec/voice-line/releases/tag/v0.1.0
