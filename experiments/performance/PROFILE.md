# Where the time goes in the three routes, and what to change first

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

| part | route | faces | wall s | CPU s | CPU/wall | peak commit GB | recognise | baseline | sections | compare | repair | whole carve | STL surface | splice | write+check |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 001 i6-30x30l | sections | 155 | 5.1 | 10.6 | 2.09 | 1.49 | 0.4 / 0.4 (1.2) | 0.2 / 0.2 (1.2) | 0.1 / 0.3 (1.2) | 0.6 / 3.2 (1.2) |  |  |  |  | 3.6 / 6.4 (1.4) |
| 002 i6-30x30n | sections | 75 | 3.5 | 5.6 | 1.63 | 1.45 | 0.2 / 0.2 (1.1) | 0.1 / 0.1 (1.1) | 0.1 / 0.0 (1.1) | 0.3 / 1.5 (1.2) |  |  |  |  | 2.7 / 3.8 (1.4) |
| 003 HP OfficeJet 9020 Tray E | sections | 37 | 2.6 | 3.2 | 1.21 | 1.40 | 0.0 / 0.0 (1.1) | 0.0 / 0.0 | 0.2 / 0.6 (1.2) | 0.1 / 0.3 (1.2) |  |  |  |  | 2.2 / 2.0 (1.4) |
| 004 Hebel | on the STL surface | 220 | 6.2 | 9.6 | 1.55 | 1.40 | 0.5 / 0.5 (1.1) | 0.1 / 0.1 (1.1) | 0.1 / 0.2 (1.2) | 0.3 / 1.1 (1.2) | 1.3 / 2.7 (1.2) | 0.0 / 0.0 | 0.9 / 1.5 (1.2) | 0.1 / 0.3 (1.2) | 2.6 / 2.9 (1.4) |
| 005 Hebelhalter | on the STL surface | 717 | 8.7 | 15.1 | 1.74 | 1.46 | 0.5 / 0.5 (1.2) | 0.2 / 0.2 (1.2) | 0.3 / 0.8 (1.2) | 0.8 / 3.2 (1.3) | 0.1 / 0.0 (1.2) | 0.0 / 0.0 | 2.3 / 3.2 (1.2) | 0.3 / 0.8 (1.2) | 3.7 / 5.6 (1.4) |
| 006 Magazine_body | on the STL surface | 5090 | 211.3 | 394.8 | 1.87 | 1.93 | 9.5 / 9.4 (1.2) | 1.5 / 1.5 (1.2) | 50.4 / 145.1 (1.9) | 7.0 / 25.4 (1.7) | 0.4 / 0.4 (1.4) | 0.0 / 0.0 | 99.3 / 136.2 (1.6) | 6.8 / 8.6 (1.6) | 24.1 / 50.2 (1.7) |
| 007 Magazine_body_200mm_1 | on the STL surface | 5101 | 318.9 | 463.7 | 1.45 | 1.84 | 9.6 / 9.5 (1.2) | 1.2 / 1.2 (1.2) | 130.4 / 184.4 (1.8) | 1.8 / 6.8 (1.5) |  | 0.0 / 0.0 | 138.1 / 192.3 (1.4) |  | 26.3 / 54.6 (1.6) |
| 008 Magazine_body_200mm_2 | on the STL surface | 292 | 23.8 | 43.6 | 1.83 | 1.51 | 1.3 / 1.3 (1.2) | 0.3 / 0.3 (1.2) | 4.4 / 12.8 (1.3) | 1.6 / 6.0 (1.3) | 7.5 / 11.3 (1.3) | 0.0 / 0.0 | 1.5 / 1.9 (1.3) | 0.8 / 1.6 (1.3) | 3.7 / 5.5 (1.5) |
| 009 Magazine_lock | sections | 24 | 2.8 | 3.2 | 1.17 | 1.39 | 0.1 / 0.1 (1.1) | 0.1 / 0.1 (1.1) | 0.0 / 0.1 (1.1) | 0.1 / 0.3 (1.2) |  |  |  |  | 2.3 / 2.6 (1.4) |
| 010 pikatinirail | on the STL surface | 60 | 10.8 | 16.3 | 1.51 | 1.43 | 0.2 / 0.2 (1.1) | 0.0 / 0.0 | 0.2 / 0.4 (1.2) | 0.4 / 2.0 (1.2) | 1.9 / 3.2 (1.2) | 5.2 / 7.6 (1.2) | 0.2 / 0.4 (1.2) | 0.1 / 0.1 (1.2) | 2.4 / 2.4 (1.4) |
| 011 pikatinirail_lang | on the STL surface | 92 | 13.5 | 23.2 | 1.71 | 1.44 | 0.2 / 0.2 (1.1) | 0.1 / 0.1 (1.1) | 0.0 / 0.1 | 0.4 / 1.7 (1.2) | 2.2 / 5.2 (1.2) | 7.3 / 12.2 (1.2) | 0.4 / 0.6 (1.2) | 0.2 / 0.3 (1.2) | 2.4 / 2.5 (1.4) |
| 012 arm | on the STL surface | 95 | 70.1 | 106.3 | 1.52 | 1.70 | 28.2 / 28.0 (1.2) | 0.2 / 0.2 (1.2) | 1.0 / 1.9 (1.3) | 7.0 / 20.2 (1.5) | 0.7 / 0.7 (1.3) | 0.0 / 0.0 | 15.4 / 15.9 (1.3) | 2.4 / 14.8 (1.4) | 10.5 / 19.2 (1.7) |
| 013 Buckle | sections + local c | 75 | 5.8 | 7.7 | 1.34 | 1.42 | 1.2 / 1.2 (1.2) | 0.4 / 0.4 (1.2) | 0.3 / 0.6 (1.2) | 0.4 / 1.3 (1.2) | 0.5 / 0.9 (1.2) |  |  |  | 2.7 / 3.2 (1.4) |
| 014 Compressed slider | on the STL surface | 26 | 12.0 | 14.7 | 1.22 | 1.43 | 3.4 / 3.3 (1.2) | 1.1 / 1.0 (1.2) | 0.5 / 0.9 (1.2) | 0.6 / 1.6 (1.2) | 0.7 / 1.4 (1.2) | 0.0 / 0.0 | 2.3 / 2.3 (1.2) | 0.2 / 0.6 (1.2) | 2.8 / 2.9 (1.4) |
| 015 left magazine front | on the STL surface | 1926 | 22.1 | 34.8 | 1.57 | 1.54 | 2.0 / 2.0 (1.2) | 0.4 / 0.4 (1.2) | 1.0 / 1.7 (1.2) | 0.7 / 2.6 (1.3) |  | 0.0 / 0.0 | 8.2 / 12.0 (1.3) |  | 8.9 / 15.0 (1.5) |
| 016 left magazine rear | on the STL surface | 501 | 78.2 | 90.0 | 1.15 | 1.55 | 3.5 / 3.5 (1.2) | 0.8 / 0.8 (1.2) | 1.6 / 2.9 (1.2) | 1.9 / 6.4 (1.4) | 14.3 / 18.9 (1.3) | 0.0 / 0.0 | 38.1 / 40.9 (1.3) | 0.7 / 2.0 (1.3) | 15.1 / 12.5 (1.5) |
| 017 Left magazine | on the STL surface | 1538 | 68.4 | 88.7 | 1.30 | 1.55 | 4.6 / 4.6 (1.2) | 0.9 / 0.9 (1.2) | 2.5 / 4.9 (1.3) | 1.1 / 3.9 (1.3) |  | 0.0 / 0.0 (1.2) | 48.1 / 53.5 (1.3) |  | 9.8 / 19.2 (1.5) |
| 018 Load mechanism | sections + local c | 82 | 3.8 | 5.2 | 1.38 | 1.41 | 0.5 / 0.5 (1.2) | 0.1 / 0.1 (1.2) | 0.1 / 0.1 (1.2) | 0.2 / 1.0 (1.2) | 0.1 / 0.2 (1.2) |  |  |  | 2.4 / 3.1 (1.4) |
| 019 Picatinny Rail  v1 | on the STL surface | 178 | 15.6 | 25.4 | 1.64 | 1.45 | 0.8 / 0.8 (1.2) | 0.3 / 0.2 (1.2) | 0.8 / 1.8 (1.2) | 0.7 / 2.8 (1.2) | 7.9 / 12.6 (1.2) | 0.0 / 0.0 | 0.9 / 1.1 (1.2) | 0.3 / 0.8 (1.2) | 3.5 / 4.7 (1.4) |
| 020 Picatinny Rail front | whole-part carving | 66 | 20.4 | 33.2 | 1.62 | 1.44 | 0.3 / 0.3 (1.2) | 0.1 / 0.1 (1.2) | 0.3 / 0.3 (1.2) | 0.4 / 1.6 (1.2) | 6.4 / 12.4 (1.2) | 10.3 / 15.7 (1.3) |  |  | 2.4 / 2.4 (1.4) |
| 021 Picatinny Rail rear | whole-part carving | 120 | 45.1 | 72.4 | 1.61 | 1.36 | 0.5 / 0.5 (1.2) | 0.2 / 0.2 (1.2) | 0.5 / 1.1 (1.2) | 0.6 / 2.1 (1.3) | 14.8 / 26.2 (1.3) | 25.3 / 38.9 (1.3) |  |  | 2.8 / 3.2 (1.3) |
| 022 Right magazine front  | on the STL surface | 1993 | 33.2 | 53.7 | 1.62 | 1.53 | 1.9 / 1.9 (1.2) | 0.5 / 0.5 (1.2) | 0.7 / 1.5 (1.2) | 1.0 / 3.7 (1.3) | 9.0 / 14.2 (1.2) | 0.0 / 0.0 | 9.5 / 13.5 (1.3) | 1.2 / 2.3 (1.3) | 8.2 / 14.3 (1.5) |
| 023 Right magazine rear | on the STL surface | 696 | 81.0 | 106.5 | 1.31 | 1.54 | 3.8 / 3.7 (1.2) | 0.8 / 0.8 (1.2) | 1.5 / 2.6 (1.2) | 1.7 / 5.9 (1.4) | 21.4 / 27.5 (1.3) | 0.0 / 0.0 | 41.5 / 46.7 (1.3) | 0.8 / 2.2 (1.3) | 7.2 / 14.3 (1.5) |
| 024 Right magazine | on the STL surface | 1681 | 75.9 | 99.4 | 1.31 | 1.54 | 4.8 / 4.7 (1.2) | 0.9 / 0.9 (1.2) | 2.5 / 4.7 (1.3) | 1.0 / 3.4 (1.3) |  | 0.0 / 0.0 | 56.2 / 62.9 (1.3) |  | 9.1 / 20.9 (1.5) |
| 025 slide block | on the STL surface | 3013 | 45.3 | 78.4 | 1.73 | 1.56 | 5.5 / 5.4 (1.2) | 0.6 / 0.6 (1.2) | 0.1 / 0.2 (1.2) | 1.0 / 4.0 (1.3) | 4.1 / 5.6 (1.2) | 0.0 / 0.0 | 18.0 / 29.4 (1.4) | 1.9 / 4.3 (1.3) | 12.5 / 26.8 (1.6) |
| 026 trigger | on the STL surface | 2618 | 41.2 | 59.4 | 1.44 | 1.52 | 2.7 / 2.7 (1.2) | 0.2 / 0.2 (1.2) | 0.1 / 0.1 (1.2) | 1.3 / 5.1 (1.3) | 0.1 / 0.2 (1.2) | 0.0 / 0.0 | 24.9 / 29.5 (1.3) | 0.9 / 1.4 (1.3) | 8.8 / 17.2 (1.5) |
| 027 washer | on the STL surface | 147 | 11.8 | 13.0 | 1.10 | 1.42 | 1.3 / 1.3 (1.2) | 0.5 / 0.5 (1.2) | 0.1 / 0.1 (1.2) | 0.3 / 0.7 (1.2) | 0.3 / 0.4 (1.2) | 0.0 / 0.0 | 6.6 / 6.6 (1.2) | 0.1 / 0.3 (1.2) | 2.5 / 2.8 (1.4) |
| **sum** | | | 1237.1 | 1877.5 | 1.52 | | 87.5 / 86.6 | 11.7 / 11.6 | 199.6 / 370.4 | 33.1 / 117.8 | 93.8 / 144.0 | 48.1 / 74.4 | 512.4 / 650.2 | 16.8 / 40.4 | 185.4 / 320.2 |

