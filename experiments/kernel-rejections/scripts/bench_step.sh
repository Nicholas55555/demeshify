# Sourced by run_variant.sh and run_agreement.sh (after memory_wait.sh, with HERE and PY set): one Benchmark-Rebuild
# step that a kill costs only the file in progress.
#     bench_step ENGINE_DIR OUT FILES...      (ENGINE_DIR relative to $HERE, or absolute; switches already exported)
# Each file runs alone (Benchmark-Rebuild FILE --output OUT.one-NNN --jobs 1) once NEED_GB are free. Its run folder
# moves to OUT/NNN-name only when it has finished, NNN being the file's place in FILES, as a batch run names it. A
# restarted step keeps every OUT/NNN-* folder whose file is the same (listed in OUT.state/done) and runs the rest.
# OUT/summary.csv, written last (the rows in order, "folder" as a batch run gives it), marks the step done; OUT then
# holds what a batch run of FILES would. Every part runs in its own rebuild process in a batch run too, so the
# results are the same; the reports hold only relative paths. The per-file runs log to OUT.log, one after another.
bench_step() {
    local engine="$1" out="$2"
    shift 2
    case "$engine" in /*|?:*) ;; *) engine="$HERE/$engine" ;; esac
    if [ -f "$out/summary.csv" ]; then echo "$out: done already"; return 0; fi
    local state="$out.state" tab=$'\t'
    mkdir -p "$out" "$state/rows" || return 1
    touch "$state/done"
    local index=0 kept=0 ran=0 failed=0 source tag one made name
    echo "$(basename "$(dirname "$out")")/$(basename "$out"): $# files $(date +%H:%M:%S)"
    for source in "$@"; do
        index=$((index + 1))
        tag=$(printf %03d "$index")
        if grep -qxF "$tag$tab$source" "$state/done" && ls -d "$out/$tag-"* > /dev/null 2>&1; then
            kept=$((kept + 1))
            continue
        fi
        for made in "$out/$tag-"*; do [ -e "$made" ] && rm -rf "${made:?}"; done
        one="$out.one-$tag"
        rm -rf "${one:?}"
        wait_for_memory
        "$PY" -I "$engine/scripts/Benchmark-Rebuild.py" "$source" --output "$one" --jobs 1 >> "$out.log" 2>&1
        made=$(ls -d "$one/001-"* 2>/dev/null | head -n 1)
        if [ -n "$made" ] && [ -f "$one/summary.csv" ]; then
            name=$(basename "$made")
            mv "$made" "$out/$tag-${name#001-}" && cp "$one/summary.csv" "$state/rows/$tag.csv" &&
                printf '%s\t%s\n' "$tag" "$source" >> "$state/done" && ran=$((ran + 1))
        else
            failed=$((failed + 1))
            echo "  $tag: no run folder for $source" | tee -a "$out.log"
        fi
        rm -rf "${one:?}"
    done
    if [ "$failed" -gt 0 ]; then
        echo "  $failed of $# files left no run; summary.csv not written (run again to retry them)"
        return 1
    fi
    "$PY" -I -B - "$out" "$state/rows" <<'PYTHON' || return 1
import csv, pathlib, sys
out, rows_dir = map(pathlib.Path, sys.argv[1:3])
rows, columns = [], None
for part in sorted(rows_dir.glob('*.csv')):
    with part.open(newline='', encoding='utf-8') as stream:
        reader = csv.DictReader(stream)
        columns = columns or reader.fieldnames
        for row in reader:
            if row.get('folder'):
                row['folder'] = part.stem + '-' + row['folder'].split('-', 1)[1]
            rows.append(row)
with (out / 'summary.csv').open('w', newline='', encoding='utf-8') as stream:
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
PYTHON
    echo "  $ran run, $kept kept from before $(date +%H:%M:%S)"
}
