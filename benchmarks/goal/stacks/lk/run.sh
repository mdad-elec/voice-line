#!/bin/bash
# Rival L: livekit-server (dev mode, loopback only, port 7880) + the goal agent worker (`start`: self-hosted mode), with the
# shared Codex brain and the two session tools (goal/common). Nothing hosted: LiveKit Inference points at a closed port.
# Env in: RUN (run folder), WS_ID (working-session thread), WS_DIR (its scratch repository), GOAL_HOME, GOAL_MODEL.
set -euo pipefail
. "$(dirname "$0")/../../../env.sh"
G=$BENCH/goal
RUN=${RUN:?}
export RUN WS_ID=${WS_ID:?} WS_DIR=${WS_DIR:?} GOAL_HOME=${GOAL_HOME:-$G/home} GOAL_MODEL=${GOAL_MODEL:-gpt-6-luna}
export BRAIN_LOG=$RUN/brain.jsonl
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
export LIVEKIT_INFERENCE_URL=http://127.0.0.1:9 HF_HUB_OFFLINE=$BENCH_OFFLINE TRANSFORMERS_OFFLINE=$BENCH_OFFLINE
"$LIVEKIT_SERVER" --dev --bind 127.0.0.1 --node-ip 127.0.0.1 > "$RUN/lk-server.log" 2>&1 &
SRV=$!
"$LK_PYTHON" -u "$G/stacks/lk/agent.py" start > "$RUN/lk-agent.log" 2>&1 &
AG=$!
trap 'kill $AG 2>/dev/null; sleep 2; kill $SRV 2>/dev/null; wait' TERM INT EXIT
wait
