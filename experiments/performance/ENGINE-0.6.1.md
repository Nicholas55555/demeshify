# Speeding up the main engine for 0.6.1, without changing its results

Base: the live 0.6.0 tree (noise merge, 3MF hook, rename, grouping), copied at 16:20 on 2026-12-10 into
`local/engines/v060-live` (hashes in `v060-live.sha256`). Every change here must give byte-identical output on the
27 real parts and the 28 fixtures, and pass the full test suite. A change that alters results needs the coordinator's
and the user's OK, with a never-worse table.

All times below come from a shared machine (other sessions' jobs ran beside them) and from instrumented runs. They
show where the time goes, not what a part takes; clean times wait for a quiet slot.

## 1. Why the STL-surface route goes round so often

Recorded with `harness/diagnose_rounds.py` on the eight parts with the most rounds (`local/runs/diag/`, summary in
`summary-8.md`). A round is one plan (`_plan`) and one assembly (`_assemble`) of the whole part.

| part | rounds | rejected | plan attempts | plan s | assembly s in rejected rounds |
|---|---|---|---|---|---|
| 004 Hebel | 7 | 6 | 12 | 0.4 | 0.2 |
| 024 Right magazine | 28 | 27 | 84 | 30.8 | 14.6 |
| 007 Magazine_body_200mm_1 | 26 | 23 | 69 | 51.0 | 20.5 |
| 006 Magazine_body | 20 | 18 | 53 | 46.6 | 15.5 |
| 023 Right magazine rear | 28 | 27 | 79 | 25.2 | 15.3 |
| 017 Left magazine | 20 | 19 | 71 | 24.9 | 21.7 |
| 016 left magazine rear | 18 | 17 | 63 | 21.6 | 24.8 |
| 026 trigger | 22 | 21 | 61 | 11.0 | 9.9 |
| **all eight** | **169** | **158** | **492** | **211.4** | **122.5** |

**What is rejected.** 155 of the 158 rejections are one check, "a gap it would state is too large for a short edge
beside it" (`_assemble`, line 4508). Only 3 are the kernel refusing a face. The patches named are cylinders (127)
and tori (63): surfaces drawn whole whose stretches on straight edges state gaps at their vertices.

**Why so many rounds.**
- The check runs after every curved face has been built. It lists every crowded vertex, where a stated gap is
  larger than its share of the smallest edge beside it, but rejects only the worst one each round.
- The patch stating that gap is then eased one rung: cut back from that corner (111 times), no ends on facets (39),
  corners drawn on straight edges (19), drawn as before (10), thick ends (8), no ellipses (3), loose (2).
- Cutting a patch back leaves pieces whose new ends crowd the next corner along, so one patch's descendants are cut
  again round after round. On the trigger, four patches (0, 1, 10 and 11) and the pieces they are cut into take all
  21 rejections; patch 0's line is rejected 10 times, and patch 1's 10 times.
- The rounds are therefore a cascade, not a list known at the start. In round 1, 5 vertices are crowded on the
  trigger, 15 on left magazine rear and 21 on Right magazine. Of the later rejections, 2 of 21, 6 of 17 and 9 of 27
  fall at those vertices with the same patches (`diagnose_rounds.py` on `local/engines/v060-diag`, a copy that also
  records the whole crowded list).
- Most patches are rejected once (89) or twice (46). It is many patches each costing a round, not one patch walking
  a long ladder.

**What each round costs.**
- **The plan, redone from scratch** (211 s): on average 2.9 attempts per round, each recomputing every patch's
  outline, every stack's fit and every vertex's place. Between two attempts only one or two patches change. Its
  time: `_fit_stack` 106 s, `_outline` 44 s, `_place` 44 s.
- **The assembly of a rejected round** (122 s): every curved face is built before the gap check, then thrown away.
- **The self-check after each built solid** (`_interfering`, 76 s): OpenCascade's own check, already on all threads.

## 2. Plan, ranked by expected saving

| # | change | kind | expected saving | owner |
|---|---|---|---|---|
| 1 | Plan incrementally: reuse each patch's outline and each vertex's place across attempts and rounds when everything they read is unchanged (`_outline` keyed so that renumbered regions still match; `_place` per vertex) | byte-identical | about 70-80% of `_outline` and `_place` (about 60 s of the 88 s above) | performance |
| 2 | The repair route's inside/outside test (`winding_number`) on all threads: its points are independent, and NumPy releases the interpreter lock in its array loops | byte-identical | most of its 53 s over the 27 parts in v0.5.16 (30 s on Right magazine alone) | performance |
| 3 | When a part has no rolling-ball fillets, the second tier reuses the first tier's groups, planes and named blends instead of computing them again | byte-identical | about 2 s per STL-surface part (6 s on Right magazine); about half of `name_blends`' 72 s in v0.5.16 | performance |
| 4 | Work out the stated gaps before building the curved faces, so that a round the gap check rejects skips the assembly | byte-identical | most of the 122 s of rejected assemblies above | inside `_assemble`: corner-solver's code, to agree first |
| 5 | `_fit_stack`: cheaper small-vector arithmetic with the same bits (for example 666,000 `np.linalg.norm` calls on Right magazine) | byte-identical | to measure; `_fit_stack` is 106 s above | performance, in a function the corner-solver may edit |
| 6 | Settle every crowded vertex of a round at once, or every crowded corner of one patch | changes results | most of the rounds (158 of 169 are rejected) | corner-solver's give-up policy; needs the OK and a never-worse table |

Then the stages beyond the STL-surface route, in the order the v0.5.16 profile ranks them: sections
(`fuse_and_unify` 195 s inclusive, `merge_faces` 124 s), write and check (`self_check` 89 s, `compare` 49 s, the
STEP read 21 s), recognition (`find_cylinders` 27 s, `find_revolved` 21 s).

## 3. Prototypes

Built by `prototypes/engine-061/make_prototype.py` from an engine copy, step by step. The owner's patch against the
live files is `patches/flatface-engine-0.6.1.patch` (hashes of the files it was made against in
`ENGINE_0.6.1.sha256`). It applies cleanly to the live tree, and also after `flatface-face-kinds.patch`.

| step | what | where |
|---|---|---|
| tiers | when the first tier (rolling-ball fillets) finds none, the next tier uses the groups, planes, named blends and candidates the first one worked out, instead of working them out again | `build_on_mesh` |
| place | `_place` keeps, for one drawing, where each vertex went and which flat faces it missed, keyed by everything that decides it | `_place`, `_State.placed`, the call in `_plan` |
| outline | `_outline_reused` keeps each outline for one drawing, keyed by what it reads: the patch, its switches, and the region across each edge of its outline by content (facets; a flat face's plane, triangle count and touch points; a curved patch's kind and surface). Region numbers are given back as they are now. Patches next to a rolling-ball fillet are worked out every time | new `_outline_reused`, `_surface_key`; `_State.outlined`; the call in `_plan` |
| lock | trimesh hashes a mesh's arrays every time it hands out a cached property; the input mesh does not change during a rebuild, so `rebuild_kernel.unchanging` holds trimesh's own cache lock around `_build` and the helper's `build_on_mesh` | `rebuild_kernel.py`, `rebuild.py`, `rebuild_helper.py` |
| winding (not in the patch) | the repair route's `winding_number` with its points on threads, each point exactly as before. Bit-identical, but 1, 4 and 8 threads all took about the same time: NumPy's many small calls per point keep the interpreter lock | `rebuild_kernel.py` |
| native-winding | the winding number in the compiled kernels (`native/src/winding.rs`), in NumPy's own order of operations, its points side by side; `winding_number` uses it when the kernels have it and keeps its NumPy route | `rebuild_kernel.py`, `native/src/lib.rs`, new `native/src/winding.rs` |

The patch holds tiers, place, outline, lock and native-winding. The kernel is built from `native/` with the
project's `scripts/build_native.py`; `prototypes/engine-061/build_native.py` builds this prototype's. `FLATFACE_CHECK_REUSE=1` recomputes every reused place and
outline and stops on any difference. It also checks that
the mesh's data is unchanged when the lock ends.

**Work saved, Right magazine (shared machine, instrumented, `local/runs/diag/`):**

| | live 0.6.0 | tiers + place + outline | + lock + winding |
|---|---|---|---|
| planning, all rounds | 30.8 s | 20.0 s | 15.5 s |
| `_outline` | 7.6 s (6,220 worked out) | 1.5 s (250 worked out) | 1.7 s |
| `_place` | 4.5 s | 0.5 s | 0.5 s |
| `_fit_stack` | 16.6 s | 16.1 s | 11.5 s (trimesh no longer checks the mesh on each access) |
| assembly | 15.3 s | 14.3 s | 14.7 s |

**The compiled winding number.** Finding NumPy's order took checking each step on its own (`winding_parts.py`,
`winding_order.py`):
- `np.linalg.norm(v, axis=1)` sums left to right, and the cross product is the plain formula;
- `np.arctan2` is the C library's `atan2`, and `.sum()` is NumPy's pairwise sum;
- `np.einsum('ij,ij->i')` over three values adds them in two running sums that start at +0.0:
  ((0 + p0) + p2) + (0 + p1). The +0.0 start only matters for zeros, but there it decides the sign of a zero
  numerator, which is a whole turn in the winding number when the point lies in a triangle's plane. The first build
  missed it and differed by exactly 1 on 17 of 5,940 points; the second matched.

