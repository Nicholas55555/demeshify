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
patches apply in either order. Its check (`local/engines/v061-f`, `local/verify-061f.sh`: 27 parts, 28 fixtures, the
suite) is running.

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
