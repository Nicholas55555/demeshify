"""Measure the blends a sharp solid lacks, edge by edge, from the STL.

For every edge of the sharp solid between two design surfaces: how far the STL lies from the edge (blended or
not); the STL vertices of the blend (vertices of triangles that lie on no design surface, off both surfaces, whose
nearest sharp edge is this one); the rolling-ball radius that fits them (spine distance), snapped to a round
size; the setbacks (where the blend leaves each surface) for chamfers and coarse blends.

usage: python -I blendfit.py <sharp.step> <stl> <surfaces.json> <out.json>
"""
from __future__ import annotations

import json
import math
import sys
import time
from collections import Counter, defaultdict

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepLProp import BRepLProp_SLProps
from OCP.BRepTools import BRepTools
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.gp import gp_Pnt, gp_Pnt2d
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_ON, TopAbs_REVERSED
from scipy.spatial import cKDTree

HERE = __file__.replace('\\', '/').rsplit('/', 1)[0]
sys.path.insert(0, HERE)
import frlib as fl  # noqa: E402
import geom  # noqa: E402
from blendfind import classify_triangles, load_surfaces  # noqa: E402
import os  # noqa: E402
import fastspine  # noqa: E402

FAST_FIT = __import__('os').environ.get('FEATURE_FAST_FIT', '1') != '0'   # the spine solve for all vertices at once

ON = 0.002            # a vertex this close to a surface is on it (for blend vertices: farther from both)
BLENDED = 0.005       # an edge whose points lie farther than this from the STL is blended there
NEAR_EDGE = 8.0
RADII = (0.5, 0.25, 0.1, 0.05, 0.025, 0.01)


def uv_normal(face, p):
    surf = BRep_Tool.Surface_s(face)
    proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, p)), surf)
    if proj.NbPoints() == 0:
        return None, None
    u, v = proj.LowerDistanceParameters()
    props = BRepLProp_SLProps(BRepAdaptor_Surface(face), u, v, 1, 1e-9)
    n = fl.xyz(props.Normal())
    if face.Orientation() == TopAbs_REVERSED:
        n = -n
    return (u, v), n / np.linalg.norm(n)


def inside_face(face, p):
    uv, _ = uv_normal(face, p)
    if uv is None:
        return False
    c = BRepClass_FaceClassifier(face, gp_Pnt2d(*uv), 1e-7)
    return c.State() in (TopAbs_IN,)


def face_surface_index(face, surfs, table=None):
    """the design surface the face lies on, and the sign that turns the surface's natural normal outward.
    A face's middle point can also lie on another surface (the crown of a cylinder on its tangent plane), so when
    several surfaces hold the first point, the one that holds the most of five points wins.
    `table` (optional, performance): geom.SurfaceTable(surfs), built once for many faces. Only the surfaces it finds
    within 2e-6 of a point are tested, with the same test, so the answer is the one testing every surface gives."""
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    surf = BRepAdaptor_Surface(face)
    cands, votes, first = None, {}, {}
    for fu, fv in ((0.5, 0.5), (0.3, 0.6), (0.7, 0.4), (0.2, 0.2), (0.8, 0.8)):
        u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
        p = fl.xyz(surf.Value(u, v))
        if cands is not None:
            pool = cands
        elif table is not None:
            pool = table.near(p, 2e-6)
        else:
            pool = range(len(surfs))
        on = [k for k in pool if geom.distance(surfs[k], p)[0] < 1e-6]
        if cands is None:
            if not on:
                continue
            cands = on
        for k in on:
            votes[k] = votes.get(k, 0) + 1
            first.setdefault(k, (u, v, p))
        if len(cands) == 1:
            break
    if not votes:
        return -1, 0
    k = max(votes, key=lambda j: (votes[j], -j))
    u, v, p = first[k]
    props = BRepLProp_SLProps(surf, u, v, 1, 1e-9)
    n = fl.xyz(props.Normal())
    if face.Orientation() == TopAbs_REVERSED:
        n = -n
    _, g = geom.natural_sd(surfs[k], p)
    return k, (1 if n @ g[0] > 0 else -1)


