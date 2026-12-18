"""Index of a solid's faces, edges and vertices, with the facts the grouping pass needs.

Read-only: nothing here changes the shape. Indices are 0-based positions in TopTools_IndexedMapOfShape order.
"""
import math

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools_WireExplorer
from OCP.GeomAbs import (GeomAbs_BSplineSurface, GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane,
                         GeomAbs_Sphere, GeomAbs_SurfaceOfExtrusion, GeomAbs_SurfaceOfRevolution, GeomAbs_Torus,
                         GeomAbs_Circle, GeomAbs_Ellipse, GeomAbs_BSplineCurve)
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.GeomLProp import GeomLProp_SLProps
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import (TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID,
                        TopAbs_VERTEX, TopAbs_WIRE)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape
from OCP.gp import gp_Pnt

SURFACE_KIND = {GeomAbs_Plane: 'plane', GeomAbs_Cylinder: 'cylinder', GeomAbs_Cone: 'cone', GeomAbs_Sphere: 'sphere',
                GeomAbs_Torus: 'torus', GeomAbs_BSplineSurface: 'bspline', GeomAbs_SurfaceOfRevolution: 'revolution',
                GeomAbs_SurfaceOfExtrusion: 'extrusion'}
CURVE_KIND = {GeomAbs_Line: 'line', GeomAbs_Circle: 'circle', GeomAbs_Ellipse: 'ellipse',
              GeomAbs_BSplineCurve: 'bspline'}


def read_step(path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise RuntimeError('cannot read ' + str(path))
    reader.TransferRoots()
    return reader.OneShape()


def only_solid(shape):
    solids = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_SOLID, solids)
    if solids.Extent() == 1:
        return TopoDS.Solid_s(solids.FindKey(1))
    return shape


def xyz(p):
    return np.array([p.X(), p.Y(), p.Z()])


def mapped(shape, kind):
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return found


def surface_normal(face, point):
    """Outward normal of `face` at the point of its surface nearest `point` (face orientation applied), and the
    distance from `point` to the surface."""
    surface = BRep_Tool.Surface_s(face)
    projector = GeomAPI_ProjectPointOnSurf(gp_Pnt(*point), surface)
    if projector.NbPoints() == 0:
        return None, math.inf
    u, v = projector.LowerDistanceParameters()
    props = GeomLProp_SLProps(surface, u, v, 1, 1e-9)
    if not props.IsNormalDefined():
        return None, projector.LowerDistance()
    n = xyz(props.Normal())
    if face.Orientation() == TopAbs_REVERSED:
        n = -n
    return n, projector.LowerDistance()


