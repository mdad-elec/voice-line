#!/bin/bash
# Isolated test instance of this voice line in ORCHESTRA MODE for benchmarks/voice-modes (DESIGN.md §4).
# Runs on spare loopback ports (8858 / 8859) with its own state dir ($RUN/vl-line) and HOME=$VM_HOME,
# never touching the live daemon on 8820/8821 or the user's real ~/.codex / ~/.gemini sessions.
#
# Env in:
#   RUN             run output directory (required)
#   VM_HOME         isolated benchmark home (default benchmarks/voice-modes/home)
#   VM_TALKER       "agy" | "codex" (default "agy")
#   VM_TALKER_MODEL optional explicit model override (default: shipped default for that talker)
#   VM_LINE_PORT    default 8858
#   VM_LEG_PORT     default 8859
set -euo pipefail

VM_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
BENCH_DIR="$(cd "$VM_DIR/.." && pwd)"
REPO_DIR="$(cd "$BENCH_DIR/.." && pwd)"

RUN="${RUN:?RUN directory required}"
VM_HOME="${VM_HOME:-$VM_DIR/home}"
VM_TALKER="${VM_TALKER:-agy}"
VM_TALKER_MODEL="${VM_TALKER_MODEL:-}"
VM_LINE_PORT="${VM_LINE_PORT:-8858}"
VM_LEG_PORT="${VM_LEG_PORT:-8859}"
LINE_PYTHON="${LINE_PYTHON:-$REPO_DIR/.venv/bin/python}"
REAL_HOME="${REAL_HOME:-$HOME}"
PARAKEET_DIR="${PARAKEET_DIR:-$REAL_HOME/.local/share/voice-line/models/parakeet-v2}"
HF_HOME="${HF_HOME:-$REAL_HOME/.local/share/voice-line/models/hf}"

mkdir -p "$RUN/vl-line" "$VM_DIR/runtime"
# macOS AF_UNIX limit is 104 bytes; keep orchestra.sock in a short temp dir and archive into $RUN/vl-line on exit.
STATE_DIR="/tmp/vlbm-$$"
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR"
KEY="$VM_DIR/runtime/vl-key"
[ -s "$KEY" ] || (umask 077; head -c 18 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n' > "$KEY")

# Ensure worker/talker child processes see pytest on PATH
export PATH="$VM_HOME/bin:$PATH"
export HOME="$VM_HOME"

DEFAULT_MODEL="gemini-4-hydrogen-medium"
if [ "$VM_TALKER" = "codex" ]; then
  DEFAULT_MODEL="gpt-6-luna"
fi
TALKER_MODEL="${VM_TALKER_MODEL:-$DEFAULT_MODEL}"

cat > "$RUN/voice-line.toml" <<TOML
[line]
port = $VM_LINE_PORT
state_dir = "$STATE_DIR"
key_file = "$KEY"
title = "voice-modes benchmark ($VM_TALKER)"

[session]
provider = "$VM_TALKER"

[copy]
model = "$TALKER_MODEL"

[orchestra]
on = true
prompt_file = "orchestra-v2.md"
clis = ["codex", "agy"]
default_cli = "codex"
show_sessions = false
windows = "off"
browser = false

[models]
hf_home = "$HF_HOME"
parakeet_dir = "$PARAKEET_DIR"
offline = true

[tool_sound]
on = true

[thinking_sound]
on = true

[rtc]
mode = "live"
port = $VM_LEG_PORT
TOML

GIT_REV="$(git -C "$REPO_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
echo "voice-line $GIT_REV orchestra=on prompt=orchestra-v2.md talker=$VM_TALKER model=$TALKER_MODEL tool_sound=on thinking_sound=on" > "$RUN/stack-version.txt"

cd "$REPO_DIR"
"$LINE_PYTHON" -u -m voice_line --config "$RUN/voice-line.toml" serve > "$RUN/vl-line.log" 2>&1 &
LINE_PID=$!
"$LINE_PYTHON" -u -m voice_line --config "$RUN/voice-line.toml" rtc > "$RUN/vl-leg.log" 2>&1 &
LEG_PID=$!

cleanup() {
  kill "$LINE_PID" "$LEG_PID" 2>/dev/null || true
  wait "$LINE_PID" "$LEG_PID" 2>/dev/null || true
  # Copy call records and state (skip unix sockets) into $RUN/vl-line
  if [ -d "$STATE_DIR" ]; then
    rsync -a --exclude '*.sock' "$STATE_DIR/" "$RUN/vl-line/" 2>/dev/null || cp -R "$STATE_DIR/." "$RUN/vl-line/" 2>/dev/null || true
    rm -rf "$STATE_DIR"
  fi
}
trap cleanup TERM INT EXIT

# Exit promptly if either child exits unexpectedly
while kill -0 "$LINE_PID" 2>/dev/null && kill -0 "$LEG_PID" 2>/dev/null; do
  sleep 0.5
done
wait "$LINE_PID" 2>/dev/null || true
wait "$LEG_PID" 2>/dev/null || true
