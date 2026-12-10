"""Does ShapeFix_Wire.FixShifted repair faces on periodic surfaces whose curves are a period off? On a BRep file.

    python -I fix_shifted_check.py FILE.brep

For every cylinder, cone and torus face: its area (adaptive), then FixShifted on each of its wires, then its area
again and whether it is valid. Also the volume of the whole solid before and after.
"""
import sys

from OCP.BRep import BRep_Builder
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Torus
from OCP.GProp import GProp_GProps
from OCP.ShapeFix import ShapeFix_Wire
from OCP.TopAbs import TopAbs_FACE, TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Shape


def area(face):
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props, 1e-9, False)
    return props.Mass()


def volume(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, 1e-9, False, False)
    return props.Mass()


def main():
    shape = TopoDS_Shape()
    BRepTools.Read_s(shape, sys.argv[1], BRep_Builder())
    print(f'volume before {volume(shape):.4f}')
    faces = TopExp_Explorer(shape, TopAbs_FACE)
    changed = 0
    while faces.More():
        face = TopoDS.Face_s(faces.Current())
        faces.Next()
        if BRepAdaptor_Surface(face).GetType() not in (GeomAbs_Cylinder, GeomAbs_Cone, GeomAbs_Torus):
            continue
        before = area(face)
        fixed = False
        wires = TopExp_Explorer(face, TopAbs_WIRE)
        while wires.More():
            wire = TopoDS.Wire_s(wires.Current())
            wires.Next()
            fixer = ShapeFix_Wire(wire, face, 1e-7)
            fixed |= bool(fixer.FixShifted())
        after = area(face)
        if fixed or abs(after - before) > 1e-6:
            changed += 1
            print(f'  face fixed: area {before:.4f} -> {after:.4f}, valid {BRepCheck_Analyzer(face).IsValid()}')
    print(f'{changed} faces changed; volume after {volume(shape):.4f}; solid valid {BRepCheck_Analyzer(shape).IsValid()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
