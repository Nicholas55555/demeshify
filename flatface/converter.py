"""Demeshify: conservative mesh-to-STEP planar face consolidation (the direct planar route).

Open-source friendly implementation using trimesh + NumPy + OpenCascade (OCP).
No Fusion/ArtCraft dependencies. Intended for watertight, consistently oriented
mechanical meshes, NOT arbitrary scan reconstruction.
"""
from __future__ import annotations

import math
import os
import re
import shutil
import tempfile
import time
from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path

import numpy as np
import trimesh

from OCP.BRep import BRep_Tool
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakePolygon,
    BRepBuilderAPI_MakeSolid,
    BRepBuilderAPI_Sewing,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

from flatface_files import filesystem_path, output_snapshot, publish_step, validate_output_paths

from . import native


_EXACT_PLANE_MM = 1e-9


class ConversionError(RuntimeError):
    pass


@dataclass
class Options:
    angle_deg: float = 0.06
    plane_tolerance_mm: float = 0.002
    max_faces: int = 4000
    max_triangles: int = 300_000
    min_region_triangles: int = 2
    max_volume_change_percent: float = 0.25
    # STL stores NO units. 1.0 means the file coordinates are millimeters;
    # 25.4 means the file coordinates are inches.
    units_to_mm: float = 1.0


@dataclass
class Report:
    source_file: str
    output_file: str
    input_triangles: int = 0
    input_vertices: int = 0
    candidate_regions: int = 0
    merged_regions: int = 0
    exact_planar_regions: int = 0
    approximate_planar_regions: int = 0
    merged_triangles: int = 0
    output_cad_faces: int = 0
    reduction_percent: float = 0.0
    max_plane_residual_mm: float = 0.0
    max_vertex_move_mm: float = 0.0
    over_face_cap: bool = False
    complexity_warning: str = ''
    input_watertight: bool = False
    output_valid: bool = False
    input_volume_mm3: float = 0.0
    output_volume_mm3: float = 0.0
    volume_change_percent: float = 0.0
    elapsed_seconds: float = 0.0
    notes: str = ''


@dataclass
class _Region:
    face_ids: list[int]
    vertex_ids: np.ndarray
    loops: list[list[int]]
    normal: np.ndarray
    center: np.ndarray
    residual_mm: float


def _vector(x):
    return gp_Pnt(float(x[0]), float(x[1]), float(x[2]))


def _unit(v):
    v = np.asarray(v, dtype=float)
    n = float(np.linalg.norm(v))
    if n < 1e-14:
        raise ConversionError('Encountered degenerate plane normal')
    return v / n


_PRODUCT = re.compile(rb"PRODUCT\('Open CASCADE STEP translator [0-9.]+ [0-9]+((?:\.[0-9]+)*)',(\s*)"
                      rb"'Open CASCADE STEP translator [0-9.]+ [0-9]+(?:\.[0-9]+)*'")
_ASSEMBLY_LINK = re.compile(rb"NEXT_ASSEMBLY_USAGE_OCCURRENCE\('[0-9]+'")


def step_string(name):
    r"""A name as the contents of a STEP string (ISO 10303-21): printable ASCII as it is, an apostrophe or a
    backslash doubled, and any other character in the \X2\ (or \X4\) hex form."""
    out = []
    for char in name:
        code = ord(char)
        if char in "'\\":
            out.append(char * 2)
        elif 32 <= code < 127:
            out.append(char)
        elif code < 0x10000:
            out.append(f'\\X2\\{code:04X}\\X0\\')
        else:
            out.append(f'\\X4\\{code:08X}\\X0\\')
    return ''.join(out)


def name_step_product(payload, name):
    """STEP text whose products are named after the part. OpenCascade names a product 'Open CASCADE STEP
    translator <version> <n>', where n counts the STEP files the process has written so far, so the same part
    written by a process that wrote others before (a warm worker) would carry another name; a CAD program shows
    that name as the body's. A result of several solids is an assembly with a product for each solid, named
    '<n>.<k>': those become '<name> <k>'. The assembly's links to its solids (NEXT_ASSEMBLY_USAGE_OCCURRENCE)
    carry ids from another counter that runs on over the process's files; they are numbered from 1 in each file.
    So the same part gives the same bytes from any process."""
    text = step_string(name or 'part').encode('ascii')

    def named(match):
        own = text + (b' ' + match.group(1)[1:] if match.group(1) else b'')
        return b"PRODUCT('" + own + b"'," + match.group(2) + b"'" + own + b"'"
    links = iter(range(1, 1 << 30))
    payload = _PRODUCT.sub(named, payload)
    return _ASSEMBLY_LINK.sub(lambda _match: b"NEXT_ASSEMBLY_USAGE_OCCURRENCE('%d'" % next(links), payload)


