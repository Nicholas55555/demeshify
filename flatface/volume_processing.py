"""Optional planar processing and surface checks for the exact volume experiment."""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
from operator import index
import time

import cadquery
import numpy as np
import trimesh
from OCP.BRepAlgoAPI import BRepAlgoAPI_Check
from OCP.Precision import Precision
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopoDS import TopoDS_Shape
from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
from vtkmodules.vtkCommonCore import mutable, vtkPoints
from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkGenericCell, vtkPolyData, vtkStaticCellLocator

from .converter import (
    ConversionError,
    Options,
    _build_solid,
    _face_normals_and_groups,
    _merged_face,
    _triangle_face,
)

_KERNEL_TOL_MM = Precision.Confusion_s()
_PLANE_TOL_MM = 1e-9
_SAMPLE_TOL_MM = 2 * _KERNEL_TOL_MM
_SAMPLE_WEIGHTS = np.asarray((
    (1 / 3, 1 / 3, 1 / 3),
    (2 / 3, 1 / 6, 1 / 6), (1 / 6, 2 / 3, 1 / 6), (1 / 6, 1 / 6, 2 / 3),
    (1 / 2, 1 / 2, 0), (1 / 2, 0, 1 / 2), (0, 1 / 2, 1 / 2),
))


@dataclass
class SurfaceResult:
    shape: TopoDS_Shape
    metrics: dict


def _face_mesh(shape, *, triangular=False):
    """Tessellate the bounded planar faces, retaining double precision."""
    wrapped = cadquery.Shape.cast(shape)
    faces = wrapped.Faces()
    if not faces or any(face.geomType() != 'PLANE' for face in faces):
        raise ConversionError('This surface check expects a planar faceted BRep.')
    vertices, triangles = wrapped.tessellate(_KERNEL_TOL_MM)
    if not triangles or (triangular and len(triangles) != len(faces)):
        raise ConversionError('The recovered surface could not be tessellated as proved triangular faces.')
    vertices, inverse = np.unique(
        np.asarray([vertex.toTuple() for vertex in vertices]), axis=0, return_inverse=True
    )
    mesh = trimesh.Trimesh(vertices=vertices, faces=inverse.ravel()[np.asarray(triangles)], process=False)
    if not np.isfinite(mesh.vertices).all() or np.any(mesh.area_faces <= 0):
        raise ConversionError('The recovered surface contains unusable tessellation facets.')
    return mesh


def _samples(mesh, samples_per_face, facet_limit):
    if len(mesh.faces) == 0:
        raise ConversionError('Surface sampling requires triangles in both directions.')
    face_ids = np.linspace(0, len(mesh.faces) - 1, min(len(mesh.faces), facet_limit), dtype=np.int64)
    faces = mesh.faces[face_ids]
    vertices = mesh.vertices[np.unique(faces)]
    interior = np.einsum('ij,fjk->fik', _SAMPLE_WEIGHTS[:samples_per_face], mesh.vertices[faces])
    return np.vstack((vertices, interior.reshape(-1, 3)))


def _distance_summary(samples, target):
    points = vtkPoints()
    points.SetData(numpy_to_vtk(np.ascontiguousarray(target.vertices, dtype=np.float64), deep=True))
    cells = vtkCellArray()
    connectivity = numpy_to_vtkIdTypeArray(np.ascontiguousarray(target.faces, dtype=np.int64).ravel(), deep=True)
    cells.SetData(3, connectivity)
    poly = vtkPolyData()
    poly.SetPoints(points)
    poly.SetPolys(cells)
    locator = vtkStaticCellLocator()
    locator.SetDataSet(poly)
    locator.BuildLocator()

    closest = [0.0, 0.0, 0.0]
    cell = vtkGenericCell()
    cell_id, sub_id, distance_squared = mutable(0), mutable(0), mutable(0.0)
    distances = np.empty(len(samples))
    for index, point in enumerate(samples):
        locator.FindClosestPoint(point, closest, cell, cell_id, sub_id, distance_squared)
        distances[index] = math.sqrt(float(distance_squared))
    if not np.isfinite(distances).all():
        raise ConversionError('Could not measure finite point-to-surface distances.')
    p95, p99 = np.percentile(distances, (95, 99))
    return {
        'sample_count': int(len(distances)), 'max_mm': float(np.max(distances)),
        'p95_mm': float(p95), 'p99_mm': float(p99),
    }


def measure_mesh_error(source_mesh, output_mesh, *, samples_per_face=7, facet_limit=20_000):
    """Return deterministic sampled distances to bounded triangles in each direction."""
    try:
        samples_per_face, facet_limit = index(samples_per_face), index(facet_limit)
    except TypeError as exc:
        raise ConversionError('Surface sampling limits must be integers.') from exc
    if samples_per_face not in range(1, len(_SAMPLE_WEIGHTS) + 1) or facet_limit < 1:
        raise ConversionError('Choose 1–7 samples per triangle and a positive facet sampling limit.')
    source_samples = _samples(source_mesh, samples_per_face, facet_limit)
    output_samples = _samples(output_mesh, samples_per_face, facet_limit)
    return {
        'source_to_output': _distance_summary(source_samples, output_mesh),
        'output_to_source': _distance_summary(output_samples, source_mesh),
        'facets_sampled_source': min(len(source_mesh.faces), facet_limit),
        'facets_sampled_output': min(len(output_mesh.faces), facet_limit),
        'method': 'Deterministic facet vertices and barycentric samples against bounded surface triangles.',
    }


