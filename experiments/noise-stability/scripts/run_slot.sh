#!/usr/bin/env bash
# Engine runs for the noise-stability work, in the order agreed with the original session. Run from anywhere:
#     bash scripts/run_slot.sh [first_step] [jobs]
# Each step writes its own folder under out/full and is skipped when that folder already has a summary.csv, so the
# script can be stopped and started again. Results only: timings are not compared.
#   1 fixed engine, 27 STLs            2 base engine, 27 STLs
#   3 fixed engine, per-value copies v1-v3 (81)   4 base engine, the same
#   5 fixed engine, 7 3MFs             6 base engine, 7 3MFs
#   7 fixed engine, 28 fixtures        8 reopen probe of pikatinirail_lang (both engines)
#   9 fixed engine, per-vertex copies j1 (27)     10 base engine, the same
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
PY="$HERE/../../.build-venv/Scripts/python.exe"
FIRST="${1:-1}"
JOBS="${2:-4}"
SRC_A="${FLATFACE_SAMPLES:?set FLATFACE_SAMPLES to the folder holding the STL and 3MF files of the alligator magazine}"
mapfile -t PARTS < <(tr -d '\r' < parts27.txt)
mapfile -t FIX < <(tr -d '\r' < fixtures28.txt)      # the 28 files of v0.5.16's record
export PYTHONDONTWRITEBYTECODE=1
mkdir -p "$HERE/out/full"

copies() {          # copies TAG...: the jittered copies of the 27 parts for these tags
    local tag part stem
    for tag in "$@"; do
        for part in "${PARTS[@]}"; do
            stem="$(basename "$part" .stl)"
            echo "$HERE/inputs/jitter/$stem-$tag.stl"
        done
    done
}

step() {            # step NUMBER ENGINE OUT FILES...
    local number="$1" engine="$2" out="$HERE/out/full/$3"
    shift 3
    if [ "$number" -lt "$FIRST" ]; then return; fi
    if [ -f "$out/summary.csv" ]; then echo "step $number: $out done already"; return; fi
    rm -rf "$out"
    echo "step $number: $engine -> $(basename "$out") ($# files) $(date +%H:%M:%S)"
    "$PY" -I "$HERE/$engine/scripts/Benchmark-Rebuild.py" "$@" --output "$out" --jobs "$JOBS" > "$out.log" 2>&1
    echo "step $number: exit $? $(date +%H:%M:%S)"
}

mapfile -t V < <(copies v1 v2 v3)
mapfile -t J < <(copies j1)
THREEMF=()
for p in pikatinirail pikatinirail_lang Magazine_lock Hebelhalter Magazine_body Magazine_body_200mm_1 Magazine_body_200mm_2; do
    THREEMF+=("$SRC_A/$p.3mf")
done

step 1 engine new-orig "${PARTS[@]}"
step 2 engine-base base-orig "${PARTS[@]}"
step 3 engine new-v "${V[@]}"
step 4 engine-base base-v "${V[@]}"
step 5 engine new-3mf "${THREEMF[@]}"
step 6 engine-base base-3mf "${THREEMF[@]}"
step 7 engine new-fixtures "${FIX[@]}"
if [ 8 -ge "$FIRST" ]; then
    LANG_FILES=("$SRC_A/pikatinirail_lang.stl" "$SRC_A/pikatinirail_lang.3mf" "$HERE/inputs/jitter/pikatinirail_lang-v1.stl"
                "$HERE/inputs/jitter/pikatinirail_lang-v2.stl" "$HERE/inputs/jitter/pikatinirail_lang-v3.stl")
    for engine in engine-base engine; do
        echo "step 8: reopen probe, $engine $(date +%H:%M:%S)"
        OPENBLAS_NUM_THREADS=1 "$PY" -I scripts/reopen_probe.py "$HERE/$engine" "$HERE/out/reopen-$engine" "${LANG_FILES[@]}" \
            > "$HERE/out/reopen-$engine.log" 2>&1
    done
fi
step 9 engine new-j1 "${J[@]}"
step 10 engine-base base-j1 "${J[@]}"
echo "all steps done $(date +%H:%M:%S)"