Cells: wall / CPU seconds (the largest committed memory of the process during the stage, GB). CPU counts every thread of the process. Peak commit includes about 1 GB of OpenBLAS thread buffers (OPENBLAS_NUM_THREADS not set, as in the release).

**Functions, summed over the 27 parts (by self time):**

| function | calls | inclusive wall s | inclusive CPU s | self wall s | raised |
|---|---|---|---|---|---|
| rebuild_kernel.merge_faces | 77 | 123.5 | 141.0 | 123.5 | 0 |
| rebuild_patches._assemble | 200 | 120.3 | 119.1 | 114.2 | 178 |
| rebuild_patches._fit_stack | 44925 | 100.5 | 99.6 | 99.3 | 684 |
| rebuild_kernel.self_check | 49 | 89.1 | 281.5 | 89.1 | 0 |
| rebuild_kernel.fuse_and_unify | 58 | 195.4 | 399.4 | 77.1 | 0 |
| rebuild_kernel.triangulate | 12086 | 70.3 | 209.9 | 70.3 | 0 |
| volume_exact.shape_metrics | 184 | 66.1 | 116.5 | 66.1 | 9 |
| rebuild_blends.name_blends | 35 | 72.4 | 71.9 | 61.6 | 0 |
| rebuild_kernel.face_kinds | 54 | 58.9 | 39.2 | 58.9 | 0 |
| rebuild_patches._plan | 200 | 200.3 | 198.3 | 53.6 | 0 |
| rebuild_kernel.winding_number | 11962 | 53.0 | 52.9 | 53.0 | 0 |
| rebuild_patches._outline | 53700 | 41.6 | 40.8 | 41.6 | 348 |
| converter._face_normals_and_groups | 61 | 29.4 | 29.2 | 29.4 | 0 |
| rebuild_recognise.find_cylinders | 27 | 27.3 | 27.1 | 27.3 | 0 |
| rebuild_recognise.recognise | 27 | 87.5 | 86.6 | 26.5 | 0 |
| rebuild_repair.carve_box | 137 | 85.3 | 120.9 | 23.0 | 0 |

