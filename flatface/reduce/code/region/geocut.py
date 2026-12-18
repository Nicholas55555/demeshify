"""Multi-piece items cut by planes, not along facet edges.

A region no single surface fits is cut by planes square to its longest axis (of its STL triangles), placed by
halving the slabs between them while patchfit's own fit misses (choose_positions). Each plane's section of the
region's STL triangles gives arcs from border to border; each arc's ends are matched to the plane's border
crossings, and the arc is then cut again by its own plane, turned about the line through the two border vertices
nearest those crossings, so that it ends exactly on them (border edges can be a millimetre long). The pieces are the
cells of the disc between the arcs (the chord walk round the border); a piece's STL triangles are the part of the
mesh walled off by the arcs. multipiece.Multi then fits the pieces one after the other (each cut put on the earlier
piece's surface, the later piece fitted to it tangentially) and builds and replaces them in one step.

The facets' own edges are not used: 0.6.1 has rows of micron-wide sliver facets along some region borders, and a cut
along facet edges then runs beside the border edge (the kernel's self-check refuses the result).

Generic cuts (square to the longest axis, by halving); nothing here follows features.
"""
from __future__ import annotations

import numpy as np

import borders as BD
import faces as FC
import multipiece as MP
import regionlib as RL
from curves import xyz

MIN_TRIS = 12            # STL triangles per piece at least
MIN_SHARE = 0.2          # the smaller piece holds at least this share of the region's triangles
MAX_TURN_DEG = 60.0      # a cut's polyline turns no sharper than this between two steps
MIN_TILT = 0.5           # an arc's turned plane keeps at least this cosine with the longest axis
MAX_ARCS = 4             # section arcs of one plane at most (pieces = arcs + 1)
MATCH_EDGES = 3.0        # a section arc's end within this many median STL edges of its border crossing,
MATCH_MM = 0.2           # or this many mm, whichever is more
OFFSETS = (0.0, -0.1, 0.1, -0.2, 0.2)   # each plane's position shifted by these shares of the gap to its neighbours
MAX_DEPTH = 3            # halvings at most when choosing the planes (up to 7 planes)
CRUMB_EDGES = 1.5        # section curves shorter than this many median STL edges are crumbs (dropped)
SPLIT_MM = 0.002          # a plane crossing the border farther than this from a vertex splits the border edge there
BEND_SHARE = 0.6         # an arc's end bent onto its border vertex over at most this share of its length
DEBUG = None             # a log function for details of each cut
CRUMB_SHARE = 0.01       # triangle parts below this share of the region (and 3) join a neighbouring part


def _section_arcs(stl, tris, p0, nrm):
    """The plane's section (the zero level of the signed distance to it)."""
    return _level_arcs(stl, tris, lambda ids: (stl.vertices[ids] - p0) @ nrm)


def _level_arcs(stl, tris, field):
    """The plane's section of the triangles as polylines, through mesh connectivity: (arcs from border to border,
    curves closing inside the triangles), each (points, the mesh edges it crosses), or (None, None) where the
    section is not manifold."""
    T = stl.triangles[tris]
    V = stl.vertices
    dist = field(T.ravel()).reshape(T.shape)
    side = dist >= 0
    nodes, adj = {}, {}
    for ti in np.nonzero(side.any(axis=1) & ~side.all(axis=1))[0]:
        ks = []
        for i, j in ((0, 1), (1, 2), (2, 0)):
            if side[ti, i] != side[ti, j]:
                a, b = int(T[ti, i]), int(T[ti, j])
                key = (min(a, b), max(a, b))
                if key not in nodes:
                    da, db = (float(dist[ti, i]), float(dist[ti, j])) if a < b else (float(dist[ti, j]), float(dist[ti, i]))
                    lo, hi = key
                    nodes[key] = V[lo] + da / (da - db) * (V[hi] - V[lo])
                ks.append(key)
        k1, k2 = ks
        adj.setdefault(k1, []).append(k2)
        adj.setdefault(k2, []).append(k1)
    if any(len(v) > 2 for v in adj.values()):
        return None, None
    seen, arcs, loops = set(), [], []
    starts = [k for k, v in adj.items() if len(v) == 1]
    for e0 in starts + [k for k in adj if len(adj[k]) == 2]:
        if e0 in seen:
            continue
        chain, prev, cur = [e0], None, e0
        seen.add(e0)
        while True:
            nxt = [k for k in adj[cur] if k != prev and (k not in seen or (k == e0 and len(chain) > 2))]
            if not nxt:
                break
            prev, cur = cur, nxt[0]
            if cur == e0:
                break
            chain.append(cur)
            seen.add(cur)
            if len(adj[cur]) == 1:
                break
        pts = np.array([nodes[k] for k in chain])
        (arcs if len(adj[e0]) == 1 else loops).append((pts, chain))
    return arcs, loops


def _flood_parts(stl, tris, walls):
    """Connected parts of the triangles, not crossing the mesh edges in walls (the cut arcs cross them): [triangle
    arrays]; crumbs (below CRUMB_SHARE of the triangles, and 3) join the part across a wall they share most edges
    with."""
    tris = np.asarray(tris, int)
    pos = {int(t): i for i, t in enumerate(tris)}
    parent = list(range(len(tris)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    by_edge = {}
    for t in tris:
        a, b, c = (int(x) for x in stl.triangles[t])
        for e in ((a, b), (b, c), (c, a)):
            by_edge.setdefault((min(e), max(e)), []).append(pos[int(t)])
    for key, lst in by_edge.items():
        if key in walls:
            continue
        for j in lst[1:]:
            x, y = find(lst[0]), find(j)
            if x != y:
                parent[x] = y
    groups = {}
    for i in range(len(tris)):
        groups.setdefault(find(i), []).append(i)
    big = max(3, int(CRUMB_SHARE * len(tris)))
    root_of = {i: r for r, g in groups.items() for i in g}
    for r in [r for r, g in groups.items() if len(g) < big]:
        votes = {}
        for i in groups[r]:
            a, b, c = (int(x) for x in stl.triangles[tris[i]])
            for e in ((a, b), (b, c), (c, a)):
                for j in by_edge[(min(e), max(e))]:
                    rj = root_of[j]
                    if rj != r and len(groups.get(rj, ())) >= big:
                        votes[rj] = votes.get(rj, 0) + 1
        if not votes:
            continue
        to = max(votes, key=votes.get)
        for i in groups[r]:
            root_of[i] = to
        groups[to] = groups[to] + groups.pop(r)
    return [tris[g] for g in groups.values()]


def _bend_ends(stl, pts, A, B, med):
    """The section polyline with its ends moved onto the border vertices A and B: the move fades out along it over
    three times its size (two median STL edges at least, BEND_SHARE of the arc at most, smoothstep), the moved points
    put back on the STL. None if a move is larger than its fade allows."""
    pts = np.asarray(pts, float)
    s = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))]
    total = s[-1]
    out = pts.copy()
    for target, here, d_end in ((A, pts[0], s), (B, pts[-1], total - s)):
        off = target - here
        m = float(np.linalg.norm(off))
        if m < 1e-7:
            continue
        r = min(max(3.0 * m, 2.0 * med), BEND_SHARE * total)
        if r < 1.2 * m:
            return None
        f = np.clip(1.0 - d_end / r, 0.0, 1.0)
        out += (f * f * (3.0 - 2.0 * f))[:, None] * off
    if len(out) > 2:
        stl.to_mesh(out[:1])                                    # (builds the locator)
        out[1:-1] = stl._mesh.query(out[1:-1])[2]
    out[0], out[-1] = A, B
    return out


