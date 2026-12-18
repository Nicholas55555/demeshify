"""Multi-piece items: a work item no single surface fits, cut into pieces that are fitted and replaced in one step.

Cuts are generic, not tied to features: the item's STL triangles are halved at the median of their centroids along
their longest principal axis, recursively (each half's connected parts become parts of their own), until patchfit's
own fit of a part passes (no border curves; the oracle) or MAX_DEPTH is reached. Facets follow their triangles
(majority). Parts under MIN_PART triangles join the neighbouring part they share most edges with.

Each cut between two pieces becomes one smooth 3D curve per segment (cut at windowed corners like any border), ends
on the cut's end vertices, within CUT_STL_TOL of the STL (else the segment is split at the worst vertex). Both
pieces' surfaces are fitted with the cut curves' samples as border points (no tangency rows: both sides are free),
so both hold them within a few um; the shared edge carries a pcurve on each (projection) and states the larger gap.
Borders against the item's neighbours are handled as for one face (curves on the neighbour, exact crossings at
creases). All faces are built, the neighbours re-trimmed and the solid checked once: the item is kept or refused as
a whole. A piece that needs a band (seam) refuses the item, for now.
"""
from __future__ import annotations

import math

import numpy as np
from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED
from OCP.TopLoc import TopLoc_Location

import borders as BD
import faces as FC
import patchfit as PF
import regionlib as RL
import surfaces as SF
import surgery as SG
from curves import CurveOnSurface, arc_params, bspline3d, lsq_spline, xyz

MAX_DEPTH = 3            # halvings at most (up to 8 parts before connected parts are split off)
MIN_PART = 12            # triangles: a smaller part joins a neighbour
MIN_FACETS = 100         # items this large are tried in pieces when no single surface fits
CUT_STL_TOL = 0.004      # mm: a cut curve stays this close to the STL, or its segment is split
CUT_SPAN = 0.6           # mm of cut per span of its curve
END_WEIGHT = 20.0        # a clean cut's cost per mm off the cutting plane, along it and at its two ends
MIN_SHARE = 0.2          # the smaller side of a clean cut holds at least this share of the facets
NEAR_BORDER = 0.02       # mm: a clean cut's inner vertices keep this far from the region's border


def components(stl, tris):
    tris = [int(t) for t in tris]
    edges = PF.edge_map(stl.triangles, tris)
    nb = {t: set() for t in tris}
    for ts in edges.values():
        for a in ts:
            for b in ts:
                if a != b:
                    nb[a].add(b)
    seen, out = set(), []
    for t in tris:
        if t in seen:
            continue
        stack, comp = [t], []
        seen.add(t)
        while stack:
            a = stack.pop()
            comp.append(a)
            for b in nb[a]:
                if b not in seen:
                    seen.add(b)
                    stack.append(b)
        out.append(comp)
    return out


def oracle(stl, tris):
    if len(tris) < MIN_PART:
        return True
    try:
        res = PF.fit_region(stl.vertices, stl.triangles, tris, None, margin=0.0, log=lambda *a: None)
    except Exception:                                    # noqa: BLE001
        return False
    return bool(res['ok'])


def cut(stl, tris, level=0, log=print):
    """[triangle lists]: the part, or its halves' parts, until each passes the oracle or MAX_DEPTH."""
    if level > 0 and oracle(stl, tris):
        return [list(tris)]
    if level >= MAX_DEPTH:
        return [list(tris)]
    c = stl.centroids[tris]
    q = c - c.mean(axis=0)
    _, _, vt = np.linalg.svd(q, full_matrices=False)
    x = q @ vt[0]
    m = np.median(x)
    out = []
    for half in (np.asarray(tris)[x <= m], np.asarray(tris)[x > m]):
        if len(half) == 0:
            continue
        for comp in components(stl, half):
            out += cut(stl, comp, level + 1, log)
    return out


