"""The curved faces of a snapped STEP whose surface changed against v0.5.16, for a Fusion check: kind, old and new
values, a point on the face (mm), its area, and the relations the design-snap pass gave its surface.

usage: python -I changed_faces.py <new step> <v0.5.16 step> <snap report json> [--json OUT] [--min-change MM]
"""
import argparse
import json
import math

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus
from OCP.gp import gp_Pnt
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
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
    return np.array([xyz.X(), xyz.Y(), xyz.Z()])


def point_on(face):
    """A point on the face itself: the centroid of its largest mesh triangle, put onto the surface."""
    BRepMesh_IncrementalMesh(face, 0.02, False, 0.3, True)
    location = TopLoc_Location()
    mesh = BRep_Tool.Triangulation_s(face, location)
    if mesh is None:
        return None
    transform = location.Transformation()
    best, best_area = None, -1.0
    for index in range(1, mesh.NbTriangles() + 1):
        a, b, c = mesh.Triangle(index).Get()
        p = [triple(mesh.Node(k).Transformed(transform)) for k in (a, b, c)]
        area = float(np.linalg.norm(np.cross(p[1] - p[0], p[2] - p[0]))) / 2
        if area > best_area:
            best, best_area = (p[0] + p[1] + p[2]) / 3, area
    projector = GeomAPI_ProjectPointOnSurf(gp_Pnt(*best), BRep_Tool.Surface_s(face))
    return triple(projector.NearestPoint()) if projector.NbPoints() else best


def faces_of(path):
    shape = read(path)
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, found)
    out = []
    for index in range(1, found.Extent() + 1):
        face = TopoDS.Face_s(found.FindKey(index))
        adaptor = BRepAdaptor_Surface(face)
        kind = KINDS.get(adaptor.GetType())
        if kind in (None, 'plane'):
            continue
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, props)
        record = {'index': index - 1, 'kind': kind, 'area': props.Mass(), 'centre': triple(props.CentreOfMass()),
                  'face': face}
        if kind == 'cylinder':
            s = adaptor.Cylinder()
            record.update(axis=triple(s.Axis().Direction()), origin=triple(s.Location()), radius=s.Radius())
        elif kind == 'cone':
            s = adaptor.Cone()
            record.update(axis=triple(s.Axis().Direction()), origin=triple(s.Apex()), radius=s.RefRadius(),
                          angle=math.degrees(s.SemiAngle()))
        elif kind == 'torus':
            s = adaptor.Torus()
            record.update(axis=triple(s.Axis().Direction()), origin=triple(s.Location()), radius=s.MinorRadius(),
                          major=s.MajorRadius())
        else:
            s = adaptor.Sphere()
            record.update(axis=np.array([0.0, 0.0, 1.0]), origin=triple(s.Location()), radius=s.Radius())
        out.append(record)
    return out


def axis_offset(one, two):
    """How far apart two faces' axis lines are (the larger of the two directions' and positions' differences)."""
    turn = math.acos(min(1.0, abs(float(one['axis'] @ two['axis']))))
    offset = two['origin'] - one['origin']
    if one['kind'] in ('cylinder',):
        offset = offset - (offset @ one['axis']) * one['axis']
    return turn, float(np.linalg.norm(offset))


def describe(record):
    axis = np.round(record['axis'], 7).tolist()
    origin = np.round(record['origin'], 7).tolist()
    if record['kind'] == 'cylinder':
        return f"cylinder axis {axis} through {origin} R {record['radius']:.7f}"
    if record['kind'] == 'cone':
        return f"cone axis {axis} apex {origin} half angle {record['angle']:.6f} deg"
    if record['kind'] == 'torus':
        return f"torus axis {axis} centre {origin} R {record['major']:.7f} r {record['radius']:.7f}"
    return f"sphere centre {origin} r {record['radius']:.7f}"


def relations_of(record, report):
    """The kept relations of the snapped surface this face lies on (matched by kind, axis line and size)."""
    out = set()
    for item in report.get('changed', []):
        params = item.get('params')
        if not params or params['kind'] != record['kind']:
            continue
        axis = np.asarray(params['axis'] if params['axis'] is not None else [0, 0, 1], dtype=float)
        point = np.asarray(params['point'], dtype=float)
        if record['kind'] != 'sphere' and abs(abs(float(axis @ record['axis'])) - 1) > 1e-9:
            continue
        offset = record['origin'] - point
        if record['kind'] == 'cylinder':
            offset = offset - (offset @ axis) * axis
        if np.linalg.norm(offset) > 1e-6 or abs(params['radius'] - record['radius']) > 1e-6:
            continue
        out.update(item['relations'])
    return sorted(out)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('new')
    parser.add_argument('old')
    parser.add_argument('report')
    parser.add_argument('--json')
    parser.add_argument('--min-change', type=float, default=1e-7)
    args = parser.parse_args()
    report = json.load(open(args.report, encoding='utf-8'))
    new, old = faces_of(args.new), faces_of(args.old)
    rows = []
    for record in new:
        same_kind = [o for o in old if o['kind'] == record['kind']]
        if not same_kind:
            continue
        match = min(same_kind, key=lambda o: float(np.linalg.norm(o['centre'] - record['centre']))
                    + abs(o['area'] - record['area']) / max(o['area'], record['area'], 1e-9))
        turn, offset = axis_offset(match, record)
        change = max(abs(match['radius'] - record['radius']), offset, turn * 10.0,
                     abs(match.get('major', 0.0) - record.get('major', 0.0)),
                     math.radians(abs(match.get('angle', 0.0) - record.get('angle', 0.0))))
        if change <= args.min_change:
            continue
        point = point_on(record['face'])
        rows.append({'face': record['index'], 'kind': record['kind'], 'area_mm2': round(record['area'], 4),
                     'point_mm': [round(float(x), 4) for x in point], 'now': describe(record), 'was': describe(match),
                     'was_face': match['index'], 'was_area_mm2': round(match['area'], 4),
                     'relations': relations_of(record, report), 'change_mm': change})
    rows.sort(key=lambda row: -row['area_mm2'])
    for row in rows:
        print(f"F{row['face']:<5d} {row['kind']:8s} area {row['area_mm2']:9.4f} (was {row['was_area_mm2']:.4f}) at "
              f"{row['point_mm']}  {row['relations']}\n        now {row['now']}\n        was {row['was']}")
    if args.json:
        with open(args.json, 'w', encoding='utf-8') as handle:
            json.dump(rows, handle, indent=1)


if __name__ == '__main__':
    main()
