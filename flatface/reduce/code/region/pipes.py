"""Rolling-ball strips: a work item lying between two neighbours it meets tangentially, as the constant-radius blend
of those two surfaces (Kos, Martin, Varady 2000: once the primaries and the radius are known the blend is fixed).

- The two neighbours D1, D2: those along the most tangent border; together at least TANGENT_SHARE of the item's
  border.
- The ball's centre runs along the spine, the crossing of D1 and D2 each offset by r towards the ball
  (Geom_OffsetSurface, curves.on_both); r and the offset sides are fitted so that every STL vertex of the item lies
  on the ball's sphere about its spine point: |p - c(p)| = r.
- The surface: exact points of the swept circle (from the contact point on D1 to the one on D2, a little past both,
  and along the spine a little past the item's ends) approximated by a bicubic B-spline (GeomAPI_PointsToBSplineSurface,
  C2, degree 3) checked against the exact sweep in between.
The loop trims it by the item's border like any other surface: along D1 and D2 the border curves lie on them and
the pipe passes through them tangentially.
"""
from __future__ import annotations

import math

import numpy as np

TANGENT_SHARE = 0.6        # D1 and D2 together carry at least this share of the item's border length
FIT_MM = 0.004             # every STL vertex within this of the ball's sphere
SURFACE_MM = 2e-4          # the B-spline within this of the exact sweep
SPINE_STEP = 0.25          # mm between spine samples
ACROSS = 13                # points across the strip
PAST = 0.08                # share of the arc the surface runs past each contact curve
END_PAST = 0.4             # mm the spine runs past the item's ends


def _offset(surf_d, r):
    from OCP.Geom import Geom_OffsetSurface
    from curves import Surf
    return Surf(Geom_OffsetSurface(surf_d.s, float(r)))


def _sign_dir(surf_d, sign):
    """Offset distance sign as Geom_OffsetSurface takes it, for the side `sign` of the surface's own normal."""
    return sign


def spine_points(o1, o2, pts, ordered=False):
    """The spine point nearest each point (the crossing of the two offset surfaces). Projection guesses are carried
    from one point to the next only along an ordered sequence."""
    from curves import on_both
    out = []
    g1 = g2 = None
    for p in pts:
        r = on_both(o1, o2, p, g1 if ordered else None, g2 if ordered else None)
        if r is None or r[3] > 1e-6:
            out.append(None)
            continue
        out.append(r[0])
        g1, g2 = r[1], r[2]
    return out


def residuals(s1, s2, sides, r, pts):
    o1, o2 = _offset(s1, sides[0] * r), _offset(s2, sides[1] * r)
    cs = spine_points(o1, o2, pts)
    res = np.array([abs(np.linalg.norm(p - c) - r) if c is not None else np.inf for p, c in zip(pts, cs)])
    return res, cs


