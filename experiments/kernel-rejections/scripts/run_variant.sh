#!/usr/bin/env bash
# The 27 parts and the 28 fixtures through this folder's engine copy with an experiment's switches, one job, then
# checked against the 0.6.0 final benchmark (release/noise-stability/out/final-060):
#     bash scripts/run_variant.sh NAME [VAR=value ...]        e.g. bash scripts/run_variant.sh weld2 FLATFACE_WELD_MM=0.002
# Writes out/NAME/{parts,fixtures} and out/NAME-{parts,fixtures}-check.md. A step with a summary.csv is skipped.
# ENGINE=engine-b (an environment variable) runs another engine copy of this folder; the default is engine.
# Each file runs alone once NEED_GB (default 6) GB of commit memory are free (bench_step.sh): a run killed part way
# and started again keeps the files done and redoes only the one in progress.
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
ROOT="$(cd ../.. && pwd)"
PY="$ROOT/.build-venv/Scripts/python.exe"
source "$HERE/scripts/memory_wait.sh"   # NEED_GB, free_commit_gb, wait_for_memory
source "$HERE/scripts/bench_step.sh"    # bench_step

NAME="$1"
shift
for setting in "$@"; do export "$setting"; done
export PYTHONDONTWRITEBYTECODE=1
OUT="$HERE/out/$NAME"
BASE="$ROOT/release/noise-stability/out/final-060"
mkdir -p "$OUT"
mapfile -t PARTS < <(tr -d '\r' < "$ROOT/release/noise-stability/parts27.txt")
mapfile -t FIX < <(tr -d '\r' < "$ROOT/release/noise-stability/fixtures28.txt")
for step in parts fixtures; do
    if [ -f "$OUT/$step/summary.csv" ]; then echo "$step: done already"; continue; fi
    if [ "$step" = parts ]; then files=("${PARTS[@]}"); else files=("${FIX[@]}"); fi
    echo "$step: ${#files[@]} files, 1 job, $* $(date +%H:%M:%S)"
    bench_step "${ENGINE:-engine}" "$OUT/$step" "${files[@]}"
    status=$?
    echo "$step: exit $status $(date +%H:%M:%S)"
    [ -f "$OUT/$step/summary.csv" ] || continue
    "$PY" -I "$ROOT/release/noise-stability/scripts/final_check.py" "$BASE/$step" "$OUT/$step" "$OUT-$step-check.md" \
        > "$OUT-$step-check.log" 2>&1
    tail -2 "$OUT-$step-check.log"
done
echo "variant $NAME done $(date +%H:%M:%S)"
