# voice-line

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](pyproject.toml)

**Call your coding agents.** Hands-free voice control for AI coding agents: one voice, on your phone or in a browser,
that knows and drives every Claude Code, Codex, Antigravity, OpenCode and Gemini CLI session on your machine, with
speech-to-text and text-to-speech handled entirely on your own CPU.

<p align="center"><img src="docs/assets/ui-demo.gif" alt="The voice-line call page: pick-up briefing with word-by-word speaking highlight, multi-CLI tool rows under the orb, and live Voice and Tasks pickers" width="320"></p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <img alt="A phone or browser calls voice-line over WebRTC. voice-line hears and speaks on the machine and passes text to the talker, which drives your CLI sessions." src="docs/assets/architecture.svg" width="800">
</picture>

## Why it is different

- **One voice for all your sessions.** At pick-up it opens with what changed since the last call you actually heard
  (waiting prompts, unfinished turns, finished work, running sessions) in a few sentences. Then it reads, starts, steers,
  queues, approves and stops sessions with each CLI's own commands, one writer per session.
- **Built on the CLIs you already use, switchable live.** No new agent framework and no new API keys. The talker runs on
  Claude Code, Codex or Antigravity, with automatic failover (`copy.fallback`) when a provider hits its usage limit, and
  live **Voice** and **Tasks** (CLI, model and reasoning effort) pickers on the call page.
