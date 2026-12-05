#!/bin/bash
# Rival P: the goal Pipecat bot (SmallWebRTC, offer/answer over HTTP on PC_PORT, loopback only), with the shared Codex brain
# and the two session tools (goal/common). Env in: RUN, WS_ID, WS_DIR, GOAL_HOME, GOAL_MODEL.
set -euo pipefail
. "$(dirname "$0")/../../../env.sh"
G=$BENCH/goal
RUN=${RUN:?}
export RUN WS_ID=${WS_ID:?} WS_DIR=${WS_DIR:?} GOAL_HOME=${GOAL_HOME:-$G/home} GOAL_MODEL=${GOAL_MODEL:-gpt-6-luna}
export BRAIN_LOG=$RUN/brain.jsonl HF_HUB_OFFLINE=$BENCH_OFFLINE TRANSFORMERS_OFFLINE=$BENCH_OFFLINE
exec "$PC_PYTHON" -u "$G/stacks/pc/bot.py" > "$RUN/pc-bot.log" 2>&1
