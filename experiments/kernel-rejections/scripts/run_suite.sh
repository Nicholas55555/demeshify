#!/usr/bin/env bash
# The full test suite on an engine tree, once 6 GB of commit memory are free, with no FLATFACE_ switches set:
#     bash scripts/run_suite.sh NAME [ENGINE_FOLDER]       ENGINE_FOLDER relative to this folder; default: the live tree
# Writes out/suite-NAME.txt (the unittest output, then "exit N" and the times).
set -u
cd "$(dirname "$0")/.."
HERE="$(pwd)"
ROOT="$(cd ../.. && pwd)"
PY="$ROOT/.build-venv/Scripts/python.exe"
source "$HERE/scripts/memory_wait.sh"
NAME="$1"
TREE="$ROOT"
[ $# -ge 2 ] && TREE="$(cd "$2" && pwd)"
for v in $(env | grep -o '^FLATFACE_[A-Z_]*'); do unset "$v"; done
OUT="$HERE/out/suite-$NAME.txt"
wait_for_memory
start=$(date +%H:%M:%S)
(cd "$TREE" && "$PY" -B -m unittest discover -s tests) > "$OUT" 2>&1
status=$?
echo "exit $status, $start-$(date +%H:%M:%S), tree $TREE" >> "$OUT"
echo "suite $NAME: exit $status $(date +%H:%M:%S)"
