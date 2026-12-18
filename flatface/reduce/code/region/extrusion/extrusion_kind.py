"""Straight-wall face kind for the region loop (region-rebuild's KINDS.md interface): extruded profiles.

A straight-wall item is one whose STL triangle normals all lie within AXIS_DEG of a plane: an extruded wall (a
letter wall, a straight blend strip). Its axis is the direction square to that plane. Projected along the axis, its
vertices make a profile polyline. The kind offers one surface per smooth stretch of that profile:
- a line -> a plane containing the axis;
- an arc (every point within CIRCLE_TOL of a circle through the stretch's two ends) -> an exact cylinder;
- otherwise a cubic B-spline profile (pinned at both ends, every vertex within FIT_TOL, chord-sag guard), swept along
  the axis -> a non-rational B-spline surface of degree (3, 1), run on RUN_ON_MM past its edges (grouping's
  margins.extended).
Every surface spans the item's whole extent along the axis plus EXTRA_MM at both ends, so the loop can trim its ends
with exact crossings on whatever end faces the strip meets (slanted planes, cylinders, tori).

    split(ix, stl, region_faces, tris, owner) -> [lists of facet indices], largest first
    candidates(stl, tris, segs, log=print) -> [{'kind', 'geom', 'sense', 'fig'}]
    cylinder_candidates(stl, tris, segs, log=print) -> the arc-to-cylinder rule alone (an exact cylinder or [])

The arc-to-cylinder rule (letters_extrude.fit_arc): a stretch of 4+ profile points that all lie within CIRCLE_TOL
(2 um) of a circle through its two end points, their angles running one way and short of a full turn, becomes an
exact cylinder about the wall's axis (letters_extrude.arc_wall), not a B-spline: exact radius, exact axis, editable
in Fusion like a fillet face. It is tried after the line test and before the B-spline fit.

The fit rules (stretch cuts at turns >= 30 deg and line/curve changes, the 4.5 um fit, the chord-sag guard, the
recursive split at the worst vertex, one exact plane per segment where nothing fits) are letters_extrude.py's, which
built the lettering of 022/023 and the strips of 007/024 (see RESULTS.md).

Profiles. Where the wall's top and bottom vertices pair up (flat ends square to the axis), the profile is walked
along triangle edges and letters_extrude's cut rules apply as they are. Where they do not (slanted or curved ends: a
CAD tessellator samples the two boundaries independently), the points of both boundaries interleave along the curve:
they are ordered by curve_order (longest path of their minimum spanning tree, the rest placed by projection), and only
corners cut, each turn measured across chords of at least CORNER_SPAN_MM (robust_cuts): across 10 um chords a 3 um
sample offset reads as a 20 deg turn, and the alternating chord lengths make the line/curve ratio rule meaningless.

Measured on 0.6.1 straight-wall regions of 20+ facets (test_extrusion_kind.py, the kind alone, no loop):
007's 52-facet strip -> one exact cylinder (r 8.0041, 0.0 um); 006/016's 39 -> cylinder (35 facets, 0.98 um) + plane;
017's 94 -> four B-splines (4.2-4.5 um); 017's 84 -> one B-spline of 32 facets, the other 52 fail (6.2 um best);
012/016's 21 -> B-spline 8 + cylinder 6 + 7 singles; 024's 53 -> B-splines 11 + 8 + 3, the rest singles.
Limits: walls more than AXIS_DEG off straight (drafted walls, the magazines' slanted 24/25-facet strips) get nothing;
profiles made of tangent arcs of different radii (024's 53: groups of 4 equal chords) defeat the single cubic and the
worst-vertex split, an arc-chain (biarc) fit would take them whole; points more than 4.5 um off any smooth curve
(017's 84) stay facets.

Fusion note from the lettering and strip checks: a single fitted wall between shallow kinks (8-10 deg) to other fitted
walls cannot be offset alone (ASM_REM_NO_SOLUTION, Fusion would have to extend a B-spline neighbour by d/sin(angle));
offsetting the whole stretch, the tangent chain or all walls works. Running the surfaces on (RUN_ON_MM) did not fix the
single-wall offset; tangent joints are reachable only partly on zig-zag outlines (letters_extrude TANGENT_JOINTS).
"""
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'vendor'))
sys.path.insert(0, HERE)
import letters_extrude as LX  # noqa: E402

AXIS_DEG = 0.5           # every STL triangle normal of an item within this of square to its axis
EXTRA_MM = 1.0
MERGE_MM = 0.0005          # projected vertices closer than this are one profile point
RUN_ON_MM = 1.0
CORNER_SPAN_MM = 0.05      # on interleaved profiles, turns are measured between chords at least this long


