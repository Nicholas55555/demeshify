"""Compare blendfit.fit_pair with the vectorised spine solve (fastspine.fit_radius) against the original, field by
field and residual by residual, on the blend vertices of a real part's sharp solid; and time both.

usage: python -I test_fit_exact.py <feature-rebuild folder (snapshot)> <sharp.step> <stl> <surfaces.json>
                                   [--pairs N] [--json out.json]
Takes the first N edge/surface pairs that blendfit.py would fit (default all), in edge order. Run with
OPENBLAS_NUM_THREADS=1, as the route runs. Exit 1 when any value differs.
"""
import json
import math
import os
import sys
import time
from collections import defaultdict

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
FR = os.path.abspath(sys.argv[1])
sys.path.insert(0, FR)
sys.path.insert(0, HERE)
import blendfit as bf          # noqa: E402  (the snapshot's original)
import fastspine               # noqa: E402
import frlib as fl             # noqa: E402
import geom                    # noqa: E402
from blendfind import classify_triangles, load_surfaces   # noqa: E402
from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.TopAbs import TopAbs_FACE  # noqa: E402
from scipy.spatial import cKDTree  # noqa: E402


def same(a, b):
    if isinstance(a, float) and isinstance(b, float):
        return (math.isnan(a) and math.isnan(b)) or a == b
    return a == b


def fit_pair_with(fit_radius, body, si, sj, sgi, sgj, convex, r0):
    """blendfit.fit_pair with the given fit_radius (the same code otherwise)."""
    saved = bf.fit_radius
    bf.fit_radius = fit_radius
    try:
        return bf.fit_pair(body, si, sj, sgi, sgj, convex, r0)
    finally:
        bf.fit_radius = saved


