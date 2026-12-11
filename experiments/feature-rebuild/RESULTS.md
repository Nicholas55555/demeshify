# Feature rebuild: a part as a sharp solid plus blend features

December 9, 2026. A prototype route, separate from the engine (`flatface/` is untouched). Scripts are in this folder
and run with the project's `.build-venv` Python (`-I`). The STL paths come in as arguments.

The route rebuilds a part the way it was probably designed, instead of drawing faces on the mesh:

1. **Design surfaces.** Take v0.5.16's faces that are neither STL facets nor blends. Refit nothing: use v0.5.16's
   fits. Snap them to round values only where the STL vertices still hold (radius 6.2, R 4 at y 1.625 / z 9.8, ...).
   Make near-coaxial cylinders share one axis, and make near-tangent pairs touch exactly.
2. **Sharp solid.** Cut a padded box by every design surface at full extent, as the engine's whole-part carving
   does. Keep the cells the STL's winding number calls material. A second pass ignores sample points within reach
   of a blend, because a thin cell next to a round would otherwise follow the round and not the design.
   The cells' outer faces become one solid, and same-surface faces are merged.
3. **Blends.** The STL triangles that lie on no design surface are the blends.
   - For each sharp edge, a rolling-ball fit gives a fillet radius, spine distance against both design surfaces.
     It also tries a surface that is tangent to one of the edge's faces, for a ball that rolls off a narrow face.
   - Setbacks from the edge give chamfer sizes; a single row of long triangles has no interior vertices.
   - Sizes are snapped to round values.
4. **Blends back on.** OpenCascade `BRepFilletAPI_MakeFillet` / `MakeChamfer` add the blends feature by feature, in
   design order. The edges are picked by the pair of design surfaces they join.
5. **Analytic faces.** Blend faces that OpenCascade wrote as B-splines are rewritten as the exact cylinder or torus
   when the rolling ball's spine is a line or a circle and the face is within 0.2 um of it.
6. **Check against the STL.**
   - Every STL vertex's exact distance to the faces.
   - Points of the result against the STL triangles, which finds blends that were missed.
   - Validity, faces, three-edge planar faces, and edges that state a gap.

## Pilot 1: left magazine front: works

| | v0.5.16 | sharp solid | **feature rebuild** |
|---|---|---|---|
| faces | 1,926 | 73 | **100** |
| planar faces with three edges (STL triangles) | 1,761 | 3 | **3** (corner pieces where chamfers meet) |
| face kinds | 1,895 planes, 26 cyl, 3 tori, 1 cone, 1 B-spline | 63 / 9 / 0 / 1 / 0 | **64 planes, 24 cyl, 4 tori, 1 cone, 7 B-splines** |
| STL vertices to faces, max / p99 / p95 | 2.9 / 0.7 / 0.1 um | (blends missing) | **4.0 / 2.2 / 1.1 um, none over 5 um** |
| result points to STL triangles, max | 5.4 um | 888 um | 8.2 um (chord sag of curved faces) |
| validity | valid, 1 solid | valid, 1 solid | **valid, 1 solid, 1 shell** |
| edges with tolerance above 1e-6 mm | 330 (worst 5.1 um) | 2 (1.4 um) | **13 (worst 0.14 um)** |
| volume (OpenCascade) | 34,029.255 mm3 | 34,096.907 | **34,029.001 (-0.25, -0.0007 %)** |
| time | 26.7 s (whole pipeline, packaged) | 113 s | see below |

Time, source scripts, not optimised:
- sharp solid 113 s (split 6 s, classify 19 s, blend-zone pass 80 s);
- blend measurement 397 s (Python spine fits per vertex);
- OpenCascade blends 1.5 s;
- analytic rewrite about 10 s;
- STL check 14 s.

The measurement and the zone pass are plain-Python loops. Vectorising the spine solver and sampling fewer points
should bring the whole route to about a minute.

**The blends** (`left_magazine_front/left_magazine_front-blends.json`, in this order):

| order | feature | edges | from the STL |
|---|---|---|---|
| 1 | fillet r 2.0: groove R 6.2 crossing the channel R 4 and its wall y = 10.025, both sides | 12 | r 2.0004-2.0012, rms 0.14-0.24 um |
| 2 | fillet r 1.0: slot top edges y = 5.825 / 1.825 and the slot-end hole R 2 | 3 | r 1.00001, rms 0.001 um |
| 3 | fillet r 1.0: slot mouth at z = 0 | 3 | r 1.00001, rms 0.001 um |
| 4 | fillet r 2.0: nine vertical corners | 9 | r 2.0000, rms 0.002 um |
| 5 | fillet r 1.0: vertical corner at (117.74, 22.825) | 1 | (v0.5.16's cylinder R 1.0000) |
| 6 | chamfer 0.4 x 0.4: x = 134.5 bottom edge | 1 | a single row of two STL triangles |

Notes on the blends:
- On feature 2, the z = 5.8 floor is only a 0.2 mm strip beside the slot, so the ball rolls off it onto the channel
  cylinders. The fit against wall + channel is exact; against wall + floor it is 5-18 um off.
- Feature 1 must come before feature 2, which is experiment (a)'s order.

**What OpenCascade wrote.**
- Analytic, as Fusion's own model has them:
  - the r 2 fillet's wall parts are tori R 8.2 r 2;
  - the slot-end rounds are tori R 3 r 1;
  - the slot rounds are cylinders.
- Three slot-round faces came out as B-splines within 0.003-0.1 um of cylinders and were rewritten as exact
  cylinders (faces 72, 84, 88).
- Still B-splines:
  - the two crossing pieces (faces 67, 68), which are true variable-section rolling balls;
  - five small transition pieces.
- The remaining 4 um: OpenCascade's crossing B-spline sits 0.13 um (median) and up to 3.25 um off the exact
  rolling ball, at its hand-over to the torus. The STL's vertices fit the exact rolling ball to 0.2 um, so Fusion's
  own fillet should land closer. Tighter `SetParams` either changed nothing (TApp3d 1e-6, 1e-7) or broke the r 2
  fillet (TApp3d 1e-8).
- Face 69, the slot round under the groove, should be the torus R 7.2 r 1 of Fusion's model. OpenCascade's piece
  is 1.2 um off that torus, so it is left as a B-spline.

**For Fusion** (sent to the original session):
- `left_magazine_front-sharp.step` with `-blends.json`, to apply Fusion's own fillets in order;
- `left_magazine_front-features.step`, the OpenCascade blends with analytic rewrites;
- `-features-faces.json`, each face with a point on it, its area and its surface. `on_sharp_solid: false` marks
  the 27 blend faces.

## Pilot 2: trigger: partial, not sent to Fusion

**Exact where the reading is complete.** The back edge is a chamfer of 3.0 mm up the R 40 wall by 2.4 mm along the
cap, then r 4.0 between the wall and that chamfer, then 0.3 x 0.3 between the chamfer and the cap. The STL's 170
vertices along the middle of the back edge (-25 to 0 degrees about the R 40 axis) lie on OpenCascade's chamfer +
r 4 within **0.1 um** (max 0.0001 mm, 100 % within 5 um).

The 0.3 x 0.3 chamfers on every other top and bottom outline edge read cleanly too: setbacks 0.300 / 0.300 with no
spread, single rows of long triangles.

**Sharp solid.** Valid, one solid, 24-30 faces. It needed:
- treating the outline as extruded (`extruded_along` z): tilted planes are blends, as the r 4 round's facet rows
  are;
- no snapping of x/y positions: the STL's origin is its bounding-box centre;
- two arcs v0.5.16 drew as three flat strips each, which are cylinders R 20.25 and R 13.643 coaxial with the pivot
  hole;
- a coaxial merge: the pivot family R 1.65 / 5.25 / 12.25 / 13.643 / 20.25 share one axis, and R 40 / R 47 share
  another;
- a tangency snap: the R 3.5 tip was 0.3 um off tangency with R 40 and R 47, enough to let the space beyond the tip
  leak into the finger's cell.

**Why it is not finished:**
1. **Tangent chains.**
   - R 47, the R 3.5 tip and R 40 are tangent, and R 40 runs tangentially into R 20.25. OpenCascade propagates any
     chamfer along such a chain, so the back chamfer ran on round the tip (-790 mm3, invalid).
   - Chamfering the tip first carried its 0.3 chamfer onto the back edge.
   - With a flat finger end instead of the tip arc, the design order chamfer -> r 4 builds valid. That end is a
     plane 3.5 mm from the tip centre, square to the arc.
   - The design was most likely: flat end; back chamfer; r 4; tip as a full round R 3.5; 0.3 chamfers all round.
     A full round is a Fusion feature, and OpenCascade has none.
2. **The y = -0.43 step was lost.** It is a 2 x 3.1 mm2 face, nearly all of it inside the back chain's blend zone,
   so the carving's cells there followed the blends. Without it, the back chamfer runs on past the step (1.69 mm off
   the STL there).
