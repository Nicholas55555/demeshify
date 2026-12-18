"""Analytic surfaces of the feature-rebuild experiment: distance functions, fitting to STL vertices, snapping to
round design values, and kernel tool faces for carving.

Surfaces are dicts: {'kind': 'plane', 'normal', 'offset'} | {'kind': 'cylinder', 'axis', 'point', 'radius'} |
{'kind': 'cone', 'axis', 'apex', 'half_angle'} | {'kind': 'sphere', 'centre', 'radius'} |
{'kind': 'torus', 'axis', 'point', 'major', 'minor'}.
"""
from __future__ import annotations

import math

import numpy as np

AXES = np.eye(3)


def unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def canonical_axis(a):
    a = unit(a)
    k = np.argmax(np.abs(a))
    return a if a[k] > 0 else -a


def foot(point, axis):
    """the point of the axis line nearest the origin (axis through `point`)."""
    return point - (point @ axis) * axis


# ------------------------------------------------------------------------------------ distances

def distance(s, p):
    """unsigned distance of points p (n,3) to the (infinite) surface."""
    p = np.atleast_2d(p)
    k = s['kind']
    if k == 'plane':
        return np.abs(p @ s['normal'] - s['offset'])
    if k == 'cylinder':
        q = p - s['point']
        r = np.linalg.norm(q - np.outer(q @ s['axis'], s['axis']), axis=1)
        return np.abs(r - s['radius'])
    if k == 'cone':
        q = p - s['apex']
        h = q @ s['axis']
        r = np.linalg.norm(q - np.outer(h, s['axis']), axis=1)
        a = s['half_angle']
        # distance to the cone's generator line in the (r, h) half-plane (nappe on h > 0 side)
        return np.abs(r * math.cos(a) - h * math.sin(a))
    if k == 'sphere':
        return np.abs(np.linalg.norm(p - s['centre'], axis=1) - s['radius'])
    if k == 'torus':
        q = p - s['point']
        h = q @ s['axis']
        r = np.linalg.norm(q - np.outer(h, s['axis']), axis=1)
        return np.abs(np.hypot(r - s['major'], h) - s['minor'])
    raise ValueError(k)


class SurfaceTable:
    """The surfaces as arrays, to find at once which of them can pass near a point (performance): near(p, within)
    gives, in ascending order, every surface whose distance() at p could be under `within`, perhaps a few more. Its
    distances are distance()'s formulas for all surfaces of a kind at once, which can differ from distance()'s own in
    the last bits: a caller keeps a margin in `within` and tests each surface returned with distance() itself, so it
    finds exactly the surfaces it would find testing every one. A surface of another kind, or with a parameter that
    is not a number, is always returned (distance() then answers or raises as it would)."""

    def __init__(self, surfaces):
        rows, ids, other = {}, {}, []
        for k, s in enumerate(surfaces):
            kind = s.get('kind') if isinstance(s, dict) else None
            try:
                if kind == 'plane':
                    r = [*np.asarray(s['normal'], float).reshape(3), float(s['offset'])]
                elif kind == 'cylinder':
                    r = [*np.asarray(s['point'], float).reshape(3), *np.asarray(s['axis'], float).reshape(3),
                         float(s['radius'])]
                elif kind == 'cone':
                    a = float(s['half_angle'])
                    r = [*np.asarray(s['apex'], float).reshape(3), *np.asarray(s['axis'], float).reshape(3),
                         math.cos(a), math.sin(a)]
                elif kind == 'sphere':
                    r = [*np.asarray(s['centre'], float).reshape(3), float(s['radius'])]
                elif kind == 'torus':
                    r = [*np.asarray(s['point'], float).reshape(3), *np.asarray(s['axis'], float).reshape(3),
                         float(s['major']), float(s['minor'])]
                else:
                    other.append(k)
                    continue
            except (KeyError, TypeError, ValueError):
                other.append(k)
                continue
            rows.setdefault(kind, []).append(r)
            ids.setdefault(kind, []).append(k)
        self.groups = [(kind, np.asarray(ids[kind], int), np.asarray(rows[kind], float)) for kind in rows]
        self.other = np.asarray(other, int)

    def near(self, p, within):
        p = np.asarray(p, float).reshape(3)
        parts = [self.other]
        for kind, ids, a in self.groups:
            if kind == 'plane':
                d = np.abs(a[:, :3] @ p - a[:, 3])
            elif kind == 'sphere':
                d = np.abs(np.linalg.norm(p - a[:, :3], axis=1) - a[:, 3])
            else:
                q = p - a[:, :3]
                h = np.einsum('ij,ij->i', q, a[:, 3:6])
                r = np.linalg.norm(q - h[:, None] * a[:, 3:6], axis=1)
                if kind == 'cylinder':
                    d = np.abs(r - a[:, 6])
                elif kind == 'cone':
                    d = np.abs(r * a[:, 6] - h * a[:, 7])
                else:
                    d = np.abs(np.hypot(r - a[:, 6], h) - a[:, 7])
            parts.append(ids[~(d >= within)])       # under `within`, or not a number
        return np.sort(np.concatenate(parts)).tolist()


