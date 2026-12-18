"""patchfit.py: a free-form region of STL triangles as smooth, extendable B-spline surfaces, for a carve to cut with.

A prototype for the feature route's bounded carve, which cuts free-form regions (rounds and corners no primitive
holds) with facet sheets, the region's own triangles. Here the region becomes one smooth surface per piece:
- the region is cut into pieces at real folds (edges where neighbouring triangles turn more than FOLD_DEG);
- each piece is fitted as a height field over its own base plane: S(u, v) = O + u e1 + v e2 + h(u, v) n, with h a
  bicubic B-spline with simple knots. S is then a non-rational bicubic B-spline surface (its poles over the plane sit
  at the knots' Greville points), C2 everywhere: no C0 knot line, no kink, and no fold, since a height field cannot
  turn back on itself;
- the fit is a penalised least-squares one (P-spline: second differences of the coefficients), so where no STL
  vertex lies, past the piece's border, the surface runs on smoothly: the margin the carve cuts with;
- knots are refined until every STL vertex of the piece lies within `tol` (the route's acceptance: 0.005 mm), and
  the surface is checked against the triangles between vertices (`surface_tol`, 0.03 mm).

    fit_region(vertices, triangles, region, design=None, tol=0.005, surface_tol=0.03, margin=2.0) -> dict
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

FOLD_DEG = 45.0          # two triangles of the region turning more than this from each other: a fold, cut there
MIN_PIECE = 8            # triangles: a smaller piece is no surface of its own
STEEP_DEG = 80.0         # a piece is a height field over its base plane if no triangle turns further than this
TOL = 0.005              # mm: every STL vertex of the piece this close to the surface (the route's acceptance)
SURFACE_TOL = 0.03       # mm: the surface this close to the STL's triangles between vertices
MARGIN = 2.0             # mm: the surface runs on this far past the piece's border, for the carve to cut with
START_SPAN = 1.0         # mm: knot spacing to start from
MIN_SPAN = 0.1           # mm: finest knot spacing the refinement may reach
MAX_COEFFS = 8000        # coefficients (nu x nv) the refinement may reach
LAMBDAS = (1e-1, 1e-2, 1e-3, 1e-4, 1e-5, 1e-6)   # smoothing weights tried, smoothest first


def peak_memory_gb():
    """(peak commit, peak working set) of this process in GB (Windows; None elsewhere)."""
    import ctypes
    import sys
    if sys.platform != 'win32':
        return None
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),
                    ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
                    ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
                    ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                    ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t)]
    c = Counters()
    c.cb = ctypes.sizeof(c)
    get = ctypes.windll.psapi.GetProcessMemoryInfo
    get.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    if not get(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb):
        return None
    return round(c.PeakPagefileUsage / 2 ** 30, 3), round(c.PeakWorkingSetSize / 2 ** 30, 3)


# ------------------------------------------------------------------ the region's mesh

def read_stl(path):
    """(vertices, triangles) exactly as the route's frlib.read_stl gives them (shared vertices merged exactly,
    degenerate triangles dropped), so triangle ids match the route's regions."""
    import struct
    data = open(path, 'rb').read()
    tris = None
    if len(data) >= 84:
        count = struct.unpack('<I', data[80:84])[0]
        if 84 + 50 * count == len(data):
            record = np.dtype([('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')])
            tris = np.frombuffer(data, record, count, 84)['v'].astype(np.float64)
    if tris is None:
        numbers = []
        for line in data.decode('latin-1').splitlines():
            parts = line.split()
            if parts and parts[0] == 'vertex':
                numbers.append([float(np.float32(p)) for p in parts[1:4]])
        tris = np.array(numbers, float).reshape(-1, 3, 3)
    vertices, inverse = np.unique(tris.reshape(-1, 3), axis=0, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    keep = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    return vertices, faces[keep]


def unit(v):
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.where(n > 0, n, 1.0)


def triangle_normals(vertices, triangles):
    p = vertices[triangles]
    return unit(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]))


def edge_map(triangles, ids):
    """{(a, b) with a < b: [triangle ids]} over the given triangles."""
    edges = defaultdict(list)
    for t in ids:
        a, b, c = (int(x) for x in triangles[t])
        for u, v in ((a, b), (b, c), (c, a)):
            edges[(min(u, v), max(u, v))].append(int(t))
    return edges


def pieces_of(vertices, triangles, region, fold_deg=FOLD_DEG, min_piece=MIN_PIECE):
    """(pieces, folds): the region's triangles in connected pieces after cutting every edge whose two triangles turn
    more than `fold_deg` from each other; the folds as (edge, angle). Pieces under `min_piece` triangles join the
    neighbour they turn least from."""
    region = [int(t) for t in region]
    normals = triangle_normals(vertices, triangles[region])
    local = {t: i for i, t in enumerate(region)}
    edges = edge_map(triangles, region)
    cos_fold = math.cos(math.radians(fold_deg))
    folds, links = [], defaultdict(list)
    for e, ts in edges.items():
        if len(ts) != 2:
            continue
        a, b = local[ts[0]], local[ts[1]]
        c = float(normals[a] @ normals[b])
        if c < cos_fold:
            folds.append((e, math.degrees(math.acos(max(-1.0, min(1.0, c))))))
        links[a].append((b, c))
        links[b].append((a, c))
    label = -np.ones(len(region), int)
    n_pieces = 0
    for s in range(len(region)):
        if label[s] >= 0:
            continue
        label[s] = n_pieces
        stack = [s]
        while stack:
            k = stack.pop()
            for j, c in links[k]:
                if label[j] < 0 and c >= cos_fold:
                    label[j] = n_pieces
                    stack.append(j)
        n_pieces += 1
    # small pieces join the neighbour across their mildest fold
    while True:
        sizes = np.bincount(label, minlength=n_pieces)
        small = [p for p in range(n_pieces) if 0 < sizes[p] < min_piece]
        if not small:
            break
        p = small[0]
        best = None
        for k in np.flatnonzero(label == p):
            for j, c in links[k]:
                if label[j] != p and (best is None or c > best[1]):
                    best = (label[j], c)
        if best is None:
            break                                   # an island: left as it is
        label[label == p] = best[0]
    pieces = [[region[k] for k in np.flatnonzero(label == p)] for p in range(n_pieces) if np.any(label == p)]
    return sorted(pieces, key=len, reverse=True), folds


def outline_of(triangles, ids):
    """Border edges (a, b) of the triangles (edges used once)."""
    return [e for e, ts in edge_map(triangles, ids).items() if len(ts) == 1]


# ------------------------------------------------------------------ the base plane

def frame_of(vertices, triangles, ids):
    """(origin, e1, e2, n): the piece's base plane. n is the area-weighted mean of its triangle normals (so every
    triangle faces the same side as the plane, as far as the piece allows); e1 along the piece's longest extent."""
    p = vertices[triangles[ids]]
    cross = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    n = unit(cross.sum(axis=0))
    pts = vertices[np.unique(triangles[ids])]
    origin = pts.mean(axis=0)
    q = pts - origin
    q -= np.outer(q @ n, n)
    _, _, vt = np.linalg.svd(q, full_matrices=False)
    e1 = unit(vt[0] - (vt[0] @ n) * n)
    e2 = np.cross(n, e1)
    return origin, e1, e2, n


def height_field_check(vertices, triangles, ids, frame):
    """(ok, steepest deg, flipped): whether the piece is a height field over the frame's plane: no triangle turned
    more than STEEP_DEG from n, and every triangle keeps its orientation when projected."""
    origin, e1, e2, n = frame
    tn = triangle_normals(vertices, triangles[ids])
    steep = float(np.degrees(np.arccos(np.clip(tn @ n, -1, 1))).max())
    p = vertices[triangles[ids]] - origin
    u, v = p @ e1, p @ e2
    area2 = (u[:, 1] - u[:, 0]) * (v[:, 2] - v[:, 0]) - (u[:, 2] - u[:, 0]) * (v[:, 1] - v[:, 0])
    flipped = int((area2 <= 0).sum())
    return steep < STEEP_DEG and flipped == 0, steep, flipped


# ------------------------------------------------------------------ parametrisations

def plane_parametrisation(points, normals_area):
    """uv: coordinates in the base plane (the area-weighted mean normal), e1 along the longest extent."""
    n = unit(normals_area.sum(axis=0))
    q = points - points.mean(axis=0)
    q -= np.outer(q @ n, n)
    _, _, vt = np.linalg.svd(q, full_matrices=False)
    e1 = unit(vt[0] - (vt[0] @ n) * n)
    e2 = np.cross(n, e1)
    return np.c_[q @ e1, q @ e2], {'kind': 'plane', 'normal': n.tolist(), 'e1': e1.tolist()}


def cylinder_parametrisation(points, normals_area):
    """uv = (R theta, height): around the axis its normals turn about (the direction most nearly at right angles to
    all of them), R the radius of the circle best through the points seen along that axis. For a piece that turns
    like a round, its iso-lines follow it, and running on past its ends continues it the same way."""
    m = normals_area.T @ normals_area
    w, vecs = np.linalg.eigh(m)
    a = vecs[:, 0]
    b1 = unit(np.cross(a, [1.0, 0.0, 0.0] if abs(a[0]) < 0.9 else [0.0, 1.0, 0.0]))
    b2 = np.cross(a, b1)
    x, y = points @ b1, points @ b2
    d, e, f = np.linalg.lstsq(np.c_[x, y, np.ones_like(x)], -(x * x + y * y), rcond=None)[0]
    cx, cy = -d / 2, -e / 2
    r = math.sqrt(max(cx * cx + cy * cy - f, 1e-12))
    th = np.arctan2(y - cy, x - cx)
    order = np.sort(th)
    gaps = np.diff(np.r_[order, order[0] + 2 * math.pi])
    start = order[(int(np.argmax(gaps)) + 1) % len(order)]        # the data begins after its widest angular gap
    th = np.mod(th - start, 2 * math.pi)
    return np.c_[r * th, points @ a], {'kind': 'cylinder', 'axis': a.tolist(), 'radius': r,
                                       'turn_deg': float(np.degrees(th.max() - th.min())),
                                       'eigen': (w / w.sum()).tolist()}


def sphere_parametrisation(points, normals_area):
    """uv: the azimuthal equidistant map of the points' directions from the centre of the sphere best through them,
    centred on their mean direction, scaled by the radius (so roughly mm). A cap that turns up to nearly 180 degrees
    every way (a corner, a rounded end) maps one to one, and running on past its border continues it outward."""
    a = np.c_[points, np.ones(len(points))]
    sol = np.linalg.lstsq(a, -(points ** 2).sum(axis=1), rcond=None)[0]
    centre = -sol[:3] / 2
    r = math.sqrt(max(centre @ centre - sol[3], 1e-12))
    d = unit(points - centre)
    m = unit(d.sum(axis=0))
    if m @ unit(normals_area.sum(axis=0)) < 0:          # a concave cap: look from the other side
        m = -m
    e1 = unit(np.cross(m, [1.0, 0.0, 0.0] if abs(m[0]) < 0.9 else [0.0, 1.0, 0.0]))
    e2 = np.cross(m, e1)
    alpha = np.arccos(np.clip(d @ m, -1, 1))
    beta = np.arctan2(d @ e2, d @ e1)
    return np.c_[r * alpha * np.cos(beta), r * alpha * np.sin(beta)], {
        'kind': 'sphere', 'centre': centre.tolist(), 'radius': r, 'widest_deg': float(np.degrees(alpha.max()))}


