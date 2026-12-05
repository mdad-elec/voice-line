# The benchmark's settings, sourced by every script under benchmarks/ (each has a default; override in the environment).
#   . benchmarks/env.sh
# Paths are relative to this folder unless given absolute.
BENCH=${BENCH:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}
REPO=${REPO:-$(cd "$BENCH/.." && pwd)}
export BENCH REPO

# Python environments: the line's own (the repository installed into it, see benchmarks/README.md) and one per framework.
export LINE_PYTHON=${LINE_PYTHON:-$REPO/.venv/bin/python}
export LK_PYTHON=${LK_PYTHON:-$BENCH/venvs/lk/bin/python}
export PC_PYTHON=${PC_PYTHON:-$BENCH/venvs/pc/bin/python}
export LIVEKIT_SERVER=${LIVEKIT_SERVER:-$BENCH/bin/livekit-server}

# The speech models. The defaults are where `voice-line fetch-models` puts them; all three stacks load the same files.
export PARAKEET_DIR=${PARAKEET_DIR:-$HOME/.local/share/voice-line/models/parakeet-v2}
export HF_HOME=${HF_HOME:-$HOME/.local/share/voice-line/models/hf}
# 1: never reach the model hub during a run (set 0 once, for the first download of a framework's own files)
export BENCH_OFFLINE=${BENCH_OFFLINE:-1}

# Chromium for the caller: Playwright's Chromium under ~/.cache/ms-playwright unless CHROMIUM names a binary; CHROME_LIBS:
# a folder of shared libraries Chromium needs when they are not installed system-wide (optional).
export CHROMIUM=${CHROMIUM:-}
export CHROME_LIBS=${CHROME_LIBS:-}

# Optional: a lock file every run takes with flock (to keep other heavy work off the machine during a run).
export BENCH_LOCK=${BENCH_LOCK:-}
# Optional: a shell command that prints `open` while the machine is busy with something a run must not disturb (for
# example a real call on a voice line installed on the same machine). A run waits before it starts and stops if it
# prints `open` during the call (checked every 20 s); the stopped run is retried.
export BENCH_BUSY_CMD=${BENCH_BUSY_CMD:-}

# Ports (loopback only): the line and its leg, Pipecat's bot, the caller's static pages (LiveKit's server: its default 7880).
export N_LINE_PORT=${N_LINE_PORT:-8838} N_LEG_PORT=${N_LEG_PORT:-8839} PC_PORT=${PC_PORT:-8870}
export PAGES_PORT=${PAGES_PORT:-8890}

bench_busy() {   # prints open|none
  if [ -z "$BENCH_BUSY_CMD" ]; then echo none; return; fi
  if [ "$(bash -c "$BENCH_BUSY_CMD" 2>/dev/null | tr -d '[:space:]')" = open ]; then echo open; else echo none; fi
}

bench_wrap() {   # run a command under the optional lock, at nice 10
  if [ -n "$BENCH_LOCK" ]; then flock "$BENCH_LOCK" nice -n 10 "$@"; else nice -n 10 "$@"; fi
}

# The goal benchmark (benchmarks/goal, see its README): the benchmark's own Codex home (every Codex process of a run uses
# it as HOME; harness/setup_home.sh makes it), the Codex binary, the model, the test instance's ports, and an optional
# Python user base for the working session (where pytest is installed, when it is a user install).
export GOAL_HOME=${GOAL_HOME:-$BENCH/goal/home}
export CODEX=${CODEX:-codex}
export GOAL_MODEL=${GOAL_MODEL:-gpt-6-luna}
export GOAL_LINE_PORT=${GOAL_LINE_PORT:-8848} GOAL_LEG_PORT=${GOAL_LEG_PORT:-8849}
export GOAL_PYTHONUSERBASE=${GOAL_PYTHONUSERBASE:-}