def _region_loops(faces: np.ndarray, face_ids: list[int]):
    """Return consistently directed boundary loops, or None if ambiguous.

    Three triangle edges per source facet, then drop matched internal edges.
    Hole loops are directed clockwise relative to outward normal. The compiled kernel, when it is there, does the
    same integer work and gives the same loops.
    """
    kernels = native.kernels
    if kernels is not None and isinstance(faces, np.ndarray) and faces.ndim == 2 and faces.dtype == np.int64:
        return kernels.region_loops(faces, face_ids.tolist() if isinstance(face_ids, np.ndarray) else list(face_ids))
    directed = {}
    for i in face_ids:
        a, b, c = [int(z) for z in faces[i]]
        for u, v in ((a, b), (b, c), (c, a)):
            key = (min(u, v), max(u, v))
            if key in directed:
                if directed[key] != (v, u):
                    return None  # overlapping triangles or a non-manifold edge
                directed[key] = None
            else:
                directed[key] = (u, v)
    boundary = [edge for edge in directed.values() if edge is not None]
    if len(boundary) < 3:
        return None
    nxt = {}
    arrivals = defaultdict(int)
    for u, v in boundary:
        if u in nxt:
            return None  # branching vertex / bow tie
        nxt[u] = v
        arrivals[v] += 1
    if set(nxt) != set(arrivals) or any(k != 1 for k in arrivals.values()):
        return None
    loops = []
    seen = set()
    for start in nxt:
        if start in seen:
            continue
        cur = start
        loop = []
        while cur not in seen:
            seen.add(cur)
            loop.append(cur)
            cur = nxt[cur]
        if cur != start or len(loop) < 3:
            return None
        loops.append(loop)
    return loops


def _loop_area(points, loop, normal, center):
    p = points[np.asarray(loop, dtype=int)] - center
    return float(normal @ np.sum(np.cross(p, np.roll(p, -1, axis=0)), axis=0)) / 2


