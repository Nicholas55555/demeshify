# Grouping pass: smooth patches of leftover facets as single faces with exact borders

December 9, 2026. A post-pass prototype on v0.5.16-preview's STEP outputs. The engine (`flatface/`) is unchanged.
Everything is in this folder, run with the project's `.build-venv` Python (`-I`), STL paths read from the v0.5.16 run
reports.

## Status (paused 2026-12-09, at the user's direction)

The user put the feature-rebuild route, with design snapping first, ahead of this pass. Grouping is a card to
integrate later, for what that route cannot do: lettering, free-form blends, and parts or regions without
recognisable features. Where to pick it up:

- **The set to use: `fusion-v3/`** (run8 + run9, with surface margins). Fusion check
  `../grouping-check/v3/FUSION_CHECK.md`:
  - every plane offset works at least as well as on v0.5.16, including the last regression (Right magazine rear's
    plane 3,083.9 at +0.2: +616.742 against v0.5.16's +616.78), and three that fail on v0.5.16 now work;
  - the rear's must-pass set is 10/10 on both variants;
  - Fusion's face counts fall within the estimated ranges, and the Magazine bodies import in 21 s and 13 s (v0.5.16:
    15 s and 12.5 s).
- **Volumes:** Fusion's very-high-accuracy volume reads -11.94 mm3 against v0.5.16 on Magazine_body_200mm_1 and
  +5.20 mm3 on Magazine_body. OpenCascade measures the files themselves at -1.37 / -1.53 / -1.68 mm3
  (default quadrature / adaptive / 1 um tessellation) and +1.40 mm3 (quadrature). So the geometry changes by about
  1.4 mm3; the rest is how Fusion imports or integrates some new B-spline faces. Its figure fell as the folds were
  removed (fusion-final -16.87).
- **Open:**
  - splitting creased faces along their knot lines, so the face count is right before Fusion splits them;
  - exact planes for near-flat patches.
- **New free-form faces are fixed geometry in Fusion.** In the v2 check, the largest new face of each part deleted
  and the next one mostly did not. No new face could be offset. One delete was silently broken (Fusion said ok, but
  the body was wrong), as Hebelhalter's three walls deleted together had been in part 1.
- **Merge order:** design snap -> feature rebuild / re-fillets -> this pass on the facets still left. The rules
  that keep the neighbours editable are listed under "Putting it into the engine".

## Engine merge kit (prepared 2026-12-10 for Demeshify v0.6.0; `engine/README.md`)

Grouping ships as an opt-in setting, off by default: "Merge smooth facet patches (experimental)".
- **The kit** (`engine/`):
  - `flatface/grouping/` (12 modules);
  - `apply_hook.py`: anchored edits to `rebuild.py`, the rebuild panel and the report;
  - `tests/test_grouping.py`: synthetic pillow box, 4 tests;
  - `check_parts.py`: the 19-part check after the merge.
- **Status:**
  - Every anchor is found once in the project.
  - Applied to a scratch copy of the engine (`engine/test-copy/`), all 4 tests pass.
  - The setting off gives the default output exactly (STEP identical once the FILE_NAME time is blanked).
  - The project itself is untouched; the merge waits for the original session's go.
- **What the setting does:** it runs after the final check has accepted a solid from the STL-surface route or the
  splice, on that STEP read back. The merged solid then passes the same final check, or the result stays as before.
- **A v3 weakness the test part found (`ONE_SPLIT_PER_TURN`, off by default).** v3 starts a border run at every
  vertex the windowed turning marks near a sharp corner, so each side gets a one-edge piece at both ends. The face
  then creases along those joints:
  - the pillow's one face had 4 kinked knot lines (26-33 degrees; Fusion would make it 9 faces);
  - one run per turn makes it clean: 0 creases, 12 -> 4 edges, face-to-STL 9.2 -> 6.0 um.

  This likely accounts for many of Fusion's extra faces on the real parts. Switching it on needs the 19 parts and a
  Fusion check, since it changes the results Fusion approved.

## Demeshify 0.6.0 as merged: the check (2026-12-10; `engine/merge-check/`)

Merged into the live tree at 13:27, with a time fix at 13:35. The time estimate is now per face, not per STL
triangle, and the deadline is also checked before assembly, before the margins and before the final check.

- **Suite:** 188/188 on the live tree, 183 project tests plus 5 grouping tests (`tests-final.log`).
- **Setting off equals the pre-merge engine** on Hebelhalter, washer, left magazine front, trigger and
  Magazine_body_200mm_1: the STEP is byte-identical once the FILE_NAME time is blanked, and the result figures are
  identical.
- **Setting on, 19 parts:** all accepted, 25,702 -> 23,261 faces, 9.5% fewer (v3 on v0.5.16: 17.9%).
  - 9 parts merge as v3. Hebelhalter, arm, left/right magazine front, Right magazine rear and slide block give
    exactly v3's reduction; Magazine_body (-1526 vs -1542), Magazine_body_200mm_2 (-78 vs -95) and
    pikatinirail_lang (-16 vs -20) start from a solid the noise fixes changed.
  - **5 parts are set aside by the engine's final check:** trigger (v3 -93), Magazine_body_200mm_1 (v3 -1870),
    Left magazine (-94), Right magazine (-96) and left magazine rear (-29). The check is `self_check`,
    BRepAlgoAPI_Check for self-interference and small edges. The pass itself had only run BRepCheck_Analyzer.
    The result is then exactly the default (checked on the trigger and Magazine_body_200mm_1), with a report line.
  - 5 parts have nothing to merge.
- **Diagnosis** (`engine/why_set_aside.py`, `engine/pair_detail.py`; `merge-check/diagnosis/`). It is always
  BOPAlgo_SelfIntersect between a new B-spline face and a neighbouring plane, never "edges too short".
  - The two faces share exactly one edge.
  - The only place they cross is that edge (section = the edge, within 1e-15 mm), so no face pokes through
    anything. The kernel's interference test does not accept the border as their common edge: the edge most likely
    does not lie on one of its surfaces within its stated tolerance, or the faces meet too shallowly.
  - **Trigger:** a 0.29 mm2 B-spline face against a 0.0065 mm2 sliver facet, over a 0.33 mm edge. It fails only
    after the STEP round trip; in memory the check passes.
  - **Left magazine rear:** one 39.7 mm2 B-spline face against planes of 743 mm2 (3.44 mm edge) and 515 mm2
    (0.40 mm edge). It fails in memory as well.
- **For 0.6.1:** inside the pass, run the engine's `self_check` on the merged solid as reopened from its STEP. Refuse
  the patch of each flagged new face (or tighten that border: edge tolerance, or the angle at it), and plan again.
  The coordinator decided this goes after 0.6.0; the release notes say "about 10%" and list the set-aside.

## Called by the feature route (2026-12-10; `engine/caller_check.py`, `engine/caller-checks/`)

