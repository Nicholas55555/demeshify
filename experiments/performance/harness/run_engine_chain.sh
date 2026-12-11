#!/bin/bash
# The engine profiles, one after the other (one heavy job at a time on the shared machine):
#   1. v0.5.16 (local/engines/v0516-src) on the 27 real parts, as the release benchmark ran (no OpenBLAS setting);
#   2. design snap round 5 (local/engines/design-snap-r5) on the 19 STL-surface parts, as its worker ran it
#      (OPENBLAS_NUM_THREADS=1, FLATFACE_DESIGN_SNAP=1);
#   3. the parallel-reference prototype (local/engines/snap-parallel), the same way as 2.
# usage: bash run_engine_chain.sh <tag> [steps, default 123]
PKG="${PERF_PACKAGE_ROOT:-$(cd "$(dirname "$0")/../../../../.." && pwd)}"
X="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PERF_PYTHON:-$PKG/.build-venv/Scripts/python.exe}"
SURFACE=004,005,006,007,008,010,011,012,014,015,016,017,019,022,023,024,025,026,027
STEPS="${2:-123}"
LOG="$X/local/runs/chain-$1.log"
echo "$(date +%H:%M:%S) chain $1 steps $STEPS" >> "$LOG"
if [[ "$STEPS" == *1* ]]; then
  "$PY" -I -B "$X/harness/run_engine_profiles.py" --engine "$X/local/engines/v0516-src" --out "$X/local/runs/v0516-$1" >> "$LOG" 2>&1
  echo "$(date +%H:%M:%S) step 1 done" >> "$LOG"
fi
if [[ "$STEPS" == *2* ]]; then
  "$PY" -I -B "$X/harness/run_engine_profiles.py" --engine "$X/local/engines/design-snap-r5" --out "$X/local/runs/snap-r5-$1" \
      --only $SURFACE --env OPENBLAS_NUM_THREADS=1 --env FLATFACE_DESIGN_SNAP=1 >> "$LOG" 2>&1
  echo "$(date +%H:%M:%S) step 2 done" >> "$LOG"
fi
if [[ "$STEPS" == *3* ]]; then
  "$PY" -I -B "$X/harness/run_engine_profiles.py" --engine "$X/local/engines/snap-parallel" --out "$X/local/runs/snap-par-$1" \
      --only $SURFACE --env OPENBLAS_NUM_THREADS=1 --env FLATFACE_DESIGN_SNAP=1 --env FLATFACE_DESIGN_PARALLEL=1 >> "$LOG" 2>&1
  echo "$(date +%H:%M:%S) step 3 done" >> "$LOG"
fi
echo "$(date +%H:%M:%S) chain done" >> "$LOG"
