"""List the edges of the faces nearest to given points in one or more STEP files: curve kind, length, stated gap,
end points, and the face across.

usage: python -I face_edges.py <x,y,z> <step> [<step> ...]
"""
import sys

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.gp import gp_Pnt
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

KIND = {0: 'line', 1: 'circle', 2: 'ellipse', 6: 'bspline'}
SURF = {0: 'plane', 1: 'cylinder', 2: 'cone', 3: 'sphere', 4: 'torus', 6: 'bspline'}


def read(path):
    reader = STEPControl_Reader()
    assert reader.ReadFile(path) == IFSelect_RetDone
    reader.TransferRoots()
    return reader.OneShape()


point = [float(v) for v in sys.argv[1].split(',')]
for path in sys.argv[2:]:
    shape = read(path)
    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    edge_faces = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, edge_faces)
    probe = BRepBuilderAPI_MakeVertex(gp_Pnt(*point)).Vertex()
    best = min(range(1, faces.Extent() + 1),
               key=lambda i: BRepExtrema_DistShapeShape(probe, faces.FindKey(i)).Value())
    face = TopoDS.Face_s(faces.FindKey(best))
    print(f'== {path.split("/")[-1]}: face {best - 1} {SURF.get(int(BRepAdaptor_Surface(face).GetType()), "other")}')
    edges = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(face, TopAbs_EDGE, edges)
    for j in range(1, edges.Extent() + 1):
        edge = TopoDS.Edge_s(edges.FindKey(j))
        if BRep_Tool.Degenerated_s(edge):
            continue
        curve = BRepAdaptor_Curve(edge)
        props = GProp_GProps()
        BRepGProp.LinearProperties_s(edge, props)
        a, b = curve.Value(curve.FirstParameter()), curve.Value(curve.LastParameter())
        across = []
        found = edge_faces.FindFromKey(edge)
        for other in [found.First(), found.Last()] if found.Size() else []:
            index = faces.FindIndex(other) - 1
            if index != best - 1:
                across.append((index, SURF.get(int(BRepAdaptor_Surface(TopoDS.Face_s(other)).GetType()), 'other')))
        tol = BRep_Tool.Tolerance_s(edge)
        print(f'   {KIND.get(int(curve.GetType()), "other"):8s} len {props.Mass():8.4f} {"gap %.1e" % tol if tol > 1e-6 else "exact  ":11s} '
              f'({a.X():.4f}, {a.Y():.4f}, {a.Z():.4f}) -> ({b.X():.4f}, {b.Y():.4f}, {b.Z():.4f}) across {sorted(set(across))}')