class BrepIndex:
    """Faces, edges and vertices of one solid with adjacency, kinds, plane normals, areas and tolerances."""

    def __init__(self, shape):
        self.shape = shape
        self.faces = mapped(shape, TopAbs_FACE)
        self.edges = mapped(shape, TopAbs_EDGE)
        self.vertices = mapped(shape, TopAbs_VERTEX)
        self.nf, self.ne, self.nv = self.faces.Extent(), self.edges.Extent(), self.vertices.Extent()
        e2f = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, e2f)
        self.edge_faces = [[] for _ in range(self.ne)]
        for i in range(1, e2f.Extent() + 1):
            e = self.edges.FindIndex(e2f.FindKey(i)) - 1
            for f in e2f.FindFromIndex(i):
                fi = self.faces.FindIndex(f) - 1
                if fi not in self.edge_faces[e]:
                    self.edge_faces[e].append(fi)
        self.face_edges = [[] for _ in range(self.nf)]
        self.face_vertices = [[] for _ in range(self.nf)]
        self.kind = []
        self.normal = np.full((self.nf, 3), np.nan)
        self.area = np.zeros(self.nf)
        self.centre = np.zeros((self.nf, 3))
        for fi in range(self.nf):
            face = self.face(fi)
            em = mapped(face, TopAbs_EDGE)
            self.face_edges[fi] = [self.edges.FindIndex(em.FindKey(k)) - 1 for k in range(1, em.Extent() + 1)]
            vm = mapped(face, TopAbs_VERTEX)
            self.face_vertices[fi] = [self.vertices.FindIndex(vm.FindKey(k)) - 1 for k in range(1, vm.Extent() + 1)]
            adaptor = BRepAdaptor_Surface(face)
            kind = SURFACE_KIND.get(adaptor.GetType(), 'other')
            self.kind.append(kind)
            props = GProp_GProps()
            BRepGProp.SurfaceProperties_s(face, props)
            self.area[fi] = props.Mass()
            self.centre[fi] = xyz(props.CentreOfMass())
            if kind == 'plane':
                n = xyz(adaptor.Plane().Axis().Direction())
                if face.Orientation() == TopAbs_REVERSED:
                    n = -n
                self.normal[fi] = n
        self.shells = mapped(shape, TopAbs_SHELL)
        self.face_shell = np.zeros(self.nf, int)
        for si in range(1, self.shells.Extent() + 1):
            fm = mapped(self.shells.FindKey(si), TopAbs_FACE)
            for k in range(1, fm.Extent() + 1):
                self.face_shell[self.faces.FindIndex(fm.FindKey(k)) - 1] = si - 1
        self.point = np.array([xyz(BRep_Tool.Pnt_s(self.vertex(k))) for k in range(self.nv)])
        self.vertex_tol = np.array([BRep_Tool.Tolerance_s(self.vertex(k)) for k in range(self.nv)])
        self.edge_tol = np.zeros(self.ne)
        self.edge_kind = []
        self.edge_ends = np.zeros((self.ne, 2), int)
        self.edge_length = np.zeros(self.ne)
        for ei in range(self.ne):
            edge = self.edge(ei)
            self.edge_tol[ei] = BRep_Tool.Tolerance_s(edge)
            if BRep_Tool.Degenerated_s(edge):
                self.edge_kind.append('degenerated')
            else:
                self.edge_kind.append(CURVE_KIND.get(BRepAdaptor_Curve(edge).GetType(), 'other'))
            first, last = TopExp.FirstVertex_s(edge), TopExp.LastVertex_s(edge)
            self.edge_ends[ei] = (self.vertices.FindIndex(first) - 1, self.vertices.FindIndex(last) - 1)
            props = GProp_GProps()
            BRepGProp.LinearProperties_s(edge, props)
            self.edge_length[ei] = props.Mass()
        self.vertex_edges = [[] for _ in range(self.nv)]
        for ei in range(self.ne):
            for v in set(self.edge_ends[ei].tolist()):
                self.vertex_edges[v].append(ei)

    def face(self, fi):
        return TopoDS.Face_s(self.faces.FindKey(fi + 1))

    def edge(self, ei):
        return TopoDS.Edge_s(self.edges.FindKey(ei + 1))

    def vertex(self, vi):
        return TopoDS.Vertex_s(self.vertices.FindKey(vi + 1))

    def other_face(self, ei, fi):
        fs = self.edge_faces[ei]
        if len(fs) != 2:
            return None
        return fs[1] if fs[0] == fi else fs[0]

    def face_neighbours(self, fi):
        out = set()
        for ei in self.face_edges[fi]:
            o = self.other_face(ei, fi)
            if o is not None and o != fi:
                out.add(o)
        return out

    def ordered_wires(self, fi, forward=False):
        """Each wire of face fi as a list of (edge index, orientation in the wire) in wire order. With forward=True
        the face is explored as FORWARD (orientations relative to its surface), else as it sits in the shell."""
        face = self.face(fi)
        if forward:
            face = TopoDS.Face_s(face.Oriented(TopAbs_FORWARD))
        wires = []
        explorer = TopExp_Explorer(face, TopAbs_WIRE)
        while explorer.More():
            wire = TopoDS.Wire_s(explorer.Current())
            walk = BRepTools_WireExplorer(wire, face)
            seq = []
            while walk.More():
                e = walk.Current()
                # the edge's own orientation in the wire: WireExplorer.Orientation() gets a closed edge (a full
                # circle hole) wrong
                seq.append((self.edges.FindIndex(e) - 1, e.Orientation()))
                walk.Next()
            wires.append(seq)
            explorer.Next()
        return wires
