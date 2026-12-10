# What goes into the repository

The repository gets the code and the format notes listed under "Code", and nothing else. Everything under "Kept out"
is generated output or a record about the test models, which were downloaded and are not ours to publish. The
`.gitignore` here keeps those out too.

`MANIFEST.txt` gives the same 43 files for the export: one path per line, relative to this folder. It does not list
itself and stays here.

## Code (into the repository)

**Notes**
- `README.md`: the experiment, its results, how to run it on one part.
- `FILES.md`: this list.
- `.gitignore`: keeps generated output out of the repository.
- `DESIGN_FILE_FORMAT.md`, `LITE_FORMAT.md`: the formats of `export_design.py` and `export_extras.py`.

**The pass**
- `patch/design_snap.py`: the pass, a new engine module.
- `patch/rebuild_patches.diff`: its hooks in `flatface/rebuild_patches.py`. Made against v0.5.16; it applies onto
  v0.6.0's noise fixes.
- `make_engine.py`: builds a runnable engine copy with the pass. The repository's engine is not changed.
- `tests/check_begin_part.py`: the pass forgets each part's surfaces before the next part, as a warm process needs.
  Run it on a built engine.

**Running and exporting**
- `build_one.py`: builds one part in process with an engine copy.
- `snap_test.py`: runs the pass alone on one STL.
- `survey.py`: lists the surfaces the engine's first tier sees.
- `gather.py`: helper for these scripts.
- `export_design.py`, `export_all.py`: design files for the feature route.
- `export_extras.py`, `export_extras_all.py`: the lite lists.

**Measuring and comparing** (they read a v0.5.16 run record, report.json and result.step per part, which is generated
and not in the repository)
- `run_parts.py`, `parts_table.py`, `compare_runs.py`, `rediff.py`, `warm_check.py`: the whole pipeline over many
  parts, side by side with v0.5.16.
- `measure.py`, `measure_v0516.py`: a STEP against its STL.
- `fast_edge_diff.py`, `step_faces.py`, `changed_faces.py`, `face_edges.py`: STEP-to-STEP comparisons.

**Diagnostics**
- `debug_corner.py`, `debug_giveups.py`, `debug_missed.py`, `debug_removed.py`, `debug_stack.py`: trace corners,
  patches given up and stack fits through the engine's plans.

**Lettering**
- `lettering/README.md`, `lettering/FORMAT.md`.
- `lettering/detect.py`, `lettering/detect_all.py`: find the text.
- `lettering/strip_inputs.py`: input files without the text's surfaces.
- `lettering/tool.py`: exact text solids, and the restore trial.
- `lettering/box_check.py`: what each splice box holds.
- `lettering/picture.py`, `lettering/look.py`, `lettering/density.py`: pictures.

## Kept out

**Generated output**
- `engine/`, `engine-dev/`: engine copies (`make_engine.py` makes them).
- `runs/`: builds, measurements and logs.
- `steps/`, `steps-hold/`, `steps-keep/`, `steps-r4/`, `steps-r5/`: STEP files sent for the Fusion checks.
- `out/`: scratch, logs, edge diffs, extras, and the patch history (`patch*.py`, `engine-r*-*.py`, `design_snap_v*.py`,
  `engine-rebuild_patches-r5.diff`).
- `lettering/out/`: masks, text tools, trial STEP files, pictures.
- `__pycache__/` folders.
- Outside this folder, `feature-rebuild/design-snap-input/`: the design files, lite lists and lettering masks written
  for the feature route. All of it is made from the test models.

**Records about the test models** (kept locally)
- `RESULTS.md`: the full record, part by part, Fusion checks included. `README.md` sums it up.
- `NOTES.md`: the working index of this folder.
- `lettering/RESULTS.md`, `lettering/FORMAT-results.md`: the lettering found on the test parts.

**Local helpers**
- `run_pilots.sh`, `measure_runs.sh`: hard-coded local paths. `run_parts.py` does the same job with arguments.
- `hypothesis.py`: checks one test model's dimensions.
- `export_lite.py`: the first lite format, replaced by `export_extras.py`.

## What the code needs from outside this folder

- **The engine:** `flatface/` and its top-level modules, which `make_engine.py` copies.
- **`fusion-test-pack/scripts`** (`pack_diag.py`, `cad_picks.py`, `edge_diff.py`):
  - `fast_edge_diff.py` and `export_extras.py` take its folder as an argument.
  - `run_parts.py`, `rediff.py`, `warm_check.py` and `export_extras_all.py` look three folders up
    (`release/fusion-test-pack/scripts` in the working tree) unless `FLATFACE_PACK_SCRIPTS` names it.
- **The feature route's numbering:** its STL reader (`frlib.read_stl`) and face order (`surfaces.classify`). The
  lettering masks follow them, and `lettering/detect_all.py` reads a feature-route parts list.
- **The project's Python environment:** Python 3.12 with OCP, trimesh, numpy and scipy; matplotlib for the pictures.
