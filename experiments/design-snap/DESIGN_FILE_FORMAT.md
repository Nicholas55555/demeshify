# Design files (`<NNN-part>-design.json`)

The design-snap pass writes one file per part for the feature-rebuild route (`export_design.py`, all parts with
`export_all.py`). It reads the engine's first-tier inputs: recognition, the blend search (`name_blends`), strays
gathered, and the flat groups after `_regularise`. It then runs the **full** snap: tangencies included
(`FLATFACE_DESIGN_TANGENT_FIT=0`), with no hold for tangent junctions.

## Top level

| key | what |
|---|---|
| `format` | `design-snap part file, version 1` |
| `part` | the run folder's name, e.g. `015-part_name` |
| `stl_vertices`, `stl_triangles` | counts of the mesh as `rebuild_recognise.load_mesh` gives it |
| `units` | mm; unit direction vectors; triangle indices into that mesh |
| `pass` | how the pass ran: tangencies snapped, `limit_mm` (no vertex further than this from its surface after a snap), `relation_tolerance_mm` |
| `summary` | relations kept / tried by kind, the largest vertex move each kind caused, timings |
| `surfaces` | one record per surface (below) |
| `refused` | relations tried and refused: `relation`, `what`, `surfaces`, `why`, `moved_mm` |

## A surface

| key | what |
|---|---|
| `name` | `P<group>` for a flat face (one per exact plane), `cyl<n>` / `con<n>` / `tor<n>` / `sph<n>` for curved ones (n = candidate number) |
| `kind` | plane, cylinder, cone, torus, sphere |
| `snapped`, `recognised` | the values after and before the pass, in the same shape per kind (below) |
| `changed` | whether the pass changed it (direction or a kept relation) |
| `direction` | how its direction was made exact (world axis x/y/z, a round angle in a world plane, parallel to another surface), or null |
| `relations` | kept relations it takes part in: `relation` (coaxial, tangent, equal radii, round value, same surface), `what`, `with` (partner names) |
| `vertices`, `area_mm2`, `centroid`, `bbox` | its patch: STL vertices, triangle area, where |
| `largest_vertex_distance_mm`, `spread_mm` | how far its own vertices lie from it, recognised and snapped (spread = 1.4826 x median distance) |
| `moved_mm` | the largest change in a vertex's distance to it caused by the pass |
| `triangles` (curved) | every STL triangle of the surface object's patches |
| `source` (curved) | `recognition` or `blend search` |
| `flat_groups` (planes) | the converter's flat group indices on this plane |

Values by kind:

| kind | keys |
|---|---|
| plane | `normal`, `level` (normal . x = level) |
| cylinder | `axis`, `point_on_axis` (closest to the origin), `radius` |
| cone | `axis_towards_wide_end`, `apex`, `half_angle_deg` |
| torus | `axis`, `centre`, `major`, `minor` |
| sphere | `centre`, `radius` |

Flat groups under 0.5 mm2 with no relation are left out: they are facets.

## Matching to your surfaces

Match by kind, axis line and radius. Within 3 um you are looking at the same surface. Several patches of one surface
object (a channel the groove cuts in two) are one record, with all their triangles.

Recognition sometimes fits a piece of another kind as a curved surface on an odd axis. Example: pieces of a torus
fitted as cylinders 5 degrees off x. Such pieces have `direction` null and no relations.