The feature-rebuild route calls `merge_smooth_patches` on its own carved solid. Its doubly curved blend patches are
cut as facet sheets, and the pass turns them into B-spline faces: Hebelhalter 756 -> 36 faces, 11 s. Questions it
raised, checked on its `rollout-bounded-1/005-Hebelhalter` files:

- **Chord estimate.** The pass takes the 99th percentile distance to the STL of points on the solid's largest
  analytic curved faces. It uses it for one limit only: a new face may stray max(0.01, 1.5 x chord) from the STL's
  triangles between vertices (every STL vertex on it stays within 5 um regardless).
  - On a sharp solid this measures the missing blends, not the STL: 0.285 mm, from two design cylinders that run
    into corners the STL rounds off (median 8 um, max 0.285 mm). The STL route measures 0.0089 mm on the same part.
  - The faces were good anyway (0.0106 mm, against the STL route's own limit of 0.0133 mm), but the limit was 32x
    looser (0.427 mm).
  - For 0.6.1: a `chord_error=` keyword, or a robust estimate. Meanwhile a caller can patch `merge._Pass._chord_error`.
- **Creases.** The figures are the same as on the STL route: creased_faces 2, fusion_split_estimate 6.
  - Most kinked lines are 4-8 deg, from short border pieces at the patch corners.
  - F36 (60.9 mm2) folds up to 104 deg along one knot line across 98% of the face: the triangles turn a real corner.
    The fold rule only refuses folds over 150 deg.
  - `ONE_SPLIT_PER_TURN`: estimate 6 -> 3, new edges 18 -> 12, faces to the STL 0.0106 mm, self_check passes. The fold
    stays.
- **Engine check.** `self_check` passes on the merged solid and on the route's filleted one, both as read and after a
  STEP round trip.
- **OpenCascade fillets along the new faces' borders fail on Hebelhalter.** Each trial is a whole chain at r 0.5, 1
  and 2, in its own process.
  - Every chain failed: 19 refused within a second (ChFiDS_Error or a faulty vertex), and 2 at r 2 were still
    running after 120 s. With `ONE_SPLIT_PER_TURN` all still fail, but quickly.
  - Synthetic pillow control: fillets along the border build while the fillet's contact stays clear of kinked knot
    lines. v3's corner pieces leave lines about 0.6 mm inside the face: r 0.25 and 0.5 build, r 1 fails
    (WalkingFailure). With `ONE_SPLIT_PER_TURN` there are no kinked lines and every radius builds.
  - Wall edges that only end at the new face build at every radius, in both layouts.
  - On Hebelhalter the kinked lines lie 0.3-0.6 mm inside the sides, and F36's fold crosses both long sides.
  - Conclusion: smooth new faces need no kinked knot line within a fillet's reach of their borders. That means
    `ONE_SPLIT_PER_TURN`, plus cutting faces at real folds (open since the Fusion checks).
- **A fit before the carve (asked).** No entry point exists. The four-sided fitter takes its sides from the carved
  solid's edges, and the joints of those sides cause the kinked lines.
  - What would suit a carve tool: one smooth (C2) B-spline fitted to the patch's points with a free border, run past
    the walls and trimmed by the carve, so the boolean makes the edges.
  - Where the patch meets its walls at real angles (Hebelhalter: 69-99 deg), that leaves no C0 lines. A real fold
    needs two surfaces.
  - Not built; offered as a prototype.

## Post-pass on the feature route's spliced files (prepared 2026-12-10, not run yet)

The original session asked for grouping as a post-pass on the feature route's `hybrid.step` files (trigger first),
for the "blend not fitted" class (`../../SYNTHESIS.md`: 2,742 triangles, 2,319 of them on the trigger).
- **Tools:** `run_hybrid.sh <hybrid.step> <part> <out dir>` runs one part, one process. It applies the v3 rules
  (pass, surface margins, face lists, `fusion-lists.json`) and measures against the hybrid. `run_part.py --part`
  finds the STL when the file is not named after the part. `hybrid_report.py` sorts the tangency refusals by
  whether the face met is the feature route's or v0.5.16's.
- **The hybrids so far** (`../feature-rebuild/rollout-blocks-all/`) all pass the feature route's check, but its
  splice boxes keep most of v0.5.16:

  | part | hybrid faces (v0.5.16) | triangles | expected from the post-pass |
  |---|---|---|---|
  | trigger | 2,610 (2,618) | 2,409 | about what v3 gave on v0.5.16 (2,525) |
  | left rear | 501 (501) | 286 | about what v3 gave on v0.5.16 (472) |
  | Hebel | 220 (220) | 175 | nothing: its one patch has a pinched boundary |
  | Right magazine front | 1,960 (1,993) | 1,776 | not needed: the accepted feature result has 107 faces |

  `rollout-blocks/024-Right_magazine/hybrid.step` misses the STL by up to 4 mm, so it is not an input.
- **What stops it:**
  - Exact feature faces are never grouped; they are kept neighbours.
  - Those that are analytic (cylinders, tori from `toanalytic.py`) and at least 10 mm2 count as design faces, so a
    patch tangent to them is refused. The bicubic B-spline blends do not count.
  - On the trigger, count triangles, not patches. v3's 6 tangency refusals hold 1,938 of its 2,418 triangles; its
    folds, 12 refusals plus cuts, about 580.
    - The patches refused for tangency are blends: two of 718 and 673 triangles tangent to cylinder 49 (137 mm2),
      the others tangent to cylinder 43 (16 mm2) and two cones (12 mm2).
    - The feature route rebuilds all of those exactly except the tip's full round (its two-body trigger: 99 faces).
    - So in a combined file, grouping's share of the trigger is the tip region. That region also meets exact faces
      tangentially, and the surface margins do not help there: a tangent face's straight continuation lies in the
      offset face's own plane.
  - Prepared for folds (switchable, `run_part.py --set NAME=0`; not tested yet):
    - `STRIP_LAYOUT`: when a patch's border alternates rails (runs tangent to kept faces) and ends in exactly four
      stretches, the corners go at the four switches. u then runs along the rails however they bend. Corners chosen
      by turning had put a sharp bend of a rail in a corner and a real end of the strip mid-side, where the face
      folds ("crease 179 deg from a side joint").
    - `SPLIT_TO_CORNER`: the fold fallback cuts towards another real corner (turn over 45 degrees) first, so both
      pieces stay four-sided.
    - `patch_census.py` maps a part's patches (turns, contacts, strips, tangency, outcome) and renders them.
  - **Trigger tests, 2026-12-10 05:06-05:15** (v0.5.16's trigger; `out/census-trigger/`, `out/check10/`,
    `out/check11/`):
    - The census shows the tip lies inside patches 0 and 1: the bottom and top strips, 718 and 673 triangles. Each
      holds the back-edge chain (chamfer, r 4, 0.3 chamfer) running along the outline and round the tip. Both were
      refused for tangency to face 49, the R 40 outline wall (radius 40.000, axis z through (-48.63, -3.19),
      137 mm2, coaxial with R 47). They also meet the R 3.5 tip arcs tangentially (faces 21, 48, 46).
      - Patches 2 and 8 (296 triangles) are tangent to face 43, the R 12.24 wall of the pivot family.
      - Patches 4 and 5 (251) are the 0.3 chamfer bands along R 47, tangent to chamfer cones 9 and 10.
      - The folding patches are small front details.
    - Results against run9 (2,525 faces, 2,319 triangles):

      | run | faces | triangles | new faces | fold refusals | notes |
      |---|---|---|---|---|---|
      | `STRIP_LAYOUT` + `SPLIT_TO_CORNER` | 2,601 | 2,399 | 5 | 18 | worse; which change hurts is not separated yet |
      | `RELAX_BLENDS` (run9 layout) | 2,514 | 2,308 | 12 | 29 (41 cuts) | patches 0 and 1 now fold |

      All valid and closed, STL vertices within 2.23 um.
    - In the relaxed run, the tip patches pass the tangency check but fold: their normals spread 119 degrees and
      their boundaries turn over 30 degrees 13-16 times. They are strips, though (four switches between tangent
      rails and ends), which is the case `STRIP_LAYOUT` is for. Untested so far: `RELAX_BLENDS` with `STRIP_LAYOUT`.
    - The blend test is too loose. A tangent share of at least 0.4 also calls the R 40 wall (0.67) and the R 12.24
      pivot wall (1.00) blends, since their own edges are rounded. Hence `BLEND_MAX_RADIUS` 5 mm (cylinder or sphere
      radius, torus tube): the walls stay protected and the R 3.5 arcs still pass. That is now the general rule when
      `RELAX_BLENDS` is on; it stays off by default.
    - **Combined test (05:16-05:24, `out/check12/`):** `RELAX_BLENDS` with `STRIP_LAYOUT`, the radius cap lifted so
      that R 40 passes as before.
      - The tip patches 0 and 1 still fold: crease 179 degrees along a knot line from a side joint, then cut and
        refused. Corners at the rail switches do not help. The rails themselves turn back where the back chain
        wraps round the tip, and a four-sided face cannot take a hairpin inside a side.
      - Result: 2,531 faces (run9 2,525).
      - The trigger's tip therefore waits for the feature route and a proper tip model; grouping stops there.
    - **Which layout change hurt:**
      - Every top-level patch ends the same in run9 and in the layout run. The loss is all in the cut pieces: run9
        applied 9 of them, the layout run 4.
      - Both changes act on the cuts. `SPLIT_TO_CORNER` chooses them directly; `STRIP_LAYOUT` changes the corners,
        which the cuts avoid.
      - The only clean comparison (check11 against check12, which differ in `STRIP_LAYOUT` alone) puts the strip
        layout's cost at 17 faces; the corner-aimed cuts apparently cost more.
      - Neither helps the trigger, so both are off by default (the code stays).

## Results (final: `out/run8/` for all 19 parts, with the fixes from the Fusion check; `out/run9/` for the 5 parts that had faces folding over 150 degrees; code frozen in each folder's `code/`; tables `out/final2-summary.md`, `out/final2-summary-pass.md`)

**All 19 STL-surface parts: 25,984 -> 21,324 faces (-18 %); STL triangles left 17,528 -> 15,698.** Fusion will split
some new faces along creases inside them: an estimated 482-769 more (knot lines kinked over 4 / over 1 degree), so
about 21,800-22,100 faces there (-16 % to -15 %).
- Every result is valid and closed, with as many solids as v0.5.16 (arm is two solids).
- Every STL vertex is within 3.2 um of the result. v0.5.16 has up to 3.0 um, and the worst increase is 0.55 um, on
  Hebelhalter. Magazine_body_200mm_1's 461 um vertex is the same in v0.5.16.
- New edges lie on both their faces within 1e-6 mm wherever the neighbours meet each other.
- 44 new edges state a gap above 1e-6 mm (largest 3.1 um), all ending at a pinned junction (38 in all): one where two
  of v0.5.16's own faces do not meet, so the border curve keeps that gap at its end.
- Edges stating a gap, over the 14 changed parts: 5,228 -> 5,128.
- No zero-length edges. No part has more slivers than v0.5.16, and `new_slivers.py` finds no sliver the pass made.
- Five parts are unchanged:
  - pikatinirail, Compressed_slider and Picatinny Rail have no patch of two or more facets;
  - Hebel's one patch has a pinched boundary;
  - both washer bands are refused (below).
- **Before the Fusion check** (run7): 25,984 -> 19,466 (-25 %). But Fusion split creased faces, counting 318 more
  faces than OpenCascade on the nine part-1 files, and two planes on Magazine_body_200mm_2 could no longer be offset.
  Some faces also folded back on themselves along a knot line. The Fusion section below has the causes. The run5-run7
  tables are in `out/final-summary*.md`.

### Pilots

| part | faces | 3-edge planar faces | largest / p95 STL vertex distance | volume | what happened |
|---|---|---|---|---|---|
| 027-washer | 147 -> 147 | 101 -> 101 | 2.81 um | - | Both chamfer bands refused, and so are their halves. v0.5.16's two chamfer cones are 3-5 um off the STL, so a band face that meets them exactly cannot also hold its vertices within 5 um: fit misses by 12-24 um, normals at 5-57 %. An earlier version without the face-to-STL check reached 13 faces (worst vertex 3.15 um), but its bands strayed up to 69 um from the STL triangles between the vertices. |
| 005-Hebelhalter | 717 -> **46** | 631 -> 5 | 0.87 / 0.45 um (v0.5.16 0.32 / 0.15) | +0.069 mm3 | The 673-triangle recess wall is one ring, cut into two B-spline faces of 58 and 61 mm2, within 10.9 um of the STL triangles (chord error 8.8 um). All 18 new edges exact. Two 3-triangle patches refused: tangent to planes of 13.5 and 23.6 mm2. The wall faces crease inside (up to 126 degrees, where the recess wall turns a corner); Fusion split the earlier version of one of them in two. |
| 025-slide_block | 3,013 -> **2,918** | 2,855 -> 2,761 | 2.98 / 0.52 um (2.98 / 0.51) | +0.006 mm3 | 48 patches gave 8 new faces plus one absorbed patch; 14 cut in two after a fold; 25 refused: 13 tangent to design faces, 9 folding over 150 degrees. Run5 had 1,907 faces here, but most of its blends met their design faces tangentially, which Fusion cannot offset next to, and some folded. |

### Every part

| part | faces v0.5.16 | faces | triangles v0.5.16 | triangles | gap edges v0.5.16 | gap edges | largest gap mm | STL vertex max um (v0.5.16) | p95 um (v0.5.16) | valid, closed, solids as v0.5.16 | volume change mm3 | slivers (v0.5.16) | zero-length edges | patches done / refused | pass s (v0.5.16 run s) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 005-Hebelhalter | 717 | 46 | 631 | 5 | 21 | 5 | 0.0089 | 0.87 (0.32) | 0.45 (0.15) | yes | +0.0689 | 0 (4) | 0 | 2 / 2 | 21.4 (8.9) |
| 006-Magazine_body | 5090 | 3548 | 2183 | 2013 | 474 | 447 | 0.0360 | 3.20 (3.01) | 0.07 (0.06) | yes | +1.3420 | 363 (366) | 0 | 229 / 116 | 300.0 (181.3) |
| 007-Magazine_body_200mm_1 | 5101 | 3231 | 2383 | 1941 | 568 | 547 | 0.0283 | 461.09 (461.09) | 0.11 (0.07) | yes | -1.3460 | 417 (435) | 0 | 233 / 93 | 382.3 (214.2) |
| 008-Magazine_body_200mm_2 | 292 | 197 | 77 | 27 | 12 | 0 | 0.0000 | 0.58 (0.58) | 0.01 (0.01) | yes | +0.0384 | 1 (4) | 0 | 16 / 10 | 14.5 (22.2) |
| 011-pikatinirail_lang | 92 | 72 | 40 | 0 | 0 | 0 | 0.0000 | 0.01 (0.01) | 0.00 (0.00) | yes | -0.0000 | 0 (0) | 0 | 20 / 0 | 4.7 (14.2) |
| 012-arm | 95 | 90 | 10 | 0 | 48 | 48 | 0.0024 | 0.00 (0.00) | 0.00 (0.00) | yes | -0.0000 | 0 (0) | 0 | 5 / 0 | 4.2 (73.7) |
| 015-left_magazine_front | 1926 | 1922 | 1761 | 1755 | 330 | 330 | 0.0051 | 2.92 (2.92) | 0.14 (0.14) | yes | +0.0005 | 283 (283) | 0 | 3 / 5 | 21.0 (26.7) |
| 016-left_magazine_rear | 501 | 472 | 284 | 248 | 282 | 279 | 0.0106 | 2.42 (2.42) | 0.23 (0.23) | yes | +0.0787 | 75 (80) | 0 | 9 / 8 | 16.2 (73.8) |
| 017-Left_magazine | 1538 | 1444 | 1273 | 1168 | 491 | 488 | 0.0134 | 2.48 (2.48) | 0.23 (0.23) | yes | +0.1980 | 109 (117) | 0 | 14 / 9 | 31.2 (89.7) |
| 022-Right_magazine_front_ | 1993 | 1990 | 1819 | 1816 | 406 | 408 | 0.0054 | 1.83 (1.83) | 0.11 (0.11) | yes | +0.0001 | 280 (280) | 0 | 1 / 6 | 19.3 (25.3) |
| 023-Right_magazine_rear | 696 | 653 | 428 | 381 | 448 | 446 | 0.0106 | 2.61 (2.61) | 0.19 (0.19) | yes | -0.1449 | 124 (141) | 0 | 13 / 16 | 33.9 (61.2) |
| 024-Right_magazine | 1681 | 1585 | 1366 | 1264 | 585 | 588 | 0.0134 | 2.93 (2.93) | 0.16 (0.16) | yes | +0.3086 | 126 (132) | 0 | 15 / 14 | 56.8 (82.4) |
| 025-slide_block | 3013 | 2918 | 2855 | 2761 | 1112 | 1103 | 0.0100 | 2.98 (2.98) | 0.52 (0.51) | yes | +0.0057 | 710 (719) | 0 | 9 / 25 | 84.8 (44.6) |
| 026-trigger | 2618 | 2525 | 2418 | 2319 | 451 | 439 | 0.0102 | 2.23 (2.23) | 0.11 (0.09) | yes | +0.0112 | 399 (468) | 0 | 10 / 21 | 69.5 (47.2) |
| **total** | **25353** | **20693** | **17528** | **15698** | **5228** | **5128** | | | | | | | | **579 / 325** | |

Refusals by reason: area changes 125, tangent to kept face 110, face creases 54, (cut in two after: face creases) 45, border curve strays 11, face strays 10, border curve lies 6, pinched boundary 5, (cut in two after: face normal disagrees) 4, (cut in two after: face strays) 2, (cut in two after: area changes) 2, corners 1, faulty face 1, several boundary loops 1, face normal disagrees 1

What the pass did per part:

| part | patches | absorbed | free-form faces | cut in two | refused | new edges | new edges over 1e-6 mm (all at junctions v0.5.16 left open) | largest new-edge gap um | junctions moved / pinned | chord error um | largest face-to-STL um (limit) | faces creasing > 4 deg inside (worst deg) | extra faces Fusion will split off (estimate) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 004-Hebel | 1 | 0 | 0 | 0 | 1 | - | - | - | - / - | - | - | - | - |
| 005-Hebelhalter | 4 | 0 | 2 | 0 | 2 | 18 | 0 | 0.000 | 3 / 0 | 8.8 | 10.9 (13.3) | 2 (125.5) | 6 |
| 006-Magazine_body | 363 | 0 | 229 | 18 | 116 | 1279 | 4 | 0.154 | 12 / 4 | 44.3 | 56.5 (66.4) | 100 (103.5) | 185 |
| 007-Magazine_body_200mm_1 | 331 | 4 | 229 | 5 | 93 | 1284 | 2 | 0.003 | 14 / 1 | 28.2 | 34.2 (42.3) | 101 (141.3) | 182 |
| 008-Magazine_body_200mm_2 | 26 | 3 | 13 | 0 | 10 | 85 | 0 | 0.001 | 8 / 0 | 21.9 | 13.9 (32.8) | 6 (21.9) | 12 |
| 010-pikatinirail | 0 | 0 | 0 | 0 | 0 | - | - | - | - / - | - | - | - | - |
| 011-pikatinirail_lang | 20 | 0 | 20 | 0 | 0 | 76 | 0 | 0.000 | 0 / 0 | 11.9 | 0.0 (17.8) | 0 (0.0) | 0 |
| 012-arm | 5 | 0 | 5 | 0 | 0 | 20 | 0 | 0.000 | 0 / 0 | 3.4 | 0.0 (10.0) | 0 (0.0) | 0 |
| 014-Compressed_slider | 0 | 0 | 0 | 0 | 0 | - | - | - | - / - | - | - | - | - |
| 015-left_magazine_front | 8 | 0 | 3 | 0 | 5 | 13 | 0 | 0.000 | 0 / 0 | 5.0 | 0.0 (10.0) | 0 (0.0) | 0 |
| 016-left_magazine_rear | 17 | 0 | 9 | 0 | 8 | 51 | 1 | 0.342 | 2 / 1 | 9.7 | 10.8 (14.6) | 4 (95.3) | 6 |
| 017-Left_magazine | 23 | 0 | 14 | 0 | 9 | 82 | 1 | 0.381 | 2 / 1 | 12.4 | 15.5 (18.7) | 6 (95.4) | 14 |
| 019-Picatinny_Rail__v1 | 0 | 0 | 0 | 0 | 0 | - | - | - | - / - | - | - | - | - |
| 022-Right_magazine_front_ | 7 | 1 | 0 | 0 | 6 | 4 | 2 | 0.002 | 0 / 1 | 5.0 | - | 0 (0.0) | 0 |
| 023-Right_magazine_rear | 29 | 4 | 9 | 0 | 16 | 66 | 10 | 2.599 | 6 / 9 | 10.1 | 15.0 (15.2) | 4 (96.2) | 9 |
| 024-Right_magazine | 30 | 5 | 10 | 1 | 14 | 81 | 7 | 0.381 | 2 / 6 | 12.4 | 15.5 (18.7) | 5 (96.3) | 13 |
| 025-slide_block | 48 | 1 | 8 | 14 | 25 | 84 | 11 | 3.141 | 24 / 8 | 2.6 | 3.3 (10.0) | 5 (140.9) | 18 |
| 026-trigger | 46 | 0 | 10 | 15 | 21 | 62 | 6 | 2.089 | 3 / 7 | 9.5 | 8.3 (14.2) | 6 (107.8) | 37 |
| 027-washer | 2 | 0 | 0 | 0 | 2 | - | - | - | - / - | - | - | - | - |

- **Without the fold fallback** (run3 against run5, before the Fusion-check fixes; same checks, no cutting at
  kinks): slide block 2,883, Left magazine 1,450,
  Right magazine 1,537, trigger 2,616. The fallback brought those to 1,907, 1,151, 1,501 and 2,507 (run5; the
  trigger is 2,514 in run7, after the sliver check).
- **Time.** The pass's time is in the last column of the first table, next to v0.5.16's whole run for the part.
  - Big parts take longer than their v0.5.16 run: Magazine_body 300 s (v0.5.16's run 181 s), Magazine_body
    _200mm_1 382 s (214 s), slide block 85 s (45 s). Run5 took 705 s on Magazine_body; the tangency check refuses
    blends early, before their fit.
  - The free-form fits (Python) dominate, then the re-planning after refusals.
  - Batching the refusals of a round into one re-plan halved Magazine_body_200mm_2 (25 -> 16 s) without changing
    its result.
- **Where it fails.** Over the 19 parts:
  - folds: added area 125, a face folding back over 150 degrees along a knot line 54, face away from the STL 10;
    53 more were cut in two after one of these;
  - tangent to a design face 110, by the rule that keeps those faces editable in Fusion.

  The magazine fronts' crossing fillets and the trigger's rounds stay mostly faceted; the feature-rebuild and
  profile-fit routes handle those exactly.


## What the pass does

`run_part.py <v0.5.16 step> <reports root> <out.step>` runs it on one part; `run_parts.sh <out dir> <parts...>` runs
the pass and the measurement on a list.

1. **Patches** (`regions.py`). These planar faces are candidates:
   - STL triangles (3 edges);
   - narrow strips (4 edges, under 0.6 mm wide, 3 times longer than wide);
   - small flat faces (at most 1 mm2, 16 edges, 3 mm longest edge);
   - slivers (under 4 um wide).

   Candidates sharing an edge join when their normals differ by under 15 degrees, so a crease stays a border.
   Slivers join whatever they touch. A patch with holes is cut into disc-shaped pieces along shortest paths over
   its own edges (`split.py`).
2. **A surface per patch** (`grouping_pass.py`):
   - *absorb*: when every STL vertex of the patch is within 5 um of a neighbouring plane, cylinder, cone, sphere
     or torus, that neighbour grows over it. Its new borders are the exact crossings with the patch's other
     neighbours. If a crossing cannot be traced, the patch falls back to free-form.
   - *free-form* (`freeform.py`): one B-spline face whose four sides are the border curves themselves, as its
     boundary rows of poles, so each edge lies exactly on both faces. Inner poles are fitted by least squares
     through:
     - the patch's STL vertices, including those inside merged flat faces;
     - weak points on the replaced triangles, so the face cannot bulge where no vertex holds it;
     - smoothing against bending away from the Coons surface of the four sides;
     - a tangency penalty along borders whose facets meet the neighbour within 6 degrees.

     Start parameters come from a mean-value embedding, refined by projecting onto the Coons surface. Four
     projection passes follow. Every side is raised to at least cubic first (run8): with two straight opposite
     sides the surface was degree 1 that way, so the knots added for its inside were C0 lines, a faceted face.
3. **Borders** are built once and shared by the faces on both sides (`curves.py`); none is an STL polyline:
   - against a kept face: a curve lying on that face's surface. Its pcurve is fitted in the surface's parameters
     and its 3D curve is held within 1e-7 mm. On a crease (over 20 degrees) it passes through the run's STL
     vertices, which lie on both surfaces. On a tangent border it is smoothed through the zig-zag of triangle
     edges;
   - for an absorbed patch: the exact crossing of two surfaces (Newton points on both);
   - between two patches: an interpolating 3D curve through the shared vertices, taken as a side by both faces.
4. **Junctions** are the vertices where a border ends.
   - A junction moves onto the surfaces that meet there when the move is small: at most 3 times its gap and 5 um.
   - Where v0.5.16's own neighbours do not meet (their shared edge already states a gap), the vertex stays.
     The border curve is pinned to it, so only that end inherits the old gap.
5. **Re-trim**: each kept neighbour is rebuilt on its own surface, with the new edges in place of the run of STL
   edges (`surgery.py`).
6. **Checks.** Each one refuses the patch, which then stays as v0.5.16 had it:
   - every STL vertex the face holds within 5 um; vertices on the far side of a smooth border belong to the
     neighbour and are checked against it;
   - the face within 1.5 x the part's chord error (at least 10 um) of the STL's triangles. The chord error is the
     99th percentile of how far the part's recognised curved faces stray from the STL;
   - the face's own normal agrees with the STL's at 98 % of its inner points;
   - no added area: a smooth face covers about the area of the triangles it replaces, so more than 2 % extra
     means it folds;
   - border curves within 5 um of their sides' surfaces and within 50 um of their points;
   - no re-trimmed neighbour left a sliver (2 x area / perimeter under 0.03 mm, as `measure.py` counts them) less
     than half as wide as it was. The patches re-trimming it are refused;
   - no new face tangent to a kept design face (run8): where the border facets meet a plane, cylinder, cone,
     sphere or torus of at least 10 mm2 that is not facet material within 6 degrees, the patch is refused. Fusion
     could not offset that face any more (see Fusion below);
   - the assembled solid valid, closed, with as many solids as before. Otherwise the patches behind the faulty
     faces are refused and the plan made again, rolling back the vertex moves.
7. **Planes.** A fitted face whose poles are coplanar within 1e-6 mm is written as that plane, with each edge's
   pcurve its projection: 35 faces on 8 parts (run6). Faces flat to less than that stay B-splines. In run5, 27
   more lay within 5 um of a plane, among them a 330 mm2 face at y = 129.5 on Magazine_body_200mm_1 whose poles lie
   within 0.05 um of it. Writing those as planes needs new border curves, each neighbour's exact crossing with the
   plane as in the absorb step; the pass does not do that yet.
8. **Fallback for folds.** A free-form patch refused for a fold is cut in two at its sharpest boundary kink that is
   not one of its corners (two levels at most), and the halves are tried again. Cutting from the kink to the far
   side of the loop gives two discs whose sides no longer carry it.

`measure.py` measures each STEP against its STL: faces, 3-edge planar faces, validity, solids, edges whose
tolerance is above 1e-6 mm, slivers (under 0.03 mm wide), zero-length edges, volume, and every STL vertex's exact
distance to the faces. `summarize.py` tabulates a run; `face_vs_mesh.py` and `fold_map.py` are the diagnostics
used below.

## Problems found on the way (now handled)

- **Junctions on v0.5.16's own gap edges.** Many junctions lie where two kept faces do not meet (vertex tolerances
  up to 0.01 mm in v0.5.16). The vertex stays and the border curve is pinned to it, so only its end inherits the gap.
  The new edges stating a gap come from these ends; elsewhere new edges are within 1e-6 mm.
- **Periodic surfaces.** A pcurve on a cylinder, cone or torus can land a full turn away from the face's own
  parameters, which gives self-intersecting wires. Each new pcurve is now shifted to match the face's parameters at
  a vertex it already has.
- **Hole wires.** `BRepTools_WireExplorer.Orientation()` reports a closed single-edge hole (a full circle) as
  FORWARD when the wire holds it REVERSED. Every multi-wire face rebuilt that way came out "bad orientation of
  subshape". Faces are now rebuilt from each edge's own orientation; on three parts, all 8,395 faces survive an
  unchanged rebuild.
- **Crease borders smoothed off their vertices.** A smoothed curve missed crease vertices by 5 um. Crease runs now
  interpolate their vertices.
- **Cut borders through chords.** Points sampled along STL edges sit up to 8 um inside a curved surface. Borders
  between two patches now use the vertices only.
- **Knots.** The surface takes its knots from its sides, and short sides left only 9 poles across Hebelhalter's
  recess wall. It now has a span every 0.25 mm in each direction.
- **Fan patches** (long thin triangles, no inner vertices). The mean-value embedding skewed their parameters until
  the face folded by 2.95 mm. Parameters are now refined on the Coons surface first.
- **Corners.** Four consecutive vertices on a hairpin notch were once chosen as corners. Corners now need sides of
  at least 6 % of the loop, balanced opposite sides, and get a bonus where a crease border meets a tangent one
  (the ends of a fillet strip).
- **Bulges and folds nothing else saw.**
  - Tiny patches with no inner vertex bulged up to 57 um between vertices; hence the weak triangle points and the
    face-to-STL check.
  - A pleat kept every vertex within 6 um yet added 14 % area; hence the area check.
  - The fold map of the slide block's corner blend shows the cause. Its side runs over a 0.3 mm jog of v0.5.16's
    staircase (local turns of -89 then +89 degrees). The side curve gets two C0 knots there, and the tensor-product
    surface carries them across as crease lines and folds. Hence the cut at kinks.
- **A sliver made by a re-trim.** No part has more slivers than v0.5.16, but a count can hide a new one.
  `new_slivers.py` traces each sliver of a result to the v0.5.16 face it was cut from. For a plane, that is the old
  face on exactly its plane, since re-trims keep the surface; matching by position alone blamed coplanar
  neighbours. On run5 it found one sliver the pass made: trigger face 77. That 0.0054 mm2 face, 6.9 um wide, was cut
  by the new border curves on its two neighbouring cylinders down to a lens of 6.3e-5 mm2 between arcs, 0.08 um wide.
  Hence the sliver check above. run7 reran the trigger, whose patch is now refused (2,507 -> 2,514 faces), and
  Magazine_body_200mm_1, which came out the same. In the final results every changed sliver (6, on the two Magazine
  bodies) was already a sliver in v0.5.16 and is as wide or wider; one went from 3.3 to 17.7 um.
- **OpenCascade's single-face volume.** `BRepGProp.VolumeProperties` on one face is not a cone volume: the sum over
  a closed shell gave 773 mm3 for a 8,876 mm3 solid. A per-patch volume check built on it refused good patches, and
  was replaced by the area balance.

## Fusion

### Part 1 checked (record: `../grouping-check/FUSION_CHECK.md`, Fusion 2707.1.23, run5 files)

All 18 files imported as one solid each (two for arm), volumes within 0.4 mm3 of v0.5.16, bounding boxes unchanged.
The left magazine rear's must-pass set: exact variant 10/10, bicubic 9/10. New faces mostly cannot be edited, as
expected (the user accepts that). Three problems, all traced and fixed in run8:

1. **Fusion counts more faces** than OpenCascade on 7 of 9 files (Left magazine 1,304 against 1,151, Magazine_body
   _200mm_2 243 against 193). The cause is creases inside new faces:
   - a side made of several border runs joins them with C0 knots, and the tensor-product face carries each joint
     across as a C0 knot line;
   - where the boundary turns at the joint, or a sliver bridged a sharp edge into the patch, the face kinks along
     that line: up to 108 degrees on Hebelhalter face 42;
   - Fusion splits a face along such a line. Counting lines kinked more than 3-5 degrees (`c0_lines.py`) predicts
     243-349 extra faces over the nine files against 318 measured, part by part in the same pattern, and none on
     arm, which matches;
   - a surface direction of degree 1 (two straight opposite sides) made a C0 line at every inside knot.

   Fixed in run8: sides at least cubic. Tried and dropped: refusing faces that crease more than 2-3 degrees, then
   cutting them at the joint (the fold fallback). The halves folded worse (normals reversed along knot lines), and
   Hebelhalter lost its whole recess wall. Creases are counted instead: each report's `fusion_split_estimate` is
   the faces Fusion will split off (lines kinked more than 4 degrees). Next step: split a creasing face exactly along
   its knot line, as Fusion does, so the count is right from the start.
2. **Two neighbour planes on Magazine_body_200mm_2 could no longer be offset** (1,303.7 and 1,117.3 mm2; NO_VERT).
   Their own edges were unchanged (plane 37's area is identical). The face across, new face 189 (a 0.7 mm wide blend
   between them), met both tangentially: 0.03-1.96 degrees between normals along both 39.5 mm edges. Plane 1,616.0,
   which still offsets, meets its new neighbours at 45 degrees, and Hebelhalter's planes meet theirs at about 90.
   Fusion cannot offset a face that an unrecognised B-spline meets tangentially. Fixed in run8: such patches are
   refused (the tangency check above), so v0.5.16's facets stay next to the design face. Those blends belong to the
   re-fillet routes.
3. **The bicubic variant broke the rear's slot-end post 419** (FILL_GAP) and moved other volumes by 0.17 mm3.
   `../bicubic/bicubic_step.py` refits every rational or high-degree B-spline in a file, v0.5.16's pipe faces
   included. Fixed: `bicubic_new.py` refits only the faces the pass made (by the face list), with the same checks;
   the engine's faces stay as written. On the part-1 rear file the old refit had changed v0.5.16's faces 207 and 330.

### Final set checked (record: `../grouping-check/final/FUSION_CHECK.md`; files from `fusion-final/`, run5-run7)

That round tested the set before the fixes above (the message about `fusion-v2` crossed it). Its findings, against
what the later sets do:

- **Counts and import time:** Fusion counted 4,274 faces on Magazine_body against 3,293, and 4,068 against 3,201
  on Magazine_body_200mm_1. Magazine_body imported in 224 s (v0.5.16: 15 s), and Magazine_body_200mm_1 read
  -16.87 mm3 from v0.5.16 in Fusion. Those files still had faceted faces (degree-1 directions) and faces folding up
  to 179 degrees; `fusion-v2` has neither. `fusion_lists.py`, run on those files, predicted +73 extra faces for
  Right magazine (Fusion: +76). It undercounted the Magazine bodies by half (faceted lines bending under 4 degrees),
  so its forecast for the current files is a range: lines kinked over 4 / over 1 degree.
- **A big plane losing its +0.2 offset** (NO_VERT) where v0.5.16 works: Right magazine's main face (9,032.7 mm2)
  and Right magazine rear's 3,083.9 mm2 plane. Both bordered new faces at crease angles (about 90 degrees) along
  very short edges (0.06-0.35 mm). In every failure the failing direction is the one where Fusion must extend that
  neighbour past its edge; the direction that only trims it works, sometimes better than on v0.5.16.
  - `fusion-v2` already gives Right magazine's main face back its v0.5.16 neighbours (the face there was refused
    by the tangency rule).
  - For the rest, `fusion-v3` gives every new B-spline face a surface that runs on about 1 mm past each of its edges
    (`extend_faces.py`): a straight C1 continuation, so Fusion need not extrapolate. The face is trimmed at the same
    edges, and the surface is unchanged on it to 1e-9 mm. The fixed-order volume quadrature moves by up to 3e-7
    relative with the new knot spans; adaptive integration shows no change.
  - Refusing every new face next to a big plane is not an option: 481 of the 560 new faces touch a plane of at
    least 500 mm2 (lettering and rib walls).
