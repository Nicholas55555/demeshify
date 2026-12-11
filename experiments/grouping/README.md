# Grouping pass: research prototype

Turns the smooth patches of STL facets that the STL-surface route leaves (blends it could not recognise, free-form
walls) into single faces with exact borders:
- a neighbouring analytic face grown over the patch; or
- one B-spline whose four sides are curves lying on the neighbouring faces.

The engine version ships in `flatface/grouping/`. It is the setting "Merge smooth facet patches (experimental)",
off by default (`--merge-smooth-patches` on the command line). This folder is the research behind it: the prototype,
the tools that measured it, and the record.

## Contents

- **The pass:** `grouping_pass.py` (patches, borders, junctions, fits, re-trims, refusals), `freeform.py` (the
  four-sided B-spline face fit), `curves.py` (border curves on one or two surfaces), `surgery.py` (building and
  re-trimming faces, assembly), `split.py` (cutting patches into discs), `regions.py` (grouping facets into patches),
  `patchdata.py` (a patch's STL points), `brep_index.py` (faces, edges and neighbours of a solid), `process.py`
  (corner choice). `fits.py` (analytic fits) is not used by the pass any more.
- **Running it:**
  - `run_part.py <step> <reports root> <out.step>` runs one part; `--set NAME=VALUE` changes a constant of
    `grouping_pass.py`, and `--part` names the part when the file is not named after it.
  - `run_parts.sh`, `build_v3.sh` and `run_hybrid.sh` run lists of parts.
- **Measuring:**
  - `measure.py`: faces, validity, gaps, slivers, STL vertex distances;
  - `summarize.py`, `summarize_pass.py`: tables;
  - `new_slivers.py`: where each sliver came from;
  - `c0_lines.py`: creases along knot lines, which Fusion splits faces at;
  - `face_vs_mesh.py`, `fold_map.py`, `patch_census.py`, `hybrid_report.py`.
- **For the Fusion checks:**
  - `faces_for_fusion.py`: the new faces, each with a point and area;
  - `index_fusion.py`, `fusion_lists.py`: expected splits and delete-risk walls;
  - `package_fusion.py`;
  - `extend_faces.py`: surface margins;
  - `bicubic_new.py`: plain C2 bicubic refits, which needs `../bicubic/bicubic_step.py`.
- **Debugging:** `render.py`, `show_patches.py`, `survey.py`, `try_patch.py`, `debug_borders.py`, `debug_wires.py`.
- **Merging into the engine** (`engine/`): `README.md`, `build_package.py` (the prototype as the package, imports
  made relative), `apply_hook.py` (the edits to the app), `check_parts.py` (before / off / on over the test parts), and for a merge the engine's final check sets aside, `why_set_aside.py` (merges again and lists the kernel's faults) and `pair_detail.py` (where two flagged faces cross); for a route that calls the pass on its own solid, `caller_check.py` (its chord estimate, the new faces' knot lines and edges, the engine's check, OpenCascade fillets beside the new faces).
- **The record:** `RESULTS.md`. It covers the method, every run and Fusion check, what failed and why, and what it
  would take to go further.

## Running

Use the project's Python with `-I`. The tools read STEP files written by the engine, and each part's STL path from
that run's `report.json`. Every STL is opened as numbers only (trimesh, no processing).

## Data

No model data is kept here: no STL, STEP, or file made from one. The test parts were downloaded models, used only
locally. `RESULTS.md` names them and quotes figures measured on them (face counts, distances, a few points).