3. **The blend-zone pass guesses wrong at the finger end.** Cells with no sample point outside a blend's reach take
   the blend's side: material, for a round. That was right on left magazine front, at the slot top and at the notch
   by the R 2.75 groove. At the finger end it kept cells beyond the end face. The rule needs the blend's two
   surfaces: material only inside both of their material sides.
4. **A triple point.** At (-11.234, 12.661) the R 20.25 arc and two planes meet on one vertical line. The carving
   leaves zero-length edges there, and the 0.3 chamfer fails on those edges (6 of 46 edges fail alone).

The partial file `trigger/trigger-partial-occ.step` has the vertical rounds, the back chamfer and the r 4: 43 faces,
valid, no three-edge planar faces. It is meant for measuring, not for Fusion. v0.5.16 has 2,618 faces (2,418 of them
triangles), 451 edges that state a gap (worst 10 um) and 5,396.142 mm3.

## Update (evening): Fusion's replay, blend list revision 2, the trigger as two bodies

### Left magazine front in Fusion (the original session's check, `left_magazine_front/fusion/FUSION_CHECK.md`)

**Fusion's own blends on the sharp solid:** 6 of 6 features healthy, 96 faces, 34,029.176 mm3. In the resulting
Fusion design:
- changing F1 from r 2 to r 3 and back restores the volume exactly;
- suppressing F1 and unsuppressing it restores it too.

So these are real parametric fillets.