`face_kinds` is mostly the cadquery import (about 1.7 s in each fresh process); with the parts' 5,000 faces it adds
under 0.5 s. A version reading the surface types through OpenCascade directly would give the same counts.

**The STL-surface route's rounds** (one drawing per part; each round plans and assembles the whole part):

| part | drawings | plans | plan s | assembles | assemble s | rejected | self-checks s | merge s |
|---|---|---|---|---|---|---|---|---|
| 004 | 1 | 7 | 0.3 | 7 | 0.2 | 6 | 0.1 | 0.0 |
| 005 | 1 | 3 | 0.5 | 3 | 0.2 | 2 | 0.4 | 0.1 |
| 006 | 1 | 24 | 42.8 | 24 | 15.8 | 22 | 17.0 | 1.1 |
| 007 | 1 | 32 | 53.6 | 32 | 24.0 | 29 | 25.5 | 1.5 |
| 008 | 1 | 1 | 0.2 | 1 | 0.1 | 0 | 0.2 | 0.0 |
| 010 | 1 | 1 | 0.0 | 1 | 0.0 | 0 | 0.0 | 0.0 |
| 011 | 1 | 2 | 0.1 | 2 | 0.1 | 1 | 0.1 | 0.0 |
| 012 | 1 | 1 | 1.3 | 1 | 0.2 | 0 | 0.1 | 0.0 |
| 014 | 1 | 1 | 0.1 | 1 | 0.0 | 0 | 0.0 | 0.0 |
| 015 | 1 | 2 | 1.0 | 2 | 1.5 | 1 | 1.7 | 0.3 |
| 016 | 1 | 17 | 15.6 | 17 | 18.6 | 16 | 0.7 | 0.1 |
| 017 | 1 | 19 | 20.7 | 19 | 19.2 | 18 | 1.7 | 0.3 |
| 019 | 1 | 1 | 0.1 | 1 | 0.1 | 0 | 0.2 | 0.0 |
| 022 | 1 | 2 | 1.2 | 2 | 1.1 | 1 | 1.7 | 0.3 |
| 023 | 1 | 28 | 20.7 | 28 | 14.0 | 27 | 1.2 | 0.2 |
| 024 | 1 | 32 | 30.0 | 32 | 14.0 | 31 | 1.8 | 0.3 |
| 025 | 1 | 3 | 3.4 | 3 | 2.2 | 2 | 3.0 | 0.6 |
| 026 | 1 | 23 | 8.2 | 23 | 8.8 | 22 | 1.9 | 0.3 |
| 027 | 1 | 1 | 0.4 | 1 | 0.1 | 0 | 0.1 | 0.0 |

