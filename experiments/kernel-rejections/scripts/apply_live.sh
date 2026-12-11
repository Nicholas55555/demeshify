#!/usr/bin/env bash
# Put one of the 0.6.1 kernel-rejection patches into the live tree, with a backup and an undo note:
#     bash scripts/apply_live.sh weld-limits        (or weld)
# 1. checks the live files it changes are the ones the patch was proven on (release-0.6.1/engine-061i, = v061-i, the
#    live tree since the speedups went in at 02:42 on 2026-12-11) and that the files it adds do not exist yet;
# 2. copies the files it changes to backup-live-<date>/ with their SHA-256, and writes UNDO.md there;
# 3. applies the patch (patch -p1 --binary --no-backup-if-mismatch: no .orig file left behind) after a dry run;
# 4. checks the changed and added live files are byte for byte release-0.6.1/engine-061i-<weld|limits>'s.
# Stops at the first step that fails; nothing in the live tree changes before step 3.
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
ROOT="${LIVE_ROOT:-$(cd ../.. && pwd)}"    # LIVE_ROOT: a copy to try the script on
VARIANT="${1:?weld or weld-limits}"
case "$VARIANT" in
    weld) RESULT="$HERE/release-0.6.1/engine-061i-weld"
          CHANGED=(flatface/rebuild_recognise.py)
          ADDED=(flatface/weld.py tests/test_weld.py) ;;
    weld-limits) RESULT="$HERE/release-0.6.1/engine-061i-limits"
          CHANGED=(flatface/rebuild_patches.py flatface/rebuild_recognise.py)
          ADDED=(flatface/weld.py tests/test_weld.py tests/test_gap_limits.py) ;;
    *) echo "weld or weld-limits"; exit 2 ;;
esac
PATCH="$HERE/release-0.6.1/$VARIANT.patch"
PROVEN="$HERE/release-0.6.1/engine-061i"
BACKUP="$HERE/backup-live-$(date +%Y-%m-%d-%H%M%S)"
BACKUP_REL="release/kernel-rejections/$(basename "$BACKUP")"

[ -f "$PATCH" ] || { echo "no $PATCH"; exit 2; }
[ -d "$RESULT" ] || { echo "no $RESULT (apply the patch to a copy of engine-061i first)"; exit 2; }
for f in "${CHANGED[@]}"; do
    cmp -s "$ROOT/$f" "$PROVEN/$f" || { echo "live $f is not the file the patch was proven on: stopped"; exit 3; }
done
for f in "${ADDED[@]}"; do
    [ -e "$ROOT/$f" ] && { echo "live $f exists already: stopped"; exit 3; }
done

[ -e "$BACKUP" ] && { echo "$BACKUP exists already: stopped"; exit 4; }
mkdir -p "$BACKUP/flatface" || exit 4
for f in "${CHANGED[@]}"; do cp "$ROOT/$f" "$BACKUP/$f" || exit 4; done
(cd "$BACKUP" && sha256sum "${CHANGED[@]}" > SHA256SUMS) || exit 4
{
    echo "# Undo: the 0.6.1 kernel-rejection patch ($VARIANT) in the live tree"
    echo
    echo "Applied $(date '+%Y-%m-%d %H:%M') by the corner-solver session: \`release/kernel-rejections/release-0.6.1/$VARIANT.patch\`,"
    echo "on top of the performance session's 0.6.1 speedups (the live tree was \`v061-i\` then)."
    echo
    echo "Changed: ${CHANGED[*]}. Added: ${ADDED[*]}."
    echo "This folder holds the changed files as they were before, with their SHA-256 in \`SHA256SUMS\`."
    echo
    echo "To undo, from the project root (FlatFaceFusion_Codex_Handoff):"
    echo
    for f in "${CHANGED[@]}"; do echo "    cp $BACKUP_REL/$f $f"; done
    for f in "${ADDED[@]}"; do echo "    rm $f"; done
    echo "    sha256sum -c $BACKUP_REL/SHA256SUMS     # run from the project root: the restored files must match"
    echo
    echo "or reverse the patch: \`patch -p1 -R --binary --no-backup-if-mismatch < release/kernel-rejections/release-0.6.1/$VARIANT.patch\`."
} > "$BACKUP/UNDO.md"

(cd "$ROOT" && patch -p1 --dry-run --binary --no-backup-if-mismatch < "$PATCH") > "$BACKUP/dry-run.txt" 2>&1 || {
    echo "dry run failed (see $BACKUP/dry-run.txt): live tree unchanged"; exit 5; }
(cd "$ROOT" && patch -p1 --binary --no-backup-if-mismatch < "$PATCH") > "$BACKUP/apply.txt" 2>&1 || {
    echo "patch failed (see $BACKUP/apply.txt): restore from $BACKUP (UNDO.md)"; exit 6; }
bad=0
for f in "${CHANGED[@]}" "${ADDED[@]}"; do
    cmp -s "$ROOT/$f" "$RESULT/$f" || { echo "live $f differs from $RESULT/$f"; bad=1; }
done
left=$(cd "$ROOT" && find flatface tests -name '*.orig' -o -name '*.rej')
[ -z "$left" ] || { echo "patch left: $left"; bad=1; }
[ $bad = 0 ] || { echo "the live tree is not the proven result: restore from $BACKUP (UNDO.md)"; exit 7; }
(cd "$ROOT" && sha256sum "${CHANGED[@]}" "${ADDED[@]}") > "$BACKUP/SHA256SUMS-after"
echo "applied $VARIANT to the live tree; backup and UNDO.md in $BACKUP"
