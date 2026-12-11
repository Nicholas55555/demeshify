"""Sampled negative and refill diagnostics for the experimental volume-first CLI."""

from dataclasses import dataclass
import math
from time import perf_counter

import numpy as np
from scipy import ndimage
import trimesh
from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy
from vtkmodules.vtkCommonCore import vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkImageData, vtkPolyData
from vtkmodules.vtkFiltersCore import vtkFlyingEdges3D, vtkImplicitPolyDataDistance
from vtkmodules.vtkImagingHybrid import vtkSampleFunction
from vtkmodules.vtkImagingStencil import vtkImageStencilToImage, vtkPolyDataToImageStencil

from flatface_files import filesystem_path

from .converter import ConversionError


DEFAULT_GRID_POINTS = 2_000_000
MAX_GRID_POINTS = 8_000_000
MAX_CONTOUR_TRIANGLES = 1_000_000
SURFACE_SAMPLES = 1024


@dataclass(frozen=True)
class SampledResult:
    report: dict
    source_occupied: np.ndarray
    negative_occupied: np.ndarray
    recovered_occupied: np.ndarray
    source_sdf_mm: np.ndarray | None
    contour: trimesh.Trimesh | None

    def save_fields(self, path):
        """Save specimen diagnostics without overwriting a prior artifact."""
        grid = self.report["grid"]
        fields = {
            "origin_mm": grid["sample_origin_mm"],
            "pitch_mm": grid["pitch_mm"],
            "cuboid_bounds_mm": grid["cuboid_bounds_mm"],
            "source_occupied": self.source_occupied,
            "negative_occupied": self.negative_occupied,
            "recovered_occupied": self.recovered_occupied,
        }
        if self.source_sdf_mm is not None:
            fields.update(source_sdf_mm=self.source_sdf_mm,
                          negative_sdf_mm=-self.source_sdf_mm,
                          recovered_sdf_mm=self.source_sdf_mm)
        _write_new(path, lambda stream: np.savez_compressed(stream, **fields))

    def save_contour(self, path):
        """Save the diagnostic contour mesh as STL, never as accepted CAD."""
        if self.contour is None:
            raise ConversionError("No valid closed contour is available as a diagnostic STL.")
        _write_new(path, lambda stream: _write_contour_ascii(stream, self.contour))


def _write_contour_ascii(stream, contour):
    # Binary STL narrows world coordinates to float32, which can collapse
    # sampled triangles for offsets larger than the grid precision.
    triplet = "%.17g %.17g %.17g"
    template = (f"facet normal {triplet}\nouter loop\nvertex {triplet}\n"
                f"vertex {triplet}\nvertex {triplet}\nendloop\nendfacet")
    stream.write(b"solid sampled-contour\n")
    normals = contour.face_normals
    for start in range(0, len(contour.faces), 4096):
        batch = slice(start, start + 4096)
        points = contour.vertices[contour.faces[batch]].reshape(-1, 9)
        np.savetxt(stream, np.column_stack((normals[batch], points)), fmt=template, encoding="ascii")
    stream.write(b"endsolid sampled-contour\n")


def _write_new(path, write):
    path = filesystem_path(path)
    with path.open("xb") as stream:
        try:
            write(stream)
        except BaseException:
            stream.close()
            path.unlink(missing_ok=True)
            raise


def _split_shells(mesh):
    groups = trimesh.graph.connected_components(mesh.face_adjacency, nodes=np.arange(len(mesh.faces)))
    return trimesh.util.submesh(mesh, groups, repair=False)


def _shell_metrics(mesh):
    shells = _split_shells(mesh)
    outer = []
    cavities = []
    for shell in shells:
        volume = float(shell.volume)
        genus, remainder = divmod(2 - int(shell.euler_number), 2)
        if (not shell.is_watertight or not shell.is_winding_consistent or not math.isfinite(volume)
                or volume == 0 or remainder or genus < 0):
            raise ConversionError("Mesh has an ambiguous shell orientation or topology.")
        (cavities if volume < 0 else outer).append(genus)
    return {
        "shells": len(shells),
        "solids": len(outer),
        "sealed_cavities": len(cavities),
        "outer_shell_genera": sorted(outer),
        "cavity_shell_genera": sorted(cavities),
    }