def edge_samples(edge, step=0.2, least=8):
    c = BRepAdaptor_Curve(edge)
    a, b = c.FirstParameter(), c.LastParameter()
    from OCP.GCPnts import GCPnts_AbscissaPoint
    length = GCPnts_AbscissaPoint.Length_s(c)
    n = max(least, int(length / step) + 1)
    return np.array([fl.xyz(c.Value(a + (b - a) * t)) for t in np.linspace(0, 1, n)]), length


def convex_edge(edge, fa, fb):
    """True when the material wedge at the edge is under 180 degrees."""
    c = BRepAdaptor_Curve(edge)
    m = 0.5 * (c.FirstParameter() + c.LastParameter())
    p = fl.xyz(c.Value(m))
    from OCP.gp import gp_Vec
    v = gp_Vec()
    pp = gp_Pnt()
    c.D1(m, pp, v)
    t = fl.xyz(v)
    t /= np.linalg.norm(t)
    _, na = uv_normal(fa, p)
    _, nb = uv_normal(fb, p)
    if na is None or nb is None:
        return None
    for eps in (1e-3, 1e-4, 1e-2):
        d = np.cross(nb, t)
        d /= np.linalg.norm(d)
        if inside_face(fb, p + eps * d):
            db = d
        elif inside_face(fb, p - eps * d):
            db = -d
        else:
            continue
        return bool(na @ db < 0)
    return None


def fit_radius(points, si, sj, signs, convex, r0):
    """least-squares rolling-ball radius for blend vertices between surfaces si, sj."""
    if FAST_FIT:
        return fastspine.fit_radius(points, si, sj, signs, convex, r0)
    return fit_radius_one_by_one(points, si, sj, signs, convex, r0)


def fit_radius_one_by_one(points, si, sj, signs, convex, r0):
    """fit_radius as before: each vertex's spine point on its own (the reference for fastspine)."""
    sgn = -1.0 if convex else 1.0

    def residuals(r):
        out = []
        for p in points:
            c = geom.spine_point(p, si, sj, sgn * r * signs[0], sgn * r * signs[1])
            out.append(np.nan if c is None else np.linalg.norm(p - c) - r)
        return np.array(out)

    def cost(r):
        res = residuals(r)
        res = res[np.isfinite(res)]
        return float(np.sqrt((res ** 2).mean())) if len(res) else 1e9

    lo, hi = max(0.02, r0 * 0.3), r0 * 3.0
    g = (math.sqrt(5) - 1) / 2
    a, b = lo, hi
    c1, c2 = b - g * (b - a), a + g * (b - a)
    f1, f2 = cost(c1), cost(c2)
    for _ in range(40):
        if f1 < f2:
            b, c2, f2 = c2, c1, f1
            c1 = b - g * (b - a)
            f1 = cost(c1)
        else:
            a, c1, f1 = c1, c2, f2
            c2 = a + g * (b - a)
            f2 = cost(c2)
        if b - a < 1e-7:
            break
    r = 0.5 * (a + b)
    return r, residuals(r), residuals


def polyline_distance(P, S, extend=0.0):
    """(--end-rails) distances of points P to the polyline through an edge's samples S, its end segments extended by
    `extend` mm (a vertex just past an end of a straight edge: its distance to the edge's line)"""
    P = np.asarray(P, float).reshape(-1, 3)
    S = np.asarray(S, float)
    best = np.full(len(P), np.inf)
    for i in range(len(S) - 1):
        a, b = S[i], S[i + 1]
        L = float(np.linalg.norm(b - a))
        if L <= 1e-12:
            continue
        u = (b - a) / L
        t = np.clip((P - a) @ u, -extend if i == 0 else 0.0, L + extend if i == len(S) - 2 else L)
        best = np.minimum(best, np.linalg.norm(P - (a + np.outer(t, u)), axis=1))
    return best


def project_on_edge(edge, p):
    """(distance, parameter share in [0,1], foot) of p's perpendicular foot on the edge, or None."""
    from OCP.GeomAPI import GeomAPI_ProjectPointOnCurve
    curve = BRep_Tool.Curve_s(edge, 0.0, 0.0)
    if curve is None:
        return None
    a, b = BRep_Tool.Range_s(edge)
    proj = GeomAPI_ProjectPointOnCurve(gp_Pnt(*map(float, p)), curve, a, b)
    if proj.NbPoints() == 0:
        return None
    u = proj.LowerDistanceParameter()
    share = (u - a) / (b - a) if b != a else 0.5
    return proj.LowerDistance(), share, fl.xyz(proj.NearestPoint())


