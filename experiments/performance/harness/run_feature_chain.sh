#!/bin/bash
# The feature route, profiled, one heavy job at a time:
#   b. baseline: the snapshot's scripts with every prototype switched off, every process accounted (jobrun.py);
#   a. the same with all the prototypes on (vectorised blend fit + edges on demand, block pool, post stage);
# then the two compared part by part (and the baseline with the worker's own rollout, as a check of the snapshot).
# usage: bash run_feature_chain.sh <tag> <rollout folder of the worker> <parts.json> [steps, default ba]
PKG="${PERF_PACKAGE_ROOT:-$(cd "$(dirname "$0")/../../../../.." && pwd)}"
X="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PERF_PYTHON:-$PKG/.build-venv/Scripts/python.exe}"
T="$X/local/engines/feature-$1"
ROLLOUT="$2"
PARTS="$3"
STEPS="${4:-ba}"
LOG="$X/local/runs/feature-chain-$1.log"
echo "$(date +%H:%M:%S) feature chain $1 steps $STEPS" >> "$LOG"
if [[ "$STEPS" == *b* ]]; then
  FEATURE_FAST_FIT=0 FEATURE_FIT_CLAIMS=0 FEATURE_BLOCK_POOL=0 FEATURE_POST_PARALLEL=0 FEATURE_CHECK_CACHE=off FEATURE_SPLICE_ONCE=0 \
    "$PY" -I -B "$X/harness/run_feature_profile.py" --snapshot "$T/all" --parts "$PARTS" --out "$X/local/runs/feature-base-$1" >> "$LOG" 2>&1
  echo "$(date +%H:%M:%S) baseline done" >> "$LOG"
fi
if [[ "$STEPS" == *a* ]]; then
  "$PY" -I -B "$X/harness/run_feature_profile.py" --snapshot "$T/all" --parts "$PARTS" --out "$X/local/runs/feature-all-$1" >> "$LOG" 2>&1
  echo "$(date +%H:%M:%S) prototypes done" >> "$LOG"
fi
"$PY" -I -B "$X/harness/compare_runs.py" feature "$X/local/runs/feature-base-$1" "$X/local/runs/feature-all-$1" > "$X/local/runs/feature-compare-$1.md" 2>&1
"$PY" -I -B "$X/harness/compare_runs.py" feature "$X/local/runs/feature-base-$1" "$ROLLOUT" > "$X/local/runs/feature-vs-rollout-$1.md" 2>&1
echo "$(date +%H:%M:%S) feature chain done" >> "$LOG"