- **Silent deletes:** Right magazine's face 1486, deleted alone, collapsed the body to 4 faces (Fusion called it
  ok). That face is not in `fusion-v2`. `fusion_lists.py` lists new faces that are walls between two parallel
  planes, which no extension of the neighbours can close over. It is a heuristic, and it misses Hebelhalter's walls.
- **Bicubic and the rear's post 419:** still broken in that set; fixed from `fusion-v2` (`bicubic_new.py`).

### v2 checked (record: `../grouping-check/v2/FUSION_CHECK.md`)

| check | v0.5.16 | fusion-final | v2 |
|---|---|---|---|
| rear must-pass, exact / bicubic | 10/10 | 10/10 / 9/10 | 10/10 / 10/10 |
| MB200_2 plane 1,303.7 +0.2 / -0.2 | ok / ok | fail / fail | ok +269.967 / ok -244.646 (= v0.5.16) |
| MB200_2 plane 1,117.3 +0.2 / -0.2 | fail / ok | fail / fail | ok +207.974 / ok -208.846 |
| Right magazine main plane 9,032.7 +0.2 / -0.2 | ok / ok | fail / ok | ok +1,862.499 / ok -1,886.225 (= v0.5.16) |
| Right magazine rear plane 3,083.9 +0.2 / -0.2 | ok +616.78 / fail | fail / ok | **fail (NO_LOOP)** / ok -616.810 |

