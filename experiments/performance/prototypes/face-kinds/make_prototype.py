"""face_kinds without cadquery, for the engine's default path (flatface/rebuild_kernel.py).

The result check counts the faces of each kind of surface (report.json `face_kinds`) with cadquery, and importing
cadquery costs every process that checks a result 1.6-1.8 s of CPU, more when its files are not in the file cache
(10.5 s on one part of the profile). This does the same OCCT calls without cadquery:
- cadquery 2.8's `Shape.cast(shape).Faces()` lists the faces of `TopExp.MapShapes(shape, TopAbs_FACE)` in map order;
- `Face.geomType()` names each face from `BRepAdaptor_Surface(face).GetType()` (`shape_protocols.geom_LUT_FACE`);
- `Shape.cast` refuses a null shape with ValueError('Null TopoDS_Shape object').
So the counts, the names and the order of the kinds (the order report.json lists them in) are the same.

usage: python -I make_prototype.py <engine folder> <new folder>
       copies the engine (flatface/ and its top-level modules) and replaces face_kinds in the copy
"""
import os
import shutil
import sys

OLD = '''def face_kinds(shape):
    import cadquery as cq

    return Counter(face.geomType().lower() for face in cq.Shape.cast(shape).Faces())
'''

NEW = '''def face_kinds(shape):
    """How many faces of each kind of surface the shape has, the kinds in the order they first appear.

    The same as cadquery's `Counter(face.geomType().lower() for face in cq.Shape.cast(shape).Faces())`, without
    importing cadquery (1.6-1.8 s of CPU in each process that checks a result): its Faces() lists the faces of
    TopExp.MapShapes in map order, and geomType() names each one from BRepAdaptor_Surface(face).GetType().
    """
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import (GeomAbs_BezierSurface, GeomAbs_BSplineSurface, GeomAbs_Cone, GeomAbs_Cylinder,
                             GeomAbs_OffsetSurface, GeomAbs_OtherSurface, GeomAbs_Plane, GeomAbs_Sphere,
                             GeomAbs_SurfaceOfExtrusion, GeomAbs_SurfaceOfRevolution, GeomAbs_Torus)
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    if shape.IsNull():
        raise ValueError('Null TopoDS_Shape object')
    names = {GeomAbs_Plane: 'plane', GeomAbs_Cylinder: 'cylinder', GeomAbs_Cone: 'cone', GeomAbs_Sphere: 'sphere',
             GeomAbs_Torus: 'torus', GeomAbs_BezierSurface: 'bezier', GeomAbs_BSplineSurface: 'bspline',
             GeomAbs_SurfaceOfRevolution: 'revolution', GeomAbs_SurfaceOfExtrusion: 'extrusion',
             GeomAbs_OffsetSurface: 'offset', GeomAbs_OtherSurface: 'other'}
    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    return Counter(names[BRepAdaptor_Surface(TopoDS.Face_s(faces.FindKey(index))).GetType()]
                   for index in range(1, faces.Extent() + 1))
'''


def patched_kernel(text):
    """rebuild_kernel.py's text with the new face_kinds (in the file's own line endings)."""
    newline = '\r\n' if '\r\n' in text else '\n'
    old, new = OLD.replace('\n', newline), NEW.replace('\n', newline)
    if text.count(old) != 1:
        raise SystemExit('face_kinds in rebuild_kernel.py is not the one this prototype replaces')
    return text.replace(old, new)


def new_face_kinds():
    """The new face_kinds as a function, for checks."""
    from collections import Counter
    namespace = {'Counter': Counter}
    exec(NEW, namespace)
    return namespace['face_kinds']


def main():
    source, target = sys.argv[1:3]
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    path = os.path.join(target, 'flatface', 'rebuild_kernel.py')
    with open(path, encoding='utf-8', newline='') as f:
        text = f.read()
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(patched_kernel(text))
    print('face_kinds replaced in', path)


if __name__ == '__main__':
    main()
