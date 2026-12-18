"""Rounds the design list misses: fit a sphere, cylinder, cone or torus to a patch of STL triangles.

For the feature route: a doubly curved round between design walls that no design surface describes (Hebelhalter's
patch 1) cannot be decided by any corner rule; it is a design surface in its own right. The STL's vertices lie on it
(to float32 precision), so a fit whose vertices all lie within `tol` of it is that surface.

    fit_round(points, normals, axes=(), tol=0.005) -> (accepted, best):
        accepted: the candidates whose worst vertex lies within `tol` (empty: no simple surface holds the patch);
        best: the five closest candidates whatever their distance; each {'surface': geom dict, 'max': mm, 'rms': mm}.
points (n, 3): the patch's vertices; normals (n, 3): unit vertex normals (from its triangles), used only to start the
fits; axes: directions worth trying as a torus or cylinder axis (the part's axes, its cylinders' axes).

    segment_patch(vertices, triangles, patch, axes=(), tol=0.005) -> (pieces, free): region growing with fit_round.
Caution: a torus has enough freedom to follow any small smooth piece within 5 um; pieces whose radii are hundreds of
mm with major close to minor are such stand-ins, not design surfaces (Hebelhalter's patch 1: 9 of its 10 pieces).

    vertex_normals(vertices, triangles, ids) -> (unique vertex ids, unit normals) for the triangles `ids`.
"""
from __future__ import annotations

import math

import numpy as np

try:
    from scipy.optimize import least_squares
except ImportError:                                  # the refits are skipped; the direct fits still run
    least_squares = None


def _unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def vertex_normals(vertices, triangles, ids):
    tri = vertices[triangles[ids]]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])        # area-weighted
    used = np.unique(triangles[ids])
    index = {int(v): k for k, v in enumerate(used)}
    out = np.zeros((len(used), 3))
    for t, row in zip(triangles[ids], n):
        for v in t:
            out[index[int(v)]] += row
    out /= np.maximum(np.linalg.norm(out, axis=1), 1e-15)[:, None]
    return used, out


# ------------------------------------------------------------------------------------------------ distances

def sphere_distance(s, p):
    return np.linalg.norm(p - s['centre'], axis=1) - s['radius']


def cylinder_distance(s, p):
    q = p - s['point']
    return np.linalg.norm(q - np.outer(q @ s['axis'], s['axis']), axis=1) - s['radius']


def torus_distance(s, p):
    q = p - s['point']
    h = q @ s['axis']
    rho = np.linalg.norm(q - np.outer(h, s['axis']), axis=1)
    return np.hypot(rho - s['major'], h) - s['minor']


def cone_distance(s, p):
    q = p - s['apex']
    h = q @ s['axis']
    rho = np.linalg.norm(q - np.outer(h, s['axis']), axis=1)
    return rho * math.cos(s['half_angle']) - h * math.sin(s['half_angle'])


DISTANCE = {'sphere': sphere_distance, 'cylinder': cylinder_distance, 'torus': torus_distance, 'cone': cone_distance}


def _score(s, points):
    d = np.abs(DISTANCE[s['kind']](s, points))
    return {'surface': s, 'max': float(d.max()), 'rms': float(np.sqrt(np.mean(d * d)))}


# ------------------------------------------------------------------------------------------------- the fits

def _circle_2d(xy):
    """Algebraic circle through 2D points: (centre, radius)."""
    a = np.c_[2 * xy, np.ones(len(xy))]
    b = (xy * xy).sum(axis=1)
    (cx, cy, k), *_ = np.linalg.lstsq(a, b, rcond=None)
    return np.array([cx, cy]), math.sqrt(max(k + cx * cx + cy * cy, 0.0))


def _frame(axis):
    axis = _unit(axis)
    helper = np.eye(3)[int(np.argmin(np.abs(axis)))]
    u = _unit(np.cross(axis, helper))
    return axis, u, np.cross(axis, u)


def fit_sphere(points):
    a = np.c_[2 * points, np.ones(len(points))]
    b = (points * points).sum(axis=1)
    (cx, cy, cz, k), *_ = np.linalg.lstsq(a, b, rcond=None)
    centre = np.array([cx, cy, cz])
    s = {'kind': 'sphere', 'centre': centre, 'radius': math.sqrt(max(k + centre @ centre, 0.0))}
    if least_squares is not None:
        fit = least_squares(lambda x: np.linalg.norm(points - x[:3], axis=1) - x[3], np.r_[centre, s['radius']])
        s = {'kind': 'sphere', 'centre': fit.x[:3], 'radius': float(abs(fit.x[3]))}
    return s


def fit_cylinder(points, axis):
    axis, u, v = _frame(axis)
    q = points - points.mean(axis=0)
    centre, radius = _circle_2d(np.c_[q @ u, q @ v])
    point = points.mean(axis=0) + centre[0] * u + centre[1] * v
    s = {'kind': 'cylinder', 'axis': axis, 'point': point, 'radius': radius}
    if least_squares is not None:
        def residual(x):
            a = _unit(x[:3])
            q = points - x[3:6]
            return np.linalg.norm(q - np.outer(q @ a, a), axis=1) - x[6]
        fit = least_squares(residual, np.r_[axis, point, radius])
        s = {'kind': 'cylinder', 'axis': _unit(fit.x[:3]), 'point': fit.x[3:6], 'radius': float(abs(fit.x[6]))}
    return s


