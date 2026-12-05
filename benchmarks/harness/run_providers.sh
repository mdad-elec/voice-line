#!/bin/bash
# Second part: the line end to end with real models, on THROWAWAY working sessions made for this (never a session you
# work in). The other stacks are not run here (see benchmarks/README.md).
#   Codex:  two models, 3 calls of 12 turns on the small session, then one pick-up each at ~100k and ~300k tokens.
#   Claude: two models, 1 call of 12 turns on the small session, one pick-up each at ~100k and ~300k tokens.
# The sessions' ids are read from files in benchmarks/scratch/ (made and padded as benchmarks/README.md describes):
#   <provider>-ws.id, <provider>-ws-100k.id, <provider>-ws-300k.id; Codex also needs the folder scratch/codex-ws.
# One run at a time, optional lock, nice 10, only while BENCH_BUSY_CMD (if set) does not report `open`.
#   benchmarks/harness/run_providers.sh codex|claude
# CODEX_MODELS / CLAUDE_MODELS override the models (defaults: the ones measured).
set -uo pipefail
. "$(dirname "$0")/../env.sh"
PROV=$1
if [ "$PROV" = codex ]; then MODELS=${CODEX_MODELS:-"gpt-6-luna gpt-6.2-sol"}; SMALL_CALLS="1 2 3"
else MODELS=${CLAUDE_MODELS:-"claude-opus-5-5 sonnet"}; SMALL_CALLS="1"; fi
one() {   # model session tag id-file
  local M=$1 S=$2 TAG=$3 IDF=$4
  local WS; WS=$(cat "$BENCH/scratch/$IDF")
  local OUT=$BENCH/results/raw-prov/$PROV-$M/$TAG
  for attempt in 1 2 3; do
    while [ "$(bench_busy)" = open ]; do echo "$(date +%T) busy (BENCH_BUSY_CMD): waiting"; sleep 30; done
    rm -rf "$OUT"; mkdir -p "$OUT"
    { echo "load: $(cut -d' ' -f1-3 /proc/loadavg)"; free -m | sed -n 2p
      echo "context_tokens: $(cat "$BENCH/scratch/${IDF%.id}.size" 2>/dev/null || echo small)"; } > "$OUT/conditions.txt"
    echo "$(date +%T) $PROV $M $TAG"
    PROVIDER=$PROV MODEL=$M WS=$WS bench_wrap node "$BENCH/harness/caller.mjs" \
      --stack n --runner run_provider.sh --session "$BENCH/runtime/sessions/$S" --out "$OUT" --launch --tail 30
    [ -e "$OUT/aborted.json" ] && continue
    "$LK_PYTHON" "$BENCH/harness/analyse.py" "$OUT" | cut -c1-300
    break
  done
}
[ -n "${SKIP_SMALL:-}" ] || for M in $MODELS; do for k in $SMALL_CALLS; do one "$M" prov "small-$k" "$PROV-ws.id"; done; done
for M in $MODELS; do one "$M" pick pick-100k "$PROV-ws-100k.id"; done
for M in $MODELS; do one "$M" pick pick-300k "$PROV-ws-300k.id"; done