def dihedral(edge, fa, fb):
    c = BRepAdaptor_Curve(edge)
    m = 0.5 * (c.FirstParameter() + c.LastParameter())
    p = fl.xyz(c.Value(m))
    _, na = uv_normal(fa, p)
    _, nb = uv_normal(fb, p)
    if na is None or nb is None:
        return None
    return math.degrees(math.acos(max(-1.0, min(1.0, float(na @ nb)))))


def fit_pair(body, si, sj, sgi, sgj, convex, r0):
    sub = body if len(body) <= 120 else body[np.random.default_rng(0).choice(len(body), 120, False)]
    r, res, resf = fit_radius(sub, si, sj, (sgi, sgj), convex, r0)
    ok = np.isfinite(res)
    if not ok.any():
        return None
    out = {'radius_fit': float(r), 'fit_rms': float(np.sqrt((res[ok] ** 2).mean())),
           'fit_max': float(np.abs(res[ok]).max()), 'fit_n': int(ok.sum())}
    for g in RADII:
        rs = round(r / g) * g
        if rs <= 0:
            continue
        rr = resf(rs)
        rr = rr[np.isfinite(rr)]
        if len(rr) and np.abs(rr).max() <= max(0.005, out['fit_max'] + 0.001):
            out.update(radius=float(round(rs, 6)), snapped_max=float(np.abs(rr).max()),
                       snapped_rms=float(np.sqrt((rr ** 2).mean())), grid=g)
            break
    return out


