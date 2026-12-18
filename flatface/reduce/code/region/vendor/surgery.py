"""B-rep surgery: new edges with pcurves on both faces, neighbours' wires rebuilt around them, the solid reassembled.

Nothing here approximates: edge tolerances are measured (largest distance between the 3D curve and each pcurve's
image) and written as they are.
"""
import numpy as np
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.Geom2d import Geom2d_BSplineCurve
from OCP.GProp import GProp_GProps
from OCP.TColgp import TColgp_Array1OfPnt2d
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED, TopAbs_SHELL
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Edge, TopoDS_Face, TopoDS_Shell, TopoDS_Solid, TopoDS_Vertex, TopoDS_Wire
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape
from OCP.gp import gp_Pnt, gp_Pnt2d

B = BRep_Builder()
MIN_TOL = 1e-7


def xyz(p):
    return np.array([p.X(), p.Y(), p.Z()])


def face_surface(face):
    """(Geom_Surface handle stored in the face, its location)."""
    loc = TopLoc_Location()
    s = BRep_Tool.Surface_s(face, loc)
    return s, loc


def line2d(a, b, t0, t1):
    """Degree-1 2D B-spline from a (at t0) to b (at t1)."""
    P = TColgp_Array1OfPnt2d(1, 2)
    P.SetValue(1, gp_Pnt2d(float(a[0]), float(a[1])))
    P.SetValue(2, gp_Pnt2d(float(b[0]), float(b[1])))
    K = TColStd_Array1OfReal(1, 2)
    K.SetValue(1, float(t0))
    K.SetValue(2, float(t1))
    M = TColStd_Array1OfInteger(1, 2)
    M.SetValue(1, 2)
    M.SetValue(2, 2)
    return Geom2d_BSplineCurve(P, K, M, 1)


def make_vertex(point, tol=MIN_TOL):
    v = TopoDS_Vertex()
    B.MakeVertex(v, gp_Pnt(*map(float, point)), tol)
    return v


def make_edge(c3d, t0, t1, v_start, v_end, pcurves, samples=200):
    """Edge on c3d over [t0, t1] between the given vertices, with pcurves [(face_or_(surface, loc), c2d)].
    Returns (edge, measured tolerance)."""
    e = TopoDS_Edge()
    B.MakeEdge(e, c3d, MIN_TOL)
    B.Add(e, v_start.Oriented(TopAbs_FORWARD))
    B.Add(e, v_end.Oriented(TopAbs_REVERSED))
    B.Range(e, float(t0), float(t1))
    ts = np.linspace(t0, t1, samples + 1)
    c = np.array([xyz(c3d.Value(float(t))) for t in ts])
    dev = 0.0
    for target, c2d in pcurves:
        if isinstance(target, TopoDS_Face):
            s, loc = face_surface(target)
        else:
            s, loc = target
        B.UpdateEdge(e, c2d, s, loc, MIN_TOL)
        trsf = loc.Transformation()
        img = []
        for t in ts:
            q = c2d.Value(float(t))
            p = s.Value(q.X(), q.Y()).Transformed(trsf)
            img.append(xyz(p))
        dev = max(dev, float(np.linalg.norm(np.array(img) - c, axis=1).max()))
    # the ends against the vertices
    for v, t in ((v_start, t0), (v_end, t1)):
        dev_v = float(np.linalg.norm(xyz(BRep_Tool.Pnt_s(v)) - xyz(c3d.Value(float(t)))))
        if dev_v > BRep_Tool.Tolerance_s(v):
            B.UpdateVertex(v, dev_v * 1.01)
    tol = max(MIN_TOL, dev * 1.01)
    B.UpdateEdge(e, tol)
    B.SameParameter(e, True)
    B.SameRange(e, True)
    for v in (v_start, v_end):
        if BRep_Tool.Tolerance_s(v) < tol:
            B.UpdateVertex(v, tol)
    return e, dev


def add_pcurve(edge, face_or_surface, c2d):
    if isinstance(face_or_surface, TopoDS_Face):
        s, loc = face_surface(face_or_surface)
    else:
        s, loc = face_or_surface
    B.UpdateEdge(edge, c2d, s, loc, BRep_Tool.Tolerance_s(edge))


def wire_of(oriented_edges):
    w = TopoDS_Wire()
    B.MakeWire(w)
    for e in oriented_edges:
        B.Add(w, e)
    w.Closed(True)
    return w


def face_on(surface, loc, wires, orientation, tol=MIN_TOL):
    f = TopoDS_Face()
    B.MakeFace(f, surface, loc, tol)
    for w in wires:
        B.Add(f, w)
    B.NaturalRestriction(f, False)
    return TopoDS.Face_s(f.Oriented(orientation))


def oriented_start_vertex(index, ei, ori):
    """Index of the vertex where an edge used with orientation `ori` starts."""
    a, b = index.edge_ends[ei]
    return a if int(ori) == int(TopAbs_FORWARD) else b