Fusion's face counts match the estimates (`fusion_lists.py`, lines kinked over 4 degrees):

| part | Fusion | estimate |
|---|---|---|
| Magazine_body | 3,737 | 3,733 |
| MB200_2 | 217 | 209 |
| Right magazine rear | 655 | 662 |
| Right magazine | 1,591 | 1,598 |
| Hebelhalter | 47 | 52 |
| trigger | 2,559 | 2,562 |
| left magazine rear | 475 | 478 |

Magazine_body imports in 39.6 s (fusion-final 224 s, v0.5.16 15 s). The largest new face of each part deletes;
the second-largest mostly fails; offsets of new faces fail. Right magazine's new face 1575 deleted alone: Fusion
says ok, but 158 faces and -87,571.6 mm3 are left. The parallel-wall list did not flag it (its neighbours are
planes of 128.1, 11.9 and 3,618.7 mm2 and new face 1576), so that heuristic catches some such faces at most.

**The case left open by v2: Right magazine rear's plane 3,083.9 at +0.2.** Its new neighbours (faces 645, 647
and 651 in v2: 3.86, 0.08 and 0.64 mm2) meet it at about 90 degrees, not tangentially. But they touch it along only
1.02, 0.06 and 0.21 mm of edge; every new neighbour of a big plane that offsets fine touches it along 6 mm or more.
The surface margins of `fusion-v3/` fixed it (+616.742, v0.5.16 +616.78). A short-contact rule was the fallback and is
not needed: a new face may not touch a design face of 500 mm2 or more along less than 2 mm of edge in total.

