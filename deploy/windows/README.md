# The voice line on native Windows

## Status

Supported and verified on Windows 11 (x64) with Python 3.13: the install, the model download, the configuration and the
page key, the call page, and a call through the WebRTC leg (hearing, spoken replies, talking over a reply, hanging up).
The speech models load in about 8 s at start.

One limit to know before you start: **orchestra mode is not available on Windows** (the talker's tools reach the line
over a Unix socket). Set `orchestra.on = false` and give a `session.id`: each call then talks to that one session.

## What differs on Windows

| | Windows | Where |
|---|---|---|
| A session's process start | `procStartFt` (a FILETIME from `GetProcessTimes`) in place of `procStart` | `system.Windows.process_start` |
| Claude Code's inbox | not reached: CPython has no Unix socket on Windows and Claude Code's transport there is not known. The hand-off's default driver is `headless` (`docs/handoff.md`) | `system.Windows.has_inbox` |
| Children | their own process group (`CREATE_NEW_PROCESS_GROUP`); interrupt = `CTRL_BREAK`, kill = `taskkill /T /F` | `system.Windows.signal_group` |
| The CLIs | started by their full `.exe` / `.cmd` path (`codex.cmd` from npm cannot be started by name) | `system.Windows.which` |
| Codex | the prompt goes on stdin (`-`): a command line holds at most 32767 characters; `CODEX_HOME` is followed | `providers/codex.py` |
| The page key | opened after a check that it is a regular file, not a link (no `O_NOFOLLOW`) | `system.Windows.open_regular` |
| Session locks (orchestra) | `msvcrt.locking` | `system.Windows.lock` |
| Orchestra mode | refused at start: its tools reach the line over a Unix socket | `server.py` |
| Text | `PYTHONUTF8=1` in the start script and the tasks: the records and prompts are UTF-8, the default code page is not | `Start-VoiceLine.ps1`, `service.py` |
| Parakeet | the CPU provider (onnx-asr would pick DirectML where installed) | `system.Windows.onnx_providers` |
| Services | Task Scheduler tasks at logon (`voice-line install-service`) | `service.py` |

## Setup

From the checkout, in PowerShell, with a Windows Python 3.12 or later:

```powershell
python -m venv .venv
& .venv/Scripts/python.exe -m pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu
& .venv/Scripts/python.exe -m pip install .
& .venv/Scripts/voice-line.exe fetch-models
```

The install takes about 1.2 GB and the models about 1.1 GB.

## Check the audio without a coding agent

```powershell
./deploy/windows/Start-VoiceLine.ps1 -Mode AudioTest
```

The models, a stand-in copy (`tests/fake_fork.py`) and a test door (a folder): no session, no coding agent. Loopback ports
8872 (line) and 8873 (leg); state, key and logs under `%LOCALAPPDATA%\voice-line\AudioTest`. Open
`http://127.0.0.1:8873/?k=<the key>` in a browser on the same machine. Ctrl+C stops both processes.

## Run the line

Make the configuration (every setting, annotated) and the key, then start both processes:

```powershell
& .venv/Scripts/voice-line.exe init-config        # %USERPROFILE%\.config\voice-line\voice-line.toml: fill in session.provider, session.id, copy.model
& .venv/Scripts/voice-line.exe --config "$env:USERPROFILE\.config\voice-line\voice-line.toml" make-key
./deploy/windows/Start-VoiceLine.ps1 -Mode Serve -Config "$env:USERPROFILE\.config\voice-line\voice-line.toml"
```

Or as two Task Scheduler tasks at logon:

```powershell
& .venv/Scripts/voice-line.exe --config "$env:USERPROFILE\.config\voice-line\voice-line.toml" install-service
```

It writes `voice-line.xml` and `voice-line-rtc.xml` under `%LOCALAPPDATA%\voice-line\tasks` and prints the `schtasks` lines
that register and start them; it registers nothing itself.

A phone reaches the line through an HTTPS front end, as on Linux and macOS (the README's quick start, step 3); Tailscale's
`serve` runs on Windows too. The line and the leg listen on loopback only.