With that, on all 27 parts, 2,100 points each, 56,700 numbers in all: none differs from NumPy's in any bit
(`test_winding_kernel.py`). The points are in the box, 1e-9 to 1e-2 mm off the surface, on vertices, at triangle
centres, and in a triangle's plane outside it. Per 2,100 points:

| part | triangles | NumPy | kernel |
|---|---|---|---|
| arm | 52,876 | 35.7 s | 0.36 s |
| Magazine_body | 21,068 | 9.3 s | 0.10 s |
| left magazine rear | 11,956 | 6.7 s | 0.06 s |
| Picatinny Rail rear | 2,972 | 1.4 s | 0.014 s |

`einsum`'s order comes from a SIMD loop, and I have not checked whether NumPy picks another loop on other
processors. The order above is what NumPy does on this machine (AMD Ryzen 7 4800H, AVX2); the project's other kernels
rest on the same kind of match. Before release, the same test should run on a different processor, one with AVX-512
if there is one.

**Same results so far:**
- Hebel: STEP byte-identical and every report fact the same, in order, with `FLATFACE_CHECK_REUSE=1`.
- Right magazine: with `FLATFACE_CHECK_REUSE=1`, no reused place or outline differed from the one worked out again.

**A bug the full run caught.** The first full run of the four reuse steps stopped part way: part 006
(Magazine_body) gave 6,662 faces where 0.6.0 gives 5,032; parts 001-005 were identical.
- The cause was `_outline_reused`. It built its key from the patch's outline loops before calling `_outline`. A patch
  whose outline is not a set of simple loops has none, and `_outline` refuses such a patch. The key code instead hit
  "'NoneType' object is not iterable". That error ended the three tiers with blends, and the part fell back to
  cylinders and cones.
- The check switch could not see it: it compares reused results, and this one failed before any reuse.
- The fix covers the whole kind of failure, not only this case. The key is built in `_outline_key`; if it returns
  nothing (a pipe, no simple loops) or raises anything at all, the call goes to `_outline` exactly as before. A
  shortcut that fails never changes what happens.