def main():
    args = sys.argv[2:]
    limit, out_json = None, None
    if '--pairs' in args:
        k = args.index('--pairs')
        limit = int(args[k + 1])
        del args[k:k + 2]
    if '--json' in args:
        k = args.index('--json')
        out_json = args[k + 1]
        del args[k:k + 2]
    sharp_step, stl, surf_json = args[:3]
    # blendfit.main's set-up, unchanged
    vertices, triangles = fl.read_stl(stl)
    surfs = load_surfaces(surf_json)
    owner, on = classify_triangles(vertices, triangles, surfs)
    free = np.flatnonzero(owner < 0)
    blend_vids = np.unique(triangles[free].ravel())
    sharp = fl.read_step(sharp_step)
    faces = fl.items(sharp, TopAbs_FACE)
    fsurf = [bf.face_surface_index(f, surfs) for f in faces]
    signs = {}
    for k, sg in fsurf:
        if k >= 0:
            signs.setdefault(k, set()).add(sg)
    sign = {k: next(iter(v)) for k, v in signs.items()}
    locator = fl.MeshLocator(vertices, triangles)
    fmap = fl.mapped(sharp, TopAbs_FACE)
    anc = fl.edge_face_map(sharp)
    edges = []
    tangent_nb = defaultdict(set)
    for i in range(1, anc.Extent() + 1):
        fs = fl.list_items(anc.FindFromIndex(i))
        e = fl.TopoDS.Edge_s(anc.FindKey(i))
        if BRep_Tool.Degenerated_s(e) or len(fs) != 2:
            continue
        ia, ib = fmap.FindIndex(fs[0]) - 1, fmap.FindIndex(fs[1]) - 1
        if ia == ib:
            continue
        fa, fb = fl.TopoDS.Face_s(fs[0]), fl.TopoDS.Face_s(fs[1])
        ang = bf.dihedral(e, fa, fb)
        if ang is not None and ang < 3.0:
            tangent_nb[ia].add(ib)
            tangent_nb[ib].add(ia)
            continue
        pts, length = bf.edge_samples(e)
        d, _, _ = locator.query(pts)
        edges.append({'edge': i, 'faces': [ia, ib], 'surfaces': [fsurf[ia][0], fsurf[ib][0]], 'samples': pts,
                      'stl_distance': d, 'shape': e, 'convex': bf.convex_edge(e, fa, fb)})
    allpts = np.vstack([e['samples'] for e in edges])
    owner_edge = np.concatenate([np.full(len(e['samples']), k) for k, e in enumerate(edges)])
    tree = cKDTree(allpts)
    bv = vertices[blend_vids]
    kq = min(24, len(allpts))
    dd, ii = tree.query(bv, k=kq)
    near = np.full(len(bv), -1)
    ndist = np.full(len(bv), np.inf)
    for v in range(len(bv)):
        tried = set()
        for k in owner_edge[ii[v]]:
            if k in tried:
                continue
            tried.add(k)
            pr = bf.project_on_edge(edges[k]['shape'], bv[v])
            if pr is None:
                continue
            dist_, share, _ = pr
            if 1e-6 < share < 1 - 1e-6 and dist_ < ndist[v]:
                ndist[v], near[v] = dist_, k
    # the pairs blendfit.main fits, in its order
    jobs = []
    for k, e in enumerate(edges):
        si_, sj_ = e['surfaces']
        dmax = float(e['stl_distance'].max())
        if not (dmax > bf.BLENDED and si_ >= 0 and sj_ >= 0):
            continue
        mine = (near == k) & (ndist <= bf.NEAR_EDGE)
        cand = bv[mine]
        si, sj = surfs[si_], surfs[sj_]
        di, dj = geom.distance(si, cand), geom.distance(sj, cand)
        body = cand[(di > bf.ON) & (dj > bf.ON)]
        rail_i = cand[(di <= bf.ON) & (dj > bf.ON)]
        rail_j = cand[(dj <= bf.ON) & (di > bf.ON)]
        back_i = np.array([bf.project_on_edge(e['shape'], p)[0] for p in rail_i]) if len(rail_i) else np.zeros(0)
        back_j = np.array([bf.project_on_edge(e['shape'], p)[0] for p in rail_j]) if len(rail_j) else np.zeros(0)
        setback = [float(np.median(back_i)) if len(back_i) else None, float(np.median(back_j)) if len(back_j) else None]
        if len(body) >= 2 and e['convex'] is not None:
            r0 = max([b for b in setback if b] + [dmax * 2.4, 0.1])
            pairs = [(si_, sj_)]
            for side, (fa_, other) in enumerate(((e['faces'][0], sj_), (e['faces'][1], si_))):
                for nb in tangent_nb[fa_]:
                    alt = fsurf[nb][0]
                    if alt >= 0 and alt not in (si_, sj_):
                        pairs.append((alt, other))
            for a_, b_ in pairs:
                sa, sb = surfs[a_], surfs[b_]
                da_, db_ = geom.distance(sa, cand), geom.distance(sb, cand)
                body2 = cand[(da_ > bf.ON) & (db_ > bf.ON)]
                if len(body2) >= 2:
                    jobs.append((e['edge'], a_, b_, body2, sign.get(a_, 1), sign.get(b_, 1), e['convex'], r0))
    if limit:
        jobs = jobs[:limit]
    rows, bad = [], 0
    t_old = t_new = 0.0
    for edge, a_, b_, body2, sga, sgb, convex, r0 in jobs:
        sa, sb = surfs[a_], surfs[b_]
        t0 = time.perf_counter()
        old = fit_pair_with(bf.fit_radius, body2, sa, sb, sga, sgb, convex, r0)
        t1 = time.perf_counter()
        new = fit_pair_with(fastspine.fit_radius, body2, sa, sb, sga, sgb, convex, r0)
        t2 = time.perf_counter()
        t_old += t1 - t0
        t_new += t2 - t1
        # the residual arrays themselves, at the fitted radius
        sub = body2 if len(body2) <= 120 else body2[np.random.default_rng(0).choice(len(body2), 120, False)]
        diff_fields = []
        if (old is None) != (new is None):
            diff_fields.append('None')
        elif old is not None:
            for key in sorted(set(old) | set(new)):
                if not same(old.get(key), new.get(key)):
                    diff_fields.append(key)
            r = old['radius_fit']
            sgn = -1.0 if convex else 1.0
            ro = np.array([np.nan if (c := geom.spine_point(p, sa, sb, sgn * r * sga, sgn * r * sgb)) is None
                           else np.linalg.norm(p - c) - r for p in sub])
            rn = np.linalg.norm(sub - fastspine.spine_points(sub, sa, sb, sgn * r * sga, sgn * r * sgb), axis=1) - r
            if not np.array_equal(ro, rn, equal_nan=True):
                diff_fields.append('residuals')
        bad += bool(diff_fields)
        rows.append({'edge': int(edge), 'pair': [int(a_), int(b_)], 'points': int(min(len(body2), 120)),
                     'old_s': round(t1 - t0, 4), 'new_s': round(t2 - t1, 4), 'differs': diff_fields,
                     'radius_fit': None if old is None else old['radius_fit']})
        print('E%-5d S%-3d/S%-3d pts %3d  old %6.3f s  new %6.3f s  %s' % (
            edge, a_, b_, min(len(body2), 120), t1 - t0, t2 - t1, 'SAME' if not diff_fields else 'DIFFERS ' + ','.join(diff_fields)),
              flush=True)
    summary = {'pairs': len(rows), 'differing': bad, 'old_s': round(t_old, 2), 'new_s': round(t_new, 2),
               'speedup': round(t_old / max(t_new, 1e-9), 1), 'openblas_threads': os.environ.get('OPENBLAS_NUM_THREADS')}
    print(json.dumps(summary))
    if out_json:
        json.dump({'summary': summary, 'pairs': rows}, open(out_json, 'w'), indent=1)
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
