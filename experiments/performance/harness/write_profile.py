"""Write PROFILE.md from the prose below and the tables the runs produced (runs/*-tables.md and friends), so that no
number in it is typed by hand from a table.

usage: python -I write_profile.py
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
PERF = os.path.dirname(HERE)
RUNS = os.path.join(PERF, 'local', 'runs')


def section(path, start=None, stop=None):
    text = open(os.path.join(RUNS, path), encoding='utf-8').read()
    if start is not None:
        text = text[text.index(start):]
    if stop is not None and stop in text:
        text = text[:text.index(stop)]
    return text.strip()


def table_only(path, first_header):
    """the markdown table that starts with `first_header` (up to the first blank line after it)."""
    text = open(os.path.join(RUNS, path), encoding='utf-8').read()
    i = text.index(first_header)
    j = text.find('\n\n', i)
    return text[i:j if j >= 0 else len(text)].strip()


def top_functions(path, n):
    lines = open(os.path.join(RUNS, path), encoding='utf-8').read().strip().splitlines()
    head = [line for line in lines if line.startswith('|')][:2 + n]
    return '\n'.join(head)


DOC = """# Where the time goes in the three routes, and what to change first

Performance session, 2026-12-09 evening to 2026-12-10 morning. Nothing in `flatface/` or in the other workers'
folders was changed: the engines and the feature-rebuild scripts were copied (`local/engines/`), every change is a
prototype in a copy (`prototypes/`), and each is handed over as a patch (`patches/`). `README.md` says where every
script is.

## In short

- **Feature route** (the 19 STL-surface parts, the rollout's own code frozen at 21:01).
  - With the four prototypes on, the route takes 1,677 s wall time instead of 3,268 s, and 6,379 s of CPU instead of
    12,506 s.
  - The blend fit, block-pool and post-stage prototypes leave every output the same as the rollout. The splice
    prototype changes one part, for the better, and needs the owner's and the user's OK.
- **Biggest single gain:** the blend fit's spine points solved for all blend vertices of a trial radius at once, with
  the same floating-point results.
  - Blend-fit stage: 571 s to 90 s.
  - The same solve in toanalytic.py: 164 s to 25 s.
- **v0.5.16** (27 real parts, one process each): 1,237 s wall, 1,878 s CPU. Mostly one thread is busy (CPU/wall 1.5
  on a 16-thread machine).
  - The STL-surface route is 512 s of it. On each kernel rejection it plans and assembles the whole part again: up to
    32 rounds per part, 178 of the 200 assemblies rejected.
- **Design snap round 5:** 1.34x v0.5.16 on the same 19 parts (1,539 s against 1,148 s), and 1.83x on the
  STL-surface stage.
  - The cause: each tier is drawn twice, one after the other, and both drawings cost the same (Magazine_body: 24
    rounds each).
  - A prototype that draws the tier without the pass in a helper process beside the snapped drawing is byte-identical
    to round 5 on all 19 parts, report facts included.
  - On a quiet machine, left magazine rear's STL-surface stage takes 41.8 s instead of 71.5 s. On a shared machine
    the 19 parts take 821 s instead of 935 s.
  - The gain is on long drawings (Magazine_body 194 -> 137 s); short ones pay the helper's start of 4-6 s.
- **For the release's default path:** counting face kinds without cadquery gives the same output and saves about
  1.8 s per fresh engine process and 106 MB per warm worker (see "For the release's default path").
- **Memory:** OpenBLAS's default thread buffers commit about 1 GB per engine process (v0.5.16 processes 1.4-1.9 GB,
  0.45-1.0 GB with OPENBLAS_NUM_THREADS=1), with no measured change in stage times. That gigabyte sits in every warm
  worker and helper.

## How it was measured

- **The machine:** Ryzen 7 4800H (8 cores, 16 threads), 31 GB, Windows 11. One heavy job at a time (03:28-05:05,
  then 06:38-08:10), with Fusion idle (0.08 CPU s in 5 s) and no other session's runs.
- **Wall time.**
- **CPU time:** every thread of every process a stage starts, also processes that ended before the stage did.
  Windows job objects give it exactly (`harness/jobrun.py`).
- **Peak committed memory:** exact for the largest single process and for all processes at once (job objects), plus
  samples every 50 ms that give each engine stage its own peak.
