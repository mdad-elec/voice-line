# The voice line on native Windows

## What has run on real Windows

On 6 December 2026, on Windows 11 (x64, build 26300) with the Microsoft Store's Python 3.13, a fresh `.venv` and the steps
below as written:

- **Install:** torch from the CPU index and `pip install '.[test]'` completed (the `.venv` is 1.2 GB);
  `voice-line fetch-models --yes` fetched the models (1.1 GB); `init-config`, `make-key` and `check-config` worked.
- **One real call** through the WebRTC leg. The line and the leg started with `Start-VoiceLine.ps1 -Mode Serve`, on
  loopback test ports. The configuration used the stand-in talker (`test.door_dir` and `test.talker_command` pointing
  at `tests/fake_fork.py`), so no coding agent and no model were involved. The caller was `tools/rtc_call.py --loopback`,
  run from WSL on the same machine, playing synthetic spoken WAVs (Pocket TTS). The speech models loaded in 7.5 s. The
  call page was served (HTTP 200). The offer was answered in 0.21 s and ICE connected in 0.24 s (loopback host
  candidates). The first sound of the pick-up came 0.64 s after the offer. The three sentences were transcribed exactly
  ("Hello, can you hear me clearly?", "Please tell me the long version of the story.", "Stop."). Each reply's first word
  sounded 0.52 to 0.80 s after the caller stopped speaking. Talking over a long reply paused the voice and cut it (the
  caller's voice to the line's silence: about 0.6 s), and the words were answered. The hang-up ended the call
  ("call: ended (he ended it)"). Stopping a process ended the start script and the other process, with no process
  left behind.
- **The unit suite** (`python -X utf8 -m unittest discover -s tests`): 671 tests ran, with 35 failures, 36 errors
  and 29 skips. Most of these are tests written for Linux and macOS: stand-in CLIs as shell scripts, Unix sockets,
  file modes, orchestra mode, and ffmpeg not installed. They have not been triaged one by one.

Not yet run on Windows: a real coding-agent session as the talker, a phone through an HTTPS front end, the Task Scheduler
tasks, the `AudioTest` mode, and a machine without WSL. Report what you see.

Earlier work on a Windows branch (`windows-codex`) ran the line's probes and an audio test on Windows 11 with Codex Desktop;
its platform parts are what this folder and `system.py` carry over.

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
& .venv/Scripts/python.exe -m pip install '.[test]'
& .venv/Scripts/python.exe -X utf8 -m unittest discover -s tests
& .venv/Scripts/voice-line.exe fetch-models
```

Many tests use Unix sockets, POSIX signals or file modes and are written for Linux and macOS; on Windows expect failures
in those (above: 35 failures and 36 errors of 671).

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

## Not carried over from the earlier Windows branch

These need a maintainer decision and are not in this folder:

- **Answering with a local model instead of a copy of the session.** A different product: it does not copy the session,
  and orders never reach the working session.
- **The LAN mode** (the leg served on one private address of the local network over its own TLS, without a front end). It is a
  network feature, not a platform difference, and would apply to every system.
- **The session probe** (a read-only Codex door for checking a thread). It needs a new setting in the shared door.
