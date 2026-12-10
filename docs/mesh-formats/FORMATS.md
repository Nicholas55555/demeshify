# Mesh input formats: 3MF, OBJ, PLY, AMF and faceted STEP/IGES

Worker session, 2026-12-09. Everything here is new files; no existing engine file was edited.

| What | Where |
|---|---|
| Reader (imported by nothing yet) | `flatface/mesh_formats.py` |
| Its tests (26, about 1 s) | `tests/test_mesh_formats.py` |
| Proposed hook: loaders, CLI, desktop dialog, benchmark script | `release/mesh-formats/hook.diff` (+ `engine/tests/test_mesh_formats_hook.py`, in the diff) |
| Engine copy with the hook applied (what the comparison ran) | `release/mesh-formats/engine/` |
| Precision study: scripts and data | `release/mesh-formats/scripts/`, `release/mesh-formats/precision/` |
| Derived inputs (controls, scanner-like PLYs) | `release/mesh-formats/inputs/` (made by `scripts/make_inputs.py` from `Hebel.stl`) |
| Engine runs | `release/mesh-formats/runs/` |

## In short

- **The reader** gives the engine the mesh its STL reader gives. It welds identical coordinates over the triangles'
  corners, drops collapsed triangles and works in millimetres. Several objects, build items or bodies become
  several shells of one mesh, which the engine already turns into several solids. Tested: a 3MF holding an STL's
  float32 values gives the STL's mesh array for array. OBJ and PLY controls made from `Hebel.stl` also give its
  mesh exactly.
- **Precision: the 8 3MF files hold no more precision than their STLs; they hold a little less.** They come from
  Fusion 360's 3MF export (lib3mf). For all 449,877 matched coordinates, the printed six decimals equal
  `trunc(float32(f * 1e6))`, where `f` is the STL's float32 value. The scaling to millionths is done in single
  precision and then truncated. Only 58% equal the correctly rounded six-decimal value. Vertices therefore sit
  up to 12 nm off flat design faces, against 8 nm in the STL. The extra digits are formatting noise of up to one
  float32 step.
  - This is one exporter. Other programs write other digits, so the reader measures each file's quantisation.
  - Seven of the 8 are the same export as their STL: the same triangles in the same order, and the same
    topology. Hebel's 3MF is another revision of the part.
- **Tolerances:** yes, the engine's data tolerances should follow the input's precision. They should follow the
  **measured** precision, not the number of digits, and never drop below today's float32-calibrated values. The
  reader reports it as `facts['precision']['resolution_mm']`. Section 3 lists the constants it matters for.
- **Hook:** `hook.diff` changes 8 files and adds one test file. It applies cleanly to the live tree and
  reproduces the engine copy byte for byte. On the hooked copy, the hook tests (4), the format tests (26) and
  `test_converter.py` (15) pass. With the hook, the 8 STLs give v0.5.16's STEP files number for number, and OBJ
  and PLY copies of Hebel's STL give its STEP exactly.
- **Engine comparison (section 4):** all 16 runs (8 STL, 8 3MF) are complete and valid. On the seven parts with
  the same tessellation, the results still differ, because the engine is sensitive to nanometre-level input
  noise:
  - two parts came out the same;
  - four came out better from the 3MF: Magazine_body −18, Magazine_body_200mm_2 −19 and Magazine_body_200mm_1 −3
    faces (with 7 more edges stating a gap), and Magazine_lock's 45-degree flat found where the STL run (and
    v0.5.16) took it for an R 11.1 mm cylinder, 26.7 → 3.4 um;
  - one came out worse: pikatinirail_lang 92 → 176 faces, because the same on-surface solid failed the engine's
    reopened-STEP volume check.

  Scanner-like PLYs (10 um noise) are read correctly, but the engine names no surface: a faceted solid, or a
  partial result when dense.

## 1. The reader

### Entry points (`flatface/mesh_formats.py`)

| Function | Same contract as | Notes |
|---|---|---|
| `load_mesh(path, scale=1.0)` -> `(trimesh.Trimesh, facts)` | `rebuild_recognise.load_mesh` | An `.stl` goes to the engine's own reader unchanged. `scale` (the units option) applies to STL, OBJ and PLY only. |
| `load_converter_mesh(path, units_to_mm, max_triangles)` -> `Trimesh` | `converter._load_mesh` (direct planar route, volume route) | Degenerate triangles are refused, as for STL. |
| `read(path)` -> `Soup(vertices, faces, unit_scale, facts)` | - | Triangles as read, before welding. |
| `format_of(path)`, `SUFFIXES`, `FOLDER_SUFFIXES`, `FILE_DIALOG_TYPES` | - | For the CLI and the window. |

