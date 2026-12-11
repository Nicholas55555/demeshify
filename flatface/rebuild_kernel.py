"""OpenCascade helpers and the referee for the prototype rebuild engine.

Two ideas live here. Cutting: a block of stock is split by whole simple surfaces (planes,
cylinders, cones, spheres, tori) into cells. Refereeing: the original STL decides what is
material (winding number at points inside each cell) and how far a rebuilt solid sits from it
(distances sampled in both directions).
"""
from __future__ import annotations

import math
from collections import Counter

import numpy as np
import trimesh

from . import native


# --------------------------------------------------------------------- the mesh

class unchanging:
    """While a rebuild works on a mesh it does not change it. trimesh, though, checks a mesh's data (it hashes the
    arrays) every time it hands out a cached property such as faces or face_normals: inside this block that check is
    put off, and the cached values are handed out as they are. With FLATFACE_CHECK_REUSE=1 the block makes sure,
    when it ends, that the mesh's data is what it was."""

    def __init__(self, mesh):
        cache = getattr(mesh, '_cache', None)
        self.cache = cache if cache is not None and hasattr(cache, '__enter__') else None
        self.mesh, self.before = mesh, None

    def __enter__(self):
        import os

        if self.cache is not None:
            if os.environ.get('FLATFACE_CHECK_REUSE') == '1':
                self.before = hash(self.mesh._data)
            self.cache.__enter__()
        return self.mesh

    def __exit__(self, *exc):
        if self.cache is not None:
            self.cache.__exit__(*exc)
            if self.before is not None and hash(self.mesh._data) != self.before:
                raise AssertionError('the mesh changed while its cached properties were trusted')
        return False


# --------------------------------------------------------------------- occupancy

def winding_number(triangles, points):
    """Generalised winding number: about 1 inside the solid, about 0 outside. No grid involved.

    With the compiled kernels the points are worked out there, side by side, each in this function's own order of
    operations (native/src/winding.rs), so the numbers are the same to the last bit."""
    kernels = native.kernels
    if kernels is not None and hasattr(kernels, 'winding_numbers') and len(points):
        return kernels.winding_numbers(np.ascontiguousarray(triangles, dtype=float),
                                       np.ascontiguousarray(np.asarray(points, dtype=float).reshape(-1, 3)))
    out = np.empty(len(points))
    for index, point in enumerate(points):
        a, b, c = (triangles[:, k] - point for k in range(3))
        la, lb, lc = (np.linalg.norm(v, axis=1) for v in (a, b, c))
        numerator = np.einsum('ij,ij->i', a, np.cross(b, c))
        denominator = (la * lb * lc + np.einsum('ij,ij->i', a, b) * lc
                       + np.einsum('ij,ij->i', b, c) * la + np.einsum('ij,ij->i', c, a) * lb)
        out[index] = np.arctan2(numerator, denominator).sum() / (2 * math.pi)
    return out


# ------------------------------------------------------------------------ cutting

def solids_of(shape):
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    explorer, solids = TopExp_Explorer(shape, TopAbs_SOLID), []
    while explorer.More():
        solids.append(TopoDS.Solid_s(explorer.Current()))
        explorer.Next()
    return solids


def shape_list(shapes):
    from OCP.TopTools import TopTools_ListOfShape

    listing = TopTools_ListOfShape()
    for shape in shapes:
        listing.Append(shape)
    return listing


