"""Find the blends a sharp solid lacks, from the STL: which STL triangles lie on no design surface, which design
surfaces bound each such patch, and the size of the blend (fillet radius, chamfer setbacks) between each pair.

usage: python -I blendfind.py <sharp.step> <stl> <surfaces.json> <out.json>
"""
from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict

import numpy as np

HERE = __file__.replace('\\', '/').rsplit('/', 1)[0]
sys.path.insert(0, HERE)
import frlib as fl  # noqa: E402
import geom  # noqa: E402

ON_TOL = 0.005           # an STL vertex this close to a design surface lies on it
NORMAL_DEG = 25.0        # a triangle lies on a surface if its normal is this close to the surface's


def load_surfaces(path):
    rows = json.load(open(path))
    out = []
    for r in rows:
        s = {k: (np.asarray(v, float) if isinstance(v, list) else v) for k, v in r['surface'].items()}
        out.append(s)
    return out


def surface_normal(s, p):
    """unit normal of the surface at points p (direction only up to sign)."""
    p = np.atleast_2d(p)
    k = s['kind']
    if k == 'plane':
        return np.tile(s['normal'], (len(p), 1))
    if k == 'cylinder':
        q = p - s['point']
        r = q - np.outer(q @ s['axis'], s['axis'])
        return r / np.linalg.norm(r, axis=1)[:, None]
    if k == 'sphere':
        q = p - s['centre']
        return q / np.linalg.norm(q, axis=1)[:, None]
    if k == 'cone':
        a = s['axis']
        q = p - s['apex']
        h = q @ a
        radial = q - np.outer(h, a)
        radial /= np.maximum(np.linalg.norm(radial, axis=1), 1e-12)[:, None]
        ang = s['half_angle']
        n = radial * math.cos(ang) - np.outer(np.full(len(p), math.sin(ang)), a)
        return n
    if k == 'torus':
        a = s['axis']
        q = p - s['point']
        h = q @ a
        radial = q - np.outer(h, a)
        radial /= np.maximum(np.linalg.norm(radial, axis=1), 1e-12)[:, None]
        ring = s['point'] + radial * s['major']
        n = p - ring
        return n / np.linalg.norm(n, axis=1)[:, None]
    raise ValueError(k)


_LETTERING = {}


def lettering_mask(n_triangles):
    """True for the STL triangles of a part's lettering (env FEATURE_LETTERING: the design-snap worker's
    <part>-lettering.json, triangle ids in frlib.read_stl's numbering), or None. The lettering is put back from
    v0.5.16 by the splice, so its triangles count as covered wherever triangles on no design surface are used."""
    import os
    path = os.environ.get('FEATURE_LETTERING')
    if not path:
        return None
    if path not in _LETTERING:
        _LETTERING[path] = json.load(open(path))['triangles_all']
    mask = np.zeros(n_triangles, bool)
    ids = np.asarray(_LETTERING[path], int)
    mask[ids[ids < n_triangles]] = True
    return mask


def classify_triangles(vertices, triangles, surfs):
    """per triangle: the design surface it lies on (-1: none) and per vertex the set of surfaces it lies on."""
    on = np.zeros((len(vertices), len(surfs)), bool)
    for k, s in enumerate(surfs):
        on[:, k] = geom.distance(s, vertices) <= ON_TOL
    tri = vertices[triangles]
    tn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    tn /= np.maximum(np.linalg.norm(tn, axis=1), 1e-15)[:, None]
    centroid = tri.mean(axis=1)
    owner = np.full(len(triangles), -1)
    cosmin = math.cos(math.radians(NORMAL_DEG))
    for k, s in enumerate(surfs):
        cand = np.flatnonzero(on[triangles[:, 0], k] & on[triangles[:, 1], k] & on[triangles[:, 2], k] & (owner < 0))
        if not len(cand):
            continue
        n = surface_normal(s, centroid[cand])
        ok = np.abs(np.einsum('ij,ij->i', n, tn[cand])) >= cosmin
        owner[cand[ok]] = k
    return owner, on


def components(triangles, members):
    """connected components (sharing an edge) of the triangles in `members`."""
    members = set(int(m) for m in members)
    edge_tris = defaultdict(list)
    for t in members:
        a, b, c = triangles[t]
        for e in ((a, b), (b, c), (c, a)):
            edge_tris[tuple(sorted(e))].append(t)
    seen, out = set(), []
    for t in members:
        if t in seen:
            continue
        stack, comp = [t], []
        seen.add(t)
        while stack:
            u = stack.pop()
            comp.append(u)
            a, b, c = triangles[u]
            for e in ((a, b), (b, c), (c, a)):
                for v in edge_tris[tuple(sorted(e))]:
                    if v not in seen:
                        seen.add(v)
                        stack.append(v)
        out.append(sorted(comp))
    return out


def main():
    sharp_step, stl, surf_json, out = sys.argv[1:5]
    vertices, triangles = fl.read_stl(stl)
    surfs = load_surfaces(surf_json)
    owner, on = classify_triangles(vertices, triangles, surfs)
    free = np.flatnonzero(owner < 0)
    fl.log('triangles on design surfaces %d, on none %d' % ((owner >= 0).sum(), len(free)))
    comps = components(triangles, free)
    comps.sort(key=len, reverse=True)
    sharp = fl.read_step(sharp_step)
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN, TopAbs_OUT, TopAbs_SOLID
    solid = fl.items(sharp, TopAbs_SOLID)[0]
    classifier = BRepClass3d_SolidClassifier(solid)
    rows = []
    for ci, comp in enumerate(comps):
        vids = np.unique(triangles[comp].ravel())
        vs = vertices[vids]
        onv = on[vids]
        support = Counter()
        for row in onv:
            for k in np.flatnonzero(row):
                support[int(k)] += 1
        interior = vids[~onv.any(axis=1)]
        # inside or outside the sharp solid (round removes material: inside; fillet adds: outside)
        states = Counter()
        for p in vertices[interior][:50]:
            classifier.Perform(gp_Pnt(*map(float, p)), 1e-7)
            states['in' if classifier.State() == TopAbs_IN else 'out' if classifier.State() == TopAbs_OUT else 'on'] += 1
        tri = vertices[triangles[comp]]
        area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum()
        lo, hi = vs.min(axis=0), vs.max(axis=0)
        rows.append({'patch': ci, 'triangles': len(comp), 'area': float(area), 'vertices': int(len(vids)),
                     'interior': int(len(interior)), 'support': dict(support.most_common()),
                     'side': dict(states), 'box': [lo.round(3).tolist(), hi.round(3).tolist()],
                     'triangle_ids': [int(t) for t in comp]})
        fl.log('patch %3d: %4d tris %8.3f mm2, %4d verts (%4d interior, %s), supports %s, box %s-%s' % (
            ci, len(comp), area, len(vids), len(interior), dict(states), dict(support.most_common(6)),
            lo.round(2).tolist(), hi.round(2).tolist()))
    json.dump(rows, open(out, 'w'))


if __name__ == '__main__':
    main()