# ------------------------------------------------------------------------------------ fitting

def fit_plane(points, normal_hint=None):
    c = points.mean(axis=0)
    u, sv, vt = np.linalg.svd(points - c)
    n = vt[2]
    if normal_hint is not None and n @ normal_hint < 0:
        n = -n
    return {'kind': 'plane', 'normal': n, 'offset': float(n @ c)}


def fit_circle_2d(xy):
    A = np.column_stack([2 * xy[:, 0], 2 * xy[:, 1], np.ones(len(xy))])
    b = (xy ** 2).sum(axis=1)
    sol, *_ = np.linalg.lstsq(A, b, rcond=None)
    cx, cy = sol[0], sol[1]
    r = math.sqrt(sol[2] + cx * cx + cy * cy)
    # Gauss-Newton polish of geometric distance
    x = np.array([cx, cy, r])
    for _ in range(20):
        d = xy - x[:2]
        rho = np.linalg.norm(d, axis=1)
        res = rho - x[2]
        J = np.column_stack([-d[:, 0] / rho, -d[:, 1] / rho, -np.ones(len(xy))])
        step, *_ = np.linalg.lstsq(J, -res, rcond=None)
        x = x + step
        if np.abs(step).max() < 1e-12:
            break
    return x[:2], x[2]


def frame(axis):
    axis = unit(axis)
    t = AXES[np.argmin(np.abs(axis))]
    u = unit(np.cross(axis, t))
    v = np.cross(axis, u)
    return u, v


def fit_cylinder_fixed_axis(points, axis):
    u, v = frame(axis)
    xy = np.column_stack([points @ u, points @ v])
    c, r = fit_circle_2d(xy)
    point = c[0] * u + c[1] * v
    return {'kind': 'cylinder', 'axis': unit(axis), 'point': point, 'radius': float(r)}


# ------------------------------------------------------------------------------------ snapping

GRIDS = (1.0, 0.5, 0.25, 0.1, 0.05, 0.025, 0.02, 0.01, 0.005)
TOL_FIT = 0.005          # snapped surfaces must still hold their STL vertices this close
LOOSE_NORMAL = 0.05      # radians: a plane's normal may snap this far when its vertices stay within the limit


def snap_value(x, tol, grids=GRIDS):
    for g in grids:
        y = round(x / g) * g
        if abs(y - x) <= tol:
            return float(round(y, 9)), g
    return float(x), None


def candidates(x, grids=GRIDS, reach=0.006):
    """(value, rank) on each grid within reach of x, coarsest first; the value itself last (rank len(grids))."""
    out, seen = [], set()
    for rank, g in enumerate(grids):
        y = round(round(x / g) * g, 9)
        if abs(y - x) <= reach and y not in seen:
            seen.add(y)
            out.append((y, rank))
    out.append((float(x), len(grids)))
    return out


NICE = [0.0, 0.5, math.sqrt(0.5), math.sqrt(3) / 2, 1.0, 1 / math.sqrt(3), math.sqrt(2.0 / 3.0), 1 / math.sqrt(6),
        2 / math.sqrt(6)]


