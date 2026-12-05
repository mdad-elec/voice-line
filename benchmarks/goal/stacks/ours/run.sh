#!/bin/bash
# This line: the repository checkout itself (REPO, installed into LINE_PYTHON as benchmarks/README.md says), a SEPARATE test
# instance on spare loopback ports GOAL_LINE_PORT / GOAL_LEG_PORT (8848 / 8849), its own state in the run folder, a
# configuration written here (it never reads your voice-line.toml), the Codex copy on GOAL_MODEL, and HOME set to the
# benchmark's own Codex home (GOAL_HOME: the line's Codex door and copy read $HOME/.codex). The tool-call
# and thinking sounds are on (as shipped) and recorded in stack-version.txt.
# Env in: RUN (run folder), WS_ID (working-session thread), WS_DIR (its scratch repository), GOAL_MODEL, GOAL_HOME.
set -euo pipefail
. "$(dirname "$0")/../../../env.sh"
G=$BENCH/goal
RUN=${RUN:?}; WS_ID=${WS_ID:?}; WS_DIR=${WS_DIR:?}
GOAL_HOME=${GOAL_HOME:-$G/home}
mkdir -p "$RUN/vl-line" "$G/runtime"
KEY=$G/runtime/vl-key
[ -s "$KEY" ] || (umask 077; head -c 18 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n' > "$KEY")
cat > "$RUN/voice-line.toml" <<TOML
[line]
port = ${GOAL_LINE_PORT:-8848}
state_dir = "$RUN/vl-line"
key_file = "$KEY"
title = "goal benchmark"
[session]
provider = "codex"
id = "$WS_ID"
working_dir = "$WS_DIR"
[copy]
model = "${GOAL_MODEL:-gpt-6-luna}"
[models]
hf_home = "$HF_HOME"
parakeet_dir = "$PARAKEET_DIR"
offline = true
[tool_sound]
on = true                # (the shipped defaults: a soft tick while tool calls run, another while it thinks)
[thinking_sound]
on = true
[rtc]
mode = "live"            # loopback mode refuses Chromium's host candidates; the media stays on this machine
port = ${GOAL_LEG_PORT:-8849}
TOML
echo "voice-line $(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo unknown) tool_sound=on thinking_sound=on" > "$RUN/stack-version.txt"
export HOME=$GOAL_HOME
cd "$REPO"
"$LINE_PYTHON" -u -m voice_line --config "$RUN/voice-line.toml" serve > "$RUN/vl-line.log" 2>&1 &
LINE=$!
"$LINE_PYTHON" -u -m voice_line --config "$RUN/voice-line.toml" rtc > "$RUN/vl-leg.log" 2>&1 &
LEG=$!
trap 'kill $LINE $LEG 2>/dev/null; wait' TERM INT EXIT
wait