def plane_face(normal, offset, centre, reach):
    """A square of the plane normal.x = offset, centred near `centre`, reaching `reach` each way."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

    on_plane = centre + (offset - normal @ centre) * normal
    surface = gp_Pln(gp_Pnt(*map(float, on_plane)), gp_Dir(*map(float, normal)))
    return BRepBuilderAPI_MakeFace(surface, -reach, reach, -reach, reach).Face()


def tool_faces(planes, cylinders, centre, reach):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Ax3, gp_Cylinder, gp_Dir, gp_Pnt

    faces = [plane_face(plane['normal'], plane['offset'], centre, reach) for plane in planes]
    for cylinder in cylinders:
        on_axis = cylinder.point + ((centre - cylinder.point) @ cylinder.axis) * cylinder.axis
        placement = gp_Ax3(gp_Pnt(*map(float, on_axis)), gp_Dir(*map(float, cylinder.axis)))
        faces.append(BRepBuilderAPI_MakeFace(gp_Cylinder(placement, float(cylinder.radius)),
                                             0.0, 2 * math.pi, -reach, reach).Face())
    return faces


def cut_into_cells(stock, faces):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter

    splitter = BRepAlgoAPI_Splitter()
    splitter.SetArguments(shape_list([stock]))
    splitter.SetTools(shape_list(faces))
    splitter.SetNonDestructive(True)
    splitter.SetRunParallel(True)
    splitter.Build()
    if not splitter.IsDone() or splitter.Shape().IsNull():
        raise RuntimeError('The kernel could not cut the stock with these surfaces.')
    return solids_of(splitter.Shape())


def _is_inside(solid, point):
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN

    return BRepClass3d_SolidClassifier(solid, gp_Pnt(*map(float, point)), 1e-7).State() == TopAbs_IN


def interior_points(solid, wanted=6):
    """Points well inside a cell: a half to a tenth of its thickness away from its walls."""
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepTools import BRepTools
    from OCP.GProp import GProp_GProps

    volume, surface = GProp_GProps(), GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, volume)
    BRepGProp.SurfaceProperties_s(solid, surface)
    if surface.Mass() <= 0 or volume.Mass() <= 0:
        return [], float(volume.Mass()), 0.0
    thickness = volume.Mass() / surface.Mass()
    points = []
    centroid = volume.CentreOfMass()
    centroid = np.array([centroid.X(), centroid.Y(), centroid.Z()])
    if _is_inside(solid, centroid):
        points.append(centroid)
    try:
        vertices, triangles = triangulate(solid, max(thickness * 0.2, 1e-3), 0.3)
    finally:
        BRepTools.Clean_s(solid)                     # leave the cell without stored triangles (see tessellate)
    if not len(triangles):
        return points, float(volume.Mass()), thickness
    corners = vertices[triangles]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    areas = np.linalg.norm(normals, axis=1)
    for index in np.argsort(-areas)[:60]:
        if areas[index] < 1e-12 or len(points) >= wanted:
            break
        normal, middle = normals[index] / areas[index], corners[index].mean(axis=0)
        for depth in (0.5, 0.25, 0.1):
            hit = next((middle + side * depth * thickness * normal for side in (-1, 1)
                        if _is_inside(solid, middle + side * depth * thickness * normal)), None)
            if hit is not None:
                points.append(hit)
                break
    return points, float(volume.Mass()), thickness


def self_check(shape):
    """The kernel's check of a solid for faces, edges and vertices that meet where they are not joined, and for
    edges too short for their tolerances. Run on all threads: the same check, about twice as fast on a large solid."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Check

    check = BRepAlgoAPI_Check()
    check.SetData(shape, True, True)
    check.SetRunParallel(True)
    check.Perform()
    return check


# How many times something may have changed, in place, a solid it was given: the destructive fuses below, and the STEP
# writer (rebuild._unchecked_step_bytes). Whoever keeps what it measured of a solid measures it again once this moves.
in_place_changes = [0]


def fuse_and_unify(pieces, fuzzy=0.0):
    """Fuse solids and merge faces that lie on one surface.

    `fuzzy` lets pieces meet when their shared surfaces were defined twice and differ by rounding,
    as happens where a locally carved cell meets the body it is set back into.
    """
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse

    shape = pieces[0]
    if len(pieces) > 1:
        fuse = BRepAlgoAPI_Fuse()
        fuse.SetArguments(shape_list(pieces[:1]))
        fuse.SetTools(shape_list(pieces[1:]))
        fuse.SetNonDestructive(True)      # otherwise the kernel may loosen the tolerances of the pieces themselves
        fuse.SetRunParallel(True)
        if fuzzy:
            fuse.SetFuzzyValue(fuzzy)
        fuse.Build()
        if fuse.IsDone() and not fuse.Shape().IsNull():
            shape = fuse.Shape()
        else:                         # all at once failed: join the pieces one at a time instead
            in_place_changes[0] += 1  # these fuses run destructive: they may loosen tolerances inside the pieces
            for piece in pieces[1:]:
                step = BRepAlgoAPI_Fuse(shape, piece)
                if not step.IsDone() or step.Shape().IsNull():
                    raise RuntimeError('The kernel could not fuse the pieces, together or one at a time.')
                shape = step.Shape()
    return merge_faces(shape)