def outline_loops(local_tris):
    """The outline of a triangle set as closed vertex loops (local ids)."""
    count = defaultdict(int)
    for a, b, c in local_tris:
        for u, v in ((a, b), (b, c), (c, a)):
            count[(u, v)] += 1
    nxt = {}
    for (u, v) in count:
        if (v, u) not in count:                # a directed edge with no twin: on the outline, interior on its left
            nxt[u] = v
    loops, seen = [], set()
    for s in nxt:
        if s in seen:
            continue
        loop, v = [], s
        while v not in seen and v in nxt:
            seen.add(v)
            loop.append(v)
            v = nxt[v]
        loops.append(loop)
    return loops


def embedding_parametrisation(points, local_tris):
    """uv: the mean-value embedding (Floater) with the outline on a circle by arc length, scaled to the outline's
    length: one to one for any disc-like piece."""
    loops = outline_loops(local_tris)
    if len(loops) != 1:
        raise ValueError('%d outline loops: not a disc' % len(loops))
    loop = loops[0]
    seg = np.linalg.norm(points[np.roll(loop, -1)] - points[loop], axis=1)
    length = seg.sum()
    s = np.r_[0.0, np.cumsum(seg)[:-1]] / length
    radius = length / (2 * math.pi)
    uv = _mean_value_embedding(points, local_tris, loop,
                               radius * np.c_[np.cos(2 * math.pi * s), np.sin(2 * math.pi * s)])
    return uv, {'kind': 'embedding', 'radius': radius}


def _mean_value_embedding(points, local_tris, loop, boundary_uv):
    """Floater's mean-value embedding: the outline's vertices `loop` fixed at `boundary_uv` (a convex polygon), every
    other vertex at the mean-value average of its neighbours. One to one for a disc-like piece."""
    from scipy import sparse
    from scipy.sparse.linalg import spsolve
    n = len(points)
    w = sparse.lil_matrix((n, n))
    for a, b, c in local_tris:
        for i, j, k in ((a, b, c), (b, c, a), (c, a, b)):
            e1, e2 = points[j] - points[i], points[k] - points[i]
            l1, l2 = np.linalg.norm(e1), np.linalg.norm(e2)
            if l1 < 1e-12 or l2 < 1e-12:
                continue
            ang = math.acos(np.clip(e1 @ e2 / (l1 * l2), -1, 1))
            t = math.tan(min(max(ang, 1e-3), math.pi - 1e-3) / 2)
            w[i, j] += t / l1
            w[i, k] += t / l2
    w = w.tocsr()
    uv = np.zeros((n, 2))
    fixed = np.zeros(n, bool)
    fixed[loop] = True
    uv[loop] = boundary_uv
    free = np.flatnonzero(~fixed)
    lap = sparse.diags(np.asarray(w.sum(1)).ravel()) - w
    rhs = -lap[free][:, np.flatnonzero(fixed)] @ uv[fixed]
    lff = lap[free][:, free].tocsc()
    uv[free] = np.column_stack([spsolve(lff, rhs[:, d]) for d in range(2)])
    return uv


STRIP_ASPECT = 3.0       # a disc-like piece at least this many times longer than wide is a strip (when nothing else
                         # passes, it is tried with the strip parametrisation)
STRIP_BOW = 0.1          # the strip's rectangle bows outward by this share of its width at each side's middle
LOCAL_REFINE = False     # local knot refinement for strips (fit_with's `local`): off until it passes 018's nose
                         # blend. On it, it reaches 3.0 um at the vertices but the surface folds (a normal 175 deg off)
                         # where the knots are dense: the penalty scales by the mean span, too weak there


def strip_parametrisation(points, local_tris):
    """uv for a long, narrow disc-like piece (a blend along an edge, 018's nose): the mean-value embedding with the
    outline on a rectangle of the piece's own length and width, its short sides at the strip's two ends, so that
    uniform knots spread evenly along it. (The disc embedding squeezes such a strip into a circle: 018's nose stalled
    at 21 um at the coefficient cap.) Length and width: from the piece's area and outline length, as a rectangle's.
    The ends: the outline vertices farthest apart over the piece's edges (two sweeps). Each short side takes the
    outline within half the width of an end, each long side the rest, by arc length."""
    from scipy import sparse
    from scipy.sparse.csgraph import dijkstra
    loops = outline_loops(local_tris)
    if len(loops) != 1:
        raise ValueError('%d outline loops: not a strip' % len(loops))
    loop = np.asarray(loops[0], int)
    seg = np.linalg.norm(points[np.roll(loop, -1)] - points[loop], axis=1)
    perimeter = float(seg.sum())
    p = points[local_tris]
    area = float(0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1).sum())
    half = perimeter / 4
    if half * half <= area:
        raise ValueError('not a strip: outline %.2f mm round %.3f mm2' % (perimeter, area))
    width = half - math.sqrt(half * half - area)
    length = half + math.sqrt(half * half - area)
    if length < STRIP_ASPECT * width:
        raise ValueError('not a strip: %.2f x %.2f mm' % (length, width))
    a, b = np.r_[local_tris[:, 0], local_tris[:, 1], local_tris[:, 2]], \
        np.r_[local_tris[:, 1], local_tris[:, 2], local_tris[:, 0]]
    graph = sparse.csr_matrix((np.linalg.norm(points[a] - points[b], axis=1), (a, b)), shape=(len(points),) * 2)
    tip_a = loop[int(np.argmax(dijkstra(graph, directed=False, indices=int(loop[0]))[loop]))]
    tip_b = loop[int(np.argmax(dijkstra(graph, directed=False, indices=int(tip_a))[loop]))]
    start = int(np.flatnonzero(loop == tip_a)[0])
    loop, seg = np.roll(loop, -start), np.roll(seg, -start)
    s = np.r_[0.0, np.cumsum(seg)[:-1]]
    sb = float(s[int(np.flatnonzero(loop == tip_b)[0])])
    h = width / 2
    c1, c2, c3, c4 = h, sb - h, sb + h, perimeter - h          # the corners, by arc length from end a
    if not (c1 < c2 and c3 < c4):
        raise ValueError('not a strip: its ends overlap')
    long_side = 0.5 * ((c2 - c1) + (c4 - c3))
    # each side bows outward a little (a parabola, STRIP_BOW x the width at its middle): the outline must be strictly
    # convex, or a triangle with all three corners on one straight side comes out flat (018's blend pieces had 2-3)
    sag = STRIP_BOW * width

    def bow(t):
        return sag * 4 * t * (1 - t)
    uv = np.empty((len(loop), 2))
    for i, x in enumerate(s):
        if x <= c1:                                             # end a, first half: down the left side
            v = h - x
            uv[i] = (-bow(v / width), v)
        elif x <= c2:                                           # one long side, along the bottom
            t = (x - c1) / (c2 - c1)
            uv[i] = (long_side * t, -bow(t))
        elif x <= c3:                                           # end b: up the right side
            v = x - c2
            uv[i] = (long_side + bow(v / width), v)
        elif x <= c4:                                           # the other long side, back along the top
            t = (c4 - x) / (c4 - c3)
            uv[i] = (long_side * t, width + bow(t))
        else:                                                   # end a, second half: down the left side
            v = width - (x - c4)
            uv[i] = (-bow(v / width), v)
    full = _mean_value_embedding(points, local_tris, loop, uv)
    return full, {'kind': 'strip', 'length': long_side, 'width': width}


# ------------------------------------------------------------------ the bicubic fit

def clamped_knots(lo, hi, spans, k=3):
    return np.r_[[lo] * k, np.linspace(lo, hi, spans + 1), [hi] * k]


def periodic_knots(period, spans, k=3):
    """Uniform knots of a periodic cubic over [0, period): its domain is [t_k, t_(spans + k)] = [0, period], and
    the basis function j carries coefficient j mod spans."""
    return (period / spans) * (np.arange(spans + 2 * k + 1) - k)


def basis(t, x, k=3, period=None):
    """(sparse (n, m) basis values at x, m coefficients); periodic: columns folded onto the spans' coefficients."""
    from scipy import sparse
    from scipy.interpolate import BSpline
    if period is None:
        return BSpline.design_matrix(np.clip(x, t[k], t[-k - 1]), t, k).tocsr(), len(t) - k - 1
    m = len(t) - 2 * k - 1
    b = BSpline.design_matrix(np.mod(x, period), t, k).tocoo()
    return sparse.csr_matrix((b.data, (b.row, b.col % m)), shape=(b.shape[0], m)), m


def design_matrix(tu, tv, uv, k=3, period=None):
    """Sparse (n, nu * nv): row r holds the tensor-product basis at uv[r] (coefficient index i * nv + j)."""
    from scipy import sparse
    bu, nu = basis(tu, uv[:, 0], k, period)
    bv, nv = basis(tv, uv[:, 1], k)
    n, w = len(uv), k + 1
    if n and np.all(np.diff(bu.indptr) == w) and np.all(np.diff(bv.indptr) == w):
        # (performance) every row of both bases holds k + 1 entries, as a B-spline basis does: all rows at once, the
        # same entries in the same order as row by row below, so the same matrix
        cu, au = bu.indices.reshape(n, w), bu.data.reshape(n, w)
        cv, av = bv.indices.reshape(n, w), bv.data.reshape(n, w)
        cols = (cu[:, :, None] * nv + cv[:, None, :]).reshape(-1)
        vals = (au[:, :, None] * av[:, None, :]).reshape(-1)
        return sparse.csr_matrix((vals, (np.repeat(np.arange(n), w * w), cols)), shape=(n, nu * nv))
    rows, cols, vals = [], [], []
    for r in range(len(uv)):
        cu, au = bu.indices[bu.indptr[r]:bu.indptr[r + 1]], bu.data[bu.indptr[r]:bu.indptr[r + 1]]
        cv, av = bv.indices[bv.indptr[r]:bv.indptr[r + 1]], bv.data[bv.indptr[r]:bv.indptr[r + 1]]
        cols.append((cu[:, None] * nv + cv[None, :]).ravel())
        vals.append((au[:, None] * av[None, :]).ravel())
        rows.append(np.full(cols[-1].size, r))
    return sparse.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                             shape=(len(uv), nu * nv))


_PENALTIES = {}     # (performance) penalty()'s matrices by their exact arguments (values and types): only read
PENALTIES_KEPT = 4  # the newest this many only. A fit reuses one matrix across the smoothings it tries at one set of
                    # spans; a new set of spans, another parametrisation or another region (other parameter ranges)
                    # needs another. More would only hold memory, a few MB each, for as long as the process runs.


