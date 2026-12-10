"""Faces that change between a solid and the same solid reopened from its STEP file, matched by order.

    python -I moved_faces.py BUILT.brep REOPENED.brep

Per face whose area moves by more than 1e-6 mm2, or whose surface changes kind, or that the kernel refuses in the
reopened solid: its number, kind (and radii), the two areas, the centre, and its (u, v) bounds in both.
"""
import math
import sys

from OCP.BRep import BRep_Builder
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Torus
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shape


def faces_of(path):
    shape = TopoDS_Shape()
    BRepTools.Read_s(shape, path, BRep_Builder())
    out = []
    explorer = TopExp_Explorer(shape, TopAbs_FACE)
    while explorer.More():
        face = TopoDS.Face_s(explorer.Current())
        explorer.Next()
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props, 1e-9, False)
        surface = BRepAdaptor_Surface(face)
        kind = str(surface.GetType()).split('.')[-1].replace('GeomAbs_', '')
        if surface.GetType() == GeomAbs_Cylinder:
            kind += f' R {surface.Cylinder().Radius():.6g}'
        elif surface.GetType() == GeomAbs_Torus:
            kind += f' R {surface.Torus().MajorRadius():.5f} r {surface.Torus().MinorRadius():.5f}'
        bounds = BRepTools.UVBounds_s(face)
        out.append((face, kind, props.Mass(), props.CentreOfMass(), bounds))
    return shape, out


def main():
    _, built = faces_of(sys.argv[1])
    shape, reopened = faces_of(sys.argv[2])
    analyzer = BRepCheck_Analyzer(shape, True)
    print(f'faces {len(built)} -> {len(reopened)}; reopened solid valid {analyzer.IsValid()}')
    for index, (one, two) in enumerate(zip(built, reopened), start=1):
        refused = not BRepCheck_Analyzer(two[0], True).IsValid()
        if abs(one[2] - two[2]) <= 1e-6 and one[1].split()[0] == two[1].split()[0] and not refused:
            continue
        c = one[3]
        u0, u1, v0, v1 = one[4]
        p0, p1, q0, q1 = two[4]
        print(f'face {index}: {one[1]} -> {two[1]}; area {one[2]:.6f} -> {two[2]:.6f}; centre ({c.X():.3f}, {c.Y():.3f}, '
              f'{c.Z():.3f}); refused {refused}; u [{math.degrees(u0):.4f}, {math.degrees(u1):.4f}] -> '
              f'[{math.degrees(p0):.4f}, {math.degrees(p1):.4f}], v [{v0:.4f}, {v1:.4f}] -> [{q0:.4f}, {q1:.4f}]')
    return 0


if __name__ == '__main__':
    sys.exit(main())