def _face_normals_and_groups(mesh: trimesh.Trimesh, opts: Options):
    """Conservative flood fill: every triangle must fit seed plane+normal.

    We do NOT merge simply based on adjacent angle; that would allow a gradual
    bend in a cylinder to collapse into a plane.

    A triangle's normal is trusted only as far as float32 noise in its corners lets it be (noise.Shapes): a sliver
    whose corners lie within that noise of a plane tilted no more than the angle allows joins, whatever its own
    normal says, so the same part read from another export groups the same way.
    """
    from .noise import Shapes, outline_noise, slack_of

    normals = mesh.face_normals
    verts = mesh.vertices
    faces = mesh.faces
    # Read once: the loop below indexes the mesh's own arrays, which marks the mesh as possibly changed, and
    # every later mesh.area_faces would then hash all of it again.
    face_areas = mesh.area_faces
    tri_centers = mesh.triangles_center
    adjacency = [[] for _ in range(len(faces))]
    for a, b in mesh.face_adjacency:
        adjacency[int(a)].append(int(b))
        adjacency[int(b)].append(int(a))
    cos_limit = math.cos(math.radians(opts.angle_deg))
    tan_limit = math.tan(math.radians(opts.angle_deg))
    shapes = Shapes(verts, faces, adjacency=np.asarray(mesh.face_adjacency))
    visited = np.zeros(len(faces), dtype=bool)
    groups = []
    regions = 0
    # Large facets first provide more stable reference planes for CAD-origin meshes.
    for seed in np.argsort(-face_areas):
        seed = int(seed)
        if visited[seed]:
            continue
        visited[seed] = True
        # The seed's own normal is only this good, if it is fragile. A sliver's is noise: its region then grows by the
        # distance test alone, which keeps it to what lies within the plane tolerance of the sliver's corners.
        slack = slack_of(shapes.turn[seed], tan_limit)
        normal = normals[seed]
        origin = tri_centers[seed]
        group = [seed]
        queue = deque([seed])
        while queue:
            current = queue.popleft()
            for neighbor in adjacency[current]:
                if visited[neighbor]:
                    continue
                if (float(normals[neighbor] @ normal) < cos_limit
                        and not shapes.lies_flat(neighbor, normals[neighbor], normal, tan_limit, slack)):
                    continue
                residuals = np.abs((verts[faces[neighbor]] - origin) @ normal)
                if float(np.max(residuals)) > opts.plane_tolerance_mm:
                    continue
                visited[neighbor] = True
                group.append(neighbor)
                queue.append(neighbor)
        if len(group) < opts.min_region_triangles:
            continue
        regions += 1
        loops = _region_loops(faces, group)
        if not loops:
            continue
        ids = np.asarray(group)
        areas = face_areas[ids]
        # Area-weighted average normal and plane location produce less rounding
        # drift than inheriting a possibly tiny seed triangle's frame.
        n = _unit(np.sum(normals[ids] * areas[:, None], axis=0))
        center = np.average(tri_centers[ids], weights=areas, axis=0)
        # How far noise can turn the fitted normal. A region of slivers alone has a direction made of noise; it is
        # still one face if its corners lie in one plane, as v0.5.16 made it when its normals agreed exactly.
        fitted_noise = slack_of(outline_noise(shapes, loops, float(areas.sum()), n), tan_limit)
        distinct = np.unique(faces[ids].ravel())
        residual = float(np.max(np.abs((verts[distinct] - center) @ n)))
        if residual > opts.plane_tolerance_mm:
            continue
        if float(np.min(normals[ids] @ n)) < cos_limit:
            if not all(shapes.lies_flat(int(face), normals[face], n, tan_limit, fitted_noise)
                       for face in ids[normals[ids] @ n < cos_limit]):
                continue
        # A connected planar region has one outer loop with positive area.
        # The kernel checks the resulting face for invalid hole intersections.
        areas_loops = np.asarray([_loop_area(verts, loop, n, center) for loop in loops])
        outer = int(np.argmax(np.abs(areas_loops)))
        if areas_loops[outer] <= 0.0 or any(areas_loops[i] >= 0.0 for i in range(len(loops)) if i != outer):
            continue
        ordered_loops = [loops[outer]] + [loop for index, loop in enumerate(loops) if index != outer]
        groups.append(_Region(group, distinct, ordered_loops, n, center, residual))
    return groups, regions


def _snap_vertices(mesh: trimesh.Trimesh, groups, opts: Options):
    """Project vertices onto their participating planar region(s).

    For vertices shared by orthogonal planes, project to the intersection of
    all those planes. Excessive motion or inconsistent constraints is rejected.
    This automatically adjusts adjacent non-planar triangles at the boundary,
    preserving shared coordinates and watertight topology.
    """
    original = mesh.vertices
    moving = np.zeros(len(original), dtype=bool)
    for region in groups:
        if region.residual_mm > _EXACT_PLANE_MM:
            moving[region.vertex_ids] = True
    if not moving.any():
        return original, groups, np.zeros(len(original))

    shortest_edges = np.full(len(original), np.inf)
    for side in mesh.edges_unique.T:
        np.minimum.at(shortest_edges, side, mesh.edges_unique_length)

    while True:
        points = original.copy()
        constraints = defaultdict(list)
        for region_id, region in enumerate(groups):
            for vertex_id in region.vertex_ids[moving[region.vertex_ids]]:
                constraints[int(vertex_id)].append(region_id)

        failed = set()
        for vertex_id, group_ids in constraints.items():
            point = original[vertex_id]
            rows = np.asarray([groups[k].normal for k in group_ids])
            rhs = np.asarray([groups[k].normal @ (groups[k].center - point) for k in group_ids])
            delta = np.linalg.lstsq(rows, rhs, rcond=None)[0]
            points[vertex_id] = point + delta
            distance = float(np.linalg.norm(points[vertex_id] - point))
            # Protect short edges even when the user permits a larger movement.
            max_move = min(opts.plane_tolerance_mm, shortest_edges[vertex_id] * 0.1)
            if np.max(np.abs(rows @ (points[vertex_id] - point) - rhs)) > 1e-7 or distance > max_move:
                failed.update(group_ids)
        if not failed:
            break
        # Refit from the original coordinates after discarding unsafe regions.
        groups = [region for index, region in enumerate(groups) if index not in failed]

    distances = np.linalg.norm(points - original, axis=1)
    affected = np.any((distances > 0)[mesh.faces], axis=1)
    old = original[mesh.faces[affected]]
    new = points[mesh.faces[affected]]
    old_cross = np.cross(old[:, 1] - old[:, 0], old[:, 2] - old[:, 0])
    new_cross = np.cross(new[:, 1] - new[:, 0], new[:, 2] - new[:, 0])
    if np.any(np.einsum('ij,ij->i', old_cross, new_cross) <= 0):
        raise ConversionError('Planar fitting would collapse or reverse an STL facet. Try a stricter tolerance.')
    return points, groups, distances