def penalty_of(nu, nv, hu, hv, periodic_u=False):
    """(performance) penalty(nu, nv, hu, hv, periodic_u), built once per argument values and types (a fit tries many
    smoothings and spans on one region; the matrix is only read, by lam * pen)"""
    key = tuple((type(x).__name__, x) for x in (nu, nv, hu, hv, periodic_u))
    if key not in _PENALTIES:
        _PENALTIES[key] = penalty(nu, nv, hu, hv, periodic_u)
        while len(_PENALTIES) > PENALTIES_KEPT:
            del _PENALTIES[next(iter(_PENALTIES))]     # the oldest (dicts keep insertion order)
    return _PENALTIES[key]


def penalty(nu, nv, hu, hv, periodic_u=False):
    """Thin-plate energy of the coefficient net (second differences scaled by the spans): the P-spline penalty.
    Periodic in u: the differences wrap round."""
    from scipy import sparse

    def diff(n, order, periodic=False):
        if periodic:
            d1 = sparse.csr_matrix((np.r_[-np.ones(n), np.ones(n)],
                                    (np.r_[np.arange(n), np.arange(n)], np.r_[np.arange(n), (np.arange(n) + 1) % n])),
                                   shape=(n, n))
            return d1 if order == 1 else (d1 @ d1).tocsr()
        d = sparse.eye(n, format='csr')
        for _ in range(order):
            d = d[1:] - d[:-1]
        return d
    iu, iv = sparse.eye(nu), sparse.eye(nv)
    duu, dvv = diff(nu, 2, periodic_u), diff(nv, 2)
    du, dv = diff(nu, 1, periodic_u), diff(nv, 1)
    return ((hv / hu ** 3) * sparse.kron(duu.T @ duu, iv) + (hu / hv ** 3) * sparse.kron(iu, dvv.T @ dvv)
            + (2.0 / (hu * hv)) * sparse.kron(du.T @ du, dv.T @ dv)).tocsc()


class Surface:
    """A bicubic tensor-product B-spline S(u, v) in 3D, coefficients c (nu, nv, 3); knots tv clamped, tu clamped or
    (with `period`) periodic: then u is taken modulo the period and S is C2 across its seam."""

    def __init__(self, tu, tv, c, period=None):
        from scipy.interpolate import NdBSpline
        self.tu, self.tv, self.c, self.period = tu, tv, c, period
        ext = c if period is None else c[np.r_[np.arange(len(c)), np.arange(3)]]
        self.spl = NdBSpline((tu, tv), ext, (3, 3))
        self.lo = np.array([tu[3], tv[3]])
        self.hi = np.array([tu[-4], tv[-4]])

    def wrap(self, uv):
        uv = np.array(uv, float, copy=True)
        if self.period is None:
            uv[:, 0] = np.clip(uv[:, 0], self.lo[0], self.hi[0])
        else:
            uv[:, 0] = np.mod(uv[:, 0], self.period)
        uv[:, 1] = np.clip(uv[:, 1], self.lo[1], self.hi[1])
        return uv

    def __call__(self, uv, nu=(0, 0)):
        return self.spl(self.wrap(uv), nu=nu)

    def normals(self, uv):
        return unit(np.cross(self(uv, (1, 0)), self(uv, (0, 1))))

    def project(self, x, uv, iterations=8):
        """Feet of the points x on the surface, by Gauss-Newton from uv: (uv, distances)."""
        uv = self.wrap(uv)
        for _ in range(iterations):
            s, su, sv = self(uv), self(uv, (1, 0)), self(uv, (0, 1))
            r = x - s
            a, b, c = (su * su).sum(1), (su * sv).sum(1), (sv * sv).sum(1)
            f, g = (su * r).sum(1), (sv * r).sum(1)
            det = a * c - b * b
            ok = np.abs(det) > 1e-300
            du = np.where(ok, (c * f - b * g) / np.where(ok, det, 1.0), 0.0)
            dv = np.where(ok, (a * g - b * f) / np.where(ok, det, 1.0), 0.0)
            uv = self.wrap(uv + np.c_[du, dv])
        return uv, np.linalg.norm(x - self(uv), axis=1)

    def to_occ(self):
        """The same surface as an OpenCascade Geom_BSplineSurface (non-rational, degree 3 x 3; periodic in u when
        it is), checked against this one point by point."""
        from OCP.Geom import Geom_BSplineSurface
        from OCP.gp import gp_Pnt
        from OCP.TColgp import TColgp_Array2OfPnt
        from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal

        def array(values, kind):
            a = (TColStd_Array1OfReal if kind == 'real' else TColStd_Array1OfInteger)(1, len(values))
            for i, x in enumerate(values):
                a.SetValue(i + 1, float(x) if kind == 'real' else int(x))
            return a
        nu, nv = self.c.shape[:2]
        vk, vm = np.unique(self.tv, return_counts=True)
        if self.period is None:
            uk, um = np.unique(self.tu, return_counts=True)
            shifts = [0]
        else:
            uk, um = self.tu[3:3 + nu + 1], np.ones(nu + 1, int)
            shifts = range(nu)
        test = np.c_[np.linspace(self.lo[0], self.hi[0], 7)[1:-1].repeat(3),
                     np.tile(np.linspace(self.lo[1], self.hi[1], 5)[1:-1], 5)]
        want = self(test)
        best = None
        for shift in shifts:
            poles = TColgp_Array2OfPnt(1, nu, 1, nv)
            for i in range(nu):
                for j in range(nv):
                    poles.SetValue(i + 1, j + 1, gp_Pnt(*(float(x) for x in self.c[(i + shift) % nu, j])))
            g = Geom_BSplineSurface(poles, array(uk, 'real'), array(vk, 'real'), array(um, 'int'), array(vm, 'int'),
                                    3, 3, self.period is not None, False)
            err = max(g.Value(float(u), float(v)).Distance(gp_Pnt(*(float(x) for x in w)))
                      for (u, v), w in zip(test, want))
            if best is None or err < best[0]:
                best = (err, g)
            if err < 1e-9:
                break
        if best[0] > 1e-7:
            raise ValueError('the OpenCascade surface differs from the fit by %.2e mm' % best[0])
        return best[1]

    def data(self):
        """JSON-ready: degrees, knots with multiplicities, poles [nu][nv][3] (periodic in u: the period)."""
        vk, vm = np.unique(self.tv, return_counts=True)
        if self.period is None:
            uk, um = np.unique(self.tu, return_counts=True)
        else:
            uk, um = self.tu[3:3 + len(self.c) + 1], np.ones(len(self.c) + 1, int)
        return {'udegree': 3, 'vdegree': 3, 'uknots': np.asarray(uk).tolist(), 'umults': np.asarray(um).tolist(),
                'vknots': vk.tolist(), 'vmults': vm.tolist(), 'poles': self.c.tolist(),
                'uperiodic': self.period is not None, 'period': self.period}


TANGENT_WEIGHT = 10.0    # weight of a tangency row (S_u . n_wall = 0 and S_v . n_wall = 0) against a vertex's 1
# tangency rows on: the face joins its tangent walls tangentially. Off (environment PATCHFIT_TANGENT_ROWS=0, an
# experiment): it meets them at the STL's own border angle, as a facet sheet does
TANGENT_ROWS = __import__('os').environ.get('PATCHFIT_TANGENT_ROWS', '1') != '0'


def fit_points(x, uv, lo, hi, spans, lam, iterations=4, weights=None, period=None, tangent=None, knots=None):
    """(surface, uv, distances): x fitted over lo..hi (u over [0, period) when periodic) with `spans` uniform knot
    spans, smoothing `lam`, weighted points, the points' parameters corrected to their feet after each fit.
    tangent: (point indices, wall normals): at those points the surface's tangents are held at right angles to the
    wall's normal (rows S_u . n = 0, S_v . n = 0, weight TANGENT_WEIGHT): x, y and z are then solved together.
    knots: (tu, tv), clamped and not periodic, in place of the uniform ones (local refinement); the penalty then
    scales by their mean spans."""
    from scipy import sparse
    from scipy.sparse.linalg import factorized, spsolve
    if knots is not None:
        tu, tv = knots
        nu, nv = len(tu) - 4, len(tv) - 4
        hu, hv = (tu[-4] - tu[3]) / (nu - 3), (tv[-4] - tv[3]) / (nv - 3)
    elif period is None:
        tu = clamped_knots(lo[0], hi[0], spans[0])
        nu, hu = len(tu) - 4, (hi[0] - lo[0]) / spans[0]
    else:
        tu = periodic_knots(period, spans[0])
        nu, hu = spans[0], period / spans[0]
    if knots is None:
        tv = clamped_knots(lo[1], hi[1], spans[1])
        nv = len(tv) - 4
        hv = (hi[1] - lo[1]) / spans[1]
    pen = penalty_of(nu, nv, hu, hv, periodic_u=period is not None)
    w = sparse.diags(np.ones(len(x)) if weights is None else weights)
    surf = None
    n = nu * nv
    for _ in range(iterations):
        a = design_matrix(tu, tv, uv, period=period)
        m = (a.T @ w @ a + lam * pen).tocsc()
        rhs = a.T @ (w @ x)
        if tangent is None or len(tangent[0]) == 0:
            solve = factorized(m)
            c = np.column_stack([solve(np.ascontiguousarray(rhs[:, d])) for d in range(3)])
        else:
            idx, normals = tangent
            k = sparse.kron(sparse.eye(3), m, format='csr')
            for step in (np.array([1e-6 * hu, 0.0]), np.array([0.0, 1e-6 * hv])):
                d = (design_matrix(tu, tv, uv[idx] + step, period=period)
                     - design_matrix(tu, tv, uv[idx] - step, period=period)) / (2 * np.linalg.norm(step))
                r = sparse.hstack([sparse.diags(normals[:, j]) @ d for j in range(3)]).tocsr()
                k = k + TANGENT_WEIGHT * (r.T @ r)
            c = spsolve(k.tocsc(), np.ascontiguousarray(rhs.T).ravel()).reshape(3, n).T
        surf = Surface(tu, tv, c.reshape(nu, nv, 3), period)
        uv, dist = surf.project(x, uv)
    return surf, uv, dist


# ------------------------------------------------------------------ checks against the STL