def retrim_face(index, fi, replacements):
    """Rebuild face fi with runs of its edges replaced. `replacements` maps a frozenset of old edge indices (one run,
    consecutive in the wire) to a callable (first old edge index, vertex where the face's FORWARD traversal enters
    the run) -> list of oriented new edges for that traversal. The face is rebuilt FORWARD on the same surface and
    location (so the old edges' pcurves stay valid) and given the old face's orientation."""
    face = index.face(fi)
    surface, loc = face_surface(face)
    in_run = {}
    for key in replacements:
        for ei in key:
            in_run[ei] = key
    new_wires = []
    for wire in index.ordered_wires(fi, forward=True):
        n = len(wire)
        plain = [k for k, (ei, _) in enumerate(wire) if ei not in in_run]
        if plain:
            start = plain[0]
        else:
            start = next((k for k in range(n) if in_run[wire[k][0]] != in_run[wire[k - 1][0]]), 0)
        seq = [wire[(start + k) % n] for k in range(n)]
        out = []
        k = 0
        while k < n:
            ei, ori = seq[k]
            if ei in in_run:
                key = in_run[ei]
                j = k
                while j < n and seq[j][0] in in_run and in_run[seq[j][0]] == key:
                    j += 1
                out += replacements[key](ei, oriented_start_vertex(index, ei, ori))
                k = j
            else:
                out.append(index.edge(ei).Oriented(ori))
                k += 1
        new_wires.append(wire_of(out))
    return face_on(surface, loc, new_wires, face.Orientation())


def assemble(index, removed, replaced, added, added_shell=None):
    """New shape: the old faces without `removed` (face indices), with `replaced` {face index: new face}, plus
    `added` (new faces; added_shell gives each one's shell index). One solid per original shell; a compound when
    there are several."""
    n_shells = max(1, index.shells.Extent())
    shells = []
    for _ in range(n_shells):
        sh = TopoDS_Shell()
        B.MakeShell(sh)
        shells.append(sh)
    for fi in range(index.nf):
        if fi in removed:
            continue
        B.Add(shells[index.face_shell[fi]], replaced.get(fi, index.face(fi)))
    for k, f in enumerate(added):
        B.Add(shells[0 if added_shell is None else added_shell[k]], f)
    solids = []
    for sh in shells:
        sh.Closed(True)
        solid = TopoDS_Solid()
        B.MakeSolid(solid)
        B.Add(solid, sh)
        solids.append(solid)
    if len(solids) == 1:
        return solids[0]
    comp = TopoDS_Compound()
    B.MakeCompound(comp)
    for s in solids:
        B.Add(comp, s)
    return comp


def face_volume(face, about, deflection=2e-4):
    """Signed volume of the cone from point `about` to the face as it sits in its shell: the sum of tetrahedra over a
    fine triangulation of the face (exact for planar faces). Summed over a closed shell it is the solid's volume
    whatever the point, so the difference between two sets of faces with the same boundary is the volume between
    them."""
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    BRepMesh_IncrementalMesh(face, deflection, False, 0.2, False)
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None:
        return 0.0
    trsf = loc.Transformation()
    n = tri.NbNodes()
    P = np.array([xyz(tri.Node(k).Transformed(trsf)) for k in range(1, n + 1)]) - np.asarray(about, float)
    T = np.array([tri.Triangle(k).Get() for k in range(1, tri.NbTriangles() + 1)]) - 1
    if face.Orientation() == TopAbs_REVERSED:
        T = T[:, [0, 2, 1]]
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    return float(np.einsum('ij,ij->i', a, np.cross(b, c)).sum() / 6.0)


def check(shape):
    """(valid, closed, free edges, volume)."""
    valid = BRepCheck_Analyzer(shape).IsValid()
    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, e2f)
    bad = 0
    for i in range(1, e2f.Extent() + 1):
        e = TopoDS.Edge_s(e2f.FindKey(i))
        if BRep_Tool.Degenerated_s(e):
            continue
        faces = TopTools_IndexedMapOfShape()
        for f in e2f.FindFromIndex(i):
            faces.Add(f)
        # a seam edge belongs to one face twice
        if faces.Extent() != 2 and not (faces.Extent() == 1 and BRep_Tool.IsClosed_s(e, TopoDS.Face_s(faces.FindKey(1)))):
            bad += 1
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return valid, bad == 0, bad, props.Mass()


def check_details(shape, limit=20):
    """Sub-shapes BRepCheck finds faulty, with their status names."""
    from OCP.BRepCheck import BRepCheck_ListOfStatus
    from OCP.TopAbs import TopAbs_VERTEX, TopAbs_WIRE, TopAbs_SHELL, TopAbs_SOLID
    an = BRepCheck_Analyzer(shape)
    out = []
    for kind in (TopAbs_VERTEX, TopAbs_EDGE, TopAbs_WIRE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID):
        exp = TopExp_Explorer(shape, kind)
        seen = TopTools_IndexedMapOfShape()
        while exp.More():
            s = exp.Current()
            exp.Next()
            if seen.Contains(s):
                continue
            seen.Add(s)
            res = an.Result(s)
            if res is None:
                continue
            st = [str(x).split('.')[-1] for x in res.Status() if 'NoError' not in str(x)]
            if st:
                out.append((str(kind).split('.')[-1], st, s))
                if len(out) >= limit:
                    return out
    return out


def measure_edge(edge, surfaces, samples=200):
    """Largest distance between an edge's 3D curve and the image of its pcurve on each given (surface, location)."""
    c3d, a, b = BRep_Tool.Curve_s(edge, 0.0, 0.0), None, None
    first, last = BRep_Tool.Range_s(edge)
    ts = np.linspace(first, last, samples + 1)
    c = np.array([xyz(c3d.Value(float(t))) for t in ts])
    dev = 0.0
    for s, loc in surfaces:
        pc = BRep_Tool.CurveOnSurface_s(edge, s, loc, 0.0, 0.0)
        if pc is None:
            continue
        trsf = loc.Transformation()
        img = []
        for t in ts:
            q = pc.Value(float(t))
            img.append(xyz(s.Value(q.X(), q.Y()).Transformed(trsf)))
        dev = max(dev, float(np.linalg.norm(np.array(img) - c, axis=1).max()))
    return dev
