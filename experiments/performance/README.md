# Performance: where the time goes, and faster versions of the experimental routes

This folder holds a profile of three routes, taken on 2026-12-09/10:
- the v0.5.16 engine (the app's default path), on 27 test parts;
- design snap (experimental), on the 19 parts that use the STL-surface route;
- the feature rebuild (experimental), on the same 19 parts.

`ENGINE-0.6.1.md` is the follow-up for the engine that ships: why the STL-surface route goes round so often, the
plan ranked by saving, and the 0.6.1 prototype (same results, less work) with its checks.

`PROFILE.md` has the results:
- time, CPU and peak memory per part and stage;
- what dominates the time;
- the changes, ranked by time saved;
- each change's same-result check and its measured gain.

Most of the changes are for the two experimental routes. One, `face_kinds` without cadquery, is for the app's
default path. Each change was built and checked in a copy, then handed to its owner as a patch in `patches/`.
Nothing in this folder changes `flatface/`.

## Not in the repository

`local/` is ignored (see `.gitignore`). On the machine that ran the profile it holds:
- `local/engines/`: the exact code that was profiled, with SHA-256 lists. It holds copies of `flatface/`, the
  design-snap engine and the feature-rebuild scripts.
- `local/runs/`: the run outputs, which are STEP files, reports, profiles, memory samples and tables.

The test parts are third-party downloads and are not distributed, nor is anything made from them. PROFILE.md quotes
only the parts' names, timings and face counts.

`MANIFEST.txt` lists the files that go into the repository, one path per line. `python -I -B harness/write_manifest.py`
writes it again: every file except `local/` and caches. It refuses to write the list if a file holds an absolute
path of a machine.

## Requirements

- Windows x64. `harness/winproc.py` reads CPU time and peak memory from Windows job objects through ctypes.
- The project's build environment: Python 3.12 with OCP, trimesh, NumPy and SciPy (`.build-venv`).
- Git Bash, for the `.sh` chains.
- Test parts of your own, listed in a record folder. The folder has one sub-folder per part, named `<NNN>-<name>`,
  with a `report.json` whose `source.path` gives the STL. A release benchmark run writes this layout.
- The machine to yourself. The chains run one heavy job at a time, and times taken next to other jobs are not clean.

Settings are environment variables, all optional:

| variable | default | used for |
|---|---|---|
| `PERF_PACKAGE_ROOT` | five folders up from `harness/` | the folder with `flatface/`, `.build-venv/` and `release/` |
| `PERF_PYTHON` | `<root>/.build-venv/Scripts/python.exe` | the interpreter of every step (always run with `-I -B`) |
| `PERF_EDGE_DIFF` | `<root>/release/face-reduction/experiments/design-snap/fast_edge_diff.py` | `compare_runs.py --edges` |
| `PERF_CHECK_SCRIPTS` | `<root>/release/fusion-test-pack/scripts` | the scripts folder that `fast_edge_diff.py` reads |

The commands below run from this folder. `python` stands for that interpreter.

## Rerun the engine profile

1. Copy the engine to profile, unchanged, into `local/engines/<name>/`. A copy holds `flatface/` plus four modules:
   `flatface_files.py`, `flatface_workspace.py`, `flatface_volume_runtime.py` and `flatface_rebuild_report.py`.
   Keep a hash list beside it, so each run can be tied to its code.
2. Profile it, one part at a time:

   ```
   python -I -B harness/run_engine_profiles.py --engine local/engines/<name> --out local/runs/<name>-<tag> --record <record folder>
   ```

   - `--only 004,005` picks parts by number.
   - `--env NAME=VALUE` sets a variable for the engine, for example `OPENBLAS_NUM_THREADS=1`.
   - `--option NAME=JSON` sets one more rebuild option, for example a setting that is off by default.
   - `--workers` defaults to 1, so the STL-surface route runs inside the measured process.
   - `--timeout` defaults to 1800 s, so no route is cut off by the profiler's overhead.
   - A part that already has a profile is skipped, so a stopped run resumes.

   The 27 parts took 21 minutes. `bash harness/run_engine_chain.sh <tag> [123]` runs the three engines of
   PROFILE.md this way: v0.5.16 (1), design snap (2) and the parallel design-snap prototype (3).
3. Check that the run gives the record's results:

   ```
   python -I -B harness/compare_runs.py engine <record folder> local/runs/<name>-<tag>
   ```

   It compares each STEP file's DATA section byte for byte, and the report's facts. `compare_runs.py reports`
   compares every fact of each report.json in order, leaving out the run's own times, process ids and memory peaks.
4. Make the tables:
   - `python -I -B harness/tables.py engine local/runs/<name>-<tag>` gives time, CPU and memory per part and stage;
   - `python -I -B harness/tables.py functions local/runs/<name>-<tag> 40` gives the 40 functions with the most
     self time.

## Rerun the feature-route profile

1. `bash harness/build_feature_prototypes.sh <tag>` copies `experiments/feature-rebuild/` (and `bicubic/`) into
   `local/engines/feature-<tag>/snapshot`. It then builds the prototypes on the copy, each on the last: `blendfit`,
   `blocks`, `post`, `all`. If the owner's code has changed where a prototype edits it, the build stops and names the
   line it could not find.
2. `bash harness/run_feature_chain.sh <tag> <rollout folder> <parts.json>` runs the route from `all/` twice, one
   heavy job at a time: first with every prototype switched off, then with all of them on.
   - It then compares the two runs part by part, and the first run against the rollout's own outputs.
   - `parts.json` is the feature-rebuild worker's part list.
   - The two runs took 82 minutes on 19 parts.
3. Make the tables: `python -I -B harness/tables.py feature local/runs/feature-all-<tag>`.

## Rebuild the patches and PROFILE.md

`python -I -B patches/make_owner_patches.py [feature] [snap] [flatface]` applies each prototype's edits to a
pristine copy of its owner's current files. With no group named, it makes all three. It writes the patches and
`OWNER_PATCHES.sha256`, which lists the hash of every file a patch was made against. A prototype stops if its
owner's file no longer has the text it changes, for example once the owner has taken the patch. Check a patch before
applying it:
- for a feature-rebuild patch, from `experiments/`: `patch -p1 --dry-run --binary < performance/patches/<patch>`;
- for the design-snap patch, from `experiments/design-snap/`:
  `patch -p1 --dry-run --binary < ../performance/patches/design-snap-parallel.patch`;
- for the flatface patch, from the package folder (the one with `flatface/`):
  `patch -p1 --dry-run --binary < <this folder>/patches/flatface-face-kinds.patch`.

The four flatface patches were proven together on `local/engines/v061-i` (27 parts and 28 fixtures byte-identical, the
suite OK) and are now in the live tree, so they no longer apply there.

| patch | state (feature-rebuild and design-snap on 2026-12-10, flatface on 2026-12-11) |
|---|---|
| `feature-rebuild-blendfit.patch` | taken by the feature-rebuild worker |
| `feature-rebuild-post.patch` | taken, split by file |
| `feature-rebuild-splice.patch` | taken. It changes one result, for the better (see PROFILE.md) |
| `feature-rebuild-blocks.patch` | not taken: `blocks2.py` now does this work, so the pool needs rebuilding for it |
| `design-snap-parallel.patch` | not taken yet |
| `flatface-face-kinds.patch` | in the live tree for 0.6.1 since 2026-12-11 (`ENGINE-0.6.1.md`, section 9) |
| `flatface-engine-0.6.1.patch` | in the live tree for 0.6.1 since 2026-12-11, with `flatface/_native` rebuilt from the patched `native/`: the engine changes of `ENGINE-0.6.1.md` |
| `flatface-metrics-reuse.patch` | in the live tree for 0.6.1 since 2026-12-11: each solid measured once per rebuild (`ENGINE-0.6.1.md`, section 7) |
| `flatface-pipe-projections.patch` | in the live tree for 0.6.1 since 2026-12-11: a rolling-ball fillet's projections kept per point (`ENGINE-0.6.1.md`, section 8) |

`PROFILE.md` is generated: `python -I -B harness/write_profile.py` takes the text in the script and the tables in
`local/runs/`, so it runs only where those runs are.

## Files

| file | what it does |
|---|---|
| `harness/winproc.py` | Windows job objects, and per-process memory and CPU, through ctypes |
| `harness/jobrun.py` | runs one command in a job of its own and writes its facts: the CPU of every process it started (ended ones too), the peak memory of the largest process and of all at once, and memory samples |
| `harness/perf_engine.py` | one rebuild of an engine copy in one process: rebuild.py's stages and about 70 engine functions timed (wall, CPU of all threads, self time, calls), and each drawing of the STL-surface route counted (rounds, rejections, self-checks, merges) |
| `harness/run_engine_profiles.py`, `run_engine_chain.sh` | `perf_engine.py` under `jobrun.py`, one part at a time (`--script metrics_repeats.py` for the recorder below) |
| `harness/assemble_costs.py` | `perf_engine.py`'s run with `_assemble` traced (`sys.setprofile` while it runs): self time per line of `rebuild_patches.py` and per call made there, and each assembly's time and outcome. cProfile loses its stack in this engine on Python 3.12 |
| `harness/pipe_uv_repeats.py` | `perf_engine.py`'s run with a fillet's projections recorded (`PipeGeometry.uv`, `param`): calls, time, and how many repeat a point already projected onto the same surface |
| `harness/metrics_repeats.py` | `perf_engine.py`'s run with every `shape_metrics` call recorded (site, solid, CPU, a fingerprint of the solid's content), and every STEP write and destructive fuse; `summarize` gives the repeats per part |
| `harness/snapshot_feature.py` | copies the feature-rebuild scripts. In the copy, every process runs under `jobrun.py` when `PERF_JOBRUN` is set |
| `harness/build_feature_prototypes.sh` | the snapshot plus the four feature-route prototypes, each built on the last |
| `harness/run_feature_profile.py`, `run_feature_chain.sh` | the feature route from a snapshot, as the worker's chain runs it: batch.py, then hybrid.py |
| `harness/perf_script.py` | one feature-rebuild script with chosen functions timed, for a closer look at one stage |
| `harness/ab_timing.py` | two engines timed part by part as the desktop app runs a part: a warm worker and a warm helper per engine, the engines taking turns (A first on every other part), each part's wall time by the engine's own benchmark measure and its CPU from the engine's job object; the machine's state at the start and the end; `summarize` gives summary.md and summary.csv (`local/timing-061.sh` runs it for 0.6.0 against 0.6.1) |
| `harness/compare_step.py` | are two STEP files the same to the last digit? It compares the DATA section byte for byte, or else reports the largest number change |
| `harness/compare_runs.py` | two runs compared part by part. For the engine: STEP files, routes, faces and report facts. For the feature route: every output file |
| `harness/tables.py`, `write_profile.py` | the tables from the runs, and PROFILE.md from those tables |
| `harness/write_manifest.py` | MANIFEST.txt, the files that go into the repository |
| `harness/diagnose_rounds.py` | one rebuild with every round of the STL-surface route recorded: plan attempts, each give-up and the rung it moved the patch to, what the assembly rejected and on which line, the time in each helper; with `--cprofile`, a profile too |
| `harness/crowded_edges.py` | where the gap at each rejected crowded vertex comes from (a longer chord, its own chord, none) and what it is measured against (an edge or a sliver's height), from diagnosis runs on the hooked copy |
| `harness/summarize_rounds.py` | those records summed up per part: rejections by reason, line and kind, rungs, rounds per patch, the crowded vertices of the gap check (on an engine copy with that hook) |
| `prototypes/blendfit-fast/` | `fastspine.py` computes the spine points of all blend vertices at once, bit for bit the same as `geom.spine_point` one at a time. Also its prototype builder and two checks |
| `prototypes/blocks-pool/` | `blockpool.py`: block workers that carve many blocks each and reuse first-wave work. Also its prototype builder |
| `prototypes/post-fast/` | post.py's last three steps run at once, and a cache for checkpart's reference |
| `prototypes/splice-once/` | splice.py's booleans built once instead of twice |
| `prototypes/snap-parallel/` | `design_parallel.py` draws design snap's reference in a helper process while the main process draws the snapped tier. Also its prototype builder and `debug_reference.py` |
| `prototypes/face-kinds/` | `make_prototype.py`: `face_kinds` without importing cadquery, for `flatface/rebuild_kernel.py`. `check_face_kinds.py same` compares it with cadquery's count on STEP files; `check_face_kinds.py import` measures what importing cadquery costs and changes. `gain_table.py`: time and memory saved, part by part, between two engine runs. `openblas_memory.py`: what OpenBLAS's threads commit in an engine process |
| `prototypes/engine-061/` | the 0.6.1 engine changes: `make_prototype.py` (tiers, place, outline, lock, native-winding; and metrics and pipe-uv, the next candidates), `build_native.py` and `native/winding.rs` (the winding number in the compiled kernels), and their checks: `test_winding_kernel.py`, `winding_parts.py`, `winding_order.py`, `test_winding.py`, `winding.py` |
| `patches/` | the changes against the owners' own files |