def closest_on_triangles(p, a, b, c):
    """Closest points to p on the triangles (a, b, c), row by row (Ericson, Real-Time Collision Detection 5.1.5)."""
    def dot(x, y):
        return (x * y).sum(axis=1)
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = dot(ab, ap), dot(ac, ap)
    bp, cp = p - b, p - c
    d3, d4, d5, d6 = dot(ab, bp), dot(ac, bp), dot(ab, cp), dot(ac, cp)
    vc, vb, va = d1 * d4 - d3 * d2, d5 * d2 - d1 * d6, d3 * d6 - d5 * d4
    out = np.empty_like(p)
    done = np.zeros(len(p), bool)
    with np.errstate(divide='ignore', invalid='ignore'):
        for m, q in (((d1 <= 0) & (d2 <= 0), a),
                     ((d3 >= 0) & (d4 <= d3), b),
                     ((vc <= 0) & (d1 >= 0) & (d3 <= 0), a + (d1 / (d1 - d3))[:, None] * ab),
                     ((d6 >= 0) & (d5 <= d6), c),
                     ((vb <= 0) & (d2 >= 0) & (d6 <= 0), a + (d2 / (d2 - d6))[:, None] * ac),
                     ((va <= 0) & (d4 - d3 >= 0) & (d5 - d6 >= 0),
                      b + ((d4 - d3) / ((d4 - d3) + (d5 - d6)))[:, None] * (c - b))):
            m = m & ~done
            out[m] = q[m]
            done |= m
        denom = 1.0 / (va + vb + vc)
        rest = ~done
        out[rest] = (a + (vb * denom)[:, None] * ab + (vc * denom)[:, None] * ac)[rest]
    return out


def distance_to_triangles(points, vertices, triangles, ids, candidates=12):
    """Unsigned distance of each point to the nearest of the given triangles."""
    from scipy.spatial import cKDTree
    tri = vertices[triangles[ids]]
    tree = cKDTree(tri.mean(axis=1))
    k = min(candidates, len(ids))
    _, near = tree.query(points, k=k)
    near = np.atleast_2d(near).reshape(len(points), k)
    best = np.full(len(points), np.inf)
    for j in range(k):
        t = tri[near[:, j]]
        q = closest_on_triangles(points, t[:, 0], t[:, 1], t[:, 2])
        best = np.minimum(best, np.linalg.norm(points - q, axis=1))
    return best


# ------------------------------------------------------------------ design surfaces (the route's dicts)

def surface_distance(s, p):
    """Unsigned distance of points p (n, 3) to a design surface (the route's geom.distance)."""
    p = np.atleast_2d(p)
    k = s['kind']
    if k == 'plane':
        return np.abs(p @ np.asarray(s['normal']) - s['offset'])
    if k == 'cylinder':
        q = p - np.asarray(s['point'])
        a = np.asarray(s['axis'])
        return np.abs(np.linalg.norm(q - np.outer(q @ a, a), axis=1) - s['radius'])
    if k == 'cone':
        q = p - np.asarray(s['apex'])
        a = np.asarray(s['axis'])
        h = q @ a
        r = np.linalg.norm(q - np.outer(h, a), axis=1)
        return np.abs(r * math.cos(s['half_angle']) - h * math.sin(s['half_angle']))
    if k == 'sphere':
        return np.abs(np.linalg.norm(p - np.asarray(s['centre']), axis=1) - s['radius'])
    if k == 'torus':
        q = p - np.asarray(s['point'])
        a = np.asarray(s['axis'])
        h = q @ a
        r = np.linalg.norm(q - np.outer(h, a), axis=1)
        return np.abs(np.hypot(r - s['major'], h) - s['minor'])
    raise ValueError(k)


def surface_normal(s, p):
    """Unit normals (unsigned) of a design surface at points p near it."""
    p = np.atleast_2d(p)
    k = s['kind']
    if k == 'plane':
        return np.tile(unit(np.asarray(s['normal'], float)), (len(p), 1))
    if k == 'sphere':
        return unit(p - np.asarray(s['centre']))
    if k in ('cylinder', 'cone', 'torus'):
        origin = np.asarray(s['apex'] if k == 'cone' else s['point'], float)
        a = unit(np.asarray(s['axis'], float))
        q = p - origin
        h = q @ a
        radial = unit(q - np.outer(h, a))
        if k == 'cylinder':
            return radial
        if k == 'cone':
            al = s['half_angle']
            return unit(radial * math.cos(al) - np.outer(np.ones(len(p)), a) * math.sin(al) * np.sign(h)[:, None])
        centre = origin + radial * s['major'] + np.outer(h * 0, a)
        return unit(p - centre)
    raise ValueError(k)


def walls_of(vertices, triangles, ids, design, tol=TOL, tangent_deg=15.0):
    """(walls, tangent walls): design surfaces the piece's outline lies on (both ends of at least two outline edges
    within `tol`, as the route's facet_sheets counts them), and those the STL meets tangentially there (the border
    triangles within `tangent_deg` of the wall's normal, at the median)."""
    if not design:
        return [], []
    edges = edge_map(triangles, ids)
    outline = [(e, ts[0]) for e, ts in edges.items() if len(ts) == 1]
    if not outline:
        return [], []
    ends = np.array([e for e, _ in outline], int)
    owner = np.array([t for _, t in outline], int)
    tn = triangle_normals(vertices, triangles[owner])
    walls, tangent = [], []
    for k, d in enumerate(design):
        s = d['surface'] if 'surface' in d else d
        on = surface_distance(s, vertices[ends.ravel()]).reshape(-1, 2) <= tol
        both = on.all(axis=1)
        if both.sum() < 2:
            continue
        walls.append(k)
        mid = vertices[ends[both]].mean(axis=1)
        cosines = np.abs((surface_normal(s, mid) * tn[both]).sum(axis=1))
        if np.median(cosines) >= math.cos(math.radians(tangent_deg)):
            tangent.append(k)
    return walls, tangent


# ------------------------------------------------------------------ one piece

NORMAL_DEV = 25.0        # deg: the surface's normal against the STL's vertex normals (facets lean by half their angle)
GRID_TURN = 45.0         # deg: the most the face's normal may turn between neighbouring points of a 61 x 61 grid
SAMPLE_WEIGHT = 0.1      # weight of points on the STL's triangles (between vertices) against a vertex's 1: no bulges
SAMPLE_SPACING = 0.3     # mm: those points on a barycentric grid this fine over each triangle


BORDER_STEP = 0.3                  # mm: points on a tangent wall along each border edge, this far apart: the
                                   # surface passes through them tangent to the wall, and the face's edge follows
BORDER_WEIGHT = 1.0                # their weight, as a vertex's


def surface_project(s, p):
    """Closest points on a design surface (the route's dicts) to points p (n, 3)."""
    p = np.atleast_2d(np.asarray(p, float))
    k = s['kind']
    if k == 'plane':
        n = np.asarray(s['normal'], float)
        return p - np.outer(p @ n - s['offset'], n) / (n @ n)
    if k == 'sphere':
        c = np.asarray(s['centre'], float)
        return c + unit(p - c) * s['radius']
    origin = np.asarray(s['apex'] if k == 'cone' else s['point'], float)
    a = unit(np.asarray(s['axis'], float))
    q = p - origin
    h = q @ a
    radial = unit(q - np.outer(h, a))
    if k == 'cylinder':
        return origin + np.outer(h, a) + radial * s['radius']
    if k == 'cone':
        al = s['half_angle']
        r = np.linalg.norm(q - np.outer(h, a), axis=1)
        t_ = r * math.sin(al) + h * math.cos(al)
        return origin + np.outer(t_ * math.cos(al), a) + radial * (t_ * math.sin(al))[:, None]
    if k == 'torus':
        centre = origin + radial * s['major']
        return centre + unit(p - centre) * s['minor']
    raise ValueError(k)


def border_plan(vertices, triangles, ids, vid, local_tris, design, tangent, tol=TOL):
    """The piece's outline against its tangent walls: (loops of local vertex ids, {local vertex: tangent wall},
    [(a, b, c, wall)]: outline edges with both ends on one tangent wall, c the third corner of their triangle)."""
    loops = outline_loops(local_tris)
    surf_of = {k: (design[k]['surface'] if 'surface' in design[k] else design[k]) for k in tangent}
    on = {}
    for loop in loops:
        for v in loop:
            best = None
            for k, s in surf_of.items():
                d = surface_distance(s, vertices[vid[[v]]])[0]
                if d <= tol and (best is None or d < best[1]):
                    best = (k, d)
            if best is not None:
                on[v] = best[0]
    third = {}
    for a, b, c in local_tris:
        for u, w, z in ((a, b, c), (b, c, a), (c, a, b)):
            third[(u, w)] = z
    edges = []
    for loop in loops:
        for i, a in enumerate(loop):
            b = loop[(i + 1) % len(loop)]
            if a in on and b in on and on[a] == on[b]:
                edges.append((a, b, third.get((a, b), third.get((b, a))), on[a]))
    return loops, on, edges


def border_points(vertices, vid, uv0, design, edges, period=None):
    """Points on each tangent wall along the border between consecutive outline vertices on it, BORDER_STEP apart
    (the STL's border edges can be millimetres long): (points, starting parameters, walls, {(a, b): indices})."""
    xs, uvs, walls, inserted = [], [], [], {}
    for a, b, c, k in edges:
        s = design[k]['surface'] if 'surface' in design[k] else design[k]
        xa, xb = vertices[vid[a]], vertices[vid[b]]
        m = int(math.ceil(np.linalg.norm(xb - xa) / BORDER_STEP)) - 1
        got = []
        for j in range(1, m + 1):
            f = j / (m + 1)
            got.append(len(xs))
            xs.append(surface_project(s, xa + f * (xb - xa))[0])
            d = uv0[b] - uv0[a]
            if period:
                d[0] -= period * np.round(d[0] / period)
            q = uv0[a] + f * d
            if period:
                q[0] = np.mod(q[0], period)
            uvs.append(q)
            walls.append(k)
        if got:
            inserted[(a, b)] = got
    return np.array(xs).reshape(-1, 3), np.array(uvs).reshape(-1, 2), walls, inserted


def outline_sequence(loop, uv_v, on, uv_b, walls_b, inserted):
    """The outline as a polygon in the parameters, in loop order: each loop vertex, then the border points inserted
    after it. (points, kinds)."""
    pts, kinds = [], []
    for i, a in enumerate(loop):
        b = loop[(i + 1) % len(loop)]
        pts.append(uv_v[a])
        kinds.append(on.get(a))
        for j in inserted.get((a, b), []):
            pts.append(uv_b[j])
            kinds.append(walls_b[j])
    return np.array(pts), kinds


def trim_outline(pts, kinds, margin, scale=1.0):
    """The face's outline in the parameters: the outline polygon (points with their tangent walls, in loop order),
    turned counter-clockwise, each point moved out by `margin` (x the parameters' scale) except where it lies on a
    tangent wall: there the face ends on the border. Returns (polygon, kinds)."""
    pts, kinds = np.asarray(pts, float), list(kinds)
    if 0.5 * np.sum(pts[:, 0] * np.roll(pts[:, 1], -1) - np.roll(pts[:, 0], -1) * pts[:, 1]) < 0:
        pts, kinds = pts[::-1], kinds[::-1]
    n = len(pts)
    out = []
    for i in range(n):
        a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
        n1 = np.array([(b - a)[1], -(b - a)[0]])
        n2 = np.array([(c - b)[1], -(c - b)[0]])
        n1 /= max(np.linalg.norm(n1), 1e-12)
        n2 /= max(np.linalg.norm(n2), 1e-12)
        if kinds[i] is not None:
            out.append(b)
        else:
            mid = n1 + n2
            mid /= max(np.linalg.norm(mid), 1e-12)
            out.append(b + margin * scale * mid / max(mid @ n1, 0.4))
    return np.array(out), kinds


