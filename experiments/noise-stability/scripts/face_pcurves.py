"""The curves on its surface of every edge of the faces of a BRep file that lie on a cylinder of a given radius.

    python -I face_pcurves.py FILE.brep RADIUS [CENTRE_X [CENTRE_Y CENTRE_Z]]

RADIUS 0 takes every cylinder and torus face; with a full centre, only those whose centre of area lies within 1.5 mm.
Per face: its area (adaptive), and per wire, in wire order, each edge's (u, v) at start, middle and end of its curve
on the face, with u in degrees. A wire whose curves jump by a period between one edge and the next, or a seam pair
that is not 360 degrees apart, shows here.
"""
import math
import sys

from OCP.BRep import BRep_Builder
from OCP.BRepAdaptor import BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools, BRepTools_WireExplorer
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Torus
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_FACE, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shape


def main():
    shape = TopoDS_Shape()
    BRepTools.Read_s(shape, sys.argv[1], BRep_Builder())
    radius = float(sys.argv[2])
    centre_x = float(sys.argv[3]) if len(sys.argv) > 3 else None
    centre_yz = (float(sys.argv[4]), float(sys.argv[5])) if len(sys.argv) > 5 else None
    faces = TopExp_Explorer(shape, TopAbs_FACE)
    while faces.More():
        face = TopoDS.Face_s(faces.Current())
        faces.Next()
        surface = BRepAdaptor_Surface(face)
        kind = surface.GetType()
        if kind == GeomAbs_Cylinder:
            r, label = surface.Cylinder().Radius(), f'cylinder R {surface.Cylinder().Radius():.5f}'
        elif kind == GeomAbs_Torus:
            r = surface.Torus().MinorRadius()
            label = f'torus R {surface.Torus().MajorRadius():.5f} r {r:.5f}'
        else:
            continue
        if radius > 0 and abs(r - radius) > 1e-3:
            continue
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props, 1e-9, False)
        centre = props.CentreOfMass()
        if centre_x is not None and abs(centre.X() - centre_x) > 1.5:
            continue
        if centre_yz is not None and (abs(centre.Y() - centre_yz[0]) > 1.5 or abs(centre.Z() - centre_yz[1]) > 1.5):
            continue
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
        print(f'face ({label}): area {props.Mass():.3f}, centre ({centre.X():.3f}, {centre.Y():.3f}, {centre.Z():.3f}), '
              f'orientation {int(face.Orientation())}, u [{math.degrees(u0):.3f}, {math.degrees(u1):.3f}], '
              f'v [{v0:.4f}, {v1:.4f}]')
        wires = TopExp_Explorer(face, TopAbs_WIRE)
        number = 0
        while wires.More():
            wire = TopoDS.Wire_s(wires.Current())
            wires.Next()
            number += 1
            walker = BRepTools_WireExplorer(wire, face)
            print(f'  wire {number}')
            while walker.More():
                edge = walker.Current()
                walker.Next()
                curve = BRepAdaptor_Curve2d(edge, face)
                a, b = curve.FirstParameter(), curve.LastParameter()
                points = [curve.Value(t) for t in (a, (a + b) / 2, b)]
                if int(edge.Orientation()) == 1:
                    points = points[::-1]
                text = ' -> '.join(f'({math.degrees(p.X()):8.3f}, {p.Y():.4f})' for p in points)
                print(f'    edge {"R" if int(edge.Orientation()) == 1 else "F"}: {text}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
