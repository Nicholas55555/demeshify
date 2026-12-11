#!/usr/bin/env bash
# Engine runs of the parts the seam and bend fixes change, one job (single process), results only:
#     bash scripts/rerun_changed.sh [jobs] PART_STEM [PART_STEM ...]
# Per part stem: its STL (from parts27.txt), its copies v1-v3 and j1 under the engine, and its 3MF, if one sits beside
# the STL, under the 3MF copy. Writes out/full2/new-stl, new-v, new-j1 and new-3mf, and beside them, for the table,
# out/full2/prev-* with the earlier fixed-engine runs' report.json of the same files.
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
PY="$HERE/../../.build-venv/Scripts/python.exe"
JOBS="$1"
shift
mapfile -t PARTS < <(tr -d '\r' < parts27.txt)
export PYTHONDONTWRITEBYTECODE=1
OUT="$HERE/out/${RERUN_OUT:-full2}"
mkdir -p "$OUT"
STL=() V=() J=() THREEMF=()
for stem in "$@"; do
    part=""
    for candidate in "${PARTS[@]}"; do
        if [ "$(basename "$candidate" .stl)" = "$stem" ]; then part="$candidate"; fi
    done
    if [ -z "$part" ]; then echo "no part $stem"; exit 1; fi
    STL+=("$part")
    for tag in v1 v2 v3; do V+=("$HERE/inputs/jitter/$stem-$tag.stl"); done
    J+=("$HERE/inputs/jitter/$stem-j1.stl")
    if [ -f "${part%.stl}.3mf" ]; then THREEMF+=("${part%.stl}.3mf"); fi
done

run() {             # run ENGINE TAG FILES...
    local engine="$1" out="$OUT/$2"
    shift 2
    if [ "$#" -eq 0 ]; then return; fi
    rm -rf "$out"
    echo "$(basename "$out"): $engine, $# files $(date +%H:%M:%S)"
    "$PY" -I "$HERE/$engine/scripts/Benchmark-Rebuild.py" "$@" --output "$out" --jobs "$JOBS" > "$out.log" 2>&1
    local status=$?
    echo "$(basename "$out"): exit $status $(date +%H:%M:%S)"
}

previous() {        # previous TAG OLD_FOLDER FILES...: the earlier runs' reports of these files
    local out="$OUT/$1" old="$HERE/out/full/$2" file name run
    shift 2
    rm -rf "$out"
    mkdir -p "$out"
    for file in "$@"; do
        name="$(basename "$file")"
        for run in "$old"/*/; do
            # request.json names the source as a JSON string: its folders end in an escaped backslash or a slash
            if grep -qF -e "\\\\$name\"" -e "/$name\"" "$run/request.json" 2>/dev/null; then
                mkdir -p "$out/$(basename "$run")"
                cp "$run/report.json" "$out/$(basename "$run")/report.json"
            fi
        done
    done
}

previous prev-stl new-orig "${STL[@]}"
previous prev-v new-v "${V[@]}"
previous prev-j1 new-j1 "${J[@]}"
previous prev-3mf new-3mf "${THREEMF[@]}"
run engine new-stl "${STL[@]}"
run engine new-v "${V[@]}"
run engine new-j1 "${J[@]}"
run engine-3mf new-3mf "${THREEMF[@]}"
echo "rerun done $(date +%H:%M:%S)"