- **v0.5.16:**
  - `local/engines/v0516-src` is `flatface/` 0.5.17-dev. Its one change from v0.5.16 is a faster pipe accuracy check; it
    writes v0.5.16's STEP to the byte.
  - Each part is rebuilt in one process (`harness/perf_engine.py`, `workers` 1), with rebuild.py's stages and about 70
    engine functions timed. The release overlaps the STL-surface route with the constructed routes in a helper
    process; here they run one after the other.
  - **Check:** all 27 STEP files are byte-identical to the v0.5.16 release record, with the same report facts
    (`local/runs/v0516-0410-vs-release.md`).
- **Design snap:** `local/engines/design-snap-r5` (round 5, as of 2026-12-09 evening), with OPENBLAS_NUM_THREADS=1 and
  FLATFACE_DESIGN_SNAP=1, as its worker ran it.
- **Feature route:**
  - A snapshot of `feature-rebuild/` taken when its 19-part rollout ended (`local/engines/feature-2101`, hashes in
    `SOURCE.sha256`).
  - Run as the worker's chain runs it: batch.py, then hybrid.py. Every process (stages, block workers, fit workers,
    post.py's children) runs under jobrun.py.
  - Twice: all prototypes off, then all on.
  - **Check:** with every prototype off, the copy reproduces the worker's own rollout on all 19 parts. The final STEP,
    features.step, the sharp solid and the feature list are identical (`local/runs/feature-vs-rollout-2101.md`).

## The changes, ranked by what they saved

