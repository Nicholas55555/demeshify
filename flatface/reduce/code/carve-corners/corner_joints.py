"""Fillets and chamfers OpenCascade will not build (the feature route's class C), built as explicit cutters: one per
edge, trimmed against its neighbours, cut from the solid (fused, for concave edges).

Why: BRepFilletAPI_MakeFillet fails where a chain of equal-radius fillets turns a sharp corner whose third edge stays
sharp (017's R 1.25 slot rim: 18 edges, 45 degree chamfer corners; all at once "failed contours 12, faulty contours
2", and 14 of 18 edges fail even alone, each at a corner vertex), and at the ends of single edges or short tangent
chains (018's R3, R4, C1: "faulty vertices"). In the design two fillets meet at such a corner in a mitre: cylinders
of equal radius whose axes cross meet in a planar ellipse, in the plane that bisects them.

apply_chain(shape, feature, edges, surfs, report=None, stl_distance=None) -> (shape or None, built edges, outcome),
as the feature route's refillet.apply returns. `edges`: refillet.find_edges' records (edge, pair, faces,
face_shapes, points, length); `surfs`: the design list (a chamfer's first distance goes on the face of the pair's
first surface, as refillet does). For each edge whose kind is supported:
- a line between two planes: the cutter is the cross-section (the edge point, the two tangent points and the arc
  between them; a chamfer's triangle) swept along the edge, extended past both ends;
- a circle between a plane and a cylinder whose axis is the circle's (a wall standing square on a face): the
  fillet is a torus (a chamfer a cone); the cutter is the cross-section revolved about that axis over the arc;
- a line between a plane and a cylinder (or two cylinders) parallel to it (fillets only): the cross-section is
  solved in the plane across the line (the ball's centre R from both, on the material side for a convex edge).
At a vertex two edges of the chain share, each cutter is cut back to its own side of a plane through the vertex:
the plane square to the edges where they are tangent there, else the plane that bisects them and holds the normal
of the face both edges lie on (the mitre). At a vertex no other edge of the chain reaches, the cutter runs on past
the vertex into air for up to RUN_ON x the blend's size, as far as probes inside its section find air (the blend
runs out into air), and is cut back square at the vertex where material lies just past it.
The cutters of convex edges are fused and cut from the solid; those of concave edges are fused and added.

stl_distance (points -> distances to the STL): with it, an edge is built only where the STL lies on its blend (the
blend's middle on the STL, the sharp corner well off it). A pair names every edge between faces on its two
surfaces, and some are sharp in the design (017's [10, 11]: the rim is R 1.25 along x -100 to -94.5 and sharp from
-90.8 to -80.7); OpenCascade's failures used to hide that. Edges where the STL shows another blend (another size,
another kind) are left too ("unclear").

The result must be one valid solid whose volume moved the way the edges' convexity says, by no more than the
cutters' volume; else (None, edges, why). Edges left out are named in the outcome, for the caller's own fallback.

Checked against OpenCascade where it builds (test_corner_joints.py): the same solid on a box's rim (four mitres), a
stadium's rim (tangent arcs), an L block's rim (an inside corner), a concave edge, a whole circle, and box-rim
chamfers (0.6 x 0.6, 0.66 x 0.36). On 017's R1 (where it does not): every corner and tangent joint within 0.3 um
of the STL (corner-joints/README.md).
"""
from __future__ import annotations

import math

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire,
                                BRepBuilderAPI_Transform)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepGProp import BRepGProp
from OCP.BRepLProp import BRepLProp_SLProps
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol
from OCP.GC import GC_MakeArcOfCircle, GC_MakeSegment
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_IN, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

EXTEND = 1.0            # mm past a vertex (plus 3 radii) that a cutter runs before it is cut back
BIG = 200.0             # mm: the half-size of the boxes that cut cutters back
TANGENT = math.radians(1.0)     # edges meeting within this angle are tangent at their vertex
PUSH = 0.25             # x radius: how far a cross-section's corner at the edge is pushed off it (see cross_face)
RUN_ON = 1.5            # x the blend's size: the most a cutter runs on past a free end into air


def _xyz(p):
    return np.array([p.X(), p.Y(), p.Z()])


def _unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def outward_normal(face, p):
    """the face's outward unit normal at (the foot of) point p"""
    proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, p)), BRep_Tool.Surface_s(face))
    u, v = proj.LowerDistanceParameters()
    props = BRepLProp_SLProps(BRepAdaptor_Surface(face), u, v, 1, 1e-9)
    n = _xyz(props.Normal())
    return -n if face.Orientation() == TopAbs_REVERSED else n


def inside(shape, p):
    sc = BRepClass3d_SolidClassifier(shape)
    sc.Perform(gp_Pnt(*map(float, p)), 1e-7)
    return sc.State() == TopAbs_IN


