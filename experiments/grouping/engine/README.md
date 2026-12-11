# Merge smooth facet patches: engine merge kit

The grouping pass (v3, Fusion-checked) as an opt-in post-pass of the rebuild, **off by default**. Prepared
2026-12-10 for Demeshify v0.6.0.

**Merged into the live tree on 2026-12-10 at 13:27**, with the time fix below at 13:35. The backup, `grouping.diff`
and how to undo are in `release/v0.6.0-prep/backup-live-before-grouping/`; the checks are in `merge-check/`.

## What it adds

- `flatface/grouping/` (12 modules, about 3,900 lines):
  - `merge.py`: the entry, `merge_smooth_patches(shape, vertices, triangles, deadline)`, returning the merged shape
    and a report stage;
  - `margins.py`: surface margins;
  - the pass itself, generated from the experiment folder by `build_package.py` (imports made relative).

  It needs only what the release already bundles: numpy, SciPy, VTK (its cell locator) and OCP.
- **`flatface/rebuild.py`:**
  - `--merge-smooth-patches`, which is absent from the options unless given, so `report.json` is unchanged by
    default;
  - option validation;
  - `_merge_smooth_patches()`. It runs after the final check has accepted a solid from the STL-surface route or the
    splice. It reads that STEP back (as the grouping experiments did), merges, and puts the merged solid through the
    same `check()`: write, reopen, validity, deviation. A merged solid that fails stays out, with the reason in the
    report.
  - **Time.** The merge starts only if the time left covers 0.08 s per face of the solid it starts from (v3 needed
    at most 0.075 s), plus the engine's own allowance for the final check after it (0.006 s per STL triangle, at
    least 30 s). Otherwise the report says how much time it needed and asks for a higher limit.

    The deadline is checked during the pass, before assembly, before the surface margins, and again before the
    merged solid's final check. Past it, `GroupingTimeUp` keeps the solid from before. This matters because the
    desktop app stops a worker at its time limit.

    The first version estimated per STL triangle instead. That kept the merge from parts with many triangles and
    few facets (the arm: 52,876 triangles, 4 s of merging), and from mid-size parts whenever the rebuild ran slower.
- `flatface_rebuild_panel.py`: the checkbox "Merge smooth facet patches (experimental)", off, with a hint (Fusion
  caveat; big parts can need a higher time limit). The option is passed only when ticked.
- `flatface_rebuild_report.py`: the report section and an options line in `validation.txt`.
- `tests/test_grouping.py`: 5 tests on a synthetic box with a smooth "pillow" top (no model data), about 35 s:
  - off equals default;
  - the pillow becomes one face (394 -> 6);
  - with too little time left, the result is exactly the default;
  - the crease fix below;
  - the CLI flag.

## Merging

```
python -I release/face-reduction/experiments/grouping/engine/apply_hook.py . --check
python -I release/face-reduction/experiments/grouping/engine/apply_hook.py .
```

How the script edits:
- It makes small edits at anchor lines, each of which must occur exactly once. Edits others made to the same files
  stay.
- A missing or doubled anchor stops it before anything is written.
- It keeps each file's own line ends (the project's files are CRLF) and refuses a second run.

## After merging

1. The project's tests, `tests/test_grouping.py` included.
2. The STL-surface parts: `check_parts.py <copy of the engine from just before the merge> <project root> <out dir>
   --off-for <parts>`. Runs go one at a time, each waiting for free commit memory.
   - **Before against off** (the parts named): the STEP must be identical byte for byte once the time in FILE_NAME is
     blanked (two runs of the same part always differ there), with the same result figures.
   - **On** (every part): its reduction set beside v3's. The default output itself has moved since v0.5.16 (the
     noise fixes), so close, not equal.

## The rules (constants in `grouping_pass.py`; values as checked in Fusion)

- `TANGENT_DEG` 6, `DESIGN_MIN_MM2` 10: no new face tangent to a kept design face (plane, cylinder, cone, sphere or
  torus of at least 10 mm2 that is not facet material).
- `KINK_DEG` 150: a face folding back more than this along a knot line is refused (or cut in two and tried again).
- `CREASE_REPORT_DEG` 4: creases above this are counted as faces Fusion will split off (`fusion_split_estimate`).
- `PLANE_SNAP_MM` 1e-6: a fit flat to this becomes an exact plane.
- `EXTEND_MM` 1 (`margins.py`): the surface margins.
- The 5 um vertex check, the 1.5 x chord error (at least 10 um) surface check, normals, area, borders and validity,
  as in the experiments.

## Switches that stay off (each changes results that Fusion was checked on)

| switch | what it does | state |
|---|---|---|
| `ONE_SPLIT_PER_TURN` | one border run per sharp boundary turn, not one per vertex the windowed turning marks | **recommended next.** The pillow's face loses its 4 creases (expected Fusion splits 8 -> 0, 12 -> 4 edges). v3 cuts a one-edge piece either side of every sharp corner, which likely accounts for many of Fusion's extra faces on real parts. Needs the 19 parts and a Fusion check. |
| `SNAP_CORNERS` | move each corner to the sharpest local turn within two vertices | made no difference on the pillow |
| `RELAX_BLENDS` (+ `BLEND_MAX_RADIUS` 5) | let a new face be tangent to a kept blend of radius at most 5 mm | gained 11 triangles on the trigger; its tip folds anyway |
| `STRIP_LAYOUT`, `SPLIT_TO_CORNER` | corners at rail switches; fold cuts towards real corners | made the trigger worse |

## In Fusion (from the experiments' Fusion checks)

The new faces are fixed geometry: offsetting them fails, deleting some works, and deleting a wall face between two
parallel planes can leave a wrong body without an error. The report lists those wall faces
(`stages.grouping.wall_faces`) and warns. Fusion splits some new faces along creases on import, which the report
estimates.
