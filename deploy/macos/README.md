# The voice line on macOS

The line runs on a Mac as two launchd agents, the twins of the Linux user units (`voice-line install-service` writes both). What differs between the
systems is in `voice_line/system.py`; everything else is the same code.

## What it needs

- **Apple silicon, macOS 14 or later.** torch 2.15.0 is published for macOS only as `macosx_14_0_arm64` wheels; there are none
  for Intel Macs.
- **Python 3.12 or later.** The system `python3` is too old: `brew install python@3.13`.
- **The coding agent** (Claude Code or Codex CLI), with the working session on this Mac.
- **Nothing else from Homebrew.** The WebRTC leg's codecs come inside the PyAV wheel, and every other dependency has a macOS
  arm64 or pure-Python wheel. `node` is needed only for the page check under `tools/page/`.

The line does not use the Mac's microphone or speakers: the caller's audio arrives from the phone over WebRTC.

## Disk

About 2.5 GB in all: the `.venv` with every dependency 1.4 GB, the speech models 1.1 GB (measured on a first install,
Python 3.13, `pip --no-cache-dir`). Keep 3 GB free before you start.

## Setup

    brew install python@3.13
    python3.13 -m venv .venv
    .venv/bin/pip install --no-cache-dir '.[test]'     # on macOS the PyPI torch wheel is the CPU build: no index URL
    .venv/bin/python -m unittest discover -s tests       # hermetic: no model, no network, no session
    .venv/bin/voice-line fetch-models                    # shows the licences, asks, then fetches the models
    deploy/macos/install.sh                              # the configuration file, the page key and the two agents

`install.sh` starts nothing and loads nothing at login. It writes the annotated configuration
(`voice-line init-config`) to `~/.config/voice-line/voice-line.toml` if there is none yet, makes the page key, and runs `voice-line install-service`, which
writes `local.voice-line.plist` and `local.voice-line-rtc.plist` to `~/.config/voice-line/launchd/` with this install's
paths (launchd expands neither `%h` nor `~`) and a `PATH` that finds the coding CLIs and `node` (launchd's own is
`/usr/bin:/bin:/usr/sbin:/sbin`). Then:

    launchctl bootstrap gui/$(id -u) ~/.config/voice-line/launchd/local.voice-line.plist ~/.config/voice-line/launchd/local.voice-line-rtc.plist
    launchctl bootout gui/$(id -u)/local.voice-line; launchctl bootout gui/$(id -u)/local.voice-line-rtc     # stop
    cp ~/.config/voice-line/launchd/local.voice-line*.plist ~/Library/LaunchAgents/                          # start at login

Logs are in `~/Library/Logs/voice-line/` (`line.log`, `rtc.log`), where Console.app shows them.

| systemd (Linux) | launchd (macOS) |
|---|---|
| `~/.config/systemd/user/voice-line.service` | `~/.config/voice-line/launchd/local.voice-line.plist` |
| `ExecStart=… --config … serve` | `ProgramArguments`: the same command |
| `Restart=on-failure`, `RestartSec=5`, `RestartPreventExitStatus=78` | `KeepAlive` = `SuccessfulExit: false`, `ThrottleInterval` 5 (exit 78 is restarted too, every 5 s: `check-config` names the problem) |
| `UMask=0077` | `Umask` 63 (decimal) |
| `systemctl --user start`, `enable` | `launchctl bootstrap`, a copy in `~/Library/LaunchAgents` |
| the journal | `~/Library/Logs/voice-line/` |

The agents also set `ProcessType` to `Interactive`: without it launchd throttles an agent's CPU and I/O, and the line runs
speech models in real time.

## What differs on macOS

- **The door.** Claude Code writes the session's process start as UTC `ps -o lstart` text (`"procStart": "Sun Nov 29 21:01:08
  2026"`) and binds its inbox under `/tmp/cc-socks/`. The door reads the start through sysctl and formats it the same way.
- **ONNX Runtime's providers.** The macOS wheel offers CoreML, and onnx-asr chose it for Parakeet by itself; the line asks for
  the CPU provider there, as on Linux (CoreML was slower).
- **No parent-death signal.** A child of a line that crashed is not stopped by the kernel; it sees only its stdin close.
- **Orchestra mode** finds the processes holding a session with `ps` and `lsof` instead of `/proc`.

To list the running Claude Code sessions (for `session.id`):

    for f in ~/.claude/sessions/*.json; do echo "$(plutil -extract sessionId raw -o - "$f")  $(plutil -extract cwd raw -o - "$f")"; done

## Reaching the line from a phone

Both processes listen on loopback only. The phone's page needs HTTPS. Tailscale's `serve` gives it, reachable from the
tailnet only (not `funnel`, which would put the line on the internet). With the default paths (`rtc.path` = `/rtc/`,
`line.path` = `/voice/`):

    tailscale serve --bg --https=8443 --set-path /rtc http://127.0.0.1:8821/rtc
    tailscale serve --bg --https=8443 --set-path /voice http://127.0.0.1:8820/voice
    tailscale serve status                 # both under https://<machine>.<tailnet>.ts.net:8443 (tailnet only)
    tailscale serve --https=8443 off       # undo

Then, on the phone, with Tailscale on: `https://<machine>.<tailnet>.ts.net:8443/rtc/?k=<the page key>`. A link to
`line.path` redirects to the page under `rtc.path`. The media goes directly between the phone and the Mac.

## What has run on a Mac

Calls with the speech models through the WebRTC leg from `tools/rtc_call.py` (an aiortc caller playing spoken WAVs), with the
agents under launchd and through `tailscale serve`: hearing, the copy's reply, the voice back, and the hand-off
(`docs/handoff.md`). Loading the models takes 7 to 13 s at start. A phone has called the line over the tailnet. macOS 15 and
later may ask before a program reaches devices on the local network: a call whose media never connects, with "No route to
host" in `rtc.log`, points there first (System Settings › Privacy & Security › Local Network).