def volume(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def solids(shape):
    n = 0
    ex = TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        n += 1
        ex.Next()
    return n


class Edge:
    """one edge of the chain: its curve (line or circle), ends, faces, convexity and the blend's cross-section (a
    fillet's ball, or a chamfer's two distances: `sizes`, the distance on face_shapes[0] and on [1])"""

    def __init__(self, rec, shape, feature, surfs=None):
        self.rec = rec
        self.ftype = feature.get('type', 'fillet')
        self.edge = rec['edge']
        self.faces = rec['face_shapes']
        if self.ftype == 'fillet':
            self.radius = float(feature['radius'])
            self.sizes = None
        else:
            d1, d2 = (float(x) for x in feature['distances'])
            self.radius = max(d1, d2)                 # the blend's size: for reaches, pushes and probes
            first = rec.get('first_face')
            if first is None:
                first = self._first_face(rec, feature, surfs)
                rec['first_face'] = first
            self.sizes = (d1, d2) if first == 0 else (d2, d1)
        c = BRepAdaptor_Curve(self.edge)
        self.kind = {GeomAbs_Line: 'line', GeomAbs_Circle: 'circle'}.get(c.GetType())
        u0, u1 = c.FirstParameter(), c.LastParameter()
        self.u = (u0, u1)
        self.ends = [_xyz(c.Value(u0)), _xyz(c.Value(u1))]
        d0, d1 = gp_Pnt(), gp_Vec()
        c.D1(u0, d0, d1)
        t0 = _unit(_xyz(d1))
        c.D1(u1, d0, d1)
        t1 = _unit(_xyz(d1))
        self.tangent = [t0, t1]                       # along the curve's parameter, at each end
        self.away = [t0, -t1]                         # from each end into the edge
        self.curve = c
        self.surface_kinds = [BRepAdaptor_Surface(f).GetType() for f in self.faces]
        mid = _xyz(c.Value(0.5 * (u0 + u1)))
        n = [outward_normal(f, mid) for f in self.faces]
        self.convex = None
        d = n[0] - n[1]
        if np.linalg.norm(d) > 1e-6:
            # just outside face 1 and behind face 2's plane: air at a convex edge (face 2 falls away from face 1's
            # plane), material at a concave one (face 2 rises). (Along n1 + n2 is air at both.)
            self.convex = not inside(shape, mid + 1e-3 * _unit(d))
        self.why = self._supported()

    @staticmethod
    def _first_face(rec, feature, surfs):
        """which of the record's two faces takes a chamfer's first distance: the one on the feature's "face_of", or
        on the first surface of the pair as the feature lists it (the feature route's convention), 0 if unknown"""
        want = feature.get('face_of')
        if want is None:
            first_of = {tuple(sorted(p)): p[0] for p in feature.get('pairs', [])}
            want = first_of.get(tuple(sorted(rec.get('pair', []))), (rec.get('pair') or [None])[0])
        if want is None or surfs is None or not (0 <= int(want) < len(surfs)):
            return 0
        mid = np.asarray(rec['points'][len(rec['points']) // 2], float)
        n = [outward_normal(f, mid) for f in rec['face_shapes']]
        # both faces hold the edge point: tell them apart by the design surface's normal there
        s_ = surfs[int(want)]
        if s_.get('kind') == 'plane':
            g = _unit(s_['normal'])
            return 0 if abs(g @ n[0]) >= abs(g @ n[1]) else 1
        if s_.get('kind') == 'cylinder':
            a = _unit(s_['axis'])
            q = mid - np.asarray(s_['point'], float)
            radial = _unit(q - (q @ a) * a)
            return 0 if abs(radial @ n[0]) >= abs(radial @ n[1]) else 1
        return 0

    def _supported(self):
        k0, k1 = self.surface_kinds
        if self.convex is None:
            return 'faces tangent along the edge'
        if self.ftype == 'chamfer' and self.kind == 'line' and not (k0 == GeomAbs_Plane and k1 == GeomAbs_Plane):
            return 'a chamfer on a curved face along a line'
        if self.kind == 'line' and k0 == GeomAbs_Plane and k1 == GeomAbs_Plane:
            return None
        if self.kind == 'line' and {k0, k1} <= {GeomAbs_Plane, GeomAbs_Cylinder}:
            for f, k in zip(self.faces, (k0, k1)):
                if k == GeomAbs_Cylinder:
                    ax = BRepAdaptor_Surface(f).Cylinder().Axis().Direction()
                    if abs(abs(_xyz(ax) @ self.tangent[0]) - 1) > 1e-6:
                        return 'a line across a cylinder'
            return None
        if self.kind == 'circle' and {k0, k1} == {GeomAbs_Plane, GeomAbs_Cylinder}:
            circ = self.curve.Circle()
            cyl = BRepAdaptor_Surface(self.faces[[k0, k1].index(GeomAbs_Cylinder)]).Cylinder()
            a, b = circ.Axis(), cyl.Axis()
            if abs(abs(_xyz(a.Direction()) @ _xyz(b.Direction())) - 1) > 1e-6 or \
                    np.linalg.norm(np.cross(_xyz(b.Location()) - _xyz(a.Location()), _xyz(a.Direction()))) > 1e-5:
                return 'a circle not about its cylinder\'s axis'
            return None
        return 'unsupported: %s between %s' % (self.kind, [str(k).split('_')[-1] for k in (k0, k1)])

    def section(self, p):
        """(points E, T1, M, T2, centre) of the cross-section at curve point p. A fillet: the ball of its radius
        touching both faces (centre on the material side for a convex edge, in the air for a concave one), M the
        middle of its arc. A chamfer: T1, T2 its distances along each face from the edge, M the middle of the
        chamfer, no centre."""
        r = self.radius
        n1, n2 = (outward_normal(f, p) for f in self.faces)
        s = -1.0 if self.convex else 1.0
        if self.ftype == 'chamfer':
            w1 = _unit(n2 - (n2 @ n1) * n1)           # along face 1 square to the edge: away from it is -w1 at a
            w2 = _unit(n1 - (n1 @ n2) * n2)           # convex edge, +w1 at a concave one
            t1, t2 = p + s * self.sizes[0] * w1, p + s * self.sizes[1] * w2
            return p, t1, 0.5 * (t1 + t2), t2, None
        k = [BRepAdaptor_Surface(f) for f in self.faces]
        if all(x.GetType() == GeomAbs_Plane for x in k) or self.kind == 'circle':
            c = p + s * r * (n1 + n2) / (1.0 + n1 @ n2)
        else:
            c = self._centre_2d(p, n1, n2, s)
        t1, t2 = c - s * r * n1, c - s * r * n2
        if self.kind == 'line' and not all(x.GetType() == GeomAbs_Plane for x in k):
            t1, t2 = (self._foot(f, c) for f in self.faces)
        m = c + r * _unit(p - c)
        return p, t1, m, t2, c

    def _foot(self, face, c):
        proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, c)), BRep_Tool.Surface_s(face))
        return _xyz(proj.NearestPoint())

    def _centre_2d(self, p, n1, n2, s):
        """the ball's centre across a line edge between faces that are planes or cylinders parallel to it: in the
        plane through p square to the line, the point at the radius from both (Newton from the planes' answer)"""
        r = self.radius
        t = self.tangent[0]
        c = p + s * r * (n1 + n2) / (1.0 + n1 @ n2)
        for _ in range(30):
            f, J = [], []
            for face in self.faces:
                foot = self._foot(face, c)
                d = c - foot
                dist = np.linalg.norm(d)
                f.append(dist - r)
                J.append(d / dist if dist > 0 else n1)
            f.append((c - p) @ t)
            J.append(t)
            step = np.linalg.solve(np.array(J), -np.array(f))
            c = c + step
            if np.linalg.norm(step) < 1e-12:
                break
        return c

    def cross_face(self, p):
        """the cross-section at curve point p as a planar face. Its corner at the edge is pushed PUSH x radius off
        the edge, into the air for a convex edge (whose cutter is cut away) and into the material for a concave one
        (whose cutter is added): its sides from the tangent points are chords of a curved face, which must not leave
        a sliver of the face's side behind"""
        e, t1, m, t2, c = self.section(p)
        b = _unit(e - (c if c is not None else m))    # from the ball's centre (the chamfer's middle) on past the
        e = e + (PUSH * self.radius) * b              # edge: into the air at a convex edge, the material at a concave
        g = [gp_Pnt(*map(float, q)) for q in (e, t1, m, t2)]
        across = BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(g[1], g[2], g[3]).Value()).Edge() if c is not None \
            else BRepBuilderAPI_MakeEdge(GC_MakeSegment(g[1], g[3]).Value()).Edge()
        w = BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(GC_MakeSegment(g[0], g[1]).Value()).Edge(), across,
                                    BRepBuilderAPI_MakeEdge(GC_MakeSegment(g[3], g[0]).Value()).Edge())
        return BRepBuilderAPI_MakeFace(w.Wire(), True).Face()

    def cutter(self, extend):
        """the cutter, run `extend` = (mm before the start, mm after the end) past the edge's ends"""
        if self.kind == 'line':
            t = self.tangent[0]
            start = self.ends[0] - extend[0] * t
            length = np.linalg.norm(self.ends[1] - self.ends[0]) + extend[0] + extend[1]
            face = self.cross_face(start)
            return BRepPrimAPI_MakePrism(face, gp_Vec(*map(float, t * length))).Shape()
        circ = self.curve.Circle()
        ax = circ.Axis()
        rad = circ.Radius()
        a0, a1 = self.u
        e0, e1 = min(extend[0] / rad, math.pi / 2), min(extend[1] / rad, math.pi / 2)
        if a1 - a0 + e0 + e1 >= 2 * math.pi - 1e-9:
            e0 = e1 = 0.0
            span = 2 * math.pi
        else:
            span = a1 - a0 + e0 + e1
        face = self.cross_face(self.ends[0])
        rot = gp_Trsf()
        rot.SetRotation(ax, -e0)
        face = BRepBuilderAPI_Transform(face, rot, True).Shape()
        return BRepPrimAPI_MakeRevol(face, ax, span).Shape()


