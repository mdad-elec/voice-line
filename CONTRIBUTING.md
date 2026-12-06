# Contributing

Issues and pull requests are welcome. Please read the [code of conduct](CODE_OF_CONDUCT.md) first; security problems go
through private vulnerability reporting ([SECURITY.md](SECURITY.md)), never a public issue. For a larger change, open an
issue first so the design can be agreed before the code.

## Set up

Python 3.12 or later, on Linux, macOS or Windows (see `docs/platforms.md`):

```sh
python3 -m venv .venv
.venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu   # Linux and Windows; on macOS plain pip
.venv/bin/pip install -e '.[test]'
```

The speech models are needed only to run the line with audio, for the benches and for the page check:

```sh
.venv/bin/voice-line fetch-models
```

## Run the tests

```sh
.venv/bin/python -m unittest discover -s tests
```

The suite is hermetic: no model, no network, no browser, no running coding-agent session. It uses
`tests/fake_fork.py` (a stand-in for `claude -p --resume ... --fork-session` that speaks the same stream-json with no
model), a fake `codex` put on `PATH` by the tests that need one, and a test door that writes markers to a file.
Imported by the tests, the modules see the default configuration and `VOICE_LINE_*` variables only, never a
`voice-line.toml`.

One test, `tests/test_no_status_mode.py`, scans every text file in the tree (documentation included) for the sentences
of the removed status mode. Do not quote them anywhere.

To check that a rule's tests really guard it, `tools/mutate.py` (needs pytest, from the `test` extra) breaks each rule
in a temporary copy of the code and expects its tests to fail:

```sh
.venv/bin/python tools/mutate.py
```

## Settings

Every setting is declared once, in `voice_line/config.py`, with its default, unit and meaning; no other module reads
the configuration or the environment for a setting (a test checks this). After adding or changing a setting, run
`python tools/config_docs.py`: it rewrites `voice-line.example.toml`, and a test fails while it is stale.

## A local line without a session or models

For protocol work, the line starts without speech models and without a real session when given the test hooks:

```sh
mkdir -p runtime/dev
VOICE_LINE_LINE_KEY_FILE=runtime/dev/key .venv/bin/voice-line make-key
VOICE_LINE_LINE_NO_AUDIO=1 VOICE_LINE_LINE_PORT=8899 VOICE_LINE_LINE_STATE_DIR=runtime/dev/state \
VOICE_LINE_LINE_KEY_FILE=runtime/dev/key VOICE_LINE_TEST_DOOR_DIR=runtime/dev/door \
VOICE_LINE_TEST_TALKER_COMMAND=".venv/bin/python tests/fake_fork.py" .venv/bin/voice-line serve
```

Then `http://127.0.0.1:8899/api/state?k=<key>` answers with the line's state, and the page is at
`http://127.0.0.1:8899/?k=<key>`. `test.door_dir` replaces the working session with a folder, and
`test.talker_command` replaces the copy with a command; both exist for tests only and must stay unset in a real
install. `runtime/` is ignored by git.

## The page check

`tools/page/page_check.mjs` starts a second line and WebRTC leg from the checkout on spare loopback ports
(`PAGE_CHECK_LINE_PORT`, `PAGE_CHECK_LEG_PORT`, default 8822 and 8823) with their own state under `runtime/`, and drives
the real call page in headless Chromium with a scripted conversation played as the microphone. It reads the model
folders from your configuration and sets everything else for its own line by `VOICE_LINE_*` variables. It checks, among
other things, that nothing of the line's started over the caller, that every utterance reached the copy, that each reply
was spoken, that a cut was recorded with what was heard, that flag and ended markers were posted, and that the line
spoke no sentence of its own beyond the fixed ones.

```sh
node tools/page/page_check.mjs --stand-in   # the stand-in copy and a test door: no coding-agent model
node tools/page/page_check.mjs              # a real Codex copy of a throwaway Codex session it creates
```

What it needs:

- Node 18 or later and `playwright-core` (`npm install playwright-core` in the repository, or in the folder named by
  `PLAYWRIGHT_DIR`); nothing beyond the line's own Python packages;
- Playwright's Chromium (`npx playwright install chromium`), or another Chromium binary in `CHROMIUM`. Chromium needs
  the system libraries `libnss3` and `libnspr4` (`npx playwright install-deps chromium` as root, or unpacked somewhere
  and named by `CHROME_LIBS`). Use Chromium; other Playwright browsers are not supported by the check;
