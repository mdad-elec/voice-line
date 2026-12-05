# Platforms

The line runs from one `main` on Linux, macOS and Windows. What it asks of the operating system is in one module,
`voice_line/system.py`; `system.HERE` is this machine's implementation (`Linux`, `MacOS`, `Windows`, or `Unknown` for
anything else). Linux keeps every value it had before the module existed: the same `/proc` reads, the same socket calls,
the same process groups and signals, the same command lines.

## The differences

| What | Linux | macOS | Windows |
|---|---|---|---|
| A Claude Code session's process start (the door's presence check) | `procStart` = field 22 of `/proc/<pid>/stat` | `procStart` = UTC `ps -o lstart` text, e.g. `Sun Nov 29 21:01:08 2026`, read through `sysctl(KERN_PROC_PID)` and formatted as `ps` does (no process is started per poll) | `procStartFt` = the creation FILETIME from `GetProcessTimes` |
| The session's inbox | Unix socket (path from the registry) | Unix socket (under `/tmp/cc-socks/`) | not reached: no Unix socket in CPython, Claude Code's transport unknown. `handoff.driver` defaults to `headless` |
| A child dying with the line | `PR_SET_PDEATHSIG` | none (it sees its stdin close) | none |
| Process groups, interrupt, kill | `start_new_session`, `killpg` SIGINT / SIGKILL | the same | `CREATE_NEW_PROCESS_GROUP`, `CTRL_BREAK`, `taskkill /T /F` |
| Session locks (orchestra) | `flock` | `flock` | `msvcrt.locking` |
| Processes holding a session (orchestra) | `/proc/<pid>/cmdline`, `fd/`, `cwd` | `ps -axww`, `lsof` | CIM command lines only (no open files, no folder) |
| Orchestra's bridge | Unix socket | Unix socket | none: orchestra mode is refused at start |
| A CLI's program | its name (exec searches `PATH`) | its name | its full `.exe` / `.cmd` path |
| Codex's prompt | on the command line | on the command line | on stdin (`-`); `CODEX_HOME` followed |
| The page key's open | `O_NOFOLLOW`, `O_NONBLOCK` | the same | checked as a regular file, not a reparse point, before and after the open |
| Parakeet's ONNX Runtime provider | onnx-asr's own choice (the CPU) | the CPU (onnx-asr would pick CoreML: slower) | the CPU (not DirectML) |
| Services (`voice-line install-service`) | systemd user units | launchd agents in `~/.config/voice-line/launchd/` | Task Scheduler tasks at logon |
| Logs | the journal | `~/Library/Logs/voice-line/` | `%LOCALAPPDATA%\voice-line\logs` |
| Text encoding | UTF-8 locale | UTF-8 locale | `PYTHONUTF8=1` set by the start script and the tasks |

State, configuration and model folders are the same on every system (`~/.local/state/voice-line`,
`~/.config/voice-line`, `~/.local/share/voice-line/models`), so one set of documentation holds.

Found and left as they are: `os.fsync` on macOS reaches the drive's cache, not the medium (`F_FULLFSYNC` would); it covers a
crash of the line, not a power cut. `tools/stt_bench.py` pins cores and reads `/proc`: it says it is Linux only and stops.

## Packaging

On macOS the PyPI torch wheel is already the CPU build (no index URL). `cryptography` is held under 51: with 51, aiortc's
DTLS handshake never completes and a real WebRTC call does not connect (seen on a Mac: `tests/test_rtc_cue.py`'s real track
times out; with 50.0.2 it passes).

## Tests

- `tests/test_system.py`: each system's reading of a process start, with stand-ins for `/proc`, sysctl and
  `GetProcessTimes`; the door's presence tests rerun under Linux's and macOS's semantics on any machine; processes, open
  files and folders from stand-ins for `/proc`, `ps`/`lsof` and CIM; Windows' interrupt, kill, command-line splitting,
  CLI paths, `CODEX_HOME` and key-file checks; on macOS and on Linux, live checks against the machine itself.
- `tests/test_service.py`: the service files of all three systems (plists parsed, and checked by `plutil` on a Mac; the
  Task Scheduler XML parsed).
- `tests/test_parakeet_provider.py`, `tests/test_handoff.py` (the Windows default driver),
  `tests/test_server_handoff.py` (orchestra refused on Windows), `tests/test_deploy.py`, `tests/test_deploy_windows.py`.

The suite runs on Linux and macOS in CI (`ubuntu-latest`, `macos-latest`) on every pull request. Real calls have run on a Mac.
On Windows 11, one real WebRTC call ran with the stand-in talker, and the suite ran with failures in the tests written
for Linux and macOS (`deploy/windows/README.md`).