## Design snap round 5, per part and stage

| part | route | faces | wall s | CPU s | CPU/wall | peak commit GB | recognise | baseline | sections | compare | repair | whole carve | STL surface | splice | write+check |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 004 Hebel | on the STL surface | 220 | 7.0 | 10.2 | 1.46 | 0.45 | 0.5 / 0.5 (0.2) | 0.1 / 0.1 (0.2) | 0.1 / 0.4 (0.2) | 0.3 / 0.8 (0.3) | 1.2 / 3.2 (0.3) | 0.0 / 0.0 | 1.8 / 2.2 (0.2) | 0.1 / 0.1 (0.2) | 2.6 / 2.8 (0.4) |
| 005 Hebelhalter | on the STL surface | 717 | 10.2 | 17.0 | 1.67 | 0.51 | 0.5 / 0.5 (0.2) | 0.2 / 0.2 (0.2) | 0.3 / 0.8 (0.2) | 0.7 / 3.2 (0.3) | 0.0 / 0.0 (0.2) | 0.0 / 0.0 | 3.9 / 5.4 (0.3) | 0.3 / 0.8 (0.3) | 3.6 / 5.5 (0.5) |
| 006 Magazine_body | on the STL surface | 5090 | 307.8 | 525.6 | 1.71 | 1.00 | 9.7 / 9.6 (0.2) | 1.6 / 1.6 (0.2) | 51.6 / 145.9 (1.0) | 7.0 / 25.8 (0.7) | 0.4 / 0.4 (0.4) | 0.0 / 0.0 | 193.9 / 264.4 (0.6) | 7.0 / 9.0 (0.7) | 24.8 / 51.0 (0.9) |
| 007 Magazine_body_200mm_1 | on the STL surface | 5101 | 414.8 | 613.3 | 1.48 | 0.89 | 9.5 / 9.5 (0.2) | 1.3 / 1.2 (0.2) | 122.8 / 177.7 (0.9) | 1.8 / 6.5 (0.6) |  | 0.0 / 0.0 | 244.2 / 353.5 (0.5) |  | 24.5 / 51.1 (0.7) |
| 008 Magazine_body_200mm_2 | on the STL surface | 292 | 25.1 | 47.3 | 1.88 | 0.56 | 1.3 / 1.3 (0.2) | 0.3 / 0.3 (0.2) | 4.4 / 12.7 (0.4) | 1.5 / 6.1 (0.4) | 7.0 / 11.5 (0.4) | 0.0 / 0.0 | 3.0 / 4.8 (0.3) | 0.9 / 1.7 (0.4) | 3.8 / 5.8 (0.6) |
| 010 pikatinirail | on the STL surface | 60 | 11.1 | 17.9 | 1.61 | 0.48 | 0.2 / 0.2 (0.2) | 0.0 / 0.0 (0.2) | 0.2 / 0.4 (0.2) | 0.4 / 2.0 (0.3) | 1.9 / 3.0 (0.3) | 5.2 / 8.2 (0.3) | 0.4 / 0.8 (0.3) | 0.1 / 0.4 (0.3) | 2.4 / 2.7 (0.5) |
| 011 pikatinirail_lang | on the STL surface | 92 | 14.2 | 24.2 | 1.70 | 0.50 | 0.2 / 0.1 (0.2) | 0.1 / 0.1 (0.2) | 0.0 / 0.0 (0.2) | 0.4 / 1.7 (0.3) | 2.5 / 4.9 (0.3) | 7.2 / 12.2 (0.3) | 0.8 / 1.1 (0.3) | 0.2 / 0.7 (0.3) | 2.5 / 3.0 (0.5) |
| 012 arm | on the STL surface | 95 | 79.6 | 117.2 | 1.47 | 0.77 | 27.5 / 27.1 (0.3) | 0.2 / 0.2 (0.3) | 1.0 / 1.5 (0.3) | 6.4 / 20.2 (0.6) | 0.6 / 0.6 (0.3) | 0.0 / 0.0 | 27.9 / 28.9 (0.4) | 2.2 / 15.6 (0.5) | 9.3 / 18.1 (0.8) |
| 014 Compressed slider | on the STL surface | 26 | 12.3 | 14.9 | 1.21 | 0.49 | 3.2 / 3.2 (0.2) | 1.0 / 1.0 (0.2) | 0.4 / 0.5 (0.2) | 0.6 / 1.5 (0.3) | 0.7 / 1.5 (0.3) | 0.0 / 0.0 | 3.3 / 3.5 (0.3) | 0.2 / 0.4 (0.3) | 2.6 / 3.0 (0.4) |
| 015 left magazine front | on the STL surface | 1924 | 25.1 | 41.7 | 1.66 | 0.60 | 1.9 / 1.9 (0.2) | 0.4 / 0.4 (0.2) | 1.0 / 2.0 (0.2) | 0.6 / 2.5 (0.4) |  | 0.0 / 0.0 | 13.0 / 20.4 (0.4) |  | 7.4 / 13.6 (0.6) |
| 016 left magazine rear | on the STL surface | 495 | 98.6 | 122.2 | 1.24 | 0.62 | 3.3 / 3.3 (0.2) | 0.7 / 0.7 (0.2) | 1.4 / 2.5 (0.3) | 1.7 / 6.6 (0.4) | 11.9 / 16.6 (0.3) | 0.0 / 0.0 | 71.5 / 77.4 (0.4) | 0.6 / 1.7 (0.4) | 5.7 / 11.4 (0.6) |
| 017 Left magazine | on the STL surface | 1530 | 114.5 | 140.4 | 1.23 | 0.61 | 4.7 / 4.7 (0.2) | 1.0 / 1.0 (0.2) | 2.7 / 5.2 (0.3) | 1.0 / 3.8 (0.4) |  | 0.0 / 0.0 | 94.6 / 105.9 (0.4) |  | 9.2 / 18.2 (0.6) |
| 019 Picatinny Rail  v1 | on the STL surface | 178 | 17.4 | 25.7 | 1.48 | 0.50 | 0.8 / 0.8 (0.2) | 0.3 / 0.3 (0.2) | 0.8 / 1.8 (0.2) | 0.7 / 2.5 (0.3) | 9.0 / 12.6 (0.3) | 0.0 / 0.0 | 1.6 / 2.1 (0.3) | 0.4 / 0.9 (0.3) | 3.4 / 4.4 (0.5) |
| 022 Right magazine front  | on the STL surface | 1991 | 39.4 | 64.5 | 1.64 | 0.60 | 2.1 / 2.1 (0.2) | 0.4 / 0.4 (0.2) | 0.7 / 2.0 (0.2) | 1.1 / 4.1 (0.4) | 8.3 / 12.8 (0.3) | 0.0 / 0.0 | 15.7 / 24.3 (0.3) | 1.3 / 2.6 (0.4) | 8.6 / 14.5 (0.6) |
| 023 Right magazine rear | on the STL surface | 684 | 114.9 | 145.1 | 1.26 | 0.59 | 3.9 / 3.8 (0.2) | 0.8 / 0.8 (0.2) | 1.4 / 2.2 (0.3) | 1.6 / 5.6 (0.4) | 20.9 / 27.0 (0.3) | 0.0 / 0.0 | 77.0 / 87.3 (0.3) | 0.7 / 1.7 (0.3) | 6.5 / 14.1 (0.5) |
| 024 Right magazine | on the STL surface | 1666 | 113.2 | 143.6 | 1.27 | 0.59 | 4.7 / 4.6 (0.2) | 0.8 / 0.8 (0.2) | 2.2 / 4.6 (0.3) | 0.9 / 3.6 (0.4) |  | 0.0 / 0.0 | 94.5 / 108.9 (0.4) |  | 8.7 / 19.2 (0.6) |
| 025 slide block | on the STL surface | 3013 | 54.6 | 98.6 | 1.80 | 0.65 | 5.1 / 5.0 (0.2) | 0.5 / 0.5 (0.2) | 0.1 / 0.2 (0.2) | 0.9 / 3.5 (0.4) | 3.9 / 6.4 (0.3) | 0.0 / 0.0 | 29.4 / 51.5 (0.5) | 1.7 / 3.8 (0.4) | 11.5 / 25.5 (0.6) |
| 026 trigger | on the STL surface | 2618 | 61.3 | 89.3 | 1.46 | 0.58 | 2.5 / 2.5 (0.2) | 0.2 / 0.2 (0.2) | 0.1 / 0.1 (0.2) | 1.3 / 5.2 (0.4) | 0.1 / 0.1 (0.2) | 0.0 / 0.0 | 45.7 / 60.8 (0.4) | 0.8 / 1.2 (0.3) | 8.7 / 16.1 (0.5) |
| 027 washer | on the STL surface | 147 | 17.7 | 19.8 | 1.12 | 0.47 | 1.3 / 1.3 (0.2) | 0.5 / 0.5 (0.2) | 0.1 / 0.1 (0.2) | 0.4 / 1.6 (0.3) | 0.3 / 0.5 (0.2) | 0.0 / 0.0 | 12.4 / 12.8 (0.2) | 0.1 / 0.2 (0.2) | 2.5 / 2.8 (0.4) |
| **sum** | | | 1538.9 | 2278.5 | 1.48 | | 82.7 / 81.9 | 10.4 / 10.3 | 191.3 / 360.6 | 29.5 / 106.8 | 68.7 / 101.2 | 12.5 / 20.6 | 934.7 / 1216.2 | 16.5 / 40.6 | 148.3 / 282.6 |

