#!/usr/bin/env bash
# Run the grouping pass and the measurement on a list of v0.5.16 parts, one after another.
# usage: bash run_parts.sh <out dir> <part> [<part> ...]      (part = NNN-name, as in release/cad-check/v0.5.16-preview/real-parts)
# Run from FlatFaceFusion_Codex_Handoff.
set -u
OUT="$1"; shift
G=release/face-reduction/experiments/grouping
CODE="${CODE:-$G}"
S=release/cad-check/v0.5.16-preview/real-parts
V=release/verification/v0.5.16-preview/desktop-cold-real-parts
PY=.build-venv/Scripts/python.exe
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 PYTHONUNBUFFERED=1
mkdir -p "$OUT"
for part in "$@"; do
  start=$(date +%s)
  echo "== $part $(date +%H:%M:%S)"
  timeout 5400 "$PY" -I "$CODE/run_part.py" "$S/$part.step" "$V" "$OUT/$part.step" --json "$OUT/$part.pass.json" > "$OUT/$part.log" 2>&1
  echo "   pass exit $? after $(( $(date +%s) - start )) s"
  STL=$("$PY" -I -c "import json,sys;print(json.load(open(sys.argv[1]))['source']['path'])" "$V/$part/report.json")
  if [ -f "$OUT/$part.step" ]; then
    timeout 3600 "$PY" -I "$CODE/measure.py" "$STL" "$S/$part.step" "$OUT/$part.step" --json "$OUT/$part.measure.json" > "$OUT/$part.measure.log" 2>&1
    echo "   measure exit $? after $(( $(date +%s) - start )) s"
  fi
done
echo "== all done $(date +%H:%M:%S)"