def _torus_from_axis(points, normals, axis):
    """With the axis direction known: its position from the normals (each normal line of a torus meets its axis), then
    the tube's circle in the (distance from the axis, height) plane."""
    axis, u, v = _frame(axis)
    m = np.cross(normals, axis)                     # (p - c) . (n x a) = 0 for a point c on the axis
    rows = np.c_[m @ u, m @ v]
    rhs = np.einsum('ij,ij->i', points, m)
    if np.linalg.matrix_rank(rows) < 2:
        return None
    (cu, cv), *_ = np.linalg.lstsq(rows, rhs, rcond=None)
    point = cu * u + cv * v
    q = points - point
    h = q @ axis
    rho = np.linalg.norm(q - np.outer(h, axis), axis=1)
    centre, minor = _circle_2d(np.c_[rho, h])
    return {'kind': 'torus', 'axis': axis, 'point': point + centre[1] * axis, 'major': float(centre[0]),
            'minor': float(minor)}


def _refine_torus(s, points):
    if least_squares is None:
        return s

    def residual(x):
        a = _unit(x[:3])
        q = points - x[3:6]
        h = q @ a
        rho = np.linalg.norm(q - np.outer(h, a), axis=1)
        return np.hypot(rho - x[6], h) - x[7]

    fit = least_squares(residual, np.r_[s['axis'], s['point'], s['major'], s['minor']])
    return {'kind': 'torus', 'axis': _unit(fit.x[:3]), 'point': fit.x[3:6], 'major': float(fit.x[6]),
            'minor': float(abs(fit.x[7]))}


def _axis_candidates(normals, axes):
    """Directions to try as an axis: those given, the three coordinate axes, and the normals' least-spread
    direction (a cylinder's or cone's axis is square to, or evenly tilted from, all its normals)."""
    out = [_unit(a) for a in axes] + [np.eye(3)[k] for k in range(3)]
    covariance = normals.T @ normals
    _, vectors = np.linalg.eigh(covariance)
    out.append(vectors[:, 0])
    unique = []
    for a in out:
        if not any(abs(float(a @ b)) > 1 - 1e-9 for b in unique):
            unique.append(a)
    return unique


def segment_patch(vertices, triangles, patch, axes=(), tol=0.005, seed_size=30, least=12):
    """Split a patch into pieces that each lie on one simple surface (region growing), and what is left free-form.

    From the unclaimed triangle with the most unclaimed neighbours, a seed of `seed_size` triangles (breadth first)
    is fitted (fit_round); the best fit within `tol` grows over neighbouring triangles whose vertices all lie within
    `tol` of it, refitted on the grown piece now and then. Pieces under `least` triangles are given back.
    Returns (pieces, free): pieces [{'surface', 'triangles', 'max'}], biggest first; free, the triangle ids no simple
    surface holds."""
    from collections import defaultdict, deque

    patch = [int(t) for t in patch]
    members = set(patch)
    edge_tris = defaultdict(list)
    for t in patch:
        a, b, c = triangles[t]
        for u, v in ((a, b), (b, c), (c, a)):
            edge_tris[(min(u, v), max(u, v))].append(t)
    neighbours = {t: set() for t in patch}
    for tris in edge_tris.values():
        for t in tris:
            neighbours[t].update(o for o in tris if o != t)
    unclaimed, pieces, given_back = set(patch), [], set()
    while unclaimed - given_back:
        start = max(unclaimed - given_back, key=lambda t: (len(neighbours[t] & unclaimed), -t))
        seed, queue = [], deque([start])
        seen = {start}
        while queue and len(seed) < seed_size:
            t = queue.popleft()
            seed.append(t)
            for o in sorted(neighbours[t] & unclaimed):
                if o not in seen:
                    seen.add(o)
                    queue.append(o)
        ids = np.asarray(seed)
        used, normals = vertex_normals(vertices, triangles, ids)
        accepted, _ = fit_round(vertices[used], normals, axes, tol)
        if not accepted:
            given_back.add(start)
            continue
        surface = accepted[0]['surface']
        piece = set(seed)
        frontier = set().union(*(neighbours[t] for t in piece)) & unclaimed - piece
        grown_since_fit = 0
        while frontier:
            take = [t for t in sorted(frontier)
                    if float(np.abs(DISTANCE[surface['kind']](surface, vertices[triangles[t]])).max()) <= tol]
            if not take:
                break
            piece.update(take)
            grown_since_fit += len(take)
            if grown_since_fit >= max(20, len(piece) // 4):          # refit on the grown piece
                ids = np.asarray(sorted(piece))
                used, normals = vertex_normals(vertices, triangles, ids)
                refit, _ = fit_round(vertices[used], normals, axes, tol)
                if refit:
                    surface = refit[0]['surface']
                grown_since_fit = 0
            frontier = set().union(*(neighbours[t] for t in take)) & unclaimed - piece
        if len(piece) < least:
            given_back.add(start)
            continue
        ids = np.asarray(sorted(piece))
        worst = float(np.abs(DISTANCE[surface['kind']](surface, vertices[np.unique(triangles[ids])])).max())
        pieces.append({'surface': surface, 'triangles': ids, 'max': worst})
        unclaimed -= piece
    pieces.sort(key=lambda p: -len(p['triangles']))
    return pieces, sorted(unclaimed)


def fit_round(points, normals, axes=(), tol=0.005):
    points = np.asarray(points, float)
    normals = np.asarray(normals, float)
    found = [_score(fit_sphere(points), points)]
    for axis in _axis_candidates(normals, axes):
        found.append(_score(fit_cylinder(points, axis), points))
        torus = _torus_from_axis(points, normals, axis)
        if torus is not None and torus['minor'] > 0:
            found.append(_score(_refine_torus(torus, points), points))
    found = [f for f in found if np.isfinite(f['max'])]
    found.sort(key=lambda f: (f['max'], f['rms']))
    return [f for f in found if f['max'] <= tol], found[:5]
