"""Replace one patch of facets by one face with exact borders.

The patch's boundary loop is split into runs (one per neighbouring face). Each run gets a border curve lying on its
neighbour's surface. The new face is built on those curves (free-form: four sides, curves as boundary rows) and every
neighbour is re-trimmed with the new edges. Raises PatchRefused with a reason when anything does not hold.
"""
import itertools
import math
import time

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED

from . import surgery as SG
from .curves import CURVE_TOL, Surf, arc_params, curve_on_surface, on_both, xyz
from .freeform import SideSurface, join_side, mean_value_embedding, piece_bspline
from .patchdata import PatchData

MOVE_TOL = 0.005         # mm: the most a junction vertex may move onto its neighbours' crossing
TANGENT_DEG = 6.0        # a run whose facets meet the neighbour under this (median) is a tangent border
OUTSIDE_MM = 0.003       # a boundary vertex this far from its border curve starts outside the fit
CREASE_DEG = 20.0


class PatchRefused(Exception):
    pass


def oriented_loop(index, region, loop):
    """The loop as (edge, from vertex, to vertex) in the direction the patch's own faces run along it."""
    e0, a, b = loop[0]
    fi = region.inner_face(e0)
    for wire in index.ordered_wires(fi):
        for ei, ori in wire:
            if ei == e0:
                start = SG.oriented_start_vertex(index, ei, ori)
                if start == a:
                    return loop
                return [(e, q, p) for e, p, q in reversed(loop)]
    raise PatchRefused('edge not found in its face')


def turning(points, normals, i):
    n = len(points)
    p0, p1, p2 = points[(i - 1) % n], points[i], points[(i + 1) % n]
    nn = normals[i]
    d1 = p1 - p0
    d2 = p2 - p1
    d1 = d1 - (d1 @ nn) * nn
    d2 = d2 - (d2 @ nn) * nn
    l1, l2 = np.linalg.norm(d1), np.linalg.norm(d2)
    if l1 < 1e-12 or l2 < 1e-12:
        return 0.0
    c = np.clip(d1 @ d2 / (l1 * l2), -1, 1)
    s = np.cross(d1, d2) @ nn / (l1 * l2)
    return math.degrees(math.atan2(s, c))


def windowed_turning(points, normals, window=None):
    """Turning angle at each loop vertex measured between points about `window` mm of arc length away on either
    side (so a small in-and-out notch of the STL's staircase cancels out while a real corner does not)."""
    n = len(points)
    seg = np.linalg.norm(np.roll(points, -1, axis=0) - points, axis=1)
    total = seg.sum()
    if window is None:
        window = min(max(total / 25.0, 0.15), 1.0)
    out = np.zeros(n)
    for i in range(n):
        # back
        acc, j = 0.0, i
        while acc < window and (i - j) < n - 1:
            j -= 1
            acc += seg[j % n]
        back = points[j % n]
        acc, k = 0.0, i
        while acc < window and (k - i) < n - 1:
            acc += seg[k % n]
            k += 1
        fwd = points[k % n]
        nn = normals[i]
        d1 = points[i] - back
        d2 = fwd - points[i]
        d1 = d1 - (d1 @ nn) * nn
        d2 = d2 - (d2 @ nn) * nn
        l1, l2 = np.linalg.norm(d1), np.linalg.norm(d2)
        if l1 < 1e-12 or l2 < 1e-12:
            continue
        c = np.clip(d1 @ d2 / (l1 * l2), -1, 1)
        s = np.cross(d1, d2) @ nn / (l1 * l2)
        out[i] = math.degrees(math.atan2(s, c))
    return out