def _prepare_source(source):
    original = getattr(source, "mesh", source)
    shape = getattr(source, "shape", None)
    if not isinstance(original, trimesh.Trimesh) or original.is_empty:
        raise ConversionError("Sampling requires an STL triangle surface.")
    if not np.isfinite(original.vertices).all() or not np.isfinite(original.area_faces).all():
        raise ConversionError("Sampling requires finite STL coordinates and triangle areas.")
    if (np.any(original.area_faces <= 0) or not original.is_watertight
            or not original.is_winding_consistent):
        raise ConversionError("Sampling requires a closed manifold STL with consistent winding.")
    bounds = np.asarray(original.bounds)
    center = bounds[0] + (bounds[1] - bounds[0]) / 2
    mesh = trimesh.Trimesh(vertices=original.vertices - center, faces=original.faces, process=False)
    if not math.isfinite(mesh.volume) or mesh.volume == 0:
        raise ConversionError("Source has no measurable enclosed volume.")
    wound_inward = bool(mesh.volume < 0)
    if wound_inward:
        mesh.invert()
    topology = _shell_metrics(mesh)
    if topology["solids"] != 1 or (topology["shells"] != 1 and shape is None):
        raise ConversionError("Sampling requires one solid. Validate nested cavity shells with the exact loader.")
    return mesh, shape, center, bounds, topology, wound_inward


def _grid(bounds, center, pitch, margin, max_points):
    if not math.isfinite(pitch) or pitch <= 0:
        raise ConversionError("Grid pitch must be a positive finite distance in millimeters.")
    if not math.isfinite(margin) or margin <= 0:
        raise ConversionError("Enclosure margin must be a positive finite distance in millimeters.")
    if not isinstance(max_points, int) or not 1 <= max_points <= MAX_GRID_POINTS:
        raise ConversionError(f"Grid point budget must be between 1 and {MAX_GRID_POINTS:,}.")
    padding = max(margin, 2 * pitch)
    with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
        steps = (bounds[1] - bounds[0]) / pitch + 2 * (padding / pitch)
    if not np.isfinite(steps).all() or np.any(steps > max_points):
        raise ConversionError(f"Sampled field exceeds the {max_points:,}-point budget. Increase grid pitch.")
    dimensions = tuple(math.ceil(float(step)) for step in steps)
    point_count = math.prod(dimensions)
    if point_count > max_points:
        raise ConversionError(f"Grid would have {point_count:,} points, above {max_points:,}. Increase grid pitch.")

    # VTK samples at points that represent the centers of equal-volume cells.
    # The enclosing cuboid extends half a cell beyond the outside sample planes.
    half_span = pitch * np.asarray(dimensions, dtype=float) / 2
    origin = -half_span + pitch / 2
    cell_bounds = np.stack([center - half_span, center + half_span])
    clearance = np.minimum(bounds[0] - cell_bounds[0], cell_bounds[1] - bounds[1])
    volume = point_count * (pitch * pitch * pitch)
    if (not np.isfinite(cell_bounds).all() or not math.isfinite(volume) or volume <= 0
            or np.any(clearance <= 0) or np.any(center + origin + pitch == center + origin)):
        raise ConversionError("Grid spacing or cuboid clearance falls outside representable coordinate precision.")
    return origin, dimensions, {
        "shape_xyz": list(dimensions),
        "points": point_count,
        "axis_order": "xyz",
        "pitch_mm": pitch,
        "requested_margin_mm": margin,
        "effective_min_margin_mm": padding,
        "sample_origin_mm": (origin + center).tolist(),
        "cuboid_bounds_mm": cell_bounds.tolist(),
        "minimum_axis_clearance_mm": clearance.tolist(),
        "cuboid_volume_mm3": volume,
        "digital_connectivity": 6,
        "sample_location": "cell centers",
    }


def _vtk_mesh(mesh):
    points = vtkPoints()
    points.SetData(numpy_to_vtk(np.ascontiguousarray(mesh.vertices), deep=True))
    faces = vtkCellArray()
    faces.SetData(numpy_to_vtkIdTypeArray(np.arange(0, 3 * len(mesh.faces) + 1, 3, dtype=np.int64), deep=True),
                  numpy_to_vtkIdTypeArray(np.ascontiguousarray(mesh.faces, dtype=np.int64).ravel(), deep=True))
    polydata = vtkPolyData()
    polydata.SetPoints(points)
    polydata.SetPolys(faces)
    return polydata


