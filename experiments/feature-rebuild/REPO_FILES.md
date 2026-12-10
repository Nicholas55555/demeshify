# What goes into the repository

The repository gets code and small configs only. No STEP or STL files, no run folders, and nothing derived from
the downloaded test models (their geometry, paths or per-part settings).

The folder is about 2.0 GB, of which the files below are about 0.6 MB. `.gitignore` here keeps the rest out.

## In the repository

The route (see `README.md`):

| file | what |
|---|---|
| `frlib.py` | STEP/STL reading and writing, inside test, checks, small OpenCascade helpers |
| `geom.py` | surfaces: distances, fits, snapping to round values, cutting tool faces |
| `surfaces.py` | a STEP's faces classified (design, blend, facet) |
| `sharp.py` | design surfaces and the sharp solid; design-snap, carved-blend and lettering inputs |
| `blocks.py`, `blocks2.py` | block carving: walls, unit workers, repair, retries, the join |
| `blendfind.py` | STL triangles on design surfaces, blend triangles, the lettering mask |
| `blendfit.py`, `blendfit_par.py`, `fastspine.py` | rolling-ball and chamfer fits per sharp edge (parallel) |
| `features_auto.py`, `features_from_v516.py` | blend features from the fits and from v0.5.16's rounds |
| `refillet.py` | the blends put back with OpenCascade |
| `toanalytic.py`, `analytic.py` | B-spline blend faces rewritten as cylinders, tori, spheres |
| `post.py`, `checkpart.py` | post stage, blend and face lists, the check against the STL |
| `splice.py`, `hybrid.py` | v0.5.16's faces put back in boxes where the rebuild misses |
| `carve_blends.py`, `make_carve_parts.py` | refused blends carved as design surfaces |
| `make_lettering_parts.py` | parts lists for lettering masks |
| `batch.py` | runs the stages over a parts list, with a memory guard (Windows) |

Tools:

| file | what |
|---|---|
| `final_table.py` | the best accepted output per part over several runs |
| `walls_report.py` | a run's per-unit repairs, failed units and refused blends |
| `census.py`, `render.py`, `handoff.py` | face census, pictures, files for a Fusion check |
| `refit_select.py` | bicubic refit sparing chosen faces; needs `../bicubic/bicubic_step.py` (another experiment) |
| `recog.py` | the engine's own recognition of an STL; needs the project's `flatface` package |
| `regional.py`, `regional-v1.py`, `regional_batch.py` | dropped approach, kept for the record: region-only rebuild on top of v0.5.16 |

Docs and config:
- `README.md`, `REPO_FILES.md`, `.gitignore`;
- `examples/parts.example.json`: a parts list with placeholder paths;
- `RESULTS.md`: the lab notebook (methods, traps, per-run results). It holds part names, numbers and output hashes
  from the test models, but no geometry and no user paths (checked 2026-12-10).

## Not in the repository

| what | why |
|---|---|
| `rollout*/` (13 run folders), `final/`, `final-check/`, `final-variants/`, `out/`, `carve/`, `check-cache/`, `blocks-test/`, `regional/`, `regional-g20/`, `left_magazine_front/`, `trigger/` | run output: STEP files, carved surfaces with STL coordinates, logs (about 2.0 GB) |
| `design-snap-input/` | the design-snap pass's files for the test models |
| `rollout-parts*.json` | parts lists with absolute paths to the downloaded models and per-part settings tied to them |
| `chain_*.sh`, `run_after_sharp.sh`, `watchdog.ps1` | run records for this machine: package-relative paths and run folder names (`run_after_sharp.sh` has a user path) |
| `carve-C-report.md`, `walls-A2-B-report.md`, `chain.log` | generated reports |
| `trigger_build.py` | the trigger model's own dimensions, hard-coded |
| `final_overrides.py`, `diagnose.py`, `report_C.py` | reporting on this test set, with per-part notes and file hashes |
| `__pycache__/` | Python cache |

## Outside dependencies

- Python packages: `cadquery-ocp` 7.9.3 (OpenCascade), `numpy`, `scipy`, `vtk`. Tested with numpy 2.5.5,
  scipy 1.18.1, vtk 9.6.2 on Python 3.12, Windows.
- `../bicubic/`, another experiment's folder, ships next to this one (code only) for `post.py`'s optional bicubic
  refit and `refit_select.py`. Without it, `post.py` skips the refit and keeps the analytic file. It needs only
  `cadquery-ocp` and `numpy`.
  - in: `bicubic_step.py`, `run_folder.py`, `tests/make_cases.py`, `RESULTS.md` (no user paths);
  - out: `examples/` (a STEP and JSON made from a test model), `v0.5.16/` (its runs on the test parts),
    `v0.5.16-run.log`, `__pycache__/`.

  Its files were not changed here.
- The FlatFace app's STL-surface route makes each part's v0.5.16 STEP, the route's input.