**Round trip** (Fusion's blends written to STEP, imported again, then edited):

| edit | Fusion's blends | OpenCascade's blends |
|---|---|---|
| delete the r 2 crossing fillet, one side | **ok, +3.582** (Fusion's own corner model: +3.868) | fails |
| delete all four F1 faces | **ok, +7.607** | fails |
| delete F3, one F4, F5, F6, F1 + F2 | ok, same volumes | ok, same volumes |
| delete F2 alone | fails, as on Fusion's own corner model | ok, +24.375 |
| offset the groove or the channel | fails, as natively at this tangent corner | fails |

This is the first delete parity on the crossing fillet. It comes from Fusion making the fillet itself, not from
OpenCascade's surfaces.

**Against the STL:** OpenCascade's blends max 3.98 um. Fusion's max 61 um, at 43 vertices in one spot: F2's r 1
round where the groove dips 5 um below the channel at the slot wall (|x - 108.3| < 0.249).
- Fusion's F1 leaves a 0.5 mm wall/groove edge there, and its tangent chain skips it.
- OpenCascade's F1 leaves no such edge. The slot walls meet a 0.2 mm strip of the z = 5.8 floor, and F2's
  OpenCascade chain is exactly 3 edges.

**Blend list revision 2** (`left_magazine_front-blends.json`, SHA-256 2a24492c...):
- Every edge OpenCascade blended is listed: each chain's seeds and the edges their tangent chains pulled in, read
  from `MakeFillet.NbContours/NbEdges/Edge`.
- A `tangent_chain` flag per feature.
- F2 gets "extra_edges_if_present" points for the two dip edges and for both sides of each dip.
- Fallback for Fusion if that is not enough: Delete Face of the two floor strips before F2, so the walls heal onto
  the channels and the groove as in Fusion's own corner model.

Neither the carving rules nor OpenCascade's `BRepAlgoAPI_Defeaturing` could build that reading here. Defeaturing
returns the solid unchanged.

### The trigger as two bodies (`trigger/v2/`)

The trigger worker's facts settled the design:
- The back chain stops on the plane y = -0.4258, 2.77 mm off the axis, while the R 40 wall runs on past it with only
  the 0.3 chamfer.
- The same plane also cuts a 59 um ledge at the front.
- The tip's cross-section changes steadily from the back profile to the front's 0.3 chamfer.

So the finger was its own body. Its history, as features:
1. On the finger: chamfer 3.0 x 2.4, then r 4.
2. A full round R 3.5 of its flat end. The end plane is 3.5 from the tip centre, which is 43.5 from the axis.
3. Join the finger to the main body.
4. The vertical outline rounds.
5. The 0.3 x 0.3 chamfer on every cap edge.

Files:
- `trigger-sharp-two-bodies.step` (SHA-256 bbdc113e...): finger 6 faces, main body 23 faces.
- `trigger-blends.json` (SHA-256 3d51c9a1...): the steps above, with a `full_round` step and a `combine` step.

OpenCascade check file `trigger-features-occ-no-full-round.step` (all but the full round):
- 99 faces (v0.5.16: 2,618), valid, 3 three-edge planar faces, 10 edges with tolerance above 1e-6 mm (worst
  0.02 um).
- Along the back edge from -25 degrees to the step, 194 STL vertices lie within **0.1 um**, the chain's end at the
  step included.

Open:
- The tip, which needs the full round: OpenCascade has no full round, Fusion does.
- The top-left hook: its r 0.8 edge rounds (v0.5.16's tori R 2.79 r 0.8) are not built.
- Two vertical rounds (r 1.2 and r 1.0): the carving put an R 5 arc where the plane x = 3.667 belongs.

Sent to the original session for the replay.

### What changed in the tools

- **Sharp solid:**
  - The blend-zone pass now decides a cell no sample point can trust by the blend's **wedge**: the two design
    surfaces its nearby vertices sit between. The cell is material only on the material side of both. The old rule,
    material whenever the blend is convex, also kept cells on a wall's air side.
  - Reach per triangle stays the default. Reach over a whole blend patch over-reached on the trigger, where the 0.3
    chamfers join all blends into one patch.
  - A tangency snap: parallel cylinders and cylinder-plane pairs within 5 um of touching are made to touch.
    Coaxial families move as one. The 0.3 um miss at the trigger's tip had let empty space leak into the finger.
  - A coaxial merge.
  - Cells too small to sample take the class of the neighbour they share the most face area with.
  - A configurable stock margin. The trigger's flat end sticks out 1.5 mm past the STL.
  - `extruded_along`: tilted planes on an extruded part are blends.
  - `snap_axes`: no position snapping on axes whose origin is not a design origin.
- **refillet.py** records every edge each OpenCascade contour blended.
- **trigger_build.py** builds the two-body trigger.
- **recog.py** runs the engine's recognition read-only. It does not find Left magazine's cross cut either, so that
  cylinder is borrowed from left magazine front, whose STL vertices it fits within 4.8 um.

## Rollout over the 19 STL-surface parts (user's direction, 2026-12-09 evening)

The user, via the main session: "I want this sort of reduction on all the parts". It doesn't have to be perfect,
especially for editing. Lettering stays as v0.5.16 has it.

**Per part, `batch.py`:**
1. Sharp solid (`sharp.py`):
   - design surfaces from v0.5.16, plus planar facet clusters and strips merged into cylinders;
   - coaxial and tangency snaps;
   - carving, classified by VTK's signed distance, with the exact winding number within 10 um of the surface;
   - the blend-zone pass with the wedge rule;
   - outer faces gathered into one solid per connected shell.

   Parts with more than 260 design surfaces (the lettering parts) are left to v0.5.16. An invalid sharp solid is
   carved again without the zone pass.
2. Blend features (`features_auto.py`), in this order:
   - the part's extras (left magazine front, Left magazine: the r 2 crossing fillets v0.5.16 left as facets);
   - fillets from the rounds v0.5.16 recognised;
   - fillets from clean rolling-ball fits (`blendfit.py`: rms under 1 um, max under 3 um);
   - chamfers from clean setbacks: equal along the edge within 2 um, with no interior STL vertices.

   Larger radii go first; chamfers go last, with the face that takes the first distance per edge.
3. OpenCascade blends (`refillet.py`). A feature that fails is skipped and logged.
4. `post.py`:
   - near-analytic B-spline blend faces become exact cylinders and tori (`toanalytic.py`);
   - the remaining B-spline blend faces become plain C2 bicubics (the trigger worker's `../bicubic/bicubic_step.py`);
   - the blend list and the face list are written;
   - the STL check runs.
5. **Acceptance:**
   - every STL vertex within 5 um of the result;
   - no point of the result more than 5 um plus the STL's chord sag from the STL's triangles. The sag is
     kappa x L^2 / 8, where kappa is the largest curvature of the face and its neighbours (`frlib.surface_misses`).
   - valid, with as many solids as v0.5.16.

   A part that fails falls back to v0.5.16's file.
6. **Per-region hybrid (`hybrid.py`, `splice.py`)**, for a failing single-body part:
   - (features - boxes) + (v0.5.16 common boxes), fuzzy fused at 1 um, the boxes around the misses (1 mm grid, 1 mm
     pad);
   - accepted on the same check;
   - `regions.json` lists the boxes where v0.5.16's faces were kept, for the grouping worker.

**Known difference kept on left magazine front** (main session, after replaying revision 2 in Fusion):
- With Fusion's own blends, F2's r 1 round is up to 61 um off the STL over about 2 mm2: 43 vertices at x
  107.4..109.2, y 5.8..6.7, z 5.0..5.8.
- That is where the groove dips 5 um below the channel at the slot wall: Fusion's F1 leaves a 0.5 mm wall/groove edge
  that its tangent chain skips.
- OpenCascade's blends stay within 4 um there.
- Accepted as a difference between Fusion's round and the STL's construction. A separate r 1 on the dip edge after F2
  might remove it.

## Rollout results and the universal route (2026-12-09, night)

### Final table (`final/final.md`; per part the accepted result with the fewest faces over all runs, else v0.5.16)

| part | route | faces (v0.5.16) | 3-edge planar left (v0.5.16) | STL max / p95 um | valid | gap edges | time s |
|---|---|---|---|---|---|---|---|
| 004-Hebel | v0.5.16 (fallback) | 220 (220) | 175 (175) | 0.8 / 0.0 | True | 10 | 74 |
| 005-Hebelhalter | v0.5.16 (fallback) | 717 (717) | 631 (631) | 0.3 / 0.2 | True | 21 | 30 |
| 006-Magazine_body | v0.5.16 (fallback) | 5090 (5090) | 2183 (2183) | - / - | True | 474 | 33 |
| 007-Magazine_body_200mm_1 | v0.5.16 (fallback) | 5101 (5101) | 2383 (2383) | - / - | True | 568 | 34 |
| 008-Magazine_body_200mm_2 | v0.5.16 (fallback) | 292 (292) | 77 (77) | - / - | True | 12 | 168 |
| 010-pikatinirail | feature rebuild | 59 (60) | 0 (0) | 0.3 / 0.0 | True | 0 | 44 |
| 011-pikatinirail_lang | feature rebuild | 72 (92) | 0 (40) | 1.1 / 0.4 | True | 0 | 31 |
| 012-arm | v0.5.16 (fallback) | 95 (95) | 10 (10) | 0.0 / 0.0 | True | 48 | 42 |
| 014-Compressed_slider | v0.5.16 (fallback) | 26 (26) | 2 (2) | 0.0 / 0.0 | True | 4 | 114 |
| 015-left_magazine_front | feature rebuild | 100 (1926) | 3 (1761) | 3.8 / 1.1 | True | 24 | 722 |
| 016-left_magazine_rear | v0.5.16 (fallback) | 501 (501) | 284 (284) | 2.4 / 0.2 | True | 282 | 512 |
| 017-Left_magazine | v0.5.16 (fallback) | 1538 (1538) | 1273 (1273) | 2.5 / 0.2 | True | 491 | 116 |
| 019-Picatinny_Rail__v1 | v0.5.16 (fallback) | 178 (178) | 0 (0) | 0.0 / 0.0 | True | 0 | 79 |
| 022-Right_magazine_front_ | feature rebuild | 107 (1993) | 3 (1819) | 3.9 / 1.2 | True | 24 | 643 |
| 023-Right_magazine_rear | v0.5.16 (fallback) | 696 (696) | 428 (428) | - / - | True | 448 | 103 |
| 024-Right_magazine | v0.5.16 (fallback) | 1681 (1681) | 1366 (1366) | 2.9 / 0.2 | True | 585 | 191 |
| 025-slide_block | v0.5.16 (fallback) | 3013 (3013) | 2855 (2855) | 3.0 / 0.5 | True | 1112 | 42 |
| 026-trigger | v0.5.16 (fallback) | 2618 (2618) | 2418 (2418) | 2.2 / 0.1 | True | 451 | 73 |
| 027-washer | feature rebuild | 10 (147) | 0 (101) | 4.9 / 3.3 | True | 0 | 41 |

Faces over all parts: 22114 (v0.5.16: 25984). Parts rebuilt: 5 of 19.

The STEPs are in `final/steps/`, one per part; the blend lists for Fusion's replay are in `final/blends/`.

**Fusion check** (original session, `rollout-check/FUSION_CHECK.md`):
- Washer and Right magazine front show no regressions against v0.5.16.
- Right magazine front's r 2 crossing fillet deletes from the STEP alone: +4.254 for one, +7.768 for all four. That
  matches Fusion's own corner model.
- The washer's outer cylinder offsets ±0.2; v0.5.16 fails both.

### Runs

1. **Rounds 1-4: the whole-part route, one carve per part.** Folders: `rollout/`, `rollout-retry/`, `rollout-r3/`,
   `rollout-big/`, `rollout-r4/` (round 4 stopped). The fixes over these rounds:
   - design-snap planes, and later the lite files (planes, strip walls);
   - matching a face to its surface by votes, since a cylinder's crown lies on its tangent plane;
   - blends built edge by edge when a whole feature fails;
   - the chamfer rule;
   - stray sliver bodies dropped;
   - the R 24 wall and the mirrored extras for the magazine family.

   The magazine rears and full magazines needed 12-20 GB of carving there and were stopped by the memory guard.
2. **Region-only rebuild on top of v0.5.16 (`regional.py`).** Tried and dropped: box walls through blends never meet
   v0.5.16's facets outside them (hundreds of um). Only 3 of 33 regions passed on Right magazine.
3. **Block mode (`blocks.py`, the user's "whole part, optimised"; 12 workers).** The same algorithm as the
   one-piece carve, run in a grid of blocks:
   - every surface that passes through a block cuts it, an exact partition of the one-piece carve;
   - blocks crossed by more than 45 surfaces split themselves;
   - a block the splitter silently returns as one cell is carved as two halves;
   - a second wave runs the blend-zone pass against the fused first-wave solid;
   - specks under 0.001 mm2 are removed;
   - blend fitting runs in parallel too (`blendfit_par.py`).

   All 19 parts took 36 min (`rollout-blocks-all/`). The splice took 20 min more.

| measure | one-piece carve | block mode |
|---|---|---|
| Right magazine carving | 91,485 cells in one carve, stopped at 12-13 GB | blocks at 0.3-0.4 GB per worker, 47 s (33 blocks) |
| left magazine front, whole pipeline | 12 min | 3-4 min |

   **Current blocker:** inconsistent block walls.
   - On 7 parts (Left magazine, Right magazine rear, Right magazine, slide block, arm, Hebelhalter,
     Magazine_body_200mm_2) every block carved, but the fuse of 64-120 block solids failed in every mode.
   - Cause: at some walls the material cross-section differs slightly between the two sides. Examples: 230.72 against
     230.88 mm2 on slide block; 10 of Right magazine's 32 walls unequal, such as 1,051.87 against 1,052.13 mm2. Cells
     that straddle a blend's footprint are classified separately in each block and sometimes disagree.
   - Assembling without booleans, by dropping the inner wall faces and sewing the rest (`blocks.assemble`), leaves holes
     at those spots: 94 and 135 free edges.
   - Needed: block walls placed where they cross no blend (blend triangles are known from the STL), and a
     reconciliation of any cell that still straddles a wall.

**Consistent walls (`blocks2.py`, run A on 2026-12-09/10, `rollout-walls-A/`).**
- Walls go where the fewest blend triangles cross them.
- After each wave every wall between two units is checked; units on both sides of a disagreeing wall merge into one
  stock and are carved again together.
- On slide block, Right magazine rear and Right magazine, every wall agrees after 1-2 merge rounds (round 0 had 4-11
  disagreeing walls, the largest 21.6 mm2).

Run A's results (all three fell back to v0.5.16), analysed from the files on disk:

| part | sharp solid in run A | why the result was off | after the fixes below (offline, from A's saved units) |
|---|---|---|---|
| Right magazine rear | valid, 302 faces, +80 mm3 (unrounded edges) | 1.3 mm at the slot end: its R 2 half-round was not a design surface; OCC refused R2 r 1.5 there, R7 r 0.4 and C1 | valid, 302 faces; the slot end is now a design surface |
| Right magazine | boolean fuse failed; the old sewing made 16 pieces, 44,254 of 109,286 mm3 (-60%) | every blend failed on the broken shape; the slot end missing as on the rear | one valid solid, 962 faces, 109,361 mm3; slot end added |
| slide block | 2 open shells (a four-face edge), geometry right (max 0.361 mm, blend size) | every blend failed: no closed solid | one valid solid, 182 faces |

Faults found and fixed (code only; no run since A):
- **A duplicate sheet inside a unit** (Right magazine, a 1.6 mm hole whose top sits in a square 0.2 mm recess tangent
  to it): the unit had its closed boundary plus an open sheet of 69 small faces lying on the hole wall. `repair_unit`
  (`blocks2.py`, in each worker) sews the unit's faces, peels faces on free edges round by round until the rest is
  closed, and keeps the result only when every peeled face lies on the kept faces (within 0.1 um, so a real hole is
  never eaten).
- **A boundary split along a four-face edge** (slide block): the same sewing joins it into one closed solid.
- **Assembly** (`assemble_units`): every inner wall face dropped once the walls agree, walls of merged units
  recognised on each of their boxes, sewing tolerance raised 1e-5 -> 1e-4 -> 1e-3 while free edges remain (two units
  may split a shared edge differently: Right magazine's last 3 free edges closed at 1e-4). The boolean fuse is only
  tried when sewing leaves free edges.
- **Unify broke a valid solid** (slide block: 182 -> 173 faces, invalid): `blocks.unify_checked` keeps the shape as it
  was when unify makes it invalid.
- **A half-round slot end left out** (`sharp.facet_cylinders`): v0.5.16 drew it as 50 single-triangle facets, and
  design-snap took it for two tori. Facet rows whose normals turn about one snapped axis get one cylinder (all STL
  vertices within 5 um, 8+ arc points). It becomes a design surface when the facets cover 150 degrees or more (a slot
  end or full round, which no fillet makes) or the radius is 3.5 mm or more (60 degrees or more). On all 19 parts it
  adds the slot end on both Right magazines and an R 5.5 half-round on both Magazine bodies, nothing elsewhere.
- Design-snap strips "tangent on one side" are imported as well as "wall" strips (3 strips on all parts).
- **A noise plane cut every block** of the magazine family (015, 016, 017, 022, 023, 024).
  - v0.5.16 has a sliver face of the z = 20.2 floor (z = 3.8 on the left magazines), 34 um x 265 mm. A vertex 0.2 um
    off tilts its plane 0.37 degrees, and the route took that tilted plane as a design surface.
  - It is the case the corner-solver worker found under float32 noise (`release/noise-stability/RESULTS.md`, items 1
    and 4). It passed 0.08 mm under Right magazine's hole top, where the duplicate sheet formed.
  - Fix (`geom.snap_surface`): a plane's normal may snap to the nearest nice direction within 3 degrees, but only when
    every support vertex stays within 1 um.
  - Safety net (`sharp.merge_plane_slivers`): a plane whose vertices all lie within 1 um of a plane with more support,
    facing the same way, joins it. That covers slivers of flats whose own direction is not nice (the 200 mm bodies'
    joint at 49 degrees), which the snap could turn up to 3 degrees off. After the snap it joins nothing on the 19
    parts; the bodies' joint planes are unchanged.
  - On the 19 parts' surface steps:
    - the magazines lose the noise plane, merged into its floor;
    - Hebelhalter's planes 2e-5 off become exact, and so do three cylinder positions;
    - a few narrow faces snap on the Magazine bodies and slide block;
    - no surface's residual got worse.
- **The fuzzy re-carve** (plan (a)'s fallback): a unit the repair cannot close is carved again with the splitter's
  fuzzy value 1e-5 (`blocks.SPLIT_FUZZY`) and kept only if it closes. Each wave round records per unit how it came out
  (`repairs` in `p-sharp.json`, also in the log): as carved, sewn, peeled, fuzzy re-carve kept/failed. On A's saved
  units the cheap repair always sufficed (024: 1 peeled of 86 units; 025: 1 sewn; 023: none). The fuzzy path was
  tested end to end on a small block with a forced failure.

What the open shells were made of: no missing cells.
- 024: a duplicate sheet over a hole wall that a 0.2 mm square recess touches, cut into 69 pieces by the layer planes
  and the noise plane.
- 025: a closed boundary split into two shells along a four-face edge.

Not fixed: OCC refuses some small blends (rear R7 r 0.4, C1 0.4 x 0.4), which the splice can cover. The fixes are
tested by `chain_walls_A2.sh` (A's command into `rollout-walls-A2`, about 45 min at 12 workers), then
`chain_walls_B.sh` (now splicing A2 and B).

**Runs A2 and B (2026-12-10 05:05-06:35, `rollout-walls-A2/`, `rollout-walls-B/`, report `walls-A2-B-report.md` by
`walls_report.py`).**
A2 reran Right magazine rear, Right magazine and slide block with every fix above. B ran Hebelhalter, Magazine body
200 mm 2, arm and Left magazine. Then came the splice on both and the final table.

The carve works on 6 of the 7 parts that failed at the block join. On 023, 024, 025, 005, 012 and 017:
- the walls agree after merging;
- the units sew into one valid sharp solid (Right magazine 590 faces, rear 285, slide block 168).

008 failed in carving: one worker failed (peak 10.9 GB, the known pathological block), and one unit neither repaired
nor re-carved closed.

Per-unit repairs (units built over all waves and rounds):

| part | as carved | sewn | peeled | fuzzy re-carve kept | not closed |
|---|---|---|---|---|---|
| 023 | 120 | 0 | 0 | 0 | 0 |
| 024 | 206 | 0 | 5 | 0 | 1 (A2 ran before the label fix, so no fuzzy re-carve) |
| 025 | 4 | 0 | 1 | 0 | 2 (the 5-box unit; joined anyway by the final sewing) |
| 005 | 12 | 0 | 0 | 0 | 3 (peel refused by the duplicate check: the faces lay 12.9 mm off the rest; fuzzy failed) |
| 012 | 20 | 2 | 0 | 2 | 0 |
| 017 | 108 | 0 | 2 | 2 | 0 |
| 008 | 59 | 0 | 5 | 0 | 1 (+1 worker failed) |

Blends OCC refused (r = radius in mm, partial = built for some edge chains only):

| part | refused | partial | STL max / p95 mm |
|---|---|---|---|
| 023 | R2 r 1.5, R7 r 0.4, C1 0.4x0.4 | R1 r 2, R3 r 1.2, R4 r 1, R6 r 0.5 (9 of 11 failed) | 0.650 / 0.064 |
| 024 | F2 r 1, R7 r 0.4, C2 0.4x0.4 | R2 r 1.2, R3 r 1, R6 r 0.5, C1 1.375x1.33 (11 of 22 failed) | 1.768 / 0.202 |
| 025 | none | R1 r 1.25 (16 of 17 failed), R2 r 1 (11 of 12 failed), C2 0.42x0.225 | 0.361 / 0.247 |
| 005 | none | R2 r 1 | 1.084 / 0.426 (carve off around the unclosed units) |
| 012 | none | R1 r 2 (8 of 18 failed), C1 0.5x0.5 (10 of 15 failed) | 0.586 / 0.436 (127 faces against v0.5.16's 95) |
| 017 | F2 r 1, R7 r 0.4 | R2 r 1.2, R3 r 1, R6 r 0.5, C1 1.33x1.375, C2 0.4x0.4 | 1.768 / 0.191 |

Misses that are not blends:
- 024's and 017's worst spot (1.77 mm at (-82.8, 3.9, 13.8) on 024) is a rounded patch drawn as facet fans with
  turning, tilted normals. The nearest listed blend edge is 27 mm away, and no surface list has it.
- On slide block, R1 r 1.25 rounds the whole outline of both 3.8 mm thick side faces, a chain turning through 45
  degree faces and a cylinder. OCC builds 1 of its 17 contours.

The splice accepted no part:
- 023 lost material (volume -471 mm3) and stopped;
- 024 needed 88 boxes, giving 2,620 faces, invalid;
- 025 left 8 loose solids;
- 005 needed one box over the whole part, so no gain;
- 017 needed 12 boxes, giving 1,553 faces against v0.5.16's 1,538.

The final table is unchanged: 5 of 19 rebuilt, 22,114 faces. `final/steps` holds the same five accepted files: 010
d5b0f5e7, 011 f8bb84ae, 015 def40243 (pilot), 022 96c97694, 027 c7fe7264.

**Carving the blends OCC refuses (2026-12-10 morning; tests on A2/B's saved files, run C next).**
- `carve_blends.py`: after a run, every blend edge OCC left sharp becomes a design surface for the next carve:
  - fillets: a cylinder between two planes, a torus round a hole or boss rim (plane with the cylinder's axis square to
    it), a cylinder along a straight edge of a cylinder or between parallel cylinders;
  - chamfers: a plane, or a cone round a rim;
  - a sphere where three carved fillets of one radius meet.
  Each is kept with 6+ STL vertices on it within 5 um: off both faces for a fillet, on its rails for a chamfer (a
  chamfer strip has no other vertices). `sharp.carved_blend_surfaces` loads them (config `carved_blends`); their
  triangles then lie on a design surface, so the zone pass leaves them alone. All edges of one surface pair share
  the surface, so a partly built chain is carved whole.
- Test on A2/B: 44 surfaces (023 6, 024 6, 025 16, 012 9, 017 7). Skipped: 4 oblique or square cylinder pairs, and
  pairs with no STL vertices on the surface (probably edges the STL keeps sharp). 005 has nothing left to carve.
- Test on slide block (sharp stage, the first plane-pair version):

  | region | A2 result max / p95 mm | carved sharp solid max / p95 mm |
  |---|---|---|
  | R1 | 0.340 / 0.314 | 0.225 / 0.009 |
  | R2 | 0.278 / 0.244 | 0.027 / 0.002 |
  | C2 | 0.314 / 0.265 | 0.173 / 0.027 |
  | whole part | 0.361 / 0.247 | 0.361 / 0.194 |

  Volume 3,376.8 mm3 against the STL's 3,375.0 (A2 3,393).
- Faults found and fixed:
  - OpenCascade crashed natively in a wave's join (access violation, again in a fresh process with one unit order).
    The join now runs in its own process (`blocks2.join`) and retries once in reverse order.
  - Sewing can leave sliver solids inside the body (two of 0.022 mm3); the join fuses overlapping solids.
- From the performance session:
  - booleans built twice (the two-shape constructor builds, then Build again), the first build destructive. Taken:
    its splice patch (Right magazine front's splice then gives an accepted 118-face hybrid), and the same fix in
    `blocks.fuse_all` and the wall check (built once, non-destructive);
  - its blend-fit (`fastspine.py`) and post patches, which leave outputs identical;
  - not its blocks patch, since the unit worker now repairs and re-carves.
- `sharp.facet_cylinders` now finds the full magazines' 1.77 mm patch: a half-round channel, R 2.75 along the
  part's 15 degree direction, over 124 degrees. The accepted parts' lists are unchanged.

**Run C (2026-12-10 09:32-09:53, `rollout-carve-C/`): no result, three bugs of mine, fixed.**
- Unit repair let an OpenCascade exception through ("Bnd_Box is void" in ShapeFix_Shell, on units with carved tori).
  The worker died, so the first wave failed on 017, 023 and 024; their 26-34 "disagreeing walls" were the dead units'
  walls. Fix: `repair_unit` catches OCC errors, and the unit goes on to the fuzzy re-carve. 023's dead unit then ran
  to exit 0.
- Slide block: the join's overlap fuse turned 6 sewn solids into a shape with 0 solids, and it was accepted. Fix: the
  fuse must keep 1 or more solids, and an empty join counts as a failed attempt.
- Arm ran through, but OCC still refuses half of R1 and C1 elsewhere. The result is invalid, with 144 faces against
  v0.5.16's 95.
- The final table is unchanged (5 of 19, 22,114 faces).

### Per-part diagnosis (`final/diagnosis.md`: blocking stage, class, time and peak memory of each stage)

- **Lettering, too many design surfaces:** 006, 007.
- **Block fuse failed:** 005, 008, 012, 017, 023, 024, 025. On 008 one 3 mm block also passes 8 GB, a pathological
  splitter case. 005 has near-tangent void shells.
- **Blend not fitted:**
  - 004 Hebel: a free-form corner;
  - 016 left magazine rear: the r 1.5 and r 0.4 rounds and a chamfer are refused by OpenCascade;
  - 026 trigger: the tip is not a plain full round.
- **Local miss at a blend-footprint cell:** 015 and 022 in block mode, 88 um at one corner. A carving cell straddles
  an r 2 round's footprint and its STL samples vote air. The one-piece route passed both, so the table keeps those
  files. A wedge rule for mixed cells made it worse (12 cells flipped) and was reverted.
- **No gain:** 014 and 019. v0.5.16 is already near one face per design face.

### Work list towards a universal route

| class | what it needs |
|---|---|
| inconsistent block walls | walls placed where they cross no blend; reconcile straddling cells; then sew (`blocks.assemble`) instead of a boolean fuse |
| blend-footprint cells | a cell under a blend's footprint is decided by its STL samples; it needs the blend's own surface as a cutting surface, or a footprint test before the vote |
| blend not fitted | corner patches (vertex blends), full rounds (Fusion can make them, so the blend list carries them), retries in another feature order; the grouping pass for free-form corners |
| lettering | a region of its own (extrude or emboss), or v0.5.16 there |
| splitter pathologies | a size floor below which a block is left to v0.5.16 by splice |
| no gain | keep v0.5.16 |
| bicubic refit trade-off | the refit (1 um) helps a face that a delete must extend and hurts a face that is itself deleted in a chain. On left magazine front, F1 x>108 deletes only when F2's crossing pieces (F1's neighbours) are refitted; F2-whole deletes only when none of its own faces is refitted, since a refit loosens their edges from 3e-6 to 1.5e-4 mm. All three files (none, all 7, all but F2's crossing) are in `final-check/FUSION_CHECK.md`; the pilot (no refit) is final. Rule to try: refit only faces that border a blend chain, never the chain's own members. |

## Which parts suit this route

Good candidates are parts designed as prismatic or turned features with constant-radius fillets, rounds and
chamfers, whose design surfaces v0.5.16 already recognises: left magazine front and the other magazine parts,
Compressed_slider, Hebel/Hebelhalter-type brackets and washer. On those the route gives:
- one face per design face and per blend;
- radii and chamfer sizes that read as design values (r 2.0, r 1.0, 0.4 x 0.4) to sub-micrometre fits;
- a blend list that Fusion can replay as its own features.

Poor candidates:
- Lettering and spline walls (Magazine_body x2): no design surfaces to carve with.
- Free-form corner blends, such as slide block's dense corner patches: not rolling balls of two design surfaces.
  The grouping worker's fitted patches are the fallback there.
- Organic outlines.
- Any part whose design used features OpenCascade cannot make: full rounds, variable chamfers, chamfers with the
  tangent chain off. Fusion can make these, so the blend list may still work where OpenCascade's STEP does not.

## What an engine route would need

1. **Design surfaces** from the engine's own recognition, not from a v0.5.16 STEP. Add three things:
   - planar facet clusters, as with the counterbore bridge face here;
   - strips that are arcs;
   - the coaxial and tangency clean-up.
2. **A blend-aware sharp solid.** Classify cells against the blends' own wedges, built from each blend's two
   surfaces, instead of the reach heuristic. Small faces that blends consume, such as the trigger's step, need to
   come back from their design surface's support triangles.
3. **Feature order and propagation.**
   - Order: larger and structural blends first, then blends on blend edges. Retry permutations when OpenCascade
     fails or the STL check misses.
   - Know where a chain must stop, as at the trigger's tip. The blend list should say "tangent chain off" where
     needed, for Fusion's replay.
4. **Analytic blend faces.**
   - The rewrite here handles cylinders and tori whose OpenCascade approximation is within 0.2 um.
   - For crossing fillets, an exact rolling-ball surface (the engine's `rebuild_pipes.py` builds such surfaces)
     could replace OpenCascade's 3 um approximation.
5. **Speed.** Vectorise the spine fits; the zone pass should touch only cells near blends.
6. **A fallback.** Use this route when it passes its own STL check (vertices within about 5 um, both directions),
   and keep v0.5.16's result otherwise.

## Files

Left magazine front (`left_magazine_front/`):

| file | SHA-256 |
|---|---|
| `left_magazine_front-sharp.step` (73 faces) | 56e97d81321bdfac632c822907d8c345c97a1e37177b5bb679ef051d45b7ce17 |
| `left_magazine_front-features.step` (100 faces) | def402436b2add214089811700f8d283ceb319d25a203990556c5ca024233366 |
| `left_magazine_front-features-occ-bsplines.step` (before the cylinder rewrite) | b013a3535b9481f47b1b1b1c8c11314cbe5edb4e388dd3b8ed1da335a95df928 |

Also in that folder:
- `left_magazine_front-blends.json`: the blend list;
- `-features-faces.json` and `-sharp-faces.json`: the face lists;
- `check.json`: the STL check;
- `features.json` and `surfaces.json`: the inputs.

Trigger (`trigger/`):

| file | SHA-256 |
|---|---|
| `trigger-sharp-tip-arc.step` | 44cc47648bb4e49eda6e5b63d492f71d4c333c3e86ee3885ccbcbcf7dc795a33 |
| `trigger-sharp-flat-end.step` | 2a291fbb315a08ba91eb7601ef984f43090f7951ac22beacc99f697b1e1b70ab |
| `trigger-partial-occ.step` | f28b181c00e076e716347a6fac7e3608995d026945c061c25418e9e3f15fe017 |

Also in that folder: the configs, the feature list and `check.json`.

Scripts:

| script | what it does |
|---|---|
| `frlib.py` | reading and writing, checks, distances |
| `geom.py` | surfaces, snapping, spine solver |
| `surfaces.py` | face roles |
| `sharp.py` | design surfaces and the carved sharp solid |
| `blendfind.py` | blend patches |
| `blendfit.py` | per-edge blend sizes |
| `refillet.py` | OpenCascade blends in order |
| `toanalytic.py` | B-spline to cylinder or torus |
| `analytic.py` | how close B-spline faces are to analytic surfaces |
| `handoff.py` | blend list and face list for Fusion |
| `checkpart.py` | the STL check |
| `render.py` | pictures |

Intermediate files are in `out/`.

**Usage, left magazine front:**

```
sharp.py <v0.5.16 step> <stl> out/lmf2
blendfit.py out/lmf2-sharp.step <stl> out/lmf2-surfaces.json out/lmf-blendfit.json
refillet.py out/lmf2-sharp.step out/lmf2-surfaces.json out/lmf-features.json out/lmf2
toanalytic.py out/lmf2-occ.step out/lmf2-surfaces.json out/lmf-blendfit.json 1.0,2.0 out/lmf2-ana.step
handoff.py blends ...
checkpart.py <stl> <step> [<v0.5.16 step>]
```

The feature list (`out/lmf-features.json`) is written by hand from blendfit's output. Grouping edges into features
automatically is not done yet.

## Bounded whole-part carve (2026-12-10 afternoon and evening)

The user's direction, via the original session: "go back to the whole thing carving as opposed to regions or blocks,
and just find an optimized way of doing that". `bounded.py` carves the whole part in one splitter call. Each design
surface is cut to its STL support plus 3 mm, instead of 4 x the part's diagonal. It is opt-in and not in the release:
in a part's config, `carve: "bounded"` makes `batch.py` run it in place of `sharp.py`, and the default is unchanged.

How it works:
- **Tools.** A plane becomes the dilated convex hull of its support. A cylinder, cone or torus becomes its parameter
  ranges, widened. A sphere, or a surface with no support, stays whole.
- **Internal faces.** A tool that ends inside a cell becomes an INTERNAL face, which the boundary leaves out.
- **Re-split rounds.**
  1. A tool whose internal faces hold STL triangles lying on it is extended across that cell: the cell's box corners
     join its footprint, and after 3 tries the tool is made whole.
  2. A mixed cell has 2 or more samples on each side. Segments between its material and air samples hit the STL
     triangles that name the surface to extend. A round's two faces are extended once only, since no tool makes the
     round itself. Surfaces that already bound the cell are skipped.
- **Votes.** Each cell gets 8 seeded samples, taken in parallel workers that read the split from a .brep. The seed
  comes from the cell's signature (volume and centre of mass), so a cell a re-split leaves as it was keeps its votes.
  On slide block that cut the carve from 1,088 s to 375 s.
- **After the carve.** The zone pass and merge run as in `sharp.py`.

**Proof test** (`bounded_compare.py`): both carves from the same design surfaces and code, judged by the STL. The
judge is 200,000 samples: the material each solid has that the STL lacks, and the STL material it lacks.

| part | cells, full-extent -> bounded | full-extent: extra / missing mm3 | bounded: extra / missing mm3 | time |
|---|---|---|---|---|
| 010 pikatinirail | 607 -> 243 | 0.0 / 2.9 (identical solids) | 0.0 / 2.9 | 5 s -> 10 s |
| 027 washer | 30 -> 21 | 4.2 / 0.1 (identical) | 4.2 / 0.1 | 6 s -> 9 s |
| 011 pikatinirail_lang | 755 -> 261 | 0.0 / 94.4 (a cross slot cut away) | 0.0 / 3.7 | 6 s -> 11 s |
| 005 Hebelhalter | 11,065 -> 1,475 | 24.0 / 35.7 (its STEP reads back as an open shell) | 20.5 / 51.5 | 143 s -> 142 s |
| 025 slide block | 7,725 -> 5,355 | 25.3 / 8.6 | 24.8 / 9.5 | 328 s -> 1,088 s |

**Design-list noise** broke both carves: facet planes of curved walls taken as design faces. There are two opt-in
clean-ups in `sharp.design_surfaces`. Neither changes 010, 011, 027, 015 or 022.
- **`join_facets`:** a plane whose vertices lie ON a curved design surface (within 5 um), facing along its normal at
  each, joins that surface (6 chord facets on slide block, 1 on Hebelhalter). At 0.15 mm it took slide block's tab top
  and bottom for facets. Those are z = 6 and 18, 1.3 mm wide between their R 1.25 rounds: real flats, exactly tangent
  to the R 6 rod.
- **`drop_facet_fans`:** unsnapped planes of 6 vertices or fewer, under 1 mm wide, linked by smooth v0.5.16 edges
  (Hebelhalter's 25 single facets of its free-form round). A fan within 0.15 mm of a curved design surface, facing
  along its normal, joins it. Otherwise it is kept as tools, or left out when a facet sheet cuts there. Left out
  without a sheet, nothing cut Hebelhalter's round, and both carves went 69-276 mm3 over the STL.

**Edges and corners**, with the corner-solver session's modules in `release/carve-corners/`, called read-only:
- `zone_rule: "corners"` (`sharp.CornerRule`): a cell near a blend is decided at the design edge the blend replaced.
  - The patch within 3 mm names the surfaces it borders.
  - The edge's convexity comes from the blend's own vertices, or from the STL at a sharp edge (sharp_edge_convexity).
  - A convex edge keeps material on both surfaces' material sides; a concave edge keeps either. wedge_side kept
    "both" always.
- `blend_cells: true`: the corner-solver's decide_blend_cells, after the zone pass.

**Facet sheets** (`sheets: true`): a blend patch that no rule can decide, as a whole or locally (an R1 chain along an
outline is undecided as a whole, but every piece of it reads as a round), of 20 triangles or more, is cut with its own
STL triangles (`sheets.facet_sheet`, border snapped onto the walls).
- **Chord gap.** A straight border edge on a curved wall runs inside it by its chord's sagitta. On Hebelhalter's r 6
  wall that was up to 1.8 um, enough for the splitter to leave 354 of the sheet's faces INTERNAL, even with every
  design surface at full extent. Those edges now carry 2 x the gap as tolerance, and the sheet divides every cell.
- **Walls.** Where a sheet ends inside a cell, the walls its border lies on are extended across that cell.
- **Merge.** The shipped grouping pass (`flatface.grouping.merge_smooth_patches`, read-only) then merges the sheet's
  triangle faces: Hebelhalter's sharp solid goes from 756 to 36 faces, valid, unchanged against the STL, in 11 s.

**Hebelhalter at the sharp stage, by version:**

| version | cells | extra / missing mm3 | time, peak |
|---|---|---|---|
| bounded, fan planes as tools | 1,475 | 20.5 / 51.5 | 142 s, 1.8 GB |
| bounded, sheet as built | 108 | 148.0 / 5.0 | 16 s |
| bounded, sheet with the chord-gap tolerance | 84 | 18.5 / 5.0 | 20 s, 0.28 GB |

**Full route with the bounded carve** (`rollout-bounded-1/`, 8 workers, all the options above):

| part | route | faces (v0.5.16) | STL max / p95 um | time s |
|---|---|---|---|---|
| 010 pikatinirail | feature rebuild | 59 (60) | 0.3 / 0.0 | 39 |
| 011 pikatinirail_lang | feature rebuild | 72 (92) | 1.1 / 0.4 | 38 |
| 027 washer | feature rebuild | 10 (147) | 4.9 / 3.3 | 42 |
| 005 Hebelhalter | v0.5.16 (fallback) | 38 (717) | 179.5 / 0.7 | 140 |
| 025 slide block | v0.5.16 (fallback) | 682 (3,013) | 498 / 251 | 519 |

- The three accepted parts reproduce the final table's files exactly: same faces and volumes, boolean difference
  0.00000 mm3 both ways.
- Slide block: OpenCascade refuses its R1 r 1.25 rounds as before. Its carved blends (`carve_blends.py`) were not
  in this config.

**Hebelhalter, single-process runs that followed** (`rollout-bounded-3` to `-6`):

| change | faces | STL max / p95 um | result to STL max um | volume vs v0.5.16 mm3 |
|---|---|---|---|---|
| as above | 38 | 179.5 / 0.7 | 1,240 | +14.4 |
| stock margin 1 -> 5 mm (`stock_margin`) | 38 | 179.5 / 0.8 | 256 | +3.0 |
| + snapped fits (`features_snapped_fits`) | 39 | 94.4 / 0.8 | 99 | +0.4 |

- **Stock margin.** An r 1 round in a 148 degree corner at the part's top has its design edge 3.5-4 mm from the
  round, 3.1 mm above the STL's top. The stock box ended 1 mm above the STL, so the carve cut the corner flat, and the
  r 1 fillet had no edge. With 5 mm, the edge forms, OpenCascade builds the round on all 4 edges, and the 1.24 mm miss
  is gone.
- **Snapped fits.** Blendfit's r 2 fit on the edge between the two outer arcs has 4 blend vertices. The free fit
  wanders (r 1.865, rms 14 um), but r 2.0 holds them within 2.1 um. features_auto now takes such a fit, opt-in, and
  the r 2 fillet is built there.
- **What is left** is the bottom corner's middle slab (y -4.2..6.2), at 94 um. There the round runs from the R 24.7
  cylinder to the x = -101 wall, while in the outer slabs it meets the outer arc (R 41.825). The arc passes within
  60 um of the round's middle, so 4 STL triangles there are "owned" by it, splitting the round in two. The STL's
  round triangles are also strips over the whole y range, so no local reading names the wall. The sharp solid keeps
  the arc's edge across the middle slab. Handed to the corner-solver session.
- **Also tried, no effect on Hebelhalter (kept opt-in):**
  - `zone_points`: each sample point under a blend takes the local corner rule. A reading whose design edge lies over
    6 mm from the round, or from the point, is rejected.
  - `bounded_corner_feet`: before the first split, the surfaces a blend rolls between are extended to the design
    edge (or corner) it replaced.

Traps:
- **"INVALID" may be tolerances only.** Slide block's full-extent sharp solid, invalid in the run, reads back from
  its STEP as one valid solid (the reader heals it).
- **Don't edit code mid-run.** Never edit `bounded.py` or `sharp.py` while a bounded run is going: its classify
  workers import them again.
- **Facets are not design faces.** A facet plane of a curved wall, or a fan of them, is a tool that slivers against
  the wall or multiplies cells.
- **The stock box can cut corners.** A sharp solid's convex corners can lie outside the STL's box: give the stock
  margin room for the blends' design edges.

Open: the big parts (Right magazine and others) wait for the coordinator's go; slide block with its carved blends; a
B-spline sheet in place of the facet sheet (the grouping session's fitter); the zone pass and blend-cell pass are
single-process (154-192 s on slide block).
