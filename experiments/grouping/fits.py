"""Least-squares fits of analytic surfaces to a patch's points (with per-point normals as a guide).

Every fit returns a dict {kind, params..., dist: distances of the points} or None. Distances are exact point-to-surface
distances of the fitted surface, so `dist.max()` is the figure to judge a fit by.
"""
import math

import numpy as np
from scipy.optimize import least_squares


def unit(v):
    n = np.linalg.norm(v)
    return v / n if n > 0 else v


def perp_frame(a):
    a = unit(a)
    helper = np.eye(3)[np.argmin(np.abs(a))]
    u = unit(np.cross(a, helper))
    v = np.cross(a, u)
    return u, v


# ---------------------------------------------------------------- distances

def d_plane(p, o, n):
    return np.abs((p - o) @ n)


def d_sphere(p, c, r):
    return np.abs(np.linalg.norm(p - c, axis=1) - r)


def axial(p, o, a):
    rel = p - o
    z = rel @ a
    rho = np.linalg.norm(rel - np.outer(z, a), axis=1)
    return rho, z


def d_cylinder(p, o, a, r):
    rho, _ = axial(p, o, a)
    return np.abs(rho - r)


def d_cone(p, apex, a, half):
    """Distance to the full double cone with apex, axis a and half angle `half` (rad)."""
    rho, z = axial(p, apex, a)
    # signed distance to the line rho = z tan(half) in the (rho, z) half plane, valid for the nappe z > 0
    return np.abs(rho * math.cos(half) - z * math.sin(half))


def d_torus(p, o, a, R, r):
    rho, z = axial(p, o, a)
    return np.abs(np.hypot(rho - R, z) - r)


# ---------------------------------------------------------------- fits

def fit_plane(p):
    o = p.mean(0)
    _, _, vt = np.linalg.svd(p - o, full_matrices=False)
    n = vt[-1]
    return dict(kind='plane', origin=o, normal=n, dist=d_plane(p, o, n))


def fit_sphere(p, normals=None):
    # algebraic start: |p|^2 = 2 c.p + (r^2 - |c|^2)
    A = np.c_[2 * p, np.ones(len(p))]
    b = (p * p).sum(1)
    sol, *_ = np.linalg.lstsq(A, b, rcond=None)
    c = sol[:3]
    r = math.sqrt(max(sol[3] + c @ c, 1e-12))

    def res(x):
        return np.linalg.norm(p - x[:3], axis=1) - x[3]
    out = least_squares(res, np.r_[c, r], method='lm', xtol=1e-15, ftol=1e-15)
    c, r = out.x[:3], abs(out.x[3])
    return dict(kind='sphere', centre=c, radius=r, dist=d_sphere(p, c, r))


def axis_from_normals_cylinder(normals):
    """Direction square to every normal (smallest singular vector)."""
    _, s, vt = np.linalg.svd(normals, full_matrices=False)
    return vt[-1], s[-1] / max(s[0], 1e-12)


def fit_circle_2d(q):
    A = np.c_[2 * q, np.ones(len(q))]
    b = (q * q).sum(1)
    sol, *_ = np.linalg.lstsq(A, b, rcond=None)
    c = sol[:2]
    return c, math.sqrt(max(sol[2] + c @ c, 1e-12))


def fit_cylinder(p, normals, axis_guess=None):
    a = axis_guess if axis_guess is not None else axis_from_normals_cylinder(normals)[0]
    a = unit(a)
    u, v = perp_frame(a)
    q = np.c_[(p - p.mean(0)) @ u, (p - p.mean(0)) @ v]
    c2, r = fit_circle_2d(q)
    o = p.mean(0) + c2[0] * u + c2[1] * v

    # parameters: origin (2 in the frame square to the axis), axis (2 angles), radius
    def unpack(x):
        aa = unit(a + x[2] * u + x[3] * v)
        oo = o + x[0] * u + x[1] * v
        return oo, aa, x[4]

    def res(x):
        oo, aa, rr = unpack(x)
        rho, _ = axial(p, oo, aa)
        return rho - rr
    out = least_squares(res, np.r_[0, 0, 0, 0, r], method='lm', xtol=1e-15, ftol=1e-15)
    oo, aa, rr = unpack(out.x)
    return dict(kind='cylinder', origin=oo, axis=aa, radius=abs(rr), dist=d_cylinder(p, oo, aa, abs(rr)))