def measure_surface_error(source, shape, *, samples_per_face=7, facet_limit=20_000):
    """Compare a planar CAD candidate to the original STL in millimeters."""
    return measure_mesh_error(source.mesh, _face_mesh(shape),
                              samples_per_face=samples_per_face, facet_limit=facet_limit)


def _exact_merge(shape):
    # Recovery produces a faceted BRep. Check before calling the generic tool,
    # which would also unify equivalent curved surfaces if present.
    if any(face.geomType() != 'PLANE' for face in cadquery.Shape.cast(shape).Faces()):
        raise ConversionError('Exact planar merging expects only planar source faces.')
    unify = ShapeUpgrade_UnifySameDomain(shape, False, True, False)
    unify.SetSafeInputMode(True)
    unify.SetLinearTolerance(_KERNEL_TOL_MM)
    unify.SetAngularTolerance(Precision.Angular_s())
    unify.Build()
    return unify.Shape()


def _fixed_boundary_plane(mesh, region, protected, angle_deg, distance_mm, shortest_edges):
    ids = region.vertex_ids
    fixed = protected[ids]
    anchored = mesh.vertices[ids[fixed]]
    center = anchored.mean(axis=0)
    _, singular_values, directions = np.linalg.svd(anchored - center, full_matrices=False)
    if singular_values[1] <= _KERNEL_TOL_MM:
        return None
    normal = directions[-1]
    if normal @ region.normal < 0:
        normal = -normal
    residuals = (mesh.vertices[ids] - center) @ normal
    angle_cosine = float(np.min(mesh.face_normals[region.face_ids] @ normal))
    limits = np.minimum(distance_mm, shortest_edges[ids] * 0.1)
    if (np.max(np.abs(residuals[fixed])) > _PLANE_TOL_MM
            or np.any(np.abs(residuals[~fixed]) > limits[~fixed])
            or angle_cosine < math.cos(math.radians(angle_deg))):
        return None
    fitted = replace(region, normal=normal, center=center, residual_mm=float(np.max(np.abs(residuals))))
    candidate = mesh.vertices[ids] - np.outer(np.where(fixed, 0, residuals), normal)
    triangles = candidate[np.searchsorted(ids, mesh.faces[region.face_ids])]
    if np.any(np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]) @ normal <= 0):
        return None
    return fitted, ids[~fixed], candidate[~fixed]


def _approximate(shape, angle_deg, distance_mm, max_faces):
    mesh = _face_mesh(shape, triangular=True)
    if not (mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0):
        raise ConversionError('The recovered faceted surface is not a consistently oriented closed mesh.')
    groups, candidate_count = _face_normals_and_groups(
        mesh, Options(angle_deg=angle_deg, plane_tolerance_mm=distance_mm)
    )
    ungrouped = np.ones(len(mesh.faces), dtype=bool)
    protected = np.zeros(len(mesh.vertices), dtype=bool)
    for region in groups:
        ungrouped[region.face_ids] = False
        for loop in region.loops:
            protected[loop] = True
    protected[mesh.faces[ungrouped].ravel()] = True

    # A patch interior can also touch another patch through a shared vertex.
    # Hold it fixed so skipping a fit can never open a neighboring patch.
    membership = np.zeros(len(mesh.vertices), dtype=int)
    for region in groups:
        membership[region.vertex_ids] += 1
    protected |= membership > 1
    shortest_edges = np.full(len(mesh.vertices), np.inf)
    for side in mesh.edges_unique.T:
        np.minimum.at(shortest_edges, side, mesh.edges_unique_length)

    points = mesh.vertices.copy()
    selected = []
    approximate_groups = 0
    for region in groups:
        if region.residual_mm <= _PLANE_TOL_MM:
            selected.append(region)
            continue
        result = _fixed_boundary_plane(mesh, region, protected, angle_deg, distance_mm, shortest_edges)
        if result is not None:
            fitted, movable_ids, positions = result
            points[movable_ids] = positions
            selected.append(fitted)
            approximate_groups += 1

    # An existing exact plane may be unified even if every requested lossy fit
    # was declined. Report how many had actual vertex movement.
    max_move = float(np.linalg.norm(points - mesh.vertices, axis=1).max())
    details = {
        'candidate_regions': int(candidate_count),
        'exact_planar_regions': len(selected) - approximate_groups,
        'approximate_planar_regions': approximate_groups,
        'skipped_regions': int(candidate_count) - len(selected),
        'max_vertex_move_mm': max_move,
        'protected_vertices': int(np.count_nonzero(protected)),
        'angle_tolerance_deg': angle_deg,
        'distance_tolerance_mm': distance_mm,
    }
    if approximate_groups == 0:
        return _exact_merge(shape), details

    predicted_faces = len(mesh.faces) + sum(1 - len(region.face_ids) for region in selected)
    if predicted_faces > max_faces:
        raise ConversionError(f'Fitted STEP projects {predicted_faces:,} faces above the {max_faces:,} limit.')
    used = np.zeros(len(mesh.faces), dtype=bool)
    faces = []
    for region in selected:
        faces.append(_merged_face(points, region))
        used[region.face_ids] = True
    faces.extend(_triangle_face(points, triangle) for triangle in mesh.faces[~used])
    return _build_solid(faces, sew_tol=_KERNEL_TOL_MM), details


