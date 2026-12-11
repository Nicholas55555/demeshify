#!/usr/bin/env bash
# build_v3.sh <part>: fusion-v3 files for one part from fusion-v2: both variants with the pass's new faces extended
# past their edges (extend_faces.py), their face lists, and a measurement of the exact file. Run from the project root.
part="$1"
G=release/face-reduction/experiments/grouping
S=release/cad-check/v0.5.16-preview/real-parts
V=release/verification/v0.5.16-preview/desktop-cold-real-parts
PY=.build-venv/Scripts/python.exe
IN=$G/fusion-v2
OUT=$G/fusion-v3
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 PYTHONUNBUFFERED=1
mkdir -p "$OUT"
for v in grouped grouped-bicubic; do
  timeout 1500 "$PY" -I $G/extend_faces.py "$IN/$part-$v.step" "$IN/$part-$v.faces.json" "$OUT/$part-$v.step" --report "$OUT/$part-$v.extend-report.json" 2>&1 | grep -v "^\*\*\|^ \*\*\|Step File\|^$"
  timeout 1500 "$PY" -I $G/faces_for_fusion.py "$OUT/$part-$v.step" "$S/$part.step" "$OUT/$part-$v.faces.json" 2>&1 | grep -v "^\*\*\|^ \*\*\|Step File\|^$"
done
cp "$IN/$part-grouped-bicubic.bicubic-report.json" "$OUT/"
STL=$("$PY" -I -c "import json,sys;print(json.load(open(sys.argv[1]))['source']['path'])" "$V/$part/report.json")
timeout 3600 "$PY" -I $G/measure.py "$STL" "$S/$part.step" "$OUT/$part-grouped.step" --json "$OUT/$part-grouped.measure.json" > /dev/null 2>&1
echo "$part measured: exit $?"