**Why it costs about twice v0.5.16 on the STL-surface stage:**
- Every tier is drawn completely without the pass (the fallback), then planned once more for the pass, then drawn
  with the pass.
- The two drawings cost the same: the same number of rounds, and their plan, assemble and self-check times alike.
- The pass itself (`snap`) is 36 s over the 19 parts.

| part | drawings | plans | plan s | assembles | assemble s | rejected | self-checks s | merge s |
|---|---|---|---|---|---|---|---|---|
| 004 | 2 | 7 + 8 | 0.3 + 0.4 | 7 + 7 | 0.2 + 0.2 | 6 + 6 | 0.1 + 0.1 | 0.0 + 0.0 |
| 005 | 2 | 3 + 4 | 0.5 + 0.5 | 3 + 3 | 0.2 + 0.1 | 2 + 2 | 0.4 + 0.4 | 0.1 + 0.1 |
| 006 | 2 | 24 + 25 | 44.3 + 51.0 | 24 + 24 | 16.1 + 16.3 | 22 + 22 | 17.1 + 17.2 | 1.2 + 1.1 |
| 007 | 2 | 32 + 33 | 49.3 + 57.5 | 32 + 32 | 22.6 + 23.8 | 29 + 29 | 24.9 + 24.2 | 1.4 + 1.3 |
| 008 | 2 | 1 + 2 | 0.2 + 0.3 | 1 + 1 | 0.1 + 0.1 | 0 + 0 | 0.2 + 0.2 | 0.1 + 0.1 |
| 010 | 2 | 1 + 2 | 0.0 + 0.0 | 1 + 1 | 0.0 + 0.0 | 0 + 0 | 0.0 + 0.0 | 0.0 + 0.0 |
| 011 | 2 | 2 + 3 | 0.1 + 0.2 | 2 + 2 | 0.1 + 0.0 | 1 + 1 | 0.1 + 0.1 | 0.0 + 0.0 |
| 012 | 2 | 1 + 2 | 1.4 + 1.7 | 1 + 1 | 0.2 + 0.2 | 0 + 0 | 0.1 + 0.1 | 0.0 + 0.0 |
| 014 | 2 | 1 + 2 | 0.1 + 0.1 | 1 + 1 | 0.0 + 0.0 | 0 + 0 | 0.0 + 0.0 | 0.0 + 0.0 |
| 015 | 2 | 2 + 3 | 0.9 + 1.0 | 2 + 2 | 1.4 + 1.3 | 1 + 1 | 1.5 + 1.5 | 0.2 + 0.2 |
| 016 | 2 | 17 + 18 | 13.9 + 13.3 | 17 + 17 | 17.0 + 16.7 | 16 + 16 | 0.7 + 0.7 | 0.1 + 0.1 |
| 017 | 2 | 19 + 20 | 19.8 + 19.2 | 19 + 19 | 18.4 + 18.6 | 18 + 18 | 1.6 + 1.5 | 0.3 + 0.3 |
| 019 | 2 | 1 + 2 | 0.1 + 0.2 | 1 + 1 | 0.1 + 0.0 | 0 + 0 | 0.2 + 0.2 | 0.0 + 0.0 |
| 022 | 2 | 2 + 3 | 1.3 + 1.3 | 2 + 2 | 1.0 + 1.0 | 1 + 1 | 1.8 + 1.7 | 0.4 + 0.3 |
| 023 | 2 | 28 + 29 | 19.9 + 19.0 | 28 + 28 | 13.2 + 13.0 | 27 + 27 | 1.1 + 1.0 | 0.1 + 0.1 |
| 024 | 2 | 32 + 33 | 27.0 + 25.2 | 32 + 32 | 12.4 + 12.3 | 31 + 31 | 1.6 + 1.6 | 0.3 + 0.3 |
| 025 | 2 | 3 + 4 | 3.2 + 4.2 | 3 + 3 | 2.1 + 2.0 | 2 + 2 | 2.8 + 2.7 | 0.5 + 0.5 |
| 026 | 2 | 23 + 25 | 7.9 + 7.2 | 23 + 24 | 8.6 + 8.9 | 22 + 22 | 1.7 + 3.5 | 0.3 + 0.3 |
| 027 | 2 | 1 + 2 | 0.4 + 0.4 | 1 + 1 | 0.1 + 0.1 | 0 + 0 | 0.1 + 0.1 | 0.0 + 0.0 |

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