| # | change | where | measured | same result? | patch |
|---|---|---|---|---|---|
| 1 | spine points of all blend vertices at once (`fastspine.py`), every operation with the same bits as the one-point loop; fit workers take edges on demand, heaviest first | feature route: blend fit, toanalytic | blend fit 571 -> 90 s wall, 2,660 -> 829 s CPU; toanalytic 164 -> 25 s; left magazine rear's fit 172 -> 15 s | yes: 30 surface pairs equal in every field and residual; feature lists identical to the rollout's on all 10 parts that reach the fit; features.step identical on all 11 | `feature-rebuild-blendfit.patch` |
| 2 | block workers that carve block after block (one set-up each, not one per block), heaviest blocks first; second-wave blocks no blend comes near keep their first-wave files | feature route: carving | carving 1,098 -> 769 s wall, 8,095 -> 4,589 s CPU, 2,342 -> 830 processes; Right magazine 179 -> 78 s, left magazine rear 157 -> 88 s | yes: sharp solids identical on all 11 parts that make one; the 8 failing carves fail the same way | `feature-rebuild-blocks.patch` (made for the 04:15 blocks.py, verified on the 21:01 one) |
| 3 | splice.py's cuts and commons built once (the two-shape constructor already builds; setting the fuzzy value and calling Build() again did it twice) | feature route: splice | splice 989 -> 430 s (left magazine front 418 -> 149 s) | **no**, see below | `feature-rebuild-splice.patch` |
| 4 | the tier without the design-snap pass drawn by a helper process beside the snapped drawing | design snap: STL-surface stage | quiet machine: left magazine rear 71.5 -> 41.8 s; shared machine: 935 -> 821 s over the 19 parts (long drawings gain, short ones pay a 4-6 s helper start) | yes: byte-identical STEP and the same report facts on all 19 parts | `design-snap-parallel.patch` |
| 5 | post.py's last three steps at once; checkpart keeps its measurement of v0.5.16's unchanged STEP (cache keyed by the hashes of the file, the STL and the code) | feature route: post, check after the splice | post 398 -> 223 s (with #1's toanalytic); check after the splice 111 -> 63 s | yes: blends.json, faces.json, check.json the same apart from paths, file hashes and times | `feature-rebuild-post.patch` |
| 6 | OPENBLAS_NUM_THREADS=1 (or a few) in the engine's worker and helper processes | v0.5.16 and design snap | about -1 GB committed per process; stage times unchanged | design snap's runs (with it) give v0.5.16's STEP (without it) byte for byte on the three parts where round 5 keeps the drawing without the pass; a 27-part check is to run | none yet (one setting) |
| 7 | fewer blend-fit workers once #1 is in | feature route: blend fit | the 12 worker starts now cost more CPU than the fits: 65-150 s CPU per part for 7-15 s wall | yes (the same fits) | not measured |
| 8 | the STL-surface route plans again only what a round changed | v0.5.16, design snap | the target: 200 rounds over the 19 parts, `_plan` 200 s, `_assemble` 120 s, self-checks 89 s | a large engine change | not prototyped |

**Why #3 changes a result.** OpenCascade's booleans may raise the tolerances of their arguments' edges and vertices
(the default, destructive mode). The original's first, discarded build does that before the real one, and the feature
body and v0.5.16's body are used again for every box. So the original splice is steered by a build it throws away.
- On Right magazine front the original splice made a 1,960-face hybrid and refused it. The cause was
  `disagreement_boxes`, which grew the one miss box from 2.1 x 3.4 x 2.0 mm to 26.9 x 8.1 x 8.8 mm, so that
  v0.5.16's facets there came back. Built once, the box stays small: a
  118-face hybrid within 3.9 um of the STL, with no surface misses and 29 gap edges, accepted. This matches its mirror
  image, left magazine front, at 111 faces.
- left magazine rear took 5 boxes over 3 rounds before and 1 box now; it is refused both ways.
- Every other output is the same. It is a better result, but a changed one: the owner and the user should decide.

**What does not pay:**
- OpenCascade's boolean options. The fuse of the block solids takes 0.0-0.2 s, so glue or OBB there gains nothing.
  The splitter runs one block per process already, so its parallel mode would only oversubscribe the 16 threads.
- Caching the reference measurement within one run. Each part's v0.5.16 STEP is measured once by the post stage and
  once after the splice: the cache saves the second (111 -> 63 s) and, in a later run, both.

## v0.5.16, per part and stage

{v0516_table}

{v0516_note}

**Functions, summed over the 27 parts (by self time):**

{v0516_functions}

`face_kinds` is mostly the cadquery import (about 1.7 s in each fresh process); with the parts' 5,000 faces it adds
under 0.5 s. A version reading the surface types through OpenCascade directly would give the same counts.

**The STL-surface route's rounds** (one drawing per part; each round plans and assembles the whole part):

{v0516_drawings}

## Design snap round 5, per part and stage

{snap_table}

**Why it costs about twice v0.5.16 on the STL-surface stage:**
- Every tier is drawn completely without the pass (the fallback), then planned once more for the pass, then drawn
  with the pass.
- The two drawings cost the same: the same number of rounds, and their plan, assemble and self-check times alike.
- The pass itself (`snap`) is 36 s over the 19 parts.

{snap_drawings}

**The parallel prototype (#4), and why its first run was slower.** Its first run over the 19 parts was not faster, and
it changed 9 parts. Two faults, both in the prototype, not in round 5:
1. Its helper was started with `python -m flatface.rebuild_helper` from the package root. `-m` puts the working
   folder first on the import path, so the helper imported the project's own `flatface/`, which reports no tier log,
   and the prototype took that as "the helper cannot stand in".
   - Design snap's own runs start their helpers from the engine copy's folder and are not affected.
2. Its fallback (drawing the tier here) took the tier's patches from `candidates` after that name had been rebound to
   the reference plan's list, with its pipes and cut pieces. That list made tiers fail with a KeyError deep in
   `_assemble`; round 5 then drew a lower tier, at more cost.

With both fixed (the helper starts in its engine's folder; the fallback takes the tier's own patches), the prototype
gives round 5's results on all 19 parts: STEP byte-identical, report facts the same (`local/runs/snap-r5-vs-par2-1010.md`).
- On a quiet machine, left magazine rear's STL-surface stage takes 41.8 s instead of 71.5 s (`local/runs/debug-par2-016`).
- The 19-part run shared the machine with four other jobs, so its times are not clean. Even so, the stage takes
  821 s instead of 935 s.
- Short drawings pay the helper's start (a fresh process importing the engine, 4-6 s here). Triangles do not predict
  the drawing's length: the arm, at 52,876 triangles, draws in one round.
- So the helper should be a warm one (the app already keeps warm helpers, which take a part in about 0.25 s), or start
  only when a tier needs a second round.

{snap_parallel_timing}

## Feature route, per part and stage (all prototypes off -> on)

{feature_table}

Wall seconds per stage, off -> on; CPU seconds over all of a part's processes; the largest single process. carve =
sharp.py with its block workers, fit = the blend fit, post = post.py with its children, splice and check = hybrid.py's
splice and its check of the hybrid.

**By stage, summed over the 19 parts:**

{feature_sums}

**What the records show beyond the table:**
- Before #2, every block was a fresh process that imported, read the STL and built the inside test again, and in the
  second wave read and finely meshed the whole first-wave solid again: 4.5-9 s per block on top of the carving
  (Hebel 14 s of carving in 113 s of worker time). The second wave also carved again the blocks no blend comes near,
  whose result is by construction the first wave's.
- Before #1, the 12 fit workers took every 12th edge. A few edges cost far more than the rest, so on left magazine
  front the workers took 6 to 126 s and most waited.
- Memory stays modest except one runaway block: block workers 0.2-0.9 GB, but Magazine_body_200mm_2 has a block that
  reaches 8.3 GB and is stopped by the guard (all off and all on alike). With 12 workers at once, that block, not the
  average, sets how many workers fit.
- `blocks2.py` (the worker's newer carving) keeps one process per unit and builds its wall-area booleans twice too
  (`BRepAlgoAPI_Common(f, slab)` then `Build()`); #2 and #3 carry over to it, with its own unit worker.

## The prototypes' checks, in detail

- **#1 blend fit**
  - `prototypes/blendfit-fast/test_fit_exact.py`: the original and new fit on 30 surface pairs of left magazine
    front; every output field and every residual equal; fits 87.1 s -> 3.1 s (`local/runs/fit-exact-015.json`).
  - `verify_blendfit.py`: the new blend fit on the rollout's own inputs for the 10 parts that reach it.
    - The feature list it gives is byte-identical on all 10, also to the rollout's own p-features.json.
    - The blend-fit JSON is byte-identical on 3. On 7, only empty entries of `tangent_neighbours` differ:
      blendfit_par.py keeps worker 0's map, which holds an empty list for each face of the edges worker 0 happened
      to fit.
    - Results: `local/runs/blendfit-verify-2101/summary.md`.
- **#2 block pool:** sharp.step and features.step identical on all 11 parts that make them, in the all-on run
  (`local/runs/feature-compare-2101.md`).
- **#5 post stage:** blends.json and faces.json differ only in the run folder's path and each STEP file's SHA-256 (the
  STEP header carries the time); check.json is the same apart from times.
- **#3 splice:** see above (one part changed).
- **#4 design snap:** all 19 parts byte-identical to round 5, report facts the same (`local/runs/snap-r5-vs-par2-1010.md`).

## Patches for the owners (`patches/`)

Made by `patches/make_owner_patches.py` against the owners' current files; `OWNER_PATCHES.sha256` names the version of
each file a patch was made for. Each applies cleanly to those files (checked 2026-12-10 08:15 with `patch -p1 --dry-run
--binary`).
- The feature-rebuild patches: apply from `release/face-reduction/experiments/`.
- The design-snap patch: apply from `release/face-reduction/experiments/design-snap/`.
- `--binary` keeps the files' CRLF line ends.

| patch | owner | files | state |
|---|---|---|---|
| `feature-rebuild-blendfit.patch` | feature rebuild | blendfit.py, blendfit_par.py, toanalytic.py, new fastspine.py | verified (#1); taken by the feature-rebuild worker for its run C (2026-12-10) |
| `feature-rebuild-blocks.patch` | feature rebuild | blocks.py, new blockpool.py | verified on the 21:01 blocks.py; made for the current one (04:15). Not taken: the route now carves with blocks2.py, whose unit worker repairs, re-carves and joins in a child process, so the block-after-block loop has to be redone there |
| `feature-rebuild-post.patch` | feature rebuild | post.py, checkpart.py | verified (#5); taken for run C |
| `feature-rebuild-splice.patch` | feature rebuild | splice.py | changes one result (#3); the feature-rebuild worker took it for run C (a better result; its mirror part agrees) |
| `design-snap-parallel.patch` | design snap | engine/flatface/rebuild_patches.py, rebuild.py, rebuild_helper.py, new design_parallel.py | verified on all 19 parts on the copy measured here (2026-12-09 evening); made for the current engine, which changed since |

Every change keeps the original behind a switch:
- FEATURE_FAST_FIT=0 and FEATURE_FIT_CLAIMS=0 for the blend fit;
- FEATURE_BLOCK_POOL=0 and FEATURE_BLOCK_REUSE=0 for the block pool;
- FEATURE_POST_PARALLEL=0 and FEATURE_CHECK_CACHE=off for the post stage;
- FEATURE_SPLICE_ONCE=0 for the splice;
- FLATFACE_DESIGN_PARALLEL=0 for design snap.

## For the release's default path

Asked on 2026-12-10: can a change from the v0.5.16 profile go into the release's default path, with byte-identical
output and a clear gain?

**Yes, one: counting face kinds without cadquery** (`prototypes/face-kinds/`, `patches/flatface-face-kinds.patch`).
- **What it saves.** The final check counts the faces of each kind of surface for report.json (`face_kinds`) with
  cadquery. That is the only use of cadquery in a conversion. Importing it, in a process that has already imported
  the engine, costs:
  - 1.86 s of wall time and 1.36 s of CPU (median of 5 fresh processes);
  - 106 MB of working set and 59 MB of committed memory;
  - 333 DLLs (VTK, casadi, nlopt). They take longer when they are not in the file cache: on left magazine rear the
    profile shows 10.5 s for 1.8 s of CPU.
- **The change.** The new function makes the OpenCascade calls cadquery 2.8 makes: it lists the faces of
  `TopExp.MapShapes` in map order and names each one from `BRepAdaptor_Surface.GetType()`, with cadquery's names in
  lower case. A null shape still raises ValueError.
- **Same result:**
  - On 719 STEP files from the profile runs (v0.5.16's 27 parts, design snap's 19, the feature route's 629 outputs)
    it gives the same kinds, counts and order as cadquery (`check_face_kinds.py same`).
  - Importing cadquery changes only one thing in the process: a warning filter for casadi's own messages. STEP
    settings, OpenCascade's threads, the floating-point control word, NumPy's and Python's settings and the
    environment are the same before and after (`check_face_kinds.py import`). So the STEP write and reopen that
    follow the count see the same process with or without the import.
  - report.json's software list reads each package's metadata, which the packaged app bundles (vtk included), so it
    does not depend on the import either.
  - The engine with the change, on the 16 quickest of the 27 parts (all four routes): {face_kinds_identity}
    (`compare_runs.py engine` and `compare_runs.py reports`).
  - The project's `tests/test_rebuild.py` passes on the live tree with the patch applied: 54 tests, many of them on
    face kinds (`local/runs/face-kinds/test_rebuild.log`, 2026-12-10).
- **Gain**, on the same 16 parts (the rebuild only, the engine's own imports left out):

{face_kinds_gain}

  - In a fresh process, `face_kinds` goes from about 1.8 s to a few milliseconds. For a small part that is most of
    the final check.
  - In the app, a warm worker pays the import on its first part and again after each replacement, and a command-line
    run pays it on every part. Without the import a warm worker also holds 106 MB less between parts. That memory
    counts towards the allowance that decides when a warm worker is replaced.
- **Applies to** `flatface/rebuild_kernel.py`, and unchanged to the noise-fix and 3MF engines (dry run, 2026-12-10).
  Not yet run with the change: the 11 long parts (about 18 minutes of machine time).

**Not without a check: OpenBLAS with one thread.**
- An engine process commits 1,139 MB with OpenBLAS's default threads and 174 MB with OPENBLAS_NUM_THREADS=1, measured
  after importing the engine (`openblas_memory.py`). The working set is the same (262 against 259 MB): the buffers
  are reserved but not touched.
- So it does not change the app's per-part memory limits, which count the working set. It lowers the commit charge,
  which matters only near the system's commit limit (many parts at once, a small page file).
- No time gain was measured, and the 27 parts have not been checked byte for byte with it. Only 3 parts matched,
  through design snap's runs.

**Looked at and left out:**
- `shape_metrics` measures a shape when it is made and again in the final check (184 calls, 66 s). Reusing the first
  result is not safe: OpenCascade's bounding box uses a face's triangulation when the face has one, and the
  comparison meshes the shape between the two calls.
- The 51 STEP writes for 27 parts are of different shapes: the check, sections-only and the constructed attempt.
  Nothing is written twice.
- The real costs are the STL-surface route's rounds (178 of 200 assemblies rejected), `_fit_stack` (44,925 calls,
  100 s) and `merge_faces` (124 s). Cutting them changes the algorithm, so they are not changes for this release.

## Still to do

1. When the parallel design-snap change is taken up:
   - a warm helper, or a helper started only when a tier needs a second round;
   - the identity check on the design-snap worker's current engine;
   - clean times at that point (not needed for this report: decided 2026-12-10).
2. The block pool for `blocks2.py`'s units (its worker repairs, re-carves and joins in a child process, so the pool
   must call that worker's own steps).
3. Face kinds without cadquery: run the 11 long parts with the change (about 18 minutes), then hand the patch over
   when the release's merges reach `flatface/`.
4. OPENBLAS_NUM_THREADS=1 in the engine's processes, if commit charge matters: check the 27 parts byte for byte, then
   set it in the worker and helper environments. It saves about 965 MB of commit per process, not working set.
5. The blend fit's worker count after #1 (1-4 workers will likely give the same wall time at a fraction of the CPU).
6. In the engine, plan again only what a round changed: the largest remaining v0.5.16 cost, and the one design snap
   doubles.
7. The feature route reads v0.5.16's STEP, so the STL-surface route must run before it. If it took its surfaces from
   recognition and the snap pass instead, the two could run side by side, and the STL-surface build could be skipped
   wherever the feature route is accepted.
"""


def face_kinds_identity():
    """One sentence from the two comparisons of the face-kinds run with v0.5.16."""
    rows = lambda name: [line for line in open(os.path.join(RUNS, name), encoding='utf-8').read().splitlines()
                         if re.match(r'\| \d{3} \|', line)]
    engine, reports = rows('v0516-vs-facekinds-1012.md'), rows('v0516-vs-facekinds-1012-reports.md')
    step = sum('| identical |' in line for line in engine)
    facts = sum(line.rstrip().endswith('| same | same |') for line in engine)
    whole = sum(line.rstrip().endswith('| same |') for line in reports)
    return ('result.step byte-identical to v0.5.16 on %d of %d parts, the result facts the same on %d, and the whole '
            'report the same, in order, on %d of %d' % (step, len(engine), facts, whole, len(reports)))


def main():
    v0516 = open(os.path.join(RUNS, 'v0516-0410-tables.md'), encoding='utf-8').read()
    v0516_table = table_only('v0516-0410-tables.md', '| part | route | faces | wall s')
    v0516_note = 'Cells: wall / CPU seconds (the largest committed memory of the process during the stage, GB). CPU ' \
                 'counts every thread of the process. Peak commit includes about 1 GB of OpenBLAS thread buffers ' \
                 '(OPENBLAS_NUM_THREADS not set, as in the release).'
    v0516_drawings = table_only('v0516-0410-tables.md', '| part | drawings |')
    snap_table = table_only('snap-r5-0410-tables.md', '| part | route | faces | wall s')
    snap_drawings = table_only('snap-r5-0410-tables.md', '| part | drawings |')
    text = DOC.format(
        v0516_table=v0516_table, v0516_note=v0516_note,
        v0516_functions=top_functions('v0516-0410-functions.md', 16), v0516_drawings=v0516_drawings,
        snap_table=snap_table, snap_drawings=snap_drawings,
        snap_parallel_timing=open(os.path.join(RUNS, 'snap-par2-timing.md'), encoding='utf-8').read().strip(),
        feature_table=open(os.path.join(RUNS, 'feature-combined-2101.md'), encoding='utf-8').read().strip(),
        feature_sums=open(os.path.join(RUNS, 'feature-stage-sums-2101.md'), encoding='utf-8').read().strip(),
        face_kinds_gain=open(os.path.join(RUNS, 'facekinds-1012-gain.md'), encoding='utf-8').read().strip(),
        face_kinds_identity=face_kinds_identity())
    open(os.path.join(PERF, 'PROFILE.md'), 'w', encoding='utf-8', newline='\n').write(text)
    print('PROFILE.md written, %d lines' % text.count('\n'))


if __name__ == '__main__':
    main()
