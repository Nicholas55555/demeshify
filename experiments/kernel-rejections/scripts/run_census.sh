#!/usr/bin/env bash
# The STL-surface route's census (scripts/census_run.py) over the 27 parts, one process per part, so each part can
# wait for memory and a stopped run picks up where it stopped:
#     bash scripts/run_census.sh NAME ENGINE_FOLDER [VAR=value ...]
#     e.g. bash scripts/run_census.sh census27-weld2 engine-b CENSUS_WELD_MM=0.002
# Appends to out/NAME.jsonl. A part with a 'done' or 'failed' event there is skipped. If the last part was cut off
# mid-way (a 'file' event with neither), its lines are moved to out/NAME.cut.jsonl first. Each part starts only once
# NEED_GB (default 6) GB of commit memory are free (scripts/memory_wait.sh).
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
ROOT="$(cd ../.. && pwd)"
PY="$ROOT/.build-venv/Scripts/python.exe"
source "$HERE/scripts/memory_wait.sh"   # NEED_GB, free_commit_gb, wait_for_memory
NAME="$1"
ENGINE_DIR="$2"
shift 2
for setting in "$@"; do export "$setting"; done
OUT="$HERE/out/$NAME.jsonl"
LOG="$HERE/out/$NAME.log"
touch "$OUT"
cut_line="$(awk '/"event": "file"/ { start = NR; ended = 0 } /"event": "(done|failed)"/ { ended = 1 }
                 END { if (start && !ended) print start }' "$OUT")"
if [ -n "$cut_line" ]; then
    tail -n +"$cut_line" "$OUT" >> "$HERE/out/$NAME.cut.jsonl"
    head -n $((cut_line - 1)) "$OUT" > "$OUT.tmp" && mv "$OUT.tmp" "$OUT"
    echo "a part cut off mid-way: its lines (from line $cut_line) moved to out/$NAME.cut.jsonl"
fi
mapfile -t DONE < <(grep -o '"event": "file", "file": "[^"]*"' "$OUT" | sed 's/.*"file": "\(.*\)"$/\1/')
mapfile -t PARTS < <(tr -d '\r' < "$ROOT/release/noise-stability/parts27.txt")
echo "census $NAME: ${#DONE[@]} of ${#PARTS[@]} parts done already; $ENGINE_DIR $*"
for part in "${PARTS[@]}"; do
    base="$(basename "$part")"
    if [ "${#DONE[@]}" -gt 0 ] && printf '%s\n' "${DONE[@]}" | grep -qxF -- "$base"; then continue; fi
    wait_for_memory
    echo "$base $(date +%H:%M:%S)"
    "$PY" -I -B "$HERE/scripts/census_run.py" "$HERE/$ENGINE_DIR" "$OUT" "$part" >> "$LOG" 2>&1
    echo "  exit $? $(date +%H:%M:%S)"
done
echo "census $NAME done $(date +%H:%M:%S)"