| part | triangles | STL-surface stage, round 5 (quiet machine) s | parallel version (shared machine) s |
|---|---|---|---|
| 004 Hebel | 792 | 1.8 | 6.0 |
| 005 Hebelhalter | 2,572 | 3.9 | 8.4 |
| 006 Magazine_body | 21,068 | 193.9 | 137.4 |
| 007 Magazine_body_200mm_1 | 18,596 | 244.2 | 176.4 |
| 008 Magazine_body_200mm_2 | 4,162 | 3.0 | 9.2 |
| 010 pikatinirail | 982 | 0.4 | 4.6 |
| 011 pikatinirail_lang | 912 | 0.8 | 5.8 |
| 012 arm | 52,876 | 27.9 | 35.4 |
| 014 Compressed slider | 8,020 | 3.3 | 8.9 |
| 015 left magazine front | 7,576 | 13.0 | 15.9 |
| 016 left magazine rear | 11,956 | 71.5 | 63.8 |
| 017 Left magazine | 15,204 | 94.6 | 77.7 |
| 019 Picatinny Rail  v1 | 4,464 | 1.6 | 6.6 |
| 022 Right magazine front  | 7,360 | 15.7 | 18.7 |
| 023 Right magazine rear | 10,782 | 77.0 | 62.8 |
| 024 Right magazine | 13,998 | 94.5 | 79.0 |
| 025 slide block | 9,788 | 29.4 | 34.3 |
| 026 trigger | 4,596 | 45.7 | 52.7 |
| 027 washer | 7,192 | 12.4 | 17.4 |
| **sum** | | 935 | 821 |