# ------------------------------------------------------------------------------------------------ geometry of an item

def item_axis(stl, ids):
    """the straight-wall axis of the triangles ids, or None if any normal is more than AXIS_DEG off square to it
    (snapped to a coordinate axis only when it already is one to 1e-12)."""
    ids = np.asarray(ids)
    N, W = stl.normals[ids], stl.area2[ids]
    M = (N * W[:, None]).T @ N
    ev, evec = np.linalg.eigh(M)
    axis = evec[:, 0]
    if np.max(np.abs(N @ axis)) > math.sin(math.radians(AXIS_DEG)):
        return None
    # snapped only when it already is a coordinate axis to 1e-9 (a 0.1 deg snap shifts a 6 mm wall by 10 um)
    for k in range(3):
        e = np.zeros(3)
        e[k] = 1.0
        if abs(abs(axis @ e) - 1) < 1e-12:
            axis = e if axis @ e > 0 else -e
    return axis / np.linalg.norm(axis)


def item_profile(stl, ids, axis):
    """(P: ordered 2D profile points, frame (a, U, V), height range along a, closed?, map vertex -> profile index,
    interleaved?: the top and bottom points do not pair up, so they were ordered along the curve by curve_order)."""
    a, U, V = LX.frame(axis)
    tri = stl.triangles[np.asarray(ids)]
    vid = np.unique(tri.ravel())
    X = stl.vertices[vid]
    q = np.stack([X @ U, X @ V], axis=1)
    # merge projections closer than MERGE_MM (a vertical line's top and bottom vertices coincide up to float noise)
    from scipy.spatial import cKDTree
    parent = list(range(len(q)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, j in cKDTree(q).query_pairs(MERGE_MM):
        ri, rj = root(i), root(j)
        if ri != rj:
            parent[ri] = rj
    roots = sorted({root(i) for i in range(len(q))})
    rid = {r: k for k, r in enumerate(roots)}
    inv = np.array([rid[root(i)] for i in range(len(q))])
    keys = np.array([q[inv == k].mean(axis=0) for k in range(len(roots))])
    vmap = dict(zip(vid.tolist(), inv.tolist()))
    # profile segments: triangle edges whose ends project to different points
    adj = {}
    for t in tri.tolist():
        for i in range(3):
            p, r = vmap[t[i]], vmap[t[(i + 1) % 3]]
            if p != r:
                adj.setdefault(p, set()).add(r)
                adj.setdefault(r, set()).add(p)
    # the profile is a path (or a loop) through the projected points: walk it
    ends = [k for k, s in adj.items() if len(s) == 1]
    if any(len(s) > 2 for s in adj.values()):
        # a triangle diagonal can link points two apart: keep only nearest-neighbour links
        for k in list(adj):
            if len(adj[k]) > 2:
                near = sorted(adj[k], key=lambda r: np.linalg.norm(keys[r] - keys[k]))[:2]
                adj[k] = set(near)
        for k in list(adj):
            adj[k] = {r for r in adj[k] if k in adj.get(r, set())}
        ends = [k for k, s in adj.items() if len(s) == 1]
    closed = not ends
    start = ends[0] if ends else next(iter(adj))
    order, prev, cur = [start], None, start
    while True:
        nxt = [r for r in adj[cur] if r != prev]
        if not nxt or (closed and nxt[0] == start):
            break
        prev, cur = cur, nxt[0]
        if cur in order:
            break
        order.append(cur)
    interleaved = len(order) != len(keys)
    if interleaved:
        # the walls' vertices sit at many heights (slanted or curved ends): the top and bottom boundaries' points
        # interleave along the profile and triangle edges cross between them. All lie on one smooth curve: order them
        # along it (the longest path of their minimum spanning tree, every point placed by its projection on it)
        order, closed = curve_order(keys.astype(float))
    P = keys[order].astype(float)
    if closed:
        P = np.vstack([P, P[:1]])
    h = X @ a
    pos = {k: i for i, k in enumerate(order)}
    return P, (a, U, V), (float(h.min()), float(h.max())), closed, {v: pos[vmap[v]] for v in vid.tolist()}, \
        interleaved


def curve_order(K):
    """(order, closed) of 2D points that lie on one smooth curve but are not linked in sequence: the longest path of
    their Euclidean minimum spanning tree, every point placed by the arc-length parameter of its projection onto that
    path; closed if the path's ends are no farther apart than 1.5 x the longest tree edge (a loop's tree drops its
    longest chord). Raises ValueError if a step of the order is a jump (more than 4 x the 90th percentile step)."""
    from scipy.sparse.csgraph import minimum_spanning_tree, shortest_path
    from scipy.spatial import distance_matrix
    n = len(K)
    if n < 3:
        return list(range(n)), False
    T = minimum_spanning_tree(distance_matrix(K, K))
    T = T + T.T
    d0 = shortest_path(T, directed=False, indices=0)
    a = int(np.argmax(d0))
    da, pred = shortest_path(T, directed=False, indices=a, return_predecessors=True)
    b = int(np.argmax(da))
    path = [b]
    while path[-1] != a:
        path.append(int(pred[path[-1]]))
    path = path[::-1]
    C = K[path]
    seg = np.diff(C, axis=0)
    L = np.linalg.norm(seg, axis=1)
    s0 = np.concatenate([[0.0], np.cumsum(L)])
    par = np.empty(n)
    par[path] = s0
    rest = sorted(set(range(n)) - set(path))
    for j in rest:
        w = K[j] - C[:-1]
        t = np.clip(np.einsum('ij,ij->i', w, seg) / np.maximum(L * L, 1e-30), 0.0, 1.0)
        dist = np.linalg.norm(w - t[:, None] * seg, axis=1)
        m = int(np.argmin(dist))
        par[j] = s0[m] + t[m] * L[m]
    order = [int(k) for k in np.argsort(par, kind='stable')]
    steps = np.linalg.norm(np.diff(K[order], axis=0), axis=1)
    if steps.max() > 4.0 * max(float(np.percentile(steps, 90)), 1e-9):
        raise ValueError('profile points do not order into one curve')
    tree_max = float(T.max())
    closed = bool(np.linalg.norm(K[order[0]] - K[order[-1]]) <= 1.5 * tree_max) and n >= 6
    return order, closed


def robust_cuts(P, closed):
    """letters_extrude.split_points for interleaved profiles: corners only (turn >= CORNER_DEG), each turn measured
    between the chords to the nearest points at least CORNER_SPAN_MM away on either side, one cut per run of such
    points (where that turn peaks). The ends of an open chain are cuts. P repeats its start if closed."""
    n = len(P) - 1 if closed else len(P)
    Q = P[:n]
    turn = np.zeros(n)
    rng = range(n) if closed else range(1, n - 1)
    for j in rng:
        i = j - 1
        while (closed or i > 0) and np.linalg.norm(Q[i % n] - Q[j]) < CORNER_SPAN_MM and (j - i) < n - 1:
            i -= 1
        k = j + 1
        while (closed or k < n - 1) and np.linalg.norm(Q[k % n] - Q[j]) < CORNER_SPAN_MM and (k - j) < n - 1:
            k += 1
        u, v = Q[j] - Q[i % n], Q[k % n] - Q[j]
        nu, nv = np.linalg.norm(u), np.linalg.norm(v)
        if nu < 1e-12 or nv < 1e-12:
            continue
        turn[j] = math.degrees(math.acos(max(-1.0, min(1.0, float(u @ v) / (nu * nv)))))
    hot = turn >= LX.CORNER_DEG
    cuts = set()
    j = 0
    while j < n:
        if not hot[j]:
            j += 1
            continue
        k = j
        while k + 1 < n and hot[k + 1]:
            k += 1
        cuts.add(int(j + np.argmax(turn[j:k + 1])))
        j = k + 1
    if not closed:
        cuts |= {0, n - 1}
    return sorted(cuts)


def stretches(P, closed, interleaved=False):
    """index lists of the profile's smooth stretches with their fits, by letters_extrude's rules (no tangent pass)."""
    info = {'P': P, 'Q': np.zeros((0, 2)), 'closed': closed}
    saved = LX.TANGENT_JOINTS, LX.split_points
    LX.TANGENT_JOINTS = False
    if interleaved:
        # both boundaries' samples alternate along the profile: chord lengths alternate (letters_extrude's line/curve
        # rule by chord ratio means nothing) and turns across 10 um chords are noise; only real corners cut
        LX.split_points = robust_cuts
    try:
        return LX.plan_stretches(info)
    finally:
        LX.TANGENT_JOINTS, LX.split_points = saved


# ------------------------------------------------------------------------------------------------ the kind

def split(ix, stl, region_faces, tris, owner):
    """one subset of the region's facets per smooth stretch of its profile; the region whole if it is not a straight
    wall or has one stretch. owner[i] is the facet of tris[i]."""
    axis = item_axis(stl, tris)
    if axis is None:
        return [list(region_faces)]
    try:
        P, _frame, _h, closed, vpos, interleaved = item_profile(stl, tris, axis)
    except ValueError:
        return [list(region_faces)]
    plan = stretches(P, closed, interleaved)
    if len(plan) <= 1:
        return [list(region_faces)]
    n = len(P) - 1 if closed else len(P)
    # the stretch of each profile segment {k, k+1}
    seg_of = {}
    for s_id, st in enumerate(plan):
        for k0, k1 in zip(st['idx'][:-1], st['idx'][1:]):
            seg_of[frozenset((k0 % n, k1 % n))] = s_id
    # stretch of a profile index: open stretches hold index ranges [first, last]
    def stretch_of_index(k):
        for s_id, st in enumerate(plan):
            ii = [i % n for i in st['idx']]
            if not closed and ii[0] <= k <= ii[-1]:
                return s_id
            if closed and k in ii:
                return s_id
        return None
    groups = {}
    for t, f in zip(tris, owner):
        ks = frozenset(vpos[v] % n for v in stl.triangles[t].tolist())
        s_id = seg_of.get(ks) if len(ks) == 2 else None
        if s_id is None:
            s_id = stretch_of_index(int(np.median(sorted(ks))))
        groups.setdefault(f, set()).add(s_id)
    subsets = {}
    for f, ss in groups.items():
        ss.discard(None)
        key = min(ss) if ss else -1
        subsets.setdefault(key, []).append(f)
    out = sorted(subsets.values(), key=len, reverse=True)
    return out


def candidates(stl, tris, segs, log=print, fit_tol=None):
    """one extruded surface for a straight-wall item (one smooth stretch), or []."""
    axis = item_axis(stl, tris)
    if axis is None:
        return []
    try:
        P, (a, U, V), (h0, h1), closed, _, _ = item_profile(stl, tris, axis)
    except ValueError as exc:
        log('  extrusion: %s' % exc)
        return []
    if closed:
        log('  extrusion: closed profile (split it first)')
        return []
    saved = LX.FIT_TOL
    if fit_tol is not None:
        LX.FIT_TOL = fit_tol
    try:
        kind, geo, facts = LX.fit_stretch(P)
    finally:
        LX.FIT_TOL = saved
    if kind is None:
        log('  extrusion: %s' % facts.get('why'))
        return []
    top, bot = h1 + EXTRA_MM, h0 - EXTRA_MM
    to3 = lambda p2, y: p2[0] * U + p2[1] * V + y * a  # noqa: E731
    if kind == 'line':
        g, _uv = LX.plane_wall(to3(P[0], top), to3(P[-1], top), -a)
    elif kind == 'arc':
        g, _uv, _c1, _c2, _sweep = LX.arc_wall(geo, P[0], to3, a, top, bot)
    else:
        poles2, flat = geo
        poles2 = poles2.copy()
        poles2[0], poles2[-1] = P[0], P[-1]
        g = LX.wall_surface(np.array([to3(p, top) for p in poles2]), np.array([to3(p, bot) for p in poles2]), flat, 3)
        if RUN_ON_MM > 0:
            from margins import extended
            longer = extended(g, RUN_ON_MM)
            if longer is not None:
                g = longer
    # sense: S_u x S_v against the item's outward normal (STL winding)
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.GeomLProp import GeomLProp_SLProps
    from OCP.gp import gp_Pnt
    ids = np.asarray(tris)
    out_n = (stl.normals[ids] * stl.area2[ids, None]).sum(axis=0)
    c = stl.centroids[ids].mean(axis=0)
    pr = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, c)), g)
    if not pr.NbPoints():
        return []
    u, v = pr.LowerDistanceParameters()
    props = GeomLProp_SLProps(g, u, v, 1, 1e-9)
    n = np.array(props.Normal().Coord())
    sense = 1 if n @ out_n > 0 else -1
    # every vertex of the item on the surface
    vid = np.unique(stl.triangles[ids].ravel())
    dmax = 0.0
    for p in stl.vertices[vid]:
        pr = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, p)), g)
        dmax = max(dmax, pr.LowerDistance() if pr.NbPoints() else 1e9)
    fig = {'kind': kind, 'axis': np.round(axis, 6).tolist(), 'points': len(P), 'vertex_max_mm': dmax, **facts}
    log('  extrusion: %s, %d profile points, vertices within %.2f um' % (kind, len(P), dmax * 1000))
    if dmax > (fit_tol or LX.FIT_TOL) + 1e-6:
        return []
    return [{'kind': 'extrusion-' + kind, 'geom': g, 'sense': sense, 'fig': fig}]


def cylinder_candidates(stl, tris, segs, log=print):
    """the arc-to-cylinder rule alone: an exact cylinder for a straight-wall item whose profile is one arc, or []."""
    return [c for c in candidates(stl, tris, segs, log) if c['kind'] == 'extrusion-arc']