def inside_polygon(poly, pts):
    """Points inside a closed polygon (even-odd rule)."""
    x, y = pts[:, 0][:, None], pts[:, 1][:, None]
    x1, y1 = poly[:, 0][None, :], poly[:, 1][None, :]
    x2, y2 = np.roll(poly[:, 0], -1)[None, :], np.roll(poly[:, 1], -1)[None, :]
    with np.errstate(divide='ignore', invalid='ignore'):
        cross = ((y1 > y) != (y2 > y)) & (x < (x2 - x1) * (y - y1) / (y2 - y1) + x1)
    return (cross.sum(axis=1) % 2) == 1


def ring_parametrisation(points, loops):
    """uv = (R theta, height) for a band whose outline is two loops: theta all the way round the line through the
    loops' centres (periodic, period 2 pi R), R the radius of the circle best through the points seen along it."""
    c0, c1 = points[loops[0]].mean(axis=0), points[loops[1]].mean(axis=0)
    a = unit(c1 - c0)
    b1 = unit(np.cross(a, [1.0, 0.0, 0.0] if abs(a[0]) < 0.9 else [0.0, 1.0, 0.0]))
    b2 = np.cross(a, b1)
    x, y = (points - c0) @ b1, (points - c0) @ b2
    d, e, f = np.linalg.lstsq(np.c_[x, y, np.ones_like(x)], -(x * x + y * y), rcond=None)[0]
    cx, cy = -d / 2, -e / 2
    r = math.sqrt(max(cx * cx + cy * cy - f, 1e-12))
    th = np.mod(np.arctan2(y - cy, x - cx), 2 * math.pi)
    period = 2 * math.pi * r
    return np.c_[r * th, (points - c0) @ a], {'kind': 'ring', 'period': period, 'radius': r, 'axis': a.tolist(),
                                               'origin': (c0 + cx * b1 + cy * b2).tolist()}


def unwrapped(tri_uv, period):
    """Triangle parameters (t, 3, 2) with u brought within half a period of each triangle's first vertex."""
    tri_uv = tri_uv.copy()
    if period:
        d = tri_uv[:, :, 0] - tri_uv[:, :1, 0]
        tri_uv[:, :, 0] = tri_uv[:, :1, 0] + d - period * np.round(d / period)
    return tri_uv


def oriented(uv, local_tris, period=None):
    """(uv, flipped): u reversed if most triangles turned over in the parameters (so S_u x S_v faces the STL's
    outside); flipped counts those still turned over or flat: a one-to-one parametrisation has none."""
    def areas(uv_):
        a = unwrapped(uv_[local_tris], period)
        return (a[:, 1, 0] - a[:, 0, 0]) * (a[:, 2, 1] - a[:, 0, 1]) - (a[:, 2, 0] - a[:, 0, 0]) * (a[:, 1, 1] - a[:, 0, 1])
    area2 = areas(uv)
    if (area2 < 0).sum() > (area2 > 0).sum():
        uv = uv.copy()
        uv[:, 0] = np.mod(-uv[:, 0], period) if period else -uv[:, 0]
        area2 = areas(uv)
    return uv, int((area2 <= 0).sum())


def offset_hull(uv, margin, step_deg=12.0):
    """The convex hull of uv grown by `margin` (rounded corners), as a counter-clockwise polygon."""
    from scipy.spatial import ConvexHull
    hull = uv[ConvexHull(uv).vertices]                    # counter-clockwise in 2D
    out = []
    n = len(hull)
    for i in range(n):
        a, b, c = hull[i - 1], hull[i], hull[(i + 1) % n]
        n1 = np.array([(b - a)[1], -(b - a)[0]])
        n2 = np.array([(c - b)[1], -(c - b)[0]])
        t1, t2 = math.atan2(n1[1], n1[0]), math.atan2(n2[1], n2[0])
        if t2 < t1:
            t2 += 2 * math.pi
        steps = max(1, int(math.ceil(math.degrees(t2 - t1) / step_deg)))
        for t in np.linspace(t1, t2, steps + 1):
            out.append(b + margin * np.array([math.cos(t), math.sin(t)]))
    return np.array(out)


def inside_convex(poly, pts):
    """Points inside a counter-clockwise convex polygon."""
    a = poly
    b = np.roll(poly, -1, axis=0)
    cross = (b[None, :, 0] - a[None, :, 0]) * (pts[:, None, 1] - a[None, :, 1]) - \
        (b[None, :, 1] - a[None, :, 1]) * (pts[:, None, 0] - a[None, :, 0])
    return (cross >= -1e-12).all(axis=1)


def parametrisations(vertices, triangles, ids):
    """Every one-to-one parametrisation of the piece: [(vertex ids, uv, how, local triangles)]. A band (two outline
    loops) gets the periodic one round its axis only: the others would cap its hole."""
    ids = np.asarray(ids, int)
    vid = np.unique(triangles[ids])
    local = {v: i for i, v in enumerate(vid)}
    local_tris = np.vectorize(local.get)(triangles[ids])
    p = vertices[triangles[ids]]
    cross = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    loops = outline_loops(local_tris)
    found, tried = [], []
    if len(loops) == 2:
        makers = [lambda: ring_parametrisation(vertices[vid], loops)]
    elif len(loops) == 1:
        makers = [lambda m=m: m(vertices[vid], cross) for m in (plane_parametrisation, sphere_parametrisation,
                                                                 cylinder_parametrisation)]
        makers.append(lambda: embedding_parametrisation(vertices[vid], local_tris))
    else:
        tried.append({'kind': 'none', 'error': '%d outline loops' % len(loops)})
        makers = []
    for make in makers:
        try:
            uv, how = make()
        except ValueError as exc:
            tried.append({'kind': '?', 'error': str(exc)})
            continue
        uv, flipped = oriented(uv, local_tris, how.get('period'))
        how['flipped'] = flipped
        tried.append(how)
        if flipped == 0:
            found.append((vid, uv, how, local_tris))
    return found, tried


BARY = np.array([[1, 1, 1], [4, 1, 1], [1, 4, 1], [1, 1, 4], [2, 2, 0.5], [0.5, 2, 2], [2, 0.5, 2]], float)
BARY /= BARY.sum(axis=1, keepdims=True)


def tri_samples(uv, local_tris, period, rows=slice(None)):
    """Barycentric samples of every triangle in the parameters ((t * s, 2), u wrapped)."""
    s = np.einsum('sk,tkd->tsd', BARY[rows], unwrapped(uv[local_tris], period)).reshape(-1, 2)
    if period:
        s[:, 0] = np.mod(s[:, 0], period)
    return s


def grid_samples(vertices, triangles, ids, local_tris, spacing=SAMPLE_SPACING):
    """Points on a barycentric grid over each triangle (no corners), at most `spacing` apart along the longest edge:
    (points (n, 3), barycentric weights (n, 3), triangle row (n,))."""
    pts, bary, rows = [], [], []
    corners = vertices[triangles[np.asarray(ids)]]
    longest = np.linalg.norm(corners[:, [1, 2, 0]] - corners, axis=2).max(axis=1)
    for r, (c, length) in enumerate(zip(corners, longest)):
        n = max(2, int(math.ceil(length / spacing)))
        b = np.array([(i, j, n - i - j) for i in range(n + 1) for j in range(n + 1 - i)], float) / n
        b = b[(b < 1 - 1e-12).all(axis=1)]
        pts.append(b @ c)
        bary.append(b)
        rows.append(np.full(len(b), r))
    return np.vstack(pts), np.vstack(bary), np.concatenate(rows)


def sample_params(uv, local_tris, bary, rows, period=None):
    """Parameters of the grid samples: barycentric in each triangle's (unwrapped) vertex parameters."""
    tri = unwrapped(uv[local_tris], period)[rows]
    s = np.einsum('nk,nkd->nd', bary, tri)
    if period:
        s[:, 0] = np.mod(s[:, 0], period)
    return s


def assess(surf, uv, vertices, triangles, ids, vid, local_tris, outline, period=None):
    """Figures of a fit: between vertices (the surface over each triangle against the STL), the normals against
    the STL's vertex normals, triangles turned over in the corrected parameters, and over the face (inside
    `outline`): the smallest area element against the median, the largest turn between grid neighbours."""
    between = distance_to_triangles(surf(tri_samples(uv, local_tris, period)), vertices, triangles, ids)
    p = vertices[triangles[ids]]
    cross = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    vn = np.zeros((len(vid), 3))
    for corner in range(3):
        np.add.at(vn, local_tris[:, corner], cross)
    agree = (surf.normals(uv) * unit(vn)).sum(axis=1)
    _, flipped = oriented(uv, local_tris, period)
    lo, hi = outline.min(axis=0), outline.max(axis=0)
    g = 61
    gu, gv = np.meshgrid(np.linspace(lo[0], hi[0], g), np.linspace(lo[1], hi[1], g))
    grid = np.c_[gu.ravel(), gv.ravel()]
    inside = inside_polygon(outline, grid).reshape(g, g)
    jac = np.linalg.norm(np.cross(surf(grid, (1, 0)), surf(grid, (0, 1))), axis=1).reshape(g, g)
    nrm = surf.normals(grid).reshape(g, g, 3)
    turn_u = np.degrees(np.arccos(np.clip((nrm[1:] * nrm[:-1]).sum(-1), -1, 1)))[inside[1:] & inside[:-1]]
    turn_v = np.degrees(np.arccos(np.clip((nrm[:, 1:] * nrm[:, :-1]).sum(-1), -1, 1)))[inside[:, 1:] & inside[:, :-1]]
    return {'surface_to_stl_max_mm': float(between.max()),
            'normal_deviation_max_deg': float(np.degrees(np.arccos(np.clip(agree.min(), -1, 1)))),
            'flipped': flipped,
            'jacobian_min_over_median': float(jac[inside].min() / np.median(jac[inside])),
            'grid_turn_max_deg': float(max(turn_u.max(initial=0), turn_v.max(initial=0)))}