- the speech models (`voice-line fetch-models`) and the Python of the install in `CHECK_PYTHON`;
- a folder of labelled synthetic caller voices in `TEST_VOICES` (`clips.json` and `<name>_48k.wav` files). Make it once
  with the local speaking voice:

  ```sh
  .venv/bin/python tools/make_test_voices.py runtime/test-voices      # then TEST_VOICES=runtime/test-voices
  ```

- for the run without `--stand-in`: Codex CLI signed in. `PAGE_CHECK_MODEL` chooses the model.

It refuses to run with less than 6000 MB free on the disk named by `FREE_DISK` (default `/`), with less than 6 GB of
memory available, or while a call is open on an installed line (when `LIVE_THREAD` names that line's thread file). It
exits 0 when every check passes, 1 when one fails, 2 when refused.

`tools/page/real_path_proof.mjs` makes one call through an already running line and leg, forced through a TURN relay.

## Heavy runs

The page check, the audio benches under `tools/audio/` and the replays under `tools/` load the speech models and can use
most of the CPU. Do not run them while a real call is open on the same machine.

## Style

- Python 3.12, standard library first, no new dependency without a reason and its licence in `THIRD_PARTY.md`.
- Lines up to 120 characters, four-space indents (`.editorconfig` has the rest).
- Comments and docstrings state the rule the code keeps, in plain words.
- Continuous integration runs the hermetic suite on Linux and macOS for every pull request
  (`.github/workflows/tests.yml`); it must pass on both. `ffmpeg` on `PATH` is only needed to run the sound generator
  (`tools/sounds/make_state_sounds.py`).

## Commits

Look at `git log` for the style:

- the subject line says what changed in behaviour, in plain words, from the caller's side where possible (for example
  "A long turn split at a pause ends when the caller stops there");
- the body says what was wrong, what the line does now, and why, in short paragraphs;
- one concern per commit; a behaviour change comes with its test;
- commits made with an AI assistant end with a `Co-Authored-By:` trailer naming it.

## Licence of contributions

The project is licensed under the Apache License, Version 2.0 (`LICENSE`, `NOTICE`). A contribution you submit is
licensed under the same terms, as section 5 of the licence says. Do not add code, models or audio under a licence that
is not compatible with Apache-2.0, and list any new dependency with its licence in `THIRD_PARTY.md`. No per-file licence
headers.

## Platforms

One `main` serves Linux, macOS and Windows. Everything the line asks of the operating system goes through
`voice_line/system.py` (one implementation per system, each covered by tests with stand-ins); shared behaviour files
(the core, the line, the doors, the copies, the audio shell, the page protocol) hold no platform branches of their own.
See `docs/platforms.md`.

The platform tests:

- `tests/test_system.py`: each system's reading of a process start, with stand-ins for `/proc`, sysctl and
  `GetProcessTimes`; the door's presence tests rerun under Linux's and macOS's semantics on any machine; processes, open
  files and folders from stand-ins for `/proc`, `ps`/`lsof` and CIM; Windows' interrupt, kill, command-line splitting,
  CLI paths, `CODEX_HOME` and key-file checks; on macOS and on Linux, live checks against the machine itself.
- `tests/test_service.py`: the service files of all three systems (plists parsed, and checked by `plutil` on macOS; the
  Task Scheduler XML parsed).
- `tests/test_parakeet_provider.py`, `tests/test_handoff.py` (the Windows default driver),
  `tests/test_server_handoff.py` (orchestra refused on Windows), `tests/test_deploy.py`, `tests/test_deploy_windows.py`.

On Windows, run the suite with `python -X utf8 -m unittest discover -s tests`. Many tests are written for Linux and
macOS (stand-in CLIs as shell scripts, Unix sockets, POSIX signals, file modes, orchestra mode) and fail there; they are
not yet skipped or marked.

## What will not be accepted

- Hosted speech services (speech-to-text, text-to-speech, voice activity, turn detection) in the default path. All audio
  stays on the machine.
- Behaviour changes without a test that fails without the change.
- A third mode beside the copy of one session and the orchestrator, or, in the copy mode, any path that passes the
  caller's words into the working session.
- Changes that write into the working session's record, or give the copy tools that change files.
- Real call text, recordings of real people, personal names, machine names, addresses, session ids or keys in code,
  tests, fixtures or documentation. Test sentences are neutral and made up.
