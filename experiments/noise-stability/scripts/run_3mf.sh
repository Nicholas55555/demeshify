#!/usr/bin/env bash
# The 7 same-export 3MFs through both engines, with the mesh-formats hook applied (engine-3mf, engine-base-3mf are
# engine and engine-base with release/mesh-formats/hook.diff; the plain copies refuse anything but an STL).
#     bash scripts/run_3mf.sh [jobs]
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
PY="$HERE/../../.build-venv/Scripts/python.exe"
JOBS="${1:-4}"
SRC_A="${FLATFACE_SAMPLES:?set FLATFACE_SAMPLES to the folder holding the STL and 3MF files of the alligator magazine}"
export PYTHONDONTWRITEBYTECODE=1
THREEMF=()
for p in pikatinirail pikatinirail_lang Magazine_lock Hebelhalter Magazine_body Magazine_body_200mm_1 Magazine_body_200mm_2; do
    THREEMF+=("$SRC_A/$p.3mf")
done
for pair in "engine-3mf new-3mf" "engine-base-3mf base-3mf"; do
    set -- $pair
    out="$HERE/out/full/$2"
    rm -rf "$out"
    echo "3mf: $1 -> $2 $(date +%H:%M:%S)"
    "$PY" -I "$HERE/$1/scripts/Benchmark-Rebuild.py" "${THREEMF[@]}" --output "$out" --jobs "$JOBS" > "$out.log" 2>&1
    echo "3mf: exit $? $(date +%H:%M:%S)"
done
