#!/usr/bin/env bash
# run_hybrid.sh <hybrid.step> <part> <out dir>: the grouping pass (v3 rules) as a post-pass on the feature route's
# spliced file, one part, one process at a time. Run from the project root. Reads the hybrid; writes only to <out dir>:
#   <part>-pass.step            the pass's result (exact borders, no margins)
#   <part>-grouped.step         the same with the new faces' surfaces continued 1 mm past their edges (v3)
#   <part>-grouped.faces.json   faces the pass made, against the hybrid (made new / grown)
#   <part>.pass.json, .measure.json (against the hybrid), .hybrid-report.json, fusion-lists.json
hybrid="$1"; part="$2"; OUT="$3"
G=release/face-reduction/experiments/grouping
S=release/cad-check/v0.5.16-preview/real-parts
V=release/verification/v0.5.16-preview/desktop-cold-real-parts
PY=.build-venv/Scripts/python.exe
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 PYTHONUNBUFFERED=1
mkdir -p "$OUT"
start=$(date +%s)
echo "== $part $(date +%H:%M:%S) from $hybrid"
timeout 3600 "$PY" -I $G/run_part.py "$hybrid" "$V" "$OUT/$part-pass.step" --part "$part" --json "$OUT/$part.pass.json" > "$OUT/$part.log" 2>&1
echo "   pass exit $? after $(( $(date +%s) - start )) s"
[ -f "$OUT/$part-pass.step" ] || { echo "   no result written (nothing applied?)"; exit 0; }
STL=$("$PY" -I -c "import json,sys;print(json.load(open(sys.argv[1]))['source']['path'])" "$V/$part/report.json")
timeout 1800 "$PY" -I $G/measure.py "$STL" "$hybrid" "$OUT/$part-pass.step" --json "$OUT/$part.measure.json" > "$OUT/$part.measure.log" 2>&1
echo "   measure exit $? after $(( $(date +%s) - start )) s"
timeout 1800 "$PY" -I $G/faces_for_fusion.py "$OUT/$part-pass.step" "$hybrid" "$OUT/$part-pass.faces.json" 2>&1 | grep -v "^\*\*\|^ \*\*\|Step File\|^$"
timeout 1800 "$PY" -I $G/extend_faces.py "$OUT/$part-pass.step" "$OUT/$part-pass.faces.json" "$OUT/$part-grouped.step" --report "$OUT/$part-grouped.extend-report.json" 2>&1 | grep -v "^\*\*\|^ \*\*\|Step File\|^$"
timeout 1800 "$PY" -I $G/faces_for_fusion.py "$OUT/$part-grouped.step" "$hybrid" "$OUT/$part-grouped.faces.json" 2>&1 | grep -v "^\*\*\|^ \*\*\|Step File\|^$"
timeout 1800 "$PY" -I $G/hybrid_report.py "$OUT/$part.pass.json" "$hybrid" "$S/$part.step" "$OUT/$part.hybrid-report.json" 2>&1 | grep -v "^\*\*\|^ \*\*\|Step File\|^$"
timeout 1800 "$PY" -I $G/fusion_lists.py "$OUT" "$OUT/fusion-lists.json" 2>&1 | grep -v "^\*\*\|^ \*\*\|Step File\|^$"
echo "   all done after $(( $(date +%s) - start )) s"
