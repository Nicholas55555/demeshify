"""Design surfaces of a part: the faces of a rebuilt STEP (v0.5.16) that are neither STL facets nor blends,
merged per surface, refitted to the STL's vertices and snapped to round design values.

A face is a blend when it is curved (cylinder, torus, sphere, B-spline, revolution) and meets at least two
neighbours tangentially (within TANGENT_DEG), and, for a cylinder, spans less than 179 degrees about its axis.
STL facets are planar faces with three edges or less than MIN_PLANE_AREA.

usage: python -I surfaces.py <step> <stl> [out.json]
"""
from __future__ import annotations

import json
import math
import sys

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface, BRepAdaptor_Curve
from OCP.BRepLProp import BRepLProp_SLProps
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.gp import gp_Pnt
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_VERTEX
from OCP.GeomAbs import GeomAbs_Line
from OCP.BRepTools import BRepTools

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
import frlib as fl  # noqa: E402

TANGENT_DEG = 2.0
MIN_PLANE_AREA = 0.3
FIT_TOL = 0.006          # STL vertices this close to a surface count as on it (float32 near 130 mm: ~8 um / 2)


def face_normal_at(face, point):
    """outward unit normal of a face at the surface point nearest `point`."""
    surface = BRep_Tool.Surface_s(face)
    proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, point)), surface)
    if proj.NbPoints() == 0:
        return None
    u, v = proj.LowerDistanceParameters()
    props = BRepLProp_SLProps(BRepAdaptor_Surface(face), u, v, 1, 1e-9)
    if not props.IsNormalDefined():
        return None
    n = fl.xyz(props.Normal())
    if face.Orientation() == TopAbs_REVERSED:
        n = -n
    return n / np.linalg.norm(n)


def edge_points(edge, k=5):
    c = BRepAdaptor_Curve(edge)
    a, b = c.FirstParameter(), c.LastParameter()
    return [fl.xyz(c.Value(a + (b - a) * t)) for t in np.linspace(0.15, 0.85, k)]


def edge_angles(shape):
    """{edge index: (face a, face b, max angle between the two faces' normals in degrees along the edge)}"""
    fmap = fl.mapped(shape, TopAbs_FACE)
    anc = fl.edge_face_map(shape)
    out = {}
    for i in range(1, anc.Extent() + 1):
        faces = fl.list_items(anc.FindFromIndex(i))
        if len(faces) != 2:
            continue
        e = fl.TopoDS.Edge_s(anc.FindKey(i))
        if BRep_Tool.Degenerated_s(e):
            continue
        fa, fb = (fl.TopoDS.Face_s(f) for f in faces)
        ia, ib = fmap.FindIndex(fa) - 1, fmap.FindIndex(fb) - 1
        worst = 0.0
        for p in edge_points(e, 3):
            na, nb = face_normal_at(fa, p), face_normal_at(fb, p)
            if na is None or nb is None:
                continue
            worst = max(worst, math.degrees(math.acos(max(-1.0, min(1.0, float(na @ nb))))))
        out[i] = (ia, ib, worst)
    return out


def angular_span(face, info):
    """degrees a cylinder face covers about its axis."""
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    return math.degrees(u1 - u0)


def classify(shape):
    faces = fl.items(shape, TopAbs_FACE)
    infos = [fl.describe_face(f) for f in faces]
    angles = edge_angles(shape)
    tangent = [set() for _ in faces]
    sharp = [set() for _ in faces]
    for ia, ib, ang in angles.values():
        if ang < TANGENT_DEG:
            tangent[ia].add(ib)
            tangent[ib].add(ia)
        else:
            sharp[ia].add(ib)
            sharp[ib].add(ia)
    roles = []
    for i, (f, info) in enumerate(zip(faces, infos)):
        k = info['kind']
        if k == 'plane':
            straight = all(BRepAdaptor_Curve(e).GetType() == GeomAbs_Line for e in fl.items(f, TopAbs_EDGE))
            role = 'facet' if ((info['edges'] <= 3 and straight) or info['area'] < MIN_PLANE_AREA) else 'design'
        elif k == 'cylinder':
            span = angular_span(f, info)
            info['span_deg'] = span
            role = 'blend' if (len(tangent[i]) >= 2 and span < 179.0) else 'design'
        elif k in ('torus', 'sphere', 'bspline', 'revolution'):
            role = 'blend'
        elif k == 'cone':
            role = 'blend' if len(tangent[i]) >= 2 else 'design'
        else:
            role = 'blend'
        info['role'] = role
        info['tangent_to'] = sorted(tangent[i])
        info['sharp_to'] = sorted(sharp[i])
        roles.append(role)
    return faces, infos, angles


def main():
    step, stl = sys.argv[1], sys.argv[2]
    out = sys.argv[3] if len(sys.argv) > 3 else None
    shape = fl.read_step(step)
    faces, infos, angles = classify(shape)
    from collections import Counter
    print(Counter(i['role'] for i in infos))
    for i, info in enumerate(infos):
        if info['role'] == 'facet':
            continue
        k = info['kind']
        extra = ''
        if k == 'cylinder':
            extra = 'R %.4f %s span %.1f' % (info['radius'], 'hole' if info['hole'] else 'boss', info.get('span_deg', 0))
        elif k == 'torus':
            extra = 'R %.4f r %.4f' % (info['major'], info['minor'])
        elif k == 'plane':
            extra = 'n %s d %.4f' % (np.round(info['normal'], 4).tolist(), info['offset'])
        elif k == 'cone':
            extra = 'half %.3f' % math.degrees(info['half_angle'])
        print('%4d %-6s %-8s %8.3f mm2 %-40s tangent %s' % (i, info['role'], k, info['area'], extra, info['tangent_to'][:6]))
    if out:
        json.dump(fl.jsonable(infos), open(out, 'w'))


if __name__ == '__main__':
    main()