### v3 checked (record: `../grouping-check/v3/FUSION_CHECK.md`)

- The rear's must-pass set: 10/10 on both variants.
- Right magazine rear plane 3,083.9: +0.2 ok, +616.742 (v0.5.16 +616.78); -0.2 ok, -616.803 (v0.5.16 fails).
- Right magazine plane 9,032.7: ok both ways (+1,862.513 / -1,886.287). Plane 3,618.7: ok both ways (v0.5.16 fails
  -0.2).
- Magazine_body_200mm_2 planes 1,303.7 and 1,117.3: ok both ways (v0.5.16 fails 1,117.3 at +0.2).
- Import: Magazine_body 3,821 faces in 21.1 s, Magazine_body_200mm_1 3,458 in 12.7 s, Magazine_body_200mm_2 233,
  Right magazine rear 657, Right magazine 1,598, left magazine rear 479. All are within the estimated ranges.
- Fusion's very-high-accuracy volumes against v0.5.16: -11.94 mm3 on Magazine_body_200mm_1, +5.20 mm3 on
  Magazine_body, the others within 0.06 mm3. OpenCascade measures those two files at -1.37 / -1.53 / -1.68 mm3
  (default quadrature / adaptive / 1 um tessellation) and +1.40 mm3 (quadrature; the tessellation was too slow on
  this part). The rest is how Fusion imports or integrates some new B-spline faces.