def _wire(points, loop):
    poly = BRepBuilderAPI_MakePolygon()
    for idx in loop:
        poly.Add(_vector(points[idx]))
    poly.Close()
    if not poly.IsDone():
        raise ConversionError('Could not create a boundary wire')
    return poly.Wire()


def _merged_face(points, region):
    outer = _wire(points, region.loops[0])
    plane = gp_Pln(_vector(region.center), gp_Dir(*map(float, region.normal)))
    mk = BRepBuilderAPI_MakeFace(plane, outer, True)
    if not mk.IsDone():
        raise ConversionError('Could not create planar face')
    for loop in region.loops[1:]:
        mk.Add(_wire(points, loop))
    face = mk.Face()
    if not BRepCheck_Analyzer(face).IsValid():
        raise ConversionError('Invalid planar face (possibly ambiguous hole boundary)')
    return face


def _triangle_face(points, indexes):
    mk = BRepBuilderAPI_MakeFace(_wire(points, [int(i) for i in indexes]), True)
    if not mk.IsDone():
        raise ConversionError('Failed to construct remaining triangle')
    return mk.Face()


def _count(shape, kind):
    iterator = TopExp_Explorer(shape, kind)
    count = 0
    while iterator.More():
        count += 1
        iterator.Next()
    return count


def _build_solid(faces, sew_tol):
    sew = BRepBuilderAPI_Sewing(float(sew_tol))
    for face in faces:
        sew.Add(face)
    sew.Perform()
    if sew.NbFreeEdges() or sew.NbMultipleEdges():
        raise ConversionError('OpenCascade could not sew a closed manifold. Try a stricter tolerance.')
    sewed = sew.SewedShape()
    explorer = TopExp_Explorer(sewed, TopAbs_SHELL)
    shells = []
    while explorer.More():
        shells.append(TopoDS.Shell_s(explorer.Current()))
        explorer.Next()
    if len(shells) != 1:
        raise ConversionError(f'Expected 1 sewn shell, found {len(shells)}. Refusing incomplete STEP.')
    solid_maker = BRepBuilderAPI_MakeSolid(shells[0])
    if not solid_maker.IsDone():
        raise ConversionError('Could not form solid from shell')
    solid = solid_maker.Solid()
    if not BRepLib.OrientClosedSolid_s(solid):
        raise ConversionError('OpenCascade could not orient a closed solid')
    return solid


def _check_triangle_limit(count, opts):
    if count > opts.max_triangles:
        raise ConversionError(f'{count:,} triangles exceeds safety limit '
                              f'{opts.max_triangles:,}. Split the part or raise the limit deliberately.')


def _load_mesh(source, opts):
    from .mesh_formats import format_of, load_converter_mesh

    if format_of(source) not in (None, 'stl'):          # 3MF, OBJ, PLY, AMF, faceted STEP or IGES
        return load_converter_mesh(filesystem_path(source), opts.units_to_mm, opts.max_triangles)
    with filesystem_path(source).open('rb') as stl:
        header = stl.read(84)
        if len(header) == 84:
            triangle_count = int.from_bytes(header[80:84], 'little')
            if stl.seek(0, os.SEEK_END) == 84 + triangle_count * 50:
                _check_triangle_limit(triangle_count, opts)
        stl.seek(0)
        try:
            incoming = trimesh.load_mesh(stl, file_type='stl', process=False)
        except (ValueError, IndexError, TypeError) as exc:
            raise ConversionError('File does not contain a usable STL triangle mesh') from exc
    if not isinstance(incoming, trimesh.Trimesh) or incoming.is_empty:
        raise ConversionError('File does not contain a usable STL triangle mesh')
    _check_triangle_limit(len(incoming.faces), opts)
    if not np.isfinite(incoming.vertices).all():
        raise ConversionError('STL contains non-finite vertex coordinates')
    # STL repeats each facet's vertices. Weld identical coordinates and retain
    # distinct coordinates so small features survive loading and unit conversion.
    vertices, indexes = np.unique(incoming.vertices, axis=0, return_inverse=True)
    vertices *= opts.units_to_mm
    mesh = trimesh.Trimesh(vertices=vertices, faces=indexes.ravel()[incoming.faces], process=False)
    if not np.isfinite(mesh.vertices).all() or not np.isfinite(mesh.area_faces).all():
        raise ConversionError('The scaled STL coordinates are too large')
    if np.any(mesh.area_faces <= 0):
        raise ConversionError('STL contains degenerate triangles')
    return mesh


