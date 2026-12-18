"""Merge faces split by splice seams back into one: neighbouring faces on the same plane or cylinder (within --tol)
become one face, so a Fusion offset of the plane moves all of it (013 v1: the bottom plane z = 12 was split at a seam
into 3,566 + 53 mm2, and an offset of the picked face left a step).

Only those faces may merge: ShapeUpgrade_UnifySameDomain runs with every other edge kept (KeepShapes), so nothing
else in the solid changes. The result is kept only if it is one valid solid whose mesh volume stays within 0.05 mm3.

usage: python -I seam_merge.py <in.step> <out.step> [--fr <feature-rebuild dir>] [--tol 0.005] [--ang 1e-4]
       [--only-largest N]   (merge only the N largest groups: a conservative merge)
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import json
import math
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def _arg(flag, default, cast=str):
    if flag in sys.argv:
        k = sys.argv.index(flag)
        v = sys.argv[k + 1]
        del sys.argv[k:k + 2]
        return cast(v)
    return default


FR = os.path.abspath(_arg('--fr', os.path.normpath(os.path.join(HERE, '..', 'feature-rebuild'))))
sys.path.insert(0, FR)

import numpy as np                                                         # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Surface                             # noqa: E402
from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Torus   # noqa: E402
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain                   # noqa: E402
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID               # noqa: E402
from OCP.TopTools import TopTools_MapOfShape                                # noqa: E402

import frlib as fl                                                          # noqa: E402


def _vec(d):
    return np.array([d.X(), d.Y(), d.Z()])


def surface_key(face):
    s = BRepAdaptor_Surface(face)
    k = s.GetType()
    if k == GeomAbs_Plane:
        p = s.Plane()
        n = _vec(p.Axis().Direction())
        return ('plane', n, float(n @ _vec(p.Location())))
    if k == GeomAbs_Cylinder:
        c = s.Cylinder()
        return ('cylinder', _vec(c.Axis().Direction()), _vec(c.Axis().Location()), c.Radius())
    if k == GeomAbs_Cone:
        c = s.Cone()
        return ('cone', _vec(c.Axis().Direction()), _vec(c.Apex()), abs(c.SemiAngle()))
    if k == GeomAbs_Torus:
        t = s.Torus()
        return ('torus', _vec(t.Axis().Direction()), _vec(t.Axis().Location()), t.MajorRadius(), t.MinorRadius())
    return None


def same_surface(a, b, tol, ang):
    if a is None or b is None or a[0] != b[0]:
        return False
    cos_tol = math.cos(ang)
    if a[0] == 'plane':
        dot = float(a[1] @ b[1])
        if abs(dot) < cos_tol:
            return False
        return abs(a[2] - math.copysign(1.0, dot) * b[2]) <= tol
    dot = float(a[1] @ b[1])
    if abs(dot) < cos_tol:
        return False
    if a[0] == 'cylinder':
        if abs(a[3] - b[3]) > tol:
            return False
        d = b[2] - a[2]
        off = np.linalg.norm(d - (d @ a[1]) * a[1])    # distance between the two axis lines
        return off <= tol
    if a[0] == 'cone':                                 # same apex, axis line and half angle
        return np.linalg.norm(a[2] - b[2]) <= tol and abs(a[3] - b[3]) <= ang
    if a[0] == 'torus':                                # same centre, axis and radii
        return (np.linalg.norm(a[2] - b[2]) <= tol and abs(a[3] - b[3]) <= tol and abs(a[4] - b[4]) <= tol)
    return False


def mesh_volume(shape, deflection=0.001):
    p, t, _ = fl.tessellate(shape, deflection, 0.05)
    a_, b_, c_ = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    return float(np.einsum('ij,ij->i', a_, np.cross(b_, c_)).sum() / 6.0)


def _pairs(shape, tol, ang):
    """(faces, seam edges per face pair, face groups) of neighbouring faces on one plane or cylinder"""
    faces = fl.items(shape, TopAbs_FACE)
    keys = [surface_key(f) for f in faces]
    fmap = fl.mapped(shape, TopAbs_FACE)
    anc = fl.edge_face_map(shape)
    seam = {}
    edges = []
    for i in range(1, anc.Extent() + 1):
        e = anc.FindKey(i)
        edges.append(e)
        fs = sorted(set(fmap.FindIndex(x) - 1 for x in fl.list_items(anc.FindFromIndex(i))))
        if len(fs) == 2 and same_surface(keys[fs[0]], keys[fs[1]], tol, ang):
            seam.setdefault(tuple(fs), []).append(e)
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a_, b_ in seam:
        ra, rb = find(a_), find(b_)
        if ra != rb:
            parent[ra] = rb
    groups = {}
    for a_, b_ in seam:
        groups.setdefault(find(a_), set()).update((a_, b_))
    return faces, edges, seam, list(groups.values())


def _signature(faces, group):
    return tuple(sorted((round(fl.face_area(faces[k])[0], 3),) + tuple(np.round(fl.face_area(faces[k])[1], 2))
                        for k in group))


def merge_across_seams(shape, tol=0.005, ang=1e-4, max_groups=500, only_largest=None):
    """(shape, info): one connected group of neighbouring same-surface faces at a time (largest total area first),
    every edge outside the group kept; a merge is kept only if the solid stays one valid solid with the same mesh
    volume (within 0.05 mm3); a group whose merge breaks it is left as it was"""
    faces0 = fl.items(shape, TopAbs_FACE)
    v0 = mesh_volume(shape)
    info = {'faces_before': len(faces0), 'merged_groups': 0, 'failed_groups': 0, 'merged': [], 'failed': []}
    failed = set()
    if only_largest:
        max_groups = int(only_largest)        # (--only-largest N) the N largest groups only, a conservative merge
    for _ in range(max_groups):
        faces, edges, seam, groups = _pairs(shape, tol, ang)
        todo = []
        for g in groups:
            sig = _signature(faces, g)
            if sig not in failed:
                todo.append((sum(fl.face_area(faces[k])[0] for k in g), g, sig))
        if not todo:
            break
        todo.sort(key=lambda t: -t[0])
        area, g, sig = todo[0]
        drop = [e for pair, es in seam.items() if pair[0] in g and pair[1] in g for e in es]
        keep = TopTools_MapOfShape()
        for e in edges:
            if not any(e.IsSame(d) for d in drop):
                keep.Add(e)
        done = None
        for unify_edges in (False, True):
            try:
                u = ShapeUpgrade_UnifySameDomain(shape, unify_edges, True, False)
                u.SetLinearTolerance(tol)
                u.SetAngularTolerance(ang)
                u.KeepShapes(keep)
                u.Build()
                out = u.Shape()
            except Exception:      # noqa: BLE001
                continue
            f = fl.check(out)
            if not f['valid']:
                # UnifySameDomain leaves the merged face's pcurves inconsistent (013's bottom plane: 21 edges
                # InvalidCurveOnSurface, the face UnorientableShape); ShapeFix_Shape rebuilds them, volume unchanged
                from OCP.ShapeFix import ShapeFix_Shape
                fx = ShapeFix_Shape(out)
                fx.Perform()
                out = fx.Shape()
                f = fl.check(out)
            if not (f['valid'] and f['solids'] == 1 and f['faces'] < len(faces)):
                continue
            dv = mesh_volume(out) - v0
            if abs(dv) <= 0.05 + 1e-7 * abs(v0):
                done = fl.items(out, TopAbs_SOLID)[0]
                break
        row = {'faces': len(g), 'area': round(area, 2)}
        if done is None:
            failed.add(sig)
            info['failed_groups'] += 1
            info['failed'].append(row)
        else:
            shape = done
            info['merged_groups'] += 1
            info['merged'].append(row)
    info['faces_after'] = len(fl.items(shape, TopAbs_FACE))
    info['outcome'] = 'merged' if info['merged_groups'] else 'nothing merged'
    return shape, info


def main():
    src, dst = sys.argv[1], sys.argv[2]
    tol = _arg('--tol', 0.005, float)
    ang = _arg('--ang', 1e-4, float)
    only = _arg('--only-largest', None, int)
    shape = fl.read_step(src)
    solids = fl.items(shape, TopAbs_SOLID)
    shape = solids[0] if len(solids) == 1 else shape
    out, info = merge_across_seams(shape, tol, ang, only_largest=only)
    if info.get('outcome') == 'merged':
        fl.write_step(out, dst, os.path.splitext(os.path.basename(dst))[0])
    info['written'] = dst if info.get('outcome') == 'merged' else None
    print(json.dumps(fl.jsonable(info)))


if __name__ == '__main__':
    main()
