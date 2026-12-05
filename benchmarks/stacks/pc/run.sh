#!/bin/bash
# Pipecat: the bot (SmallWebRTC transport, offer/answer over HTTP on PC_PORT, loopback only).
set -euo pipefail
. "$(dirname "$0")/../../env.sh"
RUN=${RUN:?}
export HF_HUB_OFFLINE=$BENCH_OFFLINE TRANSFORMERS_OFFLINE=$BENCH_OFFLINE
exec "$PC_PYTHON" -u "$BENCH/stacks/pc/bot.py" > "$RUN/pc-bot.log" 2>&1
