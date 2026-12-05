# Changelog

Notable changes, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions
follow [Semantic Versioning](https://semver.org/). Before 0.1.0 the entries were grouped by date; the commit history has
the detail.

## Unreleased

- Community files (code of conduct, issue and pull request templates), continuous integration on Linux and macOS,
  Dependabot, `.editorconfig`, and the package's metadata (authors, keywords, classifiers, project URLs).
- The suite passes on macOS: resolved temporary paths, stand-in waits timed by the clock, ffmpeg tests skipped without it.
- Windows: one real WebRTC call on Windows 11 with the stand-in talker (`deploy/windows/README.md`). The start script
  now reports a stopped process's exit code. `tools/rtc_call.py --loopback` uses no STUN server.

## [0.1.0] - 2026-12-05

The first public release: everything below, from the first commit to the one-`main` cleanup.

- One voice for every Claude Code, Codex, OpenCode and Antigravity session on the machine (`orchestra.on = true`), with a
  digest of what each session did since the last call; or a copy of one session (`orchestra.on = false`).
- A phone or browser call over WebRTC; echo gate, voice detection, Smart Turn, Moonshine and Parakeet recognisers and the
  Pocket TTS voice, all on the local CPU.
- Linux, macOS and Windows (Windows untested on real hardware); `voice-line install-service` for each.
- The benchmark against LiveKit Agents and Pipecat (`benchmarks/`).
- Apache-2.0.

## History before 0.1.0

### 2026-12-05: one tool for Linux, macOS and Windows; cleanup

- **Platforms.** One `main` for Linux, macOS and Windows: what the line asks of the OS is in `voice_line/system.py`;
  `voice-line install-service` writes systemd units, launchd agents or Task Scheduler tasks for the install
  (`docs/platforms.md`, `deploy/linux`, `deploy/macos`, `deploy/windows`). Windows is untested on real hardware;
  orchestra mode is refused there.
- **Installable anywhere.** An install without a checkout (pip, pipx, uv) reads `~/.config/voice-line/voice-line.toml`;
  `voice-line init-config` writes the annotated example there. Orchestra mode no longer asks for a `session.id`.
- **Hand-off** (`docs/handoff.md`): inbox, headless and command drivers for what the line passes to a session, with a
  watch that tells the caller when it did not go through.
- **Removed:** the migration table and every old environment-variable name (`L_*`, `LAB_*`, `J_*`; none was read any
  more), `tool_sound.every_s` (no effect), the unused cue sound candidates, the one-off measurement and replay scripts
  under `tools/`, and `deploy/example/` (replaced by `install-service` and `deploy/linux/install.sh`).

### 2026-12-05: the talker as orchestrator

- `orchestra.on = true`: the talker starts fresh on every call and drives the Claude Code, Codex, OpenCode and
  Antigravity sessions on the machine with tools (list, read, start, send, stop, fork, model, effort, permission), one
  writer per session (`docs/orchestrator.md`).
- At pick-up it carries a digest of what each active or recent session did since the last call; during a call, what
  changes in those sessions reaches it between turns.
- Parity steps: the voice stream starts ahead of the reply's end, one TTS thread, a shared live reader.
- One link for the call: `line.path` redirects to the WebRTC page, which keeps going behind another app on iOS.

### 2026-12-03: hearing and state sounds

- The early reading and Smart Turn's early end of a short turn.
- Working sounds as states: one sound while his words are read, one per tool call, a thinking sound that changes over a
  long think; never over a voice, never taken for his voice.

### 2026-11-30: first public shape

- One package (`voice_line`), one configuration file, the `voice-line` command; Apache-2.0.
- The benchmark against LiveKit Agents and Pipecat (`benchmarks/`), and a goal-level pilot (`benchmarks/goal/`).
- The call page: loading until ready, tool lines under the orb, the reply's text ahead of the voice.
- Session updates wait for a free floor; his words wait for an open turn; words kept while the copy is down.

### 2026-11-29

- First commit of the line as its own repository.
[0.1.0]: https://github.com/mdad-elec/voice-line/releases/tag/v0.1.0
