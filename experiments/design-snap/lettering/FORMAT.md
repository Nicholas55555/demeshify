# Lettering mask format, and how the feature route uses it

The scripts in this folder make the files from the STL alone, plus v0.5.16's STEP for the face ids. Units are mm.

## Files per part

| file | made by | what |
|---|---|---|
| `<part>-lettering.json` | `detect.py` | the mask: regions, their host plane, footprint, levels, triangles; the v0.5.16 faces inside |
| `<part>-lettering-tool.step` | `tool.py` | the text as exact solids, one per enclosed letter: cut them from the part (engraved) or add them (embossed) |
| `<part>-lettering-tool.json` | `tool.py` | checks of the tool and, with `--trial`, of both ways back on a cut-out of v0.5.16 |
| `<part>-boxes.json` | `box_check.py` | what each splice box holds besides the text and its host face, and the margin per side that keeps it out |
| `<part>-design.json`, `lite/<part>-planes.json`, `lite/<part>-design-lite.json` | `strip_inputs.py` | the design-snap input files without the text's surfaces, in the same format; `lettering_left_out` lists what went |
| `<part>-lettering.png` | `picture.py` | each region seen from outside: floors and islands by level, footprint in red |

These are made from a model, so they stay out of the repository.

## The mask (`<part>-lettering.json`)

- **`stl`:** `path`, `sha256`, `triangles`, `vertices`. Triangle ids are rows of the faces the feature route's STL
  reader gives (`frlib.read_stl`: an exact vertex merge, degenerate triangles dropped).
- **`triangles_all`:** every lettering triangle of the part: walls, floors and islands.
- **`drop_faces`:** the v0.5.16 faces inside the lettering. They are 0-based, in `TopExp.MapShapes` order, as the
  route's `surfaces.classify` numbers them after `STEPControl_Reader` `TransferRoots` and `OneShape`. A face is in
  when every edge lies in a region's box and depth, and it is not on the host plane.
- **`route_surfaces`** (with `--surfaces`): the route's design-surface count, and how many are made only of
  `drop_faces`.
- **`regions`:** one per block of text on one host face at one depth:
  - `host`: the host plane, with its outward `normal` and its `offset`, normal . x = offset; also `area_mm2` and
    `triangles`.
  - `frame`: `u`, `v` and `normal`, right-handed, for 2-D coordinates on the host.
  - `relief`: `engraved` (into the material) or `embossed`. `depth_mm`: the deepest, or highest, level. `levels_mm`:
    every cap level relative to the host, along its outward normal; negative is into the material.
  - `components`: letters, as connected pieces. `components_cut`: those a face cuts through. `cut_by_faces`: those
    faces. A region of cut pieces only has no tool; `why` says why it counts as lettering.
  - `box`: the region's world box, its lettering vertices plus 0.5 mm. This is the splice box. `box_uv`: the same
    on the host.
  - `footprint_loops` (world) and `footprint_loops_uv`: where the text meets the host, one closed polyline per loop,
    first point not repeated. A cut letter's loop runs into the cut face and closes along it
    (`footprint_loops_of_cut_components`). `footprint_area_mm2` is approximate where letters are cut.
  - `caps`: for the enclosed letters, each cap level's outlines: `level_mm`, and `loops` of world points (outer loops
    counter-clockwise, holes clockwise, seen from outside). The tool is the union of each cap's outline extruded from
    its level to the host plane.
  - `cut_components`: the cut letters, each with its `triangles`, `cut_by_face` and its own `box`. The tool leaves
    them out, because a prism square to the host cannot follow a slanted cut face.
  - `triangles`: the region's lettering triangles. Also `wall_triangles`, `cap_triangles`, `max_wall_tilt_deg`,
    `median_solidity` and `largest_component_mm`.
- **`relief_not_lettering`:** other reliefs found on a host, such as pockets. They are not masked.

## How the feature route uses it

1. Its config names the mask (`lettering`), and its `design_file` / `design_lite` point to the stripped copies.
2. `design_surfaces`: `drop` += `drop_faces`.
3. Wherever STL triangles on no design surface are used (`facet_planes`, `facet_cylinders`, `blendfind`, `blendfit`),
   the triangles in `triangles_all` count as covered. Otherwise `facet_planes` would make design planes of the letters
   again.
4. The host plane stays a design surface and runs on across the footprint, so the solid is carved without the text.
5. Before the route's STL check, the text goes back:
   - (a) splice: for each region `box`, solid = (solid - box) + (v0.5.16 common box), with faces on one surface
     merged, as `splice.py` does with the boxes it finds itself;
   - (b) tool: solid = solid - tool (engraved) or + tool (embossed), merged; then (a) on each `cut_components` box.

## What `tool.py` checks

- Each tool is valid, and its volume equals the caps' area times their depth.
- Every STL vertex of its letters lies on it within float32 rounding.
- With `--trial`, v0.5.16 is cut down to each region's box plus 2 mm. That cut-out, with the footprint filled flush
  (a slab 0.05 mm past the depth), stands in for the route's solid. Then:
  - (a) must give v0.5.16's faces back exactly, in face count and volume;
  - (b) must be valid, with every vertex of the enclosed letters on it.