def choose_corners(points, normals, junction, lengths, turns=None, bonus=None, min_frac=0.06):
    """Four loop positions: big left turns, junctions (more where a crease meets a tangent border), every side at
    least min_frac of the loop, opposite sides of similar length."""
    n = len(points)
    if n < 4:
        raise PatchRefused('loop too short')
    if turns is None:
        turns = windowed_turning(points, normals)
    score = np.array([min(max(turns[i], 0.0), 120.0) + (25.0 if junction[i] else 0.0)
                      + (0.0 if bonus is None else bonus[i]) for i in range(n)])
    cum = np.r_[0.0, np.cumsum(lengths)]
    total = cum[-1]
    min_side = min_frac * total
    cands = sorted(range(n), key=lambda i: -score[i])[:14]
    for q in range(12):
        cands.append(int(np.searchsorted(cum, total * q / 12.0, side='right') - 1) % n)
    cands = sorted(set(cands))
    best = None
    for relax in (1.0, 0.5, 0.0):
        for combo in itertools.combinations(cands, 4):
            a, b, c, d = combo
            if min(b - a, c - b, d - c, n - d + a) < 1:
                continue
            L = [cum[b] - cum[a], cum[c] - cum[b], cum[d] - cum[c], total - cum[d] + cum[a]]
            if min(L) < relax * min_side:
                continue
            bal = abs(L[0] - L[2]) / (L[0] + L[2] + 1e-12) + abs(L[1] - L[3]) / (L[1] + L[3] + 1e-12)
            val = score[list(combo)].sum() - 150.0 * bal
            if best is None or val > best[0]:
                best = (val, combo)
        if best is not None:
            break
    if best is None:
        raise PatchRefused('no corners')
    return list(best[1])