def merge_small(stl, parts):
    parts = [list(p) for p in parts]
    while True:
        small = [k for k, p in enumerate(parts) if len(p) < MIN_PART]
        if not small or len(parts) == 1:
            return parts
        k = small[0]
        edge_owner = {}
        for j, p in enumerate(parts):
            for e, ts in PF.edge_map(stl.triangles, p).items():
                edge_owner.setdefault(e, set()).add(j)
        shared = {}
        for e, _ in PF.edge_map(stl.triangles, parts[k]).items():
            for j in edge_owner.get(e, ()):
                if j != k:
                    shared[j] = shared.get(j, 0) + 1
        if not shared:
            return parts                                 # an island: leave it (the item will likely refuse)
        j = max(shared, key=shared.get)
        parts[j] += parts[k]
        del parts[k]


def pieces_of_item(ix, stl, reg, tris, owner, log=print):
    """[facet lists] of the item's pieces (largest first), or None when the cut gives one piece."""
    parts = merge_small(stl, cut(stl, list(tris), 0, log))
    if len(parts) < 2:
        return None
    piece_of_tri = {t: k for k, p in enumerate(parts) for t in p}
    votes = {}
    for t, f in zip(tris, owner):
        votes.setdefault(int(f), {}).setdefault(piece_of_tri[int(t)], 0)
        votes[int(f)][piece_of_tri[int(t)]] += 1
    group = {f: max(v, key=v.get) for f, v in votes.items()}
    rs = set(reg)
    for _ in range(len(reg)):
        left = [f for f in reg if f not in group]
        if not left:
            break
        for f in left:
            nb = [group[g] for g in ix.face_neighbours(f) if g in rs and g in group]
            if nb:
                group[f] = max(set(nb), key=nb.count)
    out = {}
    for f in reg:
        out.setdefault(group.get(f, 0), []).append(f)
    pieces = sorted(out.values(), key=len, reverse=True)
    return pieces if len(pieces) > 1 else None


