"""Border segments of a facet region and their exact curves on the neighbouring faces.

A run (a stretch of a border loop against one outside face D) is cut into segments at real corners: where the
border turns by more than CORNER_DEG measured over a window (a staircase border's zigzags, which 0.6.1 leaves where
it gave tangent triangles to D or to the facets, cancel out over the window and are smoothed away). A closed run is
cut in two at least, so no new edge is closed.

Each segment gets one curve lying on D's own surface (pcurve fitted in D's parameters through the projections of the
segment's vertices; the 3D curve is D's image of it, within 1e-7 mm), its ends pinned to the segment's end vertices,
which stay where 0.6.1 put them (shared with the faces that meet there). D is later re-trimmed along it.
"""
from __future__ import annotations

import math

import numpy as np

import regionlib as RL
from curves import CurveOnSurface, Surf, curve_on_surface, xyz  # noqa: F401

CORNER_DEG = 40.0          # windowed turn that makes a segment end
TANGENT_DEG = 15.0         # a segment whose facets meet D under this (median) is tangent to D
CREASE_SPAN = 0.4          # mm of border per pcurve span along a crease
TANGENT_SPAN = 1.0         # ... along a tangent border (smoother: staircases there are not design)


class Segment:
    def __init__(self, loop_index, positions, vids, edges, inner, outer):
        self.loop_index = loop_index
        self.positions = positions      # positions in the loop of its edges
        self.vids = vids                # vertex indices, len(edges) + 1, walked in the loop's direction
        self.edges = edges              # old edge indices
        self.inner = inner              # facet of each edge
        self.outer = outer              # the outside face D
        self.tangent = False
        self.angle = float('nan')
        self.curve = None               # CurveOnSurface on D
        self.surf_d = None              # Surf of D
        self.edge = None                # the new TopoDS_Edge
        self.dev = None

    @property
    def start(self):
        return self.vids[0]

    @property
    def end(self):
        return self.vids[-1]


def _point_at(s, pts, x, closed, length):
    if closed:
        x = x % length
    else:
        x = min(max(x, 0.0), s[-1])
    k = int(np.clip(np.searchsorted(s, x, side='right') - 1, 0, len(s) - 2))
    f = (x - s[k]) / max(s[k + 1] - s[k], 1e-15)
    return pts[k] + f * (pts[k + 1] - pts[k])


def corner_cuts(pts, closed, corner_deg=CORNER_DEG):
    """Indices of inner points (or any point of a closed polyline, the last repeating the first) where the polyline
    turns by more than corner_deg over a window of three median edge lengths (0.3 to 2 mm)."""
    d = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    s = np.r_[0.0, np.cumsum(d)]
    length = s[-1]
    if len(d) == 0 or length <= 0:
        return []
    w = float(np.clip(3 * np.median(d), 0.3, 2.0))
    if not closed:
        w = min(w, 0.5 * length)
    idx = range(len(pts) - 1) if closed else range(1, len(pts) - 1)
    cand = []
    for i in idx:
        p = pts[i]
        back = _point_at(s, pts, s[i] - w, closed, length)
        fwd = _point_at(s, pts, s[i] + w, closed, length)
        a, b = p - back, fwd - p
        na, nb = np.linalg.norm(a), np.linalg.norm(b)
        if na < 1e-12 or nb < 1e-12:
            continue
        ang = math.degrees(math.acos(float(np.clip(a @ b / (na * nb), -1, 1))))
        if ang > corner_deg:
            cand.append((ang, i))
    # strongest first, none within the window of a stronger one
    cand.sort(reverse=True)
    cuts = []
    for ang, i in cand:
        if all(_gap(s, i, j, closed, length) > w for j in cuts):
            cuts.append(i)
    return sorted(cuts)


def _gap(s, i, j, closed, length):
    g = abs(s[i] - s[j])
    return min(g, length - g) if closed else g


