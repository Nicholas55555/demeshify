#!/usr/bin/env bash
# The 0.6.1 kernel-rejection patches against pristine 0.6.0 (engine-060), in the format of the performance session's
# patches (headers a/ b/, the files' own CRLF lines kept): apply from the engine's root with
#     patch -p1 --binary --no-backup-if-mismatch < release-0.6.1/weld.patch     (or weld-limits.patch)
#     bash scripts/make_patches.sh
# writes release-0.6.1/weld.patch (engine-060 -> release-0.6.1/engine-weld) and release-0.6.1/weld-limits.patch
# (engine-060 -> release-0.6.1/engine-limits).
set -u
cd "$(dirname "$0")/.."

one() {             # one OLD_ROOT NEW_ROOT FILE: a unified diff of FILE, or a new file's diff
    local old="$1/$3" new="$2/$3"
    if [ -f "$old" ]; then
        diff -u --label "a/$3" --label "b/$3" "$old" "$new"
    else
        diff -u --label /dev/null --label "b/$3" /dev/null "$new"
    fi
    [ $? -le 1 ] || { echo "diff failed on $3" >&2; exit 2; }
}

make() {            # make NAME FOLDER: the patch NAME from engine-060 to FOLDER, every file that differs
    local name="$1" folder="$2" out="release-0.6.1/$1"
    : > "$out"
    while read -r file; do
        one engine-060 "$folder" "$file" >> "$out"
    done < <(cd "$folder" && find . -type f ! -path '*/__pycache__/*' ! -name '*.pyc' | sed 's|^\./||' | sort |
             while read -r f; do cmp -s "$f" "../../engine-060/$f" 2>/dev/null || echo "$f"; done)
    echo "$out: $(grep -c '^+++ ' "$out") files, $(wc -c < "$out") bytes"
}

make weld.patch release-0.6.1/engine-weld
make weld-limits.patch release-0.6.1/engine-limits
