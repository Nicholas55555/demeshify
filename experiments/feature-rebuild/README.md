# Feature rebuild (experimental)

An experimental route that rebuilds a mesh part as a feature solid: its design surfaces, a sharp solid carved from
them, and the blends (fillets and chamfers) put back on top. Where it works, a part comes out with about one CAD face
per design face and per blend, and a list of the blends that Fusion 360 can replay as its own editable fillets.

It is research code, not part of the FlatFace app. It needs the app's own STEP for the same STL (made with the
STL-surface route, "v0.5.16" below) as a starting point. Whenever the result fails its check against the STL, that
STEP stays the part's output.

## How it works

1. **Design surfaces** (`sharp.py`, `surfaces.py`, `geom.py`).
   - The planes, cylinders, cones and tori of the v0.5.16 STEP are snapped to round values (directions, offsets,
     radii), then cleaned up for coaxial and tangent surfaces.
   - Cylinders the STEP left as rows of facets are recognised (`facet_cylinders`); slivers whose tilt is float32
     noise are snapped back to their flat.
   - Optional imports: the design-snap pass's files (`design_file`, `design_lite`), extra surfaces (`surfaces`), and
     blends to carve (`carved_blends`, below).
2. **Sharp solid by carving** (`sharp.py`; `blocks.py` and `blocks2.py` for large parts).
   - Every design surface, extended through the part's box, cuts it into cells. A cell is kept where the STL's winding
     number says material.
   - A second pass (the zone pass) decides cells near blends by the design corner, not the STL's round.
   - Large parts are carved as a grid of blocks in parallel worker processes. Walls are placed away from blends, and
     units whose shared walls disagree are merged and carved again.
   - Each unit is repaired: shells are sewn, duplicate faces peeled off (each checked to lie on a kept face), and a
     failed carve is retried with a fuzzy splitter.
   - The units are joined by sewing, or by a boolean fuse, in a child process.
3. **Blend fit** (`blendfit.py`, `blendfit_par.py`, `fastspine.py`): a rolling-ball radius, or chamfer setbacks, is
   fitted per sharp edge to the STL vertices near it.
4. **Blend features** (`features_auto.py`): fits grouped by radius into features, plus the rounds v0.5.16 already
   recognised and per-part extras.
5. **Blends put back** (`refillet.py`): OpenCascade MakeFillet/MakeChamfer, feature by feature. A feature that
   fails as a whole is retried edge by edge.
6. **Post** (`post.py`, `toanalytic.py`, `checkpart.py`):
   - B-spline blend faces are rewritten as cylinders or tori where they lie within 0.2 um;
   - an optional bicubic refit runs (`../bicubic/bicubic_step.py` when present);
   - the blend list (JSON) and face list are written;
   - the result is checked against the STL. Every STL vertex must lie within 5 um, with no surface misses, a valid
     solid, and the same body count.
7. **Splice** (`hybrid.py`, `splice.py`): when the check fails, v0.5.16's faces are put back in boxes around the
   misses. The result counts only with at least 10 % fewer faces than v0.5.16.
8. **Carved blends** (`carve_blends.py`): blends OpenCascade refused are turned into design surfaces and carved in
   a second run:
   - fillets as cylinders between planes, tori round a hole or boss rim, cylinders along a cylinder;
   - chamfers as planes;
   - three-fillet corners as spheres.

## Results on the 19 test parts

The test set is 19 downloaded 3D-print models (a crossbow magazine set and small brackets). Five parts pass the
check:

| part | faces | v0.5.16 faces | largest STL vertex distance |
|---|---|---|---|
| 010 Picatinny rail | 59 | 60 | 0.3 um |
| 011 Picatinny rail, long | 72 | 92 | 1.1 um |
| 015 left magazine front | 100 | 1,926 | 4.0 um |
| 022 right magazine front | 107 | 1,993 | 3.9 um |
| 027 washer | 10 | 147 | 4.9 um |

- Over the 19 parts: 22,114 faces against v0.5.16's 25,984.
- On left magazine front, Fusion 360 replayed the blend list as its own fillets on the sharp STEP: 6 of 6 healthy
  features, with radius changes and suppression working.

