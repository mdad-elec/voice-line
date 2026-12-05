#!/bin/bash
# Run every session (or the ones named) against one stack, one at a time, each in a fresh launch of the stack, each under
# the optional lock at nice 10, each only while BENCH_BUSY_CMD (if set) does not report `open`. Then analyse.
#   benchmarks/harness/run_stack.sh n|lk|pc [session ...]
# ATTEMPTS (default 3): how often a run stopped by BENCH_BUSY_CMD is retried.
set -uo pipefail
. "$(dirname "$0")/../env.sh"
STACK=$1; shift
SESSIONS=${*:-idle short long pauses barge backchannel noise echo25 echo10 noisy}
for S in $SESSIONS; do
 [ -e "$BENCH/runtime/sessions/$S/plan.json" ] || { echo "no session $S: run harness/make_sessions.py first"; exit 2; }
 for attempt in $(seq 1 "${ATTEMPTS:-3}"); do
  OUT=$BENCH/results/raw/$STACK/$S
  while [ "$(bench_busy)" = open ]; do echo "$(date +%T) busy (BENCH_BUSY_CMD): waiting"; sleep 30; done
  rm -rf "$OUT"; mkdir -p "$OUT"
  REPLY=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['reply_sentences'])" "$BENCH/runtime/sessions/$S/plan.json")
  ECHO=""
  case $S in echo25) ECHO="--echo-db -25";; echo10) ECHO="--echo-db -10";; esac
  { echo "load: $(cut -d' ' -f1-3 /proc/loadavg)"; free -m | sed -n 2p; } > "$OUT/conditions.txt"
  echo "$(date +%T) $STACK $S (reply $REPLY sentences) $ECHO"
  STUB_LOG=$OUT/stub.jsonl STUB_REPLY_SENTENCES=$REPLY \
    bench_wrap node "$BENCH/harness/caller.mjs" --stack "$STACK" --session "$BENCH/runtime/sessions/$S" --out "$OUT" \
    --launch --tail 12 $ECHO
  { echo "after: load $(cut -d' ' -f1-3 /proc/loadavg)"; free -m | sed -n 2p; } >> "$OUT/conditions.txt"
  if [ -e "$OUT/aborted.json" ]; then echo "stopped: $(cat "$OUT/aborted.json"); retrying"; continue; fi
  "$LK_PYTHON" "$BENCH/harness/analyse.py" "$OUT" | cut -c1-400
  break
 done
done