def _subshapes(shape, kind):
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return [found.FindKey(index) for index in range(1, found.Extent() + 1)]


def occ_items(listing):
    """The items of an OpenCascade list, in order.

    Python's own iteration over such a list costs most of a millisecond even for one item (in OCP's binding),
    while reading its ends takes microseconds; the lists read here nearly always hold one or two items.
    """
    count = listing.Size()
    if count == 0:
        return []
    if count == 1:
        return [listing.First()]
    if count == 2:
        return [listing.First(), listing.Last()]
    return list(listing)


def triangulate(shape, tolerance, angular):
    """The shape's faces as triangles, (points, triangles), exactly as CadQuery's Shape.tessellate gives them.

    CadQuery meshes on one thread and reads each triangle through OCP's iteration over a face's triangle array,
    which costs about a tenth of a millisecond a triangle. Here the kernel meshes on several threads, which gives the
    same triangles, and they are read by index. The triangles stay stored in the shape: the caller removes them.
    """
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    if not BRepTools.Triangulation_s(shape, tolerance):
        BRepMesh_IncrementalMesh(shape, tolerance, True, angular, True)
    points, triangles, offset = [], [], 0
    for face in _subshapes(shape, TopAbs_FACE):
        face = TopoDS.Face_s(face)
        location = TopLoc_Location()
        poly = BRep_Tool.Triangulation_s(face, location)
        if poly is None:
            continue
        transform = location.Transformation()
        count = poly.NbNodes()
        points.extend((p.X(), p.Y(), p.Z()) for p in (poly.Node(i).Transformed(transform) for i in range(1, count + 1)))
        reverse = face.Orientation() == TopAbs_REVERSED
        for index in range(1, poly.NbTriangles() + 1):
            a, b, c = poly.Triangle(index).Get()
            triangles.append((a + offset - 1, c + offset - 1, b + offset - 1) if reverse else
                             (a + offset - 1, b + offset - 1, c + offset - 1))
        offset += count
    return np.asarray(points, dtype=float).reshape(-1, 3), np.asarray(triangles, dtype=int).reshape(-1, 3)


def merge_faces(shape, rounds=6, kept=()):
    """Merge neighbouring faces that lie on one surface. Edges are joined too, except at the vertices in `kept`.

    Kernel-default tolerances on purpose: loosening them to merge faces across a repair seam made
    the edge-joining step fail or return invalid solids on several real parts.

    The kernel's merge sometimes produces a face that its own check then rejects (seen on real
    parts as one unorientable face among hundreds). Such a face is given back its original pieces,
    by keeping the edges between them, and the merge is run again. If that does not settle, the
    unmerged shape is returned: more faces, but sound.

    The merge works on a copy. It has been seen to alter the faces it is given, where it joins the
    pieces of a circle that is drawn in several edges, and a shape handed in here is often still
    needed as it was: the pieces a splice cuts out of a solid share their faces with that solid.
    """
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_NoError
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopTools import TopTools_MapOfShape

    untouched, copier = shape, BRepBuilderAPI_Copy(shape, False, False)
    shape = copier.Shape()
    keep, kept_any = TopTools_MapOfShape(), False
    for part in kept:
        kept_any = keep.Add(copier.ModifiedShape(part)) or kept_any
    for _ in range(rounds):
        unify = ShapeUpgrade_UnifySameDomain(shape, True, True, False)
        if kept_any:
            unify.KeepShapes(keep)
        unify.Build()
        merged = unify.Shape()
        analyzer = BRepCheck_Analyzer(merged, True, True)          # in parallel: the same verdicts, sooner
        if analyzer.IsValid():
            return merged
        rejected = TopTools_MapOfShape()                           # holds a face as IsSame does
        for face in _subshapes(merged, TopAbs_FACE):
            result = analyzer.Result(face)
            if result is not None and any(status != BRepCheck_NoError for status in occ_items(result.Status())):
                rejected.Add(face)
        history, added = unify.History(), False
        for original in _subshapes(shape, TopAbs_FACE):
            if any(rejected.Contains(image) for image in occ_items(history.Modified(original))):
                for edge in _subshapes(original, TopAbs_EDGE):
                    added = keep.Add(edge) or added
        if not added:
            break
        kept_any = True
    return untouched