def _distance(polydata):
    distance = vtkImplicitPolyDataDistance()
    distance.SetInput(polydata)
    return distance


def _occupancy(polydata, origin, pitch, dimensions):
    stencil = vtkPolyDataToImageStencil()
    stencil.SetInputData(polydata)
    stencil.SetOutputOrigin(*origin)
    stencil.SetOutputSpacing(pitch, pitch, pitch)
    stencil.SetOutputWholeExtent(*(index for n in dimensions for index in (0, n - 1)))
    image = vtkImageStencilToImage()
    image.SetInputConnection(stencil.GetOutputPort())
    image.SetOutputScalarTypeToUnsignedChar()
    image.SetInsideValue(1)
    image.SetOutsideValue(0)
    image.Update()
    values = vtk_to_numpy(image.GetOutput().GetPointData().GetScalars())
    return values.reshape(dimensions, order="F").astype(bool)


def _signed_distance(distance, origin, pitch, dimensions):
    sample = vtkSampleFunction()
    sample.SetImplicitFunction(distance)
    sample.SetSampleDimensions(*dimensions)
    bounds = [(start, start + pitch * (count - 1)) for start, count in zip(origin, dimensions)]
    sample.SetModelBounds(*(coordinate for axis in bounds for coordinate in axis))
    sample.SetOutputScalarTypeToDouble()
    sample.ComputeNormalsOff()
    sample.Update()
    values = vtk_to_numpy(sample.GetOutput().GetPointData().GetScalars())
    field = values.reshape(dimensions, order="F").copy()
    if not np.isfinite(field).all():
        raise ConversionError("The signed-distance sampler returned non-finite values.")
    return field


def _surface_cell_count(mask):
    corners = [mask[x:x + mask.shape[0] - 1, y:y + mask.shape[1] - 1, z:z + mask.shape[2] - 1]
               for x in (0, 1) for y in (0, 1) for z in (0, 1)]
    any_occupied = corners[0].copy()
    all_occupied = corners[0].copy()
    for corner in corners[1:]:
        any_occupied |= corner
        all_occupied &= corner
    return int(np.count_nonzero(any_occupied & ~all_occupied))


def _extract_contour(values, iso, origin, pitch):
    image = vtkImageData()
    image.SetDimensions(*values.shape)
    image.SetOrigin(*origin)
    image.SetSpacing(pitch, pitch, pitch)
    image.GetPointData().SetScalars(numpy_to_vtk(values.ravel(order="F"), deep=True))
    filter_ = vtkFlyingEdges3D()
    filter_.SetInputData(image)
    filter_.SetValue(0, iso)
    filter_.ComputeNormalsOff()
    filter_.ComputeGradientsOff()
    filter_.ComputeScalarsOff()
    filter_.Update()
    result = filter_.GetOutput()
    if not result.GetNumberOfPolys():
        raise ConversionError("No contour resolved at the selected pitch.")
    points = vtk_to_numpy(result.GetPoints().GetData())
    cells = vtk_to_numpy(result.GetPolys().GetConnectivityArray()).reshape(-1, 3)
    # Isovalues on grid centers can give duplicate points and zero-area
    # triangles. Weld identical coordinates without rounding or healing.
    vertices, inverse = np.unique(points, axis=0, return_inverse=True)
    mesh = trimesh.Trimesh(vertices=vertices, faces=inverse.ravel()[cells], process=False)
    mesh.update_faces(mesh.area_faces > 0)
    mesh.remove_unreferenced_vertices()
    if mesh.is_empty or not mesh.is_watertight or not mesh.is_winding_consistent:
        raise ConversionError("Extracted contour is not a closed manifold with consistent winding.")
    signed = float(mesh.volume)
    if not math.isfinite(signed) or signed == 0:
        raise ConversionError("Extracted contour has no measurable enclosed volume.")
    if signed < 0:
        # Reverse all faces together so nested cavity shells stay inward.
        mesh.invert()
    return mesh, signed


