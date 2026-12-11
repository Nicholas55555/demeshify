#!/usr/bin/env bash
# The parts the looser limits and their fallback change, through an engine copy with the speedups and
# FLATFACE_CHECK_REUSE=1: every reused place, outline, projection and measured solid is worked out again and must be
# the same bit for bit (the speedups' own check; a difference is written as "FLATFACE_CHECK_REUSE: ..."). The fallback
# re-plans a round with nothing changed but the vertices held to the old limit, the one reuse path the performance
# session's proofs did not take.
#     bash scripts/run_check_reuse.sh NAME ENGINE_FOLDER REFERENCE
# Writes out/NAME/parts, out/NAME-messages.txt (every check message found) and out/NAME-same-as-REFERENCE.txt.
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
ROOT="$(cd ../.. && pwd)"
PY="$ROOT/.build-venv/Scripts/python.exe"
source "$HERE/scripts/memory_wait.sh"
NAME="$1" ENGINE_DIR="$2" REF="$3"
for v in $(env | grep -o '^FLATFACE_[A-Z_]*'); do unset "$v"; done
export FLATFACE_CHECK_REUSE=1 PYTHONDONTWRITEBYTECODE=1
mapfile -t ALL < <(tr -d '\r' < "$ROOT/release/noise-stability/parts27.txt")
FILES=()
for line in 6 11 12 13 15 16 17 18 20 21 23; do FILES+=("${ALL[$((line - 1))]}"); done
OUT="$HERE/out/$NAME/parts"
if [ ! -f "$OUT/summary.csv" ]; then
    rm -rf "${OUT:?}"
    mkdir -p "$(dirname "$OUT")"
    wait_for_memory
    echo "check-reuse parts: ${#FILES[@]} files $(date +%H:%M:%S)"
    "$PY" -I "$HERE/$ENGINE_DIR/scripts/Benchmark-Rebuild.py" "${FILES[@]}" --output "$OUT" --jobs 1 > "$OUT.log" 2>&1
    echo "  exit $? $(date +%H:%M:%S)"
fi
grep -r -l "FLATFACE_CHECK_REUSE:\|reused .* differs\|mesh changed" "$OUT" "$OUT.log" > "$HERE/out/$NAME-messages.txt" 2>/dev/null
echo "files with check messages: $(wc -l < "$HERE/out/$NAME-messages.txt")"
"$PY" -I -B "$HERE/scripts/same_outputs.py" "$HERE/out/$REF/parts" "$OUT" --subset --ignore software.compiled_kernels \
    > "$HERE/out/$NAME-same-as-$REF.txt" 2>&1
echo "against $REF: $(tail -n 1 "$HERE/out/$NAME-same-as-$REF.txt")"
echo "check-reuse $NAME done $(date +%H:%M:%S)"