def face_kinds(shape):
    """How many faces of each kind of surface the shape has, the kinds in the order they first appear.

    The same as cadquery's `Counter(face.geomType().lower() for face in cq.Shape.cast(shape).Faces())`, without
    importing cadquery (1.6-1.8 s of CPU in each process that checks a result): its Faces() lists the faces of
    TopExp.MapShapes in map order, and geomType() names each one from BRepAdaptor_Surface(face).GetType().
    """
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import (GeomAbs_BezierSurface, GeomAbs_BSplineSurface, GeomAbs_Cone, GeomAbs_Cylinder,
                             GeomAbs_OffsetSurface, GeomAbs_OtherSurface, GeomAbs_Plane, GeomAbs_Sphere,
                             GeomAbs_SurfaceOfExtrusion, GeomAbs_SurfaceOfRevolution, GeomAbs_Torus)
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    if shape.IsNull():
        raise ValueError('Null TopoDS_Shape object')
    names = {GeomAbs_Plane: 'plane', GeomAbs_Cylinder: 'cylinder', GeomAbs_Cone: 'cone', GeomAbs_Sphere: 'sphere',
             GeomAbs_Torus: 'torus', GeomAbs_BezierSurface: 'bezier', GeomAbs_BSplineSurface: 'bspline',
             GeomAbs_SurfaceOfRevolution: 'revolution', GeomAbs_SurfaceOfExtrusion: 'extrusion',
             GeomAbs_OffsetSurface: 'offset', GeomAbs_OtherSurface: 'other'}
    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    return Counter(names[BRepAdaptor_Surface(TopoDS.Face_s(faces.FindKey(index))).GetType()]
                   for index in range(1, faces.Extent() + 1))


def stated_gaps(shape, least=1e-6):
    """What the edges of a shape that state a gap leave open: (the sum of each such edge's length times its tolerance,
    the largest such tolerance). Only edges whose tolerance is above `least` count.

    A face drawn whole up to the straight edges of facets is bounded, on its surface, by curves that lie as far off
    those edges as the edges state. A program that reads the STEP works those curves out again within that, so the
    volume and the bounds of the solid it finds can differ from the ones measured before by as much as this.
    """
    from OCP.BRep import BRep_Tool
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS

    slack, widest = 0.0, 0.0
    for item in _subshapes(shape, TopAbs_EDGE):
        edge = TopoDS.Edge_s(item)
        tolerance = BRep_Tool.Tolerance_s(edge)
        if tolerance > least:
            properties = GProp_GProps()
            BRepGProp.LinearProperties_s(edge, properties)
            slack += properties.Mass() * tolerance
            widest = max(widest, tolerance)
    return slack, widest


# ---------------------------------------------------------------------- refereeing