def main():
    sharp_step, stl, surf_json, out = sys.argv[1:5]
    part_i, part_n = 0, 1                  # --part i/n: fit only the edges k with k % n == i (blendfit_par.py)
    if '--part' in sys.argv:
        part_i, part_n = map(int, sys.argv[sys.argv.index('--part') + 1].split('/'))
    claims = sys.argv[sys.argv.index('--claims') + 1] if '--claims' in sys.argv else None   # blendfit_par.py
    end_rails = '--end-rails' in sys.argv                  # (opt-in, config blendfit_end_rails) one-strip chamfers
    t0 = time.perf_counter()
    vertices, triangles = fl.read_stl(stl)
    surfs = load_surfaces(surf_json)
    owner, on = classify_triangles(vertices, triangles, surfs)
    free = np.flatnonzero(owner < 0)
    from blendfind import lettering_mask
    masked = lettering_mask(len(triangles))
    if masked is not None:
        free = free[~masked[free]]               # lettering is no blend (the splice puts it back)
    blend_vids = np.unique(triangles[free].ravel())
    sharp = fl.read_step(sharp_step)
    faces = fl.items(sharp, TopAbs_FACE)
    fsurf = [face_surface_index(f, surfs) for f in faces]
    fl.log('faces %d, on design surfaces %d' % (len(faces), sum(k >= 0 for k, _ in fsurf)))
    signs = {}
    for k, sg in fsurf:
        if k >= 0:
            signs.setdefault(k, set()).add(sg)
    sign = {k: next(iter(v)) for k, v in signs.items()}
    locator = fl.MeshLocator(vertices, triangles)
    fmap = fl.mapped(sharp, TopAbs_FACE)
    anc = fl.edge_face_map(sharp)
    edges = []
    tangent_nb = defaultdict(set)          # face -> faces it meets tangentially
    for i in range(1, anc.Extent() + 1):
        fs = fl.list_items(anc.FindFromIndex(i))
        e = fl.TopoDS.Edge_s(anc.FindKey(i))
        if BRep_Tool.Degenerated_s(e) or len(fs) != 2:
            continue
        ia, ib = fmap.FindIndex(fs[0]) - 1, fmap.FindIndex(fs[1]) - 1
        if ia == ib:
            continue                       # seam
        fa, fb = fl.TopoDS.Face_s(fs[0]), fl.TopoDS.Face_s(fs[1])
        ang = dihedral(e, fa, fb)
        if ang is not None and ang < 3.0:
            tangent_nb[ia].add(ib)
            tangent_nb[ib].add(ia)
            continue
        pts, length = edge_samples(e)
        d, _, _ = locator.query(pts)
        edges.append({'edge': i, 'faces': [ia, ib], 'surfaces': [fsurf[ia][0], fsurf[ib][0]], 'length': length,
                      'samples': pts, 'stl_distance': d, 'shape': e, 'dihedral': ang,
                      'convex': convex_edge(e, fa, fb)})
    fl.log('edges %d (tangent edges skipped), blended (any sample > %.3f) %d' % (
        len(edges), BLENDED, sum(e['stl_distance'].max() > BLENDED for e in edges)))
    # blend vertices -> the edge they project onto (foot inside the edge), nearest first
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
            pr = project_on_edge(edges[k]['shape'], bv[v])
            if pr is None:
                continue
            dist_, share, _ = pr
            if 1e-6 < share < 1 - 1e-6 and dist_ < ndist[v]:
                ndist[v], near[v] = dist_, k
    bv_tree = cKDTree(bv) if end_rails and len(bv) else None
    fl.log('set-up done in %.1f s' % (time.perf_counter() - t0))
    rows = []
    order = range(len(edges))
    if claims:
        # the workers take the edges on demand, heaviest first: the blend vertices an edge fits, times its pairs
        def weight(k):
            e = edges[k]
            if not (e['stl_distance'].max() > BLENDED and min(e['surfaces']) >= 0):
                return 0
            pairs = 1 + len(tangent_nb.get(e['faces'][0], ())) + len(tangent_nb.get(e['faces'][1], ()))
            return min(int(((near == k) & (ndist <= NEAR_EDGE)).sum()), 120) * pairs
        order = sorted(range(len(edges)), key=lambda k: (-weight(k), k))

    def take_edge(k):
        if not claims:
            return k % part_n == part_i
        try:
            os.close(os.open(os.path.join(claims, str(k)), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            return False
    for k in order:
        e = edges[k]
        if not take_edge(k):
            continue
        si_, sj_ = e['surfaces']
        dmax = float(e['stl_distance'].max())
        row = {'edge': e['edge'], 'faces': e['faces'], 'surfaces': [int(si_), int(sj_)], 'length': e['length'],
               'convex': e['convex'], 'dihedral': e['dihedral'], 'stl_max': dmax,
               'blended_share': float((e['stl_distance'] > BLENDED).mean()),
               'points': [e['samples'][0].tolist(), e['samples'][len(e['samples']) // 2].tolist(),
                          e['samples'][-1].tolist()]}
        if dmax > BLENDED and si_ >= 0 and sj_ >= 0:
            mine = (near == k) & (ndist <= NEAR_EDGE)
            cand = bv[mine]
            si, sj = surfs[si_], surfs[sj_]
            di, dj = geom.distance(si, cand), geom.distance(sj, cand)
            body = cand[(di > ON) & (dj > ON)]
            rail_i = cand[(di <= ON) & (dj > ON)]
            rail_j = cand[(dj <= ON) & (di > ON)]
            back_i = np.array([project_on_edge(e['shape'], p)[0] for p in rail_i]) if len(rail_i) else np.zeros(0)
            back_j = np.array([project_on_edge(e['shape'], p)[0] for p in rail_j]) if len(rail_j) else np.zeros(0)
            row.update(blend_vertices=int(len(body)), rail_vertices=[int(len(rail_i)), int(len(rail_j))],
                       setback=[float(np.median(back_i)) if len(back_i) else None,
                                float(np.median(back_j)) if len(back_j) else None],
                       setback_spread=[float(np.ptp(back_i)) if len(back_i) else None,
                                       float(np.ptp(back_j)) if len(back_j) else None])
            if bv_tree is not None and not len(body) and None in row['setback']:
                # (--end-rails) a one-strip chamfer: its blend vertices sit at the edge's ends only
                reach_ = 2.5 * dmax + 0.05
                idx = sorted({i_ for q in e['samples'] for i_ in bv_tree.query_ball_point(q, reach_ + 1.0)})
                if idx:
                    c_ = bv[idx]
                    c_ = c_[polyline_distance(c_, e['samples'], reach_) <= reach_]
                    di2, dj2 = np.abs(geom.distance(si, c_)), np.abs(geom.distance(sj, c_))
                    ri, rj = c_[(di2 <= ON) & (dj2 > ON)], c_[(dj2 <= ON) & (di2 > ON)]
                    if len(ri) and len(rj):
                        bi = polyline_distance(ri, e['samples'], reach_)
                        bj = polyline_distance(rj, e['samples'], reach_)
                        mi, mj = float(np.median(bi)), float(np.median(bj))
                        # the STL must lie on that chamfer: in cross-section every blend vertex here on the line
                        # between the rails (di / (b_j sin t) + dj / (b_i sin t) = 1) within 5 um; else it is no
                        # chamfer (024's r 1 round, 027's cross-slot steps, 018's kinked 0.3 strip in the scan)
                        st = max(math.sin(math.radians(e['dihedral'] or 90.0)), 1e-6)
                        off_ = np.abs(di2 / (mj * st) + dj2 / (mi * st) - 1.0) * min(mi, mj) if mi > 0 and mj > 0                             else np.array([np.inf])
                        if float(off_.max()) <= 0.005:
                            row.update(rail_vertices=[int(len(ri)), int(len(rj))], setback=[mi, mj],
                                       setback_spread=[float(np.ptp(bi)), float(np.ptp(bj))], end_rails=True)
            if len(body) >= 2 and e['convex'] is not None:
                r0 = max([b for b in row['setback'] if b] + [dmax * 2.4, 0.1])
                # the edge's own pair, then pairs with a surface tangent to one of its faces
                pairs = [(si_, sj_, 'own')]
                for side, (fa_, other) in enumerate(((e['faces'][0], sj_), (e['faces'][1], si_))):
                    for nb in tangent_nb[fa_]:
                        alt = fsurf[nb][0]
                        if alt >= 0 and alt not in (si_, sj_):
                            pairs.append((alt, other, 'tangent neighbour of S%d' % (si_ if side == 0 else sj_)))
                best = None
                for a_, b_, why in pairs:
                    sa, sb = surfs[a_], surfs[b_]
                    da_, db_ = geom.distance(sa, cand), geom.distance(sb, cand)
                    body2 = cand[(da_ > ON) & (db_ > ON)]
                    if len(body2) < 2:
                        continue
                    fit = fit_pair(body2, sa, sb, sign.get(a_, 1), sign.get(b_, 1), e['convex'], r0)
                    if fit is None:
                        continue
                    fit.update(pair=[int(a_), int(b_)], why=why)
                    if best is None or fit['fit_rms'] < best['fit_rms']:
                        best = fit
                if best is not None:
                    row.update(best)
        rows.append(row)
        if dmax > BLENDED:
            fl.log('E%-4d S%-3s/S%-3s %s %5.1fdeg len %7.3f stl %.4f share %.2f blendv %s rails %s setback %s spread %s | %s r_fit %s rms %s max %s -> r %s' % (
                e['edge'], si_, sj_, 'cvx' if e['convex'] else 'ccv' if e['convex'] is not None else '?',
                e['dihedral'] or -1, e['length'], dmax, row['blended_share'], row.get('blend_vertices'),
                row.get('rail_vertices'),
                [None if b is None else round(b, 4) for b in row.get('setback', [None, None])],
                [None if b is None else round(b, 4) for b in row.get('setback_spread', [None, None])],
                row.get('pair'), None if row.get('radius_fit') is None else round(row['radius_fit'], 5),
                None if row.get('fit_rms') is None else round(row['fit_rms'], 5),
                None if row.get('fit_max') is None else round(row['fit_max'], 5), row.get('radius')))
    json.dump(fl.jsonable({'edges': rows, 'signs': sign, 'face_surfaces': [k for k, _ in fsurf],
                           'tangent_neighbours': {int(k): sorted(int(x) for x in v) for k, v in tangent_nb.items()}}),
              open(out, 'w'), indent=0)
    fl.log('done in %.1f s' % (time.perf_counter() - t0))


if __name__ == '__main__':
    main()