- **Never stops on its own voice.** When its voice leaks back into the microphone it keeps talking: 0 of 10 replies cut
  in every run, against 10 of 10 for LiveKit Agents and for Pipecat ([benchmarks](#benchmarks)).
- **Stops when you talk over it** in 0.47 s (median), and answers short turns as fast as the frameworks built only for
  voice: 1.90 s against 1.92 s.
- **Audio stays on your machine.** Echo gate, voice detection (Silero VAD), end-of-turn model (Smart Turn v3.2), speech
  recognition (Parakeet TDT 0.6B v2, with hot-reloaded vocabulary hints), optional speaker verification (WeSpeaker
  ResNet34-LM) and the voice (Pocket TTS, English-only) all run locally on the CPU. No GPU, no hosted speech service.
- **Cheap to keep talking.** About $0.04 per spoken answer in real use, with 97 % of the context served from the prompt
  cache.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/tiles-dark.svg">
  <img alt="Replies cut by its own echo: 0 of 10 (LiveKit Agents and Pipecat: 10 of 10). To stop when talked over: 0.47 s (rivals 0.66 s and 0.48 s). Short-turn answer gap: 1.90 s (rivals 1.92 s). About $0.04 per spoken answer, 97 % of context from cache." src="docs/assets/tiles.svg" width="800">
</picture>

## Try it in 2 minutes

```sh
curl -fsSL https://raw.githubusercontent.com/mdad-elec/voice-line/main/install.sh | sh
```

One line installs the `voice-line` command and starts `voice-line setup`. The wizard finds the coding CLIs you already
have signed in, downloads the CPU speech models and prints an address and a QR code. Open it, and your first call picks
up and tells you what each session did since your last call. Everything after this is detail.

## Quick start

You need Python 3.12 or later, a few free CPU cores and about 3 GB of disk, and at least one coding CLI installed and
signed in. It runs on Linux, macOS (Apple silicon) and Windows 11; on Windows, calls talk to one session (no orchestra
mode). See [Platforms](#platforms).

**1. Install**

```sh
curl -fsSL https://raw.githubusercontent.com/mdad-elec/voice-line/main/install.sh | sh
```

That installs the `voice-line` command (with [uv](https://docs.astral.sh/uv/), or pipx when uv is missing) and starts
`voice-line setup`. **Run the same line again to update**: it installs the latest `main`, waits for any active call to
end, and restarts the line's services if they run; your configuration stays as it is. `VOICE_LINE_REF=v0.2.0` picks a
branch, tag or commit, `VOICE_LINE_SETUP=no` skips the wizard. It reads the repository over HTTPS, or over SSH with your
key when HTTPS is refused.

From a checkout instead: `pipx install .` (on Linux add
`--pip-args="--extra-index-url https://download.pytorch.org/whl/cpu"` for PyTorch's small CPU build), `uv tool install .`,
or a virtual environment (`python3 -m venv .venv && .venv/bin/pip install .`).

**2. Configure**

The installer starts the wizard; run it again at any time:

```sh
voice-line setup            # arrow-key wizard with express defaults; safe to run again
voice-line doctor           # checks config, CLIs, permissions, services, models and key
voice-line enable           # writes service files, checks macOS permissions and starts services
voice-line restart          # waits for any active call to finish, then restarts the services
```

`voice-line setup` asks your name (so the talker can address you), finds the coding CLIs and attaches them, picks the
talker and its model, downloads the speech models for your machine's memory, makes the page key (optionally stored in
your system keychain) and prints the address and a QR code for your phone (Tailscale, the LAN or your own relay), picks
the sound set, installs the service and runs a self-test against a throwaway session. It changes nothing outside its
configuration file without a yes. `--answers FILE` or `--yes` runs it without questions. See [docs/setup.md](docs/setup.md).

<details>
<summary>What the wizard looks like</summary>

<img alt="voice-line setup: your name, the coding CLIs found and how each takes a message, the talker's CLI and model, and the speech models" src="docs/assets/setup-start.svg" width="800">

<img alt="voice-line setup: how a phone reaches the line, the tailscale serve commands, the address and its QR code" src="docs/assets/setup-reach.svg" width="800">

<img alt="voice-line setup: the sound set, the service files written and how to start them, the self-test" src="docs/assets/setup-finish.svg" width="800">

The screens are drawn from a real run on a stand-in machine (`docs/assets/make_wizard_screens.py`); the address and key
are made up.
</details>

Or by hand:

```sh
voice-line fetch-models     # shows each model's licence, asks, downloads (about 1 GB)
voice-line init-config      # writes ~/.config/voice-line/voice-line.toml, every setting annotated
voice-line make-key         # the page key, in ~/.config/voice-line/key
```

Set three things in the file:

```toml
[session]
provider = "claude"      # the CLI the talker runs on: claude, codex or agy

[copy]
model = "sonnet"         # the talker's model; switchable live on the call page

[orchestra]
on = true                # one voice for all your sessions
```

`voice-line check-config` prints the result with secrets masked and names anything missing.

**3. Call**

```sh
voice-line serve         # the line
voice-line rtc           # the WebRTC leg, in a second terminal
```

Open `http://127.0.0.1:8820/?k=<your key>` on the same machine and press Call. To call from a phone, put an HTTPS front
end before both processes and set `rtc.mode = "live"`; `tailscale serve` is the shortest way
([example](deploy/macos/README.md#reaching-the-line-from-a-phone)). To run in the background, `voice-line enable` writes
and starts the system services, or `voice-line install-service` writes systemd units, launchd agents or Task Scheduler
tasks without starting them.

## How it works

The phone's audio arrives over WebRTC. The line cancels its own voice, checks optional speaker verification and distant
sound suppression, finds where your turn ends with Smart Turn, transcribes your speech on CPU with Parakeet TDT (using
your editable `vocab.txt` hints), and passes the text to the **talker**: a fresh session of your chosen coding CLI seeded
with a session index, live state cards, and what changed since the last call you heard.

The talker answers in short spoken sentences, streamed into Pocket TTS as they are written (with word-by-word highlight
on the call page and CLI-badged tool rows under the orb), and drives your sessions through its tools:

| Tool | Does |
|---|---|
| `list_sessions`, `read_session`, `read_cards`, `search_sessions` | lists sessions across CLIs, reads full transcripts and live state cards, and searches session history |
| `start_session`, `fork_session` | starts a new session (guarding against duplicate sessions in the same folder) or forks one |
| `send_message`, `run_command` | queues or steers a turn, or runs a CLI's own slash commands (second approval gate on critical actions) |
| `answer_prompt` | answers a waiting permission prompt, question or plan on your spoken word |
| `stop_session` | interrupts a running turn, or closes a managed terminal session cleanly |
| `set_model`, `set_effort`, `set_permission` | changes a session's settings live where supported, else from its next turn |
| `check_topic`, `manage_memory` | checks newer cross-session edits before relaying an answer; saves preferences and ignored topics across calls |

What those sessions report comes back into the call between turns, never over your voice or the talker's. Sessions run
headless or in real managed terminal windows (`orchestra.windows = "real"`), survive a voice-line restart via spool
adoption, and never have two writers at once: messages into an interactive terminal go through that CLI's own channel
or tmux, or are refused. Open `/calls/?k=<your key>` (the **Log** link on the call page) to inspect every call's
transcript, tool calls, timings and live work.

There is a second, simpler mode: with `orchestra.on = false` and `session.id` (or `session.pick = "latest"`), each call
talks to a fork of that one session, which already holds its whole history. Design notes:
[docs/design.md](docs/design.md) (turn-taking, the floor, hearing), [docs/orchestrator.md](docs/orchestrator.md) (tools,
state cards, freshness, memory and each CLI's commands), [docs/handoff.md](docs/handoff.md) (passing work to a session),
[docs/cli-commands.md](docs/cli-commands.md) (per-CLI queues, steering and held messages).

## Supported CLIs

| CLI | Talker runs on it | Sessions it drives |
|---|---|---|
| Claude Code (`claude`) | yes | read, start, resume, queue, steer (`priority: "now"`), fork, slash commands, prompts, stop, live settings |
| Codex CLI (`codex`) | yes | read, start, resume, queue (`codex queue`), fork, prompts (tmux), stop, settings |
| Antigravity (`agy`) | yes | read (step logs), start, resume, queue/steer, slash commands, prompts (tmux), stop, settings |
| OpenCode (`opencode`) | no | read, start, resume, server prompt/abort, fork, slash commands, stop, settings |
| Gemini CLI (`gemini`) | no | read, start, resume, slash commands, stop, settings |

On the call page, the **Voice** picker switches the active talker CLI and model live (persisted across restarts), and the
**Tasks** picker sets the default CLI, model and reasoning effort for newly started sessions without changing existing
ones. The line uses each CLI's documented headless commands plus some of its internal files (session stores and records),
which can change with any release.

## Configuration

Everything lives in one TOML file, found at `--config PATH`, else `$VOICE_LINE_CONFIG`, else `voice-line.toml` at the
root of a checkout, else `~/.config/voice-line/voice-line.toml`. Every setting can also be set as an environment variable
`VOICE_LINE_<SECTION>_<KEY>`. [`voice-line.example.toml`](voice-line.example.toml) lists them all with defaults and
units; the ones you are likely to touch:

| Setting | What it changes |
|---|---|
| `session.provider`, `copy.model`, `copy.fallback` | talker CLI (`claude`, `codex`, `agy`), model, and automatic failover list on usage limits |
| `orchestra.clis`, `orchestra.default_cli` / `default_model` / `default_effort` | which CLIs the talker sees (all five by default) and defaults for new worker sessions |
| `orchestra.digest_hours`, `orchestra.windows` | how far back pick-up digests reach (default 24 h), and managed terminal windows (`real`, `log`, `off`) |
| `hearing.engine`, `hearing.vocab_file` | solo `parakeet` by default (optional `moonshine` or `whisper` second ear) and hot-reloaded `vocab.txt` hints (`voice-line vocab`) |
| `speaker.on` | local speaker verification (`voice-line voice enroll`) so TVs, videos and other voices in the room are ignored |
| `speech.voice` | the Pocket TTS voice (default `alba`, English-only; check its licence in [THIRD_PARTY.md](THIRD_PARTY.md)) |
| `sounds.set`, `event_sound` | packaged sound sets (`retro`, `minimal`, `warm`) for working and event states, or your own files (`voice-line sounds`, [docs/sounds.md](docs/sounds.md)) |
| `rtc.mode`, `rtc.turn_urls` | real calls over the network, and your own TURN server |

An unknown key or a wrong type stops the start with one message naming it (exit 78).

## Platforms

| Platform | Support |
|---|---|
| Linux | Supported ([install script](deploy/linux/install.sh)) |
| macOS 14+ (Apple silicon) | Supported, tested in CI ([`.buildkite/pipeline.yml`](.buildkite/pipeline.yml), [notes](deploy/macos/README.md)) |
| Windows 11 (x64) | Supported, verified. Orchestra mode (one voice for all sessions) is not available: a call talks to one session ([notes](deploy/windows/README.md)) |

On macOS, `voice-line doctor` checks Automation, folder access and Accessibility permissions, and `voice-line enable`
requests them up front. Everything the line asks of the operating system is in `voice_line/system.py`; the differences
are listed in [docs/platforms.md](docs/platforms.md).

## Privacy

- **No audio leaves the machine.** Speech-to-text (Parakeet TDT), text-to-speech (Pocket TTS), voice activity (Silero
  VAD), turn detection (Smart Turn v3.2) and optional speaker verification (WeSpeaker ResNet34-LM) run locally on the
  CPU, from models fetched once at pinned revisions and loaded offline.
- **The text of what you say goes to your coding CLI's model**, exactly as if you had typed it there.
- The line and the WebRTC leg serve HTTP on loopback only. With `rtc.mode = "live"`, the call's media (ICE over UDP)
  uses the machine's network addresses. The page needs a key (from a 0600 file or your system keychain via
  `line.key_command`), which travels in the page address.
- Call records, state cards, cross-call memory and the voice thread are plain text files under
  `~/.local/state/voice-line`. On Linux and macOS the folder has mode 0700, so only you can read them; on Windows the
  user profile's permissions apply.

See [SECURITY.md](SECURITY.md) for what counts as a vulnerability and how to report one.

## Benchmarks

### Audio path: vs LiveKit Agents and Pipecat

Same harness for all three stacks: the same recogniser, voice and synthetic callers, and a fixed scripted model in
place of the AI so that only the voice pipeline differs, measured from the recorded audio. Full method, tables and
limits: [benchmarks/README.md](benchmarks/README.md). A first goal-level pilot (real coding session end to end) is in
[benchmarks/goal/README.md](benchmarks/goal/README.md).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/timing-dark.svg">
  <img alt="Median seconds. Answer gap, short turns: voice-line 1.90, LiveKit Agents 1.92, Pipecat 1.92. Long turns: 2.10, 2.21, 1.88. Stops when talked over: 0.47, 0.66, 0.48." src="docs/assets/timing.svg" width="760">
</picture>

**Where it is behind today:** long-turn answers against Pipecat (2.10 s against 1.88 s), the first sound after a call
connects against LiveKit (1.07 s against 0.92 s), CPU while speaking (1.30 cores; Pipecat 0.80) and memory (2.9 GB;
Pipecat 2.2 GB), and a cold start of about 12 s to the first sound. With a real model the model's own wait dominates
every stack: about 1.2 s to Claude's first word, about 6 s on Codex, which returns whole messages. The echo test adds the
echo after the browser's own echo canceller, and every number comes from one CPU-only machine.

### Coding-agent voice modes (in progress)

A head-to-head benchmark comparing `voice-line` against built-in coding-agent voice products (Antigravity `/voice duplex
on` and ChatGPT Voice desktop) across three realistic calls (multi-CLI morning catch-up, mid-task change of plan on
speakers with barge-in, and walk-away / call-back with permission prompts and cross-session freshness) is being run on a
unified virtual audio loopback rig (`BlackHole 2ch` + `16ch`). Results will be added here once the rival runs complete.

## Contributing

The test suite is hermetic (no model, network, browser or CLI session):

```sh
python -m unittest discover -s tests
```

[CONTRIBUTING.md](CONTRIBUTING.md) covers the page check, the audio benches and the commit style;
[CHANGELOG.md](CHANGELOG.md) lists what changed. Taking part means following the
[code of conduct](CODE_OF_CONDUCT.md).

## Licence

MIT License, copyright mdad-elec. See [LICENSE](LICENSE). The speech models have their own licences (MIT and CC-BY-4.0,
and some voices are non-commercial): [THIRD_PARTY.md](THIRD_PARTY.md).
