#!/bin/bash
# The voice line with a REAL copy (second part): the same separate test instance as run.sh, but the copy is the line's own
# provider path on a THROWAWAY working session made for the benchmark (benchmarks/scratch/, never a session you work in):
#   PROVIDER=codex  MODEL=<codex model>  WS=<thread id of the throwaway Codex session>   (the line's Codex copy and door)
#   PROVIDER=claude MODEL=<claude model> WS=<id of the throwaway Claude Code session>     (the line's Claude Code copy; a
#                                                                                         test door stands in for the
#                                                                                         live-session door, so no Claude
#                                                                                         Code process has to be running)
set -euo pipefail
. "$(dirname "$0")/../../env.sh"
RUN=${RUN:?}; PROVIDER=${PROVIDER:?}; MODEL=${MODEL:?}; WS=${WS:?}
mkdir -p "$RUN/n-state" "$RUN/n-door" "$BENCH/runtime"
TOKEN=$BENCH/runtime/n-token
[ -s "$TOKEN" ] || (umask 077; head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$TOKEN")
export VOICE_LINE_CONFIG=/dev/null
export VOICE_LINE_MODELS_OFFLINE=true VOICE_LINE_MODELS_PARAKEET_DIR=$PARAKEET_DIR VOICE_LINE_MODELS_HF_HOME=$HF_HOME \
  VOICE_LINE_LINE_PORT=$N_LINE_PORT VOICE_LINE_LINE_KEY_FILE=$TOKEN VOICE_LINE_LINE_KEY_COMMAND= \
  VOICE_LINE_LINE_STATE_DIR=$RUN/n-state VOICE_LINE_LINE_NO_AUDIO=false \
  VOICE_LINE_RTC_MODE=live VOICE_LINE_RTC_PORT=$N_LEG_PORT VOICE_LINE_RTC_TURN_URLS= VOICE_LINE_RTC_ICE_SERVERS= \
  VOICE_LINE_RTC_TURN_SECRET_COMMAND= VOICE_LINE_RTC_TURN_SECRET_FILE= VOICE_LINE_TEST_RTC_ALLOW_ORIGIN= \
  VOICE_LINE_TEST_TALKER_COMMAND= VOICE_LINE_SESSION_PROVIDER=$PROVIDER VOICE_LINE_SESSION_ID=$WS VOICE_LINE_COPY_MODEL=$MODEL
cd "$REPO"
if [ "$PROVIDER" = codex ]; then
  VOICE_LINE_TEST_DOOR_DIR= VOICE_LINE_SESSION_WORKING_DIR=$BENCH/scratch/codex-ws \
    "$LINE_PYTHON" -u -m voice_line serve > "$RUN/n-line.log" 2>&1 &
else
  VOICE_LINE_TEST_DOOR_DIR=$RUN/n-door "$LINE_PYTHON" -u -m voice_line serve > "$RUN/n-line.log" 2>&1 &
fi
LINE=$!
"$LINE_PYTHON" -u -m voice_line rtc > "$RUN/n-leg.log" 2>&1 &
LEG=$!
trap 'kill $LINE $LEG 2>/dev/null; wait' TERM INT EXIT
wait