- Every check run before the fix has to run again with it. `local/verify-061.sh` runs all the steps, with the check
  on and off, on the 27 parts and 28 fixtures, then the full suite with and without the check.

**Same results, all of it** (`local/verify-061.sh`, 17:53-19:20, every step in `local/engines/v061-e`, against the
live 0.6.0 baseline `local/runs/v060-base-*`):

| run | STEP byte-identical | report facts the same | whole report the same, in order | reuse checks |
|---|---|---|---|---|
| 27 parts, FLATFACE_CHECK_REUSE=1 | 27 of 27 | 27 of 27 | 27 of 27* | no difference |
| 27 parts | 27 of 27 | 27 of 27 | 27 of 27* | |
| 28 fixtures, FLATFACE_CHECK_REUSE=1 | 28 of 28 | 28 of 28 | 28 of 28* | no difference |
| 28 fixtures | 28 of 28 | 28 of 28 | 28 of 28* | |
| full test suite | 188 tests OK | | | |
| full test suite, FLATFACE_CHECK_REUSE=1 | 188 tests OK | | | no difference |

\* Except `software.compiled_kernels`, the compiled module's version string. The live engine's module, as copied at
16:20, was built before the version went to 0.6.0 and says "0.5.16". This one is built from today's
`native/Cargo.toml` and says "0.6.0". The live tree's own module was rebuilt at 18:15 and says "0.6.0" too.

**Times, indicative only.** These come from two runs on a shared machine, hours apart. Clean times wait for the
quiet slot.

| 27 parts | 0.6.0 | 0.6.1 prototype |
|---|---|---|
| rebuild, in all | 1,826 s | 1,541 s |
| STL-surface stage | 689 s | 511 s |
| repair and whole-part carving | 253 s | 148 s |
| write and check (face kinds not yet in) | 248 s | 246 s |

- Magazine_body went from 396 to 265 s, Right magazine from 167 to 94 s and Picatinny Rail rear from 65 to 49 s.
- Magazine_body_200mm_1 went from 413 to 431 s, which shows how loud the noise is.