The other 14 parts fall back to v0.5.16. The reasons, per part, are in `RESULTS.md`:
- blends OpenCascade refuses;
- curved patches no surface list holds;
- too many design surfaces (lettering);
- memory on the largest parts.

## Running one part

Requirements:
- Python 3.12 with `cadquery-ocp` 7.9.3 (OpenCascade), `numpy`, `scipy` and `vtk`;
- optional: `../bicubic/` (the bicubic refit, shipped next to this folder), which needs only `cadquery-ocp` and
  `numpy`. Without it, `post.py` skips the refit and keeps the analytic file;
- Windows: `batch.py`'s memory guard reads process memory through the Windows API.

1. Convert the STL with the FlatFace app's STL-surface route to get its v0.5.16 STEP.
2. Write a parts list (see `examples/parts.example.json`): name, STL, the v0.5.16 STEP, and an optional config.
3. From the folder relative config paths should resolve against, run:

   ```
   python -I batch.py parts.json out --only my-part
   ```

   Then, for parts that failed the check, the splice:

   ```
   python -I hybrid.py out parts.json
   ```

   Stages run with `FEATURE_PY` if set, else this Python. `--mem-gb` caps any one stage's memory (default 8);
   `--jobs` runs parts in parallel.
4. Each part's folder in `out/` holds:
   - `<name>.step` (the output: the feature rebuild when it passed, else v0.5.16's file);
   - `features.step`, `blends.json` (the blend list), `faces.json`, `check.json`, `log.txt`.

The single stages can also run alone; each script's docstring gives its usage:
- `sharp.py <v0.5.16 step> <stl> <prefix> [config.json]`;
- `blendfit.py`, `features_auto.py`, `refillet.py`, `post.py`.

Main config keys:
- `block_size` (mm; block mode for large parts), `block_jobs`, `block_walls: "consistent"`;
- `fit_jobs`;
- `design_file`, `design_lite` (design-snap pass files);
- `surfaces`, `drop`, `min_design_radius`;
- `carved_blends`, `lettering` (a design-snap lettering mask).

## Known limits

- **Blends OpenCascade refuses.** Fillet chains through sharp corners, fillets that consume a whole face, and small
  rounds next to holes are refused or built only in part, and a part with any unbuilt blend fails the check.
  Carving refused blends helps where it works: slide block's R2 region went from 0.278 to 0.027 mm. But:
  - chamfer cones made the splitter fail in every block they crossed, so they are off (`CONES = False`);
  - tori can drive a block past its memory limit, so such a unit is carved again without them;
  - the full run with carved blends (C3) has not been made yet.
- **Surfaces no list holds.** Rounded patches drawn as tilted facet fans need recognisers. One was added for fans
  whose axis is a direction the part already has.
- **Large parts.** The Magazine bodies split into about 630 blocks. The main process holds every unit's solid and
  went past 12 GB, so they have not been carved yet. The lettering run on them ran the whole machine out of commit
  memory ("the paging file is too small", with a 6.9 GB page file on a 31 GB machine). Before it is tried again, the
  main process should hold unit files instead of solids, or the blocks should be bigger.
- **Lettering.** Engraved text is masked with the design-snap pass's masks: its faces are dropped, its triangles count
  as covered, and the splice puts it back from v0.5.16. Not yet run through.
- **OpenCascade:**
  - native crashes in the boolean join for some unit orders (contained by a child process and a retry);
  - two-shape boolean constructors build at once, so the code always builds once and non-destructively.
- **Windows only** for the memory guard (`batch.py`), and some scripts assume the original package layout.
- **Fusion editing.** The blend list carries the editability; OpenCascade's own fillet surfaces do not delete as
  cleanly in Fusion. A bicubic refit of B-spline blend faces trades one Fusion delete against another (left magazine
  front, see `RESULTS.md`).

## Files

`REPO_FILES.md` lists what belongs in the repository (code and small configs) and what is generated output that
stays out.
