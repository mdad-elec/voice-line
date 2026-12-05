#!/bin/bash
# LiveKit: livekit-server (dev mode, loopback only, its default port 7880, its built-in dev key pair) + the agent worker
# (`start`: self-hosted production mode). Nothing hosted: LiveKit Inference is pointed at a closed local port and models
# load offline (BENCH_OFFLINE=1).
set -euo pipefail
. "$(dirname "$0")/../../env.sh"
RUN=${RUN:?}
export LIVEKIT_URL=ws://127.0.0.1:7880 LIVEKIT_API_KEY=devkey LIVEKIT_API_SECRET=secret
export LIVEKIT_INFERENCE_URL=http://127.0.0.1:9 HF_HUB_OFFLINE=$BENCH_OFFLINE TRANSFORMERS_OFFLINE=$BENCH_OFFLINE
"$LIVEKIT_SERVER" --dev --bind 127.0.0.1 --node-ip 127.0.0.1 > "$RUN/lk-server.log" 2>&1 &
SRV=$!
"$LK_PYTHON" -u "$BENCH/stacks/lk/agent.py" start > "$RUN/lk-agent.log" 2>&1 &
AG=$!
trap 'kill $AG 2>/dev/null; sleep 2; kill $SRV 2>/dev/null; wait' TERM INT EXIT
wait