**The whole 0.6.1 set** is these steps plus `flatface-face-kinds.patch` (moved to 0.6.1 on 2026-12-10). The two
patches apply in either order. Checked as one set (`local/engines/v061-f`, `local/verify-061f.sh`, 19:21-19:59):
- 27 of 27 parts and 28 of 28 fixtures: STEP byte-identical, and every report the same in order (but for the
  module's version string, as above);
- full suite, 188 tests OK.
- Both patches applied to a fresh copy of live 0.6.0 give exactly the four Python files and the native sources that
  were checked.

This also covers the face-kinds change on the 11 long parts, which its own check (16 parts) had left out.

## 4. What a part's time depends on in the app

The app runs two processes per part. The helper builds the solid on the STL surface while the worker does
recognition, sections, repair and carving; the splice and the final check come after both. A part takes about the
longer of those two chains, plus the check. In v0.5.16's profile (one process, quiet machine):
- **The STL-surface chain is the longer one** on Right magazine (56 s against 9 s), Left magazine (48 against 8),
  trigger (25 against 4), and on Right magazine rear and left magazine rear (41 and 38, against repair's 21 and 14).
  There, the changes above shorten the part.
- **Both chains take about as long** on Magazine_body_200mm_1 (138 s against sections' 130 s). It gains little
  until sections get faster too.

## 5. Next, ranked

1. **The thrown-away assemblies** (122 s on the eight parts). The corner-solver handed this to me as a pure
   refactor. Reading the code shows a plain pre-pass cannot be byte-identical:
   - A face the kernel refuses during the curved-face loop is raised at once, so it wins over the gap check, which
     runs only after every face has passed.
   - A pre-pass that ran the gap check first would raise the gap where today a refused face is raised, whenever a
     round has both.
   - So it would still have to build and check every face: the very cost it was meant to skip.

   What keeps the order is to reuse, for each band whose inputs are unchanged since the last round, its face's
   verdict and the gaps it stated. A round's assembly then builds only the changed bands, as long as it is going to
   be rejected. But a band's face also depends on edges, seams and arcs that bands before it built (rings first,
   faces with holes after their cylinders). A sound key has to cover those, inside `_assemble`. Not started; it
   matters less if the corner-solver's later fixes cut the rejections themselves.
2. **The inside-or-outside test in the compiled kernels**: done; it is the native-winding step above.
3. **`shape_metrics` measured twice on the same solid** (95 s over the 27 parts on 0.6.0, 187 calls).
   - A solid is measured when it is made and again in the final check, and the splice measures its result twice in a
     row.
   - The bounds use exact geometry (`BRepBndLib.AddOptimal(shape, box, False, False)`, no triangulation), and the
     volume, the validity check and the counts do not depend on meshing either. So a solid that nothing has changed
     gives the same metrics again.
   - Reusing them needs a key by the solid's identity (same TShape, location and orientation), kept only for one
     rebuild. It also needs proof that nothing between the calls changes a solid in place: the comparison only adds
     triangulation, the splice's booleans are non-destructive, `merge_faces` works on a copy.
   - Expected: about a third of those 95 s. The files are shared (`volume_exact.py`, `rebuild.py`).
   - **Prototyped after 0.6.1: section 7.** Measured: 17 s of wall time (25 s CPU) over the 27 parts.
4. **`_fit_stack`** (now most of the planning: 11.5 of 15.5 s on Right magazine). Caching it is not sound: its
   `peek` fits other stacks on demand, and fits rewrite shared outline runs. The possible route is replaying the
   previous attempt's fits for the stacks at the head of the queue whose inputs, and their neighbours' inputs, have
   not changed. Not started.
5. **Sections** (`fuse_and_unify` 143 s self, `merge_faces` 180 s on 0.6.0): OpenCascade's fuse, already on
   threads, and its face merge on one thread. No repeated work found, so nothing byte-identical.
6. **Recognition** (about 130 s over the 27 parts): spread over several functions of 1 to 2.5 s each on Right
   magazine (`split_regions`, `find_revolved`, `planar_regions`, `find_cylinders`). No single hot spot.

## 6. The rejections, by class (for the corner-solver's later fixes)

Sources:
- the corner-solver's census of every STL-surface round on the 27 parts (live 0.6.0, `release/kernel-rejections/out/census-27.md` and `.jsonl`);
- this session's diagnosis runs, in `local/runs/diag/`.

The census covers 194 whole-part assemblies, 164 of them rejected. The other 15 parts need one assembly each.

| class | rejections | check, line in `rebuild_patches.py` | surfaces named |
|---|---|---|---|
| A. stated gap too large for a short edge | 161, on 12 parts | "a gap it would state is too large for a short edge beside it", `_assemble` line 4508 | cylinder 133, torus 63 |
| B. the kernel refused a face | 2 | "the kernel did not accept its face", `_assemble` line 4489 | cone (one patch, twice), Magazine_body_200mm_1 |
| C. the kernel refused a face | 1 | the same reason, `curve_here` line 3969 | sphere, Magazine_body_200mm_1 |

Rejected of all assemblies, per part: Right magazine rear 27 of 28, Right magazine 27 of 28, Magazine_body_200mm_1
23 of 26, trigger 21 of 22, Left magazine 19 of 20, Magazine_body 18 of 20, left magazine rear 17 of 18, Hebel 6 of 7,
slide block 2 of 3, Hebelhalter 2 of 3, left magazine front and Right magazine front 1 of 2 each.

**Class A, how it arises (from the code).**
- While the curved faces are built, each stretch drawn on the straight edges of what lies beyond states a gap:
  how far an edge's own line lies off the surface. The largest gap stated at a vertex becomes its
  `stated_at[vertex]`.
- The gaps come from several places, all inside face building: `curve_gap` on straight edges, oval curves' end
  offsets, seam ends (`hold_seam_end`) and the slanted seam's distance from the surface.
- After every curved face is built, a vertex is crowded when its stated gap is more than `MESH_GAP_SHARE` (0.25)
  times its feature size. The feature size is the smallest edge or gap beside the vertex that will exist in the
  solid (`_feature_sizes` on the planned points).
- Only the worst crowded vertex is rejected. Its patches move down one rung of the easing ladder (`loosen=False`):
  mostly cut back from that corner.
- The kernel itself would refuse such a vertex later: once its tolerance is raised to 1.1 times the gap, the
  tolerances at the two ends cover a short edge.

**Class A, the values involved.** These come from 65 rejections on trigger, left magazine rear and Right magazine,
using a diagnosis copy that records every crowded vertex:

| | smallest | median | largest |
|---|---|---|---|
| stated gap at the rejected vertex | 1.2 um | 3.8 um | 34 um |
| feature size there (smallest edge or gap beside it) | 0.0065 um | 1.8 um | 49 um |
| gap / feature size (the check refuses above 0.25) | 0.25 | 1.5 | 1,100 |
| crowded vertices in that assembly | 1 | 10 | 21 |

- 49 of the 65 vertices have a feature size under 10 um. The gaps are a few microns of chord sag on cylinders
  (50) and tori (36); what makes them too large is an edge of a micron or less beside the vertex.
- **The crowding is a cascade.** Only 17 of the 65 rejections fall at a vertex that was crowded in the first round
  with the same patches. The others appear after earlier cuts. A cut leaves pieces whose new ends crowd the next
  corner: on the trigger, four patches and the pieces they are cut into take all 21 rejections.
- **Settling the whole list at once would therefore not remove most rounds** (and it changes results). The
  levers the corner-solver named are cuts whose new end's gap fits its shortest edge, and stating the gap from the
  sag next to the vertex rather than the chord's largest.

**Classes B and C** are on one part, the cone twice and the sphere once. The census has no kernel statuses for
them (its `refused` list is empty).

**Tools for the fixes:**
- `local/engines/v060-diag` is live 0.6.0 plus a three-line hook, `rebuild_patches._DEBUG_CROWDED`, which lists
  every crowded vertex: vertex, stated gap, feature size, the patches stating it.
- `harness/diagnose_rounds.py --engine local/engines/v060-diag` records it per round;
  `harness/summarize_rounds.py` tabulates it.
- `harness/crowded_edges.py` sorts each rejected vertex by where its gap comes from. The hook records the length of
  every mesh edge at a crowded vertex (and whether it stays in the solid) and every straight chord there (its length
  and the gap it states).

**Class A, where the gap comes from.** Edge data on all 161 gap rejections of the census, 12 parts
(`local/runs/diag/edges-*`, `crowded-edges.md`, `crowded-edges.json`):

| | rejections |
|---|---|
| the gap comes from a chord longer than the shortest edge at the vertex | 139 |
| the gap comes from the shortest edge's own chord | 22 |
| no straight chord states it (seam, oval end, the vertex's own offset) | 0 |

| what the gap is measured against (the feature size) | rejections |
|---|---|
| the height of a sliver triangle at the vertex (the vertex's distance to the opposite edge) | 123 |
| an edge | 38 |

- The chords stating the gap are 0.06 to 2.9 mm long (median 0.36 mm). Their sag is 1.2 to 36 um (median 5.9 um),
  0.15% to 3.1% of their length.
- The shortest kept edge at the vertex is 0.066 um to 0.63 mm (median 5.7 um); 32 of the 161 are under 1 um.
- So the usual case is a vertex at a sliver triangle. It takes the sag of a long chord beside it, a few microns, and
  that sag is more than a quarter of the sliver's height.
- `_feature_sizes` counts that height on purpose: a vertex's tolerance must not reach an edge it is not joined to.
  So a fix either states a smaller gap at such a vertex (the sag near it, not the chord's largest) or keeps the cut
  away from slivers.

## 7. After 0.6.1: each solid measured once (`shape_metrics`)

The first candidate after the 0.6.1 set, on top of it (asked for on 2026-12-10).

**What repeats.** In `_build`, `volume_exact.shape_metrics` measures a solid when a route makes it, and the final
check measures the chosen candidate again. The splice also measures its result twice in a row: once to make sure it
is valid, once for its face count. Recorded on the 0.6.1 set (`harness/metrics_repeats.py`, `local/metrics-repeats.sh`;
CPU and wall per call, on a shared machine):

| | 27 parts | 28 fixtures |
|---|---|---|
| measurements in `_build` | 146: 94.1 s CPU | 93: 1.4 s CPU |
| the same solid measured again | 40: 24.7 s CPU, 17.4 s wall | 30: 0.6 s CPU, 0.4 s wall |
| of which in the final check | 27: 15.6 s CPU, 10.7 s wall | 28 |
| of which the splice's second | 13: 9.1 s CPU, 6.7 s wall | 2 |

- The largest repeats are on Magazine_body (5.1 s CPU, 3.1 s wall), Magazine_body_200mm_1 (3.0, 2.0), arm (2.8, 2.6),
  Right magazine (2.5, 1.9) and trigger (2.2, 1.4).
- The measurement's validity check runs on all threads, so less wall time is saved than CPU.
- The recorder only reads: its 55 results are byte-identical to the baseline's.

**Why reusing a measurement is sound.**
- The metrics (volume, exact bounds, the validity verdict, the counts and genera) depend on a solid's geometry,
  tolerances, topology and stored triangles. The bounds are asked for without triangles
  (`AddOptimal(shape, box, False, False)`), and so is the volume (`VolumeProperties(..., UseTriangulation=False)`).
  The validity check does judge stored triangles, which is why `tessellate` removes them again.
- Between two measurements of one solid in `_build`:
  - The comparison meshes it and removes the triangles again (`tessellate`, in a `finally`). That also clears its
    faces' Checked flags, which the measurement does not read. On three results (013, 004, 024), that flag is all
    that changes, tolerances included.
  - The splice and the repair cut it in the kernel's non-destructive mode, and `merge_faces` works on a copy.
  - Nothing calls a shape mutator on it (`Reverse`, `Move`, `Location`, `Orientation`).
- Two things can change more of a solid they are given:
  - `fuse_and_unify`'s fallback, when the all-at-once fuse fails. It fuses one piece at a time in the kernel's
    default, destructive mode, which may loosen tolerances inside the pieces. The pieces of a splice or a repair
    share faces and edges with the measured candidates they came from.
  - The STEP writer runs its shape processing on the solid itself. On the three results it cleared the faces' Checked
    flags, as meshing does, and nothing else. Nothing promises it never does more.
- So the prototype counts both in `rebuild_kernel.in_place_changes`. A measurement is reused only while that count
  has not moved since it was taken.
- On the 55 files the guard never had to act. No destructive fuse ran. No STEP was written between two
  measurements of one solid: the sections-only file is written only when the section body goes on to repair, and
  then the repaired solid is the one checked. So the guard costs nothing here.

**The prototype** (the `metrics` step of `prototypes/engine-061/make_prototype.py`, `local/engines/v061-h`):
- `_build` wraps `shape_metrics`. A solid measured again, with no options either time and no in-place change since,
  gets a copy of what it gave the first time.
- Measurements are kept by the solid object itself, for one rebuild only. The object stays alive while kept, so no
  other solid can take its id.
- `FLATFACE_CHECK_REUSE=1` measures every solid it would have reused, and stops on any difference.
- `patches/flatface-metrics-reuse.patch` applies after `flatface-engine-0.6.1.patch` and `flatface-face-kinds.patch`.
  On a fresh copy of the live 0.6.0 it gives exactly `v061-h`'s files.
- A first version without the guard (`local/engines/v061-g`) was proven byte-identical too. The guard came from
  checking why that held.

**Same results.**
- `v061-g` (no guard; `local/verify-061g.sh`, 20:35-21:56): 27 of 27 parts and 28 of 28 fixtures, check on and off.
  STEP files byte-identical, and every report the same in order, but for the compiled module's version string.
  No check messages; suite 188 OK twice (normal and with the check).
- `v061-h` (with the guard; `local/verify-061h.sh`, 22:40-00:04): the same. 27 of 27 parts and 28 of 28 fixtures,
  check on and off, STEP files byte-identical and every report the same but for the version string. No check
  messages; suite 188 OK twice, on exactly `v061-h`'s files.

**Memory.** Kept solids stay alive until `_build` returns. The worker's peak working set did not move: on the 27
parts, 11 higher and 16 lower than on the 0.6.1 set, 23 MB lower in all, the largest rise 6.7 MB.

**Gain.** 17 s of wall time (25 s CPU) over the 27 parts' rebuilds, about 1% of their time, and up to 3 s on one
part. Both repeats come after the two chains have joined (the splice, then the check), so in the app they are on
the worker's path and the saving carries over.

## 8. After 0.6.1: the two harder candidates, and a fillet's projections

**Where a rejected round's assembly goes.** Traced on left magazine rear (016) and Right magazine rear (023) with
`harness/assemble_costs.py`: `sys.setprofile` only while `_assemble` runs, self time per line and per call made
there. cProfile does not serve here: on Python 3.12 it loses its call stack in this engine, and its profile of Right
magazine has no `_assemble` at all.
- Nearly all of the assembly time is in rounds that are thrown away: 94% on 016 (17 of 18 rounds), 95% on 023 (27 of
  28).
- On 016 one call stands out: `PipeGeometry.uv`, the projection of a point onto a rolling-ball fillet's B-spline
  surface (`GeomAPI_ProjectPointOnSurf`, 1.8 to 6.8 ms a call), from `pipe_face`.
- On 023, which has no fillets, the time is spread over hundreds of edges a round, a few hundred microseconds each:
  the curve of each edge on its surface (`on_edges`, `Geom2dAPI_Interpolate`), its gap (`curve_gap`), small
  least-squares solves (`on_both`), the kernel's check of each face.

**Reusing curved faces from one round to the next: not byte-identical.**
- Faces share their vertices and edges, and each face changes them as it is built: `UpdateEdge` adds its curve on
  the face to each shared edge, `UpdateVertex` raises a vertex's tolerance to the largest any face needs.
- A face kept from an earlier round would bring that round's edges and tolerances into this one, so the solid would
  differ.
- What is left is keeping pure computations by their exact inputs. Outside the fillets they cost about as much as
  the key would (sub-millisecond each), and each would need its own proof. On parts without fillets the saving left
  is fewer rounds: the corner-solver's fixes, which change results.

**Replaying `_fit_stack` from the previous attempt: not provable at a reasonable cost.**
- A fit reads the per-vertex arrays `users` and `size`, the corners other stacks fixed in this attempt (`fixed`,
  `soft`, `loci`), the shared corners, and other stacks' fits through `peek`.
- It writes outline runs, `loci` and the shared corners.
- A sound key would have to cover every entry it reads, beyond its own stack's vertices: an audit of about 1,170
  lines, or proxies that record each read of a NumPy array. Neither is worth the most it could save (a share of
  `_fit_stack`'s 90 s over the 27 parts). Left alone.

**A fillet's projections, kept per point** (the `pipe-uv` step, `local/engines/v061-i`,
`patches/flatface-pipe-projections.patch`):
- `rebuild_patches._assemble` keeps a fillet's `PipeGeometry` from one attempt to the next (`pipe_geometry`). Each
  round projects the same corners and edge points onto its surface again.
- `uv` now keeps each projection by the point's exact coordinates, on the geometry object.
- Sound because:
  - the surface and the contact curves are never reassigned once made (only `geometry.pipe` is);
  - nothing in the engine changes a B-spline in place (no `SetPole`, `UReverse`, `Transform`, knot insertion);
  - the projection depends only on the surface and the point;
  - the answer is an immutable tuple, or None.
- `FLATFACE_CHECK_REUSE=1` projects a kept point again and stops on any difference.
- Measured with `harness/pipe_uv_repeats.py` on the three parts with fillets (no other part has any):

| part | projections | their time | repeats | time a memo saves | assembly | rebuild |
|---|---|---|---|---|---|---|
| left magazine front (015) | 222 | 0.45 s | 157 | 0.32 s | 2.6 s | 33.4 s |
| left magazine rear (016) | 5,634 | 14.7 s | 5,459 | 14.1 s | 30.9 s | 85.7 s |
| Left magazine (017) | 4,120 | 11.3 s | 3,974 | 10.8 s | 26.6 s | 83.3 s |

- About 25 s over the 27 parts, 13 to 16% of the rebuild on 016 and 017 (shared machine). There the STL-surface route
  is the longer of the worker's two chains (section 4), so in the app the part is that much shorter.
- The patch touches only `flatface/rebuild_pipes.py`, which no 0.6.1 patch changes: it applies in any order.
- Checked on the three parts (`local/runs/v061i-check3`, `v061i-3`): byte-identical to the baseline with
  `FLATFACE_CHECK_REUSE=1` and without, every report the same but for the compiled module's version string, no check
  messages.
- Measured on `v061-i` (shared machine, beside another run), against the 0.6.1 set:
  - left magazine rear: assembly 30.9 to 16.5 s, rebuild 85.7 to 70.3 s;
  - Left magazine: assembly 26.6 to 16.3 s, rebuild 83.3 to 74.8 s;
  - left magazine front: 33.4 to 32.2 s.
- **Same results** (`local/verify-061i.sh`, 00:05-01:25 on 2026-12-11, every step in `local/engines/v061-i`):
  - 27 of 27 parts and 28 of 28 fixtures give byte-identical STEP files, the same STL-surface facts and the same
    result facts, with `FLATFACE_CHECK_REUSE=1` and without.
  - Every report is the same but for the compiled module's version string, and there are no check messages.
  - The suite passes 188 tests twice, normally (526 s) and with the check (521 s), on exactly `v061-i`'s files. Its
    logs are the same as `v061-h`'s apart from the folder name and the times. The two tracebacks in them come from
    tests that make a route fail on purpose.
- In those runs (shared machine), against `v061-h`'s: assembly went from 34.1 to 14.7 s on left magazine rear and from
  23.9 to 15.5 s on Left magazine. Whole-rebuild times on this machine moved by up to 20 s on parts this step does not
  touch, so the clean figure waits for a quiet machine. The fixed figure is the recorder's: 9,590 repeated projections,
  25.3 s.

## 9. In the live tree (2026-12-11)

The user said "Yes, prepare 0.6.1". At the coordinator's request, the four patches went into the live tree at 02:42 on
2026-12-11, in this order: face-kinds, engine-0.6.1, metrics-reuse, pipe-projections. `scripts/build_native.py` then
rebuilt `flatface/_native` from the patched `native/`. The version string is unchanged; it comes with the release.

- **Backup and undo:** `local/backup-live-0.6.0-2026-12-11/` holds the live `flatface/`, `native/src`, the Cargo
  files and `scripts/` from before the merge, with their hashes. `UNDO.md` there gives the steps back, and
  `MERGE-LOG.md` what was done and checked. These exist only on the machine that did it.
- **The live tree is `v061-i`:**
  - Of the 40 files in `flatface/`, 39 are byte-identical to `v061-i`'s.
  - The 40th, the rebuilt `.pyd`, has `v061-i`'s size, section layout, code (`.text`), `.data`, `.pdata` and `.reloc`
    byte for byte. 22 bytes of `.rdata` (the CodeView record's GUID, the debug time stamps) and 2 header bytes (time
    stamp, checksum) differ: the stamps a linker writes per build.
  - The Rust crate (6 sources and the 2 Cargo files) is byte-identical to `local/native-061`, the crate `v061-i`'s
    `.pyd` was built from. The 9 app modules are byte-identical too.
  - So the `v061-i` proof applies to the live tree: 27 parts and 28 fixtures byte-identical, and the suite.
- **The suite on the live tree** (02:43-02:51): 188 tests OK in 462 s. The log equals `v061-i`'s apart from folder
  paths and the time. The run changed no file of the live tree.
- **With the corner-solver's weld on top** (in the live tree since 02:58; its proof: the live tree gives the weld-only
  engine's results on 27 parts and 28 fixtures, suite 192 OK), checked with every reuse guard on
  (`local/runs/live061-check4`, 03:33-03:38):
  - Parts: left magazine front, left magazine rear, Left magazine and Magazine_body, on the live tree with
    `FLATFACE_CHECK_REUSE=1`.
  - Two processes per part, so the STL-surface route ran in the helper on the arrays it was handed. The helper
    was used on all four.
  - The STEP DATA sections are byte-identical to the weld-only record (`kernel-rejections/out/weld2`), with no
    check message.
  - The weld collapsed 5 micro-edges on each fillet part, so the memos and the projections ran on welded meshes.
- **The patches no longer apply** to the live tree, which now holds them. `make_owner_patches.py` stops on these
  groups for the same reason (the text they change is gone).

**What the four save, together** (`run_engine_profiles.py`, in-process, one worker, the 27 parts; every run on a
shared machine, so the differences between runs carry several percent of noise):

| run | when | rebuild wall | rebuild CPU | assembly | `shape_metrics` |
|---|---|---|---|---|---|
| live 0.6.0 (`v060-base-parts`) | 2026-12-10 16:56-17:29 | 1,826 s | 2,388 s | 159 s | 95 s |
| the 0.6.1 set (`v061f-parts`) | 19:21-19:46 | 1,393 s (-24%) | 2,019 s (-15%) | 175 s | 93 s |
| + metrics reuse (`v061h-parts`) | 23:11-23:37 | 1,401 s | 2,050 s | 164 s | 72 s |
| + pipe projections (`v061i-parts`) | 2026-12-11 00:33-00:57 | 1,309 s (-28%) | 1,964 s (-18%) | 141 s | 75 s |

- The two later steps save little in total (the recorders: 17 s and 25 s of wall time), less than this machine's
  run-to-run noise on the long parts. Magazine_body alone moved from 252.9 to 243.9 to 224.6 s across the last three
  runs.
- Their effect shows on the parts they act on: left magazine rear's rebuild went from 95.1 to 82.9 to 61.1 s.
- In the app, a part runs its two chains in two processes, so its time is the longer chain plus the check
  (section 4). These in-process totals are an upper bound on what the app gains.

## 10. The clean timing for the 0.6.1 release notes (prepared 2026-12-11)

**What is compared.** 0.6.0 is the live tree as backed up just before the merge (`local/engines/v060-release`: the
backup's `flatface/` and `scripts/`, with the app modules 0.6.1 does not change). 0.6.1 is a copy of the live tree
taken when the run starts: the speedups and the corner-solver's weld. The copy is checked file for file against the
live tree, and both engines' hashes are kept with the run.

**How.** `local/timing-061.sh` runs `harness/ab_timing.py` on the 27 real parts. Each part runs as the desktop app runs
it:
- Each engine has one warm worker and one warm helper, from its own `worker_pool` and `helper_pool`. They are started
  before the first part, as the app starts them when STLs are chosen, and are warm before every part. A process start
  is never timed.
- The release benchmark's options: max deviation 0.1 mm, 150,000 triangles, 600 s, 4,096 MiB. Workers and threads
  are the rebuild's own.
- The two engines take turns on each part: A then B, then B then A on the next part. A slow drift of the machine
  falls on both.
- **Wall:** the engine's own benchmark measure (`scripts/Benchmark-Rebuild.py`, `run_desktop`), from handing the part
  to the warm worker until it is over, with its report and STEP written.
- **CPU:** user plus kernel time of the engine's job object over the same stretch: the worker, the helper and
  anything they start. Each job held six processes in the dry run: the server, the worker and the helper, each with
  its console host.
- **Machine state**, at the start and the end: the Python processes besides the run's own (what each runs, without
  paths), free commit and physical memory, CPU load over 5 s, and the power plan.
- The longest parts go first: 007, 006, 024, 017, 012, 023, 016, then the rest. A run stopped early still has the big
  parts and the fillet parts. The driver starts no new part after 55 minutes, and waits while less than 4 GB of
  commit is free.

**Expected length:** about 41 minutes for all 27 parts on both engines, plus about a minute to warm up. This is
estimated from the profiles' stage times, with the STL-surface route beside the worker's chain. The largest recorded
memory peak is about 1 GiB per worker, well under the benchmark's 4,096 MiB limit.

**Dry run** (03:09, 2 small parts, on a busy machine with 16 other Python processes): it works end to end.
`local/runs/ab-dryrun-20261211-0309` holds the outputs; the numbers there are not timings.

**Result** (03:40-04:07 on 2026-12-11, `local/runs/ab-060-061-20261211-0340`). The machine was quiet: no other Python
process at the start or the end, CPU 6-7% busy over 5 s from other programs, 16.6 GB of commit free, power plan
Balanced, 16 logical CPUs, 31.4 GB.
- **All 27 parts:** wall 914.8 s -> 708.2 s (**-22.6%**), CPU 1,873 s -> 1,579 s (**-15.7%**). The geometric mean of
  the per-part ratios is 0.825.
- **The 10 parts of 30 s or more:** -24.5% wall. **The other 17:** -13.2%.
- **Faces:** 26,336 -> 25,665 (-671, on 6 parts), from the weld.
- The weld's mesh pass costs 0.2-0.6 s on the large parts (+3.9 s over the 27). Part of the gain on the welded parts
  may come from the weld, if it means fewer rejected rounds.
- The gain is smaller than the in-process totals of section 9 (-28%) for two reasons. In the app, a part's STL-surface
  route runs beside the worker's chain, so time saved on the shorter chain does not shorten the part. And those runs
  shared the machine.

| part | 0.6.0 s | 0.6.1 s | 0.6.1/0.6.0 | 0.6.0 CPU s | 0.6.1 CPU s | faces 0.6.0 | faces 0.6.1 | first | notes |
|---|---|---|---|---|---|---|---|---|---|
| 001 i6-30x30l | 3.6 | 4.1 | 1.14 | 10.3 | 10.1 | 155 | 155 | A |  |
| 002 i6-30x30n | 2.0 | 2.1 | 1.06 | 4.6 | 4.0 | 75 | 75 | B |  |
| 003 HP_OfficeJet_9020_Tray_Extension_v1 | 1.1 | 1.1 | 1.00 | 1.7 | 1.6 | 37 | 37 | A |  |
| 004 Hebel | 4.6 | 4.3 | 0.93 | 7.6 | 8.4 | 220 | 220 | A |  |
| 005 Hebelhalter | 7.2 | 6.6 | 0.92 | 12.4 | 13.5 | 717 | 717 | B |  |
| 006 Magazine_body | 143.3 | 110.4 | 0.77 | 386.9 | 355.1 | 5032 | 5032 | B |  |
| 007 Magazine_body_200mm_1 | 172.6 | 167.8 | 0.97 | 428.6 | 384.5 | 4965 | 4865 | A |  |
| 008 Magazine_body_200mm_2 | 19.9 | 18.0 | 0.90 | 42.3 | 40.8 | 274 | 274 | B |  |
| 009 Magazine_lock | 1.0 | 1.1 | 1.05 | 1.5 | 1.7 | 24 | 24 | B |  |
| 010 pikatinirail | 8.6 | 7.5 | 0.87 | 14.3 | 14.5 | 60 | 60 | B |  |
| 011 pikatinirail_lang | 11.1 | 9.6 | 0.87 | 19.7 | 19.0 | 88 | 88 | A |  |
| 012 arm | 71.3 | 61.5 | 0.86 | 113.7 | 103.7 | 95 | 95 | A |  |
| 013 Buckle | 4.1 | 3.9 | 0.96 | 7.9 | 6.9 | 75 | 75 | B |  |
| 014 Compressed_slider | 9.5 | 8.5 | 0.89 | 14.6 | 12.7 | 24 | 24 | A |  |
| 015 left_magazine_front | 18.7 | 17.7 | 0.95 | 33.0 | 31.1 | 1926 | 1926 | B |  |
| 016 left_magazine_rear | 53.4 | 24.9 | 0.47 | 94.1 | 55.2 | 498 | 385 | A |  |
| 017 Left_magazine | 63.2 | 37.5 | 0.59 | 86.9 | 85.0 | 1536 | 1433 | B |  |
| 018 Load_mechanism | 2.3 | 2.3 | 1.02 | 3.2 | 4.0 | 82 | 82 | A |  |
| 019 Picatinny_Rail__v1 | 12.8 | 9.9 | 0.78 | 23.0 | 21.4 | 178 | 178 | A |  |
| 020 Picatinny_Rail_front | 19.2 | 14.8 | 0.77 | 32.9 | 30.5 | 66 | 66 | A | A: restarted [1, 0] |
| 021 Picatinny_Rail_rear | 45.9 | 30.4 | 0.66 | 75.7 | 62.2 | 120 | 120 | A |  |
| 022 Right_magazine_front_ | 22.4 | 18.7 | 0.83 | 52.9 | 45.2 | 1993 | 1993 | A |  |
| 023 Right_magazine_rear | 56.3 | 31.2 | 0.55 | 107.0 | 66.4 | 691 | 614 | B |  |
| 024 Right_magazine | 70.8 | 42.1 | 0.59 | 145.3 | 68.3 | 1633 | 1618 | A |  |
| 025 slide_block | 39.8 | 35.3 | 0.89 | 80.6 | 73.1 | 3012 | 3012 | B |  |
| 026 trigger | 39.4 | 29.3 | 0.74 | 58.4 | 50.0 | 2613 | 2350 | B |  |
| 027 washer | 10.9 | 7.6 | 0.70 | 14.1 | 10.2 | 147 | 147 | B |  |
| **all 27** | **914.8** | **708.2** | **0.77** | **1,873.2** | **1,578.9** | | | | |