def _half(point, normal):
    """a big box filling the side of the plane through `point` that `normal` points to"""
    n = _unit(normal)
    x = _unit(np.cross(n, [1.0, 0, 0] if abs(n[0]) < 0.9 else [0, 1.0, 0]))
    ax = gp_Ax2(gp_Pnt(*map(float, point)), gp_Dir(*map(float, n)), gp_Dir(*map(float, x)))
    box = BRepPrimAPI_MakeBox(ax, 2 * BIG, 2 * BIG, BIG)
    trsf = gp_Trsf()
    trsf.SetTranslation(gp_Vec(*map(float, -BIG * x - BIG * _unit(np.cross(n, x)))))
    return BRepBuilderAPI_Transform(box.Shape(), trsf, True).Shape()


def _vertex_key(p):
    return tuple(np.round(p, 6))


def faces_at(shape, p, tol=1e-5):
    """the faces of the shape that hold a vertex at point p"""
    from OCP.TopAbs import TopAbs_FACE, TopAbs_VERTEX
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    vf = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_VERTEX, TopAbs_FACE, vf)
    out = []
    for i in range(1, vf.Extent() + 1):
        if np.linalg.norm(_xyz(BRep_Tool.Pnt_s(TopoDS.Vertex_s(vf.FindKey(i)))) - p) <= tol:
            listing = vf.FindFromIndex(i)
            it = listing.cbegin() if hasattr(listing, 'cbegin') else None
            faces = list(listing) if it is None else [f for f in listing]
            for f in faces:
                f = TopoDS.Face_s(f)
                if not any(f.IsSame(g) for g in out):
                    out.append(f)
    return out


def tangent_chain(shape, recs):
    """the records with the edges that continue them tangentially added, as OpenCascade's fillet propagates along
    them (G1 across the vertex, sharing a face, the other faces tangent there): 016's R4 edge [69, 70] runs on into
    [69, 81], its edge [72, 83] into [71, 83] and [73, 83], none of them in the feature's pairs, all filleted in the
    STL. Added records have 'pair' None and 'propagated' True."""
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_VERTEX
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    ef = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, ef)
    ve = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_VERTEX, TopAbs_EDGE, ve)
    out = list(recs)
    todo = list(recs)

    def has(e):
        return any(e.IsSame(r['edge']) for r in out)

    def ends_of(e):
        c = BRepAdaptor_Curve(e)
        u0, u1 = c.FirstParameter(), c.LastParameter()
        p0, p1, d = gp_Pnt(), gp_Pnt(), gp_Vec()
        c.D1(u0, p0, d)
        t0 = _unit(_xyz(d))
        c.D1(u1, p1, d)
        t1 = _unit(_xyz(d))
        return [(_xyz(p0), t0), (_xyz(p1), -t1)]          # (end, direction from it into the edge)

    while todo:
        rec = todo.pop()
        e = rec['edge']
        f_e = rec['face_shapes']
        for v_pt, into in ends_of(e):
            k = 0
            for i in range(1, ve.Extent() + 1):
                if np.linalg.norm(_xyz(BRep_Tool.Pnt_s(TopoDS.Vertex_s(ve.FindKey(i)))) - v_pt) <= 1e-6:
                    k = i
                    break
            if not k:
                continue
            for c in ve.FindFromIndex(k):
                c = TopoDS.Edge_s(c)
                if c.IsSame(e) or has(c) or BRep_Tool.Degenerated_s(c):
                    continue
                for c_pt, c_into in ends_of(c):
                    if np.linalg.norm(c_pt - v_pt) > 1e-6 or (c_into @ -into) < math.cos(TANGENT):
                        continue
                    i_c = ef.FindIndex(c)
                    faces = [TopoDS.Face_s(f) for f in ef.FindFromIndex(i_c)] if i_c else []
                    if len(faces) != 2:
                        continue
                    shared = [f for f in faces if any(f.IsSame(g) for g in f_e)]
                    if len(shared) != 1:
                        continue
                    other_c = faces[1] if faces[0].IsSame(shared[0]) else faces[0]
                    other_e = f_e[1] if f_e[0].IsSame(shared[0]) else f_e[0]
                    if outward_normal(other_c, v_pt) @ outward_normal(other_e, v_pt) < math.cos(TANGENT):
                        continue
                    cc = BRepAdaptor_Curve(c)
                    a, b = cc.FirstParameter(), cc.LastParameter()
                    pts = [_xyz(cc.Value(a + (b - a) * t)) for t in (0.25, 0.5, 0.75)]
                    # the shared face keeps its place, so a chamfer's distances stay on the same faces
                    pair_faces = [shared[0], other_c] if f_e[0].IsSame(shared[0]) else [other_c, shared[0]]
                    new = {'edge': c, 'pair': None, 'faces': None, 'face_shapes': pair_faces,
                           'points': [q.tolist() for q in pts], 'length': float(np.linalg.norm(pts[2] - pts[0]) * 2),
                           'propagated': True, 'first_face': rec.get('first_face')}
                    out.append(new)
                    todo.append(new)
                    break
    return out


def _common_normal(a, b, p):
    """the outward normal at p of a face edges a and b both lie on, or None"""
    for fa in a.faces:
        for fb in b.faces:
            if fa.IsSame(fb):
                return outward_normal(fa, p)
    return None


