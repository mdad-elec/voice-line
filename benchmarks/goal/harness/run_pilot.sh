#!/bin/bash
# The pilot: the listed cases (default: one or two per family) on every stack, one run at a time, each under BENCH_LOCK at
# nice 10 and only while BENCH_BUSY_CMD does not print `open` (run_case.py waits; caller_goal.mjs stops a call that meets
# it, and the run is retried once). Stacks interleaved per case. Each run is scored straight after (score.py).
#   benchmarks/goal/harness/run_pilot.sh [case ...]        STACKS="ours lk pc" by default; TAG=pilot by default
set -uo pipefail
. "$(dirname "$0")/../../env.sh"
G=$BENCH/goal
CASES=${*:-h1-rename h3-fixslug e1-doing u2-speaking s1-stop-switch l-100k l-300k c1-hangup-done i-selfcorrect i-noise}
STACKS=${STACKS:-ours lk pc}
TAG=${TAG:-pilot}
mkdir -p "$G/results/logs"
for C in $CASES; do
  for S in $STACKS; do
    for attempt in 1 2; do
      OUT=$(bench_wrap python3 "$G/harness/run_case.py" $S $C --tag $TAG 2>>"$G/results/logs/$TAG.err" | tail -1)
      echo "$(date +%T) $S $C -> $OUT"
      if [ -d "$OUT" ]; then
        nice -n 10 "$LK_PYTHON" "$G/harness/score.py" "$OUT" > /dev/null 2>>"$G/results/logs/$TAG.err"
        if ls "$OUT"/aborted*.json >/dev/null 2>&1; then echo "  stopped by BENCH_BUSY_CMD: retry"; mv "$OUT" "$OUT-aborted"; continue; fi
      fi
      break
    done
  done
done
python3 "$G/harness/report_goal.py" $TAG > /dev/null
echo "$(date +%T) $TAG done"