def fit_with(vertices, triangles, ids, vid, uv0, how, local_tris, tol, surface_tol, margin, log=print, design=None,
             tangent=(), walls=(), local=False, run_on=0.0):
    """The smoothest fit of one parametrisation meeting every check, refining the knots as needed; else the best
    one tried (with 'ok' False). Returns (surface, vertex parameters, figures, outline, kinds): the outline is the
    face's domain in the parameters (for a band, the rectangle round it), kinds the tangent wall of each outline
    point (None past a crease border, where the face runs on by `margin`; at margin 0, by `run_on`). local: when the
    uniform knots reach the cap with vertices still missed, split the spans that hold them (split_spans)."""
    period = how.get('period')
    x_v = vertices[vid]
    n_v = len(x_v)
    # points on the triangles between vertices, light: the surface keeps to the facets instead of bulging
    x_s, bary_s, rows_s = grid_samples(vertices, triangles, ids, local_tris)
    n_s = len(x_s)
    kinds = None
    on = {}
    x_w, uv_w = np.zeros((0, 3)), np.zeros((0, 2))
    walls_b, inserted, loops = [], {}, outline_loops(local_tris)
    # the walls the face ends on: its tangent walls; with no margin, every wall it borders
    ending = list(walls) if margin <= 0 else list(tangent)
    edge_margin = margin if margin > 0 else run_on        # how far the face runs on past a border on no wall
    if ending:
        loops, on, edges = border_plan(vertices, triangles, ids, vid, local_tris, design or [], ending, tol)
        if edges:
            # points on those walls along the border: the surface passes through them (tangent to the wall where it
            # is tangent), and the face's edges follow them
            x_w, uv_w, walls_b, inserted = border_points(vertices, vid, uv0, design, edges, period)
    if period:
        if tangent and margin > 0:
            log('  (a band with tangent walls %s: continued past them; margin 0 ends it on its walls)' % list(tangent))
        pad = margin if margin > 0 else 0.5
        v0, v1 = uv0[:, 1].min() - pad, uv0[:, 1].max() + pad
        outline = np.array([[0.0, v0], [period, v0], [period, v1], [0.0, v1]])
        lo, hi = np.array([0.0, v0 - 0.25]), np.array([period, v1 + 0.25])
    else:
        ends = np.array(outline_of(triangles, ids), int)
        loc = {v: i for i, v in enumerate(vid)}
        a_, b_ = np.vectorize(loc.get)(ends[:, 0]), np.vectorize(loc.get)(ends[:, 1])
        scale = float(np.median(np.linalg.norm(uv0[a_] - uv0[b_], axis=1)
                                / np.maximum(np.linalg.norm(x_v[a_] - x_v[b_], axis=1), 1e-12)))
        loop = list(loops[0])
        outline, kinds = trim_outline(*outline_sequence(loop, uv0, on, uv_w, walls_b, inserted), edge_margin, scale)
        lo, hi = outline.min(axis=0) - 0.25, outline.max(axis=0) + 0.25
    x = np.vstack([x_v, x_s, x_w])
    weights = np.r_[np.ones(n_v), np.full(n_s, SAMPLE_WEIGHT), np.full(len(x_w), BORDER_WEIGHT)]
    held = None                     # border vertices on tangent walls: the surface tangent to the wall there
    on_t = {v: k for v, k in on.items() if k in tangent} if TANGENT_ROWS else {}
    if on_t:
        # not at the border's corners: a vertex on a second wall (tangent or not) cannot be tangent to both
        others = [design[k]['surface'] if 'surface' in design[k] else design[k] for k in range(len(design))]
        single = [v for v in sorted(on_t)
                  if sum(1 for k, s in enumerate(others) if k != on[v] and surface_distance(s, x_v[[v]])[0] <= tol) == 0]
        def wall(k):
            return design[k]['surface'] if 'surface' in design[k] else design[k]
        bt = [j for j, k in enumerate(walls_b) if k in tangent]
        idx = np.r_[np.array(single, int), n_v + n_s + np.array(bt, int)].astype(int)
        normals = np.vstack([surface_normal(wall(on[v]), x_v[[v]]) for v in single]
                            + [surface_normal(wall(walls_b[j]), x_w[[j]]) for j in bt]).reshape(-1, 3)
        held = (idx, normals) if len(idx) else None
    spans = np.maximum(4, np.ceil((hi - lo) / START_SPAN).astype(int))
    best = None

    def run(spans, knots=None):
        """The smoothings tried at one set of knots, smoothest first: (the passing fit or None, the last fit tried,
        whether the vertices were met at some smoothing)."""
        nonlocal best
        label = [int(s) for s in spans]
        last = None
        for lam in LAMBDAS:
            uv_all = np.vstack([uv0, sample_params(uv0, local_tris, bary_s, rows_s, period), uv_w])
            surf, uv_fit, dist_all = fit_points(x, uv_all, lo, hi, spans, lam, weights=weights, period=period,
                                                tangent=held, knots=knots)
            last = (surf, uv_fit, dist_all)
            uv, dist = uv_fit[:n_v], dist_all[:n_v]
            if dist.max() > 0.8 * tol:
                if lam == LAMBDAS[-1]:
                    log('    %s spans %s%s: vertices within %.4f mm at best (smoothing %g)' % (
                        how['kind'], label, ' (local)' if knots is not None else '', dist.max(), lam))
                continue                                    # too smooth for the vertices: less smoothing
            fig = assess(surf, uv, vertices, triangles, ids, vid, local_tris, outline, period)
            # between vertices: every grid point of the triangles against its foot on the surface
            fig['surface_to_stl_param_max_mm'] = fig['surface_to_stl_max_mm']
            fig['surface_to_stl_max_mm'] = float(max(dist_all[n_v:n_v + n_s].max(), 0.0))
            fig['border_points_max_mm'] = float(dist_all[n_v + n_s:].max()) if len(x_w) else None
            fig.update(max_mm=float(dist.max()), rms_mm=float(np.sqrt((dist ** 2).mean())), smoothing=lam,
                       spans=label, poles=list(surf.c.shape[:2]), samples=int(len(x_s)))
            if knots is not None:
                fig['local_knots'] = True
            # (the in-between-parameter figure only reports: across a long thin triangle the parameter map bends, so
            # points interpolated in the parameters can leave the region for the surface's margin)
            fig['ok'] = bool(fig['surface_to_stl_max_mm'] <= 0.8 * surface_tol and fig['flipped'] == 0
                             and fig['normal_deviation_max_deg'] <= NORMAL_DEV
                             and fig['jacobian_min_over_median'] > 1e-2 and fig['grid_turn_max_deg'] <= GRID_TURN)
            log('    %s spans %s smoothing %g: vertices %.4f, between %.4f (at in-between parameters %.4f) mm, normals '
                '%.1f deg, flipped %d, area element %.3f' % (
                    how['kind'], fig['spans'], lam, fig['max_mm'], fig['surface_to_stl_max_mm'],
                    fig['surface_to_stl_param_max_mm'], fig['normal_deviation_max_deg'], fig['flipped'],
                    fig['jacobian_min_over_median']))
            key = (fig['ok'], -fig['surface_to_stl_max_mm'])
            if not period:
                # the face's outline from the corrected parameters: its edges along tangent walls run through the
                # border points as fitted
                out_now, kinds_now = trim_outline(*outline_sequence(
                    loop, uv, on, uv_fit[n_v + n_s:], walls_b, inserted), edge_margin, scale)
            elif margin <= 0:
                # a band ending on its walls: its two loops as fitted, each with the walls of its points
                out_now, kinds_now = 'loops', [outline_sequence(lp, uv, on, uv_fit[n_v + n_s:], walls_b, inserted)
                                               for lp in loops]
            else:
                out_now, kinds_now = outline, kinds
            if best is None or key > (best[2]['ok'], -best[2]['surface_to_stl_max_mm']):
                best = (surf, uv, fig, out_now, kinds_now)
            if fig['ok']:
                return (surf, uv, fig, out_now, kinds_now), last, True
            return None, last, True                         # less smoothing only wiggles more between vertices
        return None, last, False

    while True:
        found, last, met = run(spans)
        if found:
            return found
        nxt = np.ceil(spans * 1.5).astype(int)
        if ((hi - lo) / nxt).min() < MIN_SPAN or (nxt[0] + 3) * (nxt[1] + 3) > MAX_COEFFS:
            break
        spans = nxt
    if local and not period and not met:
        # the uniform knots reached the cap with vertices still missed (018's nose blend: 6.5 um at 162 x 32 spans,
        # worst where its outline wall changes radius): split only the spans that hold them, within the cap
        tu, tv = clamped_knots(lo[0], hi[0], spans[0]), clamped_knots(lo[1], hi[1], spans[1])
        for _ in range(LOCAL_STEPS):
            tu, tv = split_spans(tu, tv, last[1][:n_v], last[2][:n_v], 0.8 * tol)
            if tu is None:
                break
            found, last, met = run([len(tu) - 7, len(tv) - 7], knots=(tu, tv))
            if found:
                return found
            if met:
                break                                       # the vertices are met; another check fails
    if best is None:
        raise ValueError('no fit within %.4f mm of the vertices (%s)' % (tol, how['kind']))
    return best


LOCAL_STEPS = 10         # rounds of local knot insertion at most (after the uniform knots reach the cap)
LOCAL_MIN_SPAN = 0.05    # mm: the finest span local insertion may make, only where vertices are missed (018's nose
                         # blend misses by 5.5 um at 0.19 mm spans where its section changes sharply; halving them
                         # there is under the uniform floor)


def split_spans(tu, tv, uv, dist, limit):
    """Clamped knots (tu, tv) with every span holding a point missed by more than `limit`, and its two neighbours (a
    cubic's coefficient reaches over four spans), split in two, the worst first, while the coefficients stay within
    MAX_COEFFS and no span gets shorter than LOCAL_MIN_SPAN: (tu, tv), or (None, None) when none can be split."""
    bad = np.flatnonzero(dist > limit)
    if not len(bad):
        return None, None
    cands = []
    for d, t in ((0, tu), (1, tv)):
        br = np.unique(t)                                   # the breakpoints, ends included
        at = np.clip(np.searchsorted(br, uv[bad, d], side='right') - 1, 0, len(br) - 2)
        worst = {}
        for i, e in zip(at.tolist(), dist[bad].tolist()):
            for j in (i - 1, i, i + 1):
                if 0 <= j <= len(br) - 2:
                    worst[j] = max(worst.get(j, 0.0), e)
        for i, e in worst.items():
            if br[i + 1] - br[i] >= 2 * LOCAL_MIN_SPAN:
                cands.append((e, d, 0.5 * (br[i] + br[i + 1])))
    cands.sort(key=lambda c: -c[0])
    nu, nv = len(tu) - 4, len(tv) - 4
    add = ([], [])
    for e, d, m in cands:
        if (nu + len(add[0]) + (d == 0)) * (nv + len(add[1]) + (d == 1)) <= MAX_COEFFS:
            add[d].append(m)
    if not add[0] and not add[1]:
        return None, None
    return np.sort(np.r_[tu, add[0]]), np.sort(np.r_[tv, add[1]])


def strip_candidates(vertices, triangles, ids, log=print):
    """[(vertex ids, uv, how, local triangles)] with the strip parametrisation, if the piece is a strip; else []."""
    ids = np.asarray(ids, int)
    vid = np.unique(triangles[ids])
    local = {v: i for i, v in enumerate(vid)}
    local_tris = np.vectorize(local.get)(triangles[ids])
    try:
        uv, how = strip_parametrisation(vertices[vid], local_tris)
    except ValueError as exc:
        log('  strip: %s' % exc)
        return []
    uv, flipped = oriented(uv, local_tris)
    how['flipped'] = flipped
    if flipped:
        log('  strip: %d triangles turned over' % flipped)
        return []
    log('  strip: %.2f x %.2f mm' % (how['length'], how['width']))
    return [(vid, uv, how, local_tris)]


