"""Exact border curves.

- `Surf`: a Geom_Surface with evaluation, Newton projection and outward normals.
- `curve_on_surface`: a curve lying on one surface through given points (pcurve fitted in the surface's parameters,
  3D curve held to that surface within CURVE_TOL).
- `intersection_points`: points exactly on two surfaces near given points (Newton).
- `curve_on_two`: a curve through exact points of two surfaces, with a pcurve on each.

Every curve is parametrised by 3D arc length t (approximately), and its pcurves use the same parameter, so an edge
built from them is SameParameter.
"""
import math

import numpy as np
from OCP.Geom import Geom_BSplineCurve, Geom_Plane
from OCP.Geom2d import Geom2d_BSplineCurve
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.GeomAdaptor import GeomAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Plane
from OCP.TColgp import TColgp_Array1OfPnt, TColgp_Array1OfPnt2d
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.gp import gp_Pnt, gp_Pnt2d, gp_Vec
from scipy.interpolate import make_lsq_spline, BSpline

CURVE_TOL = 1e-7     # mm: how far a 3D curve may lie from the surfaces it is drawn on
PCURVE_SPAN = 0.4    # mm of border per span of a fitted pcurve


def xyz(p):
    return np.array([p.X(), p.Y(), p.Z()])


class Surf:
    def __init__(self, geom_surface, reversed_=False):
        self.s = geom_surface
        self.reversed = reversed_
        self.ad = GeomAdaptor_Surface(geom_surface)
        self.is_plane = self.ad.GetType() == GeomAbs_Plane
        self.uper = geom_surface.IsUPeriodic()
        self.vper = geom_surface.IsVPeriodic()
        self.uperiod = geom_surface.UPeriod() if self.uper else None
        self.vperiod = geom_surface.VPeriod() if self.vper else None
        u0, u1, v0, v1 = geom_surface.Bounds()
        self.bounds = (u0, u1, v0, v1)

    def value(self, u, v):
        return xyz(self.s.Value(u, v))

    def values(self, uv):
        return np.array([xyz(self.s.Value(float(a), float(b))) for a, b in uv])

    def d1(self, u, v):
        p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
        self.s.D1(u, v, p, du, dv)
        return xyz(p), xyz(du), xyz(dv)

    def d2(self, u, v):
        p, du, dv, duu, dvv, duv = gp_Pnt(), gp_Vec(), gp_Vec(), gp_Vec(), gp_Vec(), gp_Vec()
        self.s.D2(u, v, p, du, dv, duu, dvv, duv)
        return xyz(p), xyz(du), xyz(dv), xyz(duu), xyz(dvv), xyz(duv)

    def normal(self, u, v):
        _, du, dv = self.d1(u, v)
        n = np.cross(du, dv)
        nn = np.linalg.norm(n)
        if nn < 1e-14:
            return None
        n /= nn
        return -n if self.reversed else n

    def project(self, p, guess=None):
        """(u, v, distance) of the nearest point. Newton from the guess when given, else global."""
        if guess is not None:
            r = self._newton(p, guess)
            if r is not None:
                return r
        pr = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, p)), self.s)
        if pr.NbPoints() == 0:
            return None
        u, v = pr.LowerDistanceParameters()
        return u, v, pr.LowerDistance()

    def _newton(self, p, guess, iters=30):
        u, v = guess
        u0, u1, v0, v1 = self.bounds
        for _ in range(iters):
            s, su, sv, suu, svv, suv = self.d2(u, v)
            r = s - p
            g = np.array([r @ su, r @ sv])
            H = np.array([[su @ su + r @ suu, su @ sv + r @ suv], [su @ sv + r @ suv, sv @ sv + r @ svv]])
            try:
                step = np.linalg.solve(H, -g)
            except np.linalg.LinAlgError:
                return None
            u += step[0]
            v += step[1]
            if not self.uper and not (u0 - 1e-9 <= u <= u1 + 1e-9):
                return None
            if not self.vper and not (v0 - 1e-9 <= v <= v1 + 1e-9):
                return None
            if abs(step[0]) * (np.linalg.norm(su) + 1e-30) + abs(step[1]) * (np.linalg.norm(sv) + 1e-30) < 1e-13:
                break
        return u, v, float(np.linalg.norm(self.value(u, v) - p))

    def unwrap(self, uv):
        """Make periodic parameters continuous along a sequence."""
        uv = np.array(uv, dtype=float)
        for axis, per in ((0, self.uperiod), (1, self.vperiod)):
            if per:
                for k in range(1, len(uv)):
                    d = uv[k, axis] - uv[k - 1, axis]
                    uv[k, axis] -= per * round(d / per)
        return uv