def _prepare(source: Path, destination: Path, opts: Options, *, allow_over_cap=False):
    if not (0 < opts.angle_deg <= 15.0 and 0 < opts.plane_tolerance_mm <= 1.0):
        raise ConversionError('Tolerance values are outside allowed ranges')
    if opts.max_faces < 6 or opts.max_triangles < 12:
        raise ConversionError('Complexity limits are too low')
    if not (0 < opts.units_to_mm <= 1000):
        raise ConversionError('Input scale must be a positive millimeter conversion')
    if not (math.isfinite(opts.max_volume_change_percent) and opts.max_volume_change_percent >= 0):
        raise ConversionError('Volume drift limit must be finite and nonnegative')
    if opts.min_region_triangles < 2:
        raise ConversionError('A planar region must contain at least two triangles')
    report = Report(str(source), str(destination))
    mesh = _load_mesh(source, opts)
    report.input_triangles = int(len(mesh.faces))
    report.input_vertices = int(len(mesh.vertices))
    report.input_watertight = bool(mesh.is_watertight)
    if not mesh.is_watertight:
        if np.any(np.bincount(mesh.edges_unique_inverse) > 2):
            raise ConversionError('STL has non-manifold edges shared by more than two triangles.')
        raise ConversionError('STL is not watertight. Repair the original mesh before STEP conversion.')
    if not mesh.is_winding_consistent:
        raise ConversionError('STL has inconsistent face winding; repair orientation before converting.')
    shells = trimesh.graph.connected_components(mesh.face_adjacency, nodes=np.arange(len(mesh.faces)))
    if len(shells) != 1:
        raise ConversionError('Mesh has disconnected shells/parts. Split into single-shell files first.')
    volume = float(mesh.volume)
    report.input_volume_mm3 = abs(volume)
    if not math.isfinite(volume) or report.input_volume_mm3 <= 1e-14:
        raise ConversionError('Mesh has no measurable enclosed volume')
    if volume < 0:
        mesh.invert()  # Correct consistently inward winding in working copy only.
    groups, report.candidate_regions = _face_normals_and_groups(mesh, opts)
    points, groups, distances = _snap_vertices(mesh, groups, opts)
    report.merged_regions = len(groups)
    report.max_vertex_move_mm = float(distances.max())
    report.max_plane_residual_mm = max((region.residual_mm for region in groups), default=0.0)
    report.exact_planar_regions = sum(
        region.residual_mm <= _EXACT_PLANE_MM and distances[region.vertex_ids].max() <= _EXACT_PLANE_MM
        for region in groups
    )
    report.exact_planar_regions = int(report.exact_planar_regions)
    report.approximate_planar_regions = report.merged_regions - report.exact_planar_regions
    report.merged_triangles = sum(len(region.face_ids) for region in groups)
    report.output_cad_faces = (report.input_triangles - report.merged_triangles + report.merged_regions)
    report.reduction_percent = 100 * (report.input_triangles - report.output_cad_faces) / report.input_triangles
    report.over_face_cap = report.output_cad_faces > opts.max_faces
    if report.over_face_cap:
        report.complexity_warning = (
            f'Estimated STEP complexity is {report.output_cad_faces:,} faces, '
            f'above the limit of {opts.max_faces:,}. A STEP this complex may use '
            'substantial memory and be slow to edit.'
        )
        if not allow_over_cap:
            raise ConversionError(report.complexity_warning)
    elif report.output_cad_faces >= 0.8 * min(opts.max_faces, Options.max_faces):
        report.complexity_warning = 'This face count may use substantial memory and be slow to edit.'
    if report.merged_regions == 0:
        raise ConversionError('No suitable planar regions found: conversion would only create '
                              'a triangulated STEP, so it was intentionally blocked.')
    return mesh, points, groups, report