## Feature route, per part and stage (all prototypes off -> on)

| part | route | carve wall s | fit wall s | feat wall s | blends wall s | post wall s | splice wall s | check wall s | CPU s | largest process GB |
|---|---|---|---|---|---|---|---|---|---|---|
| 004-Hebel | v0.5.16 (fallback) | 36 -> 19 | 20 -> 7 | 2 -> 2 | 3 -> 3 | 22 -> 10 | 8 -> 5 | 4 -> 3 | 355 -> 171 | 0.28 / 0.26 |
| 005-Hebelhalter | v0.5.16 (fallback) | 28 -> 28 |  |  |  |  |  |  | 114 -> 109 | 0.90 / 0.90 |
| 006-Magazine_body | v0.5.16 (fallback) | 32 -> 31 |  |  |  |  |  |  | 36 -> 35 | 0.35 / 0.36 |
| 007-Magazine_body_200mm_1 | v0.5.16 (fallback) | 30 -> 29 |  |  |  |  |  |  | 33 -> 32 | 0.36 / 0.36 |
| 008-Magazine_body_200mm_2 | v0.5.16 (fallback) | 176 -> 138 |  |  |  |  |  |  | 1126 -> 647 | 8.29 / 8.34 |
| 010-pikatinirail | feature rebuild | 10 -> 6 | 7 -> 8 | 2 -> 2 | 3 -> 3 | 10 -> 6 |  |  | 100 -> 97 | 0.25 / 0.24 |
| 011-pikatinirail_lang | feature rebuild | 10 -> 7 | 7 -> 7 | 2 -> 2 | 3 -> 2 | 10 -> 7 |  |  | 112 -> 99 | 0.23 / 0.22 |
| 012-arm | v0.5.16 (fallback) | 42 -> 41 |  |  |  |  |  |  | 377 -> 374 | 0.77 / 0.77 |
| 014-Compressed_slider | v0.5.16 (fallback) | 16 -> 16 | 77 -> 8 | 2 -> 2 | 2 -> 2 | 18 -> 15 |  |  | 294 -> 110 | 0.26 / 0.26 |
| 015-left_magazine_front | hybrid | 35 -> 33 | 127 -> 10 | 4 -> 4 | 4 -> 4 | 59 -> 34 | 418 -> 149 | 23 -> 13 | 1298 -> 520 | 0.67 / 0.43 |
| 016-left_magazine_rear | v0.5.16 (fallback) | 156 -> 87 | 172 -> 14 | 3 -> 3 | 19 -> 19 | 150 -> 62 | 107 -> 54 | 48 -> 25 | 2695 -> 1129 | 0.36 / 0.37 |
| 017-Left_magazine | v0.5.16 (fallback) | 113 -> 62 |  |  |  |  |  |  | 1043 -> 497 | 0.36 / 0.36 |
| 019-Picatinny_Rail__v1 | v0.5.16 (fallback) | 22 -> 23 | 9 -> 10 | 2 -> 2 | 16 -> 15 | 30 -> 27 |  |  | 286 -> 296 | 0.27 / 0.27 |
| 022-Right_magazine_front_ | v0.5.16 (fallback) / **hybrid** | 36 -> 34 | 132 -> 10 | 4 -> 4 | 4 -> 4 | 58 -> 34 | 418 -> 204 | 19 -> 13 | 1317 -> 587 | 0.74 / 0.75 |
| 023-Right_magazine_rear | v0.5.16 (fallback) | 105 -> 64 |  |  |  |  |  |  | 964 -> 512 | 0.39 / 0.39 |
| 024-Right_magazine | v0.5.16 (fallback) | 178 -> 78 |  |  |  |  |  |  | 1810 -> 702 | 0.40 / 0.40 |
| 025-slide_block | v0.5.16 (fallback) | 41 -> 41 |  |  |  |  |  |  | 110 -> 112 | 0.43 / 0.43 |
| 026-trigger | v0.5.16 (fallback) | 20 -> 21 | 11 -> 7 | 5 -> 5 | 3 -> 3 | 29 -> 20 | 38 -> 19 | 17 -> 10 | 255 -> 209 | 0.30 / 0.29 |
| 027-washer | feature rebuild | 11 -> 11 | 8 -> 7 | 2 -> 2 | 2 -> 2 | 12 -> 9 |  |  | 94 -> 94 | 0.24 / 0.25 |

Wall seconds per stage, off -> on; CPU seconds over all of a part's processes; the largest single process. carve =
sharp.py with its block workers, fit = the blend fit, post = post.py with its children, splice and check = hybrid.py's
splice and its check of the hybrid.

**By stage, summed over the 19 parts:**