def fit_piece(vertices, triangles, ids, tol=TOL, surface_tol=SURFACE_TOL, margin=MARGIN, log=print, design=None,
              tangent=(), walls=(), run_on=0.0):
    """One smooth piece: (surface, uv, figures, outline, kinds): the best of its one-to-one parametrisations.
    Raises ValueError when none has one."""
    import time
    t0 = time.perf_counter()
    cands, tried = parametrisations(vertices, triangles, ids)
    results = []

    def attempt(vid, uv0, how, local_tris):
        try:
            surf, uv, fig, outline, kinds = fit_with(vertices, triangles, ids, vid, uv0, how, local_tris, tol,
                                                     surface_tol, margin, log, design, tangent, walls,
                                                     local=LOCAL_REFINE and how['kind'] == 'strip', run_on=run_on)
        except ValueError as exc:
            log('  %s: %s' % (how['kind'], exc))
            return
        fig['parametrisation'] = how
        log('  piece of %d triangles, %s: ok %s, spans %s, smoothing %g; vertices max %.4f / rms %.4f mm, '
            'between %.4f mm, normals within %.1f deg, %d flipped, area element min/median %.3f, grid turn %.1f deg'
            % (len(ids), how['kind'], fig['ok'], fig['spans'], fig['smoothing'], fig['max_mm'], fig['rms_mm'],
               fig['surface_to_stl_max_mm'], fig['normal_deviation_max_deg'], fig['flipped'],
               fig['jacobian_min_over_median'], fig['grid_turn_max_deg']))
        results.append((surf, uv, fig, outline, kinds))
    for cand in cands:
        attempt(*cand)
    if not any(r[2]['ok'] for r in results):
        # nothing passes: a long, narrow piece is tried as a strip too (only then, so that every piece that passes
        # without it keeps its fit exactly)
        extra = strip_candidates(vertices, triangles, ids, log)
        for cand in extra:
            attempt(*cand)
        cands = cands + extra
    if not cands:
        raise ValueError('no one-to-one parametrisation: %s' % tried)
    if not results:
        raise ValueError('no parametrisation could be fitted: %s' % [c[2]['kind'] for c in cands])
    # the smoothest passing fit: the least turn between grid neighbours (folds and curls show there first)
    surf, uv, fig, outline, kinds = max(results, key=lambda r: (r[2]['ok'], -r[2]['grid_turn_max_deg'],
                                                                -r[2]['surface_to_stl_max_mm']))
    box = np.vstack([q for q, _ in kinds]) if isinstance(outline, str) else outline
    fig.update(kinked_lines=0, seconds=round(time.perf_counter() - t0, 2),
               domain=[float(uv[:, 0].min()), float(uv[:, 0].max()), float(uv[:, 1].min()), float(uv[:, 1].max())],
               extended=[float(x) for x in (box[:, 0].min(), box[:, 0].max(), box[:, 1].min(), box[:, 1].max())])
    return surf, uv, fig, outline, kinds


def join_angles(surf, uv, vertices, triangles, ids, design, walls, tol=TOL, corners=False):
    """{wall: largest angle (deg) between the surface's normal and the wall's} over the piece's outline vertices
    lying on each given wall and on no other design surface (corners=True: those on another one too)."""
    vid = np.unique(triangles[np.asarray(ids)])
    local = {v: i for i, v in enumerate(vid)}
    border = sorted({v for e in outline_of(triangles, ids) for v in e})
    allsurf = [d['surface'] if 'surface' in d else d for d in design]
    out = {}
    for k in walls:
        s = allsurf[k]
        on = [v for v in border if surface_distance(s, vertices[[v]])[0] <= tol
              and (sum(1 for j, o in enumerate(allsurf) if j != k and surface_distance(o, vertices[[v]])[0] <= tol) > 0)
              == corners]
        if not on:
            continue
        n_s = surf.normals(uv[[local[v] for v in on]])
        n_w = surface_normal(s, vertices[on])
        out[int(k)] = float(np.degrees(np.arccos(np.clip(np.abs((n_s * n_w).sum(axis=1)), 0, 1))).max())
    return out


def _curve2d(points, periodic=False):
    """A 2D B-spline through the points (Geom2dAPI_Interpolate); a straight segment through two."""
    from OCP.GCE2d import GCE2d_MakeSegment
    from OCP.Geom2dAPI import Geom2dAPI_Interpolate
    from OCP.TColgp import TColgp_HArray1OfPnt2d
    from OCP.gp import gp_Pnt2d
    if len(points) == 2 and not periodic:
        return GCE2d_MakeSegment(gp_Pnt2d(*map(float, points[0])), gp_Pnt2d(*map(float, points[1]))).Value()
    arr = TColgp_HArray1OfPnt2d(1, len(points))
    for i, (u, v) in enumerate(points):
        arr.SetValue(i + 1, gp_Pnt2d(float(u), float(v)))
    interp = Geom2dAPI_Interpolate(arr, periodic, 1e-9)
    interp.Perform()
    return interp.Curve()


def _resample(points, closed, step=0.5):
    """Points along a polyline about `step` apart (the given ones kept as the ends)."""
    pts = np.vstack([points, points[:1]]) if closed else np.asarray(points)
    seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    s = np.r_[0, np.cumsum(seg)]
    n = max(2 if not closed else 24, int(math.ceil(s[-1] / step)) + (0 if closed else 1))
    at = np.linspace(0, s[-1], n, endpoint=not closed)
    return np.c_[np.interp(at, s, pts[:, 0]), np.interp(at, s, pts[:, 1])]


def loosen_wall_edges(face, design, walls, near=0.05):
    """Each edge of the face lying along one of the walls (median distance under `near`) gets a tolerance of twice
    its largest gap to that wall. {wall: largest gap}. A seam is never one: it has the face on both sides (on a
    narrow band it can pass for an edge along a wall: 017's 314-triangle band got 0.09 mm that way)."""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopoDS import TopoDS
    b = BRep_Builder()
    gaps = {}
    exp = TopExp_Explorer(face, TopAbs_EDGE)
    done = []
    while exp.More():
        e = TopoDS.Edge_s(exp.Current())
        exp.Next()
        if any(e.IsSame(x) for x in done) or BRep_Tool.Degenerated_s(e) or BRep_Tool.IsClosed_s(e, face):
            continue
        done.append(e)
        c = BRepAdaptor_Curve(e)
        ts = np.linspace(c.FirstParameter(), c.LastParameter(), 21)
        pts = np.array([[c.Value(float(x)).X(), c.Value(float(x)).Y(), c.Value(float(x)).Z()] for x in ts])
        best = None
        for k in walls:
            s = design[k]['surface'] if 'surface' in design[k] else design[k]
            d = surface_distance(s, pts)
            if np.median(d) < near and (best is None or np.median(d) < np.median(best[1])):
                best = (k, d)
        if best is None:
            continue
        gap = float(best[1].max())
        gaps[int(best[0])] = max(gaps.get(int(best[0]), 0.0), gap)
        if 2 * gap > BRep_Tool.Tolerance_s(e):
            b.UpdateEdge(e, 2 * gap)
            for v in (TopExp.FirstVertex_s(e), TopExp.LastVertex_s(e)):
                if BRep_Tool.Tolerance_s(v) < 2 * gap:
                    b.UpdateVertex(v, 2 * gap)
    return gaps


def _loop_edges(g, pts, kinds, period, raw=False):
    """Edges along one closed loop of a band (points in the parameters, u wrapped): u unwrapped along the loop, which
    closes after one turn round the period; one edge per run of points on one wall, one per run between walls."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    pts = np.asarray(pts, float)
    n = len(pts)
    un = pts.copy()
    for i in range(1, n):
        d = un[i, 0] - un[i - 1, 0]
        un[i, 0] = un[i - 1, 0] + d - period * np.round(d / period)
    d = pts[0, 0] - un[-1, 0]
    turn = (un[-1, 0] + d - period * np.round(d / period)) - un[0, 0]       # +- one period

    def point(j):
        q = un[j % n].copy()
        q[0] += turn * (j // n)
        return q
    seg_kind = [kinds[i] if kinds[i] is not None and kinds[i] == kinds[(i + 1) % n] else None for i in range(n)]
    starts = [i for i in range(n) if seg_kind[i] != seg_kind[i - 1]]
    s0 = starts[0] if starts else 0
    runs, cur = [], [s0]
    for i in range(s0 + 1, s0 + n):
        if seg_kind[i % n] != seg_kind[cur[0] % n]:
            runs.append(cur)
            cur = []
        cur.append(i)
    runs.append(cur)
    edges = []
    for run in runs:
        q = np.array([point(j) for j in run + [run[-1] + 1]])
        if seg_kind[run[0] % n] is None and not raw:
            q = _resample(q, False)
        edges.append((BRepBuilderAPI_MakeEdge(_curve2d(q), g).Edge(), seg_kind[run[0] % n]))
    return edges


def band_face(surf, loops, design=None, raw=False):
    """A periodic surface as the face between its two loops [(points in the parameters, walls)], each closing after
    one turn: the face is made with both wires, ShapeFix_Face orients them and adds the seam; edges along walls are
    loosened to twice their gap. (face, valid, gaps)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepLib import BRepLib
    from OCP.ShapeFix import ShapeFix_Face
    g = surf.to_occ()
    wires, walls = [], set()
    for pts, kinds in loops:
        mw = BRepBuilderAPI_MakeWire()
        for e, k in _loop_edges(g, pts, kinds, surf.period, raw):
            mw.Add(e)
            if k is not None:
                walls.add(k)
        wires.append(mw.Wire())
    mf = BRepBuilderAPI_MakeFace(g, wires[0], True)
    for w in wires[1:]:
        mf.Add(w)
    face = mf.Face()
    BRepLib.BuildCurves3d_s(face)
    fix = ShapeFix_Face(face)
    fix.Perform()
    face = fix.Face()
    same_parameter(face)
    gaps = loosen_wall_edges(face, design, sorted(walls)) if design is not None else {}
    return face, bool(BRepCheck_Analyzer(face).IsValid()), gaps


def same_parameter(face):
    """Edges whose same-parameter or same-range flag is off put right by ShapeFix_Edge.FixSameParameter; the others
    are left as they are. (The seam ShapeFix_Face adds to a band can come out with its range off: 017's 314-triangle
    band, invalid until this.)"""
    from OCP.BRep import BRep_Tool
    from OCP.ShapeFix import ShapeFix_Edge
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    fixer = ShapeFix_Edge()
    exp = TopExp_Explorer(face, TopAbs_EDGE)
    while exp.More():
        e = TopoDS.Edge_s(exp.Current())
        exp.Next()
        if not (BRep_Tool.SameParameter_s(e) and BRep_Tool.SameRange_s(e)):
            fixer.FixSameParameter(e)