def snap_direction(n, tol=2e-5):
    """snap a unit vector whose components are each +-NICE values (axis, 45, 30/60 degree directions)."""
    n = unit(n)
    out = np.array([min(NICE, key=lambda v: abs(abs(c) - v)) * np.sign(c) for c in n])
    if np.linalg.norm(out) > 0:
        out = unit(out)
        if np.linalg.norm(out - n) < tol:
            return out, True
    return n, False


def integer_scale(n):
    """s such that n*s is a vector of small integers, or None."""
    nz = np.abs(n[np.abs(n) > 1e-9])
    base = nz.min()
    ratios = nz / base
    for mult in (1, 2, 3):
        r = ratios * mult
        if np.all(np.abs(r - np.round(r)) < 1e-6) and np.round(r).max() <= 6:
            return mult / base
    return None


def _residual(s, points):
    return float(distance(s, points).max()) if len(points) else 0.0


SNAP_AXES = [True, True, True]     # which coordinate directions may carry round design positions


def snap_surface(s, points, tol_fit=TOL_FIT):
    """snap a fitted surface to round values where its STL vertices still lie within tol_fit (and no more than
    1 um worse than the fit); returns (surface, notes, residual before, residual after)."""
    s = dict(s)
    k = s['kind']
    before = _residual(s, points)
    limit = max(tol_fit, before) if before > tol_fit else min(tol_fit, before + 0.001)
    notes = []

    def best_of(make, params):
        """params: list of candidate lists [(value, rank)]; pick the combination with the lowest total rank whose
        residual is within limit (ties: smaller residual)."""
        import itertools
        best = None
        for combo in itertools.product(*params):
            rank = sum(c[1] for c in combo)
            if best is not None and rank > best[0]:
                continue
            trial = make([c[0] for c in combo])
            res = _residual(trial, points)
            if res <= limit and (best is None or (rank, res) < (best[0], best[1])):
                best = (rank, res, trial, combo)
        return best

    if k == 'plane':
        n, snapped = snap_direction(s['normal'])
        loose = False
        if not snapped and len(points) >= 3:
            # a sliver face (the magazines' 34 um x 265 mm strip) gives a plane whose tilt about its long axis is
            # float32 noise (0.37 degrees there). Its normal snaps to the nearest nice direction within 3 degrees
            # when every vertex stays within the limit; a genuinely tilted face moves its vertices far more.
            n, snapped = snap_direction(s['normal'], LOOSE_NORMAL)
            loose = snapped
        if snapped:
            d = float((points @ n).mean()) if len(points) else float(s['offset'])
            trial = dict(s, normal=n, offset=d)
            if _residual(trial, points) <= limit:
                s = trial
                notes.append('normal (sliver)' if loose else 'normal')
        scale = integer_scale(s['normal'])
        if scale is not None and not all(SNAP_AXES[i] for i in range(3) if abs(s['normal'][i]) > 1e-9):
            scale = None
        if scale is not None:
            got = best_of(lambda v: dict(s, offset=v[0] / scale), [candidates(s['offset'] * scale)])
            if got is not None and got[3][0][1] < len(GRIDS):
                s = got[2]
                notes.append('offset %g' % GRIDS[got[3][0][1]])
    elif k == 'cylinder':
        a, snapped = snap_direction(s['axis'])
        if snapped:
            trial = dict(s, axis=a, point=foot(s['point'], a))
            if _residual(trial, points) <= limit:
                s = trial
                notes.append('axis')
            elif len(points) >= 5:
                trial = fit_cylinder_fixed_axis(points, a)
                if _residual(trial, points) <= limit:
                    s = trial
                    notes.append('axis (refit)')
        p = foot(s['point'], s['axis'])
        free = [i for i in range(3) if abs(s['axis'][i]) < 1e-9]
        if len(free) == 2:
            i, j = free

            def make(v):
                q = p.copy()
                q[i], q[j] = v[0], v[1]
                return dict(s, point=q, radius=v[2])
            ci = candidates(p[i]) if SNAP_AXES[i] else [(float(p[i]), len(GRIDS))]
            cj = candidates(p[j]) if SNAP_AXES[j] else [(float(p[j]), len(GRIDS))]
            got = best_of(make, [ci, cj, candidates(s['radius'])])
            if got is not None:
                s = got[2]
                notes.append('position+radius ranks %s' % [c[1] for c in got[3]])
        else:
            got = best_of(lambda v: dict(s, radius=v[0]), [candidates(s['radius'])])
            if got is not None:
                s = got[2]
                notes.append('radius')
    elif k == 'cone':
        a, snapped = snap_direction(s['axis'])
        if snapped and _residual(dict(s, axis=a), points) <= limit:
            s = dict(s, axis=a)
            notes.append('axis')
        ang = math.degrees(s['half_angle'])
        sa, g = snap_value(ang, 0.02, (15.0, 5.0, 1.0, 0.5))
        apex = s['apex']

        def make(v):
            return dict(s, apex=np.array(v[:3]), half_angle=math.radians(v[3]))
        params = [candidates(apex[k]) if SNAP_AXES[k] else [(float(apex[k]), len(GRIDS))] for k in range(3)] +             [[(sa, 0), (ang, 9)]]
        got = best_of(make, params)
        if got is not None:
            s = got[2]
            notes.append('apex+angle ranks %s' % [c[1] for c in got[3]])
    elif k == 'sphere':
        c = s['centre']
        got = best_of(lambda v: dict(s, centre=np.array(v[:3]), radius=v[3]),
                      [candidates(c[0]), candidates(c[1]), candidates(c[2]), candidates(s['radius'])])
        if got is not None:
            s = got[2]
            notes.append('centre+radius')
    after = _residual(s, points)
    return s, notes, before, after


