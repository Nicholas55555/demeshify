# Demeshify

**Turn triangle meshes back into CAD solids with real, editable faces.**

The rule it works to: *no triangles unless the shape really is a triangle.* A downloaded STL or 3MF is a cloud of tiny
triangles; Demeshify finds the planes, cylinders, cones, spheres and tori those triangles lie on and rebuilds the part
from them, so a hole is one cylindrical face you can select, offset or delete in Autodesk Fusion or any other CAD
program that opens STEP. Where it cannot prove a true surface, it keeps the mesh's own facets there, and it never
saves a solid it has not measured against the mesh.

Version 0.6.3, Windows x64 ([download](https://github.com/Nicholas55555/demeshify/releases/latest)). Formerly FlatFace
Fusion. MIT licensed.

On 27 real test parts, 220,212 triangles become 25,665 faces, and 15,221 with the slow option *Reduce faces further*:
[results for every part](#results-on-the-test-parts).

## How it works

1. **Read** the mesh (STL, 3MF, OBJ, PLY, AMF, or a STEP or IGES made only of flat faces); weld identical
   coordinates; check that it is closed and consistently wound.
2. **Threads** are found first, replaced by plain cylinders and reported with their nearest ISO metric size.
3. **Surfaces** are recognised from the vertices, which a CAD export puts on the designer's surfaces: flat regions,
   cylinders, cones, spheres and tori, and the fillets and blends between them.
4. **Sections:** a part that is a stack of extrusions is rebuilt from its cross-sections.
5. **Carving:** where the sections and the mesh disagree (a countersink, a cross-hole), a small block of stock is cut
   by the surfaces found there and the mesh decides which pieces are material.
6. **On the mesh surface:** when no constructed body matches, the mesh's own surface is kept and every flat region and
   every recognised curved patch whose outline can be drawn exactly becomes one true face. The rest stays as facets.
7. **Splice:** a constructed body that matches almost everywhere gets the mesh surface spliced into the few places
   that do not.
8. **Referee:** the chosen solid is written as STEP, opened again, and that reopened solid must be valid and lie within
   the deviation (0.1 mm by default) of the mesh everywhere it is sampled. Only then is it saved.

Details, with what each step does and does not do: [docs/REBUILD_PROTOTYPE.md](docs/REBUILD_PROTOTYPE.md).

## Download and run

1. Download `Demeshify-Windows-x64-v0.6.3.zip` from the
   [latest release](https://github.com/Nicholas55555/demeshify/releases/latest).
2. Extract it to a short folder of its own, such as `Downloads\Demeshify-v0.6.3`, and double-click `Demeshify.exe`.
   Keep the `_internal` folder beside it. The app runs offline and needs no Python or other installs. The EXE is not
   signed, so Windows may ask before it first runs.
3. Choose a mesh with **Browse STL…** (several at once if you like), or a folder with **STL Folder…**, choose
   **Rebuild (prototype)** under Conversion workflow, confirm the units, and press **Build STEP**.

Everything the app writes stays in its own folder: one folder per run under `Output`, named by date, time and part,
with `<part>.step`, `<part>.report.json` and a `Details` folder that shows how it was made. Start with
`examples\example_plate_with_hole.stl`: 520 triangles become 7 faces, 6 planes and 1 true cylinder.

From source (Windows; other systems are not built or tested): Python 3.12 with the packages in `requirements.txt`, then
`python flatface_app.py`. The compiled kernels in `native/` need a Rust toolchain (`python scripts/build_native.py`);
without them the same steps run more slowly in NumPy.

## Input files

| Format | Units | Notes |
|---|---|---|
| STL (binary or ASCII) | none: choose them | The original input. |
| 3MF | from the file | Build items, components and their transforms; several objects become several bodies; slicer modifier, negative and support-blocker volumes and support objects are left out; colours ignored. |
| OBJ | none: choose them | Polygons are split into triangles. |
| PLY (ASCII or binary) | none: choose them | Read correctly, but noisy scanner data is not recognised: it comes back as facets. |
| AMF (plain or zipped) | from the file | Constellations placed; Slic3r modifier volumes left out. |
| STEP or IGES of flat faces only | from the file | What mesh converters write. A STEP with curved faces is already a CAD model and is refused. |

Each run's report records the file's format, its units and how precisely it states its coordinates.

## Settings

- **Conversion workflow:** *Rebuild (prototype)* rebuilds true surfaces as above; *Direct planar* only merges the
  flat regions into planar faces and keeps every curve faceted, quickly.
- **Max deviation from STL** (0.1 mm): how far a fitted surface, and the finished solid, may sit from the mesh.
- **Rebuild limits:** 150,000 triangles and 600 seconds a part by default.
- **Performance:** Light, Balanced (default), Maximum or Custom, set from what the computer has. A part comes out the
  same under every profile.
- **Merge smooth facet patches (experimental):** off by default. Merges leftover smooth facet patches into single
  faces: about 10% fewer faces on the test parts, but a few of the merged curved faces may not delete cleanly in
  Fusion.
- **Reduce faces further (experimental, slow):** off by default. After the normal result it tries other ways to rebuild
  the part, and keeps one only if it is nowhere worse against the mesh and has at most 90% of the faces. On the test
  parts, 12 of 27 got a reduced file (25,665 → 15,221 faces in all), in minutes to about 2.5 hours per part. See
  [docs/REDUCE_FACES.md](docs/REDUCE_FACES.md).

Command line, for the same rebuild without the window:

```
Demeshify.exe --rebuild part.3mf --units mm --output-dir NEW_FOLDER [--step-output part.step] [--analyze]
Demeshify.exe --rebuild part.stl --units mm --output-dir NEW_FOLDER --reduce-faces
python -m flatface.rebuild part.stl --units mm --output-dir NEW_FOLDER      (from source)
```

Exit code 0 is complete, 3 partial, 2 refused; `report.json` and `validation.txt` in the output folder say why.

## Results on the test parts

27 real parts, from a flat tray extension to magazine bodies with engraved lettering. "Faces" is the normal result with
the default settings. "Faces, reduced" is the result of *Reduce faces further* where it found a better one; a dash means
that the normal result stays, and the total counts it.

| Part | Triangles in the STL | Faces | Faces, reduced |
|---|---:|---:|---:|
| Magazine body | 21,068 | 5,032 | 3,409 |
| Magazine body 200mm 1 | 18,596 | 4,865 | 3,298 |
| Slide block | 9,788 | 3,012 | 1,787 |
| Trigger | 4,596 | 2,350 | – |
| Right magazine front | 7,360 | 1,993 | 108 |
| Left magazine front | 7,576 | 1,926 | 100 |
| Right magazine | 13,998 | 1,618 | 408 |
| Left magazine | 15,204 | 1,433 | – |
| Hebelhalter | 2,572 | 717 | 39 |
| Right magazine rear | 10,782 | 614 | – |
| Left magazine rear | 11,956 | 385 | 336 |
| Magazine body 200mm 2 | 4,162 | 274 | 229 |
| Hebel | 792 | 220 | 37 |
| Picatinny Rail v1 | 4,464 | 178 | – |
| i6-30x30l | 2,410 | 155 | – |
| Washer | 7,192 | 147 | 10 |
| Picatinny Rail rear | 2,972 | 120 | – |
| Arm | 52,876 | 95 | – |
| Pikatinirail lang | 912 | 88 | 72 |
| Load mechanism | 2,732 | 82 | – |
| Buckle | 4,902 | 75 | – |
| i6-30x30n | 1,246 | 75 | – |
| Picatinny Rail front | 1,838 | 66 | – |
| Pikatinirail | 982 | 60 | – |
| HP OfficeJet 9020 Tray Extension v1 | 262 | 37 | – |
| Compressed slider | 8,020 | 24 | – |
| Magazine lock | 954 | 24 | – |
| **All 27 parts** | **220,212** | **25,665** | **15,221** |

- Every result is a valid solid within 0.1 mm of its mesh, and all of them opened in Autodesk Fusion as solid bodies.
- The normal results took 12 minutes for all 27 parts together on one desktop PC.
- What stays as facets is mostly fillets that run into each other and engraved lettering: the parts at the top of the
  table.

## Limits

- **It is a prototype.** How much of a part becomes true surface varies. Free-form fillets, the blends where fillets
  meet, lettering and sculpted faces stay as facets.
- **Where a true face ends on facets,** its edges carry the small gap between them as their tolerance, and thin faces
  can appear along such ends.
- **The deviation cuts both ways.** A shape within it of a cylinder becomes a cylinder, and detail shallower than it can
  vanish.
- **No history.** Faces are editable, but sketches, constraints and features are not recovered. A pure stack of
  extrusions also gets a DXF of its sections and a Fusion script that redraws them, tried in Fusion on four test parts.
  In releases up to 0.6.2 that script draws parts with rounded inner corners wrong, without an error: use the STEP file
  there.
- **Exact meshes only.** Noisy scans, and meshes that are open or wound inconsistently, are not rebuilt.
- **Large parts are slow:** seconds for simple parts, minutes for complex ones.
- **The mesh is never changed.** Results go to new files only.

## Works with Autodesk Fusion

Open or insert the STEP in Fusion (or SolidCraft, or any CAD program that reads STEP) and edit it as a base solid.

Most edits work, not all. On the test parts, counting only faces the rebuild had made whole, moving a flat face by
0.1 mm worked in 421 of 506 tries, resizing a cylinder by 0.05 mm in 262 of 404, and deleting a small curved face in 106
of 125. Most refusals come where fillets run into each other: Fusion then reports that an existing fillet or chamfer
could not be deleted or created again.

`FusionScripts/FlatFaceMerge` is a separate Fusion script that merges coplanar faces of a body already converted in
Fusion, in a new design. Demeshify is not affiliated with Autodesk; Autodesk Fusion is a trademark of Autodesk, Inc.

## Building, testing and the code

- Tests: `python -m unittest discover -s tests -v`.
- Portable build: `scripts/Build-Portable-Windows.ps1`, described in
  [docs/PORTABLE_WINDOWS_RELEASE.md](docs/PORTABLE_WINDOWS_RELEASE.md).
- The Python package is still called `flatface`. `flatface/rebuild*.py` is the rebuild engine,
  `flatface/mesh_formats.py` reads the input formats, and `flatface/converter.py` is the direct planar route.

## License

Demeshify is under the MIT License: see [LICENSE](LICENSE). The portable build bundles other software under its own
licenses:

- Open CASCADE Technology (LGPL 2.1 with the Open CASCADE exception), through OCP and CadQuery (Apache 2.0);
- NumPy and SciPy (BSD), trimesh (MIT), VTK (BSD), CasADi (LGPL 3), FreeImage (FreeImage Public License), CPython,
  Tcl/Tk and the PyInstaller bootloader;
- Rust crates under MIT or Apache 2.0.

[docs/THIRD_PARTY_NOTICES.txt](docs/THIRD_PARTY_NOTICES.txt) lists them. The ZIP carries every license text and the
sources of the copyleft components.