| stage | wall s, all off | wall s, all on | CPU s, all off | CPU s, all on | processes off / on | largest process GB off / on |
|---|---|---|---|---|---|---|
| carve (sharp) | 1098 | 769 | 8095 | 4589 | 2342 / 830 | 8.29 / 8.34 |
| blend fit | 571 | 90 | 2660 | 829 | 500 / 500 | 0.21 / 0.21 |
| features | 27 | 28 | 27 | 28 | 20 / 20 | 0.19 / 0.19 |
| blends | 58 | 58 | 54 | 55 | 20 / 20 | 0.19 / 0.19 |
| post | 398 | 223 | 429 | 302 | 168 / 168 | 0.36 / 0.36 |
| splice | 989 | 430 | 1011 | 449 | 10 / 10 | 0.74 / 0.75 |
| check after splice | 111 | 63 | 145 | 78 | 10 / 10 | 0.30 / 0.27 |
| **all** | 3252 | 1662 | 12421 | 6329 | | |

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
  - The engine with the change, on the 16 quickest of the 27 parts (all four routes): result.step byte-identical to v0.5.16 on 16 of 16 parts, the result facts the same on 16, and the whole report the same, in order, on 16 of 16
    (`compare_runs.py engine` and `compare_runs.py reports`).
  - The project's `tests/test_rebuild.py` passes on the live tree with the patch applied: 54 tests, many of them on
    face kinds (`local/runs/face-kinds/test_rebuild.log`, 2026-12-10).
- **Gain**, on the same 16 parts (the rebuild only, the engine's own imports left out):

| part | route | rebuild wall s | rebuild CPU s | face_kinds wall s | face_kinds CPU s | peak working set MB | peak committed MB |
|---|---|---|---|---|---|---|---|
| 001-i6-30x30l | sections | 5.1 -> 4.2 | 10.6 -> 10.2 | 1.80 -> 0.009 | 1.34 -> 0.016 | 609 -> 538 | 1523 -> 1468 |
| 002-i6-30x30n | sections | 3.5 -> 2.5 | 5.6 -> 4.8 | 1.70 -> 0.008 | 1.47 -> 0.016 | 608 -> 499 | 1484 -> 1430 |
| 003-HP_OfficeJet_9020_Tray_Extension_v1 | sections | 2.6 -> 1.5 | 3.2 -> 1.7 | 1.74 -> 0.006 | 1.38 -> 0.000 | 593 -> 421 | 1437 -> 1385 |
| 004-Hebel | on the STL surface | 6.2 -> 4.6 | 9.6 -> 8.2 | 1.72 -> 0.010 | 1.23 -> 0.000 | 587 -> 465 | 1430 -> 1384 |
| 005-Hebelhalter | on the STL surface | 8.7 -> 7.1 | 15.1 -> 13.0 | 1.74 -> 0.023 | 1.38 -> 0.016 | 605 -> 554 | 1494 -> 1439 |
| 008-Magazine_body_200mm_2 | on the STL surface | 23.8 -> 21.0 | 43.6 -> 43.0 | 1.79 -> 0.014 | 1.17 -> 0.000 | 658 -> 544 | 1549 -> 1486 |
| 009-Magazine_lock | sections | 2.8 -> 1.8 | 3.2 -> 2.1 | 1.84 -> 0.004 | 1.42 -> 0.000 | 538 -> 438 | 1428 -> 1374 |
| 010-pikatinirail | on the STL surface | 10.8 -> 9.5 | 16.3 -> 15.1 | 1.76 -> 0.004 | 1.27 -> 0.000 | 545 -> 467 | 1460 -> 1422 |
| 011-pikatinirail_lang | on the STL surface | 13.5 -> 12.2 | 23.2 -> 21.2 | 1.76 -> 0.005 | 1.38 -> 0.016 | 577 -> 508 | 1473 -> 1435 |
| 013-Buckle | sections + local carving | 5.8 -> 4.4 | 7.7 -> 5.5 | 1.90 -> 0.007 | 1.52 -> 0.016 | 539 -> 469 | 1450 -> 1396 |
| 014-Compressed_slider | on the STL surface | 12.0 -> 9.9 | 14.7 -> 13.0 | 1.87 -> 0.004 | 1.36 -> 0.000 | 622 -> 491 | 1464 -> 1417 |
| 015-left_magazine_front | on the STL surface | 22.1 -> 18.8 | 34.8 -> 31.6 | 2.11 -> 0.055 | 1.62 -> 0.047 | 663 -> 538 | 1576 -> 1518 |
| 018-Load_mechanism | sections + local carving | 3.8 -> 2.9 | 5.2 -> 4.0 | 1.70 -> 0.007 | 1.33 -> 0.016 | 597 -> 465 | 1446 -> 1393 |
| 019-Picatinny_Rail__v1 | on the STL surface | 15.6 -> 13.6 | 25.4 -> 23.7 | 1.99 -> 0.008 | 1.56 -> 0.000 | 547 -> 507 | 1482 -> 1438 |
| 020-Picatinny_Rail_front | whole-part carving | 20.4 -> 19.2 | 33.2 -> 34.9 | 1.74 -> 0.008 | 1.27 -> 0.000 | 631 -> 523 | 1478 -> 1431 |
| 027-washer | on the STL surface | 11.8 -> 10.6 | 13.0 -> 12.9 | 1.66 -> 0.007 | 1.25 -> 0.000 | 601 -> 462 | 1450 -> 1398 |
| **sum (16 parts)** | | 168.5 -> 143.8 | 264.4 -> 245.0 | 28.82 -> 0.179 | 21.94 -> 0.141 | | |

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
  result looked unsafe here, because OpenCascade's bounding box can use a face's triangulation and the comparison
  meshes the shape between the two calls. That was wrong (corrected 2026-12-10): `volume_exact` asks for the bounds
  without triangles (`BRepBndLib.AddOptimal(shape, box, False, False)`), and the comparison removes the triangles it
  adds. The reuse is prototyped in `ENGINE-0.6.1.md`, section 7.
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