# ------------------------------------------------------------------------------------ kernel faces

def tool_face(s, centre, reach, seam=None):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Ax3, gp_Cone, gp_Cylinder, gp_Dir, gp_Pln, gp_Pnt, gp_Sphere, gp_Torus
    k = s['kind']
    if k == 'plane':
        n = s['normal']
        on = centre + (s['offset'] - n @ centre) * n
        return BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(*map(float, on)), gp_Dir(*map(float, n))),
                                       -reach, reach, -reach, reach).Face()
    if k == 'cylinder':
        a = s['axis']
        on = s['point'] + ((centre - s['point']) @ a) * a
        ax3 = gp_Ax3(gp_Pnt(*map(float, on)), gp_Dir(*map(float, a)), gp_Dir(*map(float, seam))) if seam is not None \
            else gp_Ax3(gp_Pnt(*map(float, on)), gp_Dir(*map(float, a)))
        return BRepBuilderAPI_MakeFace(gp_Cylinder(ax3, float(s['radius'])), 0.0, 2 * math.pi, -reach, reach).Face()
    if k == 'cone':
        a = s['axis']
        apex = s['apex']
        # gp_Cone is placed at its reference circle; put it at the apex with radius 0 is not allowed: use a
        # reference circle one unit along the axis
        ref = 1.0
        loc = apex + ref * a
        rr = ref * math.tan(s['half_angle'])
        ax3 = gp_Ax3(gp_Pnt(*map(float, loc)), gp_Dir(*map(float, a)), gp_Dir(*map(float, seam))) if seam is not None \
            else gp_Ax3(gp_Pnt(*map(float, loc)), gp_Dir(*map(float, a)))
        cone = gp_Cone(ax3, float(s['half_angle']), float(rr))
        # v is measured along the generator from the reference circle; the apex is at v = -ref / cos(a)
        v_apex = -ref / math.cos(s['half_angle'])
        return BRepBuilderAPI_MakeFace(cone, 0.0, 2 * math.pi, v_apex + 1e-6, reach).Face()
    if k == 'sphere':
        ax3 = gp_Ax3(gp_Pnt(*map(float, s['centre'])), gp_Dir(0, 0, 1))
        return BRepBuilderAPI_MakeFace(gp_Sphere(ax3, float(s['radius']))).Face()
    if k == 'torus':                            # a carved fillet around a hole or boss (carve_blends.py)
        ax3 = gp_Ax3(gp_Pnt(*map(float, s['point'])), gp_Dir(*map(float, s['axis'])))
        return BRepBuilderAPI_MakeFace(gp_Torus(ax3, float(s['major']), float(s['minor']))).Face()
    raise ValueError(k)


