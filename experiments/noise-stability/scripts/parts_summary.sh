#!/usr/bin/env bash
# part_check.sh over a list of STL paths (one per line), one line of verdict per part:
#     bash scripts/parts_summary.sh LIST [OUT.txt]
# For each part: base->new SAME/DIFF, and per engine how many of its copies (v1-v3, j1, and a 3MF beside the STL when
# there is one) differ from its STL. Full lines go to out/parts/<stem>.check.txt.
set -u
cd "$(dirname "$0")/.."
list="$1"
out="${2:-/dev/stdout}"
while IFS= read -r part; do
    part="${part%$'\r'}"
    [ -z "$part" ] && continue
    stem="$(basename "$part" .stl)"
    extra=()
    [ -f "${part%.stl}.3mf" ] && extra=("${part%.stl}.3mf")
    mkdir -p out/parts
    check="out/parts/$stem.check.txt"
    bash scripts/part_check.sh "$part" "${extra[@]}" > "$check" 2>&1
    verdict="$(grep '^base->new' "$check" | grep -o -E ' (SAME|DIFF) ' | head -1 | tr -d ' ')"
    line="$(printf '%-40s base->new %-4s' "$stem" "$verdict")"
    for engine in base new; do
        total=$(grep -c "^$engine " "$check")
        differ=$(grep "^$engine " "$check" | grep -c ' DIFF ')
        realistic=$(grep "^$engine " "$check" | grep -v -e '-j1\.stl' | grep -c ' DIFF ')
        line="$line | $engine: $differ of $total copies differ ($realistic without j1)"
    done
    echo "$line" >> "$out"
done < "$list"
