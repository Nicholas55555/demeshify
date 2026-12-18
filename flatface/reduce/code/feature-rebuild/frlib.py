"""Shared helpers of the feature-rebuild experiment (release/face-reduction/experiments/feature-rebuild).

Reading STEP and STL files, describing faces, distances between point sets and shapes, solids by cells.
Run everything with the project's .build-venv python and -I; STL paths come in as arguments (untrusted data).
"""
from __future__ import annotations

import hashlib
import json
import math
import struct
import sys
import time
from collections import Counter

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface, BRepAdaptor_Curve
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GeomAbs import (GeomAbs_BSplineSurface, GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere,
                         GeomAbs_Torus, GeomAbs_SurfaceOfRevolution, GeomAbs_SurfaceOfExtrusion,
                         GeomAbs_OffsetSurface, GeomAbs_BezierSurface, GeomAbs_Line, GeomAbs_Circle)
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID, TopAbs_VERTEX
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape, TopTools_ListOfShape

KINDS = {GeomAbs_Plane: 'plane', GeomAbs_Cylinder: 'cylinder', GeomAbs_Cone: 'cone', GeomAbs_Sphere: 'sphere',
         GeomAbs_Torus: 'torus', GeomAbs_BSplineSurface: 'bspline', GeomAbs_SurfaceOfRevolution: 'revolution',
         GeomAbs_SurfaceOfExtrusion: 'extrusion', GeomAbs_OffsetSurface: 'offset', GeomAbs_BezierSurface: 'bezier'}


# ----------------------------------------------------------------------------------------------- files