def face_of(surf, outline=None, kinds=None, design=None, raw=False):
    """The surface as a face. A periodic surface: the band over the outline's v range. Else inside `outline` (a
    closed counter-clockwise polygon in its parameters): one smooth edge, or, where `kinds` names tangent walls, one
    edge per run of border on one tangent wall and per run past creases, each tangent edge's tolerance loosened to
    twice its gap to its wall (as the route's facet sheets close against their walls). Runs past creases follow the
    outline resampled every 0.5 mm, or with `raw` through every outline point. (face, valid, gaps)."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepLib import BRepLib
    from OCP.TopExp import TopExp
    if isinstance(outline, str) and outline == 'loops':
        return band_face(surf, kinds, design, raw)
    g = surf.to_occ()
    if outline is None or surf.period:
        u0, u1, v0, v1 = g.Bounds()
        if outline is not None:
            v0, v1 = float(outline[:, 1].min()), float(outline[:, 1].max())
        face = BRepBuilderAPI_MakeFace(g, u0, u1, v0, v1, 1e-7).Face()
        return face, bool(BRepCheck_Analyzer(face).IsValid()), {}
    n = len(outline)
    seg_kind = [kinds[i] if kinds is not None and kinds[i] is not None and kinds[i] == kinds[(i + 1) % n] else None
                for i in range(n)]
    if len(set(seg_kind)) == 1:
        # one kind all round: past creases only (one smooth edge), or along one wall (one edge through the border
        # points as fitted)
        closed = _resample(outline, True) if seg_kind[0] is None and not raw else np.asarray(outline, float)
        edges = [(BRepBuilderAPI_MakeEdge(_curve2d(closed, True), g).Edge(), seg_kind[0])]
    else:
        start = next(i for i in range(n) if seg_kind[i] != seg_kind[i - 1])
        order = [(start + i) % n for i in range(n)]
        runs, cur = [], [order[0]]
        for i in order[1:]:
            if seg_kind[i] != seg_kind[cur[0]]:
                runs.append(cur)
                cur = []
            cur.append(i)
        runs.append(cur)
        edges = []
        for run in runs:
            pts = outline[run + [(run[-1] + 1) % n]]
            pts = pts if seg_kind[run[0]] is not None or raw else _resample(pts, False)
            edges.append((BRepBuilderAPI_MakeEdge(_curve2d(pts), g).Edge(), seg_kind[run[0]]))
    mw = BRepBuilderAPI_MakeWire()
    for e, _ in edges:
        mw.Add(e)
    face = BRepBuilderAPI_MakeFace(g, mw.Wire(), True).Face()
    BRepLib.BuildCurves3d_s(face)
    gaps = {}
    if design is not None:
        b = BRep_Builder()
        for e, k in edges:
            if k is None:
                continue
            s = design[k]['surface'] if 'surface' in design[k] else design[k]
            c = BRepAdaptor_Curve(e)
            ts = np.linspace(c.FirstParameter(), c.LastParameter(), 25)
            pts = np.array([[c.Value(float(x)).X(), c.Value(float(x)).Y(), c.Value(float(x)).Z()] for x in ts])
            gap = float(surface_distance(s, pts).max())
            gaps.setdefault(int(k), []).append(gap)
            if 2 * gap > 1e-7:
                b.UpdateEdge(e, 2 * gap)
                for v in (TopExp.FirstVertex_s(e), TopExp.LastVertex_s(e)):
                    b.UpdateVertex(v, 2 * gap)
    return face, bool(BRepCheck_Analyzer(face).IsValid()), {k: max(v) for k, v in gaps.items()}


def occ_distances(face, points, uv=None, period=None):
    """An independent check of the fit, through the face as OpenCascade holds it. With the points' parameters: the
    face's own surface evaluated there (u moved into the face's range for a periodic surface), the point classified
    against the face, and its distance to the given point. (OpenCascade's own projection and extrema can pick a far
    foot on a periodic surface that ShapeFix trimmed to one turn.) A point whose parameters fall outside the face (a
    border vertex the face's edge passes just outside) counts at its distance to the face as a shape, edges included.
    Without parameters: OpenCascade's projection onto the face's surface."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepTools import BRepTools
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON
    from OCP.gp import gp_Pnt, gp_Pnt2d
    s = BRep_Tool.Surface_s(face)
    out = []
    if uv is None:
        for p in points:
            pr = GeomAPI_ProjectPointOnSurf(gp_Pnt(*(float(x) for x in p)), s)
            out.append(pr.LowerDistance() if pr.NbPoints() else np.inf)
        return np.array(out)
    u0, u1, _, _ = BRepTools.UVBounds_s(face)
    to_face = None
    for p, (u, v) in zip(points, uv):
        if period:
            u = u0 + np.mod(u - u0, period)
        st = BRepClass_FaceClassifier(face, gp_Pnt2d(float(u), float(v)), 1e-7).State()
        if st not in (TopAbs_IN, TopAbs_ON):
            if to_face is None:
                to_face = BRepExtrema_DistShapeShape()
                to_face.LoadS1(face)
            to_face.LoadS2(BRepBuilderAPI_MakeVertex(gp_Pnt(*(float(x) for x in p))).Vertex())
            to_face.Perform()
            out.append(float(to_face.Value()) if to_face.IsDone() else np.inf)
            continue
        q = s.Value(float(u), float(v))
        out.append(float(np.linalg.norm(np.array([q.X(), q.Y(), q.Z()]) - p)))
    return np.array(out)


PINHOLE_TRIANGLES = 50   # an island of other triangles at most this many, inside a short loop of a piece's outline,
PINHOLE_SHARE = 0.25     # one at most this share of the outline's longest loop, is a pinhole: the piece covers it


def fill_pinholes(vertices, triangles, ids, avoid=()):
    """(ids, filled): the piece with its pinholes filled, and the triangles that took. A pinhole is a short loop of the
    outline round a small island of triangles that are not the piece's: a design surface claiming a few triangles
    inside a blend patch (017's 699-triangle corner blend has one of 8 vertices). With it the piece reads as a band
    and gets only the ring parametrisation; filled, it is fitted, and its face made, as the disc it is. An island
    holding any triangle of `avoid` (the region's other pieces), or growing past PINHOLE_TRIANGLES (no hole: the
    rest of the part), is left."""
    ids = np.asarray(ids, int)
    vid = np.unique(triangles[ids])
    local = {v: i for i, v in enumerate(vid)}
    loops = outline_loops(np.vectorize(local.get)(triangles[ids]))
    if len(loops) < 2:
        return ids, []
    lengths = [float(np.linalg.norm(np.diff(vertices[vid[np.r_[lp, lp[:1]]]], axis=0), axis=1).sum())
               for lp in loops]
    piece, avoid = set(ids.tolist()), set(int(t) for t in avoid)
    filled = []
    for lp, length in zip(loops, lengths):
        if length > PINHOLE_SHARE * max(lengths):
            continue
        reached, island = set(int(v) for v in vid[lp]), set()
        frontier = set(reached)
        while frontier and len(island) <= PINHOLE_TRIANGLES:
            touch = np.flatnonzero(np.isin(triangles, list(frontier)).any(axis=1))
            new = [int(t) for t in touch if int(t) not in piece and int(t) not in island]
            island.update(new)
            frontier = set(triangles[new].ravel().tolist()) - reached if new else set()
            reached |= frontier
        if island and len(island) <= PINHOLE_TRIANGLES and not island & avoid:
            filled.extend(sorted(island))
            piece |= island
    return (np.array(sorted(piece), int), sorted(filled)) if filled else (ids, [])


def fit_region(vertices, triangles, region, design=None, tol=TOL, surface_tol=SURFACE_TOL, margin=MARGIN, log=print,
               run_on=0.0):
    """The region as smooth pieces (see the module's doc). {'ok', 'why', 'pieces': [{'shape', 'triangles', 'walls',
    'tangent_walls', 'bspline', 'fit'}, (and 'filled' when a pinhole was filled)], 'folds'}. run_on (mm, at margin 0
    only, off by default): the face runs on this far past every outline stretch on no wall, so that a neighbouring
    region's piece (the other side of a crease the route cut at) and this one cross, for the carve to trim, instead of
    meeting edge to edge. Not for bands."""
    vertices = np.asarray(vertices, float)
    triangles = np.asarray(triangles, dtype=np.int64)
    pieces, folds = pieces_of(vertices, triangles, region)
    out = {'ok': True, 'why': None, 'pieces': [], 'folds': len(folds)}
    for ids in pieces:
        ids, filled = fill_pinholes(vertices, triangles, ids,
                                    avoid=set(int(t) for t in region) - set(int(t) for t in ids))
        if filled:
            log('  pinhole filled: %d triangles inside a short loop of the outline join the piece' % len(filled))
        walls, tangent = walls_of(vertices, triangles, ids, design or [], tol)
        try:
            surf, uv, fit, outline, kinds = fit_piece(vertices, triangles, ids, tol, surface_tol, margin, log,
                                                      design or [], tangent, walls, run_on=run_on)
        except ValueError as exc:
            out.update(ok=False, why=str(exc))
            return out
        face, valid, gaps = face_of(surf, outline, kinds, design or [])
        vid = np.unique(triangles[ids])
        occ = float(occ_distances(face, vertices[vid], uv, surf.period).max())
        if not (valid and occ <= tol):
            # past creases the face's edges follow the outline resampled every 0.5 mm, too coarse for a narrow piece
            # (018's 0.47 mm chamfer bands left vertices 12-20 um outside): once more, through every outline point
            try:
                face2, valid2, gaps2 = face_of(surf, outline, kinds, design or [], raw=True)
                occ2 = float(occ_distances(face2, vertices[vid], uv, surf.period).max())
            except Exception as exc:                        # noqa: BLE001 (OCC's own failures)
                log('  face through every outline point: %s' % exc)
            else:
                if (valid2, -occ2) > (valid, -occ):
                    log('  face through every outline point: valid %s, vertices within %.4f mm (was %s, %.4f)' % (
                        valid2, occ2, valid, occ))
                    face, valid, gaps, occ = face2, valid2, gaps2, occ2
        fit['occ_max_mm'] = occ
        fit['face_valid'] = valid
        fit['tangent_edge_gap_mm'] = gaps
        fit['tangent_join_max_deg'] = join_angles(surf, uv, vertices, triangles, ids, design or [], tangent, tol)
        fit['tangent_join_corners_max_deg'] = join_angles(surf, uv, vertices, triangles, ids, design or [], tangent,
                                                          tol, corners=True)
        piece = {'shape': face, 'triangles': sorted(int(t) for t in ids), 'walls': walls, 'tangent_walls': tangent,
                 'bspline': dict(surf.data(), domain=fit['domain'], extended=fit['extended']), 'fit': fit}
        if filled:
            piece['filled'] = filled                # triangles not in the region that the piece covers (its pinholes)
        out['pieces'].append(piece)
        if not (fit['ok'] and valid and fit['occ_max_mm'] <= tol):
            out.update(ok=False, why='piece of %d triangles: %s' % (len(ids), {
                k: fit[k] for k in ('max_mm', 'occ_max_mm', 'surface_to_stl_max_mm', 'flipped',
                                    'normal_deviation_max_deg', 'jacobian_min_over_median', 'face_valid')}))
    return out