def _distance_metrics(source, contour, source_distance, contour_distance):
    def sample(mesh, distance):
        points, _ = trimesh.sample.sample_surface(mesh, SURFACE_SAMPLES, seed=0)
        values = np.fromiter((abs(distance.EvaluateFunction(point)) for point in points), dtype=float)
        return {"count": int(values.size), "max_mm": float(values.max()),
                "p95_mm": float(np.quantile(values, 0.95)), "p99_mm": float(np.quantile(values, 0.99))}

    return {"source_to_contour": sample(source, contour_distance),
            "contour_to_source": sample(contour, source_distance)}


def _probes(test_points, source_shape, source_distance, contour_distance, center, origin,
            pitch, recovered, labels, exterior):
    def state(distance):
        if distance == 0:
            return "boundary"
        return "inside" if distance < 0 else "outside"

    if source_shape is not None:
        from .volume_exact import classify

    output = []
    for point in test_points:
        point = np.asarray(point, dtype=float)
        if point.shape != (3,) or not np.isfinite(point).all():
            raise ConversionError("Each probe must contain three finite millimeter coordinates.")
        local = point - center
        expected = (classify(source_shape, tuple(map(float, point))) if source_shape is not None
                    else state(source_distance.EvaluateFunction(local)))
        sample_index = np.floor((local - origin) / pitch + 0.5)
        sampled = "outside_enclosure"
        sample_point = None
        negative_component = None
        if np.all((sample_index >= 0) & (sample_index < np.asarray(recovered.shape))):
            index = tuple(sample_index.astype(int))
            sample_point = (center + origin + pitch * sample_index).tolist()
            sampled = "inside" if recovered[index] else "outside"
            if not recovered[index]:
                negative_component = "exterior" if labels[index] == exterior else "sealed"
        contour = (None if contour_distance is None else state(contour_distance.EvaluateFunction(local)))
        output.append({"point_mm": point.tolist(), "source": expected, "sample_mm": sample_point,
                       "recovered": sampled, "negative_component": negative_component, "contour": contour})
    return output