def process_surface(source, recovery, *, mode='none', angle_deg=None, distance_mm=None, probes=(),
                    samples_per_face=7, max_faces=4000):
    """Process the positive recovered BRep and validate it against the STL."""
    from .volume_exact import classify, shape_metrics, symmetric_difference

    start = time.perf_counter()
    if mode not in ('none', 'exact', 'approximate'):
        raise ConversionError(f'Unsupported surface-processing mode: {mode}.')
    if mode != 'approximate' and (angle_deg is not None or distance_mm is not None):
        raise ConversionError('Fit tolerances require approximate surface processing.')
    if mode == 'approximate' and not (
        angle_deg is not None and distance_mm is not None
        and 0 < angle_deg <= 15 and 0 < distance_mm <= 1
    ):
        raise ConversionError('Approximate mode requires explicit angle (0–15°) and distance (0–1 mm) limits.')
    if max_faces < 1:
        raise ConversionError('The maximum STEP face count must be positive.')
    before = shape_metrics(recovery.positive, require_one_solid=True)
    details = {}
    equivalent = mode != 'approximate'
    if mode == 'none':
        candidate = recovery.positive
    elif mode == 'exact':
        candidate = _exact_merge(recovery.positive)
    else:
        if before['shells'] != 1:
            raise ConversionError('Near-planar fitting of solids with sealed internal shells is unsupported.')
        candidate, details = _approximate(recovery.positive, angle_deg, distance_mm, max_faces)
        equivalent = details['approximate_planar_regions'] == 0

    baseline = shape_metrics(source.shape, require_one_solid=True)
    after = shape_metrics(candidate, require_one_solid=True)
    if not equivalent and not BRepAlgoAPI_Check(candidate, True, True).IsValid():
        raise ConversionError('Near-planar fitting produced a self-intersection or an invalid short edge.')
    if not all(after[key] == baseline[key] for key in ('solids', 'shells', 'shell_genera')):
        raise ConversionError('Surface processing would change the solid, shell or genus topology.')
    if after['faces'] > max_faces:
        raise ConversionError(f'Processed STEP projects {after["faces"]:,} faces above the {max_faces:,} limit.')
    probe_results = []
    for probe in probes:
        expected = classify(source.shape, probe)
        actual = classify(candidate, probe)
        if actual != expected:
            raise ConversionError(f'Surface processing changed the source classification of probe {probe}.')
        probe_results.append({'point_mm': [float(value) for value in probe], 'classification': actual})

    volume_delta = abs(baseline['volume_mm3'] - after['volume_mm3'])
    volume_percent = volume_delta / baseline['volume_mm3'] * 100
    symmetric_mm3 = symmetric_difference(source.shape, candidate) if equivalent and mode != 'none' else None
    if equivalent and (volume_delta > max(1e-10, baseline['volume_mm3'] * 1e-9)
                       or (symmetric_mm3 is not None and symmetric_mm3 > max(1e-10, baseline['volume_mm3'] * 1e-9))):
        raise ConversionError('Exact processing did not preserve source volume and occupied geometry.')
    if not equivalent and volume_percent > Options.max_volume_change_percent:
        raise ConversionError(f'Fitted volume drift {volume_percent:.6g}% exceeds the acceptance limit.')

    error = measure_surface_error(source, candidate, samples_per_face=samples_per_face)
    max_error = max(error['source_to_output']['max_mm'], error['output_to_source']['max_mm'])
    limit_mm = _SAMPLE_TOL_MM if equivalent else distance_mm + max(1e-12, distance_mm * 1e-8)
    if max_error > limit_mm:
        raise ConversionError(f'Sampled surface deviation {max_error:.6g} mm exceeds the {limit_mm:.6g} mm gate.')
    return SurfaceResult(candidate, {
        'mode': mode,
        'applied': after['faces'] < before['faces'] or not equivalent,
        'recovered': before, 'processed': after,
        'volume_delta_mm3': volume_delta,
        'volume_delta_percent': volume_percent,
        'symmetric_difference_mm3': symmetric_mm3,
        'surface_error': error, 'surface_error_limit_mm': limit_mm, 'probes': probe_results,
        'elapsed_seconds': time.perf_counter() - start,
        **details,
    })