def clean_cut(ix, stl, facets, tris_of, debug=None):
    """Two facet sets from one, split by a clean cut: the shortest path of B-rep edges across the facets between the
    two border vertices nearest the plane through their centre square to their longest axis, weighted to keep near
    that plane, its inner vertices never on the border (so the cut meets the border only at its two ends, roughly
    square). None when no such cut splits them."""
    import heapq
    fs = set(facets)
    loops, pinched = RL.border_loops(ix, facets)
    if pinched or len(loops) != 1:
        return None
    lp = loops[0]
    border_v = set(lp.vs)
    c = ix.centre[list(facets)]
    o = c.mean(axis=0)
    _, _, vt = np.linalg.svd(c - o, full_matrices=False)
    axis = vt[0]

    def sd(v):
        return float((ix.point[v] - o) @ axis)
    # the border's two crossings of the plane: sign changes along the loop, the vertex nearer the plane at each
    crossings = []
    vs = lp.vs[:-1]
    for i in range(len(vs)):
        a, b = vs[i], vs[(i + 1) % len(vs)]
        if sd(a) * sd(b) <= 0:
            crossings.append(a if abs(sd(a)) <= abs(sd(b)) else b)
    crossings = list(dict.fromkeys(crossings))
    if len(crossings) < 2:
        return None
    # the two crossings farthest apart along the loop cut it into two sides
    pos = {v: i for i, v in enumerate(vs)}
    best = None
    for i in range(len(crossings)):
        for j in range(i + 1, len(crossings)):
            d = abs(pos[crossings[i]] - pos[crossings[j]])
            d = min(d, len(vs) - d)
            if best is None or d > best[0]:
                best = (d, crossings[i], crossings[j])
    _, A, Bv = best
    n_loop = len(vs)

    def loopdist(v, w):
        d = abs(pos[v] - pos[w])
        return min(d, n_loop - d)
    # the cut runs from A's half of the loop to B's half (the halves split half-way between A and B along the loop);
    # starting or ending away from the plane costs as much as running away from it, so it leaves near A and arrives
    # near B unless the facets force otherwise
    sources = {v for v in vs if loopdist(v, A) < loopdist(v, Bv)}
    sinks = {v for v in vs if loopdist(v, Bv) < loopdist(v, A)}
    if sources & sinks or A not in sources or Bv not in sinks:
        if debug:
            debug('clean_cut: ends overlap')
        return None
    # inner edges of the facet set (two of its facets on them) as a graph. The path's inner vertices keep NEAR_BORDER
    # from the border (rows of micron-wide sliver facets run along some borders: a cut inside one would run along the
    # border edge); its ends are border vertices, one on each half, or vertices near the border, which the path then
    # joins to the border by the shortest run of edges near it (a strip one triangle wide is cut by one inner edge)
    inner = {}
    verts = set()
    for f in facets:
        for e in ix.face_edges[f]:
            verts.update(int(x) for x in ix.edge_ends[e])
            if all(g in fs for g in ix.edge_faces[e]) and len(ix.edge_faces[e]) == 2:
                inner[e] = ix.edge_ends[e]
    bp = ix.point[list(lp.vs)]
    seg_a, seg_ab = bp[:-1], bp[1:] - bp[:-1]
    seg_l2 = np.maximum((seg_ab * seg_ab).sum(axis=1), 1e-18)

    def nearest_border(v):
        q = ix.point[v]
        t = np.clip(((q - seg_a) * seg_ab).sum(axis=1) / seg_l2, 0.0, 1.0)
        d = np.linalg.norm(seg_a + t[:, None] * seg_ab - q, axis=1)
        i = int(np.argmin(d))
        return float(d[i]), (vs[i] if t[i] < 0.5 else vs[(i + 1) % len(vs)])
    near_v = {}
    for v in verts - border_v:
        d, w = nearest_border(v)
        if d < NEAR_BORDER:
            near_v[v] = w               # its nearest border vertex: the half it belongs to
    src = sources | {v for v, w in near_v.items() if w in sources}
    snk = sinks | {v for v, w in near_v.items() if w in sinks}
    edge_rim = border_v | set(near_v)
    adj = {}
    for e, (a, b) in inner.items():
        a, b = int(a), int(b)
        mid = 0.5 * (ix.point[a] + ix.point[b])
        cost = ix.edge_length[e] * (1.0 + END_WEIGHT * abs(float((mid - o) @ axis)) / max(1e-6, ix.edge_length[e] + 0.05))
        for u, w in ((a, b), (b, a)):
            if u in edge_rim and u not in src:
                continue
            if w in edge_rim and w not in snk:
                continue
            adj.setdefault(u, []).append((w, e, cost))
    dist, prev = {}, {}
    heap = []
    for v in src:
        dist[v] = END_WEIGHT * abs(sd(v))
        heapq.heappush(heap, (dist[v], v))
    end = None
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist.get(u, np.inf):
            continue
        if u in snk and u in prev:
            end = u
            break
        for w, e, cost in adj.get(u, ()):
            if u in edge_rim and w in edge_rim and not (u in src and w in snk):
                continue
            nd = d + cost + (END_WEIGHT * abs(sd(w)) if w in snk else 0.0)
            if nd < dist.get(w, np.inf):
                dist[w], prev[w] = nd, (u, e)
                heapq.heappush(heap, (nd, w))
    if end is None:
        if debug:
            debug('clean_cut: no path; sources %s sinks %s reached %d of %d graph vertices'
                  % (len(src), len(snk), len(dist), len(adj)))
        return None
    cut_edges, v = set(), end
    while v in prev:
        u, e = prev[v]
        cut_edges.add(e)
        v = u
    start = v
    # a path end near the border is joined to a border vertex of its half through vertices near the border
    rim_adj = {}
    for e, (a, b) in inner.items():
        a, b = int(a), int(b)
        if a in edge_rim and b in edge_rim:
            rim_adj.setdefault(a, []).append((b, e))
            rim_adj.setdefault(b, []).append((a, e))
    for v0, half in ((start, sources), (end, sinks)):
        if v0 in border_v:
            continue
        dd, pv, hp, reach = {v0: 0.0}, {}, [(0.0, v0)], None
        while hp:
            d, u = heapq.heappop(hp)
            if d > dd.get(u, np.inf):
                continue
            if u in border_v:
                if u in half:
                    reach = u
                    break
                continue
            for w, e in rim_adj.get(u, ()):
                nd = d + float(ix.edge_length[e])
                if nd < dd.get(w, np.inf):
                    dd[w], pv[w] = nd, (u, e)
                    heapq.heappush(hp, (nd, w))
        if reach is None:
            if debug:
                debug('clean_cut: a path end near the border reaches no border vertex of its half')
            return None
        u = reach
        while u in pv:
            w, e = pv[u]
            cut_edges.add(e)
            u = w
    # flood the facets without crossing the cut
    side = {}
    for start in facets:
        if start in side:
            continue
        k = len(set(side.values()))
        stack = [start]
        side[start] = k
        while stack:
            f = stack.pop()
            for e in ix.face_edges[f]:
                if e in cut_edges or e not in inner:
                    continue
                for g in ix.edge_faces[e]:
                    if g in fs and g not in side:
                        side[g] = k
                        stack.append(g)
    groups = {}
    for f, k in side.items():
        groups.setdefault(k, []).append(f)
    if len(groups) != 2:
        if debug:
            debug('clean_cut: %d groups %s; cut %s' % (len(groups), [len(g) for g in groups.values()], sorted(cut_edges)))
        return None
    halves = sorted(groups.values(), key=len, reverse=True)
    if len(halves[1]) < MIN_SHARE * len(facets):
        if debug:
            debug('clean_cut: unbalanced %s' % [len(h) for h in halves])
        return None
    return halves