### Files

The current files are in `fusion-v3/`: `fusion-v2` (run8 and run9) with the new faces' surfaces extended past their
edges, both variants. Every changed part, with SHA-256 in `index.json`; the faces the pass made (a point on each in mm,
area in mm2, normal, neighbours) in `<part>-grouped[-bicubic].faces.json` (`faces_for_fusion.py`, indexed by
`index_fusion.py`); the expected Fusion splits and the walls between parallel planes in `fusion-lists.json`
(`fusion_lists.py`); each file's measurement (identical to run8/run9's) in `<part>-grouped.measure.json`. Built by
`build_v3.sh`. Each listed face is either:
- `new`: built by the pass over a patch, a B-spline, or a plane where the fit came out flat;
- `grown`: a kept plane that absorbed a patch. It keeps its exact plane (the same STEP placement), which tells it
  apart from a fitted plane.

Re-trimmed neighbours are not listed, only named as neighbours. On the parts checked the counts match the pass
reports (on the run7 files: Magazine_body_200mm_2 14 new + 3 grown for 14 free-form + 3 absorbed patches, Right
magazine rear 13 + 4, arm 5 + 0).

Earlier packages, all superseded by `fusion-v3/`:
- `fusion-v2/` (run8 and run9, the same faces without the surface extension);
- `fusion/` (run5, part 1, checked in Fusion) and `fusion-part2/` (run5);
- `fusion-final/` (run5-run7). Its lists count only B-spline faces as new in `fusion/` and `fusion-part2/`, so those
  leave out the grown planes.

