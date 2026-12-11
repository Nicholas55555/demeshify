#!/usr/bin/env bash
# The 0.6.0 final benchmark on the live tree, against v0.5.16's record: the 28 fixtures, then the 27 real parts.
#     bash scripts/final_benchmark.sh [jobs]          (jobs at most 4; default 4)
# Each step is skipped when its folder already has a summary.csv, so a stopped run can be started again. Before each
# step, free commit memory must be at least 3 GB per job, or the step waits (checked every 30 s, at most 30 min).
# Writes out/final-060/{fixtures,parts} and the tables out/final-060-{fixtures,parts}.{md,json} (stability_table.py:
# the reference, the "base" and the "fixed" columns are v0.5.16, v0.5.16 and the final tree).
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
ROOT="$(cd ../.. && pwd)"                         # the project folder that holds flatface/
PY="$ROOT/.build-venv/Scripts/python.exe"
JOBS="${1:-4}"
if [ "$JOBS" -gt 4 ]; then JOBS=4; fi
RECORD="$ROOT/release/verification/v0.5.16-preview"
OUT="$HERE/out/final-060"
mkdir -p "$OUT"
mapfile -t PARTS < <(tr -d '\r' < parts27.txt)
mapfile -t FIX < <(tr -d '\r' < fixtures28.txt)
export PYTHONDONTWRITEBYTECODE=1

free_commit_gb() {
    powershell -NoProfile -Command "[math]::Round((Get-CimInstance Win32_OperatingSystem).FreeVirtualMemory / 1MB, 1)" | tr -d '\r'
}

wait_for_memory() {             # wait_for_memory GB
    local need="$1" tries=0 free
    while true; do
        free="$(free_commit_gb)"
        if awk -v f="$free" -v n="$need" 'BEGIN { exit !(f >= n) }'; then
            echo "free commit ${free} GB (need ${need}) $(date +%H:%M:%S)"
            return 0
        fi
        tries=$((tries + 1))
        if [ "$tries" -gt 60 ]; then
            echo "free commit still ${free} GB after 30 min (need ${need}): stopping"
            exit 2
        fi
        echo "free commit ${free} GB, waiting for ${need} $(date +%H:%M:%S)"
        sleep 30
    done
}

step() {                        # step NAME FILES...
    local name="$1" out="$OUT/$1"
    shift
    if [ -f "$out/summary.csv" ]; then echo "$name: done already"; return; fi
    rm -rf "$out"
    wait_for_memory $((3 * JOBS))
    echo "$name: $# files, $JOBS jobs, $(date +%H:%M:%S)"
    "$PY" -I "$ROOT/scripts/Benchmark-Rebuild.py" "$@" --output "$out" --jobs "$JOBS" > "$out.log" 2>&1
    local status=$?
    echo "$name: exit $status $(date +%H:%M:%S)"
}

grep -n "^VERSION" "$ROOT/flatface/rebuild.py"
step fixtures "${FIX[@]}"
step parts "${PARTS[@]}"
for name in fixtures parts; do
    record="$RECORD/desktop-cold-real-parts"
    if [ "$name" = fixtures ]; then record="$RECORD/desktop-cold-fixtures"; fi
    "$PY" -I scripts/stability_table.py "$HERE/out/final-060-$name" --reference "$record" --base "$record" \
        --fixed "$OUT/$name" > "$OUT/table-$name.log" 2>&1
    echo "table $name: exit $?"
done
echo "final benchmark done $(date +%H:%M:%S)"
