"""Test parts for bicubic_step.py's closed faces and degenerate edges, written as OpenCascade writes NURBS: every
face converted to a B-spline (BRepBuilderAPI_NurbsConvert), so that the curved ones are rational.

usage: python -I make_cases.py <out folder>

- sphere.step: a sphere R 10. Its face is closed one way (a seam) and shrinks to a point at both poles.
- torus.step: a torus R 20 r 4. Its face is closed both ways (two seams).
- ring-fillet.step: a cylinder R 10 x 10 with an r 2 fillet on its top edge. The fillet is closed one way.
- dome.step: a dome revolved from a B-spline profile curve. Its face is closed one way, with a point at the top.
"""
import os
import sys

from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire, \
    BRepBuilderAPI_NurbsConvert
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeRevol, BRepPrimAPI_MakeSphere, BRepPrimAPI_MakeTorus
from OCP.GeomAPI import GeomAPI_PointsToBSpline
from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.GeomAbs import GeomAbs_Circle


def nurbs(shape):
    return BRepBuilderAPI_NurbsConvert(shape, True).Shape()


def write(shape, path):
    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    writer.Write(path)
    print('wrote', path)


def ring_fillet():
    cylinder = BRepPrimAPI_MakeCylinder(10.0, 10.0).Shape()
    fillet = BRepFilletAPI_MakeFillet(cylinder)
    explorer = TopExp_Explorer(cylinder, TopAbs_EDGE)
    while explorer.More():
        edge = TopoDS.Edge_s(explorer.Current())
        curve = BRepAdaptor_Curve(edge)
        if curve.GetType() == GeomAbs_Circle and curve.Value(curve.FirstParameter()).Z() > 9.0:
            fillet.Add(2.0, edge)
        explorer.Next()
    return fillet.Shape()


def dome():
    points = TColgp_Array1OfPnt(1, 5)
    for index, (x, z) in enumerate(((0.0, 12.0), (4.0, 11.0), (8.0, 8.0), (10.5, 4.0), (12.0, 0.0)), start=1):
        points.SetValue(index, gp_Pnt(x, 0.0, z))
    profile = GeomAPI_PointsToBSpline(points).Curve()
    top, rim, centre = gp_Pnt(0, 0, 12), gp_Pnt(12, 0, 0), gp_Pnt(0, 0, 0)
    wire = BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(profile).Edge(), BRepBuilderAPI_MakeEdge(rim, centre).Edge(),
                                   BRepBuilderAPI_MakeEdge(centre, top).Edge()).Wire()
    face = BRepBuilderAPI_MakeFace(wire, True).Face()
    return BRepPrimAPI_MakeRevol(face, gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))).Shape()


def main():
    folder = sys.argv[1]
    os.makedirs(folder, exist_ok=True)
    write(nurbs(BRepPrimAPI_MakeSphere(10.0).Shape()), os.path.join(folder, 'sphere.step'))
    write(nurbs(BRepPrimAPI_MakeTorus(20.0, 4.0).Shape()), os.path.join(folder, 'torus.step'))
    write(nurbs(ring_fillet()), os.path.join(folder, 'ring-fillet.step'))
    write(nurbs(dome()), os.path.join(folder, 'dome.step'))


if __name__ == '__main__':
    main()
