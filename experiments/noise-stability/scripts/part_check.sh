#!/usr/bin/env bash
# Recognition-level check of one part, seconds for a small one: the unchanged engine against the fixed one on the
# STL, then both engines on its per-value copies (v1-v3), one per-vertex copy (j1) and any extra files given.
#     bash scripts/part_check.sh PART.stl [PART.3mf ...]
# Writes out/parts/<stem>/ and prints one line per comparison.
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
PY="$HERE/../../.build-venv/Scripts/python.exe"
export OPENBLAS_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
part="$1"
stem="$(basename "$part" .stl)"
out="$HERE/out/parts/$stem"
rm -rf "$out"
mkdir -p "$out"
copies=("$part")
for tag in v1 v2 v3 j1; do copies+=("$HERE/inputs/jitter/$stem-$tag.stl"); done
for extra in "${@:2}"; do copies+=("$extra"); done          # e.g. the part's 3MF
"$PY" -I scripts/dump_recognition.py "$HERE/engine-base" "$out/base" "${copies[@]}" > /dev/null
"$PY" -I scripts/dump_recognition.py "$HERE/engine" "$out/new" "${copies[@]}" > /dev/null
name="$(basename "$part")"
summary() {
    "$PY" -I -c "
import json, sys
rows = json.load(open(sys.argv[1]))
for row in rows:
    same = (not row['label_changes'] and not row['surfaces_only_in_ref'] and not row['surfaces_only_in_other']
            and row['planes'][0] == row['planes'][1] and not row['planes_only_in_ref']
            and not row['groups_only_in_ref'] and not row['groups_only_in_other']
            and not row['more_only_in_ref'] and not row['more_only_in_other'])
    print(f\"{sys.argv[2]:9s} {row['file'][:44]:44s} {'SAME' if same else 'DIFF'} labels {row['label_kinds']} \"
          f\"planes {row['planes']} groups {row['groups']} grouped {row['grouped_triangles']} \"
          f\"surfaces -{row['surfaces_only_in_ref']} +{row['surfaces_only_in_other']}\")
" "$1" "$2"
}
"$PY" -I scripts/compare_dumps.py "$out/base-vs-new.json" "$out/base/$name.json" "$out/new/$name.json" > /dev/null
summary "$out/base-vs-new.json" "base->new"
for engine in base new; do
    others=()
    for copy in "${copies[@]:1}"; do others+=("$out/$engine/$(basename "$copy").json"); done
    "$PY" -I scripts/compare_dumps.py "$out/copies-$engine.json" "$out/$engine/$name.json" "${others[@]}" > /dev/null
    summary "$out/copies-$engine.json" "$engine"
done
