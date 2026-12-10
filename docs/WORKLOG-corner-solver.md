# Work log: corner solver and the STL-surface route's remaining imperfections

Started 2026-12-08 18:50 EST by the worker session "corner-solver" (brief: build a corner solver across stacks, then
iterate on gap edges and faceted curved areas for about 15 hours; see docs/EXACT_EDGES_PLAN.md). Newest entries last.

Backups and references:
- Engine files as released in v0.5.12-preview: `../backup-v0.5.12-engine-before-corner-solver/` (rebuild.py,
  rebuild_blends.py, rebuild_kernel.py, rebuild_patches.py, rebuild_recognise.py, rebuild_repair.py).
- The 55-file v0.5.12 outputs stay the reference: `release/verification/v0.5.12-preview/desktop-*`.
- Diagnostic scripts written for this work live in the session scratchpad and are copied to
  `release/cad-check/scripts/diagnostics/` when they prove useful (corner_trace.py, census.py, run_many.py).

## 2026-12-08 18:50 Baseline (v0.5.12 source, in-process build_on_mesh, left magazine rear)

- 41 patches drawn whole, 713 edges stating a gap (largest 0.0106 mm), 0 crossing edges; 222 flat faces,
  63 cylinders, 8 cones, 11 tori, 569 triangles.
- Easings that ended loose: a corner held somewhere else by another surface 9, a corner that would move too far 8,
  a flat face not exactly on a corner 7, a blend that does not end square 2, others 2.
- The Fusion failures (C offset channel, D delete channel, E delete end fillet) are patch #2 (channel, cylinder
  r 6.2 about x through y -13.575, z 12) and #12 (its end fillet, torus R 7.2 r 1 on the same axis).
  Traced chain: the corner where #12's round of tube (on the top face z = 12, which holds the axis) meets its arc on
  the end face is pinned 1.57e-5 mm off the top face (vertex 2190). Cause: #12's round-of-tube side shares a vertex
  with the channel's rim line, so both are one "line" in `_fit_stack`; that line counts as the cylinder's, and the
  rule that puts the centre on a wall holding the axis (`on_centre`) is applied only when a sphere is on the line,
  not a torus. So: attempt 1 #12 loses its ends on facets (blunt), attempt 2 the channel loses its crossing curves
  (plain), attempt 3 #12 goes loose, and the channel's run into #12 is drawn on mesh edges.