class FreeformPatch:
    def __init__(self, index, region, stl, log=print):
        self.index, self.region, self.stl, self.log = index, region, stl, log

    def build(self):
        idx, reg = self.index, self.region
        t_start = time.perf_counter()
        if len(reg.loops) != 1 or reg.pinched:
            raise PatchRefused('%d loops%s' % (len(reg.loops), ', pinched' if reg.pinched else ''))
        loop = oriented_loop(idx, reg, reg.loops[0])
        if loop[-1][2] != loop[0][1]:
            raise PatchRefused('open loop')
        pdata = PatchData(idx, reg, self.stl, snap=0.005)
        self.pdata = pdata
        loc = pdata.local
        nl = len(loop)
        lv = [a for _, a, _ in loop]                 # loop vertices (solid indices), lv[i] starts edge i
        nb = [reg.outer_face(e) for e, _, _ in loop]
        for f in set(nb):
            if f in reg.face_set:
                raise PatchRefused('neighbour inside')
        junction = [nb[i] != nb[i - 1] for i in range(nl)]
        # positions: junction vertices keep the solid's exact point; others use the STL's point
        pos = np.array([idx.point[v] if junction[i] else pdata.pts[loc[v]] for i, v in enumerate(lv)])
        normals = np.array([pdata.normals[loc[v]] for v in lv])
        surfs = {}
        for f in set(nb):
            s, _ = SG.face_surface(idx.face(f))
            surfs[f] = Surf(s, idx.face(f).Orientation() == TopAbs_REVERSED)
        # junctions: put each on the exact crossing of its two neighbours (the vertex object is kept; its point
        # moves there and its tolerance grows to cover the kept edges that end at it)
        worst = 0.0
        self.vertex_moves = []
        self.pinned = set()          # junctions left where they are: the neighbours do not meet there exactly
        for i in range(nl):
            if not junction[i]:
                continue
            gap = max(surfs[f].project(pos[i])[2] for f in (nb[i - 1], nb[i]))
            worst = max(worst, gap)
            if gap <= CURVE_TOL:
                continue
            r = on_both(surfs[nb[i - 1]], surfs[nb[i]], pos[i])
            moved = float(np.linalg.norm(r[0] - pos[i])) if r is not None else math.inf
            if r is None or r[3] > CURVE_TOL or moved > min(MOVE_TOL, 3 * gap):
                self.pinned.add(i)
                continue
            self.vertex_moves.append((lv[i], r[0], moved))
            pos[i] = r[0]
        self.junction_gap = worst
        self.pos_dbg = pos
        # runs: maximal stretches with one neighbour, as index ranges [i0, i1] of loop vertices (i1 = end vertex)
        starts = [i for i in range(nl) if junction[i]]
        if not starts:
            starts = [0]
        runs = []
        for k, i0 in enumerate(starts):
            i1 = starts[(k + 1) % len(starts)]
            if i1 <= i0:
                i1 += nl
            runs.append((i0, i1, nb[i0]))
        run_of = [None] * nl
        for ri, (i0, i1, f) in enumerate(runs):
            for i in range(i0, i1):
                run_of[i % nl] = ri
        self.run_of = run_of
        # border curves
        curves = []
        for i0, i1, f in runs:
            ids = [i % nl for i in range(i0, i1 + 1)]
            pts = pos[ids]
            cos, uv = curve_on_surface(surfs[f], pts, pin=(ids[0] in self.pinned, ids[-1] in self.pinned))
            t = arc_params(pts)
            curves.append(dict(curve=cos, t=t, ids=ids, face=f))
        self.curve_dev = max(c['curve'].dev for c in curves)
        # angles between the patch's facets and the neighbour along each run
        for c in curves:
            angs = []
            for i in c['ids'][:-1]:
                angs.append(reg.border_angle(loop[i][0]))
            c['angle'] = float(np.median(angs)) if angs else 0.0
            c['tangent'] = c['angle'] < TANGENT_DEG
        # corners
        lengths = np.linalg.norm(np.roll(pos, -1, axis=0) - pos, axis=1)
        corners = choose_corners(pos, normals, junction, lengths)
        self.corners = corners
        # pieces per side: walk the loop from corner to corner, cutting runs at corners
        where = {}                                   # loop position -> (curve index, t)
        for ci, c in enumerate(curves):
            for k, i in enumerate(c['ids']):
                where.setdefault(i, []).append((ci, c['t'][k]))
        sides = []
        for s in range(4):
            a, b = corners[s], corners[(s + 1) % 4]
            if b <= a:
                b += nl
            pieces = []
            i = a
            while i < b:
                # the curve that covers edge i -> i+1
                ci = self._curve_of_edge(curves, i % nl)
                c = curves[ci]
                # extend to the end of this curve or the side's end
                j = i
                while j < b and self._curve_of_edge(curves, j % nl) == ci:
                    j += 1
                t_a = self._t_at(c, i % nl, first=True)
                t_b = self._t_at(c, j % nl, first=False)
                pieces.append(dict(curve=ci, t0=t_a, t1=t_b, i0=i % nl, i1=j % nl))
                i = j
            sides.append(pieces)
        # each side as one B-spline on [0, 1]
        side_curves, side_bounds = [], []
        for pieces in sides:
            bs = [piece_bspline(curves[p['curve']]['curve'].c3d, p['t0'], p['t1']) for p in pieces]
            lens = [abs(p['t1'] - p['t0']) for p in pieces]
            sc, bounds = join_side(bs, lens)
            side_curves.append(sc)
            side_bounds.append(bounds)
        from OCP.Geom import Geom_BSplineCurve
        top = side_curves[2].Reversed()
        left = side_curves[3].Reversed()
        surf = SideSurface(side_curves[0], side_curves[1], top, left)
        self.surf = surf
        if surf.corner_gap > 1e-9:
            raise PatchRefused('side curves do not meet at the corners (%.2e)' % surf.corner_gap)
        # parameters of the patch's points: boundary from the sides, inside by mean-value embedding
        bnd_uv = {}
        for s, pieces in enumerate(sides):
            for p, (ua, ub) in zip(pieces, side_bounds[s]):
                c = curves[p['curve']]
                # every loop vertex covered by this piece
                i = p['i0']
                while True:
                    tv = self._t_at(c, i, first=(i == p['i0']))
                    frac = (tv - p['t0']) / (p['t1'] - p['t0']) if p['t1'] != p['t0'] else 0.0
                    sval = ua + frac * (ub - ua)
                    uvq = [(sval, 0.0), (1.0, sval), (1.0 - sval, 1.0), (0.0, 1.0 - sval)][s]
                    bnd_uv[loc[lv[i]]] = uvq
                    if i == p['i1']:
                        break
                    i = (i + 1) % nl
        uv = mean_value_embedding(pdata.pts, pdata.tris, bnd_uv)
        self.bnd_uv = bnd_uv
        self.curves = curves
        inside = np.array([k not in bnd_uv for k in range(len(pdata.pts))])
        # tangency samples
        tangent = []
        for s, pieces in enumerate(sides):
            name = ['bottom', 'right', 'top', 'left'][s]
            for p, (ua, ub) in zip(pieces, side_bounds[s]):
                c = curves[p['curve']]
                if not c['tangent']:
                    continue
                xs = np.linspace(ua, ub, 12)[1:-1]
                normals_s = []
                for x in xs:
                    frac = (x - ua) / (ub - ua)
                    t = p['t0'] + frac * (p['t1'] - p['t0'])
                    q = c['curve'].value(t)
                    sf = surfs[c['face']]
                    r = sf.project(q)
                    normals_s.append(sf.normal(r[0], r[1]))
                xs_side = xs if s in (0, 1) else 1.0 - xs
                tangent.append((name, xs_side, np.array(normals_s)))
        self.tangent = tangent
        # fit with parameter correction. Boundary vertices start on the boundary at their curve position, but only
        # those close to the border curve count at first: the STL's boundary zig-zags along triangle edges, and a
        # vertex on the neighbour's side of the smooth border belongs to the neighbour, not to this face.
        pts = pdata.pts
        start_xyz = surf.evaluate(uv)
        use = inside | (np.linalg.norm(start_xyz - pts, axis=1) < OUTSIDE_MM)
        for it in range(5):
            surf.fit(pts[use], uv[use], tangent=tangent)
            S = Surf(surf.geom())
            use_next = np.zeros(len(pts), bool)
            for k in range(len(pts)):
                r = S._newton(pts[k], tuple(np.clip(uv[k], 1e-9, 1 - 1e-9)))
                if r is None:
                    continue
                u, v = r[0], r[1]
                if -1e-9 <= u <= 1 + 1e-9 and -1e-9 <= v <= 1 + 1e-9:
                    uv[k] = (min(max(u, 0.0), 1.0), min(max(v, 0.0), 1.0))
                    use_next[k] = True
            use = use_next
        g = surf.geom()
        S = Surf(g)
        dist = np.full(len(pts), np.inf)
        for k in np.flatnonzero(use):
            dist[k] = S.project(pts[k], tuple(uv[k]))[2]
        # vertices off the face: their distance to the nearest neighbour's surface
        for k in np.flatnonzero(~use):
            dist[k] = min(sf.project(pts[k])[2] for sf in surfs.values())
        self.fit_dist = dist
        self.on_face = use
        self.uv = uv
        self.geom_surface = g
        # move the junction vertices (in place: every kept edge ending there shares them)
        for v, p, moved in self.vertex_moves:
            vx = idx.vertex(v)
            need = max(BRep_Tool.Tolerance_s(vx), moved * 1.01 + CURVE_TOL)
            SG.B.UpdateVertex(vx, SG.gp_Pnt(*map(float, p)), need)
        # build edges: one per piece, on the run's curve, with pcurves on the neighbour and on the new surface
        vert = {}
        for s, pieces in enumerate(sides):
            for p in pieces:
                for i in (p['i0'], p['i1']):
                    if i not in vert:
                        if junction[i]:
                            vert[i] = idx.vertex(lv[i])
                        else:
                            vert[i] = SG.make_vertex(curves[p['curve']]['curve'].value(self._t_at(curves[p['curve']], i, first=(i == p['i0']))))
        edges = []        # (side, piece, edge, deviation)
        face_edges = []
        for s, pieces in enumerate(sides):
            for p, (ua, ub) in zip(pieces, side_bounds[s]):
                c = curves[p['curve']]
                cos = c['curve']
                f = c['face']
                t0, t1 = p['t0'], p['t1']
                lo, hi = min(t0, t1), max(t0, t1)
                # pcurve on the new surface: line in (u, v) from the piece's start to its end, as functions of t
                def uv_at(x, s=s):
                    return [(x, 0.0), (1.0, x), (1.0 - x, 1.0), (0.0, 1.0 - x)][s]
                a_uv, b_uv = uv_at(ua), uv_at(ub)
                if t0 < t1:
                    pc = SG.line2d(a_uv, b_uv, t0, t1)
                    v_lo, v_hi = vert[p['i0']], vert[p['i1']]
                else:
                    pc = SG.line2d(b_uv, a_uv, t1, t0)
                    v_lo, v_hi = vert[p['i1']], vert[p['i0']]
                nb_pc = cos.pcurves[id(surfs[f])]
                e, dev = SG.make_edge(cos.c3d, lo, hi, v_lo, v_hi, [(idx.face(f), nb_pc), ((g, _identity()), pc)])
                edges.append(dict(side=s, piece=p, edge=e, dev=dev, forward=t0 < t1, face=f))
                face_edges.append(e.Oriented(TopAbs_FORWARD if t0 < t1 else TopAbs_REVERSED))
        self.edge_dev = max(x['dev'] for x in edges)
        new_face = SG.face_on(g, _identity(), [SG.wire_of(face_edges)], TopAbs_FORWARD)
        # re-trim each neighbour: its old run edges -> the new edges of the pieces on that run, in its own direction
        replaced = {}
        pos_of_edge = {loop[i][0]: i for i in range(nl)}
        by_face = {}
        for x in edges:
            by_face.setdefault(x['face'], []).append(x)
        for f, xs in by_face.items():
            # the old edges of the patch boundary that this face shares
            old_runs = {}
            for i in range(nl):
                if nb[i] == f:
                    old_runs.setdefault(run_of[i], []).append(loop[i][0])
            reps = {}
            for ri, old in old_runs.items():
                pieces_here = [x for x in xs if run_of[x['piece']['i0']] == ri]
                # in loop order (patch direction) the pieces go i0 -> i1; the neighbour runs the other way
                pieces_here.sort(key=lambda x: ((x['piece']['i0'] - runs[ri][0]) % nl))
                def make(first_edge, v_from, pieces_here=pieces_here):
                    i = pos_of_edge[first_edge]
                    along = v_from == lv[i]          # the face runs the old edge the way the patch does
                    seq = pieces_here if along else list(reversed(pieces_here))
                    out = []
                    for x in seq:
                        same = x['forward'] == along
                        out.append(x['edge'].Oriented(TopAbs_FORWARD if same else TopAbs_REVERSED))
                    return out
                reps[frozenset(old)] = make
            replaced[f] = SG.retrim_face(idx, f, reps)
        self.seconds = time.perf_counter() - t_start
        return new_face, replaced, set(reg.faces)

    @staticmethod
    def _curve_of_edge(curves, i):
        for ci, c in enumerate(curves):
            ids = c['ids']
            for k in range(len(ids) - 1):
                if ids[k] == i:
                    return ci
        raise PatchRefused('edge %d not on any curve' % i)

    @staticmethod
    def _t_at(c, i, first):
        ids = c['ids']
        hits = [k for k, x in enumerate(ids) if x == i]
        if not hits:
            raise PatchRefused('vertex not on curve')
        k = hits[0] if first or len(hits) == 1 else hits[-1]
        if not first and len(hits) > 1:
            k = hits[-1]
        return float(c['t'][k])


def _identity():
    from OCP.TopLoc import TopLoc_Location
    return TopLoc_Location()