def _thin(poly, step):
    """The polyline with points closer than step to the last kept one dropped (ends kept): where the plane passes
    near a mesh vertex its crossings bunch up, and turns between micron steps mean nothing."""
    keep = [0]
    for i in range(1, len(poly) - 1):
        if np.linalg.norm(poly[i] - poly[keep[-1]]) >= step and np.linalg.norm(poly[i] - poly[-1]) >= step:
            keep.append(i)
    keep.append(len(poly) - 1)
    return poly[keep]


def _turns_ok(poly, med):
    # (the points follow the mesh, so a long step is just a large triangle: no gap test)
    q = _thin(poly, 0.3 * med)
    if len(q) >= 3:
        u = np.diff(q, axis=0)
        u /= np.maximum(np.linalg.norm(u, axis=1, keepdims=True), 1e-15)
        turn = np.degrees(np.arccos(np.clip((u[:-1] * u[1:]).sum(axis=1), -1.0, 1.0)))
        if turn.max() > MAX_TURN_DEG:
            k = int(np.argmax(turn)) + 1
            return 'a turn of %.0f deg at point %d of %d (%.3f mm from its start)' % (
                turn.max(), k, len(q), float(np.linalg.norm(np.diff(q[:k + 1], axis=0), axis=1).sum()))
    return None


def plane_cut(ix, stl, reg, tris, log=None, offsets=OFFSETS, positions=None, splits_ok=False):
    """The cut of a region by planes square to its longest axis (of its STL triangles): at the given positions
    (shares of its triangles along that axis), default one plane through the median; each position is also tried
    shifted by the offsets (in shares between neighbouring planes). Returns {'loop', 'arcs': [{'ends': (pos A, pos B),
    'points': A..B, 'plane': k}], 'faces': [[('ext', pos from, pos to) | ('arc', k, +1/-1)]], 'tris': [triangles
    per face], 'length', 'positions'} or None (log says why). With splits_ok, a plane crossing the border more
    than SPLIT_MM from a vertex gives {'splits': {border edge: [(point, normal) of each plane]}, 'positions'}
    instead (split_edges makes those vertices; then cut again)."""
    def no(why):
        if log:
            log('  plane cut: ' + why)
        return None
    tris = np.asarray(tris, int)
    if len(tris) < 2 * MIN_TRIS:
        return no('too few STL triangles')
    loops, pinched = RL.border_loops(ix, reg)
    if pinched or len(loops) != 1 or loops[0].vs[0] != loops[0].vs[-1]:
        return no('not one simple border loop')
    lp = loops[0]
    vs = list(lp.vs[:-1])
    P = ix.point[vs]
    o, axis, proj = principal_axis(stl, tris)
    V = stl.vertices[stl.triangles[tris]]
    med = float(np.median(np.linalg.norm(V[:, [1, 2, 0]] - V, axis=2)))
    positions = [0.5] if positions is None else sorted(positions)
    gap = min(np.diff([0.0] + list(positions) + [1.0]))
    whys = []
    for off in offsets:
        qs = [min(max(q + off * gap, 0.02), 0.98) for q in positions]
        xs = [o + float(np.quantile(proj, q)) * axis for q in qs]
        got = _cut_at(stl, tris, lp, vs, P, xs, axis, med, splits_ok)
        if isinstance(got, str):
            whys.append('%+.1f: %s' % (off, got))
            continue
        got['positions'] = qs
        return got
    return no('; '.join(whys))


def choose_positions(stl, tris, log=None, max_depth=None):
    """Plane positions (shares of the triangles along the longest axis) by halving the slab between neighbouring
    planes until every connected part of its triangles passes patchfit's own fit (no borders), or max_depth; the
    whole region is always cut once (no single surface fits it)."""
    max_depth = MAX_DEPTH if max_depth is None else max_depth
    tris = np.asarray(tris, int)
    _, _, proj = principal_axis(stl, tris)
    share = np.argsort(np.argsort(proj)) / max(1, len(proj) - 1)
    out = []

    def rec(lo, hi, depth):
        sel = tris[(share >= lo) & ((share < hi) if hi < 1.0 else (share <= hi))]
        if depth > 0:
            comps = MP.components(stl, sel)
            ok = all(MP.oracle(stl, comp) for comp in comps)
            if log:
                log('    slab %.3f-%.3f (%d triangles, %d parts): %s' % (lo, hi, len(sel), len(comps),
                                                                        'fits' if ok else 'misses'))
            if ok:
                return
        if depth >= max_depth or len(sel) < 4 * MIN_TRIS:
            return
        mid = 0.5 * (lo + hi)
        out.append(mid)
        rec(lo, mid, depth + 1)
        rec(mid, hi, depth + 1)
    rec(0.0, 1.0, 0)
    return sorted(out)


