# Exact edges for surfaces drawn whole (plan, 2026-12-08)

Why: in Fusion (release/fusion-test-pack/FUSION_RESULTS.md) everything in the test pack edits except the left
magazine rear's half-round channel and the fillet at its end: offsetting the channel ("an existing fillet or chamfer
could not be detected"), deleting it ("failed to fill gap") and deleting the fillet (a body Fusion cannot measure).
OpenCascade and SolidCraft fail the same surfaces. They are surfaces drawn whole (v0.5.6) whose boundary runs along
the mesh's straight edges with the gap stated as the edge's tolerance (`on_edges`, rebuild_patches.py ~3257).

What the gap edges are (left magazine rear; release/cad-check/scripts and scratchpad gap_survey.py):
- 494 edges over 0.002 mm, median 0.0036 mm, short (median 0.24 mm): chains of mesh edges standing in for curves.
- Most lie between two recognised surfaces, not a surface and a facet: cylinder-torus 99, cylinder-cylinder 81,
  torus-torus 69, cone-cylinder 46; against planes 199.
- Around the channel: its rim lines against the flat top are exact already (tolerance 1e-7); its crossings with other
  cylinders are 59 short edges (gap up to 0.006 mm); its smooth run into the end fillet is 41 short edges (0.009 mm).
- Torus fillets meeting a cylinder smoothly (torus_snap_survey.py): some are coaxial with it to 5e-4 mm and 5e-4 deg,
  radii consistent to 6e-5 mm (the channel's end fillet among them): the surfaces meet, only the boundary drawn on mesh
  edges leaves the gap. Others are tori standing in for fillets between surfaces at angles (axes 12-89 deg apart):
  no torus meets those exactly.
- Parts Fusion edited fully (compressed slider) have no gap edge over 0.002 mm.

Why the channel's junctions are on mesh edges (traced, scratchpad trace_give_up.py on left magazine rear.stl):
- The shared vertices of the channel and its end fillet lie exactly on their contact circle (radius to 5e-5 mm, at
  the torus centre plane): the run would be an exact arc. It is drawn on straight edges because the fillets about
  the channel's axis (#11, #12, #85, #87, #88, #95) were eased: first their ends on facets dropped ('blunt'), then
  all of their outline put on straight edges ('loose'), for corner reasons: "a flat face it rests on is not exactly
  on one of its corners", "a corner would have to move further than is allowed", "a gap it would state is too large
  for a short edge beside it". A loose patch draws every run on straight edges, and its neighbours follow on the
  stretches they share.
- 41 patches went loose on this part: 18 straight away, 22 after losing their ends or ellipses. Reasons, in order:
  a corner held somewhere else by another surface (9), a corner that would move too far (8), a flat face not
  exactly on a corner (7), a blend that does not end square (2), others (2).
- Cause: a fillet fitted on its own is not exactly tangent to the cylinder it rounds nor to the flat face it rests
  on, so where the three meet there is no exact corner. Snapping coaxial fillets tangent (R = r + rho or r - rho;
  centre plane rho from the flat face square to the axis) makes those junctions exact circles and the corners exact
  points; loose would then not be needed there.

Correction after reading `_fit_stack` (~1698-1862): tangency is already enforced within a stack of coaxial
surfaces (a torus's centre height from the flat faces square to the axis, its ring from the cylinders it touches,
shared circles put on its tube exactly). The failures are corners shared by two stacks: each stack pins the
corner to its own exact point (`pin`, ~1851), the two differ ("held somewhere else by another surface") or the
point is too far from the mesh vertex ("would have to move further than is allowed", RIM_FIT_MM 0.005 or
FEATURE_SHARE of the size beside it), and the patch goes loose. So stage 1 below is not the cure; the cure is a
corner solver across stacks (a point on every surface that meets there, with the surfaces nudged within the fit
where they do not quite meet), which is a larger piece of work.

Options, in order of effort:
a. Corner solver across stacks (the cure; weeks, in the core of the fit).
b. "Partly loose": a patch that cannot place a corner keeps its exact runs and draws only the runs at that corner
   on straight edges (fewer gap edges, but the corners themselves stay inexact, so Fusion's edits there may still
   fail).
c. Leave a patch faceted where it would state gaps over a small limit (say 0.002 mm): fewer whole surfaces, but
   nothing that breaks an edit.

Stages (first draft, before the correction above):
1. Coaxial smooth junctions as exact circles. Where a torus meets a cylinder (or a plane square to its axis)
   smoothly and they are coaxial within the fit's limits, snap the torus to the cylinder's axis and radius
   (R = r + rho or r - rho; for a plane, centre height = rho) in `_fit_stack`, and draw the run between them as an
   arc (the existing 'arc' kind) instead of a 'mesh' run. Measure: gap edges and their largest gap, deviation from
   the mesh, validity, then the three CAD checks on the test pack (Fusion's C, D, E on the left magazine rear).
2. Crossings between any two recognised surfaces as exact curves: generalise the cylinder-cylinder `crossing_curve`
   (Newton points on both surfaces, spline held within CURVE_GAP_MM) to cylinder-torus, cone-cylinder and the rest,
   so transverse runs between two true surfaces stop being 'mesh' runs.
3. Fillets that no torus fits exactly (between surfaces at angles): leave them to facets when their gaps exceed a
   small limit (say 0.002 mm), or fit a proper blend surface; decide after 1 and 2 show what is left.

Each stage keeps the current output when it cannot do better (no worse than v0.5.12), runs the 55-file benchmark for
byte changes and timing, and the CAD checks (release/cad-check, release/fusion-test-pack/scripts/fusion_edits.py).
