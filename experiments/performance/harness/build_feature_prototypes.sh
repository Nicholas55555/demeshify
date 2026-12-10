#!/bin/bash
# Snapshot the feature-rebuild scripts as they are now, then build the prototypes from it, each on top of the last:
#   <tag>/snapshot        the scripts as the worker has them (+ the jobrun wrapper, used only with PERF_JOBRUN)
#   <tag>/blendfit        + vectorised spine solve, edges on demand          (blendfit.patch)
#   <tag>/blocks          + block workers that carve many blocks             (blocks.patch)
#   <tag>/all             + post stage: three last steps at once, reference measured once (post.patch)
# Every change has an environment switch that gives the original back: FEATURE_FAST_FIT=0, FEATURE_BLOCK_POOL=0,
# FEATURE_POST_PARALLEL=0, FEATURE_CHECK_CACHE=off.
# usage: bash build_feature_prototypes.sh <tag>      (run from anywhere)
set -e
PKG="${PERF_PACKAGE_ROOT:-$(cd "$(dirname "$0")/../../../../.." && pwd)}"
X="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PERF_PYTHON:-$PKG/.build-venv/Scripts/python.exe}"
T="$X/local/engines/feature-$1"
"$PY" -I -B "$X/harness/snapshot_feature.py" "$PKG/release/face-reduction/experiments/feature-rebuild" "$T/snapshot"
"$PY" -I -B "$X/prototypes/blendfit-fast/make_prototype.py" "$T/snapshot" "$T/blendfit"
"$PY" -I -B "$X/prototypes/blocks-pool/make_prototype.py" "$T/blendfit" "$T/blocks"
"$PY" -I -B "$X/prototypes/post-fast/make_prototype.py" "$T/blocks" "$T/post"
"$PY" -I -B "$X/prototypes/splice-once/make_prototype.py" "$T/post" "$T/all"
cp "$T/blendfit/blendfit.patch" "$T/blocks/blocks.patch" "$T/post/post.patch" "$T/all/splice.patch" "$T/"
echo "built in $T"