def sample_volume(source, *, margin_mm, pitch_mm, representation="occupancy",
                  max_grid_points=DEFAULT_GRID_POINTS, test_points=()):
    """Recover sampled positive material inside an enclosing cuboid.

    Input is a vetted SourceVolume or a one-shell Trimesh in millimeters.
    Returned arrays use xyz indexing. No mode produces an accepted STEP.
    """
    started = perf_counter()
    if representation not in {"occupancy", "sdf"}:
        raise ConversionError("Sampled representation must be 'occupancy' or 'sdf'.")
    mesh, source_shape, center, bounds, topology, inward = _prepare_source(source)
    origin, dimensions, grid = _grid(bounds, center, pitch_mm, margin_mm, max_grid_points)
    prepared = perf_counter()
    polydata = _vtk_mesh(mesh)
    source_distance = _distance(polydata)
    sdf = None
    if representation == "sdf":
        sdf = _signed_distance(source_distance, origin, pitch_mm, dimensions)
        occupied = sdf < 0
    else:
        occupied = _occupancy(polydata, origin, pitch_mm, dimensions)
    sampled = perf_counter()

    negative = ~occupied
    recovered = ~negative
    labels, negative_components = ndimage.label(negative)
    _, positive_components = ndimage.label(recovered)
    exterior = int(labels[0, 0, 0])
    negative_sizes = np.bincount(labels.ravel())
    sealed_sizes = [int(size) for index, size in enumerate(negative_sizes) if index and index != exterior]
    recovered_samples = int(np.count_nonzero(recovered))
    negative_samples = int(np.count_nonzero(negative))
    cell_volume = pitch_mm * pitch_mm * pitch_mm
    source_volume = float(mesh.volume)
    stages = {
        "source": dict(topology, bounds_mm=bounds.tolist(), triangles=len(mesh.faces),
                       mesh_volume_mm3=source_volume, winding_reversed=inward),
        "cuboid": {"volume_mm3": grid["cuboid_volume_mm3"], "strictly_encloses_source": True},
        "negative": {"occupied_cells": negative_samples, "cell_volume_estimate_mm3": negative_samples * cell_volume,
                     "components": negative_components, "sealed_cavities": len(sealed_sizes),
                     "sealed_cavity_cell_counts": sealed_sizes},
        "recovered": {"occupied_cells": recovered_samples, "cell_volume_estimate_mm3": recovered_samples * cell_volume,
                      "components": positive_components, "matches_source_samples": bool(np.array_equal(occupied, recovered)),
                      "complement_balance_mm3": (recovered_samples + negative_samples - grid["points"]) * cell_volume,
                      "volume_error_percent": (recovered_samples * cell_volume / source_volume - 1) * 100},
        "contour": None,
    }
    reasons = []
    if any(np.any(recovered.take((0, -1), axis=axis)) for axis in range(3)):
        reasons.append("Sampled material touches the padded field boundary.")
    if positive_components != topology["solids"] or len(sealed_sizes) != topology["sealed_cavities"]:
        reasons.append("Sampled material or sealed-cavity connectivity differs from the source.")
    labeled = perf_counter()

    contour = contour_distance = None
    if 5 * _surface_cell_count(recovered) > MAX_CONTOUR_TRIANGLES:
        reasons.append(f"Contour may exceed the {MAX_CONTOUR_TRIANGLES:,}-triangle safety budget.")
    else:
        try:
            # The recovered SDF is -(-source_sdf); commuting the two signs
            # avoids extra full-size allocations while preserving the field.
            values, iso = (sdf, 0) if sdf is not None else (recovered.astype(np.uint8), 0.5)
            contour, signed_volume = _extract_contour(values, iso, origin, pitch_mm)
            contour_topology = _shell_metrics(contour)
        except ConversionError as exc:
            reasons.append(str(exc))
            contour = None
        else:
            contour_distance = _distance(_vtk_mesh(contour))
            stages["contour"] = dict(
                contour_topology, triangles=len(contour.faces), edges=len(contour.edges_unique),
                raw_signed_volume_mm3=signed_volume, winding_reversed=signed_volume < 0,
                physical_volume_mm3=float(contour.volume),
                volume_error_percent=(float(contour.volume) / source_volume - 1) * 100,
                sampled_distances=_distance_metrics(mesh, contour, source_distance, contour_distance),
            )
            if contour_topology != topology:
                reasons.append("Extracted contour shell count or genus differs from the source.")
    probes = _probes(test_points, source_shape, source_distance, contour_distance, center, origin,
                     pitch_mm, recovered, labels, exterior)
    for index, probe in enumerate(probes, 1):
        if probe["source"] != "boundary" and probe["recovered"] not in {probe["source"], "outside_enclosure"}:
            reasons.append(f"Probe {index} material classification changed in the sampled field.")
        if probe["source"] != "boundary" and probe["contour"] is not None and probe["contour"] != probe["source"]:
            reasons.append(f"Probe {index} material classification changed in the extracted contour.")
    if contour is not None:
        moved = contour.vertices + center
        # Store the local metrics only when the equivalent world-space
        # contour can be represented without collapsing edges or facets.
        if not np.isfinite(moved).all() or len(np.unique(moved, axis=0)) != len(contour.vertices):
            reasons.append("World-coordinate precision collapsed contour vertices.")
            contour = None
        else:
            contour.vertices = moved
            if np.any(contour.area_faces <= 0):
                reasons.append("World-coordinate precision collapsed contour facets.")
                contour = None

    finished = perf_counter()
    report = {
        "representation": representation, "status": "rejected" if reasons else "diagnostics_only",
        "accepted_step": False, "rejection_reasons": reasons, "grid": grid, "stages": stages,
        "test_points": probes, "source_probe_engine": "opencascade" if source_shape is not None else "vtk",
        "elapsed_seconds": finished - started,
        "stage_seconds": {"prepare": prepared - started, "sample": sampled - prepared,
                          "refill_and_connectivity": labeled - sampled, "contour_and_checks": finished - labeled},
        "limitations": ["Cell-count volumes estimate a sampled field. Contour volumes are measured on the extracted surface.",
                        "Pitch and sampled surface distances do not bound worst-case error or feature loss."],
    }
    return SampledResult(report, occupied, negative, recovered, sdf, contour)
