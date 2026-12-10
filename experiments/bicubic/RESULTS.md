# Blend faces as Fusion writes them: plain C2 bicubic B-splines

December 9, 2026. A post-process for any STEP, separate from the engine (`flatface/` is untouched). It runs with
the project's `.build-venv` Python (`-I`).

## Why

Fusion deletes and edits a fillet only when it recognises it.
- **Fusion's own fillets**, round-tripped through STEP, are plain C2 bicubic B-splines: 12 x 6 poles for the r 2
  crossing on left magazine front, single interior knots. They are up to 4 um off the true rolling ball, with
  edges up to 4 um tolerant, and they delete.
- **OpenCascade's** are rational B-splines of degree 2 x 12-14, just as accurate. Fusion did not recognise them.
- **Refitted as plain bicubics** (same shape within 1.4 um), the same corner model deleted like Fusion's own: r 2
  one side +3.911 (native +3.868), all r 2 +7.684 (native +7.804), r 2 + r 1 +12.905 (native +12.993).

Records: `../a-refillet/RESULTS.md` step 4, `../a-refillet/fusion/FUSION_CHECK.md` step 4.

## The module: `bicubic_step.py`

```
python -I bicubic_step.py <in.step> <out.step> [--tolerance 1e-3] [--report out.json]
python -I run_folder.py <in folder> <out folder> [--tolerance 1e-3]     (every STEP in a folder, with a summary)
```

As a library: `refit_shape(shape, tolerance) -> (shape, report)`; `refit_step(in_path, out_path, tolerance) -> report`.

For every B-spline face that is rational or of a degree above 3:
1. **Fit.** It samples the surface on a grid of its own parameters over the face, and a little beyond. It fits a
   non-rational C2 bicubic through the grid at evenly spaced parameters, then scales the knots back onto the old
   range. The grid gets finer (9 to 65 a side) until the new surface is within the tolerance of the old one in
   space. That is checked parameter by parameter first, then by projection where the parameters disagree.
   OpenCascade's fillet surfaces are unevenly parameterised along the spine.
2. **Swap.** It puts the new surface into the face in place, keeping the edges' 3D curves. Each edge gets its curve
   on the face: the old one where the two surfaces agree parameter by parameter, else by projection. Each edge's
   tolerance is then set to what it needs.
3. **Seams and points.**
   - A face closed on itself (a seam) gets a surface over exactly that turn. Its first and last rows of poles
     become one (their mean), so its two sides are the same curve.
   - A degenerate edge (a side of the face shrunk to one point, as at a sphere's pole) gets that side's row of
     poles all on the point.
   - Such faces always keep their edges' curves. Projecting onto a closed surface that is not periodic can put a
     seam's curve on the wrong side of the turn.
4. **Keep the face as it was** when:
   - no grid reaches the tolerance;
   - the face is invalid;
   - its normal turned over;
   - an edge would end up looser than the larger of what it had and 2 x tolerance, by more than the tolerance;
   - a seam or degenerate edge is not along a side of the face.
5. **Check the whole shape.** It must stay valid, with its volume within 2 x (area refitted) x tolerance of the
   old. Otherwise the original shape comes back unchanged. The written file is read back and checked.
   - The volume is integrated adaptively to 1e-9. OpenCascade's default rule is about 4 mm3 off on a 6,300 mm3
     rational torus, more than a refit changes it.

Every candidate face's outcome is in the report: why it was kept, or the distance and edge tolerances before and
after. Surfaces of revolution, offset surfaces and analytic faces are not touched.

## Tests

| input | faces | refitted | largest distance | edge tolerance after | volume change | time |
|---|---|---|---|---|---|---|
| `../a-refillet/fusion/occ-local-corner.step` (OpenCascade's corner model) | 21 | 7 of 7 | 0.49 um | 0.28 um | -0.0004 mm3 | 8.4 s |
| `../a-refillet/fusion/tori2.step` (whole part, step 3 variant B) | 149 | 5 of 5 | 0.49 um | as before (1.5 / 3.4 um at the r 1 torus and a v0.5.16 pipe) | -0.0017 mm3 | 8.6 s |
| `../feature-rebuild/left_magazine_front/left_magazine_front-features.step` | 100 | 7 of 7 | 0.98 um | 0.15 um | +0.0009 mm3 | 2.7 s |

All are valid and read back as one solid with the same face count. The feature-rebuild output is in `examples/`
(SHA-256 55fb6163...), with its report.

**Seams and points** (`tests/make_cases.py`: OpenCascade's NURBS conversion of each part, which makes the curved
faces rational and periodic):

| test part | the face | refitted to | within | edges after | volume |
|---|---|---|---|---|---|
| sphere R 10 | closed one way, a point at each pole | 58 x 32 | 0.34 um | 0.17 um | 4,188.7912 mm3 (exact 4,188.7902) |
| torus R 20 r 4 | closed both ways | 61 x 55 | 0.52 um | 0.81 um | 6,316.5484 mm3 (exact 6,316.5468) |
| cylinder with an r 2 ring fillet | side and fillet each closed one way | 58 x 4, 58 x 8 | 0.30 um | 0.39 um | +0.0006 mm3 |
| dome from a B-spline profile | closed one way, a point at the top | 58 x 9 | 0.41 um | 0.47 um | +0.0012 mm3 |

**Two traps found on the way:**
- **A seam's curves get swapped.** `BRep_Tool.CurveOnSurface` turns the edge round when the face is reversed in its
  shell; `BRep_Builder.UpdateEdge` does not. Read a seam's two curves through a reversed face and write them back,
  and they swap: the face is then unorientable. So the module reads them through the face turned forward.
- **An edge that was already loose.** On the feature-rebuild worker's trigger try (`../feature-rebuild/out/trig2-
  occ.step`), an edge at the tip was 19 um tolerant before the refit and lies 49 um off its own surface. The check
  is per edge, so that edge staying at 19 um no longer stops its face being refitted: all 3 faces refit.

## v0.5.16's own B-spline faces (`v0.5.16/`, `summary.md`)

Only 3 of the 19 real parts have such faces: 5 faces, all the engine's rolling-ball pipes (rational, degree 3 x 2,
53 or 166 x 5 poles).
- All 5 refitted as bicubics of 5 x 8 or 11 x 8 poles, within 0.33 um.
- Every edge tolerance is unchanged.
- All files are valid and read back with the same face count.

| file | refitted | SHA-256 |
|---|---|---|
| `015-left_magazine_front-bicubic.step` | 1 | 336de4ff... |
| `016-left_magazine_rear-bicubic.step` | 2 | 18504335... |
| `017-Left_magazine-bicubic.step` | 2 | ad948c7e... |

Volume changes and the rest are in `summary.md` and each file's report.

The other 16 parts have no rational or high-degree B-spline face; the trigger's two faces are surfaces of
revolution, not B-splines. What makes v0.5.16 heavy is its flat facets, which this module does not touch.

## Not done

- **No Fusion check yet of a refitted face with a seam or a point.** Fusion's own closed blends are probably
  periodic; these are closed but not periodic.
- **Fusion's crossing face puts more poles across the fillet than along it** (12 x 6). The refit follows the old
  parameters (8 x 39 to 53 for OpenCascade's crossing). Fusion accepted that, so it was left as it is.