def describe(s):
    k = s['kind']
    r = lambda v: np.round(v, 6).tolist()
    if k == 'plane':
        return 'plane n=%s d=%.6f' % (r(s['normal']), s['offset'])
    if k == 'cylinder':
        return 'cylinder axis=%s at %s R=%.6f' % (r(s['axis']), r(foot(s['point'], s['axis'])), s['radius'])
    if k == 'cone':
        return 'cone axis=%s apex=%s half=%.5f deg' % (r(s['axis']), r(s['apex']), math.degrees(s['half_angle']))
    if k == 'sphere':
        return 'sphere c=%s R=%.6f' % (r(s['centre']), s['radius'])
    if k == 'torus':
        return 'torus axis=%s at %s R=%.6f r=%.6f' % (r(s['axis']), r(s['point']), s['major'], s['minor'])
    return k


# ------------------------------------------------------------------------------ signed distances and gradients

def natural_sd(s, p):
    """signed distance along the surface's natural normal (plane: its normal; cylinder/cone/sphere/torus: away
    from the axis / centre / ring) and the gradient (unit) at p."""
    p = np.atleast_2d(np.asarray(p, float))
    k = s['kind']
    if k == 'plane':
        return p @ s['normal'] - s['offset'], np.tile(s['normal'], (len(p), 1))
    if k == 'cylinder':
        q = p - s['point']
        radial = q - np.outer(q @ s['axis'], s['axis'])
        rho = np.linalg.norm(radial, axis=1)
        return rho - s['radius'], radial / np.maximum(rho, 1e-15)[:, None]
    if k == 'sphere':
        q = p - s['centre']
        rho = np.linalg.norm(q, axis=1)
        return rho - s['radius'], q / np.maximum(rho, 1e-15)[:, None]
    if k == 'cone':
        a, ang = s['axis'], s['half_angle']
        q = p - s['apex']
        h = q @ a
        radial = q - np.outer(h, a)
        rho = np.linalg.norm(radial, axis=1)
        ru = radial / np.maximum(rho, 1e-15)[:, None]
        n = ru * math.cos(ang) - np.outer(np.full(len(p), math.sin(ang)), a)
        return rho * math.cos(ang) - h * math.sin(ang), n
    if k == 'torus':
        a = s['axis']
        q = p - s['point']
        h = q @ a
        radial = q - np.outer(h, a)
        rho = np.linalg.norm(radial, axis=1)
        ru = radial / np.maximum(rho, 1e-15)[:, None]
        ring = s['point'] + ru * s['major']
        d = p - ring
        dn = np.linalg.norm(d, axis=1)
        return dn - s['minor'], d / np.maximum(dn, 1e-15)[:, None]
    raise ValueError(k)


def spine_point(p, si, sj, ti, tj, start=None, iters=60):
    """the point c nearest p with natural_sd(si, c) = ti and natural_sd(sj, c) = tj (the rolling ball's centre
    curve, offsets ti, tj with their signs); returns c (or None)."""
    c = np.array(p if start is None else start, float)
    for _ in range(iters):
        gi_v, gi = natural_sd(si, c)
        gj_v, gj = natural_sd(sj, c)
        g = np.array([gi_v[0] - ti, gj_v[0] - tj])
        J = np.vstack([gi[0], gj[0]])
        JJ = J @ J.T
        if abs(np.linalg.det(JJ)) < 1e-14:
            return None
        step = J.T @ np.linalg.solve(JJ, g)
        c = c - step
        gi_v, gi = natural_sd(si, c)
        gj_v, gj = natural_sd(sj, c)
        t = np.cross(gi[0], gj[0])
        nt = np.linalg.norm(t)
        if nt < 1e-12:
            return None
        t /= nt
        move = (p - c) @ t
        c = c + move * t
        if np.linalg.norm(step) < 1e-13 and abs(move) < 1e-13:
            break
    return c