def inspect(source: str | Path, opts: Options | None = None, *, allow_over_cap=False):
    """Run geometric preflight/complexity checks without constructing STEP."""
    opts = opts or Options()
    start = time.perf_counter()
    _, _, _, report = _prepare(Path(source), Path(source).with_suffix('.step'), opts,
                               allow_over_cap=allow_over_cap)
    report.elapsed_seconds = round(time.perf_counter() - start, 3)
    report.notes = 'Preflight only. STEP not created or topology-validated.'
    return report


def _validate_solid(shape, report, opts):
    if (shape.IsNull() or _count(shape, TopAbs_SOLID) != 1 or _count(shape, TopAbs_SHELL) != 1
            or not BRep_Tool.IsClosed_s(TopExp_Explorer(shape, TopAbs_SHELL).Current())
            or not BRepCheck_Analyzer(shape).IsValid()):
        raise ConversionError('OpenCascade reports an invalid or incomplete solid')
    if _count(shape, TopAbs_FACE) != report.output_cad_faces:
        raise ConversionError('The solid face count differs from the predicted STEP face count')
    mass = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, mass)
    volume = float(mass.Mass())
    drift = 100.0 * abs(volume - report.input_volume_mm3) / report.input_volume_mm3
    if not math.isfinite(volume) or volume <= 0:
        raise ConversionError('OpenCascade produced a solid without positive enclosed volume')
    if drift > opts.max_volume_change_percent:
        raise ConversionError(f'Volume drift is {drift:.5f}%; exceeds '
                              f'limit {opts.max_volume_change_percent:.5f}%. No output written.')
    return volume, drift


def convert(source: str | Path, destination: str | Path, opts: Options | None = None, *, expected_outputs=None):
    opts = opts or Options()
    source, destination = Path(source), Path(destination)
    start = time.perf_counter()
    try:
        validate_output_paths(source, destination)
        if expected_outputs is None:
            expected_outputs = output_snapshot(destination)
    except ValueError as exc:
        raise ConversionError(str(exc)) from exc
    mesh, points, groups, report = _prepare(source, destination, opts)
    used = np.zeros(report.input_triangles, dtype=bool)
    result_faces = []
    for region in groups:
        try:
            face = _merged_face(points, region)
        except Exception as exc:
            raise ConversionError(f'Planar face construction failed: {exc}') from exc
        result_faces.append(face)
        used[np.asarray(region.face_ids, dtype=int)] = True
    for indexes in mesh.faces[~used]:
        result_faces.append(_triangle_face(points, indexes))
    # A narrow sewing tolerance, not a broad repair/heal operation.
    shape = _build_solid(result_faces, sew_tol=1e-5)
    _validate_solid(shape, report, opts)
    output_dir = filesystem_path(destination.parent, reserve=40)
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.fff-', dir=output_dir) as staging, BytesIO() as payload:
        writer = STEPControl_Writer()
        if writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone:
            raise ConversionError('OpenCascade could not transfer the solid to STEP')
        # Use streams so only Python handles Unicode and long filesystem paths.
        status = writer.WriteStream(payload)
        if status != IFSelect_RetDone:
            raise ConversionError(f'STEP export failed, status {status}')
        named = name_step_product(payload.getvalue(), Path(source).stem)
        payload.seek(0)
        payload.truncate()
        payload.write(named)
        payload.seek(0)
        reader = STEPControl_Reader()
        if reader.ReadStream('flatface.step', payload) != IFSelect_RetDone or reader.TransferRoots() != 1:
            raise ConversionError('The staged STEP could not be read back as one solid')
        report.output_volume_mm3, report.volume_change_percent = _validate_solid(reader.OneShape(), report, opts)
        report.output_valid = True
        report.elapsed_seconds = round(time.perf_counter() - start, 3)
        report.notes = 'STEP verified by re-import. Geometry-only BRep without original sketches or feature history.'
        staged_step = Path(staging) / 'validated.step'
        payload.seek(0)
        with staged_step.open('wb') as out:
            shutil.copyfileobj(payload, out)
        publish_step(source, staged_step, destination, asdict(report), expected_outputs=expected_outputs)
    return report