def arc_params(pts):
    d = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    return np.r_[0.0, np.cumsum(d)]


# ---------------------------------------------------------------- OCC B-spline builders

def bspline2d(poles, knots_flat, degree):
    """Geom2d_BSplineCurve from 2D poles and a flat (clamped) knot vector."""
    ks, ms = _knots_mults(knots_flat)
    P = TColgp_Array1OfPnt2d(1, len(poles))
    for i, (a, b) in enumerate(poles):
        P.SetValue(i + 1, gp_Pnt2d(float(a), float(b)))
    return Geom2d_BSplineCurve(P, ks, ms, degree)


def bspline3d(poles, knots_flat, degree):
    ks, ms = _knots_mults(knots_flat)
    P = TColgp_Array1OfPnt(1, len(poles))
    for i, p in enumerate(poles):
        P.SetValue(i + 1, gp_Pnt(*map(float, p)))
    return Geom_BSplineCurve(P, ks, ms, degree)


def _knots_mults(flat):
    vals, mults = [], []
    for k in flat:
        if vals and abs(k - vals[-1]) < 1e-14:
            mults[-1] += 1
        else:
            vals.append(float(k))
            mults.append(1)
    K = TColStd_Array1OfReal(1, len(vals))
    M = TColStd_Array1OfInteger(1, len(vals))
    for i, (k, m) in enumerate(zip(vals, mults)):
        K.SetValue(i + 1, k)
        M.SetValue(i + 1, m)
    return K, M


def curve_data(c):
    """(poles k x 3 or k x 2, flat knots, degree) of a Geom/Geom2d B-spline curve."""
    n = c.NbPoles()
    if hasattr(c.Pole(1), 'Z'):
        poles = np.array([xyz(c.Pole(i)) for i in range(1, n + 1)])
    else:
        poles = np.array([[c.Pole(i).X(), c.Pole(i).Y()] for i in range(1, n + 1)])
    flat = []
    for i in range(1, c.NbKnots() + 1):
        flat += [c.Knot(i)] * c.Multiplicity(i)
    return poles, np.array(flat), c.Degree()


# ---------------------------------------------------------------- fitting

def lsq_spline(t, values, n_spans, degree=3, ends=None, weights=None):
    """Least-squares B-spline (scipy) through values (k x d) at t, n_spans uniform-in-data spans, optionally with
    the first and last value pinned (heavy weights)."""
    t = np.asarray(t, float)
    k = degree
    n_spans = max(1, min(n_spans, len(t) - 1))
    inner = np.quantile(t, np.linspace(0, 1, n_spans + 1))[1:-1] if n_spans > 1 else np.array([])
    inner = np.unique(inner)
    knots = np.r_[[t[0]] * (k + 1), inner, [t[-1]] * (k + 1)]
    w = np.ones(len(t)) if weights is None else np.asarray(weights, float)
    if ends is not None:
        w = w.copy()
        w[0] = w[-1] = 1e6
    # scipy needs enough points per span (Schoenberg-Whitney); fall back to fewer spans if it refuses
    while True:
        try:
            spl = make_lsq_spline(t, values, knots, k=k, w=w)
            break
        except Exception:
            if len(inner) == 0:
                k = max(1, min(k, len(t) - 1))
                knots = np.r_[[t[0]] * (k + 1), [t[-1]] * (k + 1)]
                spl = make_lsq_spline(t, values, knots, k=k, w=w)
                break
            inner = inner[::2] if len(inner) > 1 else np.array([])
            knots = np.r_[[t[0]] * (k + 1), inner, [t[-1]] * (k + 1)]
    c = np.array(spl.c, dtype=float)
    if ends is not None:
        c[0] = ends[0]
        c[-1] = ends[1]
    return spl.t, c, k


