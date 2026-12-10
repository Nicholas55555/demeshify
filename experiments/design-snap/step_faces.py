"""List the analytic faces of a STEP file (or compare two): surface kind and parameters, area, a point on the face, and
the edges that state a gap (tolerance above 1e-6 mm).

usage: python -I step_faces.py <step> [--json OUT] [--all]
"""
import argparse
import json
import math
import sys

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape

KINDS = {GeomAbs_Plane: 'plane', GeomAbs_Cylinder: 'cylinder', GeomAbs_Cone: 'cone', GeomAbs_Sphere: 'sphere',
         GeomAbs_Torus: 'torus'}


def read(path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise SystemExit(f'cannot read {path}')
    reader.TransferRoots()
    return reader.OneShape()


def triple(xyz):
    return [xyz.X(), xyz.Y(), xyz.Z()]


def face_record(face):
    adaptor = BRepAdaptor_Surface(face)
    kind = KINDS.get(adaptor.GetType(), 'other')
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    area = props.Mass()
    umin, umax, vmin, vmax = BRepTools.UVBounds_s(face)
    point = adaptor.Value((umin + umax) / 2, (vmin + vmax) / 2)
    centre = props.CentreOfMass()
    record = {'kind': kind, 'area': area, 'point': triple(point), 'centre': triple(centre)}
    if kind == 'plane':
        plane = adaptor.Plane()
        normal = triple(plane.Axis().Direction())
        location = triple(plane.Location())
        record.update(normal=normal, level=sum(a * b for a, b in zip(normal, location)))
    elif kind == 'cylinder':
        cyl = adaptor.Cylinder()
        record.update(axis=triple(cyl.Axis().Direction()), origin=triple(cyl.Location()), radius=cyl.Radius())
    elif kind == 'cone':
        cone = adaptor.Cone()
        record.update(axis=triple(cone.Axis().Direction()), origin=triple(cone.Location()), radius=cone.RefRadius(),
                      half_angle_deg=math.degrees(cone.SemiAngle()), apex=triple(cone.Apex()))
    elif kind == 'sphere':
        sphere = adaptor.Sphere()
        record.update(origin=triple(sphere.Location()), radius=sphere.Radius())
    elif kind == 'torus':
        torus = adaptor.Torus()
        record.update(axis=triple(torus.Axis().Direction()), origin=triple(torus.Location()),
                      major=torus.MajorRadius(), minor=torus.MinorRadius())
    else:
        record['type'] = int(adaptor.GetType())
    return record


def survey(path):
    shape = read(path)
    faces = []
    explorer = TopExp_Explorer(shape, TopAbs_FACE)
    while explorer.More():
        faces.append(face_record(TopoDS.Face_s(explorer.Current())))
        explorer.Next()
    edges = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, edges)
    gaps = []
    for index in range(1, edges.Extent() + 1):
        tolerance = BRep_Tool.Tolerance_s(TopoDS.Edge_s(edges.FindKey(index)))
        if tolerance > 1e-6:
            gaps.append(tolerance)
    return {'faces': faces, 'gap_edges': len(gaps), 'largest_gap': max(gaps, default=0.0), 'edges': edges.Extent()}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('step')
    parser.add_argument('--json')
    parser.add_argument('--all', action='store_true', help='print planes too')
    args = parser.parse_args()
    data = survey(args.step)
    from collections import Counter
    print('faces', len(data['faces']), dict(Counter(face['kind'] for face in data['faces'])), 'edges', data['edges'],
          'gap edges', data['gap_edges'], 'largest gap', data['largest_gap'])
    for index, face in enumerate(data['faces']):
        if face['kind'] == 'plane' and not args.all:
            continue
        extra = {k: (round(v, 7) if isinstance(v, float) else [round(x, 7) for x in v] if isinstance(v, list) else v)
                 for k, v in face.items() if k not in ('kind', 'area', 'point', 'centre')}
        print(f"F{index:<5d} {face['kind']:9s} area {face['area']:9.4f} at {[round(x, 3) for x in face['point']]} {extra}")
    if args.json:
        with open(args.json, 'w', encoding='utf-8') as handle:
            json.dump(data, handle)