def clean_pieces(ix, stl, reg, tris, owner, log=print):
    """[facet lists] by clean cuts, recursively, until each piece passes the oracle or MAX_DEPTH; None when the
    first cut cannot be made."""
    tri_of = {}
    for t, f in zip(tris, owner):
        tri_of.setdefault(int(f), []).append(int(t))

    def tris_of(fs):
        return [t for f in fs for t in tri_of.get(f, [])]

    def rec(fs, level):
        if level > 0 and oracle(stl, tris_of(fs)):
            return [fs]
        if level >= MAX_DEPTH:
            return [fs]
        halves = clean_cut(ix, stl, fs, tris_of)
        if halves is None:
            return [fs]
        out = []
        for h in halves:
            out += rec(h, level + 1)
        return out
    pieces = rec(list(reg), 0)
    return pieces if len(pieces) > 1 else None


def internal_curve(pts):
    """Smooth 3D curve through a cut's vertices, ends pinned, parameter ~ arc length."""
    t = arc_params(pts)
    spans = max(1, min(int(round(t[-1] / CUT_SPAN)), max(1, (len(pts) - 1) // 3)))
    knots, c, k = lsq_spline(t, pts, spans, degree=3, ends=(pts[0], pts[-1]))
    c3d = bspline3d(c, knots, k)
    return CurveOnSurface(c3d, float(t[0]), float(t[-1]), {}, 0.0)


def reversed_curve(c):
    r = c.c3d.Reversed()
    return CurveOnSurface(r, c.t0, c.t1, {}, c.dev)


class Multi:
    """The construction of one multi-piece item on the current solid."""

    def __init__(self, part, reg, pieces):
        self.part, self.ix, self.stl = part, part.ix, part.stl
        self.reg, self.pieces = reg, pieces
        self.piece_of = {f: k for k, p in enumerate(pieces) for f in p}

    def segments(self):
        """Per piece: its segments in loop order; internal ones (against another piece) shared, reversed on the
        piece with the higher index. Raises FC.Refused."""
        ix, stl = self.ix, self.stl
        per_piece = []
        for k, pf in enumerate(self.pieces):
            loops, pinched = RL.border_loops(ix, pf)
            if pinched or any(lp.vs[-1] != lp.vs[0] for lp in loops):
                raise FC.Refused('piece %d: border loop pinched or open' % k)
            for lp in loops:
                lp.outer = [(-1 - self.piece_of[o]) if o in self.piece_of else o for o in lp.outer]
            segs = BD.segments_of(ix, loops)
            rid, prev = 0, None
            for sg in segs:
                if prev is None or prev.loop_index != sg.loop_index or prev.outer != sg.outer or \
                        prev.vids[-1] != sg.vids[0]:
                    rid += 1
                sg.run_id = rid
                sg.loop_index = 1000 * k + sg.loop_index      # loop ids unique across pieces (re-trims group by them)
                sg.piece = k
                sg.internal = sg.outer < 0
                sg._pts = ix.point[sg.vids]
                prev = sg
            per_piece.append(segs)
        # external segments: classified, curves on their neighbours (as for one face)
        surfs = {}
        for segs in per_piece:
            ext = [sg for sg in segs if not sg.internal]
            BD.classify(ix, ext)
            for d in {sg.outer for sg in ext}:
                surfs[d] = RL.surface_of(ix, d)
        out = []
        shared = {}                                         # frozenset(old edges) -> segments of the lower piece
        for k, segs in enumerate(per_piece):
            new = []
            i = 0
            while i < len(segs):
                sg = segs[i]
                if not sg.internal:
                    got = BD.build_curves(ix, [sg], surfs, stl)
                    for g in got:
                        g._pts = ix.point[g.vids]
                        g.piece, g.internal = k, False
                        FC.align_on_d(ix, g)
                        g.curve0 = g.curve
                    new += got
                    i += 1
                    continue
                j = -1 - sg.outer
                # the whole run against piece j (consecutive segments of this loop)
                run = [sg]
                while i + len(run) < len(segs) and segs[i + len(run)].internal and \
                        segs[i + len(run)].outer == sg.outer and segs[i + len(run)].loop_index == sg.loop_index \
                        and segs[i + len(run) - 1].vids[-1] == segs[i + len(run)].vids[0]:
                    run.append(segs[i + len(run)])
                key = frozenset(e for g in run for e in g.edges)
                if j > k:
                    pieces_here = self._cut_segments(run, k)
                    shared[key] = pieces_here
                    new += pieces_here
                else:
                    if key not in shared:
                        raise FC.Refused('a cut between pieces %d and %d is not walked by both' % (j, k))
                    for g in reversed(shared[key]):
                        r = BD.Segment(sg.loop_index, list(reversed(g.positions)), list(reversed(g.vids)),
                                       list(reversed(g.edges)), list(reversed(g.inner)), sg.outer)
                        r.run_id, r.piece, r.internal, r.tangent = sg.run_id, k, True, True
                        r._pts = ix.point[r.vids]
                        r.curve = reversed_curve(g.curve)
                        r.curve0 = r.curve
                        r.twin = g
                        g.twin = r
                        new.append(r)
                i += len(run)
            out.append(new)
        return out

    def _cut_segments(self, run, k):
        """The run's segments (corners as for a border), each with a smooth 3D curve within CUT_STL_TOL of the STL
        (else split at the worst vertex)."""
        ix, stl = self.ix, self.stl
        pts = np.vstack([run[0]._pts] + [g._pts[1:] for g in run[1:]])
        vids = run[0].vids + [v for g in run[1:] for v in g.vids[1:]]
        edges = [e for g in run for e in g.edges]
        inner = [f for g in run for f in g.inner]
        cuts = BD.corner_cuts(pts, vids[0] == vids[-1])
        bounds = [0] + cuts + [len(edges)]
        todo = []
        for a, b in zip(bounds[:-1], bounds[1:]):
            g = BD.Segment(run[0].loop_index, list(range(a, b)), vids[a:b + 1], edges[a:b], inner[a:b], run[0].outer)
            todo.append(g)
        out = []
        while todo:
            g = todo.pop(0)
            g._pts = ix.point[g.vids]
            c = internal_curve(g._pts)
            n = max(4, int(math.ceil((c.t1 - c.t0) / 0.1)))
            samp = np.array([xyz(c.c3d.Value(float(t))) for t in np.linspace(c.t0, c.t1, n + 1)])
            d = stl.to_mesh(samp)
            if d.max() > CUT_STL_TOL and len(g.edges) > 1:
                worst = samp[int(np.argmax(d))]
                kk = 1 + int(np.argmin(np.linalg.norm(g._pts[1:-1] - worst, axis=1)))
                a = BD.Segment(g.loop_index, g.positions[:kk], g.vids[:kk + 1], g.edges[:kk], g.inner[:kk], g.outer)
                b = BD.Segment(g.loop_index, g.positions[kk:], g.vids[kk:], g.edges[kk:], g.inner[kk:], g.outer)
                todo[0:0] = [a, b]
                continue
            g.curve, g.curve0 = c, c
            g.run_id, g.piece, g.internal, g.tangent = run[0].run_id, k, True, True
            out.append(g)
        return out

    def piece_triangles(self):
        """STL triangles per piece: those of its facets."""
        tris_all, owner_all, _ = RL.region_triangles(self.ix, self.stl, self.reg)
        out = []
        for pf in self.pieces:
            fs = set(pf)
            out.append(np.array([t for t, f in zip(tris_all, owner_all) if int(f) in fs], int))
        return out

    def build(self, guard, log=print):
        """Fit every piece, build every face, re-trim the neighbours. Returns (faces, re-trimmed, segments, figures).
        Raises FC.Refused."""
        ix, stl = self.ix, self.stl
        per_piece = self.segments()
        piece_tris = self.piece_triangles()
        from curves import Surf, curve_on_surface
        geoms, senses, kinds, surfs = [], [], [], []
        for k, segs in enumerate(per_piece):
            if len(piece_tris[k]) < 3:
                raise FC.Refused('piece %d has no STL triangles' % k)
            cands = []
            # a piece bordering an earlier one must hold the cut on that piece's surface, tangentially: only the fitted
            # kind takes the cut curve and its tangency rows (an analytic fit ignores them, and two near-equal
            # surfaces fitted apart cross beside their shared edge)
            if not any(sg.internal and sg.twin.piece < k for sg in segs):
                try:
                    cands = SF.analytic_candidates(stl, piece_tris[k], log=lambda *a: None)
                except Exception:                        # noqa: BLE001
                    cands = []
            if not cands:
                cands = SF.fitted_candidates(stl, piece_tris[k], segs, log=lambda *a: None)
            if not cands:
                raise FC.Refused('piece %d of %d (%d facets): no surface fits' % (k, len(per_piece),
                                                                                 len(self.pieces[k])))
            geoms.append(cands[0]['geom'])
            senses.append(cands[0]['sense'])
            kinds.append(cands[0]['kind'])
            surfs.append(Surf(cands[0]['geom']))
            log('    piece %d (%d facets): %s' % (k, len(self.pieces[k]), cands[0]['kind']))
            # its cuts to later pieces now lie on its surface (exact), and the later pieces fit to them tangentially:
            # two pieces fitted apart would cross each other beside a curve that lies on neither
            for sg in segs:
                if not sg.internal or sg.twin.piece < k:
                    continue
                spans = max(1, min(int(round((sg.curve.t1 - sg.curve.t0) / CUT_SPAN)), max(1, (len(sg._pts) - 1) // 3)))
                c, _ = curve_on_surface(surfs[k], sg._pts, spans=spans, pin=(True, True))
                sg.curve = sg.curve0 = c
                sg.exact_c2d = c.pcurves[id(surfs[k])]
                tw = sg.twin
                tw.curve = tw.curve0 = reversed_curve(c)
                tw.surf_d = surfs[k]
        # pcurves on every piece's surface (internal segments: projections of the shared curve)
        surf_of = []
        for k, segs in enumerate(per_piece):
            for sg in segs:
                sg.curve = sg.curve0
            S, _ = pcurves_on_piece(ix, geoms[k], segs)
            surf_of.append(S)
            areas = []
            for lp in _loops(segs):
                info = FC.chain(S, lp if senses[k] > 0 else list(reversed(lp)), senses[k] < 0)
                if info[0] or info[1]:
                    raise FC.Refused('piece %d wraps round its surface (a band): not yet in pieces' % k)
                if info[2] > 1e-9:
                    raise FC.Refused('piece %d: pcurves do not join' % k)
                areas.append(info[3])
            outer = int(np.argmax(np.abs(areas)))
            if areas[outer] <= 0 or any(a >= 0 for i, a in enumerate(areas) if i != outer):
                raise FC.Refused('piece %d: loops turn the wrong way on its surface (%s)' % (
                    k, [round(a, 4) for a in areas]))
        # edges: external with pcurves on D and the piece; internal once, with a pcurve on each of its two pieces
        loc = TopLoc_Location()
        face_d = {}
        for segs in per_piece:
            for sg in segs:
                if not sg.internal:
                    face_d[sg.outer] = ix.face(sg.outer)
        for k, segs in enumerate(per_piece):
            for sg in segs:
                if getattr(sg, 'edge_done', False):
                    continue
                guard.save(sg.start)
                guard.save(sg.end)
                va, vb = ix.vertex(sg.start), ix.vertex(sg.end)
                c = sg.curve
                if not sg.internal:
                    e, dev = SG.make_edge(c.c3d, c.t0, c.t1, va, vb,
                                          [(face_d[sg.outer], sg.c2d_d), ((geoms[k], loc), sg.c2d_s)])
                    sg.edge, sg.dev, sg.along = e, dev, True
                    sg.pieces = [e]
                else:
                    tw = sg.twin
                    other = tw.piece
                    # the twin's pcurve runs the other way along the same curve: reversed into this curve's parameter
                    pc_other = tw.c2d_s.Reversed()
                    e, dev = SG.make_edge(c.c3d, c.t0, c.t1, va, vb,
                                          [((geoms[k], loc), sg.c2d_s), ((geoms[other], loc), pc_other)])
                    sg.edge, sg.dev, sg.along = e, dev, True
                    tw.edge, tw.dev, tw.along = e, dev, False
                    tw.edge_done = True
                sg.edge_done = True
        faces_new = []
        for k, segs in enumerate(per_piece):
            flip = senses[k] < 0
            wires = []
            for lp in _loops(segs):
                seq = list(reversed(lp)) if flip else lp
                wires.append(SG.wire_of([sg.edge.Oriented(TopAbs_FORWARD if (sg.along != flip) else TopAbs_REVERSED)
                                         for sg in seq]))
            face = SG.face_on(geoms[k], loc, wires, TopAbs_REVERSED if flip else TopAbs_FORWARD)
            from OCP.BRepCheck import BRepCheck_Analyzer
            if not BRepCheck_Analyzer(face).IsValid():
                raise FC.Refused('piece %d: new face invalid' % k)
            faces_new.append(face)
        ext = [sg for segs in per_piece for sg in segs if not sg.internal]
        retrimmed = FC.retrim_neighbours(ix, ext)
        all_segs = [sg for segs in per_piece for sg in segs]
        figs = {'pieces': [len(p) for p in self.pieces], 'kinds': kinds,
                'internal_segments': sum(1 for sg in all_segs if sg.internal and sg.along),
                'edge_dev_internal_max': max([sg.dev for sg in all_segs if sg.internal] + [0.0])}
        return faces_new, retrimmed, all_segs, figs


def _loops(segs):
    by = {}
    for sg in segs:
        by.setdefault(sg.loop_index, []).append(sg)
    return list(by.values())


def pcurves_on_piece(ix, geom, segs):
    """faces.pcurves_on_s for a piece: internal segments are projected (no neighbour, no crossing, no D pcurve)."""
    from curves import Surf, pcurve_of
    S = Surf(geom)
    ext = [sg for sg in segs if not sg.internal]
    if ext:
        S2, feet = FC.pcurves_on_s(ix, geom, ext)
    for sg in segs:
        if not sg.internal:
            continue
        c = sg.curve
        if getattr(sg, 'exact_c2d', None) is not None:
            sg.c2d_s = sg.exact_c2d                      # the cut lies on this piece's surface
        else:
            sg.c2d_s, _, _ = pcurve_of(S, c.c3d, c.t0, c.t1)
        a, b = FC._ends2d(sg.c2d_s, c.t0, c.t1)
        ends = []
        for vid, guess in ((sg.start, a), (sg.end, b)):
            r = S.project(ix.point[vid], tuple(guess))
            if r is None:
                raise FC.Refused('a cut vertex has no foot on a piece')
            ends.append(np.array(r[:2]))
        sg.c2d_s = FC.snapped(sg.c2d_s, ends[0], ends[1])
    return S, None