def adaptive_lsq(fun, t0, t1, tol, degree=5, span=1.0, err_fun=None, max_spans=400, per_span=10, seed=None):
    """Least-squares B-spline of fun(t) (k-vectors) on [t0, t1] with the end values held exactly, knots added in
    the spans whose error exceeds tol. err_fun(spline, ts) -> errors per test parameter (default: distance to fun).
    Returns (flat knots, coefficients, degree, max error)."""
    from scipy.interpolate import BSpline as _B
    k = degree
    n_sp = max(1, int(math.ceil((t1 - t0) / span)))
    inner = list(np.linspace(t0, t1, n_sp + 1)[1:-1])
    if seed is not None:
        # knots of the curve being approximated, repeated so the approximation may break there as it does
        inner = sorted(list(seed) + [x for x in inner if min((abs(x - s) for s in seed), default=1) > (t1 - t0) * 1e-3])
    cache = {}

    def f(t):
        key = float(t)
        if key not in cache:
            cache[key] = np.asarray(fun(key), float)
        return cache[key]
    fa, fb = f(t0), f(t1)
    while True:
        knots = np.r_[[t0] * (k + 1), inner, [t1] * (k + 1)]
        n = len(knots) - k - 1
        brk = np.unique(np.r_[t0, inner, t1])
        ts = np.unique(np.concatenate([np.linspace(a, b, per_span + 1) for a, b in zip(brk[:-1], brk[1:])]))
        F = np.array([f(t) for t in ts])
        Bm = _B.design_matrix(ts, knots, k).toarray()
        # hold the end coefficients
        rhs = F - np.outer(Bm[:, 0], fa) - np.outer(Bm[:, -1], fb)
        inner_c, *_ = np.linalg.lstsq(Bm[:, 1:-1], rhs, rcond=None) if n > 2 else (np.zeros((0, F.shape[1])), None)
        c = np.vstack([fa, inner_c, fb])
        spl = _B(knots, c, k)
        test = np.unique(np.concatenate([np.linspace(a, b, 2 * per_span + 1)[1::2] for a, b in zip(brk[:-1], brk[1:])]))
        if err_fun is None:
            errs = np.linalg.norm(spl(test) - np.array([f(t) for t in test]), axis=1)
        else:
            errs = err_fun(spl, test)
        worst = float(errs.max())
        if worst <= tol or len(inner) + 1 >= max_spans:
            return knots, c, k, worst
        bad = set(np.searchsorted(brk, test[errs > tol], side='right') - 1)
        new = list(inner)
        for b in bad:
            b = min(max(b, 0), len(brk) - 2)
            new.append((brk[b] + brk[b + 1]) / 2)
        inner = sorted(new)


def approx3d_on_samples(fun, t0, t1, tol=CURVE_TOL, degree=5, span=1.0, seed=None):
    """A compact 3D B-spline within tol of fun(t) on [t0, t1], ends exact. Parameter = t."""
    knots, c, k, err = adaptive_lsq(fun, t0, t1, tol, degree=degree, span=span, seed=seed)
    return bspline3d(c, knots, k), err


def _interp(ts, X, degree):
    from scipy.interpolate import make_interp_spline
    k = min(degree, len(ts) - 1)
    if k % 2 == 0 and k > 1:
        k -= 1
    return make_interp_spline(ts, X, k=k)


# ---------------------------------------------------------------- curves on surfaces

class CurveOnSurface:
    """A border curve: 3D B-spline c3d on [t0, t1], and pcurves {id(surface): Geom2d curve} with the same t."""

    def __init__(self, c3d, t0, t1, pcurves, dev):
        self.c3d, self.t0, self.t1, self.pcurves, self.dev = c3d, t0, t1, pcurves, dev

    def value(self, t):
        return xyz(self.c3d.Value(t))

    def start(self):
        return self.value(self.t0)

    def end(self):
        return self.value(self.t1)