def fit_radius(s1, s2, pts, normals, log=print):
    """(radius, sides, residuals) of the best rolling ball, or None. Starting radii: the item's best cylinder and
    torus (tube) radii, each x 0.7, 1, 1.4, for every pair of offset sides; then a golden-section search on log r
    within 25 % of the best start."""
    import fits
    sample = pts[:: max(1, len(pts) // 24)]
    guesses = []
    for fit in (fits.fit_cylinder, fits.fit_torus):
        try:
            f = fit(pts, normals)
            r0 = f.get('radius', f.get('minor'))
            if r0 and 0.02 < r0 < 50:
                guesses.append(float(r0))
        except Exception:                                    # noqa: BLE001
            pass
    if not guesses:
        return None

    def rms(sides, r):
        try:
            res, _ = residuals(s1, s2, sides, r, sample)
        except Exception:                                    # noqa: BLE001
            return np.inf
        return float(np.sqrt((res ** 2).mean())) if np.isfinite(res).all() else np.inf
    best = None
    for sides in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
        for r0 in guesses:
            for k in (0.7, 1.0, 1.4):
                v = rms(sides, r0 * k)
                if best is None or v < best[0]:
                    best = (v, r0 * k, sides)
    if best is None or not np.isfinite(best[0]):
        return None
    _, r, sides = best
    g = (math.sqrt(5) - 1) / 2
    a, b = math.log(r / 1.25), math.log(r * 1.25)
    c, d = b - g * (b - a), a + g * (b - a)
    fc, fd = rms(sides, math.exp(c)), rms(sides, math.exp(d))
    for _ in range(24):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - g * (b - a)
            fc = rms(sides, math.exp(c))
        else:
            a, c, fc = c, d, fd
            d = a + g * (b - a)
            fd = rms(sides, math.exp(d))
    r = math.exp((a + b) / 2)
    res, _ = residuals(s1, s2, sides, r, pts)
    return r, sides, res


def sweep_point(c, f1, f2, w):
    """The ball's circle about c from contact f1 (w = 0) to f2 (w = 1), w may run past both."""
    e1 = f1 - c
    r = np.linalg.norm(e1)
    e1 /= r
    v = f2 - c
    phi = math.acos(float(np.clip(e1 @ v / np.linalg.norm(v), -1, 1)))
    e2 = v - (v @ e1) * e1
    e2 /= np.linalg.norm(e2)
    a = w * phi
    return c + r * (math.cos(a) * e1 + math.sin(a) * e2)


def pipe_candidates(ix, stl, tris, segs, surfs, log=print):
    from curves import arc_params
    length = {}
    tangent = {}
    total = 0.0
    for sg in segs:
        L = float(np.linalg.norm(np.diff(sg._pts, axis=0), axis=1).sum())
        total += L
        if sg.tangent:
            tangent[sg.outer] = tangent.get(sg.outer, 0.0) + L
    if len(tangent) < 2:
        return []
    d1, d2 = sorted(tangent, key=lambda d: -tangent[d])[:2]
    if (tangent[d1] + tangent[d2]) < TANGENT_SHARE * total:
        return []
    s1, s2 = surfs[d1], surfs[d2]
    import surfaces as SF
    vid, vn, _ = SF.vertex_normals(stl.vertices, stl.triangles, tris)
    pts = stl.vertices[vid]
    fit = fit_radius(s1, s2, pts, vn, log)
    if fit is None:
        log('  pipe: no rolling ball between %d and %d' % (d1, d2))
        return []
    r, sides, res = fit
    log('  pipe between %d (%s) and %d (%s): radius %.4f, vertices within %.4f mm' % (
        d1, ix.kind[d1], d2, ix.kind[d2], r, float(res.max())))
    if not np.isfinite(res).all() or res.max() > FIT_MM:
        return []
    # the spine, ordered along the item: seeds from the border on D1, in the loop's order
    o1, o2 = _offset(s1, sides[0] * r), _offset(s2, sides[1] * r)
    seeds = np.vstack([sg._pts for sg in segs if sg.outer == d1])
    cs = [c for c in spine_points(o1, o2, seeds, ordered=True) if c is not None]
    if len(cs) < 2:
        return []
    cs = np.array(cs)
    t = arc_params(cs)
    keep = np.r_[True, np.diff(t) > 1e-6]
    cs, t = cs[keep], t[keep]
    if len(cs) < 2 or t[-1] < 1e-3:
        return []
    # extend past both ends along the end tangents and resample, every point pulled onto the spine
    a_dir = (cs[0] - cs[min(2, len(cs) - 1)])
    b_dir = (cs[-1] - cs[max(-3, -len(cs))])
    a_dir /= max(np.linalg.norm(a_dir), 1e-12)
    b_dir /= max(np.linalg.norm(b_dir), 1e-12)
    n = max(4, int(math.ceil((t[-1] + 2 * END_PAST) / SPINE_STEP)))
    guide = np.vstack([cs[0] + a_dir * END_PAST, cs, cs[-1] + b_dir * END_PAST])
    tg = arc_params(guide)
    ts = np.linspace(0, tg[-1], n + 1)
    samp = np.array([np.array([np.interp(x, tg, guide[:, k]) for k in range(3)]) for x in ts])
    spine = spine_points(o1, o2, samp, ordered=True)
    if any(c is None for c in spine):
        return []
    spine = np.array(spine)
    ws = np.linspace(-PAST, 1 + PAST, ACROSS)
    grid = np.zeros((len(spine), len(ws), 3))
    for i, c in enumerate(spine):
        f1 = s1.value(*s1.project(c)[:2])
        f2 = s2.value(*s2.project(c)[:2])
        for j, w in enumerate(ws):
            grid[i, j] = sweep_point(c, f1, f2, w)
    from OCP.GeomAPI import GeomAPI_PointsToBSplineSurface
    from OCP.GeomAbs import GeomAbs_C2
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.gp import gp_Pnt
    arr = TColgp_Array2OfPnt(1, grid.shape[0], 1, grid.shape[1])
    for i in range(grid.shape[0]):
        for j in range(grid.shape[1]):
            arr.SetValue(i + 1, j + 1, gp_Pnt(*map(float, grid[i, j])))
    ap = GeomAPI_PointsToBSplineSurface(arr, 3, 3, GeomAbs_C2, 1e-5)
    if not ap.IsDone():
        return []
    g = ap.Surface()
    if g.IsURational() or g.IsVRational() or g.UDegree() != 3 or g.VDegree() != 3:
        log('  pipe: approximation not a plain bicubic (degrees %d x %d)' % (g.UDegree(), g.VDegree()))
        return []
    # check against the exact sweep between the grid points
    from curves import Surf
    S = Surf(g)
    worst = 0.0
    for i in range(len(spine) - 1):
        cm = spine_points(o1, o2, [0.5 * (spine[i] + spine[i + 1])])[0]
        if cm is None:
            continue
        f1 = s1.value(*s1.project(cm)[:2])
        f2 = s2.value(*s2.project(cm)[:2])
        for w in (0.25, 0.5, 0.75):
            q = sweep_point(cm, f1, f2, w)
            pr = S.project(q)
            worst = max(worst, pr[2] if pr is not None else np.inf)
    if worst > SURFACE_MM:
        log('  pipe: bicubic strays %.5f mm from the sweep' % worst)
        return []
    sense, share = SF.sense_of(g, stl.vertices[vid][:: max(1, len(vid) // 50)], vn[:: max(1, len(vid) // 50)])
    fig = {'kind': 'pipe', 'radius': r, 'sides': list(sides), 'between': [int(d1), int(d2)],
           'max_mm': float(res.max()), 'sweep_dev_mm': worst, 'poles': [g.NbUPoles(), g.NbVPoles()],
           'sense_share': share}
    return [{'kind': 'pipe', 'geom': g, 'sense': sense, 'fig': fig}]
