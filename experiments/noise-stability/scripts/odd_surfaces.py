"""Degenerate curved faces in STEP files: cylinders of huge radius (planes in all but name) and spindle tori.

    python -I odd_surfaces.py FILE.step [FILE.step ...]

Per file: the count of cylinder faces with radius over 1,000 mm and of torus faces whose major radius is below the
minor one, with the largest radius and the spindle tori's radii.
"""
import sys

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Torus
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS


def main():
    for path in sys.argv[1:]:
        reader = STEPControl_Reader()
        if reader.ReadFile(path) != IFSelect_RetDone or not reader.TransferRoots():
            print(path, 'unreadable')
            continue
        shape = reader.OneShape()
        huge, spindles, largest = 0, [], 0.0
        faces = TopExp_Explorer(shape, TopAbs_FACE)
        while faces.More():
            surface = BRepAdaptor_Surface(TopoDS.Face_s(faces.Current()))
            faces.Next()
            if surface.GetType() == GeomAbs_Cylinder:
                radius = surface.Cylinder().Radius()
                largest = max(largest, radius)
                huge += radius > 1000.0
            elif surface.GetType() == GeomAbs_Torus:
                torus = surface.Torus()
                if torus.MajorRadius() < torus.MinorRadius():
                    spindles.append((round(torus.MajorRadius(), 4), round(torus.MinorRadius(), 4)))
        name = path.replace('\\', '/').split('/')[-2]
        print(f'{name:40s} cylinders over 1000 mm: {huge} (largest {largest:.4g}); spindle tori: {spindles[:4]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