Each file comes in two variants:

- *exact*: as the pass writes it, with B-spline faces of degree 3-5 whose edges are the border curves (within
  1e-7 mm of the neighbours);
- *bicubic*: the same file with the pass's own new B-spline faces refitted as plain C2 bicubics within 1 um
  (`bicubic_new.py`, which calls `../bicubic/bicubic_step.refit_face` on the listed faces only). That experiment
  found that Fusion deletes a fillet when it recognises it, and that it recognises plain bicubics (its own fillets
  round-tripped through STEP) but not OpenCascade's rational or high-degree ones. The refit costs edge exactness: a
  few tenths of a micrometre, up to the tolerance. A creased face cannot be refitted within 1 um and stays as it is;
  where the refitted shape fails the volume check, the exact one is written (left magazine rear, Left magazine).

## Putting it into the engine for a release

A release, or any change to `flatface/`, needs the user's OK first. What it would take:

1. **Where.**
   - A module `flatface/rebuild_grouping.py`, built from `grouping_pass.py`, `freeform.py`, `curves.py`,
     `surgery.py`, `split.py`, `regions.py` and `patchdata.py` (about 2,500 lines).
   - It is called by the STL-surface route after `build_on_mesh` has assembled the solid and before the final
     write and check.
   - It needs only the solid, the STL's vertices and triangles (already loaded) and the part's limits. Its 5 um
     vertex limit should become the Rebuild setting "Max deviation from STL".