class Target:
    """A triangle surface that reports how far points are from it.

    With the compiled kernels the distances come from a bounding-volume tree queried on every thread (within
    1e-12 mm of VTK's); without them, from VTK's vtkImplicitPolyDataDistance.
    """

    def __init__(self, vertices, faces):
        self.compiled = None
        if native.kernels is not None:
            self.compiled = native.kernels.Surface(np.ascontiguousarray(vertices, dtype=np.float64),
                                                   np.ascontiguousarray(faces, dtype=np.int64))
            return
        from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
        from vtkmodules.vtkCommonCore import vtkPoints
        from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
        from vtkmodules.vtkFiltersCore import vtkImplicitPolyDataDistance

        points = vtkPoints()
        points.SetData(numpy_to_vtk(np.ascontiguousarray(vertices, dtype=np.float64), deep=True))
        cells = vtkCellArray()
        cells.SetData(3, numpy_to_vtkIdTypeArray(np.ascontiguousarray(faces, dtype=np.int64).ravel(), deep=True))
        self.surface = vtkPolyData()
        self.surface.SetPoints(points)
        self.surface.SetPolys(cells)
        self.function = vtkImplicitPolyDataDistance()
        self.function.SetInput(self.surface)

    def distance(self, samples):
        from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
        from vtkmodules.vtkCommonCore import vtkDoubleArray

        if not len(samples):
            return np.empty(0)
        if self.compiled is not None:
            return self.compiled.distance(np.ascontiguousarray(samples, dtype=np.float64))
        out = vtkDoubleArray()
        self.function.FunctionValue(numpy_to_vtk(np.ascontiguousarray(samples, dtype=np.float64), deep=True), out)
        return np.abs(vtk_to_numpy(out))


def tessellate(shape, tolerance=0.01):
    """Triangles covering a solid's faces, for measuring. The solid is left as it was.

    The kernel stores triangles inside the shape, and its validity check then also judges those
    triangles: a sound solid with one face the mesher could not handle is reported invalid. So the
    stored triangles are removed again, and the number of faces that got none is passed on in
    `metadata['unmeshed_faces']`: a surface that could not be triangulated was not measured.
    """
    from OCP.BRep import BRep_Tool
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    try:
        vertices, triangles = triangulate(shape, tolerance, 0.08)
        unmeshed = sum(1 for face in _subshapes(shape, TopAbs_FACE)
                       if BRep_Tool.Triangulation_s(TopoDS.Face_s(face), TopLoc_Location()) is None)
    finally:
        BRepTools.Clean_s(shape)
    if not len(triangles):
        raise RuntimeError('The rebuilt solid has no surface to compare.')
    points, inverse = np.unique(vertices, axis=0, return_inverse=True)
    mesh = trimesh.Trimesh(vertices=points, faces=inverse.ravel()[triangles], process=False)
    mesh.update_faces(mesh.area_faces > 0)
    mesh.metadata['unmeshed_faces'] = int(unmeshed)
    return mesh


def surface_samples(mesh, spacing):
    """Corners and centres of every triangle, plus a lattice across each triangle wider than the spacing.

    A big flat face is two triangles; without the lattice a hole missing from it would go unseen.
    """
    triangles = mesh.vertices[mesh.faces]
    lengths = np.linalg.norm(np.roll(triangles, -1, axis=1) - triangles, axis=2)        # edge k runs from corner k
    first = np.argmax(lengths, axis=1)
    rows = np.arange(len(triangles))
    a, b, c = triangles[rows, first], triangles[rows, (first + 1) % 3], triangles[rows, (first + 2) % 3]
    longest = lengths[rows, first]
    height = 2 * mesh.area_faces / np.maximum(longest, 1e-12)
    along = np.minimum(np.ceil(longest / spacing).astype(int), 400)
    across = np.minimum(np.ceil(height / spacing).astype(int), 400)
    points = [mesh.vertices[np.unique(mesh.faces)], triangles.mean(axis=1)]
    for count_along, count_across in {(int(m), int(n)) for m, n in zip(along, across) if m > 1 or n > 1}:
        chosen = (along == count_along) & (across == count_across)
        t = (np.arange(count_along) + 0.5) / count_along            # along the longest edge
        s = (np.arange(count_across) + 0.5) / (count_across + 1)     # towards the opposite corner
        tt, ss = np.meshgrid(t, s, indexing='ij')
        tt, ss = tt.ravel(), ss.ravel()
        base = a[chosen][:, None, :] + tt[None, :, None] * (b[chosen] - a[chosen])[:, None, :]
        points.append((base + ss[None, :, None] * (c[chosen][:, None, :] - base)).reshape(-1, 3))
    return np.vstack(points)


