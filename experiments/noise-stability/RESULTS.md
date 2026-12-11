# Noise stability: the engine's results under float32-level input noise

Worker session "corner-solver", started 2026-12-09 22:19 on the original session's assignment (user: "Yes, assign it").
Engine copies only; `flatface/` is untouched and nothing is committed.

| What | Where |
|---|---|
| Fixed engine (v0.5.17-dev + this work) | `engine/` (diff against `engine-base/`, which is v0.5.17-dev as copied on 2026-12-09 22:30) |
| New module | `engine/flatface/noise.py` |
| Synthetic tests (8, 0.3 s) | `engine/tests/test_noise_stability.py` (a copy without the noise-model tests in `engine-base/tests/` fails 4 of 4) |
| Jittered inputs | `inputs/jitter/<part>-v{1,2,3}.stl` (per value) and `-j{1,2,3}.stl` (per vertex), 162 files, made by `scripts/jitter_stl.py` |
| Recognition-level checks (seconds per part) | `scripts/part_check.sh`, `scripts/parts_summary.sh`; results `out/parts/`, `out/small-summary.txt` |
| Engine runs for the slot | `scripts/run_slot.sh` (steps 1-10), results in `out/full/`, table by `scripts/stability_table.py` |
| Diff | `engine-noise.diff` (engine-base -> engine) |

## The noise

- A binary STL holds each coordinate as a float32: up to half a step (2^-17 mm = 7.6 nm near 100 mm, 15 nm above
  128 mm) off the design. The 3MFs of the same exports print `trunc(float32(x * 1e6))`, about one step more.
- **The 3MF's noise is a function of each float32 value**, so equal coordinates stay equal. Every corner of a face
  square to an axis shares that coordinate exactly in both files, and such a face's normal is exactly the axis.
- Two jitter modes, both one float32 step per coordinate:
  - **per value (`-v`)**: each distinct value moves one way, everywhere. This is the realistic model: what the
    STL/3MF pairs show, and what a re-export of the same design gives;
  - **per vertex (`-j`)**: each vertex's coordinates move independently. A stress test that also breaks the exact
    equalities (an axis-square face is no longer exactly square), so no real export does this.

## What flips, and why

Found from recognition and flat grouping alone (seconds per part), before any engine run:

1. **Slivers against the 0.06 degree flatness line.** A triangle's normal turns by noise/h about its longest edge, h
   being its height over that edge. `scripts/census.py` counts, at a 4-step noise bound, from 0 (pikatinirail) to
   4,193 (washer) triangles per part whose normal can turn past 0.06 degrees. Three functions group flats with that
   test:
   - `converter._face_normals_and_groups`: the STL-surface route's flat faces (and the direct planar route). Its
     post-check also drops a whole region when any one member is 0.06 degrees off the fitted normal;
   - `rebuild_patches._more_flat_groups`;
   - `rebuild_recognise.planar_regions`, and through it every recognised plane.

   A sliver left out of its flat becomes a face of its own, 100 mm long and 1 um wide (`needle_box` in the tests),
   and splits the flat's outline. In recognition it becomes a plane of its own, its normal noise, which local carving
   then cuts with.
2. **Magazine_lock's R 11.1 cylinder is a seed-order flip, not a sliver.**
   - Its 45 degree flat (2 triangles 1.56 mm high) and one strip of each R1 fillet beside it fit an R 11.1 cylinder.
     The R1 fillets fit their own cylinders too, and both candidates pass every test, in all five copies
     (`scripts/trace_cylinder_seed.py`).
   - `find_cylinders` tries seeds by the smaller region's area. The fillet strips are equal by design (1.4123 against
     1.4122 mm2), so float32 noise decides which candidate runs first and takes the strips.
   - When the R 11.1 runs first, the flat becomes a cylinder 26.7 um off and the fillets are cut short. That is
     v0.5.16 from the STL, and recognition of the first per-vertex copy.
3. **`unique_planes` measured offsets from the coordinate origin**: `normal . centre`, with the region's own normal.
   A normal good to 2e-4 (a small flat at about 150 mm) moves that offset by tens of micrometres against a 2 um limit:
   two small faces of one plane become two planes (test `two_small_faces...`).
4. **Local carving cut with unrecognised slivers' own planes** (`rebuild_repair._tools_in_box`): planes whose
   direction is noise.
5. **The 30 degree normal checks** in `faces_on_cylinder` and `_claim`: a needle's normal can turn by tens of degrees.
6. **Checked and ruled out: the reopened-STEP volume check's integration.** `volume_exact._volume` uses OpenCascade's
   default integration. On cylinders cut at a slant (ellipse edges, as pikatinirail_lang has) it is 5e-7 mm3 off and
   the STEP trip changes it by 2e-10 mm3 (`scripts/volume_integration_check.py`), against a margin of 1e-6 of the
   volume. So pikatinirail_lang's reopened solid really changed; `scripts/reopen_probe.py` will show which faces
   (slot step 8).

## The fix (engine copy)