def _partition_arcs(stl, T, value, v0):
    """Whole triangles split by value >= v0, crumbs (parts below CRUMB_SHARE and 3 triangles) moved to the other
    side; the cut arcs are the interface between the two sides, along the STL's own edges, as paths from border
    vertex to border vertex: [(points, interface edges)], or why not (a string). (A level line through the STL's
    long thin fillet triangles would pinch slivers off; whole triangles keep the pieces clean.)"""
    T = np.asarray(T, int)
    side = np.asarray(value >= v0)
    pos = {int(t): i for i, t in enumerate(T)}
    by_edge = {}
    for t in T:
        a, b, c = (int(x) for x in stl.triangles[t])
        for e in ((a, b), (b, c), (c, a)):
            by_edge.setdefault((min(e), max(e)), []).append(pos[int(t)])
    big = max(3, int(CRUMB_SHARE * len(T)))
    for _ in range(4):
        parent = list(range(len(T)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        for lst in by_edge.values():
            if len(lst) == 2 and side[lst[0]] == side[lst[1]]:
                x, y = find(lst[0]), find(lst[1])
                if x != y:
                    parent[x] = y
        groups = {}
        for i in range(len(T)):
            groups.setdefault(find(i), []).append(i)
        crumbs = [g for g in groups.values() if len(g) < big]
        if not crumbs:
            break
        for g in crumbs:
            side[g] = ~side[g]
    if side.all() or not side.any():
        return 'one side is empty'
    # the interface edges and their vertices
    inter = [k for k, lst in by_edge.items() if len(lst) == 2 and side[lst[0]] != side[lst[1]]]
    if not inter:
        return 'no interface'
    rim = {v for k, lst in by_edge.items() if len(lst) == 1 for v in k}
    vadj = {}
    for a, b in inter:
        vadj.setdefault(a, []).append(b)
        vadj.setdefault(b, []).append(a)
    if any(len(v) > 2 for v in vadj.values()):
        return 'the cut branches'
    ends = [v for v, l in vadj.items() if len(l) == 1]
    if any(v not in rim for v in ends) or any(v in rim for v, l in vadj.items() if len(l) == 2):
        return 'the cut ends or touches the border inside'
    seen, out = set(), []
    for v0_ in ends:
        if v0_ in seen:
            continue
        path, prev, cur = [v0_], None, v0_
        seen.add(v0_)
        while True:
            nxt = [w for w in vadj[cur] if w != prev]
            if not nxt:
                break
            prev, cur = cur, nxt[0]
            path.append(cur)
            seen.add(cur)
            if len(vadj[cur]) == 1:
                break
        keys = {(min(a, b), max(a, b)) for a, b in zip(path[:-1], path[1:])}
        out.append((stl.vertices[path], keys))
    if len(seen) != len(vadj):
        return 'a cut closes inside the region'
    return out


def _geodesic(stl, tris):
    """Distance over the triangles' edges from one end of them (the far end of a double sweep): (per STL vertex,
    inf off the triangles; per triangle, the mean over its corners)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra
    T = stl.triangles[np.asarray(tris, int)]
    e = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    w = np.linalg.norm(stl.vertices[e[:, 0]] - stl.vertices[e[:, 1]], axis=1)
    nv = len(stl.vertices)
    g = coo_matrix((np.r_[w, w], (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(nv, nv)).tocsr()
    start = int(T[0, 0])
    d1 = dijkstra(g, indices=start, directed=False)
    used = np.unique(T)
    far = int(used[np.argmax(np.where(np.isfinite(d1[used]), d1[used], -1))])
    d = dijkstra(g, indices=far, directed=False)
    return d, d[T].mean(axis=1)


def principal_axis(stl, tris):
    """(centre, longest axis, each triangle's position along it) of STL triangles, by area."""
    c = stl.centroids[tris]
    w = stl.area2[tris]
    o = (c * w[:, None]).sum(axis=0) / w.sum()
    cov = ((c - o) * w[:, None]).T @ (c - o)
    axis = np.linalg.eigh(cov)[1][:, -1]
    return o, axis, (c - o) @ axis


def _cut_at(stl, tris, lp, vs, P, xs, axis, med, splits_ok=False):
    """The cut by planes through the points xs, square to axis: each section arc's ends are matched to the border
    crossings, then the arc is cut again by its own plane, turned about the line through the two border vertices
    nearest those crossings so that it ends exactly there. A dict as plane_cut gives, or why not (a string)."""
    n = len(vs)
    out_arcs, used = [], set()
    tol = max(MATCH_EDGES * med, MATCH_MM)
    if splits_ok:
        # border edges the planes cross away from their vertices: split them first
        splits = {}
        for x0 in xs:
            sd = (P - x0) @ axis
            side = sd >= 0
            for i in range(n):
                j = (i + 1) % n
                if side[i] == side[j]:
                    continue
                xa, xb = float(sd[i]), float(sd[j])
                f = xa / (xa - xb) if xa != xb else 0.5
                gap = min(f, 1.0 - f) * float(np.linalg.norm(P[j] - P[i]))
                if gap > SPLIT_MM:
                    splits.setdefault(int(lp.edges[i]), []).append((x0, axis))
        if splits:
            return {'splits': splits}

    def length(q):
        return float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum()) if len(q) > 1 else 0.0
    for pi, x0 in enumerate(xs):
        sd = (P - x0) @ axis
        side = sd >= 0
        cross = [i for i in range(n) if side[i] != side[(i + 1) % n]]
        if len(cross) < 2:
            return 'plane %d misses the border' % pi
        if len(cross) > 2 * MAX_ARCS:
            return 'plane %d crosses the border %d times' % (pi, len(cross))
        pick = []
        for i in cross:
            j = (i + 1) % n
            for v in ((i, j) if abs(sd[i]) <= abs(sd[j]) else (j, i)):
                if v not in used and v not in pick:
                    pick.append(v)
                    break
            else:
                return 'plane %d: two crossings share a border vertex' % pi
        if DEBUG:
            DEBUG('plane %d: crossings on border edges %s, vertices %s' % (pi, cross, pick))
        arcs, loops = _section_arcs(stl, tris, x0, axis)
        if arcs is None:
            return 'plane %d: the section is not manifold' % pi
        # crumbs: arcs across a corner of the triangles' outline, loops round a bump of noise
        arcs = [a for a in arcs if length(a[0]) >= CRUMB_EDGES * med]
        if any(length(q) >= CRUMB_EDGES * med for q, _ in loops):
            return 'plane %d: a section curve closes inside the region' % pi
        if 2 * len(arcs) != len(cross):
            return 'plane %d: %d section arcs for %d border crossings' % (pi, len(arcs), len(cross))
        xpts = []
        for i in cross:
            j = (i + 1) % n
            xa, xb = float(sd[i]), float(sd[j])
            xpts.append(P[i] + (xa / (xa - xb) if xa != xb else 0.5) * (P[j] - P[i]))
        xpts = np.array(xpts)
        taken = set()
        for pts0, keys0 in arcs:
            ends = []
            for q in (pts0[0], pts0[-1]):
                dd = np.linalg.norm(xpts - q, axis=1)
                k = int(np.argmin(dd))
                if dd[k] > tol or k in taken:
                    return 'plane %d: a section arc ends %.3f mm from the nearest free border crossing' % (
                        pi, float(dd[k]))
                taken.add(k)
                ends.append(pick[k])
            ia, ib = ends
            if (ib - ia) % n < 2 or (ia - ib) % n < 2:
                return 'plane %d: an arc ends on neighbouring border vertices' % pi
            A, B = P[ia], P[ib]
            L = float(np.linalg.norm(B - A))
            dvec = (B - A) / max(L, 1e-12)
            nn = axis - (axis @ dvec) * dvec
            if L < 1e-6 or np.linalg.norm(nn) < MIN_TILT:
                return 'plane %d: an arc\'s border vertices lie along the axis' % pi
            nrm = nn / np.linalg.norm(nn)
            arcs2, _ = _section_arcs(stl, tris, A, nrm)
            if arcs2 is None:
                return 'plane %d: a turned section is not manifold' % pi
            best = None
            for pts2, keys2 in arcs2:
                for flip in (False, True):
                    q0, q1 = (pts2[-1], pts2[0]) if flip else (pts2[0], pts2[-1])
                    e = max(float(np.linalg.norm(q0 - A)), float(np.linalg.norm(q1 - B)))
                    if e <= tol and (best is None or e < best[0]):
                        best = (e, pts2[::-1] if flip else pts2, keys2)
            if best is None:
                if DEBUG:
                    DEBUG('plane %d arc %d-%d: A %s B %s (%.3f mm apart); first section %d points from %s to %s' % (
                        pi, ia, ib, np.round(A, 3).tolist(), np.round(B, 3).tolist(), L, len(pts0),
                        np.round(pts0[0], 3).tolist(), np.round(pts0[-1], 3).tolist()))
                    for pts2, _ in arcs2:
                        DEBUG('   turned arc %d points %.3f mm: %s (%.3f/%.3f off A/B) -> %s (%.3f/%.3f)' % (
                            len(pts2), length(pts2), np.round(pts2[0], 3).tolist(),
                            float(np.linalg.norm(pts2[0] - A)), float(np.linalg.norm(pts2[0] - B)),
                            np.round(pts2[-1], 3).tolist(), float(np.linalg.norm(pts2[-1] - A)),
                            float(np.linalg.norm(pts2[-1] - B))))
                # (holes in the triangles, or a border vertex far along a long edge): the first section's ends bent
                # onto the vertices instead
                pts2 = _bend_ends(stl, pts0, A, B, med)
                if pts2 is None:
                    return 'plane %d: an arc can neither be turned nor bent onto its border vertices' % pi
                keys2 = keys0
                if DEBUG:
                    DEBUG('plane %d arc %d-%d: bent, %d points, %.3f mm (ends moved %.3f and %.3f mm)' % (
                        pi, ia, ib, len(pts2), length(pts2), float(np.linalg.norm(pts0[0] - A)),
                        float(np.linalg.norm(pts0[-1] - B))))
            else:
                _, pts2, keys2 = best
                if DEBUG:
                    DEBUG('plane %d arc %d-%d: turned, %d points, %.3f mm, ends %.4f mm off its vertices' % (
                        pi, ia, ib, len(pts2), length(pts2), best[0]))
            inner = [q for q in pts2 if min(np.linalg.norm(q - A), np.linalg.norm(q - B)) > 0.25 * med]
            poly = np.vstack([A] + inner + [B]) if inner else np.vstack([A, B])
            bad = _turns_ok(poly, med)
            if bad:
                return 'plane %d: a section arc has %s' % (pi, bad)
            out_arcs.append({'ends': (ia, ib), 'points': _thin(poly, 0.05 * med), 'keys': set(keys2),
                             'plane': pi})
        used |= set(pick)
    return _assemble(stl, tris, lp, P, out_arcs, med)


def _assemble(stl, tris, lp, P, out_arcs, med):
    """Pieces from arcs whose ends are border vertices: the arcs keep apart, the chord walk round the border gives
    the pieces, the triangles walled off by the arcs give each piece its part. A dict as plane_cut gives, or why
    not (a string)."""
    n = len(P)
    # the arcs keep apart
    from scipy.spatial import cKDTree
    for i in range(len(out_arcs)):
        ti = cKDTree(out_arcs[i]['points'])
        for j in range(i + 1, len(out_arcs)):
            dmin = ti.query(out_arcs[j]['points'])[0].min()
            if out_arcs[i]['keys'] & out_arcs[j]['keys'] or dmin < 0.5 * med:
                if DEBUG:
                    DEBUG('arcs %d %s and %d %s meet: %.4f mm apart, %d shared crossed edges' % (
                        i, out_arcs[i]['ends'], j, out_arcs[j]['ends'], float(dmin),
                        len(out_arcs[i]['keys'] & out_arcs[j]['keys'])))
                return 'two arcs meet'
    # the pieces: the chord walk round the disc (the arcs do not cross)
    partner = {}
    for k, a in enumerate(out_arcs):
        pa, pb = a['ends']
        partner[pa] = (k, pb, +1)
        partner[pb] = (k, pa, -1)
    cps = sorted(partner)

    def next_end(c):
        return cps[(cps.index(c) + 1) % len(cps)]
    faces, done = [], set()
    for c0 in cps:
        if c0 in done:
            continue
        steps, c = [], c0
        while True:
            done.add(c)
            q = next_end(c)
            steps.append(('ext', c, q))
            k, q2, sgn = partner[q]
            steps.append(('arc', k, sgn))
            c = q2
            if c == c0:
                break
            if len(steps) > 4 * len(cps):
                return 'the chord walk does not close'
        faces.append(steps)
    if len(faces) != len(out_arcs) + 1:
        return '%d pieces from %d arcs (arcs cross)' % (len(faces), len(out_arcs))
    # each piece's triangles: the part (walled by the arcs) holding the triangle nearest the middle of its longest
    # run of border
    walls = set().union(*[a['keys'] for a in out_arcs])
    parts = _flood_parts(stl, tris, walls)
    if len(parts) != len(faces):
        return '%d triangle parts for %d pieces' % (len(parts), len(faces))
    owner_part = {}
    for fi, steps in enumerate(faces):
        best = max((st for st in steps if st[0] == 'ext'), key=lambda st: (st[2] - st[1]) % n)
        a, b = best[1], best[2]
        span = (b - a) % n
        mid = P[(a + span // 2) % n] if span >= 2 else 0.5 * (P[a] + P[b])
        cands = [(float(np.min(np.linalg.norm(stl.centroids[tt] - mid, axis=1))), pi) for pi, tt in enumerate(parts)]
        owner_part[fi] = min(cands)[1]
    if len(set(owner_part.values())) != len(faces):
        return 'two pieces take one triangle part'
    tri_lists = [parts[owner_part[fi]] for fi in range(len(faces))]
    small = min(len(t) for t in tri_lists)
    if small < MIN_TRIS or small < MIN_SHARE * len(tris) / len(faces):
        return 'unbalanced pieces (%s triangles)' % [len(t) for t in tri_lists]
    return {'loop': lp, 'arcs': out_arcs, 'faces': faces, 'tris': tri_lists,
            'length': float(sum(np.linalg.norm(np.diff(a['points'], axis=0), axis=1).sum() for a in out_arcs))}


def _fit_order(cut):
    """Pieces in fitting order: the largest first, then always the largest piece next to one already fitted (so a
    piece of a chain meets at most one fitted piece when it is fitted)."""
    nf = len(cut['faces'])
    size = [len(t) for t in cut['tris']]
    nbr = {i: set() for i in range(nf)}
    by_arc = {}
    for fi, steps in enumerate(cut['faces']):
        for st in steps:
            if st[0] == 'arc':
                by_arc.setdefault(st[1], []).append(fi)
    for lst in by_arc.values():
        for a in lst:
            for b in lst:
                if a != b:
                    nbr[a].add(b)
    order = [max(range(nf), key=lambda i: size[i])]
    while len(order) < nf:
        front = {j for i in order for j in nbr[i]} - set(order)
        if not front:
            front = set(range(nf)) - set(order)
        order.append(max(front, key=lambda i: size[i]))
    return order


class PlaneMulti(MP.Multi):
    """A region cut by plane_cut, as a multipiece.Multi item (pieces in _fit_order)."""

    def __init__(self, part, reg, cut):
        self.part, self.ix, self.stl = part, part.ix, part.stl
        self.reg = reg
        self.cut = cut
        order = _fit_order(cut)
        self.faces = [cut['faces'][i] for i in order]
        self.pieces = [np.asarray(cut['tris'][i], int) for i in order]
        self.piece_of = {}

    def piece_triangles(self):
        return list(self.pieces)

    def segments(self):
        ix, stl, cut = self.ix, self.stl, self.cut
        lp = cut['loop']
        n = len(lp.vs) - 1
        ends = {p for a in cut['arcs'] for p in a['ends']}
        # the border's segments, split at the arcs' ends
        by_start = {}
        for sg in BD.segments_of(ix, [lp]):
            ks = [k for k in range(1, len(sg.edges)) if sg.positions[k] in ends]
            bounds = [0] + ks + [len(sg.edges)]
            for a, b in zip(bounds[:-1], bounds[1:]):
                g = BD.Segment(sg.loop_index, sg.positions[a:b], sg.vids[a:b + 1], sg.edges[a:b], sg.inner[a:b],
                               sg.outer)
                by_start[g.positions[0]] = g
        arc_pieces = {}
        steps_of = []
        for k, steps in enumerate(self.faces):
            lst = []
            for st in steps:
                if st[0] == 'arc':
                    arc_pieces.setdefault(st[1], []).append(k)
                    lst.append(st)
                    continue
                p, q, guard_n = st[1], st[2], 0
                while True:
                    g = by_start.get(p)
                    if g is None or guard_n > n:
                        raise FC.Refused('plane cut: the border does not split at the cut')
                    lst.append(('ext', g))
                    p = (g.positions[-1] + 1) % n
                    guard_n += 1
                    if p == q:
                        break
            steps_of.append(lst)
        if any(len(v) != 2 or v[0] == v[1] for v in arc_pieces.values()):
            raise FC.Refused('plane cut: an arc does not part two pieces')
        ext = [g for lst in steps_of for st, g in ((x[0], x[1]) for x in lst) if st == 'ext']
        for g in ext:
            g._pts = ix.point[g.vids]
        BD.classify(ix, ext)
        surfs = {d: RL.surface_of(ix, d) for d in {g.outer for g in ext}}
        owner = {}
        out = []
        for k, lst in enumerate(steps_of):
            new = []
            rid, prev = 0, None
            for st in lst:
                if st[0] == 'ext':
                    sg = st[1]
                    if prev is None or prev.outer != sg.outer or prev.vids[-1] != sg.vids[0] or \
                            getattr(prev, 'internal', False):
                        rid += 1
                    sg.run_id = rid
                    sg.loop_index = 1000 * k
                    got = BD.build_curves(ix, [sg], surfs, stl)
                    for g in got:
                        g._pts = ix.point[g.vids]
                        g.piece, g.internal = k, False
                        g.loop_index = 1000 * k
                        FC.align_on_d(ix, g)
                        g.curve0 = g.curve
                    new += got
                    prev = sg
                    continue
                _, ai, sgn = st
                arc = cut['arcs'][ai]
                other = [j for j in arc_pieces[ai] if j != k][0]
                pa, pb = arc['ends'] if sgn > 0 else arc['ends'][::-1]
                pts = arc['points'] if sgn > 0 else arc['points'][::-1]
                g = BD.Segment(1000 * k, [], [lp.vs[pa], lp.vs[pb]], [], [], -1 - other)
                g._pts = pts.copy()
                g.run_id, g.piece, g.internal, g.tangent = 10 ** 6 + ai, k, True, True
                if ai not in owner:
                    c = MP.internal_curve(pts)
                    m = max(8, int((c.t1 - c.t0) / 0.05))
                    samp = np.array([xyz(c.c3d.Value(float(t))) for t in np.linspace(c.t0, c.t1, m)])
                    dev = float(stl.to_mesh(samp).max())
                    if dev > MP.CUT_STL_TOL:
                        raise FC.Refused('plane cut: arc %d strays %.4f mm from the STL' % (ai, dev))
                    g.curve = g.curve0 = c
                    owner[ai] = g
                else:
                    tw = owner[ai]
                    g.curve = g.curve0 = MP.reversed_curve(tw.curve)
                    g.twin, tw.twin = tw, g
                new.append(g)
                prev = g
            out.append(new)
        return out


def split_edges(ix, splits):
    """The solid with border edges split where they cross planes, or at points: splits {edge index: [(point,
    normal) | (point,)]}. Each
    edge's curve is kept; its two faces are rebuilt on their own surfaces with the pieces. Returns (new shape,
    {old face index: rebuilt face}, VertexGuard of the edges' end vertices). Raises FC.Refused."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED
    import surgery as SG
    guard = FC.VertexGuard(ix)
    per_face = {}
    for e, planes in splits.items():
        edge = ix.edge(e)
        fs = list(ix.edge_faces[e])
        if len(fs) != 2 or fs[0] == fs[1]:
            raise FC.Refused('border edge %d is not between two faces' % e)
        if any(BRep_Tool.IsClosed_s(edge, ix.face(f)) for f in fs):
            raise FC.Refused('border edge %d is a seam' % e)
        c3d = BRep_Tool.Curve_s(edge, 0.0, 0.0)
        t0, t1 = BRep_Tool.Range_s(edge)
        ts = []
        for item in planes:
            if len(item) == 2 and np.ndim(item[1]) == 1 and len(item[1]) == 3 and np.ndim(item[0]) == 1:
                x0, nrm = item

                def g(t, x0=x0, nrm=nrm):
                    return float((xyz(c3d.Value(float(t))) - x0) @ nrm)
                a, b = t0, t1
                ga, gb = g(a), g(b)
                if ga * gb > 0:
                    raise FC.Refused('border edge %d does not cross a plane' % e)
                for _ in range(80):
                    m = 0.5 * (a + b)
                    gm = g(m)
                    if (gm <= 0) == (ga <= 0):
                        a, ga = m, gm
                    else:
                        b = m
                ts.append(0.5 * (a + b))
            else:
                from OCP.GeomAPI import GeomAPI_ProjectPointOnCurve
                from OCP.gp import gp_Pnt
                q = np.asarray(item[0], float)
                pr = GeomAPI_ProjectPointOnCurve(gp_Pnt(*map(float, q)), c3d, t0, t1)
                if pr.NbPoints() == 0:
                    raise FC.Refused('border edge %d: a split point has no foot' % e)
                ts.append(float(pr.LowerDistanceParameter()))
        ts = sorted(ts)
        params = [t0] + ts + [t1]
        if min(np.diff(params)) <= 1e-9 * max(1.0, abs(t1 - t0)):
            raise FC.Refused('border edge %d: two splits coincide' % e)
        a_v, b_v = (int(x) for x in ix.edge_ends[e])
        guard.save(a_v)
        guard.save(b_v)
        tol = float(ix.edge_tol[e])
        verts = [ix.vertex(a_v)] + [SG.make_vertex(xyz(c3d.Value(float(t))), tol) for t in ts] + [ix.vertex(b_v)]
        pcs = []
        for f in fs:
            hit = BRep_Tool.CurveOnSurface_s(edge, ix.face(f), 0.0, 0.0)
            pcs.append((ix.face(f), hit[0] if isinstance(hit, tuple) else hit))
        subs = [SG.make_edge(c3d, params[k], params[k + 1], verts[k], verts[k + 1], pcs)[0]
                for k in range(len(params) - 1)]

        def make(first_edge, v_from, subs=subs, a_v=a_v):
            if v_from == a_v:
                return [x.Oriented(TopAbs_FORWARD) for x in subs]
            return [x.Oriented(TopAbs_REVERSED) for x in reversed(subs)]
        for f in fs:
            per_face.setdefault(f, {})[frozenset([e])] = make
    replaced = {f: SG.retrim_face(ix, f, reps) for f, reps in per_face.items()}
    return SG.assemble(ix, set(), replaced, []), replaced, guard


def plain_segments(ix, reg):
    """The region's border segments as try_candidate takes them for a built item (points, no curves)."""
    loops, _ = RL.border_loops(ix, reg)
    segs = BD.segments_of(ix, loops)
    for sg in segs:
        sg._pts = ix.point[sg.vids]
        sg.curve0 = None
    return segs


def attempt(part, reg, tris, log=print, positions=None):
    """One multi-piece try on the part's current solid: the cut by halving (halving_cut; with positions given,
    parallel planes there instead, plane_cut), border edges split where cuts end away from vertices, the pieces
    built and checked by the part's try_candidate. Returns (kept, result dict); a refused item leaves the solid as
    it was (splits undone)."""
    ix, stl = part.ix, part.stl
    if positions is None:
        tries = [('halving %d' % k, lambda k=k: halving_cut(ix, stl, reg, tris, log, piece_tris=k),
                  lambda ix2, reg2, first: halving_cut(ix2, stl, reg2, tris, log, plan=first['plan'], splits_ok=False))
                 for k in (PIECE_TRIS, PIECE_TRIS // 2)]
    else:
        tries = [('%+.1f' % off,
                  lambda off=off: plane_cut(ix, stl, reg, tris, None, offsets=(off,), positions=positions,
                                            splits_ok=True),
                  lambda ix2, reg2, first, off=off: plane_cut(ix2, stl, reg2, tris, log, offsets=(off,),
                                                              positions=positions))
                 for off in OFFSETS]
    whys = []
    for label, first_cut, second_cut in tries:
        first = first_cut()
        if first is None:
            whys.append('%s: no cut' % label)
            continue
        shape0, ix0, guard, reg2 = part.shape, part.ix, None, reg
        new_shape = replaced = None
        if 'splits' in first:
            try:
                new_shape, replaced, guard = split_edges(ix, first['splits'])
            except FC.Refused as exc:
                whys.append('%s: %s' % (label, exc))
                continue

        def undo():
            part.shape, part.ix = shape0, ix0
            if guard is not None:
                guard.restore()
        try:
            if guard is not None:
                part.shape = new_shape
                part.ix = RL.BrepIndex(new_shape)
                reg2 = [part.ix.faces.FindIndex(replaced.get(f, ix.face(f))) - 1 for f in reg]
                cut = second_cut(part.ix, reg2, first)
            else:
                cut = first
            if cut is None or 'splits' in cut:
                undo()
                whys.append('%s: no cut after the splits' % label)
                continue
            multi = PlaneMulti(part, reg2, cut)
            sizes = [len(p) for p in multi.pieces]
            nsplit = sum(len(v) for v in first.get('splits', {}).values())
            log('  multi: %d pieces of %s triangles (%d cuts, %d border edges split)' % (
                len(sizes), sizes, len(cut['arcs']), nsplit))
            cand = {'kind': 'multi-%d' % len(sizes), 'build': lambda g: multi.build(g, log),
                    'fig': {'pieces': sizes, 'arcs': len(cut['arcs']), 'splits': nsplit, 'cut': label}}
            ok, res = part.try_candidate(reg2, tris, plain_segments(part.ix, reg2), cand)
        except Exception:
            undo()
            raise
        res['fig'] = cand['fig']
        if not ok:
            undo()
            if 'no surface fits' in res.get('why', '') and label != tries[-1][0]:
                whys.append('%s: %s' % (label, res['why']))
                continue                                # smaller pieces next
        return ok, res
    log('  multi: no cut (%s)' % '; '.join(whys))
    return False, {'kind': 'multi', 'why': 'no cut: ' + '; '.join(whys)}


TILT_DEG = 30.0          # a cut's plane tilted by up to this either way about two axes: the shortest arc wins
TILT_STEPS = 5
LOCAL_SHARE = 0.1        # the strip's direction at a cut: from the triangles a tenth of its length behind to those ahead
PIECE_TRIS = 200         # halving_cut halves pieces larger than this (then the real fits decide)
MAX_PLAN_DEPTH = 5       # halvings at most
MIN_SHARE_CUT = 0.15     # each side of one halving holds at least this share of the piece's triangles
END_GAP_EDGES = 1.0      # a cut's end keeps this many median STL edges from every other cut's end
END_GAP_MM = 0.3         # and this many mm


def _plan(stl, tris, lp, P, med, log=None, max_depth=None, piece_tris=None):
    """Cuts by halving: the region, then every piece over piece_tris triangles (up to max_depth), each at the median
    geodesic distance (over its STL edges) from one end of it (else shifted by up to a fifth), by the plane square
    to the strip there (local_cut: only that plane's arc through the spot). The arc must end on the region's border
    (never on an earlier cut). Returns [{'points', 'keys', 'crossings': [(border edge position, point on it)] * 2}]
    or why not."""
    max_depth = MAX_PLAN_DEPTH if max_depth is None else max_depth
    piece_tris = PIECE_TRIS if piece_tris is None else piece_tris
    n = len(P)
    tol = max(MATCH_EDGES * med, MATCH_MM)
    arcs = []

    def length(q):
        return float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum()) if len(q) > 1 else 0.0

    seg_a = P
    seg_ab = np.roll(P, -1, axis=0) - P
    seg_l2 = np.maximum((seg_ab * seg_ab).sum(axis=1), 1e-18)

    def on_border(q):
        """(border edge position, nearest point on it, distance) of a point."""
        t = np.clip(((q - seg_a) * seg_ab).sum(axis=1) / seg_l2, 0.0, 1.0)
        foot = seg_a + t[:, None] * seg_ab
        d = np.linalg.norm(foot - q, axis=1)
        i = int(np.argmin(d))
        return i, foot[i], float(d[i])

    def local_cut(T, dist, d_tri, d0):
        """The section arc through the piece at geodesic distance d0, by the plane square to the strip there (from
        the centroid of the triangles just behind d0 to that of those just ahead), or why not."""
        span = float(d_tri.max() - d_tri.min())
        w = max(LOCAL_SHARE * span, 3.0 * med)
        c = stl.centroids[T]
        a = stl.area2[T]
        behind = (d_tri >= d0 - w) & (d_tri < d0)
        ahead = (d_tri >= d0) & (d_tri <= d0 + w)
        if not behind.any() or not ahead.any():
            return 'no triangles round the cut'
        cb = (c[behind] * a[behind, None]).sum(axis=0) / a[behind].sum()
        ca = (c[ahead] * a[ahead, None]).sum(axis=0) / a[ahead].sum()
        nrm = ca - cb
        if np.linalg.norm(nrm) < 1e-9:
            return 'no direction at the cut'
        nrm /= np.linalg.norm(nrm)
        near = behind | ahead
        x0 = (c[near] * a[near, None]).sum(axis=0) / a[near].sum()
        # through the triangle at d0 (the window's centroid can sit off the surface on a bend)
        spot = stl.centroids[T[np.argmin(np.abs(d_tri - d0))]]
        # the plane tilted by up to TILT_DEG either way about two axes: the shortest arc through the spot that ends
        # on the border at both ends (square to the strip, whatever the triangles)
        u = np.cross(nrm, [1.0, 0.0, 0.0] if abs(nrm[0]) < 0.9 else [0.0, 1.0, 0.0])
        u /= np.linalg.norm(u)
        v = np.cross(nrm, u)
        best, why = None, 'no section arc through the spot'
        tilts = np.tan(np.radians(np.linspace(-TILT_DEG, TILT_DEG, TILT_STEPS)))
        for ta in tilts:
            for tb in tilts:
                nn = nrm + ta * u + tb * v
                nn /= np.linalg.norm(nn)
                sec, _ = _section_arcs(stl, T, spot, nn)
                if not sec:
                    continue
                sec = [q for q in sec if length(q[0]) >= CRUMB_EDGES * med]
                if not sec:
                    continue
                q = min(sec, key=lambda q: float(np.min(np.linalg.norm(q[0] - spot, axis=1))))
                if float(np.min(np.linalg.norm(q[0] - spot, axis=1))) > 2.0 * med:
                    continue
                if max(on_border(q[0][0])[2], on_border(q[0][-1])[2]) > tol:
                    why = 'the arcs through the spot end inside (on another cut)'
                    continue
                L = length(q[0])
                if best is None or L < best[0]:
                    best = (L, q)
        if best is None:
            return why
        return [best[1]]

    def cut_piece(T):
        dist, d_tri = _geodesic(stl, T)
        whys = []
        for off in OFFSETS:
            d0 = float(np.quantile(d_tri, 0.5 + off))
            sec = local_cut(T, dist, d_tri, d0)
            if isinstance(sec, str):
                whys.append('%+.1f: %s' % (off, sec))
                continue
            if len(sec) > MAX_ARCS:
                whys.append('%+.1f: %d section arcs' % (off, len(sec)))
                continue
            new, bad = [], None
            for pts, keys in sec:
                ends = []
                for q in (pts[0], pts[-1]):
                    i, X, dq = on_border(q)
                    if dq > tol:
                        bad = 'an arc ends %.3f mm from the border (on another cut)' % dq
                        break
                    ends.append((i, X))
                if bad:
                    break
                if ends[0][0] == ends[1][0]:
                    bad = 'an arc ends twice on one border edge'
                    break
                new.append({'points': pts, 'keys': set(keys), 'crossings': ends})
            if not bad:
                old_ends = [X for a in arcs for _, X in a['crossings']]
                new_ends = [X for a in new for _, X in a['crossings']]
                for i, X in enumerate(new_ends):
                    others = old_ends + new_ends[:i] + new_ends[i + 1:]
                    if others and min(float(np.linalg.norm(X - Y)) for Y in others) < max(END_GAP_EDGES * med,
                                                                                         END_GAP_MM):
                        bad = 'two cuts end close together on the border'
                        break
            if bad:
                whys.append('%+.1f: %s' % (off, bad))
                continue
            subs = _flood_parts(stl, T, set().union(*[a['keys'] for a in new]))
            if len(subs) != len(new) + 1:
                whys.append('%+.1f: %d parts for %d arcs' % (off, len(subs), len(new)))
                continue
            if min(len(x) for x in subs) < max(MIN_TRIS, MIN_SHARE_CUT * len(T)):
                whys.append('%+.1f: unbalanced %s' % (off, [len(x) for x in subs]))
                continue
            return new, subs
        return '; '.join(whys)

    def rec(T, depth, label):
        # halved while larger than piece_tris (patchfit's own fit, without the borders, is no guide here: it misses
        # 16-triangle pieces of the washer's blend that the real fit takes at 115)
        if depth > 0 and log:
            log('    piece %s: %d triangles' % (label, len(T)))
        if (depth > 0 and len(T) <= piece_tris) or depth >= max_depth or len(T) < 4 * MIN_TRIS:
            return
        got = cut_piece(T)
        if isinstance(got, str):
            if log:
                log('    piece %s: no cut (%s)' % (label, got))
            return
        new, subs = got
        if DEBUG:
            for a in new:
                DEBUG('    cut of piece %s: %d points, %.3f mm, ends %s and %s (border edges %d, %d) -> parts %s' % (
                    label, len(a['points']), length(a['points']), np.round(a['crossings'][0][1], 3).tolist(),
                    np.round(a['crossings'][1][1], 3).tolist(), a['crossings'][0][0], a['crossings'][1][0],
                    [len(x) for x in subs]))
        arcs.extend(new)
        for k, sub in enumerate(subs):
            rec(sub, depth + 1, label + str(k))
    rec(np.asarray(tris, int), 0, 'r')
    return arcs if arcs else 'the region cannot be cut'


def halving_cut(ix, stl, reg, tris, log=None, plan=None, splits_ok=True, piece_tris=None):
    """The cut by halving (_plan, unless a plan is given): {'splits': ..., 'plan'} where border edges must be split
    first (split_edges, then call again with the plan), else a dict as plane_cut gives (with 'plan'), or None."""
    def no(why):
        if log:
            log('  halving cut: ' + why)
        return None
    tris = np.asarray(tris, int)
    loops, pinched = RL.border_loops(ix, reg)
    if pinched or len(loops) != 1 or loops[0].vs[0] != loops[0].vs[-1]:
        return no('not one simple border loop')
    lp = loops[0]
    vs = list(lp.vs[:-1])
    P = ix.point[vs]
    V = stl.vertices[stl.triangles[tris]]
    med = float(np.median(np.linalg.norm(V[:, [1, 2, 0]] - V, axis=2)))
    if plan is None:
        plan = _plan(stl, tris, lp, P, med, log, piece_tris=piece_tris)
        if isinstance(plan, str):
            return no(plan)
    if splits_ok:
        splits = {}
        for arc in plan:
            for i, X in arc['crossings']:
                j = (i + 1) % len(vs)
                if min(float(np.linalg.norm(X - P[i])), float(np.linalg.norm(X - P[j]))) > SPLIT_MM:
                    splits.setdefault(int(lp.edges[i]), []).append((X,))
        if splits:
            return {'splits': splits, 'plan': plan}
    out_arcs = []
    for arc in plan:
        ends = []
        for _, X in arc['crossings']:
            d = np.linalg.norm(P - X, axis=1)
            k = int(np.argmin(d))
            if d[k] > max(2 * SPLIT_MM, 0.25 * med):        # (a split vertex sits on the edge's curve, X on its chord)
                return no('a cut end is %.4f mm from every border vertex' % float(d[k]))
            ends.append(k)
        if len(set(ends)) != 2:
            return no('a cut ends twice at one vertex')
        A, B = P[ends[0]], P[ends[1]]
        pts = arc['points']
        inner = [q for q in pts[1:-1] if min(np.linalg.norm(q - A), np.linalg.norm(q - B)) > 0.05 * med]
        poly = np.vstack([A] + inner + [B]) if inner else np.vstack([A, B])
        # (a path along the STL's edges zigzags: no turn test; its smooth curve is held to the STL instead)
        out_arcs.append({'ends': (ends[0], ends[1]), 'points': poly, 'keys': arc['keys'], 'plane': 0})
    if len({e for a in out_arcs for e in a['ends']}) != 2 * len(out_arcs):
        return no('two cuts end at one vertex')
    got = _assemble(stl, tris, lp, P, out_arcs, med)
    if isinstance(got, str):
        return no(got)
    got['plan'] = plan
    got['positions'] = []
    return got