2. **Order with the other routes.** Exact recognitions go first, then this pass takes the facets that are still
   left:
   - design snap (inside `_regularise`);
   - the profile fit around known axes (`c-trigger`);
   - the feature rebuild's re-fillets (`feature-rebuild`: left magazine front 1,926 -> 100).

   Engine data would let it do more than it can as a post-pass:
   - the fitted surfaces of patches the engine gave up (absorb against those, not only against kept faces);
   - the corner solver's exact corners. Every new edge that still states a gap ends at a junction where
     v0.5.16's own neighbours do not meet.
3. **Rules the engine version must keep** (each traced to a Fusion failure; constants in `grouping_pass.py`):
   - no new face tangent (border facets within `TANGENT_DEG` 6) to a kept design face (plane, cylinder, cone,
     sphere, torus; not facet material; at least `DESIGN_MIN_MM2` 10 mm2): Fusion cannot offset that face any more;
   - every side at least cubic: a degree-1 direction gives a faceted face that Fusion cuts into strips;
   - no face whose surface turns back over `KINK_DEG` 150 degrees across a knot line (a fold);
   - no re-trim that leaves a neighbour a new sliver (under 0.03 mm and under half its old width);
   - a fitted face whose poles lie within `PLANE_SNAP_MM` 1e-6 mm of a plane written as that plane;
   - surfaces continued past the face's edges (`extend_faces.py`, 1 mm): Fusion has to extend a neighbour to
     offset a face, and a new face touching a big plane along a fraction of a millimetre stopped it (v3 check);
   - the bicubic variant refits only the pass's own faces (`bicubic_new.py`), never the engine's (pipes);
   - creases inside faces are counted (`fusion_split_estimate`); the count shown to the user should include them.
4. **The weaknesses to fix first.**
   - (a) *Kinks in a side.* v0.5.16's staircase borders put jogs into the sides. A four-sided tensor-product face
     carries every kink across as a C0 line and folds. The fallback cuts at kinks, which costs faces and still
     refuses many fold-prone patches. Better: cut into several quads by a proper quad layout, or let the
     neighbours' drawn edges end on smooth curves first.
   - (b) *Fusion's recognition.* If the Fusion checks show that only plain bicubics delete, the faces should be
     fitted as C2 bicubics from the start: sides within about 1 um of the border curves, not equal to them, as
     Fusion's own fillets are.
   - (c) *Flat patches.* A patch flat within a few micrometres should become a plane with exact borders (each
     neighbour's crossing with it, as in absorb), not a B-spline. Only fits that come out flat within 1e-6 mm are
     written as planes now.
   - (d) *Creases.* A side made of several border runs puts a C0 knot line across the face at each joint, and the
     face can kink along it: Fusion then splits the face there (482-769 faces over the 19 parts, estimated). Split
     such a face exactly along its knot line in the pass, both halves on the same surface, so the count is right
     from the start; better still, choose patch corners at the joints that turn.
   - (e) *Surface margins.* Write each new face's surface past its edges from the start (as `extend_faces.py` does
     afterwards), so that Fusion can offset the faces next to it.
5. **Speed.** See the time column: the free-form fit dominates (Python loops for the data rows, projections, up to
   five passes). The data rows, the projections and the face-to-STL sampling vectorise, or go into the Rust
   kernels. Refusals and splits re-plan the part; border curves and fits are cached between rounds already.
6. **Tests.**
   - Units: border-curve exactness on plane, cylinder and torus; periodic pcurve alignment; hole-wire rebuild
     (the closed-edge case); a free-form patch on a known sphere cap.
   - The 55-file benchmark: fixtures without facet patches unchanged.
   - Fusion's must-pass set on the left magazine rear (`release/fusion-test-pack/scripts/must_pass_lmr.py`): the
     pass re-trims faces next to every patch, and edge-only changes have broken Fusion edits there before (v0.5.15).
7. **Report fields**: patches absorbed, free-form, split and refused, each with its reason; inherited gap edges;
   face-to-STL deviation; chord error.
