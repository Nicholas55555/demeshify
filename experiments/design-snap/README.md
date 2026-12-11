# Design-intent snapping (experimental)

Not part of the app in v0.6.0. This is research code that runs on its own copy of the engine, built by
`make_engine.py`. The app and the repository's engine are not changed.

## What it does

An STL of a CAD part holds its design to a few nanometres (its coordinates are float32). The engine fits each surface
on its own, so directions, sizes and positions come out a little off their design values. Surfaces designed to share
an axis, a size or a tangency then do not quite share it. The pass runs after recognition, before any edge is drawn:

1. **Directions.** Axes and flat-face families within 3e-4 rad of a world axis, a round angle or each other are made
   exactly that.
2. **Refit.** Each surface is fitted again with its direction held: Huber weights first, then Tukey's biweight, so
   vertices of a neighbouring feature that a patch took in drop out.
3. **Relations, within 3 um:**
   - the same surface drawn twice;
   - coaxial axes;
   - tangency where two surfaces meet;
   - round values of radii, positions and angles, on metric and inch grids;
   - equal radii.

   A relation is kept only if every STL vertex of every surface it touches stays within 3 um, and no surface's spread
   grows more than 3 times.
4. **Junctions as before (keep mode).** The engine draws its junctions as it does without the pass, on the snapped
   values. Surfaces at tangent junctions, and beside the corners the engine solves, keep their fitted values:
   Fusion edits break when those are made exact.
5. **Never worse.** Each tier is drawn without and with the pass. The snapped solid is kept only if it has no more
   facets and, with as many, no more gap edges.

With `FLATFACE_DESIGN_SNAP=0` the engine copy builds exactly as the engine it was made from: every change is gated by
the switches below.

## Results (round 5, the 19 STL-surface test parts)

- No part is worse than v0.5.16 in facets or gap edges.
  - Six parts have fewer facets, 52 in all.
  - Three keep the drawing without the pass, identical to v0.5.16 edge for edge.
- Every part is valid. The largest STL vertex distance is the same or smaller, and the volume is within 0.004 mm3.
- A part takes 1.2 to 2.2 times as long to build.
- A part comes out byte-identical whether a fresh process or a warm helper builds it (`warm_check.py`).
- **Fusion:**
  - On the four pilot parts, every edit check gives the same result as v0.5.16.
  - Spot checks on three more parts behave as v0.5.16.
  - One case is open (below).
- The faces it saves are few. Its main use is exact design surfaces for the feature-rebuild route
  (`export_design.py`, `export_extras.py`).

## Open: the washer

One spot check gives a new, silently wrong result. On a washer, offsetting the outer cylinder by -0.2 mm fails
cleanly with v0.5.16. With the pass it succeeds, but with an uneven shrink: -22.4 mm3, 0.2 mm on some sides and up to
1.6 mm on others.
- The cylinder keeps its fitted radius. What changed is that it and its two chamfer cones are now exactly coaxial.
- Its neighbours are the cones and two sliver planes, with no facets, so a "no snap beside facets" rule does not catch
  it.
- No rule is known yet that would catch it. The feature-rebuild route gets this edit right.

## Run it on one part

In the project's Python environment, from the repository root:

```
python -I experiments/design-snap/make_engine.py . ../ds-engine
python -I experiments/design-snap/build_one.py ../ds-engine part.stl part-snapped.step
```

- `make_engine.py` copies the engine (`flatface/` and its top-level modules) to a new folder. It adds
  `patch/design_snap.py` and applies `patch/rebuild_patches.diff`, the pass's hooks in `rebuild_patches.py`.
  - The diff was made against v0.5.16 and applies to v0.6.0's noise fixes too.
  - A hunk that does not apply stops it, named, and nothing is left behind.
- `build_one.py` builds the part in process. It prints the build's facts and the pass's summary: the relations kept,
  the largest move, and whether the snapped drawing was kept. Set `FLATFACE_DESIGN_SNAP=0` to build without the pass.
- **The whole pipeline, as the app runs a part:** in `../ds-engine`, run
  `python -I scripts/Benchmark-Rebuild.py part.stl --output out --jobs 1`. Set
  `FLATFACE_DESIGN_SNAP_REPORT=report.json` for the pass's full report: every relation tried, kept or refused, and why.
- **The snapped surfaces for other routes:** `python -I experiments/design-snap/export_design.py ../ds-engine part.stl
  part-design.json` (`DESIGN_FILE_FORMAT.md`). `export_extras.py` writes the lighter lists (`LITE_FORMAT.md`).

**Switches** (all on by default):
- `FLATFACE_DESIGN_SNAP`: the pass.
- `FLATFACE_DESIGN_KEEP`: keep mode. 0 draws junctions afresh from the snapped values, which breaks Fusion edits at
  tangent corners.
- `FLATFACE_DESIGN_TANGENT_FIT`: tangent junctions keep fitted values.
- `FLATFACE_DESIGN_NEVER_WORSE`: the facet comparison.

## Lettering

`lettering/` finds engraved or embossed text on a flat face from the STL alone, and writes a mask for the feature
route. The route drops the text's surfaces, carves the part with the face running on across the text, and puts the
text back, by splicing v0.5.16 in or by cutting exact text solids. See `lettering/README.md`.

## Files

`FILES.md` lists what is code and what is generated output. The repository gets the code and the format notes only.