def axis_line_from_normal_lines(p, normals, weights=None):
    """Least-squares line meeting every normal line (point p_i, direction n_i): the axis of a surface of
    revolution (sphere, torus, cone, cylinder are special cases). Plucker-style: find axis point o and
    direction a minimising sum ((o - p_i) . (a x n_i))^2 / |a x n_i|^2 ... solved in two steps: a from the
    normals' spread, then o by linear least squares for fixed a; refined jointly."""
    if weights is None:
        weights = np.ones(len(p))

    def residual(x):
        a = unit(np.array([math.cos(x[1]) * math.sin(x[0]), math.sin(x[1]) * math.sin(x[0]), math.cos(x[0])]))
        o = x[2:5]
        m = np.cross(a, normals)
        nm = np.linalg.norm(m, axis=1)
        nm = np.where(nm < 1e-9, 1e-9, nm)
        return weights * ((p - o) * m).sum(1) / nm

    best = None
    # direction candidates: principal directions of the normals and of the points
    cands = []
    _, _, vt = np.linalg.svd(normals - normals.mean(0), full_matrices=False)
    cands += list(vt)
    _, _, vt2 = np.linalg.svd(p - p.mean(0), full_matrices=False)
    cands += list(vt2)
    for a in cands:
        a = unit(a)
        th, ph = math.acos(np.clip(a[2], -1, 1)), math.atan2(a[1], a[0])
        x0 = np.r_[th, ph, p.mean(0)]
        try:
            out = least_squares(residual, x0, method='lm', xtol=1e-14, ftol=1e-14, max_nfev=2000)
        except Exception:
            continue
        cost = float((out.fun ** 2).sum())
        if best is None or cost < best[0]:
            best = (cost, out.x)
    th, ph = best[1][0], best[1][1]
    a = unit(np.array([math.cos(ph) * math.sin(th), math.sin(ph) * math.sin(th), math.cos(th)]))
    o = best[1][2:5]
    # move o to the foot of the points' centroid on the axis
    o = o + ((p.mean(0) - o) @ a) * a
    return o, a, best[0]


def fit_torus(p, normals, axis=None):
    if axis is None:
        o, a, _ = axis_line_from_normal_lines(p, normals)
    else:
        o, a = axis
    rho, z = axial(p, o, a)
    c2, r = fit_circle_2d(np.c_[rho, z])     # tube circle in the (rho, z) half plane
    o0 = o + c2[1] * a
    R0 = c2[0]
    u, v = perp_frame(a)

    def unpack(x):
        aa = unit(a + x[3] * u + x[4] * v)
        oo = o0 + x[0] * u + x[1] * v + x[2] * a
        return oo, aa, x[5], x[6]

    def res(x):
        oo, aa, RR, rr = unpack(x)
        rh, zz = axial(p, oo, aa)
        return np.hypot(rh - RR, zz) - rr
    out = least_squares(res, np.r_[0, 0, 0, 0, 0, R0, r], method='lm', xtol=1e-15, ftol=1e-15)
    oo, aa, RR, rr = unpack(out.x)
    return dict(kind='torus', origin=oo, axis=aa, major=RR, minor=abs(rr), dist=d_torus(p, oo, aa, RR, abs(rr)))


def fit_cone(p, normals, axis=None):
    if axis is None:
        o, a, _ = axis_line_from_normal_lines(p, normals)
    else:
        o, a = axis
    rho, z = axial(p, o, a)
    # line rho = k z + m in the (rho, z) plane
    A = np.c_[z, np.ones(len(z))]
    (k, m), *_ = np.linalg.lstsq(A, rho, rcond=None)
    if abs(k) < 1e-6:
        return None
    half = math.atan(abs(k))
    apex = o + (-m / k) * a
    if k < 0:
        a = -a
    u, v = perp_frame(a)

    def unpack(x):
        aa = unit(a + x[3] * u + x[4] * v)
        ap = apex + x[0] * u + x[1] * v + x[2] * a
        return ap, aa, x[5]

    def res(x):
        ap, aa, hh = unpack(x)
        rh, zz = axial(p, ap, aa)
        return rh * math.cos(hh) - zz * math.sin(hh)
    out = least_squares(res, np.r_[0, 0, 0, 0, 0, half], method='lm', xtol=1e-15, ftol=1e-15)
    ap, aa, hh = unpack(out.x)
    return dict(kind='cone', apex=ap, axis=aa, half=hh, dist=d_cone(p, ap, aa, hh))


def best_analytic(p, normals, tol, kinds=('plane', 'cylinder', 'cone', 'sphere', 'torus')):
    """Try the analytic kinds in order of simplicity; return the first whose largest distance is within tol,
    plus every attempt for the record."""
    tried = []
    for kind in kinds:
        try:
            if kind == 'plane':
                f = fit_plane(p)
            elif kind == 'sphere':
                f = fit_sphere(p, normals)
            elif kind == 'cylinder':
                f = fit_cylinder(p, normals)
            elif kind == 'cone':
                f = fit_cone(p, normals)
            elif kind == 'torus':
                f = fit_torus(p, normals)
        except Exception as exc:   # a fit that does not converge is just not a candidate
            tried.append((kind, None, repr(exc)))
            continue
        if f is None:
            continue
        tried.append((kind, float(f['dist'].max()), ''))
        if f['dist'].max() <= tol:
            return f, tried
    return None, tried