- Other corner configurations seen on this part:
  - two rulings of cylinders about different axes along one flat wall (line + mesh or line + end-on-facets arc in
    each): each stack puts the corner where its own ruling is nearest the STL vertex, so they differ (held
    somewhere else; vertices 3242, 3244, 4982, 5591, 5675, 5707, 5775: the channel #2 with four vertical cylinders,
    #6/#7 with #48, #1 with #46). The exact corner is where the two rulings cross.
  - cones (45 deg countersinks) whose straight side lies on a 45 deg chamfer plane: the plane is skipped by the
    fit ("checked when the corners are placed") and the corners then miss it by up to 7e-5 mm (#55/#56/#66).
  - corners beside slivers of the STL: the smallest thing beside the vertex is 3e-5 to 9e-5 mm (6 float32 steps),
    so a corner may move only a tenth of that (vertices 799, 847, 848, 2587, 2588, 2608, 2610).

## 2026-12-08 19:40 Iteration 1: torus centre on the face that holds the axis; corner solver across stacks

Changes (flatface/rebuild_patches.py):
- `_fit_stack`: a flat face that holds the axis, along a line a cylinder shares with the round of a torus's tube (the
  mouth of a channel rounded by a torus), now also puts the centre on that face (`held_axis`, tried after the required
  walls and dropped if the rest cannot meet it). Before, only a sphere on the line did that.
- Corner solver: `_on_locus`, `_meet` (point / line / circle loci: two lines, a line and a circle, two circles, in one
  plane or not, meeting at a clear angle, sine >= MIN_MEET 0.05). In `_fit_stack`, a corner fixed by the stack only
  along a curve (a ruling whose other side is drawn on mesh edges, the round of a tube, an arc corner with nothing
  else holding it) records that curve (`loci`) and goes where another stack or the solver has put it when that lies
  on its curve (`settle`). Where two stacks still put a corner in different places and their curves meet within the
  move limits, the meeting point goes to `state.solved` and the plan is made again (`_NoBand` detail 'solved', no
  easing); at most MAX_SOLVES (3) times per corner. Otherwise today's path (held somewhere else) is taken.

Measured (in-process census, 19 STL-surface parts; then the 55-file benchmark through the CLI from a frozen copy):
- left magazine rear: channel #2 and end fillet #12 now one stack, both exact (no loose/plain); 41 -> 37 drawn whole,
  713 -> 562 gap edges, 0 -> 4 crossing curves, 879 -> 872 faces, 569 -> 560 facets; 4 corners solved.
- 55 files: all complete. 43 STEP files byte-identical to v0.5.12 (all constructed-route parts, all 28 fixtures,
  4 surface parts). 12 surface parts changed: gap edges 8,624 -> 8,078, crossing curves 10 -> 18, facets 20,279 ->
  19,926, cut to clear strips 153 -> 149, ellipses 90 -> 95, faces on the 27 real parts -403 (slide block 3,415 ->
  3,003: a cylinder that was cut into strips is one face now). Max deviation unchanged within 1e-4 mm.
- Worse in face count: Hebel +2, Magazine_body +5, Magazine_body_200mm_1 +7, Left magazine +3, left magazine front +1,
  Right magazine +1, trigger +4 (each with fewer gap edges). Cause (Hebel traced): two cylinders' rulings in one wall
  meet 2.4 um from the STL vertex; a third flat face through that vertex then misses the corner by 1.3e-5 mm and gives
  up its triangles there.
- Times: not comparable yet (v0.5.12's were the packaged EXE as the desktop app runs it, these the CLI from source
  with other work beside it; the unchanged fixtures took 290 s against 209 s).

Checks handed to the original session (it offered): Fusion edits A-F on
release/fusion-test-pack/corner-solver-v1/6-left-magazine-rear.step; OpenCascade and SolidCraft checks on the 12
changed files in release/cad-check/corner-solver-v1/real-parts/.

Next: make a solved corner respect a third flat face (or not solve), then the biggest remaining sources: flat faces
that miss a pinned corner (1,059 events over the 19 parts; most are the vertices of ends on facets, where the flat
face beyond gives up a row of triangles), corners beside slivers, and crossings other than cylinder-cylinder.

## 2026-12-08 20:10 Checks of v1 by the original session

- Fusion (left magazine rear v1): import solid, 869 faces in Fusion (877 before); A, B, F ok as before; C (offset channel)
  and D (delete channel) fail with the same messages as v0.5.12; E (delete end fillet) now fails cleanly
  ("ASM_API_FAILED") where v0.5.12 made a body Fusion could not measure. Its edge survey: the channel's crossings,
  rims and arc into the end fillet are exact now; still on mesh edges: the channel against the blend round the
  half-round end of a slot in its floor (31 edges, tangent), and the end fillet against a three-fillet corner left as
  facets, a flat strip and the slot fillet.
- Why (traced): the slot (4 mm wide, walls y = -13.575 +- 2, through the channel's floor) has 0.5 mm fillets along its
  top edges and ends in a half-round (vertical r 2 at x 40.5). The fillet round that end, between the vertical r 2 and
  the channel, is a rolling-ball blend that no torus fits; the blend search named it as 6 tori with tilted axes. Under
  the end fillet is a vertex blend (three fillets meeting) left as facets. Offset and delete need those as real
  surfaces: the "proper blend surface" stage. The user (via the original session): keep the order, first #99 exact
  and the cheaper exactness fixes across all parts, then blend faces for the left magazine rear; keep surfaces on the
  STL's vertices (mechanical parts need exact placement).
- OpenCascade edit check on the 12 changed parts: all 72 edits keep their v0.5.12 verdict.
- SolidCraft: no edit verdict changed; its gap-edge count fell on 9 files; slide block's "edges off their faces" rose
  1020 -> 1053 (faces 3405 -> 2993); Right magazine rear now fails SMLib's own import check (coincident edges, a
  zero-length UV trim curve, an edge shorter than its tolerance), as left magazine rear already did in v0.5.12.

## 2026-12-08 20:30 Iteration 2: partly loose, lines past a bend, free corners on flat faces, held end heights

Changes (flatface/rebuild_patches.py):
- Partly loose: `give_up(..., at=vertices)`: a patch drawn whole that fails at a known vertex (held somewhere else,
  moving too far, a flat face off a corner, a triangle turned over, not ending square) first draws only the runs
  through those vertices on straight edges (`state.meshed`, `_outline(meshed=...)`) and keeps the rest exact; up to
  MAX_MESHED (8) such corners, then loose as before.
- `_cut_at_bends`: a run between two cylinders standing side by side that is no straight line as a whole is cut where
  it bends away (into a blend): its straight part is a line, shared exactly, the rest is drawn on straight edges. Made
  the slot fillet's 131 mm tangent line along the channel exact.
- `settle` also puts a free corner (end of an exact curve whose other side is on straight edges) where its curve
  crosses a flat face that has the vertex on its outline (`_through_plane`), so that face keeps its triangles there.
- An end on facets (no face fixes its height) takes the height of a corner another stack already put (within
  RIM_FIT_MM), and that height wins its level (`run['held']`).
- A one-edge end on facets whose arc bulges less than THIN_END_MM (1e-4 mm) past the facet edge ends on that edge
  (stating the bulge as its gap) instead of a thin face that thin (SMLib: coincident edges).

Full rebuilds (CLI, current source): left magazine rear 822 faces (v0.5.12 879, v1 872), gap edges 489 (713),
crossing curves 4 (0), facets 558 (569), max deviation 0.039 (0.039); Right magazine rear 932 faces (940), gap
edges 432 (678), deviation 0.0102 (0.0102).

## 2026-12-08 22:00 Iteration 3: partly loose refined; two rules tried and dropped

- Partly loose now first draws only the shorter of the runs ending at the trouble corner on straight edges (the
  corner then lies on the longer run's curve), and every run there only if that fails again (`meshed` maps a corner
  to level 1 or 2). On arm a 67-edge cone arc had gone onto mesh edges because a short run beside it failed.
- Tried and removed: (a) a one-edge end on facets drawn on the facet's edge always: arm's four big tori (R 5.25 r 2)
  were then rejected by the kernel and went loose; now that rule is eased away first (`thinned`/`thick`) when such a
  patch fails. (b) Giving a torus back the ring of triangles a tangent flat face took (`_tangent_rings`): it found
  nothing on arm (there the flat face itself has vertices 0.027 mm outside the tangent circle) and wrecked Compressed
  slider (14 flat faces became 1,653), so it is gone.
- Census of the 19 surface parts against v0.5.12 (in-process): gap edges 8,624 -> 6,270, crossing curves 10 -> 18,
  drawn whole 468 -> 451, flat faces 7,348 -> 7,121, facets 20,279 -> 19,978. More facets than v0.5.12 on Hebel +3,
  Magazine_body +43, Magazine_body_200mm_1 +40, Right magazine +4, arm +4, trigger +8: mostly two-triangle flat strips
  beside patches that are no longer loose (their corners are pinned now, so each strip splits into 2 triangles).
- v5 benchmark (55 files, before the refinement): all complete; 28 fixtures and 11 constructed-route parts
  byte-identical to v0.5.12; Magazine_body 5,063 -> 5,112 faces, Magazine_body_200mm_1 5,074 -> 5,103 (more thin end
  faces and strips), slide block 3,415 -> 3,013, left magazine rear 879 -> 822, Left magazine 1,909 -> 1,859,
  Compressed slider 37 -> 26; max deviation within 0.001 mm of v0.5.12 (Left magazine 0.0142 -> 0.0151).

## 2026-12-08 22:35 Iteration 4: rolling-ball fillets as one face (pipes); chamfers kept whole

- New `flatface/rebuild_pipes.py`: a fillet of radius r between two crossing cylinders is the pipe of radius r about the
  spine where the cylinders, each offset by r, cross. `find_pipes` (in `build_on_mesh`, first tier only) takes blend
  pieces named by the search (tori, cylinders of radius <= 3 mm) whose vertices lie within PIPE_FIT_MM (0.002) of such
  a pipe between two neighbouring cylinders, with the facets and scraps (<= 6 triangles) between them, and makes them
  one 'pipe' patch. Its surface is a rational B-spline: across, an exact circular arc in two quadratic spans (5 poles);
  along, a cubic through cross-sections 0.2-0.025 mm apart until within EXACT_PIPE_MM (2e-8) of the true pipe; its
  iso-curves w = 0 and 1 are the curves of contact. The two cylinders draw those as exact edges (run kind 'spring';
  `_fit_stack` treats them like mesh runs, `_settle_pipe_corners` puts their corners where the contact curve meets the
  ruling or circle the cylinder put them on); everything else round the pipe is on straight edges. If any pipe of a
  part cannot be drawn, the tier is built again without pipes (as before).
- Left magazine rear: the slot-end blend (six tori and a tilted cylinder before) and a fillet round a post are pipes.
  First version used a polynomial grid (14,352 poles; file 4.9 MB); the original session flagged the density; now
  830 poles (file 3.47 MB, fewer points than v0.5.12's). Placement (their placement.py): surfaces within 0.0011 mm of
  the STL's vertices, the pipes within 1.1e-3 mm of the vertices near them.
- Regression found by the original session on v8 and fixed in v9: the four 45-degree bottom chamfers (2-3 triangles,
  83-96 mm2) had fallen apart into triangles because small cones at their ends now pin corners the chamfer planes miss
  by 4e-5 mm; Fusion B and F then failed. Now a flat face that would lose a quarter or more of its triangles to a
  corner, and meets all its flat neighbours at a crease (>= CREASE_DEG 20; facet strips of curved surfaces do not),
  is kept whole: the curved patch draws its runs at that corner on straight edges instead.
- Fusion on v9 (original session): A, B, F as v0.5.12; C now "an existing fillet or chamfer could not be deleted"
  (v0.5.12: "could not be detected"); D, E still fail. Their Delete Face survey (corner-solver-v9/FUSION_BLOCKERS.md):
  Fusion can delete the straight slot fillets, fillet 149 and the four cylinders near x 47-55, not (1) the end fillet
  (a row of nine 0.0025 mm2 facets: the three-fillet corner with the slot fillet and fillet 149) and (2) the slot-end
  pipe, whose junctions with the straight slot fillets follow 7-8 mesh edges (pipe from x 40.42, fillets ending at
  40.50-40.75) instead of one arc at x 40.5 where the slot's sides meet its half-round end.
- Partly loose: "the shorter run" is by edge count again (by length cost trigger 79 gap edges); SHORTER_BY_LENGTH.
- Next: one exact arc where a pipe meets the straight fillets that continue it (split their triangles at the plane
  through the spine's end, square to the fillet's axis); then the three-fillet corner; then release.

## 2026-12-08 23:15 Iteration 5: one exact arc where a pipe meets the fillets that continue it; spindle-torus corners

- `find_pipes` now also finds the straight fillets that continue a pipe: a neighbouring cylinder of the pipe's radius
  (within 2%) whose axis touches the spine (closed form: the point of its axis nearest the other support's axis, then
  onto the spine; within 0.002 mm). Their triangles are split at the plane through that point square to their axis
  (the ones past it go to the pipe). The junction is a new run kind 'section': on the cylinder, its end circle there;
  on the pipe, the same edge with a pcurve projected onto the B-spline. Left magazine rear: the slot-end pipe's
  outline is now four exact edges (two section arcs at x 40.4998, two curves of contact).
- Fusion v11 (original session): A, B, F pass; C, D, E fail as v9. Their survey: the pipe with its two straight fillets
  (its whole tangent chain) deletes; the blocker is the end fillet, bordered by the facets of the three-fillet corner.
- That corner was 254 triangles, not 9: its blend is a spindle torus (tube 0.4997 wider than ring 0.4834), which an
  old rule ('its tube is wider than its ring') refused. The patch lies on the torus's outer part (-90 to -11 degrees
  round the tube; it crosses itself at +-165 degrees, on its axis). A spindle torus is now drawn when every vertex of
  the patch is at least SPINDLE_CLEAR (0.25) tube radii from the axis and SPINDLE_CLEAR_DEG (10) round the tube from
  the crossing (SPINDLE = False restores the rule). OpenCascade writes it as SURFACE_OF_REVOLUTION of a circle (STEP's
  toroidal_surface needs ring > tube); Fusion imports it as one NURBS face.
- Left magazine rear v12: accepted, 512 faces (v11 758, v0.5.12 879), facets 259 (502), gap edges 323 (302), deviation
  0.039 mm, volume -0.0313%, 73 s, OpenCascade valid. All six borders of the corner face are on straight edges for now
  (its corner with the end fillet, channel and slot fillet is a tangent point, which loci cannot meet).
- Fusion v12 (original session): A, B, C, F pass (C for the first time on this part); the corner face deletes alone and
  with its chain; the end fillet deletes with its chain but not alone (E), as one member of a native tangent chain;
  D (channel) goes through when the end fillet, corner face and fillet 21.11 are added to its selection (being checked).
  Placement: sampled STL vertices within 0.002 mm (corner face 2.4e-3 max, mean 2.5e-4).

## 2026-12-09 00:55 Iteration 6: sparing small flat faces can no longer make a patch worse

- The v10 benchmark (55 files: all complete, the 28 fixtures and the 10 constructed-route parts byte-identical) showed
  three parts worse in one count: pikatinirail_lang 0 -> 96 gap edges (facets 54 -> 34), Magazine_body_200mm_1 facets
  2347 -> 2446 (gap edges 702 -> 616), Magazine_body facets 2184 -> 2217 (gap edges 607 -> 499).
- Attribution by switching features off one at a time (scratchpad toggle_facets.py): the corner solver, the thin-end
  rule and the pipes change neither; the sparing of small flat faces (iteration 4) caused all of pikatinirail_lang's
  gap edges and 59 of Magazine_body_200mm_1's facets; partly loose trades facets for gap edges on the Magazine_body
  parts (+25/+53 facets, -125/-118 gap edges).
- Two mechanisms, both fixed: (1) a spared patch whose kernel face then failed was eased further, to wholly loose
  (pikatinirail_lang: a cylinder with four spared corners). Now sparing is only ever one more partly-loose corner
  (`_State.may_spare`: within MAX_MESHED, never for a loose, exact or dropped patch), and before a spared patch is
  eased any further for any reason it first gives its spared corners back (`_State.unspare`; it is then marked and
  not spared again: there the small flat faces give up triangles, as before). (2) Spared corners on two cylinders
  made the self-check find the surface meeting itself there and beside them; the neighbours were then drawn as before,
  cut to facets. Now when the self-check finds a clash at a patch with spared corners, those are given back first and
  nothing else is given up that round (the round does not count against SELF_CHECK_ROUNDS).
- Results (in-process, current source): pikatinirail_lang 42 facets, 0 gap edges (v0.5.12 54, 0); left magazine rear
  258 facets, 318 gap edges, chamfers whole; Magazine_body_200mm_1 2379 facets, 608 gap edges (v0.5.12 2347, 702);
  Magazine_body 2219, 512 (v0.5.12 2184, 607). SPARE = False switches sparing off.
- New tests: tests/test_corner_solver.py (13): corner loci meeting (and not meeting at shallow angles or tangent
  circles), the pipe's spine, contacts, its continuation point and exact surface, and the sparing bookkeeping.
- Fusion (original session): the compressed slider (the pack's other STL-surface file) passes all six edits with the
  current engine, same volume changes as v0.5.12 to the last digit, 26 faces (37). Native-parity variants D* and E*
  recorded in release/fusion-test-pack/native-reference/NATIVE_PARITY.md: the left magazine rear v12 passes A, B, C,
  F, D*, E*; strict D and E fail the way a native Fusion fillet network does.

## 2026-12-09 00:20 Iteration 7: v13 benchmark findings; pipe search 10-20x faster; spindle tori limited

- Full test suite on the source (130 tests): one failure, `test_surface_whose_end_on_facets_cannot_be_closed_...`:
  `earlier_tiers_failed` had 3 entries instead of 2, because the first tier is now tried with pipes and again without,
  and a failure before any pipe came into it was recorded twice. Now a pipes tier that fails before finding pipes is
  not recorded (the same tier without pipes says why); one that fails with pipes is recorded as "..., rolling-ball
  fillets as one face: ...". The test passes.
- v13 benchmark (engine with iteration 6; run beside the test suite, so its times are high): all 28 fixtures and the
  10 constructed-route parts byte-identical; but **Magazine_body went from complete to partial** (deviation 0.046 ->
  0.122 mm, limit 0.1): a new spindle torus there (ring 0.514, tube 1.189) strays 0.122 mm from the STL (scratchpad
  where_dev.py: the rebuilt points beyond the limit all lie on it). The spindle tori of the corner blends elsewhere
  are near-ring (ring/tube 0.967-0.996: left magazine rear, Left magazine, Right magazine, Right magazine rear,
  trigger). Now SPINDLE_MIN_RING = 0.9: fatter spindles stay refused. Magazine_body: 0.046 mm again.
- trigger's deviation 0.0097 -> 0.0135 mm comes from its two (near-ring) spindle tori now being drawn: the bulge of a
  true surface between the STL's vertices where facets were before; within limits, kept.
- Time: STL-surface parts took about twice as long as v0.5.12 in v10 (Left magazine 50 -> 112 s, Right magazine 49 ->
  107 s). Right magazine in-process: find_pipes 20 s finding nothing, and 37 plan rounds instead of 20. `Pipe.distance`
  now runs Newton for all points at once (`_spine_points`, `_tangents`; max difference 7e-16 from the scalar version,
  30x faster): find_pipes 8.4 -> 0.8 s on the left magazine rear (same two pipes), 29 -> 1.7 s on Right magazine.
  Spared corners are now given in one attempt per patch (same results on five parts). Right magazine build_on_mesh
  105 -> 59 s (v0.5.12 45 s; the extra plan rounds remain: partly loose and solved corners each take a round).
- Gap-edge survey of v13 (scratchpad mesh_runs.py + sum_meshruns.py, 19 parts): of 10,488 STL edges in runs on straight
  edges or ends on facets, the largest groups are one-edge runs between a curved patch and a facet (cylinder 1,561,
  torus 768), ends on facets (torus 928, cylinder 547), tori and cones whose end circle on a flat face square to their
  axis is on straight edges (740 + 666, almost all on arm), crossings cylinder-torus (606 per side), coaxial
  cylinder-cone junctions (452), cylinder-cylinder crossings (398), torus-torus (350).

## 2026-12-09 00:50 v0.5.13-preview build started (engine v14); iteration 8 (stretches shared with flat faces) in a copy

- v14 benchmark (quiet machine, source tree, scratchpad engine-v14): 27/27 real parts and 28/28 fixtures complete;
  fixtures and the 8 constructed-route parts plus 2 surface parts byte-identical to v0.5.12. Over the 19 STL-surface
  parts: faces 28,754 -> 26,946, gap edges 8,624 -> 6,677, facets 20,279 -> 18,624, drawn whole on straight edges
  468 -> 436, crossing edges 10 -> 18, ends on facets 252 -> 312. Trades (documented in REBUILD_PROTOTYPE.md "What
  changed in v0.5.13-preview"): Magazine_body/_200mm_1 +33/+32 facets (-108/-94 gap edges), Hebel +3 facets, trigger
  +40 and slide block +11 gap edges (-207/-352 facets); trigger deviation 0.0097 -> 0.0136 mm (its corner blends drawn).
- Version strings set to 0.5.13-preview (scratchpad set_version_0513.py), notes inserted (REBUILD_PROTOTYPE.md section,
  RELEASE_README.txt NEW IN 0.5.13; CRLF kept), Build-Portable-Windows.ps1 started 00:45.
- Iteration 8, in scratchpad engine-dev (not in the source tree while the build runs): arm's eight big tori and four
  cones drew 85- and 67-edge ends on flat faces square to their axis on straight edges (about 950 of its 1,170 gap
  edges). Cause: `_outline` cuts a stretch at corners (`_cut_at_corners`); a one-edge piece at a corner could not be
  exact, and a rule then put the whole stretch shared with the flat face on straight edges, because the flat face looks
  its edges up by the whole stretch (`arcs[key]`) and found nothing for pieces. Change: pieces of a stretch shared with
  a flat face are tagged ('shared': the stretch), each drawn as it can be (exact or straight), and `_assemble` hands the
  flat face their edges in order (`arcs[stretch] = pieces`; the straight ones among them counted as used by the flat
  face too, else "an edge ... not shared by exactly two faces"). arm through the full pipeline: accepted, **95 faces
  (v0.5.12 1,056)**, 14 facets (928), 510 gap edges (1,335), deviation 0.0122 mm, volume -0.0022%.

## 2026-12-09 01:00 v0.5.13-preview built; iteration 8 checked and ported (tree now 0.5.14-dev)

- Build (scripts/Build-Portable-Windows.ps1): 143 tests passed (130 + 13 new), PyInstaller, packaging:
  release/FFF-v0.5.13-preview.zip, 325,427,400 bytes, SHA-256 09a3b8de696309d19397ed65909cfa934ca83e99ba6b74ee05bb0e3267b2b156.
  Frozen-source check: 32 of 32 flatface modules same as the source (rebuild_pipes included), compiled kernels the
  source tree's (rebuilt for Cargo version 0.5.13). Archive check: 3,049 entries, CRC and all 3,048 manifest hashes
  pass, README_RELEASE.txt = docs/RELEASE_README.txt. Extracted to release/FFF-v0.5.13-preview (3,049 files).
- Iteration 8 (stretches shared with flat faces, engine-dev) over the 19 surface parts, in-process with deviation
  (scratchpad where_dev.py, dev1/where): no tier fails, deviations as before; facets 18,636 -> 17,704, gap edges 6,691
  -> 6,023 (against v13's in-process numbers); arm 926 -> 14 facets, 1,170 -> 510 gap edges; the others within +-10.
  First version failed on Magazine_body ("'<' not supported between 'int' and 'tuple'": vertex keys can be tuples);
  fixed by matching straight edges by both vertex orders instead of sorting. Ported to the source tree; the tree now
  says 0.5.14-dev (rebuild.VERSION, window title, workspace folder; build default 0.5.14-preview).

## 2026-12-09 01:10 v0.5.13-preview verified; v15 benchmark (iteration 8) and a trim follow-up running

- Smoke test (scripts/Test-Portable-Windows.ps1 on the ZIP): 58/58 checks, extraction to a 175-character path,
  3,048 manifest hashes on disk, the frozen GUI workflow (release/verification/v0.5.13-preview/portable-smoke.txt).
- Packaged EXE, 55 files, worker per part + warm helpers (runs.log, desktop-cold-*): all complete; all 55 STEP files
  byte-identical to the v14 source run; 28 fixtures + 10 real parts identical to v0.5.12. Wall clock: real parts
  665.8 s (v0.5.12 504.6), fixtures 85.4 s (73.0). Work summed: 19 STL-surface parts 1,105 s (833), 8 other real parts
  111 s (88), fixtures 244 s (209).
- Records: release/verification/v0.5.13-preview/VERIFICATION.md, release/RELEASE_NOTES-v0.5.13-preview.md (Fusion line
  for the release's left magazine rear pending the original session's re-check: release/fusion-test-pack/
  v0.5.13-preview/; the release's compressed slider is byte-identical to the v12 file that passed all six edits).
- Iteration 9 drafted in scratchpad engine-dev2 (on top of v15): where partly loose puts the runs at a corner on
  straight edges, a run with a flat face beyond keeps all but its own edge at that corner exact (TRIM_MESHED); the
  flat face takes the pieces in order (iteration 8's 'shared'). Running over the 19 surface parts.

## 2026-12-09 01:25 Iterations 8 and 9 measured; v0.5.13's Fusion check done; arm to Fusion

- Original session's Fusion check of the v0.5.13 release files (release/verification/v0.5.13-preview/fusion-test-pack/
  FUSION_PACK.md): no regression; left magazine rear A, B, C, F as v12, D*, E* and the end fillet's whole chain go
  through, strict D/E fail as on native fillets; slider 6/6; placement within 0.0020 mm of sampled STL vertices.
  Linked from VERIFICATION.md and the release notes.
- v15 benchmark (iteration 8 only; source tree run, engine copy): 55/55 complete, fixtures identical; against the
  v0.5.13 release run 15 real parts identical, 12 differ: arm 1,055 -> 95 faces (facets 926 -> 14, gap edges 1,170 ->
  510, triangles given up by flat faces 374 -> 14), the rest within a few edges (Magazine_body -6 facets +13 gap
  edges, trigger +3 gap edges). STL-surface gap edges summed 6,677 -> 6,023.
- Iteration 9 (TRIM_MESHED, engine-dev2): over the 19 surface parts in-process, gap edges 6,023 -> 5,445, facets and
  deviations unchanged, no tier fails (arm 510 -> 206, trigger 534 -> 454, left magazine rear 317 -> 275, Left
  magazine 530 -> 490, Magazine_body 512 -> 480, Magazine_body_200mm_1 609 -> 575, Hebelhalter 49 -> 21). Ported to
  the source (engine copy v16 = both).
- arm built by v16 through the full pipeline: accepted, 95 faces, 206 gap edges, 14 facets, deviation 0.0122 mm,
  volume -0.0031%; staged in release/fusion-test-pack/arm-v0.5.14-dev/7-arm.step for the original session, which
  made an arm baseline on v0.5.13 (2 bodies, 1,051 faces; A ok but grows 348 faces, B and D fail: 4/6).

## 2026-12-09 02:10 v0.5.14 build restarted; iteration 10 (two-circle bands are cones) in engine-dev3

- The first v0.5.14 build was cut off mid-test at 01:46, when this session (and the original one) restarted; nothing
  had failed. Rebuilt from the same engine (v16 + version strings) at 02:01.
- Fusion on v16 (original session, release/fusion-test-pack/arm-compare/ARM_CHECK.md and v0.5.14-dev/FUSION_PACK.md):
  arm and the left magazine rear keep every verdict of v0.5.13; arm's side-face extrude now adds 16 faces instead of
  348. Arm's B (offset side face) fails in both versions; their trace: one face of a 45-degree chamfer chain's corner,
  a 3.37 mm2 band, is a torus (R 8.879, r 5.145) where a 45-degree cone belongs; its edges carry arm's largest gap,
  0.0122 mm. Placement note from them: OpenCascade's volume of these solids drifts with the stated gaps (OCC minus
  Fusion 3.25 -> 0.77 mm3 as edges became exact), Fusion's stays within 0.26 mm3.
- Cause (scratchpad cone_debug.py): the blend search named the band (26 triangles) as a torus. Its vertices lie on
  only two circles about the axis (profile points (5.0, 5.0) and (5.5, 5.5)); the screw-motion axis of so narrow a band
  is 20 degrees off, so `alone()` never tries the cone, and the torus fit (which frees its axis) passes through both
  circles. Change (rebuild_blends._bands_as_cones): a named torus whose vertices all lie on two circles about its axis
  (within BAND_RING_MM 1e-4) is replaced by the cone through them (half-angle 1-89 degrees). arm through the full
  pipeline: the band is the 45-degree cone (apex z 11.5 on the z axis through (19.753, -7.0)), 95 faces, gap edges
  206 -> 48, largest gap 0.0122 -> 0.0024 mm, deviation 0.0122 -> 0.0034 mm, volume -0.0031% -> -0.0013%.

## 2026-12-09 02:35 v0.5.14-preview released (engine v16); v0.5.15 candidate (v17: cone bands) benchmarking

- release/FFF-v0.5.14-preview.zip, 325,429,148 bytes, SHA-256 08e06b94aa72846bcfacdd3b4ae7419abd36b40161d09a4d7291e24305c5bf96,
  extracted at release/FFF-v0.5.14-preview. 143 tests in the build, frozen code = source (32/32; kernels rebuilt for
  Cargo 0.5.14), archive check, 58/58 smoke checks. Packaged 55-file run: all complete, all identical to the v16 source
  run; against v0.5.13: fixtures and 14 real parts identical, 13 only improve (gap edges 6,677 -> 5,445, facets 18,624
  -> 17,704); real parts 568 s on the clock (v0.5.13 666, v0.5.12 505). The pack's left magazine rear, arm and slider
  are body-identical to files already run in Fusion (no regression). Records: release/verification/v0.5.14-preview/,
  release/RELEASE_NOTES-v0.5.14-preview.md.
- Tree now 0.5.15-dev with iteration 10 (two-circle torus bands are cones, rebuild_blends._bands_as_cones) and two
  tests for it in tests/test_corner_solver.py (15 tests). Over the 19 surface parts in-process it changes only arm
  (gap edges 206 -> 48, deviation 0.0122 -> 0.0034 mm). Its arm is with the original session for Fusion edit B
  (release/fusion-test-pack/arm-v0.5.15-dev/7-arm.step). 55-file benchmark of engine v17 running (recognition-level
  change: fixtures and constructed routes must come out unchanged).

## 2026-12-09 03:00 v17 benchmark clean; iteration 11 (coaxial runs at partly-loose corners) in engine-dev4

- v17 (cone bands) 55-file benchmark: 55/55 complete; against v0.5.14 only arm differs (gap edges 206 -> 48, deviation
  0.0122 -> 0.0034 mm, torus 17 -> 16, cone 7 -> 8); 26 real parts and all 28 fixtures byte-identical. STL-surface
  gap edges 5,445 -> 5,287.
- Survey of v17 (mesh_runs, 19 parts): 8,347 STL edges in straight-edge runs or ends on facets; besides one-edge borders
  with facets (cylinder 1,567, torus 773) and ends on facets (456 + 417), crossings cylinder-torus 605 per side,
  cylinder-cylinder 398, torus-torus 352, and coaxial cylinder-cone junctions 314 per side, torus-cylinder 134 per side.
  Coaxial junctions should be exact circles; scratchpad coaxial_why.py: most are on straight edges only because a
  partly-loose corner at their end puts every run there on straight edges (trigger 132 of 186 edges, left magazine
  rear 96 of 130, Left magazine 92 of 116).
- Iteration 11 (engine-dev4): the corner-edge trim of iteration 9, extended to runs with a coaxial curved surface
  beyond. Both sides must cut alike, so `_plan` collects, before the outlines, the patch-boundary edges at every
  level-2 meshed corner (`trims[0]`) and the level-1 corners (`trims[1]`, where only the shorter run goes on straight
  edges: no coaxial cut there); `_outline` cuts a coaxial run (>= 3 edges) at an end whose edge is in trims[0] into
  the exact rest and that one edge on straight edges, on both patches. First results: trigger gap edges 454 -> 433,
  left magazine rear 275 -> 232, same facets and deviation.

## 2026-12-09 03:30 Iteration 11 measured; v18 benchmark clean; v0.5.15-preview building

- Iteration 11 over the 19 surface parts (in-process, against v17): gap edges 5,287 -> 5,117, deviations unchanged,
  no tier fails; Left magazine 490 -> 428 gap edges with one triangle more (flat group 32 gives up one triangle at a
  corner the new exact piece holds: scratchpad facets_diff.py), Magazine_body_200mm_1 575 -> 551, Right magazine 585 ->
  576, Right magazine rear 448 -> 437, left magazine rear 275 -> 232, trigger 454 -> 433.
- v18 (cone bands + iteration 11) 55-file benchmark: 55/55 complete, fixtures and 20 real parts byte-identical to
  v0.5.14, 7 differ as above (arm as v17). 145 tests pass (2 new band tests).
- Fusion (original session, arm-compare/ARM_CHECK.md "0.5.15-dev"): with the cone band, arm's edit B (offset side face)
  works (+1,564.928 mm3; Fusion carries the offset over the r 8 full round, as on a native bar); A, C, E, F as before,
  D fails alone as natively, D* goes through. Remaining difference from native at B +0.5: the upper bores' mouth tori
  touch the lower ones tangentially (axis distance = 2 x footprint radius) and FlatFace joins them with three short
  edges (0.379, 0.379, 0.027 mm) instead of one point; Fusion then offsets those bores instead of re-making the rounds.
  Next target noted: meet two coaxial-parallel tori that touch at their tangent point. Fusion crashed afterwards in a
  native-only test sweep (not our files); Fusion checks wait for a restart.
- v18's arm is body-identical to the arm-v0.5.15-dev file Fusion ran. v0.5.15-preview build started 03:25 from v18.

## 2026-12-09 04:00 v0.5.15-preview released (engine v18)

- release/FFF-v0.5.15-preview.zip, 325,430,839 bytes, SHA-256 520f7422902a797195809cbe094db6ef098fe89bb7930b76df347109617b89dc,
  extracted at release/FFF-v0.5.15-preview. 145 tests in the build, frozen code = source (32/32; kernels for Cargo
  0.5.15), archive check, 58/58 smoke. Packaged 55-file run: all complete, identical to the v18 source run; against
  v0.5.14 fixtures + 20 real parts identical, 7 state fewer gaps (5,445 -> 5,117). Real parts 565 s on the clock.
- Fusion: arm of this release = arm-v0.5.15-dev, where edit B goes through for the first time; slider = v0.5.14's; the
  left magazine rear = v0.5.15-dev (all non-Fusion checks pass, no face changed); its Fusion edits wait for Fusion,
  which crashed in an unrelated native test sweep. Records: release/verification/v0.5.15-preview/,
  release/RELEASE_NOTES-v0.5.15-preview.md.
- Over the night (19 STL-surface parts of the benchmark): faces 28,754 (v0.5.12) -> 25,986, gap edges 8,624 -> 5,117,
  triangles left 20,279 -> 17,705; all 28 fixtures and the 8 constructed-route parts unchanged throughout. Parts still
  worse than v0.5.12 in one count: Magazine_body +27 and Magazine_body_200mm_1 +30 triangles (127/151 gap edges fewer),
  Hebel +3 triangles (13 fewer gap edges), slide block +11 gap edges (352 triangles fewer), trigger deviation 0.0097 ->
  0.0136 mm (its corner blends drawn as true surfaces; 207 triangles and 58 gap edges fewer).

## 2026-12-09 04:30 REGRESSION in v0.5.15: coaxial trim breaks Fusion B and C on the left magazine rear; v0.5.16 builds without it

- Fusion back (original session): the packaged v0.5.15 left magazine rear gives A and F, but B (press-pull the blue
  face: ASM_LOP_TWK_NO_LOOP, "could not create a valid result") and C (offset the channel: ASM_REBL_REMOVE_FAILED)
  fail; v0.5.14's file in the same Fusion session passes A, B, C, F as before. The faces are identical (their face
  diff v16 -> v18), and v17 (cone bands) left that part byte-identical to v16, so iteration 11 (the coaxial trim) is
  the cause. Lesson: an edge-only change that the benchmark scores as better (gap edges 275 -> 232) can still break
  Fusion's offset and press-pull; every change that touches the left magazine rear needs the pack run before release.
- The source engine is back to v17 (rebuild_patches.py from engine-v17; the coaxial trim gone). v0.5.16-preview =
  v0.5.14 + cone bands; its arm and left magazine rear are the files Fusion already ran (B works on arm; left magazine
  rear 4/6 as v0.5.14). v0.5.15's release notes and VERIFICATION.md now say it is superseded.
- Wider sparing (CREASE_DEG = 0: every flat face that would lose a quarter of its triangles at a corner, not only
  creased chamfers) was tested on top of v18; it is to be redone on v17 and its left magazine rear run in Fusion before
  it goes into a release.

## 2026-12-09 04:50 v0.5.16-preview released (engine v17: v0.5.14 + cone bands)

- release/FFF-v0.5.16-preview.zip, 325,430,419 bytes, SHA-256 7e39f383292f47b5bf01503433162d473c3fcca5ce41ad2a18a13923ec2a667f,
  extracted at release/FFF-v0.5.16-preview. 145 tests, frozen = source, archive check, 58/58 smoke. Packaged run: all
  55 complete; against v0.5.14 only arm differs; against v0.5.15 the 6 parts the coaxial trim touched are v0.5.14's
  again. Pack files body-identical to files already run in Fusion (left magazine rear = v0.5.14's: 10/10 must-pass;
  arm = arm-v0.5.15-dev: B works; slider = v0.5.14's). Records: release/verification/v0.5.16-preview/.
- The original session's trace of v18's failure (release/fusion-test-pack/v0.5.15-dev/FUSION_PACK.md): three coaxial
  cone-cylinder junctions round the slot (cylinder 419 at x 40.5 with cone 468, 420 at x -105.5 with 470, the r 7 boss
  456 with 490) became one exact arc with straight corner pieces (0.35-0.69 mm), and the cones' edges to the chamfer
  planes beside them loosened (5e-6 -> 1.4e-4 mm); Fusion could not rebuild round the slot end. Their suggestion for a
  redo: make the whole coaxial junction exact with the corner on the arc and the plane edges as tight as before, or keep
  the uniform straight run. Their must-pass script for the left magazine rear: release/fusion-test-pack/scripts/
  must_pass_lmr.py (10 checks; v0.5.14 10/10, v0.5.15 3/10).
- Wider sparing (CREASE_DEG 0) on v17, 19 parts: triangles 17,704 -> 17,400, gap edges 5,287 -> 5,465; trigger's gap
  edges 454 -> 505 (above v0.5.12's 491); changes the left magazine rear. Not taken.
- Fusion on the packaged v0.5.16 files (original session, release/verification/v0.5.16-preview/fusion-test-pack/
  FUSION_PACK.md): left magazine rear must-pass 10/10 with v0.5.14's volume changes, A-F 4/6 as v0.5.14; arm A, B, C,
  E, F, D* (D fails alone); slider 6/6. Linked from VERIFICATION.md and the release notes.
- Tooling note: every engine copy in the session scratchpad had lost its flatface_files.py by 04:55 (cause unknown; the
  project's copy is intact); copies made before re-copying it fail to import converter.py.

## 2026-12-09 05:30 Speed: the pipe surface's accuracy check in one batch (tree 0.5.17-dev, engine copy v19)

- Left magazine's STL-surface build took 61 s against v0.5.12's 32 s; assembly 32.8 s in 19 rounds (v0.5.12 10.2 s in
  15). 14.2 s of it was building its two pipe surfaces once (cached correctly across rounds): the accuracy check
  called `Pipe.distance` 2,915 times on one point each (37,101 Newton calls). It now gathers the sample points and calls
  it once (`_pipe_surface`). The check only decides when the section spacing is fine enough (errors found ~1.35e-8
  against a 2e-8 limit), so the surface chosen cannot change: Left magazine, left magazine rear and left magazine front
  through the full pipeline give byte-identical STEP files to v0.5.16's; pipe build 14.2 -> 0.7 s, Left magazine 90 ->
  75 s, left magazine rear 74 -> 63 s (three runs side by side). The rest of assembly is spread thin (most of it in
  OpenCascade's own checks), no other quick win.
- Scratchpad hazard found: Windows' temp cleanup deleted old-dated files from my engine copies (made with cp -p) under
  AppData\Local\Temp overnight (flatface/__init__.py, volume*.py, flatface_files.py). Copies are now made without -p.

## 2026-12-09 06:00 State at the end of this session

- v19 benchmark (tree 0.5.17-dev = v0.5.16 + the batched pipe check): 55/55 complete, all 27 real parts and 28
  fixtures byte-identical to the packaged v0.5.16 run; 15 corner-solver tests pass. Not released: a speed-only change
  (pipe parts only) does not merit a release of its own; it ships with the next one.
- Releases from this work: v0.5.13 (corner solver, partly loose, pipes, spindle tori, chamfer strips), v0.5.14
  (stretches with flat faces piece by piece; trim beside flats), v0.5.15 (cone bands + coaxial trim; SUPERSEDED: the
  coaxial trim broke Fusion edits on the left magazine rear), v0.5.16 (= v0.5.14 + cone bands; verified in Fusion,
  must-pass 10/10). Use v0.5.16-preview.
- 19 STL-surface parts, v0.5.12 -> v0.5.16: faces 28,754 -> 25,984, edges stating a gap 8,624 -> 5,287, triangles
  20,279 -> 17,704. Fixtures and constructed-route parts unchanged throughout.
- Open, in order of value: (1) crossings between surfaces of different stacks drawn exactly (cylinder-torus 605 per
  side, cylinder-cylinder 398, torus-torus 352 STL edges still on straight edges): generalise the cylinder-cylinder
  machinery (`on_both`, crossing corners in `_fit_stack`, pcurves already generic for surfaces of revolution);
  (2) tangent corners between stacks (arcs touching lines or arcs, e.g. slot ends): any change there must pass the
  original session's must_pass_lmr.py, after v18; (3) arm's touching mouth tori (one point, not sliver edges);
  (4) free-form blend regions (slide block's 1,128 and 854-triangle groups: dense corner blends, no torus fits);
  (5) the parts still worse than v0.5.12 in one count (Magazine_body +27, Magazine_body_200mm_1 +30, Hebel +3
  triangles; slide block +11 gap edges): wider sparing fixes the triangles but costs gap edges (trigger 505 > 491);
  (6) time: STL-surface parts are slower than v0.5.12 (each partly-loose or solved corner re-plans the whole part).
- OpenCascade edit check of v0.5.16's 19 STL-surface parts (original session, release/cad-check/v0.5.16-preview/
  OPENCASCADE_CHECK.md): 112 edits, 111 verdicts as in v0.5.12, none worse, one better (arm's blend delete). Fillet
  volumes now match the computed chain values where six were far off in v0.5.12 (two with the wrong sign). Linked from
  v0.5.16's VERIFICATION.md and release notes. SolidCraft not rerun (costly; the user's call).

## 2026-12-09 10:45 Where the faces are, and timing (after the user asked)

- The user: the face reduction (19 surface parts 28,754 -> 25,984) is not what they wanted; it may need new ideas.
- Census of v0.5.16 (scratchpad face_regions.py: small flat faces grouped into regions by how their normals
  spread): 905 curved faces, ~1,970 larger flat faces, and 23,108 flat faces under 4 mm2 in 505 regions:
  16,150 free-form (curved both ways; trigger 1,649 in one region, slide block 1,165 + 855, each magazine front
  2 x ~880, Left/Right magazine ~765, Hebelhalter 673, Magazine_body blends), 6,159 extruded walls (raised
  lettering: Magazine_body 2,447, Magazine_body_200mm_1 2,285), 799 nearly flat. No analytic surface fits these,
  so the corner solver cannot reach them. One face per region would leave about 3,400 faces.
- Timing, packaged, cold workers with warm helpers, 2 at once (v0.5.12 -> v0.5.16): 27 real parts wall clock
  505 -> 619 s; per-part sum 1,004 -> 1,230 s; STL-surface stage sum 415 -> 631 s (Left magazine 32 -> 72 s,
  left magazine rear 27 -> 59 s, Right magazine 31 -> 65 s; arm 32 -> 19 s); unchanged fixtures 209 -> 231 s
  (the machine). Slowest part Magazine_body_200mm_1 218 s (198 s), a third of the 600 s limit.