def fit_pcurve(surf, pts, t, pin_ends=True, spans=None, interpolate=False):
    """2D B-spline (u(t), v(t)) on surf through the projections of pts, ends pinned to the projections of the first and
    last point. Returns (Geom2d curve, uv of the points)."""
    uv = []
    guess = None
    for p in pts:
        r = surf.project(p, guess)
        if r is None:
            raise RuntimeError('projection failed')
        uv.append(r[:2])
        guess = r[:2]
    uv = surf.unwrap(uv)
    if interpolate and len(pts) >= 2:
        from scipy.interpolate import make_interp_spline
        spl = make_interp_spline(t, uv, k=min(3, len(pts) - 1))
        return bspline2d(spl.c, spl.t, spl.k), uv
    if spans is None:
        spans = max(1, min(int(round((t[-1] - t[0]) / PCURVE_SPAN)), (len(pts) - 1) // 3))
    knots, c, k = lsq_spline(t, uv, spans, degree=3, ends=(uv[0], uv[-1]) if pin_ends else None)
    return bspline2d(c, knots, k), uv


def curve_on_surface(surf, pts, spans=None, tol=CURVE_TOL, pin=(False, False), interpolate=False):
    """Border curve on one surface through pts (first and last are the ends). pin[k] True: the 3D curve's end is
    put exactly at that end point even if it lies off the surface (the deviation then shows in `dev`)."""
    pts = np.asarray(pts, float)
    t = arc_params(pts)
    c2d, uv = fit_pcurve(surf, pts, t, spans=spans, interpolate=interpolate)
    t0, t1 = float(t[0]), float(t[-1])
    if surf.is_plane:
        # exact: the 3D curve is the plane's affine image of the 2D curve
        pl = surf.s
        pos = pl.Position()
        o, xd, yd = xyz(pos.Location()), xyz(pos.XDirection()), xyz(pos.YDirection())
        poles2, flat, deg = curve_data(c2d)
        poles3 = o + poles2[:, :1] * xd + poles2[:, 1:2] * yd
        c3d = bspline3d(poles3, flat, deg)
        dev = 0.0
    else:
        def on_surface(tt):
            q = c2d.Value(tt)
            return surf.value(q.X(), q.Y())
        _, flat2, deg2 = curve_data(c2d)
        inner2 = [x for x in np.unique(flat2) if t0 < x < t1]
        seed = [x for x in inner2 for _ in range(max(1, 5 - deg2 + 1))]
        c3d, dev = approx3d_on_samples(on_surface, t0, t1, tol=tol, seed=seed)
    if pin[0] or pin[1]:
        if pin[0]:
            c3d.SetPole(1, gp_Pnt(*map(float, pts[0])))
        if pin[1]:
            c3d.SetPole(c3d.NbPoles(), gp_Pnt(*map(float, pts[-1])))
        # measure how far the pinned curve now lies from the surface's pcurve image
        ts = np.linspace(t0, t1, 400)
        img = np.array([surf.value(c2d.Value(float(x)).X(), c2d.Value(float(x)).Y()) for x in ts])
        cur = np.array([xyz(c3d.Value(float(x))) for x in ts])
        dev = max(dev, float(np.linalg.norm(img - cur, axis=1).max()))
    return CurveOnSurface(c3d, t0, t1, {id(surf): c2d}, dev), uv


def pcurve_of(surf, c3d, t0, t1, tol=CURVE_TOL):
    """Pcurve on surf of a 3D curve that lies on it, with the same parameter. Returns (Geom2d curve, largest 3D
    distance of the 3D curve from the surface, largest 3D deviation of the pcurve's image from the 3D curve)."""
    coarse_t = np.linspace(t0, t1, 33)
    coarse, guess = [], None
    for t in coarse_t:
        r = surf.project(xyz(c3d.Value(float(t))), guess)
        coarse.append(r[:2])
        guess = r[:2]
    coarse = surf.unwrap(coarse)
    dist_seen = [0.0]

    def fun(t):
        g = np.array([np.interp(t, coarse_t, coarse[:, 0]), np.interp(t, coarse_t, coarse[:, 1])])
        r = surf.project(xyz(c3d.Value(float(t))), tuple(g))
        uv = np.array(r[:2])
        for axis, per in ((0, surf.uperiod), (1, surf.vperiod)):
            if per:
                uv[axis] -= per * round((uv[axis] - g[axis]) / per)
        dist_seen[0] = max(dist_seen[0], r[2])
        return uv

    def err(spl, ts):
        img = surf.values(spl(ts))
        ref = np.array([xyz(c3d.Value(float(t))) for t in ts])
        return np.linalg.norm(img - ref, axis=1)
    knots, c, k, dev = adaptive_lsq(fun, t0, t1, tol, degree=5, span=(t1 - t0) / 4 + 1e-12, err_fun=err)
    return bspline2d(c, knots, k), float(dist_seen[0]), float(dev)


# ---------------------------------------------------------------- two surfaces

def on_both(s1, s2, p, g1=None, g2=None, iters=60):
    """Point on both surfaces nearest p (Newton on the two tangent planes, minimum-norm steps). Returns
    (point, uv1, uv2, residual) or None."""
    x = np.asarray(p, float).copy()
    for _ in range(iters):
        r1 = s1.project(x, g1)
        r2 = s2.project(x, g2)
        if r1 is None or r2 is None:
            return None
        g1, g2 = r1[:2], r2[:2]
        p1, p2 = s1.value(*g1), s2.value(*g2)
        n1 = s1.normal(*g1)
        n2 = s2.normal(*g2)
        if n1 is None or n2 is None:
            return None
        f = np.array([n1 @ (x - p1), n2 @ (x - p2)])
        J = np.array([n1, n2])
        # minimum-norm correction: x -= J^T (J J^T)^-1 f
        JJ = J @ J.T
        if abs(np.linalg.det(JJ)) < 1e-12:      # tangent surfaces: alternate projections instead
            x = (p1 + p2) / 2
        else:
            x = x - J.T @ np.linalg.solve(JJ, f)
        if abs(f).max() < 1e-12:
            break
    r1 = s1.project(x, g1)
    r2 = s2.project(x, g2)
    return x, r1[:2], r2[:2], max(r1[2], r2[2])


def on_three(s1, s2, s3, p, iters=60):
    """Point on three surfaces near p (Newton on the three tangent planes)."""
    x = np.asarray(p, float).copy()
    gs = [None, None, None]
    res = None
    for _ in range(iters):
        rows, f = [], []
        for k, s in enumerate((s1, s2, s3)):
            r = s.project(x, gs[k])
            if r is None:
                return None
            gs[k] = r[:2]
            n = s.normal(*gs[k])
            if n is None:
                return None
            rows.append(n)
            f.append(n @ (x - s.value(*gs[k])))
        J = np.array(rows)
        f = np.array(f)
        res = abs(f).max()
        if res < 1e-12:
            break
        try:
            x = x - np.linalg.solve(J, f)
        except np.linalg.LinAlgError:
            return None
    return x, res


def curve_on_two(s1, s2, pts, tol=CURVE_TOL):
    """Crossing curve of two surfaces through (exact points near) pts. The first and last pts are kept as the ends
    if they already lie on both. Dense exact points are found by Newton between neighbouring exact points."""
    pts = np.asarray(pts, float)
    exact = []
    g1 = g2 = None
    for p in pts:
        r = on_both(s1, s2, p, g1, g2)
        if r is None or r[3] > tol:
            raise RuntimeError('no crossing point near %s (%s)' % (p, None if r is None else r[3]))
        exact.append(r[0])
        g1, g2 = r[1], r[2]
    exact = np.array(exact)
    # a coarse guide through the exact points; the curve's points are the guide's points pulled onto the crossing
    t = arc_params(exact)
    guide = _interp(t, exact, 3)
    t0, t1 = float(t[0]), float(t[-1])

    def fun(tt):
        m = on_both(s1, s2, guide(tt))
        if m is None or m[3] > tol:
            raise RuntimeError('crossing lost at t=%.4f' % tt)
        return m[0]
    knots, c, k, _ = adaptive_lsq(fun, t0, t1, tol / 2, degree=5, span=1.0)
    c3d = bspline3d(c, knots, k)
    pc1, d1, e1 = pcurve_of(s1, c3d, t0, t1, tol)
    pc2, d2, e2 = pcurve_of(s2, c3d, t0, t1, tol)
    return CurveOnSurface(c3d, t0, t1, {id(s1): pc1, id(s2): pc2}, max(d1, d2, e1, e2))