def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def read_step(path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise SystemExit('cannot read ' + str(path))
    reader.TransferRoots()
    return reader.OneShape()


def write_step(shape, path, name=None):
    from OCP.Interface import Interface_Static
    Interface_Static.SetCVal_s('write.step.schema', 'AP214IS')
    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    if writer.Write(str(path)) != IFSelect_RetDone:
        raise RuntimeError('STEP write failed: ' + str(path))
    if name:                                   # name the product after the part (the writer's default is a counter)
        text = open(path, encoding='latin-1').read()
        import re
        text = re.sub(r"PRODUCT\('Open CASCADE STEP translator [^']*','Open CASCADE STEP translator [^']*'",
                      "PRODUCT('%s','%s'" % (name, name), text)
        open(path, 'w', encoding='latin-1', newline='').write(text)


def read_stl(path):
    """(vertices (n,3) float64 from the file's float32 numbers, faces (m,3) int) with shared vertices merged exactly."""
    data = open(path, 'rb').read()
    triangles = None
    if len(data) >= 84:
        count = struct.unpack('<I', data[80:84])[0]
        if 84 + 50 * count == len(data):
            record = np.dtype([('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')])
            triangles = np.frombuffer(data, record, count, 84)['v'].astype(np.float64)
    if triangles is None:                      # ASCII
        numbers = []
        for line in data.decode('latin-1').splitlines():
            parts = line.split()
            if parts and parts[0] == 'vertex':
                numbers.append([float(np.float32(p)) for p in parts[1:4]])
        triangles = np.array(numbers, float).reshape(-1, 3, 3)
    flat = triangles.reshape(-1, 3)
    vertices, inverse = np.unique(flat, axis=0, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    keep = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    return vertices, faces[keep]


# ----------------------------------------------------------------------------------------- topology

def mapped(shape, kind):
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return found


def items(shape, kind):
    m = mapped(shape, kind)
    from OCP.TopAbs import TopAbs_WIRE
    cast = {TopAbs_FACE: TopoDS.Face_s, TopAbs_EDGE: TopoDS.Edge_s, TopAbs_VERTEX: TopoDS.Vertex_s,
            TopAbs_SOLID: TopoDS.Solid_s, TopAbs_SHELL: TopoDS.Shell_s, TopAbs_WIRE: TopoDS.Wire_s}[kind]
    return [cast(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


def shape_list(shapes):
    listing = TopTools_ListOfShape()
    for s in shapes:
        listing.Append(s)
    return listing


def list_items(listing):
    n = listing.Size()
    if n == 0:
        return []
    if n == 1:
        return [listing.First()]
    if n == 2:
        return [listing.First(), listing.Last()]
    return list(listing)


def edge_face_map(shape):
    ancestors = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, ancestors)
    return ancestors


def xyz(p):
    return np.array([p.X(), p.Y(), p.Z()])


def face_area(face):
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    return props.Mass(), xyz(props.CentreOfMass())


def volume(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def surface_info(face):
    """kind and parameters of a face's surface; 'outward' says whether the face normal points along the
    surface's own normal (True) or against it (face reversed)."""
    s = BRepAdaptor_Surface(face)
    kind = s.GetType()
    name = KINDS.get(kind, str(kind))
    rev = face.Orientation() == TopAbs_REVERSED
    info = {'kind': name, 'reversed': rev}
    if kind == GeomAbs_Plane:
        ax = s.Plane().Position()
        n = xyz(ax.Direction()) * (-1 if rev else 1)
        o = xyz(ax.Location())
        info.update(normal=n, offset=float(n @ o), origin=o)
    elif kind == GeomAbs_Cylinder:
        c = s.Cylinder()
        ax = c.Axis()
        direct = c.Direct()
        info.update(axis=xyz(ax.Direction()), point=xyz(ax.Location()), radius=c.Radius(),
                    hole=not (direct != rev))
    elif kind == GeomAbs_Cone:
        c = s.Cone()
        ax = c.Axis()
        info.update(axis=xyz(ax.Direction()), point=xyz(ax.Location()), apex=xyz(c.Apex()),
                    half_angle=c.SemiAngle(), ref_radius=c.RefRadius())
    elif kind == GeomAbs_Torus:
        t = s.Torus()
        ax = t.Axis()
        info.update(axis=xyz(ax.Direction()), point=xyz(ax.Location()), major=t.MajorRadius(), minor=t.MinorRadius())
    elif kind == GeomAbs_Sphere:
        sp = s.Sphere()
        info.update(centre=xyz(sp.Location()), radius=sp.Radius())
    return info


def describe_face(face):
    info = surface_info(face)
    area, centre = face_area(face)
    info.update(area=area, centre=centre, edges=len(items(face, TopAbs_EDGE)))
    return info


def jsonable(value):
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return [jsonable(v) for v in value.tolist()]
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    return value


# -------------------------------------------------------------------------------------- checks

def check(shape):
    """validity, solids, shells, faces, volume."""
    return {'valid': bool(BRepCheck_Analyzer(shape).IsValid()), 'solids': mapped(shape, TopAbs_SOLID).Extent(),
            'shells': mapped(shape, TopAbs_SHELL).Extent(), 'faces': mapped(shape, TopAbs_FACE).Extent(),
            'volume': volume(shape)}


def stated_gaps(shape, least=1e-6):
    count, worst = 0, 0.0
    for e in items(shape, TopAbs_EDGE):
        t = BRep_Tool.Tolerance_s(e)
        if t > least:
            count += 1
            worst = max(worst, t)
    return count, worst


def triangle_faces_left(shape):
    """planar faces with exactly three edges (STL triangles left as facets)."""
    n = 0
    for f in items(shape, TopAbs_FACE):
        if BRepAdaptor_Surface(f).GetType() == GeomAbs_Plane and len(items(f, TopAbs_EDGE)) == 3:
            n += 1
    return n


def kind_counts(shape):
    return dict(Counter(KINDS.get(BRepAdaptor_Surface(f).GetType(), 'other') for f in items(shape, TopAbs_FACE)))


def tessellate(shape, deflection=0.001, angular=0.1):
    """(points (n,3), triangles (m,3), face index per triangle) of a shape's faces."""
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopLoc import TopLoc_Location
    from OCP.BRepTools import BRepTools
    BRepTools.Clean_s(shape)
    BRepMesh_IncrementalMesh(shape, deflection, False, angular, True)
    pts, tris, owner = [], [], []
    base = 0
    for k, f in enumerate(items(shape, TopAbs_FACE)):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        n = tri.NbNodes()
        p = np.array([xyz(tri.Node(i).Transformed(trsf)) for i in range(1, n + 1)])
        t = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)]) - 1
        if f.Orientation() == TopAbs_REVERSED:
            t = t[:, [0, 2, 1]]
        pts.append(p)
        tris.append(t + base)
        owner.append(np.full(len(t), k))
        base += n
    BRepTools.Clean_s(shape)
    return np.vstack(pts), np.vstack(tris), np.concatenate(owner)


# --------------------------------------------------------------------- distances (points vs mesh)

class MeshLocator:
    """closest point on a triangle mesh (VTK's static cell locator): distance and triangle id per point."""

    def __init__(self, vertices, faces):
        from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
        from vtkmodules.vtkCommonCore import vtkPoints
        from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData, vtkStaticCellLocator
        pts = vtkPoints()
        pts.SetData(numpy_to_vtk(np.ascontiguousarray(vertices, dtype=np.float64), deep=True))
        cells = vtkCellArray()
        cells.SetData(3, numpy_to_vtkIdTypeArray(np.ascontiguousarray(faces, dtype=np.int64).ravel(), deep=True))
        self.poly = vtkPolyData()
        self.poly.SetPoints(pts)
        self.poly.SetPolys(cells)
        self.locator = vtkStaticCellLocator()
        self.locator.SetDataSet(self.poly)
        self.locator.BuildLocator()

    def query(self, points):
        from vtkmodules.vtkCommonCore import reference
        n = len(points)
        dist = np.empty(n)
        tid = np.empty(n, int)
        closest = np.empty((n, 3))
        c = [0.0, 0.0, 0.0]
        cell, sub, d2 = reference(0), reference(0), reference(0.0)
        for i, p in enumerate(np.asarray(points, float)):
            self.locator.FindClosestPoint(p.tolist(), c, cell, sub, d2)
            dist[i] = math.sqrt(float(d2))
            tid[i] = int(cell)
            closest[i] = c
        return dist, tid, closest


def points_to_mesh(points, vertices, faces):
    """Unsigned distance of points to a triangle mesh, and the nearest triangle."""
    d, tid, _ = MeshLocator(vertices, faces).query(points)
    return d, tid


def points_to_faces_exact(points, shape, deflection=0.0005, check_neighbours=True):
    """Exact distance from each point to the shape's boundary, by BRepExtrema on the nearest face (by a fine
    tessellation) and the faces next to it."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    p, t, owner = tessellate(shape, deflection, 0.05)
    faces = items(shape, TopAbs_FACE)
    fmap = mapped(shape, TopAbs_FACE)
    anc = edge_face_map(shape)
    neigh = [set() for _ in faces]
    for i in range(1, anc.Extent() + 1):
        fs = [fmap.FindIndex(f) - 1 for f in list_items(anc.FindFromIndex(i))]
        for a in fs:
            for b in fs:
                if a != b:
                    neigh[a].add(b)
    d0, tid = points_to_mesh(points, p, t)
    out = np.empty(len(points))
    which = np.empty(len(points), int)
    for i, (pt, k) in enumerate(zip(points, owner[tid])):
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, pt))).Vertex()
        cands = [k] + (sorted(neigh[k]) if check_neighbours else [])
        best, bk = 1e9, k
        for c in cands:
            dd = BRepExtrema_DistShapeShape(v, faces[c])
            if dd.IsDone():
                val = dd.Value()
                if val < best:
                    best, bk = val, c
        out[i] = best
        which[i] = bk
    return out, which


def assign_triangles(shape, vertices, faces, deflection=0.002, limit=0.05):
    """Which face of `shape` each STL triangle lies on: (face index per triangle (-1 if farther than `limit`),
    distance of its centroid to the shape's tessellation)."""
    p, t, owner = tessellate(shape, deflection, 0.05)
    centroids = vertices[faces].mean(axis=1)
    d, tid = points_to_mesh(centroids, p, t)
    which = owner[tid].copy()
    which[d > limit] = -1
    return which, d


def summary(d):
    d = np.asarray(d)
    return {'n': int(len(d)), 'max': float(d.max()), 'p95': float(np.percentile(d, 95)), 'p99': float(np.percentile(d, 99)),
            'median': float(np.median(d)), 'over_5um': int((d > 0.005).sum()), 'over_2um': int((d > 0.002).sum())}


# --------------------------------------------------------------------------------- winding number

WINDING_BYTES = 32e6        # (performance) winding_number's temporaries per chunk: about 205 bytes per point and triangle


def winding_number(vertices, faces, points, chunk=64):
    # (performance) at most `chunk` points at a time, fewer on a big mesh: 64 points against 014's 52,876 triangles
    # took 654 MB in each classify worker; each point's value is the same whatever the chunk
    chunk = max(1, min(int(chunk), int(WINDING_BYTES // (205 * max(len(faces), 1)))))
    tri = vertices[faces]
    out = np.empty(len(points))
    for s in range(0, len(points), chunk):
        P = np.asarray(points[s:s + chunk])[:, None, None, :]
        V = tri[None, :, :, :] - P                     # (k, m, 3, 3)
        a, b, c = V[:, :, 0], V[:, :, 1], V[:, :, 2]
        la, lb, lc = (np.linalg.norm(x, axis=-1) for x in (a, b, c))
        num = np.einsum('kmi,kmi->km', a, np.cross(b, c))
        den = (la * lb * lc + np.einsum('kmi,kmi->km', a, b) * lc + np.einsum('kmi,kmi->km', b, c) * la
               + np.einsum('kmi,kmi->km', c, a) * lb)
        out[s:s + chunk] = np.arctan2(num, den).sum(axis=1) / (2 * math.pi)
    return out



def face_curvature(face):
    """largest principal curvature over the face (sampled), 0 for planes."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.BRepTools import BRepTools
    s = BRepAdaptor_Surface(face)
    k = s.GetType()
    if k == GeomAbs_Plane:
        return 0.0
    if k == GeomAbs_Cylinder:
        return 1.0 / s.Cylinder().Radius()
    if k == GeomAbs_Sphere:
        return 1.0 / s.Sphere().Radius()
    if k == GeomAbs_Torus:
        return 1.0 / s.Torus().MinorRadius()
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    best = 0.0
    for fu in (0.1, 0.3, 0.5, 0.7, 0.9):
        for fv in (0.1, 0.3, 0.5, 0.7, 0.9):
            props = BRepLProp_SLProps(s, u0 + fu * (u1 - u0), v0 + fv * (v1 - v0), 2, 1e-9)
            if props.IsCurvatureDefined():
                best = max(best, abs(props.MaxCurvature()), abs(props.MinCurvature()))
    return best


def surface_misses(shape, vertices, triangles, tol=0.005):
    """points of a shape's faces farther from the STL than tol plus the chord sag the STL's triangles there can have
    on that face's curvature (kappa * L^2 / 8, L the nearest triangle's longest edge): (points, excess)."""
    p, t, owner = tessellate(shape, 0.002, 0.05)
    faces = items(shape, TopAbs_FACE)
    own = np.array([face_curvature(f) for f in faces])
    # a point on a face next to a curved face can lie outside the STL's inscribed chords of that face: allow the
    # largest curvature of the face and its neighbours
    fmap = mapped(shape, TopAbs_FACE)
    anc = edge_face_map(shape)
    kappa = own.copy()
    for i in range(1, anc.Extent() + 1):
        fs = [fmap.FindIndex(f) - 1 for f in list_items(anc.FindFromIndex(i))]
        if len(fs) == 2:
            a, b = fs
            kappa[a] = max(kappa[a], own[b])
            kappa[b] = max(kappa[b], own[a])
    centres = p[t].mean(axis=1)
    pts = np.vstack([p, centres])
    # owner per point: nodes take the owner of a triangle using them
    node_owner = np.zeros(len(p), int)
    node_owner[t.ravel()] = np.repeat(owner, 3)
    pown = np.concatenate([node_owner, owner])
    d, tid = points_to_mesh(pts, vertices, triangles)
    tri = vertices[triangles[tid]]
    L = np.max(np.stack([np.linalg.norm(tri[:, 0] - tri[:, 1], axis=1), np.linalg.norm(tri[:, 1] - tri[:, 2], axis=1),
                         np.linalg.norm(tri[:, 2] - tri[:, 0], axis=1)]), axis=0)
    allowed = tol + 1.1 * kappa[pown] * L ** 2 / 8.0
    excess = d - allowed
    return pts, d, excess


class Inside:
    """fast inside test against a closed triangle mesh: VTK's signed distance (C++, vectorised), its sign checked
    once against the exact winding number; points within `near` of the surface get the exact winding number."""

    def __init__(self, vertices, faces, near=0.01):
        from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
        from vtkmodules.vtkCommonCore import vtkPoints
        from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
        from vtkmodules.vtkFiltersCore import vtkImplicitPolyDataDistance
        self.vertices, self.faces, self.near = vertices, faces, near
        pts = vtkPoints()
        pts.SetData(numpy_to_vtk(np.ascontiguousarray(vertices, dtype=np.float64), deep=True))
        cells = vtkCellArray()
        cells.SetData(3, numpy_to_vtkIdTypeArray(np.ascontiguousarray(faces, dtype=np.int64).ravel(), deep=True))
        self.poly = vtkPolyData()
        self.poly.SetPoints(pts)
        self.poly.SetPolys(cells)
        self.function = vtkImplicitPolyDataDistance()
        self.function.SetInput(self.poly)
        lo, hi = vertices.min(axis=0), vertices.max(axis=0)
        rng = np.random.default_rng(3)
        probe = lo + rng.random((200, 3)) * (hi - lo)
        s = self.signed(probe)
        w = winding_number(vertices, faces, probe)
        ok = np.abs(s) > near
        agree = ((s[ok] < 0) == (w[ok] > 0.5)).mean() if ok.any() else 1.0
        self.flip = agree < 0.5
        self.agreement = max(agree, 1 - agree)

    def signed(self, points):
        from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
        from vtkmodules.vtkCommonCore import vtkDoubleArray
        out = vtkDoubleArray()
        self.function.FunctionValue(numpy_to_vtk(np.ascontiguousarray(points, dtype=np.float64), deep=True), out)
        return vtk_to_numpy(out).copy()

    def __call__(self, points):
        """winding-number-like values: 1 inside, 0 outside."""
        points = np.asarray(points, float)
        if not len(points):
            return np.zeros(0)
        s = self.signed(points)
        if self.flip:
            s = -s
        out = (s < 0).astype(float)
        close = np.abs(s) <= self.near
        if close.any():
            out[close] = winding_number(self.vertices, self.faces, points[close])
        return out


def log(*args):
    print(*args, flush=True)