def stl_says(e, distance, samples=5):
    """'blend', 'sharp' or 'unclear': what the STL shows along edge e, from `distance` (points -> distances to the
    STL) at the sharp corner point E and at the middle M of the blend (a fillet's arc, a chamfer's face), at
    `samples` points along the middle of the edge (its ends meet other features). The STL lies on the blend where M
    is on it and E is well off it (a 90 degree edge's E is 0.414 R off a fillet, M 0.293 R off the faces)"""
    u0, u1 = e.u
    es, ms = [], []
    for f in np.linspace(0.2, 0.8, samples):
        p = _xyz(e.curve.Value(u0 + f * (u1 - u0)))
        ee, _, mm, _, _ = e.section(p)
        es.append(ee)
        ms.append(mm)
    de, dm = (np.median(np.asarray(distance(np.array(x)), float)) for x in (es, ms))
    tol = 0.05 * e.radius
    if dm < tol and de > 4 * dm:
        return 'blend', de, dm
    if de < tol and dm > 4 * de:
        return 'sharp', de, dm
    return 'unclear', de, dm


def _mesh(shape, deflection):
    """(nodes, index triangles) of a meshed copy of the shape at the given chord error, nodes merged within 10 nm"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    import cell_classifier as cc
    copy = BRepBuilderAPI_Copy(shape, True, False).Shape()
    BRepMesh_IncrementalMesh(copy, deflection, False, 0.2, False)
    tris = []
    ex = TopExp_Explorer(copy, TopAbs_FACE)
    while ex.More():
        face = TopoDS.Face_s(ex.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is not None and tri.NbTriangles():
            trsf = loc.Transformation()
            nodes = np.array([[q.X(), q.Y(), q.Z()] for q in
                              (tri.Node(i).Transformed(trsf) for i in range(1, tri.NbNodes() + 1))], float)
            idx = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)], int) - 1
            if face.Orientation() == TopAbs_REVERSED:
                idx = idx[:, [0, 2, 1]]
            tris.append(nodes[idx])
        ex.Next()
    if not tris:
        return np.zeros((0, 3)), np.zeros((0, 3), int)
    return cc.merged(np.concatenate(tris))


def local_deviation(shape, points, stl_vertices, stl_distance, reach, deflection=0.005, over=0.01):
    """(result to STL, STL to result, STL vertices over `over`): the largest distance from the shape's surface (a
    meshed copy's nodes) within `reach` of `points` to the STL; the largest distance from the STL's vertices within
    `reach` of `points` to the shape's surface, and how many of them lie over `over` mm. The first sees a blend built
    wrong (a cutter's side left in the result), the others one not built."""
    from scipy.spatial import cKDTree
    import cell_classifier as cc
    points = np.asarray(points, float).reshape(-1, 3)
    nodes, idx = _mesh(shape, deflection)
    if not len(idx):
        return float('inf'), float('inf'), 1 << 30
    pt = cKDTree(points)
    near_nodes = nodes[pt.query(nodes, distance_upper_bound=reach)[0] <= reach]
    to_stl = float(np.max(stl_distance(near_nodes))) if len(near_nodes) else 0.0
    sv = np.asarray(stl_vertices, float)
    near_stl = sv[pt.query(sv, distance_upper_bound=reach)[0] <= reach]
    if len(near_stl):
        d = np.abs(cc._signed(cc._vtk_distance(nodes, idx), near_stl))
        from_stl, n_over = float(np.max(d)), int((d > over).sum())
    else:
        from_stl, n_over = 0.0, 0
    return to_stl, from_stl, n_over


def closer(shape_a, shape_b, edges, stl_vertices, stl_distance, reach, tie=0.001):
    """('a' or 'b', (deviation, vertices over 10 um) of a, of b): which shape lies closer to the STL near the edges.
    Deviation: the larger of local_deviation's two distances. b wins with a deviation smaller by more than `tie`
    (mm), or one within `tie` and fewer STL vertices over 10 um; else a (b never worse at the largest distance)."""
    pts = [q for rec in edges for q in rec['points']]
    ta, fa, na = local_deviation(shape_a, pts, stl_vertices, stl_distance, reach)
    tb, fb, nb = local_deviation(shape_b, pts, stl_vertices, stl_distance, reach)
    da, db = max(ta, fa), max(tb, fb)
    better = db < da - tie or (db <= da + tie and nb < na)
    return ('b' if better else 'a'), (da, na), (db, nb)


# The two-sided keep rule (apply_kept). closer() above reads the largest distances within a reach of the listed edge
# points, so it misses a cutter's surface off the STL where the reach does not go (edges the tangent chain added, ends
# run on, cutters past the listed points) and counts no area: on 017 it kept R1, whose four tori at the slot-end arcs
# left 0.89 mm of surface off the STL (11,900 of 12,232 new surface misses), because R1's largest distance fell
# (1,381 -> 892 um). The rule compares checkpart's own two measures instead, everywhere the cutters can reach.
STL_TOL = 0.005         # mm: an STL vertex farther than this from the result is missed (the route's "missed")
NEW_NEAR = 0.05         # mm: a surface miss of b with one of a's this close is not new
ZONE_MARGIN = 0.05      # mm around the reach of the cutters
KEPT_ROUNDS = 3         # rebuilds without the edges the check blames, after the first build
BLAME_LEAST = 3         # new misses nearest an edge that leave it out of the next build
NEW_MISSES = 'none'     # two_sided's surface side: 'none' (b adds no surface miss at all) or 'net' (b adds no more
                        # than it removes, and none worse than a's worst in the zone)
STL_MAX = 'zone'        # two_sided's largest STL distance: 'zone' (b's in the zone no larger than a's there) or 'part'
                        # (no larger than a's over the whole part: the part's STL max does not grow)
EXACT_MARGIN = 0.005    # (performance) mm: a candidate STL vertex farther than STL_TOL + this from the 0.5 um mesh is
                        # over STL_TOL by its exact distance too (the mesh is within its 0.5 um chord error of the faces;
                        # on 017 the exact distance stayed within 0.34 um of the mesh's), so its exact distance is taken
                        # only where it can be the largest (sides already trusts the mesh to 1 um below STL_TOL); and
                        # wherever a face without triangles or with straying ones could be nearer (_FineMesh.needed)


def _in_zone(points, zone):
    lo, hi = zone
    p = np.asarray(points, float).reshape(-1, 3)
    return np.all((p >= lo) & (p <= hi), axis=1)


def cutter_zone(chain, margin=ZONE_MARGIN):
    """(lo, hi): a box holding everything the cutters of these chain edges can change: each edge's curve grown by
    the cutter's run past a vertex (3 radii plus EXTEND, before it is cut back) and its cross-section (2 radii)"""
    pts = []
    grow = 0.0
    for e in chain:
        u0, u1 = e.u
        pts += [_xyz(e.curve.Value(u0 + f * (u1 - u0))) for f in np.linspace(0.0, 1.0, 33)]
        grow = max(grow, 5 * e.radius + EXTEND)
    pts = np.array(pts)
    return pts.min(axis=0) - grow - margin, pts.max(axis=0) + grow + margin


_STL_LOCATOR = []          # (performance) [(key, frlib.MeshLocator)] of the last STL sides measured against
_FINE_STATS = {'copies': 0, 'unmeshed': 0, 'astray': 0, 'largest bad face mm': 0.0, 'unsure candidates': 0}
                                                    # (performance) copies sides measured, their bad faces, unsure points


def _fine_stats():
    import sys
    sys.stderr.write('[corner_joints] sides copies %(copies)d; bad faces: %(unmeshed)d without triangles, %(astray)d '
                     'astray, largest %(largest bad face mm).3f mm; unsure candidates %(unsure candidates)d\n'
                     % _FINE_STATS)


if __import__('os').environ.get('CJ_FAST_STATS'):
    __import__('atexit').register(_fine_stats)


def _stl_locator(vertices, triangles):
    """(performance) one frlib.MeshLocator over the STL for every sides() call on it (the locator points_to_mesh
    builds anew on each call; a point's nearest triangle is the same from either)"""
    import hashlib
    import frlib as fl
    key = (hashlib.sha1(np.ascontiguousarray(vertices, dtype=np.float64).tobytes()).hexdigest(),
           hashlib.sha1(np.ascontiguousarray(triangles, dtype=np.int64).tobytes()).hexdigest())
    if not _STL_LOCATOR or _STL_LOCATOR[0][0] != key:
        _STL_LOCATOR[:] = [(key, fl.MeshLocator(vertices, triangles))]
    return _STL_LOCATOR[0][1]


def _misses_in_zone(copy, vertices, triangles, zone, tol=0.005):
    """(performance) frlib.surface_misses(copy, vertices, triangles)'s points inside `zone` with excess > 0, and their
    excess, in its order: the same 2 um mesh of the whole copy and the same allowance, the STL distance taken only for
    the points in the zone"""
    import frlib as fl
    from OCP.TopAbs import TopAbs_FACE
    p, t, owner = fl.tessellate(copy, 0.002, 0.05)
    faces = fl.items(copy, TopAbs_FACE)
    own = np.array([fl.face_curvature(f) for f in faces])
    fmap = fl.mapped(copy, TopAbs_FACE)
    anc = fl.edge_face_map(copy)
    kappa = own.copy()
    for i in range(1, anc.Extent() + 1):
        fs = [fmap.FindIndex(f) - 1 for f in fl.list_items(anc.FindFromIndex(i))]
        if len(fs) == 2:
            a, b = fs
            kappa[a] = max(kappa[a], own[b])
            kappa[b] = max(kappa[b], own[a])
    centres = p[t].mean(axis=1)
    pts = np.vstack([p, centres])
    node_owner = np.zeros(len(p), int)
    node_owner[t.ravel()] = np.repeat(owner, 3)
    pown = np.concatenate([node_owner, owner])
    inz = _in_zone(pts, zone)
    pz = pts[inz]
    if not len(pz):
        return pz, np.zeros(0)
    d, tid, _ = _stl_locator(vertices, triangles).query(pz)
    tri = vertices[triangles[tid]]
    L = np.max(np.stack([np.linalg.norm(tri[:, 0] - tri[:, 1], axis=1), np.linalg.norm(tri[:, 1] - tri[:, 2], axis=1),
                         np.linalg.norm(tri[:, 2] - tri[:, 0], axis=1)]), axis=0)
    excess = d - (tol + 1.1 * kappa[pown[inz]] * L ** 2 / 8.0)
    keep = excess > 0
    return pz[keep], excess[keep]


class _FineMesh:
    """(performance) a copy's 0.5 um tessellation as points_to_faces_exact makes it (tessellate cleans before and
    after, so each meshing is the same), its VTK locator, faces and their neighbours: made once for every distance
    sides() takes, where points_to_faces_exact made them again on each call"""

    def __init__(self, copy):
        import frlib as fl
        from OCP.TopAbs import TopAbs_FACE
        self.p, self.t, self.owner = fl.tessellate(copy, 0.0005, 0.05)
        self.faces = fl.items(copy, TopAbs_FACE)
        self._sure = None
        fmap = fl.mapped(copy, TopAbs_FACE)
        anc = fl.edge_face_map(copy)
        self.neigh = [set() for _ in self.faces]
        for i in range(1, anc.Extent() + 1):
            fs = [fmap.FindIndex(f) - 1 for f in fl.list_items(anc.FindFromIndex(i))]
            for a in fs:
                for b in fs:
                    if a != b:
                        self.neigh[a].add(b)
        self.locator = fl.MeshLocator(self.p, self.t)

    def bad(self):
        """(per face: no triangles or straying ones, the bad faces' boxes (lo, hi)): BRepMesh now and then leaves a face
        without triangles or puts them over another part of it (cell_classifier.face_astray: 018's cone); such a face's
        surface is not within the chord error of any triangles"""
        if self._sure is None:
            import cell_classifier as cc
            from OCP.Bnd import Bnd_Box
            from OCP.BRepBndLib import BRepBndLib
            n = len(self.faces)
            start = np.searchsorted(self.owner, np.arange(n))
            end = np.searchsorted(self.owner, np.arange(n), side='right')
            tri = self.p[self.t]
            flag = np.zeros(n, bool)
            boxes = []
            for k in range(n):
                why = 'unmeshed' if end[k] <= start[k] else ('astray' if cc.face_astray(self.faces[k], tri[start[k]:end[k]])
                                                               else None)
                if why:
                    flag[k] = True
                    box = Bnd_Box()
                    BRepBndLib.Add_s(self.faces[k], box)          # the face's own geometry (the copy has no triangles)
                    if box.IsVoid():
                        lo, hi = np.full(3, -np.inf), np.full(3, np.inf)    # no box: every candidate is unsure
                    else:
                        a, b = box.CornerMin(), box.CornerMax()
                        lo, hi = np.array([a.X(), a.Y(), a.Z()]), np.array([b.X(), b.Y(), b.Z()])
                    boxes.append((lo, hi))
                    _FINE_STATS[why] += 1
                    _FINE_STATS['largest bad face mm'] = max(_FINE_STATS['largest bad face mm'],
                                                             float(np.linalg.norm(hi - lo)))
            _FINE_STATS['copies'] += 1
            self._sure = (flag, boxes)
        return self._sure

    def query(self, points):
        """(distance to the mesh, nearest triangle) per point, as points_to_mesh"""
        d, tid, _ = self.locator.query(points)
        return d, tid

    def exact(self, points, tid):
        """points_to_faces_exact's distances (tid: the points' nearest triangles): BRepExtrema to the nearest triangle's
        face and the faces next to it, the least"""
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.gp import gp_Pnt
        out = np.empty(len(points))
        for i, (pt, k) in enumerate(zip(points, self.owner[tid])):
            v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, pt))).Vertex()
            best = 1e9
            for c in [k] + sorted(self.neigh[k]):
                dd = BRepExtrema_DistShapeShape(v, self.faces[c])
                if dd.IsDone():
                    val = dd.Value()
                    if val < best:
                        best = val
            out[i] = best
        return out

    def needed(self, points, d0, tid, band):
        """which candidates (points, their mesh distances d0 and nearest triangles tid) need the exact distance. A sure
        one (its nearest triangle on a good face, and no bad face's box within d0 + 1 um) has its exact distance within
        the chord error of d0: every good face lies within it of its triangles, and no bad face can be nearer. Needed:
        every unsure one, the sure ones within 2 EXACT_MARGIN of the largest sure d0 (the largest exact distance is
        among all these), and with `band` those within EXACT_MARGIN of STL_TOL (any other sure one is over it either
        way)"""
        flag, boxes = self.bad()
        keep = flag[self.owner[tid]].copy()
        if boxes:
            q = np.asarray(points, float).reshape(-1, 3)
            for lo, hi in boxes:
                gap = np.linalg.norm(np.maximum(np.maximum(lo - q, q - hi), 0.0), axis=1)
                keep |= gap <= d0 + 0.001
        _FINE_STATS['unsure candidates'] += int(keep.sum())
        sure = ~keep
        if sure.any():
            keep |= sure & (d0 >= d0[sure].max() - 2 * EXACT_MARGIN)
        if band:
            keep |= d0 <= STL_TOL + EXACT_MARGIN
        return keep


