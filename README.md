# voice-line

[![tests](https://github.com/mdad-elec/voice-line/actions/workflows/tests.yml/badge.svg)](https://github.com/mdad-elec/voice-line/actions/workflows/tests.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

**Call your coding agents.** Hands-free voice control for AI coding agents: one voice, on your phone or in a browser,
that knows and drives every Claude Code, Codex, OpenCode and Antigravity session on your machine, with speech-to-text and
text-to-speech handled entirely on your own CPU.

<p align="center"><img src="docs/assets/demo.gif" alt="A call: the line starts, reads your sessions, and tells you what they did since your last call" width="300"></p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <img alt="A phone or browser calls voice-line over WebRTC. voice-line hears and speaks on the machine and passes text to the talker, which drives your CLI sessions." src="docs/assets/architecture.svg" width="800">
</picture>

## Why it is different

- **One voice for all your sessions.** At pick-up it already knows what each session did since your last call
  (finished, failed, committed, waiting for you) and tells you in a few sentences. Then it reads, starts, steers, queues
  and stops sessions for you with each CLI's own commands, one writer per session.
- **Built on the CLIs you already use.** No new agent framework and no new API keys: it runs the coding CLIs you have
  installed and signed in to.
- **Never stops on its own voice.** When its voice leaks back into the microphone it keeps talking: 0 of 10 replies cut
  in every run, against 10 of 10 for LiveKit Agents and for Pipecat ([benchmarks](#benchmarks)).
- **Stops when you talk over it** in 0.47 s (median), and answers short turns as fast as the frameworks built only for
  voice: 1.90 s against 1.92 s.
- **Audio stays on your machine.** Echo gate, voice detection, end-of-turn model (Smart Turn), two speech recognisers
  (Moonshine and Parakeet) and the voice (Pocket TTS) all run locally on the CPU. No GPU, no hosted speech service.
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
`voice-line setup`. **Run the same line again to update**: it installs the latest `main` and restarts the line's services
if they run; your configuration stays as it is. `VOICE_LINE_REF=v0.2.0` picks a branch, tag or commit,
`VOICE_LINE_SETUP=no` skips the wizard. It reads the repository over HTTPS, or over SSH with your key when HTTPS is
refused.

From a checkout instead: `pipx install .` (on Linux add
`--pip-args="--extra-index-url https://download.pytorch.org/whl/cpu"` for PyTorch's small CPU build), `uv tool install .`,
or a virtual environment (`python3 -m venv .venv && .venv/bin/pip install .`).

**2. Configure**

The installer starts the wizard; run it again at any time:

```sh
voice-line setup            # asks step by step; Enter takes the default; safe to run again
voice-line doctor           # checks it all, says what to do
```

`voice-line setup` asks your name (so the talker can address you), finds the coding CLIs and attaches them, picks the
talker and its model, downloads the speech models for your machine's memory, makes the page key and prints the address
and a QR code for your phone (Tailscale, the LAN or your own relay), picks the sounds, installs the service and runs a
self-test against a throwaway session. It changes nothing outside its configuration file without a yes. `--answers FILE`
or `--yes` runs it without questions. See [docs/setup.md](docs/setup.md).

<details open>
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
provider = "claude"      # the CLI the talker itself runs on: claude or codex

[copy]
model = "sonnet"         # the talker's model; a fast one suits a call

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
([example](deploy/macos/README.md#reaching-the-line-from-a-phone)). To run in the background,
`voice-line install-service` writes systemd units, launchd agents or Task Scheduler tasks for your install and starts
nothing.

## How it works

The phone's audio arrives over WebRTC. The line cancels its own voice, finds where your turn ends, reads your words with
two recognisers and passes the text to the **talker**: one session of your coding CLI, started fresh for each call and
seeded with how each CLI works, an index of your sessions and a digest of what changed since the last call. The talker
answers in short spoken sentences, streamed into the voice as they are written, and works through its tools:

| Tool | Does |
|---|---|
| `list_sessions`, `read_session` | finds sessions in the CLIs' own stores and reads their transcripts |
| `start_session`, `fork_session` | starts a new session, headless, or forks one |
| `send_message` | sends now (steers a running turn) or after the current turn |
| `stop_session` | interrupts a running turn |
| `set_model`, `set_effort`, `set_permission` | changes a session's settings |

What those sessions report comes back into the call between turns, never over your voice or the talker's. A session open
in a terminal is never written to by two programs: messages go through that CLI's own queue or are refused.

There is a second, simpler mode: with `orchestra.on = false` and a `session.id`, each call talks to a fork of that one
session, which already holds its whole history. Design notes: [docs/design.md](docs/design.md) (turn-taking, the floor,
hearing), [docs/orchestrator.md](docs/orchestrator.md) (the tools and each CLI's commands),
[docs/handoff.md](docs/handoff.md) (passing work to a session).

## Supported CLIs

| CLI | Talker runs on it | Sessions it drives |
|---|---|---|
| Claude Code (`claude`) | yes | read, start, resume, steer a running turn, fork, stop, settings |
| Codex CLI (`codex`) | yes | read, start, resume, fork, stop, settings |
| OpenCode (`opencode`) | no | read, start, resume, fork, stop, settings |
| Antigravity (`agy`) | no | list, start, resume, stop, settings |

The line uses each CLI's documented headless commands plus some of its internal files (session stores and records),
which can change with any release.

## Configuration

Everything is in one TOML file, found at `--config PATH`, else `$VOICE_LINE_CONFIG`, else `voice-line.toml` at the root
of a checkout, else `~/.config/voice-line/voice-line.toml`. Every setting can also be set as an environment variable
`VOICE_LINE_<SECTION>_<KEY>`. [`voice-line.example.toml`](voice-line.example.toml) lists them all with defaults and
units; the ones you are likely to touch:

| Setting | What it changes |
|---|---|
| `orchestra.clis` | which CLIs the talker sees (default: all four) |
| `orchestra.digest_hours` | how far back the pick-up digest reaches (default 24 h) |
| `speech.voice` | the Pocket TTS voice (default `alba`; check its licence in [THIRD_PARTY.md](THIRD_PARTY.md)) |
| `tool_sound`, `thinking_sound`, `hearing_sound` | the short state sounds while it works: six packaged ones by default, or your own files ([docs/sounds.md](docs/sounds.md)) |
| `rtc.mode`, `rtc.turn_urls` | real calls over the network, and your own TURN server |

An unknown key or a wrong type stops the start with one message naming it (exit 78).

## Platforms

| Platform | Support |
|---|---|
| Linux | Supported, tested in CI ([install script](deploy/linux/install.sh)) |
| macOS 14+ (Apple silicon) | Supported, tested in CI ([notes](deploy/macos/README.md)) |
| Windows 11 (x64) | Supported, verified. Orchestra mode (one voice for all sessions) is not available: a call talks to one session ([notes](deploy/windows/README.md)) |

Everything the line asks of the operating system is in one module, `voice_line/system.py`; the differences are listed
in [docs/platforms.md](docs/platforms.md).

## Privacy

- **No audio leaves the machine.** Speech-to-text, text-to-speech, voice activity and the turn model run locally, from
  models fetched once at pinned revisions and loaded offline.
- **The text of what you say goes to your coding CLI's model**, exactly as if you had typed it there.
- The line and the WebRTC leg serve HTTP on loopback only. With `rtc.mode = "live"`, the call's media (ICE over UDP)
  uses the machine's network addresses. The page needs a key, which travels in the page address.
- Call records and the voice thread are plain text files under `~/.local/state/voice-line`. On Linux and macOS the
  folder has mode 0700, so only you can read them; on Windows the user profile's permissions apply.

See [SECURITY.md](SECURITY.md) for what counts as a vulnerability and how to report one.

## Benchmarks

Same harness for all three stacks: the same recogniser, voice and synthetic callers, and a fixed scripted model in
place of the AI so that only the voice pipeline differs, measured from the recorded audio. Full method, tables and
limits: [benchmarks/README.md](benchmarks/README.md).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/timing-dark.svg">
  <img alt="Median seconds. Answer gap, short turns: voice-line 1.90, LiveKit Agents 1.92, Pipecat 1.92. Long turns: 2.10, 2.21, 1.88. Stops when talked over: 0.47, 0.66, 0.48." src="docs/assets/timing.svg" width="760">
</picture>

**Where it is behind today:** long-turn answers against Pipecat (2.10 s against 1.88 s), the first sound after a call
connects against LiveKit (1.07 s against 0.92 s), CPU while speaking (1.30 cores; Pipecat 0.80) and memory (2.9 GB;
Pipecat 2.2 GB), and a cold start of about 12 s to the first sound. With a real model the model's own wait dominates
every stack: about 1.2 s to Claude's first word, about 6 s on Codex, which returns whole messages. The echo test adds the
echo after the browser's own echo canceller, and every number comes from one CPU-only machine.

## Contributing

The test suite is hermetic (no model, network, browser or CLI session):

```sh
python -m unittest discover -s tests
```

[CONTRIBUTING.md](CONTRIBUTING.md) covers the page check, the audio benches and the commit style;
[CHANGELOG.md](CHANGELOG.md) lists what changed. Taking part means following the
[code of conduct](CODE_OF_CONDUCT.md).

## Licence

Apache License 2.0, copyright mdad-elec. See [LICENSE](LICENSE) and [NOTICE](NOTICE). The speech models have their own
licences (MIT and CC-BY-4.0, and some voices are non-commercial): [THIRD_PARTY.md](THIRD_PARTY.md).
