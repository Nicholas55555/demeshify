# Building and testing Demeshify on Windows

## Build the portable ZIP

On a Windows x64 build machine, use CPython 3.12 x64. The builder uses a
project-local venv and installs the versions in
`requirements-windows-x64.lock`. Allow the build environment to reach the
Python package index and the source archives listed in
`scripts/package_windows.py`. The Windows C++ runtime needed for the wheels
must be available on the build machine so PyInstaller can collect it.

From v0.5.9 the build also needs a Rust toolchain (https://rustup.rs, the
stable `x86_64-pc-windows-msvc` toolchain; the minimal profile is enough) and
the Microsoft C++ build tools it links with. The builder runs
`scripts/build_native.py`, which compiles the kernels in `native/` with
`cargo build --release --locked` for the venv's Python and puts them at
`flatface/_native.cp312-win_amd64.pyd`, then `scripts/rust_licenses.py --check`,
which confirms that `docs/third_party_licenses/rust` lists every crate in
`native/Cargo.lock`; after changing `native/Cargo.lock`, run
`python scripts/rust_licenses.py` to write it again. Without the kernels the
engine still runs from source, on its NumPy routes (or set FLATFACE_NATIVE=0 to
choose those), but the portable build refuses to package an app without them.

Run the builder from the project directory.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Build-Portable-Windows.ps1
```

Use `-Python C:\Path\To\python.exe` to select a particular CPython installation
when creating the venv. Use a fresh `.build-venv` when switching interpreters.
The script runs the converter suite, freezes a windowed application with
PyInstaller, checks for critical runtime files, then writes
`release\Demeshify-Windows-x64-v0.6.0.zip`. The build-host Python for
v0.6.0 was 3.12.13 and the Rust toolchain 1.100.1. The version used by a rebuild is recorded in
`DEPENDENCIES.txt`. Runtime libraries in `_internal` and the EXE must stay
together in the extraction folder. The release includes seven STL examples, licenses,
upstream sources for the copyleft components and a SHA-256 file manifest.

## Verify the extracted application

Use this command to smoke-test the frozen EXE on the build machine.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Test-Portable-Windows.ps1
```

This command tests the ZIP in a fresh Windows Sandbox with networking disabled.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\Test-Portable-Sandbox.ps1
```

The second command prints the evidence directory on the host. The guest
extracts the archive and runs the frozen executable with its PATH limited
to system folders. It also records detected package managers, network
adapters and routes. Keep build-host, offline guest and CAD results separate
when reporting verification.

The preview smoke suite exercises the frozen Tk controls in a withdrawn
test window. It supplies fixture paths in place of interactive file dialogs
and runs the real Analyze, Build, and Cancel callbacks: Direct planar and
Rebuild each into a run folder of its own, a batch of three STLs on the
Maximum profile into one folder with a summary (done by two warm workers,
with a warm helper for every part), and a rebuild cancelled while it runs. The verification
report records those checks separately from the manual CAD test.

For a manual GUI walkthrough, start the Sandbox test with `-InteractiveGui`.
The workflow list holds **Direct planar** and **Rebuild (prototype)**.
Open the included hole plate with **Browse STL** and confirm the units
are mm. In **Direct planar**, run **Analyze STL**, then **Build STEP**:
confirm 132 faces and the open through-hole in the new folder under
`Output`. Choose two or more examples at once and build them as a batch:
one folder, a folder per part, and `summary.csv`. Start a rebuild and use
**Cancel** while it runs to test worker termination.

Then choose **Rebuild (prototype)**, confirm the units and run **Analyze
STL**: the log should list 6 planes and 1 cylinder. Run **Build STEP** to a
separate output path and confirm 7 faces, one of them a true cylinder, with
`sections.dxf` and a Fusion script folder in the diagnostics folder.
Open `examples\example_twisted_boss.stl` and run **Build STEP** again: the
log should count 4 cylinders among 75 faces and name the route "on the STL
surface". Open `examples\example_filleted_pocket.stl` and build once more:
the log should count 23 faces, 8 cylinders and 4 tori among them, and no
triangles kept as facets. Open `examples\example_mitred_block.stl` and build
again: the log should count 11 faces, 5 cylinders among them, 6 edges
that are ellipses, and no triangles kept as facets. Open
`examples\example_s_bend_plate.stl` and build again: the log should
count 181 faces, 5 cylinders among them, 153 triangles kept as facets, and
2 thin flat faces that close true surfaces where facets go on beyond them.
Open `examples\example_set_screw_boss.stl` and build again: the log should
count 12 faces, 4 cylinders and 1 torus among them, 4 edges that follow
the curve in which two true cylinders cross, and no triangles kept as facets.
Open `examples\example_channel_with_free_form_end.stl` and build a last
time: the log should count 141 faces, 6 cylinders among them drawn whole,
and the edges where they end on the STL's own straight edges, each with
the gap it states.

In Fusion or SolidCraft, import the generated STEP as a base solid.
Confirm one closed body with an open through-hole and create a sketch on
the broad planar face. Record the CAD app version and result separately.

The build-host CAD check accepts the merged STEP from the bundled plate.
It cuts a second hole, verifies a STEP round trip, and writes a report.

```powershell
& '.\.build-venv\Scripts\python.exe' .\scripts\Verify-Example-Cad.py 'C:\Path\To\merged-plate.step' '.build\plate-cad-proof'
```

Pass `--solidcraft-cli` and the installed executable path to check
SolidCraft import and planar sketch attachment in the same run.

## Geometry and distribution limits

Demeshify builds a single solid from a watertight, consistently
wound mesh. Exact recovery handles supported sealed voids. It welds exact
matching coordinates and can reject meshes that require repair. The
near-planar fitter holds protected boundaries fixed and checks measured
deviation, topology, and collisions before export. It may decline a fit.
Export verifies the STEP by re-importing it with the CAD kernel.
The face-count estimate gives a guide to complexity. Dense tessellations
can still retain many edges even when coplanar triangles merge to a few
faces. In Direct planar, cylinders and fillets stay
faceted. The prototype Rebuild workflow fits planes, cylinders, cones,
spheres and tori within a measured deviation; its limits are listed in
`docs/REBUILD_PROTOTYPE.md`. Original sketches and feature history are
outside this release. The Windows executable is unsigned.
