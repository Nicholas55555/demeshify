#!/usr/bin/env bash
# The release check: the 27 parts and 28 fixtures through an engine copy with NO switches set, then each output
# compared with a reference run file by file (same_outputs.py: STEP data, report facts but the run's own and the
# compiled module's version string, section entities, validation lines, summary rows):
#     bash scripts/run_release_check.sh NAME ENGINE_FOLDER REFERENCE
#     e.g. bash scripts/run_release_check.sh rel061i-limits release-0.6.1/engine-061i-limits limits
# ENGINE_FOLDER is relative to this folder, or "live" for the project's own tree (its scripts/Benchmark-Rebuild.py).
# Writes out/NAME/{parts,fixtures} (run_variant.sh: one job, memory waits, checked against 0.6.0 too) and
# out/NAME-same-as-REFERENCE-{parts,fixtures}.txt.
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
ROOT="$(cd ../.. && pwd)"
PY="$ROOT/.build-venv/Scripts/python.exe"
NAME="$1" ENGINE_DIR="$2" REF="$3"
for v in $(env | grep -o '^FLATFACE_[A-Z_]*'); do echo "unsetting $v"; unset "$v"; done
if [ "$ENGINE_DIR" = live ]; then ENGINE_DIR="../.."; fi
ENGINE="$ENGINE_DIR" bash "$HERE/scripts/run_variant.sh" "$NAME"
for step in parts fixtures; do
    "$PY" -I -B "$HERE/scripts/same_outputs.py" "$HERE/out/$REF/$step" "$HERE/out/$NAME/$step" \
        --ignore software.compiled_kernels > "$HERE/out/$NAME-same-as-$REF-$step.txt" 2>&1
    echo "$step against $REF: $(tail -n 1 "$HERE/out/$NAME-same-as-$REF-$step.txt")"
done
echo "release check $NAME done $(date +%H:%M:%S)"