def segments_of(ix, loops):
    """Segments of every run of every loop, in loop order."""
    out = []
    for li, lp in enumerate(loops):
        for outer, pos in RL.loop_runs(lp):
            vids = [lp.vs[k] for k in pos] + [lp.vs[pos[-1] + 1]]     # vs[-1] repeats vs[0]
            pts = ix.point[vids]
            closed = vids[0] == vids[-1]
            cuts = corner_cuts(pts, closed)
            if closed:
                if not cuts:
                    cuts = [0]
                if len(cuts) == 1:
                    # the point farthest along the loop from the cut
                    d = np.linalg.norm(np.diff(pts, axis=0), axis=1)
                    s = np.r_[0.0, np.cumsum(d)]
                    target = (s[cuts[0]] + s[-1] / 2) % s[-1]
                    far = int(np.argmin(np.abs(s[:-1] - target)))
                    if far == cuts[0]:
                        far = (cuts[0] + len(pos) // 2) % len(pos)
                    cuts = sorted({cuts[0], far})
                bounds = cuts + [cuts[0] + len(pos)]
            else:
                bounds = [0] + cuts + [len(pos)]
            for a, b in zip(bounds[:-1], bounds[1:]):
                ks = [(a + j) % len(pos) for j in range(b - a)]
                sp = [pos[k] for k in ks]
                sv = [lp.vs[p] for p in sp] + [lp.vs[sp[-1] + 1]]
                out.append(Segment(li, sp, sv, [lp.edges[p] for p in sp], [lp.inner[p] for p in sp], outer))
    return out


def classify(ix, segs):
    for sg in segs:
        angs = [RL.border_angle(ix, f, sg.outer, sg.vids[k], sg.vids[k + 1]) for k, f in enumerate(sg.inner)]
        sg.angle = float(np.nanmedian(angs)) if angs else float('nan')
        sg.tangent = bool(sg.angle < TANGENT_DEG)


CURVE_STL_TOL = 0.004     # mm: a border curve stays this close to the STL, or its segment is split
CURVE_STEP = 0.1          # mm between the points it is checked at


def _curve_for(ix, sg, s):
    pts = ix.point[sg.vids]
    length = float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum())
    span = TANGENT_SPAN if sg.tangent else CREASE_SPAN
    spans = max(1, min(int(round(length / span)), max(1, (len(pts) - 1) // 3)))
    curve, _ = curve_on_surface(s, pts, spans=spans, pin=(True, True))
    return curve


def _split(sg, k):
    """Two segments from one, cut at its k-th vertex (0 < k < len(edges))."""
    a = Segment(sg.loop_index, sg.positions[:k], sg.vids[:k + 1], sg.edges[:k], sg.inner[:k], sg.outer)
    b = Segment(sg.loop_index, sg.positions[k:], sg.vids[k:], sg.edges[k:], sg.inner[k:], sg.outer)
    for x in (a, b):
        x.tangent, x.angle = sg.tangent, sg.angle
        x.run_id = getattr(sg, 'run_id', None)
    return a, b


def build_curves(ix, segs, surfs, stl=None):
    """Each segment's curve on its D (surfs: {face: Surf}). With the STL, a tangent segment's curve straying more than
    CURVE_STL_TOL from it is not taken: its segment is cut at the inner vertex nearest the worst point and both halves
    are drawn again (a one-edge segment keeps its curve). A crease segment's curve here only seeds its final curve,
    the crossing of the new surface with D (faces.crease_curves), which runs off the STL's chords by their sag. Returns the (possibly longer) list of segments, in loop order.
    Raises RuntimeError when a projection fails."""
    out = []
    todo = list(segs)
    while todo:
        sg = todo.pop(0)
        s = surfs[sg.outer]
        curve = _curve_for(ix, sg, s)
        if stl is not None and len(sg.edges) > 1 and sg.tangent:
            n = max(4, int(math.ceil((curve.t1 - curve.t0) / CURVE_STEP)))
            ts = np.linspace(curve.t0, curve.t1, n + 1)
            pts = np.array([xyz(curve.c3d.Value(float(t))) for t in ts])
            d = stl.to_mesh(pts)
            if d.max() > CURVE_STL_TOL:
                worst = pts[int(np.argmax(d))]
                inner = ix.point[sg.vids[1:-1]]
                k = 1 + int(np.argmin(np.linalg.norm(inner - worst, axis=1)))
                a, b = _split(sg, k)
                todo[0:0] = [a, b]
                continue
            sg.curve_stl_max = float(d.max())
        sg.curve = curve
        sg.surf_d = s
        out.append(sg)
    return out