`facts` keeps the STL keys (`triangles_in_file`, `collapsed_triangles`). It adds `format` and `units` (stated by
the file, or the option's), plus `precision`, and where they apply `objects`, `dropped`, `ignored` and
`warnings`. With the hook, these land in `report.json` under `stages.source`. Warnings go to the report's
`warnings`, and the file's format and unit to `source.format` and `source.units_in_file`.

### Per format

| Format | Read | Units | Dropped or ignored |
|---|---|---|---|
| **3MF** | The root model through `_rels/.rels` (falling back to `3D/3dmodel.model`). Build items, nested components with transforms (row vectors, `p' = [p 1] M`; a mirror reverses winding), objects in other model parts (`p:path`, production extension) | `unit` of the root model (micron to meter); a non-root part stating another unit gets a warning | Slicer volumes that are not the part: PrusaSlicer `Metadata/Slic3r_PE_model.config` triangle ranges with `volume_type` other than `ModelPart` (or the older `modifier="1"`); Bambu Studio / OrcaSlicer `Metadata/model_settings.config` `<part subtype>` other than `normal_part` (these name components of the root object); Cura objects whose `cura:infill_mesh`, `cura:cutting_mesh`, `cura:support_mesh` or `cura:anti_overhang_mesh` is true; objects of type `support`, `solidsupport`, `surface`, `other`. Colours, materials, textures and paint attributes are ignored. Each drop is listed with its triangle count. |
| **OBJ** | `v` and `f`/`fo` with `v`, `v/t`, `v//n`, `v/t/n` and negative (relative) indices; polygons are split by ear clipping in their own plane, in file order; `\` line continuation | none: millimetres unless scaled | Normals, texture coordinates, groups, materials (`mtllib` opens no file), points, lines; free-form curves and surfaces |
| **PLY** | ASCII, binary little- and big-endian; the `vertex` (x, y, z of any numeric type) and `face` (`vertex_indices` or `vertex_index` list) elements; all-triangle binary files are read in one NumPy step, mixed polygons record by record | none, as OBJ | Other vertex properties (normals, colours, confidence) and other elements; triangle strips are refused; a point cloud (no faces) is refused with "needs surface reconstruction first" |
| **AMF** | Plain or zipped; objects, volumes, constellations (nested), with offsets `deltax/y/z`, rotations `rx, ry, rz` (degrees, x then y then z), scale and Slic3r mirror | `unit` (millimeter, inch, feet, meter, micrometer) | Slic3r / PrusaSlicer modifier volumes (`slic3r.modifier`, `slic3r.volume_type`); curved-triangle normals and edges (flat triangles are used); materials |
| **STEP, IGES** | OpenCascade reads the file (`xstep.cascade.unit` MM). Every face must be planar with straight edges. A face with one wire is split at its own vertices by ear clipping. A face with holes goes through BRepMesh, with nodes snapped to the exact vertices. Winding follows each face's outward normal | from the file (converted to mm) | Refused if any face is curved ("already a CAD model"). In a chosen folder, STEP and IGES files are not picked up (usually results: FlatFace's own direct planar output is a faceted STEP) |

### Safety (files are untrusted)

- Nothing from a file becomes a file name. Archive entries are found by name in the ZIP directory and read in
  memory. A 3MF relationship or `p:path` that leaves the package (`..`, `http://`, a drive) is refused.
- Caps (`Limits`): file size, one entry's unpacked size (checked before reading, counted while reading), all
  entries of one archive, entry count, triangles and vertices (checked while parsing), nesting depth (components
  and constellations, cycles refused), polygon corners and line length.
- XML goes through expat directly. A DOCTYPE or any entity declaration is refused before anything is expanded.
  Encrypted ZIP entries are refused. A 3MF `requiredextensions` naming an extension the reader does not know is
  refused, as the 3MF specification requires.
- Untrusted strings (object names, comments) are cleaned and capped before they reach the facts.

### Tests (`tests/test_mesh_formats.py`, all files made by the tests)

- **3MF:** an STL's mesh, array for array; the file unit; build and component transforms; a mirror keeps the
  outside out; several objects and one object placed twice become several shells; objects in other model parts;
  PrusaSlicer, Bambu/Orca and Cura modifiers dropped; support objects dropped; colour and paint ignored; the
  digits' precision. Refusals: DOCTYPE, outside or external paths, missing objects, component loops, bad indices,
  unknown required extensions and units, an empty build, broken XML, not a ZIP, entry and triangle caps, an
  encrypted entry. A package without relationships still reads.
- **OBJ:** a concave L-shaped prism (six-corner caps, quads) closed with the right volume; relative indices;
  scale; bad references refused.
- **PLY:** ASCII and both byte orders give one mesh, triangles or quads; mixed polygon sizes; point clouds and
  truncated files refused.
- **AMF:** plain and zipped, with a constellation (a turned and a lifted copy) and a dropped modifier; units.
- **STEP and IGES:** a box with a square through-hole, written by OpenCascade (two faces with holes), comes back
  closed with volume 840 from both formats. A cylinder is refused.
- **Loaders:** an STL passes through the engine's reader; the direct-route loader's cap and degenerate refusal;
  names and the dialog list.

### Speed (one 327,680-triangle sphere, `scripts/reader_speed.py`, single thread)

| File | Size | Load (s) | Peak memory (MB, tracemalloc) |
|---|---|---|---|
| STL (binary, the engine's reader) | 16.4 MB | 1.26 | 198 |
| 3MF (6 decimals) | 4.5 MB | 3.01 | 124 |
| OBJ (6 decimals) | 12.8 MB | 2.73 | 111 |
| PLY binary | 6.2 MB | 1.01 | 111 |
| PLY ASCII | 12.9 MB | 2.88 | 152 |

At the engine's default limit of 150,000 triangles, a text format costs about 1.5 s more than an STL.

## 2. Precision: 3MF against STL on the 8 parts

The 8 3MF files share one writer. They have the same namespace set and colour group, and object names such as
`Magazine_body_200mm (1)`, as Fusion 360 writes through lib3mf. Every coordinate has six decimals, and zero is
printed as `0`.

**Same tessellation?** `scripts/same_tessellation.py` (`precision/same_tessellation.json`) loads both files as the
engine does and compares them.

- **Seven of the 8 are the same export as their STL.**
  - Triangle i of the 3MF is triangle i of the STL, corner for corner, with the same winding.
  - Corners differ by at most 8 nm, which is up to one float32 step, not the 0.5 nm six decimals would suggest.
  - After welding, the vertices map one to one and the face arrays are the same triangles in the same order, so
    the topology is identical.
  - Volumes differ by 0.0004 to 0.01 mm3.
  - The weld sorts vertices lexicographically, so a nanometre can reorder two vertices that share a leading
    coordinate. In 4 parts the engine numbers a few vertices differently: pikatinirail_lang 2, Hebelhalter 3,
    Magazine_body 10, Magazine_body_200mm_1 4. pikatinirail, Magazine_lock and Magazine_body_200mm_2 match in
    numbering too, so for those three only the coordinates differ.
- **Hebel is a separate export: another revision.** 26 of its 396 vertices are moved by up to 0.60 mm. 710 of
  792 triangles match in file order (769 in any order), and the volume differs by 6.35 mm3 (0.08 %).

So for seven parts, any difference in the engine's results is the engine's sensitivity to nanometre-level input
noise (and, in four, to vertex numbering), not a difference in the parts.

| part | triangles | same triangles as the STL | largest coordinate (mm) | 3MF - STL: largest / RMS (nm) | flat-face residual, 3MF: RMS / largest (nm) | same for the STL (nm) | resolution, reader's estimate: 3MF / STL (nm) |
|---|---|---|---|---|---|---|---|
| pikatinirail | 982 | 982/982 | 146.0 | 7.66 / 1.86 | none visible (2 tilted faces, 28 vertices) | none visible | 15.2 / 7.6 |
| pikatinirail_lang | 912 | 912/912 | 165.4 | 7.58 / 1.88 | 1.71 / 11.3 (17 faces, 372 vertices) | 1.17 / 5.1 | 15.2 / 7.6 |
| Magazine_lock | 954 | 954/954 | 103.0 | 3.98 / 1.39 | none visible (119 faces, 736 vertices) | none visible | 7.6 / 3.8 |
| Hebel | 792 | 769/792 (another revision) | 113.6 | 3.95 / 1.12 | 2.62 / 7.1 (5 faces, 104 vertices) | 1.91 / 3.6 | 7.6 / 3.8 |
| Hebelhalter | 2,572 | 2572/2572 | 109.5 | 3.99 / 1.38 | 1.01 / 6.6 (81 faces, 528 vertices) | 0.65 / 4.2 | 7.6 / 3.8 |
| Magazine_body | 21,068 | 21068/21068 | 153.5 | 8.00 / 1.50 | 0.81 / 9.5 (373 faces, 4,109 vertices) | 0.55 / 5.7 | 15.3 / 7.6 |
| Magazine_body_200mm_1 | 18,596 | 18596/18596 | 170.5 | 8.00 / 2.18 | 1.36 / 11.7 (298 faces, 3,180 vertices) | 0.88 / 7.9 | 15.3 / 7.6 |
| Magazine_body_200mm_2 | 4,162 | 4162/4162 | 161.5 | 7.87 / 2.29 | 1.34 / 11.7 (104 faces, 1,510 vertices) | 0.92 / 7.9 | 15.3 / 7.6 |

How each column was measured:

- **3MF - STL:** the printed value minus the STL's float32 value, in exact rational arithmetic
  (`scripts/precision_study.py`, `precision/precision_study.json`).
- **Flat-face residual** (`scripts/plane_noise.py`, `precision/plane_noise.json`):
  - flat regions are neighbouring triangles whose normals agree within 0.01 degrees;
  - only faces tilted to every axis are used, because on an axis-aligned face every vertex repeats one stored
    number;
  - each face's vertices get a plane fitted by SVD, once from each file.

  A CAD tessellation puts these vertices on the face in double precision, so the residual is what storage did
  to them. "None visible" means the tilted faces there contain only coordinates both files store exactly
  (45-degree faces at round values).
- **Resolution** is the reader's own estimate at the largest coordinate. For the STL it is half a float32 step.
  For these 3MFs it is half a float32 step plus the largest printing gap the reader measured.

**The printing rule** (`scripts/printing_rule.py`, `precision/printing_rule.json`): for every matched
coordinate, the printed digits as an integer equal `trunc(float32(f * 1e6))`, 449,877 of 449,877. Only 260,146
(58%) equal `round(f * 1e6)`. Above 64 mm, a float32 product near 10^8 moves in steps of 8, so the last digit is
off by up to 8 nm. Below 16 mm, six decimals are coarser than float32. Either way the text is a lossy function
of the STL's float32 values. It cannot always be inverted: decoding each value back to the float32 that prints
it recovers the STL's value for 39% to 95% of coordinates, depending on the part, and is ambiguous elsewhere.
The reader recognises this writer. For these files its `precision.digits` reads "float32 values, 6 digits after
the point (truncated in float32 arithmetic)", with `printed_from_float32: true`.

So for these parts the STL is the better input, by a little.

**This is one exporter: Fusion 360 through lib3mf, as these 8 downloads show.** Other programs write 3MF
differently, with more or fewer digits, and for 3MF, OBJ, PLY and AMF alike. So the reader measures each file's
quantisation (`facts['precision']`) and assumes nothing. It reports how the digits are written (`digits`),
whether they are float32 values printed again and by which rule (`printed_from_float32`, `float32_source`), and
the resulting `resolution_mm`. Other writers differ:

- Slicers keep float32 meshes as well. How PrusaSlicer, Bambu Studio, OrcaSlicer, Onshape and others print them
  was not checked here, because no such file was available. The reader tests for float32 printed in full or in
  its shortest form, and for a float32 printed with fixed decimals.
- A writer printing doubles (15 or more significant digits) is finer than any STL. The reader reports it as
  "printed at double precision".
- A writer printing `%g` (six significant digits) is coarser: at 150 mm its step is 1 um. The reader reports
  "about 6 significant digits" with a resolution of 0.5 um. Tested.

## 3. Should the engine's tolerances follow the input's precision?

**Yes.** Follow the measured precision (`facts['precision']['resolution_mm']`), not the digit count, with
today's float32-calibrated values as the floor. Three reasons:

1. **Digits mislead.** These 3MFs print six decimals, which suggests 0.5 nm, yet their vertices sit up to
   12 nm off flat faces. That is 1.5 times the STL's spread. The reader's estimate (7.6 to 15.3 nm) follows the
   measurement; the digit count (0.5 nm) does not.
2. **Most of the engine's data tolerances have room to spare.** These include `PLANE_DISTANCE_MM` 2 um,
   `REACH_MM` 3 um, `RIM_FIT_MM` 5 um, `SEAM_FIT_MM` 3 um, `STRAY_FIT_MM` 2 um, `PIPE_FIT_MM` 2 um,
   `MOVE_LIMIT_MM` 2 um and `SNAP_DISTANCE_MM` 1 um. All are more than 100 times the float32 and 3MF figures
   above, and need no change until an input's resolution reaches about 0.1 um, as `%g`-printed OBJ or PLY
   files can.
3. **A few sit within about ten times float32 noise, and those should scale:**
   - `EXACT_MM` 3e-8 (a vertex this close to a plane is on it): 4 to 8 times the STL's largest flat-face
     residuals above (3.6 to 7.9 nm), and 2.6 to 4.5 times these 3MFs' (6.6 to 11.7 nm);
   - `COPLANAR_MM` 1e-5 (parallel regions sharing a plane);
   - `BAND_RING_MM` 1e-4;
   - the design-snap pass's thresholds, which assume float32 at about 4 nm and test round values to 2 to 10 nm
     (`release/face-reduction/experiments/design-snap/`).

   For these, use `max(constant, k * resolution_mm)` with k about 4. Every float32 STL of today's sizes then keeps
   exactly the current values, while a coarse file stops failing those tests one vertex at a time.

The kernel and construction tolerances (`KERNEL_MM`, `CURVE_GAP_MM`, `CORNER_ON_MM`, `EXACT_PIPE_MM`) concern
OpenCascade's geometry, not the input's noise, and should stay as they are. A finer input, such as a STEP or 3MF
in double precision, should not tighten anything: the floor keeps tested behaviour.

Wiring: `_recognise` would pass `stages.source.precision.resolution_mm` on in the recognition result (a float).
The constants above would become functions of it. That is a change to existing engine files, so it is proposed
here and not made.

## 4. Engine comparison: 3MF against STL

**How it ran.** The run started on 2026-12-09 at 21:48, after the feature-rebuild batch had finished, and took
22 minutes. It used the engine copy `release/mesh-formats/engine/` (v0.5.17-dev plus the hook), one part at a
time (`--jobs 1 --threads 4`, two workers per part), on a quiet machine. Run folders are in `runs/stl/`,
`runs/3mf/` and `runs/derived/`, and the log is `runs/run.log`. `scripts/compare_runs.py` wrote
`runs/comparison.json`.

**Controls: the hook changes nothing for STL.**

- The 8 STL runs reproduce v0.5.16's recorded STEP files (`release/verification/v0.5.16-preview/
  desktop-cold-real-parts/`): the same entities in the same order, every number identical.
- The OBJ and PLY controls hold the exact float32 values and triangles of `Hebel.stl`. Their STEP files are
  identical to the STL run's, entity for entity and number for number.

**3MF against STL.** All 16 results are complete, and every one is valid when its STEP is read back
(`BRepCheck_Analyzer`). Results do differ, though, on parts whose inputs differ only by nanometres.

| part | input difference (section 2) | STL: faces, route, largest distance | 3MF: faces, route, largest distance | what changed |
|---|---|---|---|---|
| pikatinirail | ≤ 7.7 nm, same numbering | 60 (55 plane, 5 cylinder), on the STL surface, 0.0091 mm | the same, 0.0091 mm | Nothing but last digits. |
| pikatinirail_lang | ≤ 7.6 nm, 2 vertices renumbered | 92 (87 plane, 5 cylinder), on the STL surface, 0.0123 mm | **176** (171 plane, 5 cylinder), constructed body with STL surface spliced in, 0.0123 mm | The on-surface solid was built as in the STL run (its stage counts are the same: 46 flat faces, 5 cylinders, 42 triangles kept). It failed the final check: "the volume changed when the STEP was reopened". The engine fell back to the spliced body. |
| Magazine_lock | ≤ 4.0 nm, same numbering | 24 (12 plane, 12 cylinder), sections, **0.0267 mm** | 24 (13 plane, 11 cylinder), sections, **0.0034 mm** | In the STL run, a 45-degree flat between two R1 fillets (14.3 mm2, at x 88.85, z 2.55) was taken for an R 11.10 mm cylinder, and the fillets were cut short: 0.53 mm3 of extra material. From the 3MF the flat and both full fillets were found. v0.5.16 ships the STL's version. |
| Hebel | another revision (volume −6.35 mm3) | 220 (208 plane, 11 cylinder, 1 cone), 0.0252 mm | the same counts, 0.0252 mm | Alike; inputs differ. |
| Hebelhalter | ≤ 4.0 nm, 3 renumbered | 717 (697 plane, 20 cylinder), on the STL surface, 0.0089 mm | the same, 0.0089 mm | Same result. The sections body, unused either way, failed only in the 3MF run ("invalid or incomplete solid"). |
| Magazine_body | ≤ 8.0 nm, 10 renumbered | 5,090, on the STL surface, 0.0464 mm | **5,072**, 0.0455 mm | 3 more planes recognised. 18 fewer faces, 9 fewer edges stating a gap. The direct planar baseline went 9,767 → 10,037. |
| Magazine_body_200mm_1 | ≤ 8.0 nm, 4 renumbered | 5,101, on the STL surface, 0.0281 mm | 5,098, 0.0281 mm | 3 fewer faces, 7 more gap edges. Direct planar 10,891 → 10,923. |
| Magazine_body_200mm_2 | ≤ 7.9 nm, same numbering | 292, on the STL surface, 0.0219 mm | **273**, 0.0219 mm | Triangle faces 74 → 55, gap edges 12 → 3. Direct planar 1,675 → 1,723. |

Volumes change by the same few hundredths of a percent either way (`runs/comparison.json`). Time on the clock:
491.5 s for the 8 STLs and 460.5 s for the 8 3MFs. Reading the 3MFs costs under a second in all; the rest is
route differences and run-to-run variation.

**Flag: the engine's result depends on nanometre-level input noise.** Of the seven parts with the same
tessellation, two came out the same and four better from the 3MF:

- Magazine_lock's misrecognised flat;
- Magazine_body −18 faces;
- Magazine_body_200mm_2 −19;
- Magazine_body_200mm_1 −3 faces, though with 7 more gap edges.

One came out much worse: pikatinirail_lang, 92 → 176. Neither input is better in general. Moves of at most 8 nm
move the engine across its own thresholds in three ways:

1. **Sliver triangles cross the flat-grouping angle.** `scripts/normal_turns.py` (`precision/normal_turns.json`)
   finds triangles in the three Magazine bodies with one edge of 36 to 50 um whose normals turn by up to
   0.07 to 0.11 degrees between the two files. That is more than `PLANE_ANGLE_DEG` = 0.06, the threshold that
   recognition and the direct planar route group by. 23, 49 and 15 triangles turn by more than 0.01 degrees. On
   the small parts no triangle turns more than 0.004 degrees.
2. **Accept/reject decisions in recognition flip:** Magazine_lock's chamfer.
3. **Kernel checks flip:** the reopened-STEP volume check (pikatinirail_lang), the sections body's validity
   (Hebelhalter) and local carving's fuse (Magazine_body_200mm_2).

Follow-ups for whoever owns the engine. These are not changes to make from here.

- **A stability test:** jitter an STL's vertices by ±1 float32 step and rerun. Count how often faces, routes or
  checks change.
- **Judge flatness by the vertices' distance, not the normal angle, for slivers:** the angle of a triangle with
  a 40 um edge is noise at this scale.
- **pikatinirail_lang:** why the on-surface solid's volume changes on reopening when its input moves by
  nanometres.
- **Magazine_lock in v0.5.16:** an R 11.1 mm cylinder over a 45-degree flat, accepted although the flat fits to
  3 um.

**Scanner-like PLY: what the engine makes of noisy data.** No real scan was available. The two inputs are
`Hebel.stl`'s own triangles with each vertex moved along its normal by Gaussian noise of 10 um (sigma), as from a
good structured-light scanner, saved as binary float32 PLY.

| input | triangles | outcome | faces | recognised | time |
|---|---|---|---|---|---|
| `Hebel-scan-10um.ply` | 792 | complete, on the STL surface, 0.0005 mm | 776 (15 flat faces + 761 triangles) | no cylinder; the 15 flats are where the noise happened to leave a few triangles within 2 um of one plane | 18 s |
| `Hebel-scan-dense-10um.ply` (every triangle split in 16) | 12,672 | **partial**: "the reopened solid has self-intersections or edges too short for the kernel"; the sections body failed too | 12,672 (all triangles) | nothing (74 % of the area unnamed) | 287 s |
| `Hebel.stl`, for reference | 792 | complete, on the STL surface, 0.0252 mm | 220 (208 plane, 11 cylinder, 1 cone) | | 10 s |

With 10 um of noise, three orders of magnitude above what recognition tests vertices against (a 2 um plane
distance; tolerances calibrated on 4 nm data), nothing is recognised. The output is the mesh itself as a solid,
or nothing usable. PLY is read correctly; scanner data needs a different front end.

- **A noise-aware fit:** surfaces fitted with a tolerance of about 3 sigma, vertices projected onto them, then
  the engine.
- **At least an early warning:** estimate the measurement noise from the mesh (for example, residuals of local
  plane fits) and say "this mesh is noisy at about 10 um; FlatFace needs exact CAD facets" before spending
  minutes.

The reader's `precision.resolution_mm` describes how the file stores numbers (here float32, 4 nm), not how
accurately the object was measured. For scans, the second is the one that matters.

## 5. The proposed hook (`hook.diff`)

Apply from the project root once the benchmarks are done:
`patch -p1 --binary < release/mesh-formats/hook.diff`. Line endings are kept: CRLF files stay CRLF. Checked:
the diff applies cleanly to copies of the live files and reproduces `release/mesh-formats/engine/` byte for byte.

| File | Change |
|---|---|
| `flatface/rebuild_recognise.py` | `load_mesh` sends anything but `.stl` to `mesh_formats.load_mesh` (lazy import). |
| `flatface/converter.py` | `_load_mesh` sends anything but `.stl` to `mesh_formats.load_converter_mesh`: the direct planar route, the rebuild's direct baseline and the volume route. |
| `flatface/rebuild.py` | The source checks in `execute_rebuild` and `main` accept every format `format_of` knows. Help texts for the source and `--units`. After loading, the report gets `source.format`, `source.units_in_file` and the reader's warnings. |
| `flatface/volume.py` | The same two source checks. |
| `flatface_files.py` | `MESH_SUFFIXES`, `FOLDER_SUFFIXES` and `MESH_FILE_TYPES`, so the window can offer them without importing the engine (importing `flatface` loads OpenCascade). A hook test checks they equal the reader's lists. The same-path message says "source file". |
| `flatface_desktop.py` | The file dialog's filter (all mesh files, then each format). The folder scan takes STL, 3MF, OBJ, PLY and AMF, each part once: where one name has several formats, the first of STL, 3MF, OBJ, PLY, AMF. Input checks and messages updated. Button labels are unchanged, because the desktop smoke test finds `Browse STL…` by name. |
| `flatface_app.py` | CLI help for the input and `--units`. |
| `scripts/Benchmark-Rebuild.py` | `--formats` (default `stl`), so the 55-file benchmark over the usual folders keeps its 55 files although the alligator folder also holds 3MF copies. Named files of any format run. |
| `tests/test_mesh_formats_hook.py` (new) | Lists agree; both loaders hand a 3MF on (units option ignored); `execute_rebuild` analyses a 3MF and records its format and unit; a folder gives each part once. |

Not in the hook, left for the rename (Demeshify):

- the engine's own wording ("The STL has...", the route name "on the STL surface", which tools match on);
- the window's labels;
- naming STEP products after 3MF object names (today they are named after the file, `<part>`, `<part> 1`).

## 6. Limits and open points

- **No real slicer project file was available.** The PrusaSlicer, Bambu/Orca and Cura handling follows those
  formats as their writers produce them, and is tested on files made to match. A real project from each slicer
  should be read once before this is trusted. Unknown volume types are kept and named in a warning.
- **3MF:** a non-root model part's own `unit` is not settled by the specification. The root's is used, with a
  warning. Beam lattices and slice-only objects are refused, as is any unknown required extension.
- **AMF:** rotations are applied x, then y, then z, about fixed axes, as Slic3r writes them.
- **STEP/IGES:** a planar face stored as a B-spline surface is refused as curved. IGES was tested in BRep mode
  only.
- **PLY:** triangle strips are not read.
- **Noisy scans:** section 4 has what the engine makes of them.
