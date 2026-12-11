# FlatFace Fusion volume-first research

The v0.4 Windows Preview exposes the volume-first workflow as an opt-in desktop mode. The source volume CLI remains available for reproducible experiments and benchmarking. Use the pinned Windows Python environment for the research CLI. It includes VTK and the Open CASCADE bindings.

## Run an experiment

From the project directory, use the existing build venv or create a Windows x64 CPython 3.12 venv and install `requirements-windows-x64.lock`.

```powershell
python -m venv .build-venv
& '.\.build-venv\Scripts\python.exe' -m pip install --only-binary=:all: -r requirements-windows-x64.lock
```

Run the cases below in separate output directories.

```powershell
$python = '.\.build-venv\Scripts\python.exe'
$plate = '.\examples\example_plate_with_hole.stl'

& $python -m flatface.volume $plate --units mm --output-dir '.build\plate-refill' --probe 0 0 0
& $python -m flatface.volume $plate --units mm --output-dir '.build\plate-exact' --surface exact --probe 0 0 0
& $python -m flatface.volume $plate --units mm --output-dir '.build\plate-sdf' --method sdf --pitch-mm 0.5 --probe 0 0 0
```

The CLI requires the original STL units, `mm` or `in`. The margin, grid pitch, and probe coordinates always use millimeters. Each experiment requires a new output directory. Probe points should lie strictly inside the enclosure and clearly inside material or a void. The center of the example plate lies in its through-hole.

| Option | What the run produces |
|---|---|
| Default exact recovery | Faceted source STEP, negative mold STEP, and recovered STEP after checking volume balance, symmetric difference, topology, and STEP re-import. Refill preserves the source facets. |
| `--surface exact` | Exact recovery followed by Open CASCADE coplanar face merging. The candidate must preserve occupied geometry, shell topology, and probe classifications within kernel tolerance. |
| `--surface approximate --angle-deg 0.06 --distance-mm 0.002` | Exact recovery followed by an explicitly bounded near-planar pass. The fitter fixes shared and protected boundaries, skips ineligible fits, and checks deviation and volume against the source. This mode can return no lossy fit or refuse the conversion. |
| `--method occupancy` or `--method sdf` | `volume-fields.npz` and a diagnostic ASCII contour STL when a closed contour exists. The arrays store source, negative, and recovered fields with xyz indexing. In SDF arrays, the negative field reverses the original sign. |
| `--method direct` | The released planar converter with the research comparison metrics applied to its STEP. |

Read `report.json` for the outcome. `accepted_step` identifies the checked STEP when a run passes. Sampled runs finish as `diagnostics_only` or `rejected`. A rejection may retain completed diagnostic artifacts to explain what failed. Keep `request.json` and `worker.log` when sharing a run.

STEP geometry is bounded by the input triangle and final face caps. Sampled modes also enforce a grid point budget and a contour safety budget. The worker watchdog stops a run that exceeds the specified wall time or observed peak working-set threshold. The memory threshold is polled on Windows and Linux. Reports record per-stage timings and the worker's lifetime peak working set. They also record the source and artifact SHA-256 hashes.

## Compare the methods on the same STL

```powershell
& $python .\scripts\Benchmark-Volume-Recovery.py '.build\volume-comparison' --jobs 2
```

The script keeps fixture STLs, per-case requests and reports, accepted STEP files, diagnostic fields, and reasons for rejection. `comparison.csv` collects output faces and edges, volumes, empirical surface distance, file size, elapsed time, and peak working set. Run with `--jobs 1` for serial timing or use `--fixture` and `--mode` to repeat individual cases.

## Interpreting the results

The log's exact mold findings describe a volume identity. The independent CLI checks that identity before it offers simplification. Through-holes and blind recesses are connected to the exterior negative where the source is empty. A sealed cavity can form its own negative solid and must remain empty in the recovered positive.

The sampled contour implementation corrects inverted winding before measuring geometric volume. The discrete cell-count estimate and signed and corrected contour volumes are separate fields. ASCII STL preserves the diagnostic contour coordinates without rounding to binary STL's single precision. A coarse sample can still lose a hole or thin wall. A sampled surface distance is an empirical measurement. It gives no certified global error bound or sub-grid feature guarantee.

Near-planar fitting is limited to supported planar regions and single-shell input. Exact processing can preserve supported sealed cavities. The experimental CLI refuses open, intersecting, or ambiguous input and unsupported separate bodies. Curved regions can remain faceted. The experimental paths do not fit analytic cylinders, spheres, or fillets, and no path recovers original design history.

