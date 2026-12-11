"""Exact negative/refill baseline for the experimental volume-first CLI."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import numpy as np
import trimesh
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Check, BRepAlgoAPI_Cut
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.Precision import Precision
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import (
    TopAbs_COMPOUND, TopAbs_COMPSOLID, TopAbs_EDGE, TopAbs_FACE, TopAbs_IN,
    TopAbs_ON, TopAbs_OUT, TopAbs_SHELL, TopAbs_SOLID, TopAbs_VERTEX, TopAbs_WIRE,
)
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS, TopoDS_Iterator, TopoDS_Shape
from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape

from .converter import ConversionError, Options, _build_solid, _load_mesh, _triangle_face, _vector


KERNEL_TOLERANCE_MM = Precision.Confusion_s()
MIN_MARGIN_MM = 10 * KERNEL_TOLERANCE_MM
_UNIT_SCALE = {'mm': 1.0, 'in': 25.4}
_TOPOLOGY_FIELDS = ('solids', 'shells', 'faces', 'edges', 'vertices', 'shell_genera')


@dataclass(frozen=True)
class SourceVolume:
    path: Path
    units: str
    mesh: trimesh.Trimesh
    shape: TopoDS_Shape
    bounds: np.ndarray
    metrics: dict


@dataclass(frozen=True)
class Enclosure:
    shape: TopoDS_Shape
    bounds: np.ndarray
    metrics: dict


@dataclass(frozen=True)
class ExactRecovery:
    mold: TopoDS_Shape
    positive: TopoDS_Shape
    metrics: dict


def _subshapes(shape, kind):
    subshapes = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, subshapes)
    return [subshapes.FindKey(index) for index in range(1, subshapes.Extent() + 1)]


def _solid_parts(shape):
    if shape.IsNull():
        raise ConversionError('OpenCascade returned a null shape.')
    shape_type = shape.ShapeType()
    if shape_type == TopAbs_SOLID:
        return [TopoDS.Solid_s(shape)]
    if shape_type not in (TopAbs_COMPOUND, TopAbs_COMPSOLID):
        raise ConversionError('OpenCascade produced geometry outside a solid.')
    parts = []
    children = TopoDS_Iterator(shape)
    while children.More():
        parts.extend(_solid_parts(children.Value()))
        children.Next()
    return parts


def _boundaries(face):
    # Two holes that touch at a vertex are one boundary of the face, however
    # many wires they are written as: the face is in one piece round them.
    wires = _subshapes(face, TopAbs_WIRE)
    if len(wires) < 2:
        return len(wires)
    first_wire, joined = {}, list(range(len(wires)))

    def root(index):
        while joined[index] != index:
            joined[index] = joined[joined[index]]
            index = joined[index]
        return index

    corners = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(face, TopAbs_VERTEX, corners)
    for index, wire in enumerate(wires):
        for vertex in _subshapes(wire, TopAbs_VERTEX):
            key = corners.FindIndex(vertex)
            if key in first_wire:
                joined[root(index)] = root(first_wire[key])
            else:
                first_wire[key] = index
    return len({root(index) for index in range(len(wires))})


def _shell_genus(shell):
    # A face with k boundaries contributes 2-k to Euler characteristic.
    # This keeps the genus independent of triangulation and coplanar cleanup.
    # An edge with no length (the pole of a sphere) is a point of the surface,
    # not one of its edges, so it is left out of the count.
    face_cells = sum(2 - _boundaries(face)
                     for face in _subshapes(shell, TopAbs_FACE))
    edges = sum(1 for edge in _subshapes(shell, TopAbs_EDGE)
                if not BRep_Tool.Degenerated_s(TopoDS.Edge_s(edge)))
    characteristic = len(_subshapes(shell, TopAbs_VERTEX)) - edges + face_cells
    if characteristic > 2 or characteristic % 2:
        raise ConversionError('Shell has inconsistent Euler topology.')
    return (2 - characteristic) // 2


def _shape_bounds(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    if box.IsVoid() or box.IsOpen():
        raise ConversionError('OpenCascade could not determine finite solid bounds.')
    bounds = np.asarray(box.Get(), dtype=float).reshape(2, 3)
    if not np.isfinite(bounds).all():
        raise ConversionError('OpenCascade produced non-finite solid bounds.')
    return bounds


def _volume(shape):
    properties = GProp_GProps(_vector(_shape_bounds(shape).mean(axis=0)))
    BRepGProp.VolumeProperties_s(shape, properties, True, False, False)
    volume = float(properties.Mass())
    if not math.isfinite(volume) or volume <= 0:
        raise ConversionError('OpenCascade produced a solid without positive enclosed volume.')
    return volume


def shape_metrics(shape, *, require_one_solid=False):
    """Validate every solid and count unique BRep topology."""
    solids = _solid_parts(shape)
    if not solids or (require_one_solid and len(solids) != 1):
        raise ConversionError(f'Expected {"one" if require_one_solid else "at least one"} solid, found {len(solids)}.')
    shells = _subshapes(shape, TopAbs_SHELL)
    if (not shells or any(not BRep_Tool.IsClosed_s(shell) for shell in shells)
            or not BRepCheck_Analyzer(shape, True, True).IsValid()):   # in parallel: the same verdict, sooner
        raise ConversionError('OpenCascade reports an invalid or incomplete solid.')
    return {
        'volume_mm3': math.fsum(_volume(solid) for solid in solids),
        'bounds_mm': _shape_bounds(shape).tolist(),
        'solids': len(solids),
        'shells': len(shells),
        'faces': len(_subshapes(shape, TopAbs_FACE)),
        'edges': len(_subshapes(shape, TopAbs_EDGE)),
        'vertices': len(_subshapes(shape, TopAbs_VERTEX)),
        'shell_genera': sorted(_shell_genus(shell) for shell in shells),
        'valid': True,
    }


def classify(shape, point):
    """Classify an explicit millimeter-coordinate point against a solid union."""
    coordinates = np.asarray(point, dtype=float)
    if coordinates.shape != (3,) or not np.isfinite(coordinates).all():
        raise ConversionError('Test points must contain three finite coordinates in millimeters.')
    boundary = False
    for solid in _solid_parts(shape):
        state = BRepClass3d_SolidClassifier(solid, _vector(coordinates), KERNEL_TOLERANCE_MM).State()
        if state == TopAbs_IN:
            return 'inside'
        if state == TopAbs_ON:
            boundary = True
        elif state != TopAbs_OUT:
            raise ConversionError('OpenCascade could not classify a test point.')
    return 'boundary' if boundary else 'outside'


def _volume_allowance(reference):
    return max(1e-12, 1e-8 * reference)


def _volume_close(actual, reference, label):
    if abs(actual - reference) > _volume_allowance(reference):
        raise ConversionError(f'{label} volume changed from {reference:.12g} to {actual:.12g} mm³.')


def _cut(left, right, stage):
    arguments = TopTools_ListOfShape()
    arguments.Append(left)
    tools = TopTools_ListOfShape()
    tools.Append(right)
    operation = BRepAlgoAPI_Cut()
    operation.SetArguments(arguments)
    operation.SetTools(tools)
    operation.SetNonDestructive(True)
    operation.SetToFillHistory(False)
    operation.SetUseOBB(True)
    operation.Build()
    if not operation.IsDone() or operation.Shape().IsNull():
        raise ConversionError(f'OpenCascade Boolean failed during {stage}.')
    return operation.Shape()


def symmetric_difference(left, right):
    """Measure geometric difference using two directional Boolean cuts."""
    if left.IsEqual(right):
        return 0.0
    differences = (_cut(left, right, 'first symmetric-difference cut'),
                   _cut(right, left, 'second symmetric-difference cut'))
    return math.fsum(shape_metrics(difference)['volume_mm3']
                     for difference in differences if _solid_parts(difference))


def load_source(path, *, units='mm', max_triangles=4000, preflight=None):
    """Sew a faceted reference with one outer shell and optional inward void shells."""
    started = time.perf_counter()
    if units not in _UNIT_SCALE:
        raise ConversionError('STL units must be mm or in.')
    if isinstance(max_triangles, bool) or not isinstance(max_triangles, int) or max_triangles < 4:
        raise ConversionError('Source triangle limit must be an integer of at least 4.')
    path = Path(path)
    mesh = _load_mesh(path, Options(units_to_mm=_UNIT_SCALE[units], max_triangles=max_triangles))
    if not mesh.is_watertight or not mesh.is_winding_consistent:
        raise ConversionError('Source STL must be watertight with manifold edges and consistent shell winding.')
    if preflight is not None:
        preflight(mesh)

    components = trimesh.graph.connected_components(mesh.face_adjacency, nodes=np.arange(len(mesh.faces)))
    vertices, faces = np.asarray(mesh.vertices), np.asarray(mesh.faces)
    shell_vertices = [np.unique(faces[component]) for component in components]
    if sum(map(len, shell_vertices)) != len(vertices):
        raise ConversionError('Source STL has shells sharing a vertex.')
    shell_bounds = np.asarray([[vertices[ids].min(axis=0), vertices[ids].max(axis=0)]
                               for ids in shell_vertices])
    candidate = np.flatnonzero(np.all(shell_bounds == mesh.bounds, axis=(1, 2)))
    if len(candidate) != 1:
        raise ConversionError('Expected one outer shell containing all cavities. Disconnected bodies are unsupported.')
    outer_index = int(candidate[0])
    outer_bounds = shell_bounds[outer_index]
    cavity_indexes = [i for i in range(len(components)) if i != outer_index]
    for index in cavity_indexes:
        clearance = np.stack((shell_bounds[index, 0] - outer_bounds[0],
                              outer_bounds[1] - shell_bounds[index, 1]))
        if np.min(clearance) <= KERNEL_TOLERANCE_MM:
            raise ConversionError('A cavity is too close to the outer bounds or the STL contains disconnected bodies.')

    # Translate each shell near the origin for a stable signed tetrahedral sum.
    signed_volumes = []
    for component, ids in zip(components, shell_vertices):
        triangles = vertices[faces[component]] - vertices[ids[0]]
        signed_volumes.append(float(np.einsum('ij,ij->i', triangles[:, 0],
                             np.cross(triangles[:, 1], triangles[:, 2])).sum() / 6))
    if any(not math.isfinite(volume) or abs(volume) <= 1e-12 for volume in signed_volumes):
        raise ConversionError('An STL shell has no measurable enclosed volume.')
    reversed_winding = signed_volumes[outer_index] < 0
    if reversed_winding:
        mesh.invert()
        signed_volumes = [-volume for volume in signed_volumes]
    if any(signed_volumes[i] >= 0 for i in cavity_indexes):
        raise ConversionError('Cavity shells must wind oppositely to the outer shell.')
    source_volume = math.fsum(signed_volumes)
    if source_volume <= 1e-12:
        raise ConversionError('The STL has no measurable net occupied volume.')

    shell_solids = [
        _build_solid((_triangle_face(mesh.vertices, indexes) for indexes in mesh.faces[component]),
                     sew_tol=KERNEL_TOLERANCE_MM)
        for component in components
    ]
    outer_solid = shell_solids[outer_index]
    solid_maker = BRepBuilderAPI_MakeSolid()
    solid_maker.Add(TopoDS.Shell_s(_subshapes(outer_solid, TopAbs_SHELL)[0]))
    for index in cavity_indexes:
        point = vertices[shell_vertices[index][0]]
        if classify(outer_solid, point) != 'inside':
            raise ConversionError('A cavity surface is outside or touches the outer shell.')
        nearby = np.flatnonzero(np.all((point >= shell_bounds[:, 0])
                                      & (point <= shell_bounds[:, 1]), axis=1))
        for other in nearby:
            if other not in (index, outer_index) and classify(shell_solids[other], point) != 'outside':
                raise ConversionError('Nested or touching void shells are unsupported.')
        shell = _subshapes(shell_solids[index], TopAbs_SHELL)[0]
        solid_maker.Add(TopoDS.Shell_s(shell.Reversed()))
    if not solid_maker.IsDone():
        raise ConversionError('OpenCascade could not construct the reference solid.')
    shape = solid_maker.Solid()
    metrics = shape_metrics(shape, require_one_solid=True)
    if not BRepAlgoAPI_Check(shape, True, True).IsValid():
        raise ConversionError('Source solid has self-intersections, touching shells, or edges below kernel tolerance.')
    if (metrics['shells'] != len(components) or metrics['faces'] != len(mesh.faces)
            or metrics['edges'] != len(mesh.edges_unique) or metrics['vertices'] != len(vertices)):
        raise ConversionError('Sewing the STL would change its topology.')
    _volume_close(metrics['volume_mm3'], source_volume, 'Faceted reference')
    metrics.update(input_triangles=len(mesh.faces), mesh_volume_mm3=source_volume, units=units,
                   global_winding_reversed=reversed_winding, sealed_cavities=len(cavity_indexes),
                   sealed_voids=[{'bounds_mm': shell_bounds[i].tolist(), 'volume_mm3': -signed_volumes[i]}
                                 for i in cavity_indexes],
                   elapsed_seconds=time.perf_counter() - started)
    return SourceVolume(path, units, mesh, shape, mesh.bounds.copy(), metrics)


def enclose(source, margin_mm):
    """Create a cuboid with strictly positive clearance on all six planes."""
    started = time.perf_counter()
    if not math.isfinite(margin_mm) or margin_mm <= MIN_MARGIN_MM:
        raise ConversionError(f'Enclosure margin must exceed {MIN_MARGIN_MM:g} mm.')
    bounds = np.stack((source.bounds[0] - margin_mm, source.bounds[1] + margin_mm))
    if not np.isfinite(bounds).all():
        raise ConversionError('Enclosure bounds are not finite.')
    if np.min(np.stack((source.bounds[0] - bounds[0], bounds[1] - source.bounds[1]))) <= MIN_MARGIN_MM:
        raise ConversionError('The requested margin loses clearance at this coordinate scale.')

    shape = BRepPrimAPI_MakeBox(_vector(bounds[0]), _vector(bounds[1])).Solid()
    metrics = shape_metrics(shape, require_one_solid=True)
    actual, reference = np.asarray(metrics['bounds_mm']), np.asarray(source.metrics['bounds_mm'])
    clearance = np.stack((reference[0] - actual[0], actual[1] - reference[1]))
    if np.min(clearance) <= MIN_MARGIN_MM:
        raise ConversionError('The source is not strictly inside the constructed enclosure.')
    _volume_close(metrics['volume_mm3'], float(np.prod(bounds[1] - bounds[0])), 'Enclosure')
    metrics.update(margin_mm=margin_mm, minimum_clearance_mm=float(clearance.min()),
                   clearance_mm=clearance.tolist(), elapsed_seconds=time.perf_counter() - started)
    return Enclosure(shape, actual, metrics)


def recover_exact(source, enclosure, *, probes=()):
    """Compute C−S and C−(C−S) from a validated faceted reference."""
    started = time.perf_counter()
    mold = _cut(enclosure.shape, source.shape, 'negative generation')
    mold_metrics = shape_metrics(mold)
    if mold_metrics['solids'] != source.metrics['shells']:
        raise ConversionError('Negative mold does not contain the expected sealed cavity components.')
    components = []
    for solid in _solid_parts(mold):
        bounds = _shape_bounds(solid)
        role = ('exterior' if np.allclose(bounds, enclosure.bounds, rtol=0, atol=MIN_MARGIN_MM)
                else 'sealed_void')
        components.append({'role': role, 'bounds_mm': bounds.tolist(), 'volume_mm3': _volume(solid)})
    if sum(component['role'] == 'exterior' for component in components) != 1:
        raise ConversionError('Could not distinguish the exterior mold from its sealed cavities.')
    mold_metrics.update(components=components, elapsed_seconds=time.perf_counter() - started)
    source_volume = source.metrics['volume_mm3']
    enclosure_volume = enclosure.metrics['volume_mm3']
    _volume_close(mold_metrics['volume_mm3'] + source_volume, enclosure_volume, 'Negative balance')

    refill_started = time.perf_counter()
    positive = _cut(enclosure.shape, mold, 'positive recovery')
    positive_metrics = shape_metrics(positive, require_one_solid=True)
    positive_metrics['elapsed_seconds'] = time.perf_counter() - refill_started
    _volume_close(positive_metrics['volume_mm3'], source_volume, 'Recovered positive')
    if any(positive_metrics[key] != source.metrics[key] for key in _TOPOLOGY_FIELDS):
        raise ConversionError('Recovered positive changed the faceted source topology.')

    validation_started = time.perf_counter()
    difference = symmetric_difference(source.shape, positive)
    if difference > _volume_allowance(source_volume):
        raise ConversionError(f'Recovered shape differs from the source by {difference:.12g} mm³.')
    probe_metrics = []
    for point in probes:
        if classify(enclosure.shape, point) != 'inside':
            raise ConversionError('Test points must be strictly inside the cuboid.')
        source_state = classify(source.shape, point)
        if source_state == 'boundary':
            raise ConversionError('A test point lies on a source boundary. Choose a point inside material or empty space.')
        mold_state = classify(mold, point)
        positive_state = classify(positive, point)
        expected_mold = 'inside' if source_state == 'outside' else 'outside'
        if (mold_state, positive_state) != (expected_mold, source_state):
            raise ConversionError(f'Point {tuple(point)} failed negative/refill classification.')
        probe_metrics.append({'point_mm': [float(coordinate) for coordinate in point],
                              'source': source_state, 'negative': mold_state, 'positive': positive_state})
    return ExactRecovery(mold, positive, {
        'negative': mold_metrics,
        'positive': positive_metrics,
        'symmetric_difference_mm3': difference,
        'negative_volume_balance_error_mm3': mold_metrics['volume_mm3'] + source_volume - enclosure_volume,
        'positive_volume_error_mm3': positive_metrics['volume_mm3'] - source_volume,
        'probes': probe_metrics,
        'validation_elapsed_seconds': time.perf_counter() - validation_started,
        'elapsed_seconds': time.perf_counter() - started,
    })


def checked_step_bytes(shape):
    """Export a solid or compound in memory and validate the imported STEP."""
    reference = shape_metrics(shape)
    with BytesIO() as payload:
        writer = STEPControl_Writer()
        if (writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone
                or writer.WriteStream(payload) != IFSelect_RetDone):
            raise ConversionError('OpenCascade could not export the staged STEP.')
        payload.seek(0)
        reader = STEPControl_Reader()
        if reader.ReadStream('volume-research.step', payload) != IFSelect_RetDone or not reader.TransferRoots():
            raise ConversionError('OpenCascade could not reopen the staged STEP.')
        restored_shape = reader.OneShape()
        restored = shape_metrics(restored_shape)
        if not BRepAlgoAPI_Check(restored_shape, True, True).IsValid():
            raise ConversionError('STEP round-trip produced self-intersections or invalid short edges.')
        _volume_close(restored['volume_mm3'], reference['volume_mm3'], 'STEP round-trip')
        if any(restored[key] != reference[key] for key in _TOPOLOGY_FIELDS):
            raise ConversionError('STEP round-trip changed the BRep topology.')
        if not np.allclose(restored['bounds_mm'], reference['bounds_mm'], rtol=0, atol=MIN_MARGIN_MM):
            raise ConversionError('STEP round-trip changed the solid bounds.')
        difference = symmetric_difference(shape, restored_shape)
        if difference > _volume_allowance(reference['volume_mm3']):
            raise ConversionError(f'STEP round-trip changed the geometry by {difference:.12g} mm³.')
        return payload.getvalue()