def sides(shape, zone, stl_vertices, stl_triangles, outside=False):
    """checkpart's two measures of a shape, inside `zone`: (its surface points off the STL, frlib.surface_misses on a
    copy: farther than 5 um plus the STL's chord sag there; by how much; the indices of the STL vertices in the
    zone; their distances to the shape, as the route counts "missed", exact where they can change a count or the
    largest value). outside: also the largest exact distance of
    the STL vertices outside the zone, as a sixth item (only those the mesh puts near the zone's largest or beyond
    are measured exactly). (performance) The distances are exact where they can change a count or the largest
    value: over or under STL_TOL for every vertex, and the largest; a vertex over STL_TOL + EXACT_MARGIN by the mesh
    keeps the mesh's distance, unless a face without triangles or with straying ones could be nearer"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    copy = BRepBuilderAPI_Copy(shape, True, False).Shape()
    off, excess = _misses_in_zone(copy, stl_vertices, stl_triangles, zone)
    inz = _in_zone(stl_vertices, zone)
    vz = np.flatnonzero(inz)
    d = np.zeros(len(vz))
    fine = _FineMesh(copy) if (len(vz) or outside) else None
    if len(vz):
        d0, tid = fine.query(stl_vertices[vz])
        cand = np.flatnonzero(d0 > STL_TOL - 0.001)
        if len(cand):
            d[cand] = d0[cand]
            need = cand[fine.needed(stl_vertices[vz][cand], d0[cand], tid[cand], band=True)]
            d[need] = fine.exact(stl_vertices[vz][need], tid[need])
    if not outside:
        return off, excess, vz, d
    out_max = 0.0
    vo = np.flatnonzero(~inz)
    if len(vo):
        d0, tid = fine.query(stl_vertices[vo])
        floor = (float(d.max()) if len(d) else 0.0) - 0.001
        sel = np.flatnonzero(d0 > max(floor, STL_TOL - 0.001))
        if len(sel):
            need = sel[fine.needed(stl_vertices[vo][sel], d0[sel], tid[sel], band=False)]
            out_max = float(np.max(fine.exact(stl_vertices[vo][need], tid[need])))
    return off, excess, vz, d, out_max


def two_sided(side_a, side_b, tie=0.001, new_misses=None, stl_max=None):
    """(keep b?, facts, b's new surface misses, b's new STL vertices over) from sides() of a and of b over the same
    zone. A surface miss of b is new where a has none within NEW_NEAR; one of a's is fixed where b has none. b is
    kept only where its surface side passes (`new_misses`, default NEW_MISSES: 'none', no new miss at all; 'net', no
    more new misses than fixed ones and none worse than a's worst in the zone, within `tie`), it leaves no more STL
    vertices over STL_TOL and no larger largest STL distance (within `tie`; `stl_max`, default STL_MAX: 'zone', a's
    largest in the zone; 'part', a's largest over the part, which needs side_a from sides(..., outside=True)), and
    it is better: more misses fixed than new, or fewer STL vertices over"""
    from scipy.spatial import cKDTree
    rule = new_misses or NEW_MISSES
    if rule not in ('none', 'net'):
        raise ValueError('two_sided: new_misses %r (none or net)' % (rule,))
    by = stl_max or STL_MAX
    if by not in ('zone', 'part') or (by == 'part' and len(side_a) < 5):
        raise ValueError('two_sided: stl_max %r (zone, or part with side_a measured outside the zone too)' % (by,))
    off_a, xa, vz, da = side_a[:4]
    off_b, xb, vz_b, db = side_b[:4]
    if len(vz) != len(vz_b) or (len(vz) and not np.array_equal(vz, vz_b)):
        raise ValueError('two_sided: the two sides cover different STL vertices')
    if len(off_a) and len(off_b):
        near, _ = cKDTree(off_a).query(off_b, distance_upper_bound=NEW_NEAR)
        is_new = ~np.isfinite(near)
        near, _ = cKDTree(off_b).query(off_a, distance_upper_bound=NEW_NEAR)
        fixed = int((~np.isfinite(near)).sum())
    else:
        is_new = np.ones(len(off_b), bool)
        fixed = int(len(off_a)) if not len(off_b) else 0
    new = off_b[is_new]
    worst_a = float(xa.max()) if len(xa) else 0.0
    worst_new = float(xb[is_new].max()) if is_new.any() else 0.0
    na, nb = int((da > STL_TOL).sum()), int((db > STL_TOL).sum())
    ma = float(da.max()) if len(da) else 0.0
    mb = float(db.max()) if len(db) else 0.0
    limit = max(ma, float(side_a[4])) if by == 'part' else ma      # what b's largest may reach
    new_stl = vz[(db > STL_TOL) & ~(da > STL_TOL)]
    if rule == 'none':
        surface_ok = len(new) == 0
    else:
        surface_ok = len(new) <= fixed and worst_new <= worst_a + tie
    keep = surface_ok and nb <= na and mb <= limit + tie and (fixed > len(new) or nb < na)
    facts = {'surface misses a': int(len(off_a)), 'surface misses b': int(len(off_b)), 'new surface misses': int(len(new)),
             'surface misses fixed': fixed, 'worst excess a um': round(1e3 * worst_a, 1),
             'worst new excess um': round(1e3 * worst_new, 1), 'STL over a': na, 'STL over b': nb,
             'STL max a um': round(1e3 * ma, 1), 'STL max b um': round(1e3 * mb, 1), 'new STL over': int(len(new_stl)),
             'STL max limit um': round(1e3 * limit, 1), 'rule': rule, 'stl_max': by}
    return keep, facts, new, new_stl


def _blame(chain, points, stl_points=(), least=BLAME_LEAST, share=0.25):
    """chain indices of the edges (of `chain`: the built ones) nearest at least `least` of the new surface misses
    `points` and at least `share` of the most any edge is nearest (a joint's points split between its two edges:
    the edge whose cutter is off the STL takes nearly all), each point counted only within its nearest edge's cutter
    reach (5 radii plus EXTEND). A new STL vertex over STL_TOL (`stl_points`) counts as `least` points: an STL has
    vertices along a straight blend only at its ends, so a wrong straight edge may show only its two corners."""
    from scipy.spatial import cKDTree
    points = np.asarray(points, float).reshape(-1, 3)
    stl_points = np.asarray(stl_points, float).reshape(-1, 3)
    weight = np.concatenate([np.ones(len(points)), np.full(len(stl_points), float(least))])
    points = np.vstack([points, stl_points])
    if not len(points) or not chain:
        return set()
    samples, owner, reach = [], [], []
    for e in chain:
        u0, u1 = e.u
        for f in np.linspace(0.0, 1.0, 65):
            samples.append(_xyz(e.curve.Value(u0 + f * (u1 - u0))))
            owner.append(e.index)
            reach.append(5 * e.radius + EXTEND)
    d, i = cKDTree(np.array(samples)).query(points)
    counts = {}
    for k, dk, rk, w in zip(np.asarray(owner)[i], d, np.asarray(reach)[i], weight):
        if dk <= rk:
            counts[int(k)] = counts.get(int(k), 0) + w
    most = max(counts.values()) if counts else 0
    return {k for k, n in counts.items() if n >= least and n >= share * most}


def chain_of(shape, feature, edges, surfs=None):
    """the chain apply_chain builds from these edges (tangent chain, in its order), each with its index"""
    edges = [dict(e) for e in edges]
    for rec in edges:
        if feature.get('type') == 'chamfer' and rec.get('first_face') is None:
            rec['first_face'] = Edge._first_face(rec, feature, surfs)
    chain = [Edge(rec, shape, feature, surfs) for rec in tangent_chain(shape, edges)]
    for i, e in enumerate(chain):
        e.index = i
    return chain


def apply_kept(shape, feature, edges, surfs, partial, stl_vertices, stl_triangles, stl_distance=None, report=None,
               rounds=KEPT_ROUNDS, new_misses=None, stl_max=None):
    """apply_chain under the two-sided keep rule: (shape or None, built edge records, outcome, facts). b (the
    feature's corner joints built from `shape`) is kept against a (`partial`, OpenCascade's result, or `shape`
    itself where OpenCascade built none of the feature) only as two_sided allows, everywhere the cutters can reach.
    Where b adds misses, the chain edges nearest them are left out and the rest built again, up to `rounds` times.
    stl_vertices, stl_triangles: the STL (as frlib.read_stl gives it). new_misses, stl_max: two_sided's rules."""
    if feature.get('type') not in ('fillet', 'chamfer'):
        return None, edges, 'corner joints: fillets and chamfers only', {}
    base = partial if partial is not None else shape
    stl_vertices = np.asarray(stl_vertices, float)
    chain = chain_of(shape, feature, edges, surfs)
    if not chain:
        return None, edges, 'corner joints: no edge', {}
    zone = cutter_zone(chain)
    side_a = sides(base, zone, stl_vertices, stl_triangles, outside=(stl_max or STL_MAX) == 'part')
    skip = set()
    facts = {'zone': [zone[0].round(3).tolist(), zone[1].round(3).tolist()], 'rounds': []}
    out = 'corner joints: not built'
    for _ in range(rounds + 1):
        rep_ = [] if report is not None else None
        mod, built, out = apply_chain(shape, feature, [dict(e) for e in edges], surfs, report=rep_,
                                      stl_distance=stl_distance, skip=skip)
        row = {'left out': sorted(skip), 'outcome': out}
        facts['rounds'].append(row)
        if mod is None:
            break
        keep, f, new, new_stl = two_sided(side_a, sides(mod, zone, stl_vertices, stl_triangles), new_misses=new_misses,
                                          stl_max=stl_max)
        row.update(f)
        if keep:
            if report is not None:
                report.extend(rep_)
            return mod, built, '%s; two-sided: kept (%s)' % (out, _facts_text(f, skip)), facts
        made = [e for e in chain if any(e.rec['edge'].IsSame(b['edge']) for b in built)]
        blamed = _blame(made, new, stl_vertices[new_stl])
        blamed -= skip
        row['blamed'] = sorted(blamed)
        if not blamed or len(skip | blamed) >= len(chain):
            break
        skip |= blamed
    last = facts['rounds'][-1]
    return None, edges, 'corner joints: two-sided check kept none (%s)' % (
        _facts_text(last, skip) if 'new surface misses' in last else last['outcome']), facts


def _facts_text(f, skip):
    return 'surface misses %d -> %d, %d new, %d fixed; STL vertices over 5 um %d -> %d, max %.1f -> %.1f um%s' % (
        f['surface misses a'], f['surface misses b'], f['new surface misses'], f['surface misses fixed'],
        f['STL over a'], f['STL over b'], f['STL max a um'], f['STL max b um'],
        '; edges left out %s' % sorted(skip) if skip else '')


def apply_chain(shape, feature, edges, surfs=None, report=None, stl_distance=None, skip=None):
    """see the module's notes: (shape or None, built edge records, outcome). report: a list that receives one
    record per edge end (edge index in `edges`, end, vertex, what was done there) and one per edge the STL check
    left out. stl_distance (optional): points -> their distances to the STL. With it, only edges along which the
    STL lies on the fillet are built: a pair names every edge between faces on two surfaces, and some of them are
    sharp in the design (017's [10, 11]: the R 1.25 rim along x -100 to -94.5, sharp from -90.8 to -80.7, where a
    fillet is 0.33-0.39 mm off the STL). skip (optional): chain indices (chain_of's) left out, as apply_kept's
    two-sided check asks"""
    if feature.get('type') not in ('fillet', 'chamfer'):
        return None, edges, 'corner joints: fillets and chamfers only'
    for rec in edges:                                 # the chamfer face each listed edge's first distance goes on
        if feature.get('type') == 'chamfer' and rec.get('first_face') is None:
            rec['first_face'] = Edge._first_face(rec, feature, surfs)
    recs = tangent_chain(shape, edges)
    chain = [Edge(rec, shape, feature, surfs) for rec in recs]
    r = max(e.radius for e in chain) if chain else 0.0
    for i, e in enumerate(chain):
        e.index = i
        if skip and i in skip and e.why is None:
            e.why = 'left out: its cutter adds misses (two-sided check)'
        if e.why is None and e.kind == 'circle':
            ax = e.curve.Circle().Axis()
            c_ = e.section(e.ends[0])[4]
            if c_ is not None:
                q = c_ - _xyz(ax.Location())
                a_ = _xyz(ax.Direction())
                if np.linalg.norm(q - (q @ a_) * a_) < e.radius + 1e-6:
                    e.why = 'a fillet as big as its circle (a spindle torus)'
        if e.why is None and stl_distance is not None:
            says, de, dm = stl_says(e, stl_distance)
            if says != 'blend':
                e.why = 'the STL shows no such blend there (%s)' % says
                if report is not None:
                    report.append({'edge': i, 'stl': says, 'corner off STL': round(float(de), 5),
                                   'fillet off STL': round(float(dm), 5)})
    ok = [e for e in chain if e.why is None]
    skipped = [e for e in chain if e.why is not None]
    if not ok:
        return None, edges, 'corner joints: no supported edge (%s)' % '; '.join(sorted({e.why for e in skipped}))
    ends = {}
    for i, e in enumerate(ok):
        if np.linalg.norm(e.ends[0] - e.ends[1]) < 1e-9:
            continue                                  # a whole circle meets no other edge at its seam
        for j in (0, 1):
            ends.setdefault(_vertex_key(e.ends[j]), []).append((i, j))
    reach = 3 * r + EXTEND
    cutters = {+1: [], -1: []}
    notes = {'mitres': 0, 'tangent joints': 0, 'free ends into air': 0, 'free ends cut back': 0}
    for i, e in enumerate(ok):
        closed = np.linalg.norm(e.ends[0] - e.ends[1]) < 1e-9     # a whole circle: no ends to cut back
        cut = e.cutter((0.0, 0.0) if closed else (reach, reach))
        for j in (() if closed else (0, 1)):
            v = e.ends[j]
            others = [(k, m) for k, m in ends[_vertex_key(v)] if k != i]
            into = e.away[j]                          # from this end into the edge
            if others:
                k, m = others[0]
                other_into = ok[k].away[m]
                angle = math.acos(max(-1.0, min(1.0, float(into @ other_into))))
                if math.pi - angle < TANGENT:         # the other edge continues this one
                    normal = into
                    notes['tangent joints'] += 1
                else:
                    nf = _common_normal(e, ok[k], v)
                    if nf is None:
                        return None, edges, 'corner joints: edges meeting at %s share no face' % np.round(v, 4)
                    bis = _unit(into + other_into)
                    normal = np.cross(nf, bis)                # the bisecting plane holds nf and bis
                    normal = _unit(normal) if normal @ into >= 0 else -_unit(normal)
                    notes['mitres'] += 1
                cut = BRepAlgoAPI_Common(cut, _half(v, normal)).Shape()
                if report is not None:
                    report.append({'edge': e.index, 'end': j, 'vertex': v.round(5).tolist(), 'with': ok[k].index,
                                   'joint': 'tangent' if math.pi - angle < TANGENT else 'mitre'})
            else:
                e_, t1, m_, t2, c_ = e.section(v)
                # past the end, inside the section: air all the way to RUN_ON x the blend's size lets the cutter run
                # on that far (the blend runs out into air); material at the first probe cuts it back square at the
                # vertex. (Trimming by the face that ends the edge there, as a rolling ball would run into it, was
                # tried on 017's R 4 arc rims: no closer to the STL, whose corner blend there the blend list does not
                # hold, and the trim reached the arcs' other ends.) A cutter run on farther than its probes reach
                # cut into material beyond them: 016's R4, 0.5-1 mm off the STL.
                side = 0.25 * (t1 - v) + 0.25 * (t2 - v)
                steps = [0.25, 0.5, 0.75, 1.0, 1.25, 1.5]
                air = [inside(shape, v - f * r * into + side) != bool(e.convex) for f in steps]
                probe = v - 0.5 * r * into + side
                if not air[0]:
                    cut = BRepAlgoAPI_Common(cut, _half(v, into)).Shape()
                    notes['free ends cut back'] += 1
                    what = 'cut back'
                else:
                    n_air = air.index(False) if False in air else len(air)    # air from the vertex on, unbroken
                    stop = min(steps[n_air - 1], RUN_ON) * r
                    cut = BRepAlgoAPI_Common(cut, _half(v - stop * into, into)).Shape()
                    notes['free ends into air'] += 1
                    what = 'runs on %.2f mm' % stop
                if report is not None:
                    third = [f for f in faces_at(shape, v) if not any(f.IsSame(g) for g in e.faces)]
                    report.append({'edge': e.index, 'end': j, 'vertex': v.round(5).tolist(), 'free': what,
                                   'probe': probe.round(5).tolist(), 'third faces': len(third)})
        cutters[+1 if e.convex else -1].append(cut)
    result = shape
    removed = added = 0.0
    for sign, cs in cutters.items():
        if not cs:
            continue
        tool = cs[0]
        for c in cs[1:]:
            tool = BRepAlgoAPI_Fuse(tool, c).Shape()
        v0 = volume(result)
        result = (BRepAlgoAPI_Cut(result, tool) if sign > 0 else BRepAlgoAPI_Fuse(result, tool)).Shape()
        dv = volume(result) - v0
        tv = volume(tool)
        if sign > 0:
            removed = -dv
            if dv > 1e-9 or -dv > tv * (1 + 1e-6) + 1e-9:
                return None, edges, 'corner joints: the cut moved the volume by %+.6f (cutters %.6f)' % (dv, tv)
        else:
            added = dv
            if dv < -1e-9 or dv > tv * (1 + 1e-6) + 1e-9:
                return None, edges, 'corner joints: the fuse moved the volume by %+.6f (cutters %.6f)' % (dv, tv)
    if solids(result) != 1 or not BRepCheck_Analyzer(result).IsValid():
        return None, edges, 'corner joints: built but not one valid solid'
    ex = TopExp_Explorer(result, TopAbs_SOLID)
    result = ex.Current() if ex.More() else result
    built = [e.rec for e in ok]
    n_prop = sum(1 for e in ok if e.rec.get('propagated'))
    outcome = 'ok corner joints: %d edges%s (%s), removed %.4f added %.4f mm3' % (
        len(ok), ' (%d by tangency)' % n_prop if n_prop else '',
        ', '.join('%s %d' % (k, v) for k, v in notes.items() if v), removed, added)
    if skipped:
        outcome += '; %d left: %s' % (len(skipped), '; '.join(sorted({e.why for e in skipped})))
    return result, built, outcome
