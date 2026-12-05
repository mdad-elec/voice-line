#!/bin/bash
# The voice line (this repository's package), a SEPARATE test instance on spare loopback ports (N_LINE_PORT / N_LEG_PORT,
# default 8838 / 8839) with its own state in the run folder, the stub brain as its copy through the line's test seam for a
# talker command (test.talker_command, with test.door_dir standing in for the working session). No working session, no
# model call. It never reads or changes another line's configuration: every setting it needs is given here by its
# VOICE_LINE_<SECTION>_<KEY> variable over the defaults.
# Env in: RUN (the run folder), STUB_* (see common/stub_brain.py).
set -euo pipefail
. "$(dirname "$0")/../../env.sh"
RUN=${RUN:?}
mkdir -p "$RUN/n-state" "$RUN/n-door" "$BENCH/runtime"
TOKEN=$BENCH/runtime/n-token
[ -s "$TOKEN" ] || (umask 077; head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$TOKEN")
export VOICE_LINE_CONFIG=/dev/null
export VOICE_LINE_MODELS_OFFLINE=true VOICE_LINE_MODELS_PARAKEET_DIR=$PARAKEET_DIR VOICE_LINE_MODELS_HF_HOME=$HF_HOME \
  VOICE_LINE_LINE_PORT=$N_LINE_PORT VOICE_LINE_LINE_KEY_FILE=$TOKEN VOICE_LINE_LINE_KEY_COMMAND= \
  VOICE_LINE_LINE_STATE_DIR=$RUN/n-state VOICE_LINE_LINE_NO_AUDIO=false \
  VOICE_LINE_RTC_MODE=live VOICE_LINE_RTC_PORT=$N_LEG_PORT VOICE_LINE_RTC_TURN_URLS= VOICE_LINE_RTC_ICE_SERVERS= \
  VOICE_LINE_RTC_TURN_SECRET_COMMAND= VOICE_LINE_RTC_TURN_SECRET_FILE= VOICE_LINE_TEST_RTC_ALLOW_ORIGIN=
cd "$REPO"
VOICE_LINE_TEST_DOOR_DIR=$RUN/n-door VOICE_LINE_TEST_TALKER_COMMAND="$LINE_PYTHON $BENCH/stacks/n/stub_fork.py" \
  VOICE_LINE_SESSION_PROVIDER= VOICE_LINE_SESSION_ID= VOICE_LINE_COPY_MODEL= \
  "$LINE_PYTHON" -u -m voice_line serve > "$RUN/n-line.log" 2>&1 &
LINE=$!
"$LINE_PYTHON" -u -m voice_line rtc > "$RUN/n-leg.log" 2>&1 &
LEG=$!
trap 'kill $LINE $LEG 2>/dev/null; wait' TERM INT EXIT
wait
