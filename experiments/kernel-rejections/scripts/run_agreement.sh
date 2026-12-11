#!/usr/bin/env bash
# Noise agreement, 0.6.0 against a variant: the jittered copies (v1-v3, j1) and the 3MFs through engine-060 (live
# 0.6.0) and through engine/ (or ENGINE=engine-b, an environment variable) with the variant's switches, one job at a time:
#     bash scripts/run_agreement.sh NAME [VAR=value ...]          e.g. bash scripts/run_agreement.sh weld2 FLATFACE_WELD_MM=0.002
# Writes out/agree/060/{v,j1,3mf} (once, reused by later variants) and out/agree/NAME/{v,j1,3mf}, then
# out/agree/NAME-table.{md,json} (stability_table.py: base = 0.6.0 with release/noise-stability/out/final-060/parts as
# its STL runs, fixed = the variant with out/NAME/parts). A step with a summary.csv is skipped.
# Each copy runs alone once NEED_GB (default 6) GB of commit memory are free (scripts/bench_step.sh): a run killed
# part way and started again keeps every copy done and redoes only the one in progress.
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
ROOT="$(cd ../.. && pwd)"
PY="$ROOT/.build-venv/Scripts/python.exe"
source "$HERE/scripts/memory_wait.sh"   # NEED_GB, free_commit_gb, wait_for_memory
source "$HERE/scripts/bench_step.sh"    # bench_step
NAME="$1"
shift
NS="$ROOT/release/noise-stability"
SRC_A="${FLATFACE_SAMPLES:?set FLATFACE_SAMPLES to the folder holding the STL and 3MF files of the alligator magazine}"
mapfile -t PARTS < <(tr -d '\r' < "$NS/parts27.txt")
export PYTHONDONTWRITEBYTECODE=1
V=() J=()
for tag in v1 v2 v3; do for p in "${PARTS[@]}"; do V+=("$NS/inputs/jitter/$(basename "$p" .stl)-$tag.stl"); done; done
for p in "${PARTS[@]}"; do J+=("$NS/inputs/jitter/$(basename "$p" .stl)-j1.stl"); done
M=()
for p in pikatinirail pikatinirail_lang Magazine_lock Hebelhalter Magazine_body Magazine_body_200mm_1 Magazine_body_200mm_2; do
    M+=("$SRC_A/$p.3mf")
done

step() {            # step ENGINE_FOLDER OUT FILES...   (switches already exported or not)
    bench_step "$@"
    echo "  exit $? $(date +%H:%M:%S)"
}

( step engine-060 "$HERE/out/agree/060/v" "${V[@]}"
  step engine-060 "$HERE/out/agree/060/j1" "${J[@]}"
  step engine-060 "$HERE/out/agree/060/3mf" "${M[@]}" )
( for setting in "$@"; do export "$setting"; done
  step "${ENGINE:-engine}" "$HERE/out/agree/$NAME/v" "${V[@]}"
  step "${ENGINE:-engine}" "$HERE/out/agree/$NAME/j1" "${J[@]}"
  step "${ENGINE:-engine}" "$HERE/out/agree/$NAME/3mf" "${M[@]}" )
"$PY" -I "$NS/scripts/stability_table.py" "$HERE/out/agree/$NAME-table" \
    --reference "$ROOT/release/verification/v0.5.16-preview/desktop-cold-real-parts" \
    --base "$NS/out/final-060/parts" "$HERE/out/agree/060/v" "$HERE/out/agree/060/j1" "$HERE/out/agree/060/3mf" \
    --fixed "$HERE/out/$NAME/parts" "$HERE/out/agree/$NAME/v" "$HERE/out/agree/$NAME/j1" "$HERE/out/agree/$NAME/3mf" \
    > "$HERE/out/agree/$NAME-table.log" 2>&1
echo "agreement $NAME done $(date +%H:%M:%S)"