### The noise model (`noise.py`)

- **Per coordinate:** each coordinate x is good to 2 x |x| x 2^-23. That is at least 1.5 float32 steps (the STL's
  rounding plus a re-export's or 3MF's), and smooth across powers of two.
- **Per triangle:** a corner is good, along the triangle's normal, to the sum of its coordinates' bounds weighted by
  the normal. A triangle's corners are good to the worst of its three (`noise`). Its normal can turn by up to
  `turn` = 2 x noise / h about its longest edge, and 2 x noise / L the other way.
  - A face square to an axis near the origin is quiet even on a large part.
  - A first model (4 steps at the part's largest coordinate, for every vertex and direction) was up to 18 times
    looser, and created flips of its own (below).
- **Exact normals** (`turn` 0):
  - when the three corners share one coordinate exactly (a face square to an axis);
  - when a neighbouring triangle's normal agrees to 1e-10 rad. Independent rounding never does that: the two lie in
    one plane in the stored values (extrusions, symmetric designs), and an export that keeps equal values equal
    keeps that plane.
- **Fragile triangles:** only those whose `turn` exceeds half the 0.06 degree limit (`FRAGILE_SHARE`) are judged by
  `lies_flat`. Their lean against the reference is split along and across the longest edge, each part reduced by
  what noise explains there, and the rest compared with the limit plus the reference's own noise (`slack_of`). Every
  other triangle keeps the plain angle test exactly.
- **Region noise** (`outline_noise`, `region_noise`): how far noise can turn a flat region's area-weighted normal,
  e x P / A (e the outline corners' noise, P the outline length). It is 0 for a flat whose outline corners share a
  coordinate exactly, and is cached per mesh.
- **No direction** (`NO_DIRECTION_TAN` = 0.01): a region whose normal noise can exceed this makes no recognised
  plane, and an unrecognised sliver no carving tool. A flat face of such slivers is still made when they lie in one
  plane, as v0.5.16 made it.

### Changes

| Place | Change |
|---|---|
| `converter._face_normals_and_groups`, `rebuild_patches._more_flat_groups`, `rebuild_recognise.planar_regions` | Neighbours join by the plain angle test or, for fragile triangles, `lies_flat`, with a fragile seed's noise as slack. The post-check against the fitted normal does the same, with the region's noise as slack. |
| `rebuild_recognise._region` | Records `noise`; degenerate also beyond `NO_DIRECTION_TAN`. |
| `rebuild_recognise.unique_planes` | A region whose normal noise exceeds half the limit, or moves its offset from the origin by more than 1 um, is matched origin-free: normal within the limit plus fragile noise, and every corner within 2 um (plus what the plane normal's noise makes of the way between centres) of the plane, measured from the plane's own centre. The nearest such plane wins. Candidates are the planes in the neighbouring normal buckets, tested at once. Other regions match as before. |
| `rebuild_recognise.find_cylinders` | Seed pairs whose areas differ 5-fold or more (`DOMINANT_AREA_RATIO`) are tried after all even pairs; neighbour links keep every gentle crease. |
| `faces_on_cylinder`, `_claim` | A triangle whose normal noise can exceed 14 degrees is judged by its corners alone. |
| `rebuild_repair._tools_in_box` | Unrecognised slivers without direction give no cutting plane. |

### What did not work, on the way (each found with the recognition-level check)

- **A noise allowance for every triangle** made curved patches flip. Hebelhalter's pairs of 0.3 mm triangles lean
  0.079 degrees; the allowance moved the line onto them. Hence `FRAGILE_SHARE`.
- **The first, loose noise model:**
  - Buckle's 35 um triangles on a curved patch (0.28 degrees apart) flipped;
  - trigger's 1.8 um needle at 0.42 degrees flipped.
  Hence the per-axis model.
- **Without exact companions**, a larger neighbouring face 1.13 degrees away took 46 needles (3 um high) of
  Picatinny Rail v1's 75-triangle face. That group then failed its fitted-normal check, losing both faces. Hence the
  1e-10 corroboration.
- **"No direction, no face"** turned Hebel's exactly planar 87 nm strip into two triangles (+1 face). Hence groups of
  slivers are kept when they lie in one plane.
- **Dropping uneven cylinder seeds outright** cut the links an unevenly tessellated fillet grows through: two real
  fillets were lost on Magazine_body_200mm_2. Hence "try them last".
- **Plane matching by centre distance alone** put 1-triangle regions of gently curved strips on planes their corners
  sit 3.6 um off (Load mechanism, 103 to 64 planes). Hence every corner is checked (103 to 89).

## Recognition-level results: 15 parts under 5,000 triangles

Both engines on each STL, three per-value copies, one per-vertex copy and the 3MF where there is one
(`scripts/parts_summary.sh`). It compares labels, curved surfaces (kind, axis, radius within 1e-4, same triangles),
recognised planes, and the surface route's flat groups. Seconds per part. "Differ" counts copies whose result is not
the STL's; realistic copies are v1-v3 and the 3MF.

| part | fixed vs base on the STL | base: realistic copies that differ | fixed: realistic copies that differ | fixed: per-vertex copy |
|---|---|---|---|---|
| HP OfficeJet tray | same | 0 of 3 | 0 of 3 | agrees |
| i6-30x30n | same | 3 of 3 | 0 of 3 | agrees |
| i6-30x30l | same | 0 of 3 | 0 of 3 | agrees |
| Hebel | 87 nm strip: raw in recognition, not a plane (flat groups the same) | 0 of 3 (its 3MF is another revision) | 0 of 3 | agrees |
| pikatinirail | same | 0 of 4 | 0 of 4 | agrees |
| pikatinirail_lang | same | 0 of 4 | 0 of 4 | agrees |
| Magazine_lock | the 45 degree flat a plane, not an R 11.1 cylinder | 4 of 4 | 0 of 4 | differs (2.7 um strip) |
| Hebelhalter | 3 more sliver triangles in flats; 677 to 673 planes | 2 of 4 | 0 of 4 | agrees |
| Picatinny Rail front | same | 2 of 3 | 2 of 3 | differs |
| Load mechanism | 103 to 89 planes; 1 sliver moved to the flat it lies on | 3 of 3 | 3 of 3 | differs |
| Picatinny Rail rear | same | 0 of 3 | 0 of 3 | agrees |
| Magazine_body_200mm_2 | 2 flats split by a sliver now one; 2 slivers into their flats; 213 to 205 planes | 4 of 4 | 0 of 4 | agrees |
| trigger | 13 more triangles in flats; 3057 to 3047 planes | 3 of 3 | 3 of 3 (1 is the R 3.5053 flip) | differs |
| Picatinny Rail v1 | same | 0 of 3 | 0 of 3 | agrees |
| Buckle | the R 14.146 "cylinder" (a 2.4 mm flat between two 0.1 mm strips) gone, strips to their cylinders | 3 of 3 | 0 of 3 | differs |

So 8 of 15 parts change across realistic copies under v0.5.16's engine, and 3 under the fixed one. The 3 left are
flips that are there in v0.5.16 too and do not involve slivers:

- **Picatinny Rail front:** two well-shaped triangles (0.49 mm high) on a large-radius surface lean 0.0596 degrees,
  0.0004 degrees under the line, which noise of about 0.001 degrees crosses. Any hard angle line has such
  coincidences.
- **Load mechanism:** a free-form profile is fitted as two cylinders (R 1.4256 and 1.7157 in the STL, 1.4386 and
  1.799 in v1). How the triangles split between them follows the seed order and the 0.2 um vertex limit.
- **trigger:** a poor fit (R 3.5053, axis tilted 2e-4) and the true R 3.5 cylinder compete for the same strips;
  whichever seed runs first takes them. Its R 37.31 cylinder's radius also moves by 1.8 um on the same 12 triangles,
  which is not a change.

Fix for the last two, not made: let `find_cylinders` settle competing candidates by fit quality (members, residual)
rather than by seed order.

## Alignment with the feature route's sliver snap (`feature-rebuild/geom.snap_surface`)

The feature-rebuild worker met a related case:
- **The case.** The magazine family (015-017, 022-024) has a 34 um wide floor strip, leaning 0.37 degrees. As a design
  plane it became a tilted cut through every block.
- **Its fix.** A sliver plane's normal may snap up to 0.05 rad (`LOOSE_NORMAL`) to a nice direction if its vertices
  stay within the fit limit.

The two rules answer different questions, and they do not contradict each other.

- **The strip is not float32 noise.** On left magazine front it is triangles 737/738: 79.4 mm long, 34.1 um high.
  - Two corners are at z = 3.8000016 and two at 3.8002193: a 0.22 um step. Float32 noise at z = 3.8 is about 1 nm
    (per-vertex bound 0.95 nm). The step is about 230 times that, an offset in the source export.
  - The two triangles are one exact plane (their normals agree to 1e-10). So this engine, like v0.5.16, keeps them
    as their own 2-triangle flat face: their lean is real.
  - geom.py's comment calls the tilt "float32 noise"; it is a sub-micrometre source offset.
- **The noise rule (here)** asks whether a lean is within what float32 rounding can do (nanometres). It must not merge
  the strip.
- **The snap rule (feature route)** asks whether a plane is within a design tolerance of a nice plane (micrometres).
  It may.
- **At the merge**, both can use one place for each question:
  - "is this noise": `noise.Shapes` (per-vertex bound, exact and corroborated normals);
  - "is this design intent": the snap tolerance.
- **The surface route could adopt the snap for such strips:** a thin flat group whose corners all lie within about
  1 um of an adjacent flat's plane joins that flat. That is one face fewer per magazine part, and one sliver face
  fewer for the kernel.
  - It is a separate face-reduction change (the 0.06 degree line would no longer bind thin groups).
  - It should be tested on its own after these runs, and only on triangles no curved surface claims: finely
    tessellated fillets have first strips within 1 um of their flats.

## Smoke run of the slot pipeline (synthetic part, seconds)

`out/smoke/`: the synthetic chamfer prism of the tests, written as an STL and run through each engine copy's
`Benchmark-Rebuild.py`, then `stability_table.py`. Both complete through the sections route, 9 faces each:

- unchanged engine: 6 planes and 3 cylinders, one of them the wrong cylinder over the flat, 0.0267 mm from the STL;
- fixed engine: 7 planes and 2 cylinders, 0.0031 mm.

That is the same 26.7 um to about 3 um seen on Magazine_lock between its STL and its 3MF.

## Engine runs (2026-12-10 08:10-09:32, 4 jobs, results only)

Runs: `out/full/`; table: `out/final.md` and `out/final.json` (`scripts/stability_table.py`).
- No run reached a time-limit decision (slowest 240 s of 600).
- The unchanged engine reproduces v0.5.16's record on all 27 parts: faces, route, distance and reopen check.
- 3MFs ran through hooked copies (`engine-3mf`, `engine-base-3mf`: the engine copies with `mesh-formats/hook.diff`);
  the plain copies refuse anything but an STL.

### No part worse than v0.5.16

- **27 STLs:** all complete; none has more faces, a larger distance (1 um), another route or a failed reopen check.
  - 10 parts have fewer faces, 304 in all: Magazine_body_200mm_1 5101 -> 4965, Magazine_body 5090 -> 5032, Right
    magazine 1681 -> 1633, Magazine_body_200mm_2 292 -> 274, left magazine rear 501 -> 485, Left magazine
    1538 -> 1523, Right magazine rear 696 -> 691, trigger 2618 -> 2613, Compressed slider 26 -> 24, slide block
    3013 -> 3012.
  - Magazine_lock: 0.0267 -> 0.0034 mm from the STL (the flat is a plane, from the STL itself).
- **28 fixtures:** identical to v0.5.16's record.

### Jittered copies and 3MFs against their STL, under each engine

Realistic copies are the three per-value jitters plus the 3MF where there is one; 88 copies in all. A copy agrees
when outcome, route, faces, reopen check, distance (1 um) and volume (1e-5) equal its STL's.

| | v0.5.16's engine | fixed engine |
|---|---|---|
| realistic copies that agree | 29 of 88 | 44 of 88 (45 with the reopen rule below) |
| parts whose realistic copies all agree | 6 of 27 | 8 of 27 |
| 3MFs that agree (7 same-export pairs) | 2 of 7 | 3 of 7 (4 with the reopen rule) |
| per-vertex stress copy agrees | 2 of 27 | 4 of 27 |

- **Now stable under the fixed engine** (all realistic copies agree): Compressed slider (old engine 32/30/43 faces
  against 26), Magazine_lock (cylinder flip). Magazine_body_200mm_2 agrees on all three jitters; its 3MF is 271
  against 274 (old engine: 300/276/276 and 273 against 292).
- **Closer, not equal:**
  - Magazine_body's 3MF: 18 faces off -> 4;
  - Magazine_body_200mm_1's 3MF: 3 off -> 5;
  - washer: 0 -> 2 of 3 copies;
  - Buckle: 0 -> 2 of 3;
  - trigger: 0 -> 2 of 3.
- **Unchanged instability**, the same faces under both engines (stages this fix does not touch):
  - **STL-surface route, per-patch drawing.** Curved patches given up in some copies: "part of its outline is
    neither an arc about the axis nor a line along the surface", "a gap it would state is too large for a short edge
    beside it", "its outline is not a set of simple loops", "an end meets neither a flat face square to the axis…".
    - arm: recognition identical (16 tori) in every copy, but 6 torus patches fail the outline test in all three
      copies and 2 more are given up beside them, 5,128 triangles faceted: 95 -> about 4,660 faces. Only the exact
      STL values pass.
    - Magazine_body_200mm_1 v3: 130 patches faceted against 35, 6,082 faces.
    - Also left magazine front, Right magazine front, slide block.
  - **Constructed routes' kernel results:** Picatinny Rail rear (route and outcome change), Buckle v3 (local
    carving), Load mechanism v1.
  - **Reopen check:**
    - pikatinirail_lang from its 3MF (below);
    - "the reopened solid has self-intersections or edges too short for the kernel": Picatinny Rail rear v1 under
      both engines; under the fixed engine also Left magazine v1, the one realistic copy where the fixed engine ends
      partial and the old one does not. Left magazine j1 and Picatinny Rail front j1 also end partial under the
      fixed engine.

### pikatinirail_lang: the reopen check refused a correct file

The reopen probe (`scripts/reopen_probe.py`, `out/reopen-engine*/`) found the same under both engines:

- From the STL and all three jitters, reopening changes the volume by about 1e-9 mm3.
- From the 3MF, the in-memory solid measures 8,191.96 mm3 and the reopened STEP 8,047.97 mm3, the STL build's value.
  - One full-ring R 5 cylinder face integrates as 72.38 mm2 in memory and 158.77 mm2 reopened, as in the STL build.
  - Its seam sits at 45.37 degrees instead of 0. The kernel calls the in-memory solid valid, but its parameter domain
    is wrong. The STEP reader works the face out again from its edges and gets it right.
- So the check compared a correct file with a wrong in-memory volume, and the engine fell back to the 176-face
  spliced body.

**The rule** (`engine-3mf-reopen/flatface/rebuild.py`, not yet in `engine/`): when the volumes differ, the reopened
solid is judged by the same tests if its volume is the nearer of the two to the STL's.
- pikatinirail_lang's 3MF then gives 92 faces on the STL surface, like its STL, with a note.
- The STL run is unchanged.
- A file that reopens wrong still fails: its volume moves away from the STL's.

## Follow-up, 2026-12-10 from 09:35: arm's tori, the seam, Left magazine v1

Three more changes in `engine/` (and `engine-3mf/`), each found by tracing one failure to its source.

### arm: the seam's end, not the outline test

- **What the report said, and what happened.** Arm's copies lose 6 torus patches, 95 -> about 4,660 faces. Their
  report blames "part of its outline is neither an arc nor a line", but that is only the last reason recorded.
  - Traced (`engine-debug`, `FLATFACE_DEBUG_GIVEUP`; `out/trace/arm-*-giveup.txt`), copy v1's first give-ups are
    "the kernel did not accept its face", for four tori (bands 0, 2, 4, 6).
  - The outline's "neither" stretches occur in the STL build too, where they are drawn whole on straight edges.
- **The tolerance it really applies** (`scripts/rejected_faces.py`, `check_face.py`, `vertex_gaps.py`;
  `out/trace/arm-v1-refused*`):
  - The face check is BRepCheck's vertex test, InvalidPointOnCurve: a vertex must lie within
    max(vertex tolerance, edge tolerance) of the end of every edge's curve.
  - The seam of the ring runs round the tube, on a circle exactly on the torus. It ends at a vertex of a stretch on
    straight edges that lies 0.186 um off the torus: in the flat face above, 27 um from the tangent line.
  - That vertex's stated gap (0.205 um, from the stretch's edges) is applied to it only once every curved face is
    made. Each face is checked before that, so the test runs against the kernel's default, 1e-7 mm.
- **Why noise trips it** (`FLATFACE_DEBUG_SEAM`; `out/trace/arm-{stl,v1}-seam.txt`):
  - Where a ring's outline has no lines, its seam goes at the first corner, in angle order, that is clear of the
    others.
  - The angles are measured about the stack's axis, and that axis's sign comes from the fit.
  - From the STL, every stack's first corner is an end of the arc: a solved vertex, exactly on the circle.
  - In v1 the sign turns over in some stacks and the angles mirror. In 2 of the 8 stacks the first corner becomes the
    one between two straight-edge stretches: the vertex 0.186 um off the torus.
- **Fix (`hold_seam_end`, rebuild_patches):** where a seam ends a hair from its vertex, the vertex's tolerance covers
  that gap at once, as an oval's ends already do, and the gap joins the vertex's stated gap. This covers both the
  seam round the tube and the slanted seam. A cylinder's straight seam was already covered: its edge tolerance comes
  from curve_gap, which measures at the ends.
- **Result:**
  - arm v1, in memory: 4,658 -> 102 faces, all 16 tori built.
  - The STL gives 95. The 7 left are flat faces giving up corner triangles, 24 against 14 ("a flat face it rests on
    is not exactly on one of its corners"): a separate, smaller noise effect.
  - Full runs: below.
- **Not changed:** the seam choice itself still depends on the axis sign, so a copy's STEP may put its seam elsewhere.
  That does not count against agreement (faces, validity, distance, volume).

### pikatinirail_lang's 3MF: the seam's curves fixed at the source

- **Fix (`mend_turns`, rebuild_patches):** walk the ring's wire from its seam; an edge whose curve on the surface
  starts a whole period away from where the previous one ended moves by that period. On a torus this applies in both
  directions.
- **Reopen probe** (`out/reopen-mended/`):

  | file | faces | reopened volume change | reopen check | reopened solid valid |
  |---|---|---|---|---|
  | pikatinirail_lang 3MF | 92 | -2.4e-9 mm3 (was -144 mm3) | passes | yes |
  | pikatinirail_lang STL | 88 | unchanged | passes | yes |

- `ShapeFix_Wire.FixShifted` was tried first and left the faces invalid in both builds.

### Left magazine v1: not a seam case, a sliver-made cylinder

- **Correction to the earlier note.** The torus near (-44.6, -11.5, 5.9) is a spindle torus. STEP reads it back as a
  surface of revolution with the same area (0.5258 against 0.5259 mm2): harmless. Faces matched by order
  (`scripts/moved_faces.py`) show the face the kernel refuses after reopening:
  - face 1493, a "cylinder" of R 1.04e9 mm on a flat wall at x = -45.216: 27.535 -> 27.162 mm2;
  - beside it, another of R 30,427 mm.
  - No STEP file holds a radius like that: a face of that width is 1e-8 radians across.
- **Source** (`scripts/big_cylinders.py`, `trace_big_seed.py`):
  - Recognition names a cylinder of R 225 km. Its seed is two regions of 20 and 5 triangles (27.5 and 0.02 mm2)
    whose normals crease 0.98 degrees, while the fitted cylinder turns 0.0007 degrees between their centres.
  - The original STL had the same at R 539 mm: two sliver regions of 0.03 and 0.0004 mm2, creasing 1.6 degrees and
    turning 0.015. It built, but it was no more real.
  - find_cylinders' test for "a bend big enough to measure" took the crease between the normals, which noise can turn.
- **Fix (rebuild_recognise):** the test takes the smaller of the crease and the cylinder's own turn between the two
  strips' centres. On a real cylinder the two agree.
- **Check** (`scripts/bend_effect.py`: recognition twice in one process, old test and new; `out/trace/bend-effect.txt`):
  - Over all 135 STLs (27 parts, v1-v3, j1), 122 are unchanged.
  - The 13 that change are all the magazine family's wall at x = -45.216. Each loses one cylinder of 17 to 38
    triangles, and nothing new is named:

    | part | copies that change | radius removed |
    |---|---|---|
    | Left magazine | STL, v1, v2, v3, j1 | 539, 225 km, 540, 549, 277 km |
    | left magazine rear | STL, v1, v2, j1 | 539, 633, 563, 61 mm |
    | Right magazine | v1, v2, v3, j1 | 224 km, 231 km, 612, 531 |

  - The rest have no cylinder over 40 mm, with the test or without: left magazine rear v3, Right magazine's STL, and
    now Left magazine v1 (`scripts/big_cylinders.py`).

### The project's own tests on the engine copy

The main tree's `test_corner_solver`, `test_rebuild` and `test_converter` (84 tests) were run against copies of `engine/`
and `engine-base/`, each with the main tree's `examples/`. `engine-base` passes all 84; the fixed engine failed two:

- **`test_opposite_facing_flats_on_one_plane_share_a_tool`:** a KeyError. The test builds regions by hand, without
  a recorded noise, and the noise fix's `unique_planes` read `region['noise']`. Fixed: such a region is taken as
  exact.
- **The rounded channel in `test_stl_surface_route_draws_a_surface_whole...`:** 5 cylinder faces where the test
  expects 6. This is the noise fix's grouping, not today's changes: the same count with today's rebuild_patches and
  recognition taken out.
  - The 6 came from the fillet along the y = +12 edge: v0.5.16's engine draws it as two faces (24.6 + 21.1 mm2) and
    leaves a strip faceted ("a gap it would state is too large for a short edge beside it").
  - The fixed engine draws it as one face of 50.6 mm2, in line with its 32 mm length (the 30 mm one at y = -12 has
    48.0 mm2).
  - 129 faces in all, against 141.
  - With the count set to 5 in a scratch copy, the case passes all its other checks: sound, deviation, faces drawn
    whole, stated gap, tolerance.
  - The main tree's test needs that change when the fix goes in.

### Reruns of the parts that change (2026-12-10 10:09-, one job)

**Which parts.**
- Recognition changes only for the magazine family (the bend test, 13 files).
- `hold_seam_end` and `mend_turns` act only where the old code refused a ring face at its seam's end, or laid a ring's
  curve a period off. Arm's tori and pikatinirail_lang are the known cases.
- So the reruns cover arm, pikatinirail_lang, Left magazine, left magazine rear and Right magazine: each STL, its copies
  v1-v3 and j1, and pikatinirail_lang's 3MF.
- Scripts: `scripts/rerun_changed.sh` and `rerun_changed2.sh`, into `out/full2/` and `out/full3/` (Right magazine).
- Beside them, `prev-*` hold the same files' earlier fixed-engine reports, the runs `out/final.md` was made from.
- Table per run: `scripts/rerun_table.py` -> `out/rerun.md`; per part: `stability_table.py` -> `out/rerun-parts.md`.

| part | copy | before (out/final.md) | now | with its STL, before -> now |
|---|---|---|---|---|
| arm | stl | 95 faces, 0.0034 mm, 30951.669 mm3 | 95 faces, 0.0034 mm, 30951.669 mm3 |  |
| arm | v1 | 4658 faces, 0.0034 mm, 30950.066 mm3 | 102 faces, 0.0034 mm, 30950.881 mm3 | differs -> differs |
| arm | v2 | 4659 faces, 0.0034 mm, 30950.031 mm3 | 102 faces, 0.0034 mm, 30950.848 mm3 | differs -> differs |
| arm | v3 | 4683 faces, 0.0034 mm, 30950.044 mm3 | 100 faces, 0.0034 mm, 30950.859 mm3 | differs -> differs |
| arm | j1 | 1142 faces, 0.0034 mm, 30950.284 mm3 | 102 faces, 0.0034 mm, 30950.833 mm3 | differs -> differs |
| Left magazine | stl | 1523 faces, 0.0135 mm, 109188.922 mm3 | 1536 faces, 0.0135 mm, 109188.906 mm3 |  |
| Left magazine | v1 | 1531 faces, diagnostics_only, reopen fails, 0.0135 mm, 109185.535 mm3 | 1533 faces, 0.0135 mm, 109185.539 mm3 | differs -> differs |
| Left magazine | v2 | 1528 faces, 0.0135 mm, 109188.931 mm3 | 1541 faces, 0.0135 mm, 109188.915 mm3 | differs -> differs |
| Left magazine | v3 | 1527 faces, 0.0136 mm, 109185.537 mm3 | 1539 faces, 0.0136 mm, 109185.527 mm3 | differs -> differs |
| Left magazine | j1 | 1532 faces, diagnostics_only, reopen fails, 0.0136 mm, 109188.978 mm3 | 1534 faces, 0.0136 mm, 109188.910 mm3 | differs -> differs |
| left magazine rear | stl | 485 faces, 0.039 mm, 75149.979 mm3 | 498 faces, 0.039 mm, 75149.970 mm3 |  |
| left magazine rear | v1 | 486 faces, 0.039 mm, 75149.956 mm3 | 498 faces, 0.039 mm, 75149.947 mm3 | differs -> agrees |
| left magazine rear | v2 | 485 faces, 0.039 mm, 75149.962 mm3 | 497 faces, 0.039 mm, 75149.953 mm3 | agrees -> differs |
| left magazine rear | v3 | 491 faces, 0.039 mm, 75149.929 mm3 | 491 faces, 0.039 mm, 75149.929 mm3 | differs -> differs |
| left magazine rear | j1 | 591 faces, 0.039 mm, 75150.383 mm3 | 601 faces, 0.039 mm, 75150.377 mm3 | differs -> differs |
| pikatinirail_lang | stl | 92 faces, 0.0123 mm, 8047.969 mm3 | 88 faces, 0.0123 mm, 8047.969 mm3 |  |
| pikatinirail_lang | v1 | 92 faces, 0.0123 mm, 8047.968 mm3 | 92 faces, 0.0123 mm, 8047.968 mm3 | agrees -> differs |
| pikatinirail_lang | v2 | 96 faces, 0.0123 mm, 8047.969 mm3 | 96 faces, 0.0123 mm, 8047.969 mm3 | differs -> differs |
| pikatinirail_lang | v3 | 96 faces, 0.0123 mm, 8047.974 mm3 | 96 faces, 0.0123 mm, 8047.974 mm3 | differs -> differs |
| pikatinirail_lang | 3mf | 176 faces, 0.0123 mm, 8047.968 mm3 | 92 faces, 0.0123 mm, 8047.969 mm3 (route constructed body with STL surface spliced in -> on the STL surface) | differs -> differs |
| pikatinirail_lang | j1 | 97 faces, 0.0123 mm, 8047.973 mm3 | 93 faces, 0.0123 mm, 8047.973 mm3 | differs -> differs |
| Right magazine | stl | 1633 faces, 0.0139 mm, 109244.949 mm3 | 1633 faces, 0.0139 mm, 109244.949 mm3 |  |
| Right magazine | v1 | 1641 faces, 0.0139 mm, 109244.999 mm3 | 1648 faces, 0.0139 mm, 109244.977 mm3 | differs -> differs |
| Right magazine | v2 | 1632 faces, 0.0139 mm, 109245.067 mm3 | 1640 faces, 0.0139 mm, 109244.963 mm3 | differs -> differs |
| Right magazine | v3 | 1677 faces, 0.0139 mm, 109252.215 mm3 | 1688 faces, 0.0139 mm, 109252.208 mm3 | differs -> differs |
| Right magazine | j1 | 1698 faces, 0.0139 mm, 109252.259 mm3 | 1709 faces, 0.0139 mm, 109252.250 mm3 | differs -> differs |

Right magazine's v2, v3 and j1 first ran out of memory at 10:42-10:45, during the lettering run (WinError 1450, OpenBLAS allocation): not engine results. They were rerun at 12:15-12:24 (`out/full3/new-j1`, `new-v23`).

**Against `out/final.md`:**
- **No STL result is worse than v0.5.16.** Faces: arm 95 (95), Left magazine 1,536 (1,538), left magazine rear 498
  (501), pikatinirail_lang 88 (92). Every distance is unchanged.
  - The magazine STLs have 13 faces more than under the earlier fixed engine. The noise-made cylinder's triangles
    are flat faces now.
  - pikatinirail_lang's STL has 4 fewer, from `mend_turns`: with it switched off the STL is back at 92. The STL itself
    had a ring curve a period off, which never broke validity but cost corner triangles.
- **Every reopen failure in these runs is gone:**
  - Left magazine v1 and j1 are accepted again;
  - pikatinirail_lang's 3MF builds on the STL surface, 92 faces, instead of the 176-face spliced body.
- **Copies agreeing with their STL:**
  - arm's copies come within 5-7 faces of the STL (were 1,142 to 4,683 faces), but none agrees yet.
  - pikatinirail_lang v1 no longer agrees. Its STL improved, while noise keeps the copies' corner sparing ("a small flat
    face beside it would lose its triangles at a corner") at 8 corners per band, where the STL now spares 6 and 4.
  - left magazine rear swaps which copy agrees (v1 now, not v2).
  - Right magazine's STL is unchanged (1,633). Its copies gain 7 to 11 faces (1,640-1,709): the triangles their noise-made cylinders had taken are flat faces again.
  - Over these five parts, realistic copies agreeing go from 2/16 to 1/16, so 44/88 overall becomes 43/88; every run is accepted now.
- **What is left under noise in these parts:**
  - arm: the tori are fitted 1-6 nm off under jitter, against the 3e-8 mm corner test. Each torus loosens two corners
    instead of one, so more corners go on straight edges (`out/trace/arm-*-giveup2.txt`). This is design-snap work:
    tangent planes and tori made exact.
  - pikatinirail_lang: corner sparing, above.
  - Left magazine: v1 and v3 are 3.4 mm3 under the STL's volume, as in final.md.

### The merge into flatface/ for v0.6.0 (prepared 2026-12-10 12:15, applied 12:45 on the original session's go)

**Applied to the live tree at 12:45.**
- The 8 files are byte-identical to `merge/result/`, which the mesh-formats hook was rebased onto.
- VERSION is 0.6.0-dev.
- The live tree's full suite passes: 179 tests, OK, 12:46-12:52 (`out/live-suite.txt`).
- Right magazine v1, rerun with memory free (12:47), is identical to its run during the 10:44 memory exhaustion:
  1,648 faces, same volume. Its STL run (10:39-10:42) finished before the exhaustion and matches final.md's exactly.


`merge/apply_noise_merge.py` and `merge/noise-v0.6.0.patch` (955 lines; `merge/README.md` lists the 8 files).
- **What it contains:**
  - the noise fix and today's three changes;
  - the reopen rule, as a safety net: it acts only where the reopen check would have failed, so an accepted result
    never changes;
  - VERSION 0.6.0-dev;
  - the new noise tests, and the rounded-channel count.
- The live `flatface/` equals `engine-base/` file for file, so the patch applies with no 3-way merge.
- The script's `--check` against the live tree passed. It refuses to write anything if a file has moved since.
- The project's full suite, `python -m unittest discover -s tests` (179 tests), passes on a scratch copy of the live tree with the merge applied: OK in 442 s, 12:17-12:24.
- **Expected on the 27 STLs: -282 faces against v0.5.16, not -304.** Since final.md, the magazine walls' noise-made
  cylinders are gone (Left magazine and left magazine rear +13 each, still under v0.5.16), and pikatinirail_lang is
  -4.

### The 0.6.0 final benchmark (2026-12-10 17:23-17:53, live tree, `scripts/final_benchmark.sh`)

Full report: `out/final-060-report.md`; STEP files in `out/final-060/{parts,fixtures}/*/result.step`.
- **Never worse on all 55 files:** outcome, route, faces, STL distance and the reopen check are each the same as
  v0.5.16 or better.
- **27 parts:** 26,618 -> 26,336 faces, a saving of **282**, as predicted.
- **28 fixtures:** identical.
- **13 parts change:** 11 have fewer faces, Magazine_lock's distance goes 26.7 -> 3.4 um, and Buckle only moves in
  volume. They are listed for the Fusion gate.
- **How it ran:** parts at 3 jobs. A 4-job try left 1.3 GB commit free and was stopped after 2 minutes.

### Whether the reopen rule is still needed

With the seam's curves mended and the sliver-made cylinder gone, neither known reopen failure reaches the rule. The
third reopen failure, Picatinny Rail rear v1, is on the carving route and set aside with the other carving flips. The
rule stays in `engine-3mf-reopen` as a safety net: it would have hidden both defects above, which is why both were
fixed at their source first.

## Still open

- **The next sources of instability**, in order of size:
  1. the STL-surface route's per-patch tests on the magazine bodies' patches, and flat faces giving up corner
     triangles under noise (arm v1: 24 against 14);
  2. the reopen check's "self-intersections or edges too short" outcomes;
  3. the constructed routes' kernel results: carving and section flips (Picatinny Rail rear, Buckle, Load mechanism).
- **`find_cylinders` seed order** between competing candidates (trigger's R 3.5053 against R 3.5; Load mechanism's
  free-form profile): settle by fit quality.
- **The reopen rule** is in `engine-3mf-reopen` only, as a safety net; no known case needs it now.
- **The ring seam's place** hangs on the sign of the fitted axis (first clear corner in angle order). It no longer
  breaks a face. A choice that prefers a corner on an arc would also make the copies' STEP files put the seam in one
  place.
- **Known noise-sensitive spots not changed:**
  - `_regularise`'s 10 nm coplanar clustering for tilted families;
  - the 0.5 degree gentle-crease line between small regions.