def thread_stand_in_samples(cylinder, spacing):
    """Points on the plain cylinder that stands in for a thread, kept clear of its two ends.

    The thread's own triangles are left out of the comparison, so these points are what proves the
    rebuilt solid really has a bore (or a shank) where the thread was.
    """
    from .rebuild_recognise import frame

    low, high = cylinder.thread['along']
    inset = min(max(cylinder.thread.get('pitch', 0.0), spacing), 0.25 * (high - low))
    stations = np.linspace(low + inset, high - inset,
                           max(3, int(math.ceil((high - low - 2 * inset) / spacing)) + 1))
    around = max(12, int(math.ceil(2 * math.pi * cylinder.radius / spacing)))
    angles = np.linspace(0, 2 * math.pi, around, endpoint=False)
    u, v = frame(cylinder.axis)
    ring = cylinder.radius * (np.outer(np.cos(angles), u) + np.outer(np.sin(angles), v))
    return (cylinder.point + stations[:, None, None] * cylinder.axis + ring[None, :, :]).reshape(-1, 3)


def compare(mesh, shape, found, max_deviation, stl_target=None):
    """Distances between the STL and a rebuilt solid, sampled on both.

    Thread flanks are left out on purpose, and so is whatever the rebuilt solid has inside a thread's
    envelope. In their place the plain cylinder that stands in for each thread is sampled and must
    be found in the rebuilt solid.
    """
    rebuilt = tessellate(shape, min(0.01, 0.1 * max_deviation))
    stl_target = stl_target or Target(mesh.vertices, mesh.faces)
    size = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
    spacing = max(0.25, 0.006 * size, math.sqrt(float(mesh.area) / 250_000))
    plain = ~found['threaded']
    source = mesh if plain.all() else trimesh.Trimesh(vertices=mesh.vertices, faces=mesh.faces[plain], process=False)
    from_stl = surface_samples(source, spacing)
    stand_ins = [thread_stand_in_samples(cylinder, spacing) for cylinder in found['cylinders']
                 if cylinder.thread is not None]
    if stand_ins:
        from_stl = np.vstack([from_stl, *stand_ins])
    from_rebuilt = surface_samples(rebuilt, spacing)
    for cylinder in found['cylinders']:
        thread = cylinder.thread
        if thread is None:
            continue
        offset = from_rebuilt - cylinder.point
        along = offset @ cylinder.axis
        away = np.linalg.norm(offset - np.outer(along, cylinder.axis), axis=1)
        inside = ((away <= thread['outer_radius'] + 0.05) & (along >= thread['along'][0] - 0.05)
                  & (along <= thread['along'][1] + 0.05))
        from_rebuilt = from_rebuilt[~inside]
    return {'stl_points': from_stl, 'stl_distance': Target(rebuilt.vertices, rebuilt.faces).distance(from_stl),
            'rebuilt_points': from_rebuilt, 'rebuilt_distance': stl_target.distance(from_rebuilt),
            'stl_target': stl_target, 'unmeshed_faces': rebuilt.metadata.get('unmeshed_faces', 0)}


def deviation_of(picture):
    """Largest sampled distance, either way, between the STL and the rebuilt solid."""
    return max(float(picture['stl_distance'].max(initial=0)), float(picture['rebuilt_distance'].max(initial=0)))


def distance_summary(picture):
    def numbers(values):
        if not len(values):
            return {'samples': 0, 'max_mm': 0.0, 'p95_mm': 0.0, 'p99_mm': 0.0}
        return {'samples': int(len(values)), 'max_mm': round(float(values.max()), 5),
                'p95_mm': round(float(np.percentile(values, 95)), 5),
                'p99_mm': round(float(np.percentile(values, 99)), 5)}

    return {'source_to_output': numbers(picture['stl_distance']), 'output_to_source': numbers(picture['rebuilt_distance'])}
