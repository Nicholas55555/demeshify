"""Rolling-ball spine points for many STL vertices at once, with the same floating-point results as
geom.spine_point called once per vertex.

blendfit.fit_radius evaluates the spine point of up to 120 vertices for each trial radius of a golden-section search
(about 45 trials, then up to 6 round radii): some 5,000 calls of geom.spine_point per surface pair, each a Newton
solve of 2-10 steps on 3-vectors, almost all of it NumPy call overhead. Here each Newton step runs for all the
vertices still iterating at once.

Bit for bit the same: every operation is the one geom.spine_point / geom.natural_sd apply to one point, applied to
each row of a stack (checked on this machine and NumPy 2.5.5 with OpenBLAS, OPENBLAS_NUM_THREADS=1, by
test_fit_exact.py, which compares every output of the two versions on real parts):
- a 3-vector product with a fixed vector, which NumPy sends through BLAS gemv for one row, is done per row as
  (k,1,3) @ (3,) (a stacked matmul makes the same gemv call for each row; (k,3) @ (3,) would not: OpenBLAS's
  multi-row kernel sums in another order);
- 2x2 systems, determinants, (2,3)@(3,2) and (3,2)@(2,) products: stacked matmul / linalg, which loop the same
  routine over the stack;
- norms of 3-vectors: np.linalg.norm(..., axis=1), the same sum as the 1-D norm here;
- dot products of two 3-vectors: (k,1,3) @ (k,3,1), the same as the 1-D dot here.
Each vertex stops at its own convergence or failure, as the one-point loop does, and later steps leave it alone.
"""
from __future__ import annotations

import math

import numpy as np


def _matvec(rows, v):
    """rows (k,3) @ v (3,) with each row's result as (1,3) @ (3,) gives it."""
    return (rows[:, None, :] @ v)[:, 0]


def natural_sd_rows(s, p):
    """geom.natural_sd(s, row) for every row of p (k,3): (values (k,), gradients (k,3))."""
    k = s['kind']
    if k == 'plane':
        return _matvec(p, s['normal']) - s['offset'], np.tile(s['normal'], (len(p), 1))
    if k == 'cylinder':
        q = p - s['point']
        radial = q - np.outer(_matvec(q, s['axis']), s['axis'])
        rho = np.linalg.norm(radial, axis=1)
        return rho - s['radius'], radial / np.maximum(rho, 1e-15)[:, None]
    if k == 'sphere':
        q = p - s['centre']
        rho = np.linalg.norm(q, axis=1)
        return rho - s['radius'], q / np.maximum(rho, 1e-15)[:, None]
    if k == 'cone':
        a, ang = s['axis'], s['half_angle']
        q = p - s['apex']
        h = _matvec(q, a)
        radial = q - np.outer(h, a)
        rho = np.linalg.norm(radial, axis=1)
        ru = radial / np.maximum(rho, 1e-15)[:, None]
        n = ru * math.cos(ang) - np.outer(np.full(len(p), math.sin(ang)), a)
        return rho * math.cos(ang) - h * math.sin(ang), n
    if k == 'torus':
        a = s['axis']
        q = p - s['point']
        h = _matvec(q, a)
        radial = q - np.outer(h, a)
        rho = np.linalg.norm(radial, axis=1)
        ru = radial / np.maximum(rho, 1e-15)[:, None]
        ring = s['point'] + ru * s['major']
        d = p - ring
        dn = np.linalg.norm(d, axis=1)
        return dn - s['minor'], d / np.maximum(dn, 1e-15)[:, None]
    raise ValueError(k)


def spine_points(points, si, sj, ti, tj, iters=60, return_dead=False):
    """geom.spine_point(p, si, sj, ti, tj) for every row p of points (k,3), each from its own start p: (k,3), with a
    row of NaN where geom.spine_point returns None. With `return_dead`, also the rows where it returns None."""
    points = np.asarray(points, float)
    c_all = np.array(points, float)                  # each vertex starts at itself (start=None)
    active = np.ones(len(points), bool)
    dead = np.zeros(len(points), bool)
    for _ in range(iters):
        idx = np.flatnonzero(active)
        if not len(idx):
            break
        c = c_all[idx]
        gi_v, gi = natural_sd_rows(si, c)
        gj_v, gj = natural_sd_rows(sj, c)
        g = np.stack([gi_v - ti, gj_v - tj], axis=1)              # (k,2)
        J = np.stack([gi, gj], axis=1)                            # (k,2,3)
        JT = np.swapaxes(J, 1, 2)                                 # (k,3,2)
        JJ = J @ JT                                               # (k,2,2)
        singular = np.abs(np.linalg.det(JJ)) < 1e-14
        if singular.any():
            dead[idx[singular]] = True
            active[idx[singular]] = False
            ok = ~singular
            idx, c, g, JJ, JT = idx[ok], c[ok], g[ok], JJ[ok], JT[ok]
            if not len(idx):
                continue
        step = (JT @ np.linalg.solve(JJ, g[:, :, None]))[:, :, 0]  # (k,3)
        c = c - step
        gi_v, gi = natural_sd_rows(si, c)
        gj_v, gj = natural_sd_rows(sj, c)
        t = np.cross(gi, gj)
        nt = np.linalg.norm(t, axis=1)
        flat = nt < 1e-12
        if flat.any():
            dead[idx[flat]] = True
            active[idx[flat]] = False
            ok = ~flat
            idx, c, t, nt, step = idx[ok], c[ok], t[ok], nt[ok], step[ok]
            if not len(idx):
                continue
        t = t / nt[:, None]
        p = points[idx]
        move = ((p - c)[:, None, :] @ t[:, :, None])[:, 0, 0]
        c = c + move[:, None] * t
        c_all[idx] = c
        done = (np.linalg.norm(step, axis=1) < 1e-13) & (np.abs(move) < 1e-13)
        active[idx[done]] = False
    c_all[dead] = np.nan
    return (c_all, dead) if return_dead else c_all


def fit_radius(points, si, sj, signs, convex, r0):
    """blendfit.fit_radius with every trial radius's spine points worked out at once (same results)."""
    sgn = -1.0 if convex else 1.0
    points = np.asarray(points, float)

    def residuals(r):
        c = spine_points(points, si, sj, sgn * r * signs[0], sgn * r * signs[1])
        out = np.linalg.norm(points - c, axis=1) - r          # NaN where there is no spine point
        return out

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
