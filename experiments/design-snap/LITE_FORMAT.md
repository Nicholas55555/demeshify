# Lite design files for the feature-rebuild route (version 2)

Made by `export_extras.py` (all parts: `export_extras_all.py`) from the full design files (`export_design.py`). Two
files per part, shaped to what the feature-rebuild route loads. Everything it gets becomes a cutting surface, so the
files leave out flat strips, blends and small pieces.

## `<NNN-part>-design-lite.json`: curved surfaces

`surfaces` holds two kinds of record.

**Curved surfaces recognition found** (`source: recognition`):
- only reliable ones (a direction snap or a relation backs them), with at least 10 vertices and 5 mm2;
- `changed` is kept;
- fields as in the full file: `snapped`, `recognised`, `direction`, `vertices`, `area_mm2`, `centroid`, `bbox`,
  `largest_vertex_distance_mm`, `spread_mm`, `moved_mm`, and `relations` among the surfaces kept.

**Strip cylinders** (`source: flat strips`): coarse cylinders the STL draws as flat strips, which neither v0.5.16 nor
recognition has (a large-radius pocket wall drawn as a few flat strips, for example).
- Found per candidate axis: the world axes and those of recognised cylinders. The triangles square to it are joined
  across bends under 12 degrees.
- Two neighbouring triangles that bend give a circle; every connected triangle with all three vertices within
  2 um of it joins.
- Triangles of any curved surface in the full file, blends included, are left to that surface. A hexagon's faces
  (60 degrees apart) never join.
- Kept with at least 10 vertices and 5 mm2; `strip_cylinders_left_out_small` counts the rest.
- Fields:
  - `snapped`: axis, point on axis, radius on a 0.005 mm grid when every vertex stays within 2 um; `radius_fitted`.
  - `angle_span_deg`: the arc the vertices cover.
  - `arc_points`: distinct positions in section. Few points (4 or 5) is weak evidence of a circle.
  - `largest_bend_deg`, `triangles`, `vertices`, `area_mm2`, `centroid`, `bbox`, `largest_vertex_distance_mm`.
  - `coaxial_with`: recognised cylinders on the same axis line.
  - `tangent_planes`: flat faces the strips run into at a small bend.
  - `looks_like`: `round` when tangent to flat faces at both ends (a fillet drawn as strips), `tangent on one
    side`, or `wall`.

`left_out` counts what was left out: unreliable and small curved surfaces, flat faces, blend-search surfaces.

## `<NNN-part>-planes.json`: flat faces v0.5.16 left as triangles

The flat faces of the full file of at least 5 mm2 with less than half of their area on a planar face of v0.5.16's
STEP. Their area is sampled at up to 40 triangle centres; a lone triangle face of v0.5.16 does not count.

| field | what |
|---|---|
| `snapped`, `recognised` | `normal`, `level` (normal . x = level) |
| `area_mm2`, `vertices`, `centroid`, `bbox`, `direction` | as in the full file |
| `covered_by_v0516_planar_faces` | the share of its area on a v0.5.16 planar face |
| `facet_of_curved` | it shares an edge (2+ vertices) with another flat face at under 25 degrees: a facet of a faceted curved surface |
| `bent_neighbours` | those flat faces and the angles |
| `strip_cylinder` | the strip cylinder its triangles belong to, if any |
