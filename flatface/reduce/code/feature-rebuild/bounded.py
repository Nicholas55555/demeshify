"""Bounded whole-part carve: the part's stock split in one call by its design surfaces, each bounded to its own
footprint instead of reaching across the whole part.

sharp.carve builds every tool with a reach of 4 x the part's diagonal, so every design surface cuts the whole stock:
55-91k cells on the magazines, 13 GB on Right magazine, and slivers far from any real face (a tilted noise plane
0.08 mm under a hole top, chamfer cones whose apex lies outside the part). Blocks (blocks.py, blocks2.py) split space
instead, at the price of seams between blocks. Here each tool covers only the region of its STL support on its
surface, grown by `grow` mm past it (the design face runs on under the blends beside it):
- a plane: the convex hull of its support, dilated;
- a cylinder, cone or torus: the support's parameter ranges, widened (all the way round when they nearly close);
- a sphere, or a surface with no support: whole, as before.

A bounded tool that ends inside a cell does not split it: the splitter keeps it as an INTERNAL face of the cell. Such
faces are left out of the boundary. Where one touches the STL (the design face needed to run on there), its tool is
given full extent and the part is split again.

usage: python -I bounded.py <v0.5.16 step> <stl> <out prefix> [config.json] [--split-only]
  --split-only: the split, the classification and the raw boundary only; writes <prefix>-bounded.json with the cell
  count, times, internal faces and the raw boundary's facts (no zone pass, no merge, no STEP).
Without it, the sharp solid as sharp.py makes it (zone pass, merge), written to <prefix>-sharp.step/.json.
config: as sharp.py's, plus "bounded_grow" (mm, default 3.0).
"""
from __future__ import annotations

import json
import math
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import frlib as fl  # noqa: E402
import geom  # noqa: E402
import sharp  # noqa: E402

GROW = 3.0          # mm past a surface's STL support: the blends beside it (radii up to 2 mm here) and their reach
ON_STL = 0.005      # an STL vertex this close to an internal face means its tool had to cut there


# ------------------------------------------------------------------------------------------ bounded tool faces

def _hull2d(xy):
    """convex hull, counter-clockwise (monotone chain)"""
    pts = sorted(set(map(tuple, np.round(xy, 9))))
    if len(pts) < 3:
        return np.array(pts)

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return np.array(lower[:-1] + upper[:-1])


def _dilated_hull(xy, grow, k=16):
    """the convex hull of discs round the points: `grow` one radius, or one per point"""
    ang = np.linspace(0, 2 * math.pi, k, endpoint=False)
    ring = np.column_stack([np.cos(ang), np.sin(ang)]) / math.cos(math.pi / k)       # the k-gon holds the disc
    radii = np.broadcast_to(np.asarray(grow, float), (len(xy),))
    return _hull2d((xy[:, None, :] + radii[:, None, None] * ring[None, :, :]).reshape(-1, 2))


def _segment_distance(p, seg):
    """distance of each point (n, d) to the nearest of the segments (m, 2, d)"""
    a, b = seg[:, 0], seg[:, 1]
    ab = b - a
    t_ = np.clip(np.einsum('nmd,md->nm', p[:, None, :] - a[None], ab) / np.maximum((ab * ab).sum(axis=1), 1e-30),
                 0.0, 1.0)
    q = a[None] + t_[:, :, None] * ab[None]
    return np.linalg.norm(p[:, None, :] - q, axis=2).min(axis=1)


def plane_tool(s, pts, grow, clip=None, n_support=None):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    n = geom.unit(np.asarray(s['normal'], float))
    origin = n * float(s['offset']) / float(np.linalg.norm(s['normal']))
    u, v = geom.frame(n)                    # u x v = n: a counter-clockwise hull in (u, v) faces along n
    rel = pts - origin
    xy = np.column_stack([rel @ u, rel @ v])
    radius = np.full(len(xy), float(grow))
    if clip is not None and len(clip):
        # stop short of a facet sheet's border: a support point's growth is cut to 0.9 x its distance to the border
        # (points added to cross cells, after the support, keep theirs)
        cs = np.asarray(clip, float) - origin
        seg = np.stack([np.column_stack([cs[:, i] @ u, cs[:, i] @ v]) for i in (0, 1)], axis=1)
        m = len(xy) if n_support is None else n_support
        radius[:m] = np.minimum(radius[:m], 0.9 * _segment_distance(xy[:m], seg))
    poly = _dilated_hull(xy, radius)
    if len(poly) < 3:
        return None
    mk = BRepBuilderAPI_MakePolygon()
    for x, y in poly:
        mk.Add(gp_Pnt(*map(float, origin + x * u + y * v)))
    mk.Close()
    face = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(*map(float, origin)), gp_Dir(*map(float, n))), mk.Wire(), True)
    return face.Face() if face.IsDone() else None


def _angle_range(ang, du):
    """the smallest arc holding all angles (radians), widened by du on each side; None when it closes"""
    a = np.sort(np.mod(ang, 2 * math.pi))
    if len(a) == 0:
        return None
    gaps = np.diff(np.concatenate([a, [a[0] + 2 * math.pi]]))
    k = int(np.argmax(gaps))
    start = a[(k + 1) % len(a)]
    span = 2 * math.pi - float(gaps[k])
    if span + 2 * du >= 2 * math.pi - 1e-6:
        return None
    return start - du, start + span + du


def _axis_frame(a, seam):
    if seam is not None:
        x = np.asarray(seam, float) - (np.asarray(seam, float) @ a) * a
        if np.linalg.norm(x) > 1e-9:
            x = geom.unit(x)
            return x, np.cross(a, x)
    return geom.frame(a)


def cylinder_tool(s, pts, grow, centre, seam, clip=None, n_support=None):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Ax3, gp_Cylinder, gp_Dir, gp_Pnt
    a = geom.unit(np.asarray(s['axis'], float))
    p0 = np.asarray(s['point'], float)
    r = float(s['radius'])
    on = p0 + ((centre - p0) @ a) * a
    x, y = _axis_frame(a, seam)
    rel = pts - on
    h = rel @ a
    ar = _angle_range(np.arctan2(rel @ y, rel @ x), grow / r)
    u0, u1 = (0.0, 2 * math.pi) if ar is None else ar
    h0, h1 = float(h.min() - grow), float(h.max() + grow)
    if clip is not None and len(clip):
        # a facet sheet or fitted piece borders it: no widening at an end of the angle or height range where the
        # border lies (each end on its own: a round bordered at both ends, as Hebel's R2 between its two corner
        # pieces, was clipped at neither when one end had to hold most of the border), and there the range is the
        # support's own, whatever cells it was extended across
        m = len(pts) if n_support is None else n_support
        hs = h[:m]
        cp = np.asarray(clip, float).reshape(-1, 3) - on
        ca = np.mod(np.arctan2(cp @ y, cp @ x) - u0, 2 * math.pi)        # from the range's start
        ch = cp @ a
        du = grow / r
        if ar is not None:
            span = u1 - u0
            if (ca < 2 * du).mean() >= 0.3:
                u0 = u0 + du
            if (np.abs(ca - span) < 2 * du).mean() >= 0.3:
                u1 = u1 - du
        if (np.abs(ch - hs.min()) < grow).mean() >= 0.3:
            h0 = float(hs.min())
        if (np.abs(ch - hs.max()) < grow).mean() >= 0.3:
            h1 = float(hs.max())
    ax3 = gp_Ax3(gp_Pnt(*map(float, on)), gp_Dir(*map(float, a)), gp_Dir(*map(float, x)))
    return BRepBuilderAPI_MakeFace(gp_Cylinder(ax3, r), float(u0), float(u1), h0, h1).Face()


def cone_tool(s, pts, grow, seam):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Ax3, gp_Cone, gp_Dir, gp_Pnt
    a = geom.unit(np.asarray(s['axis'], float))
    apex = np.asarray(s['apex'], float)
    half = float(s['half_angle'])
    ref = 1.0                               # as geom.tool_face: the reference circle one unit along the axis
    loc = apex + ref * a
    x, y = _axis_frame(a, seam)
    rel = pts - apex
    h = rel @ a
    vv = (h - ref) / math.cos(half)         # along the generator from the reference circle
    v_apex = -ref / math.cos(half)
    rad = np.maximum(h * math.tan(half), 1e-6)
    ar = _angle_range(np.arctan2(rel @ y, rel @ x), grow / float(rad.min()))
    u0, u1 = (0.0, 2 * math.pi) if ar is None else ar
    ax3 = gp_Ax3(gp_Pnt(*map(float, loc)), gp_Dir(*map(float, a)), gp_Dir(*map(float, x)))
    cone = gp_Cone(ax3, half, ref * math.tan(half))
    return BRepBuilderAPI_MakeFace(cone, float(u0), float(u1), float(max(vv.min() - grow, v_apex + 1e-6)),
                                   float(vv.max() + grow)).Face()


def torus_tool(s, pts, grow, seam):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Ax3, gp_Dir, gp_Pnt, gp_Torus
    a = geom.unit(np.asarray(s['axis'], float))
    c = np.asarray(s['point'], float)
    x, y = _axis_frame(a, seam)
    rel = pts - c
    ar = _angle_range(np.arctan2(rel @ y, rel @ x), grow / float(s['major']))
    u0, u1 = (0.0, 2 * math.pi) if ar is None else ar
    ax3 = gp_Ax3(gp_Pnt(*map(float, c)), gp_Dir(*map(float, a)), gp_Dir(*map(float, x)))
    return BRepBuilderAPI_MakeFace(gp_Torus(ax3, float(s['major']), float(s['minor'])), float(u0), float(u1),
                                   0.0, 2 * math.pi).Face()


# ------------------------------------------------------------------- carved rounds: exact tangent arcs

TOUCH = 1e-4          # mm: a surface this close to a round's tangent position touches it


def _unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def _arc(angles, support_angles, min_gap=1e-6):
    """the arc between two of `angles` (radians) that holds the support's mean direction: (start, end), end > start.
    Angles closer than `min_gap` rad are one tangent line (two surfaces touching it along one line: Hebelhalter's
    r 41.825 cylinder, its two 0.65 um apart, whose "arc" was the whole circle), and (nearly) a whole turn is no
    arc."""
    s = np.asarray(support_angles, float)
    mean = math.atan2(np.sin(s).mean(), np.cos(s).mean())
    best = None
    a = []
    for x in sorted(float(np.mod(q, 2 * math.pi)) for q in angles):
        if not a or x - a[-1] > min_gap:
            a.append(x)
    if len(a) > 1 and a[0] + 2 * math.pi - a[-1] <= min_gap:
        a.pop()                                             # the same line either side of 0
    for i in range(len(a)):
        for j in range(len(a)):
            if i == j:
                continue
            lo, hi = a[i], a[j]
            span = np.mod(hi - lo, 2 * math.pi)
            if span <= min_gap or span >= 2 * math.pi - min_gap:
                continue
            if np.mod(mean - lo, 2 * math.pi) <= span and (best is None or span < best[1] - best[0]):
                best = (lo, lo + span)
    return best


def cylinder_arc(s, design, frame):
    """the tangent arc (u0, u1) of a carved cylinder in its tool's frame (x, y), or None"""
    a = _unit(s['axis'])
    p0 = np.asarray(s['point'], float)
    r = float(s['radius'])
    x, y = frame
    angles = []
    for d in design:
        t = d['surface']
        if t is s:
            continue
        if t['kind'] == 'plane':
            n = _unit(t['normal'])
            if abs(float(n @ a)) > 1e-6:
                continue
            off = float(n @ p0) - float(t['offset']) / float(np.linalg.norm(t['normal']))
            if abs(abs(off) - r) <= TOUCH:
                v = -np.sign(off) * n                       # from the axis to the tangent line
                angles.append(math.atan2(float(v @ y), float(v @ x)))
        elif t['kind'] == 'cylinder':
            b = _unit(t['axis'])
            if 1 - abs(float(a @ b)) > 1e-9:
                continue
            q = np.asarray(t['point'], float) - p0
            q = q - (q @ a) * a
            dist = float(np.linalg.norm(q))
            if dist < 1e-9:
                continue
            u = q / dist
            R = float(t['radius'])
            if abs(dist - (R + r)) <= TOUCH:                # side by side: tangent towards the other axis
                angles.append(math.atan2(float(u @ y), float(u @ x)))
            elif abs(dist - abs(R - r)) <= TOUCH:           # one inside the other
                v = u if R < r else -u
                angles.append(math.atan2(float(v @ y), float(v @ x)))
    return angles


def torus_arc(s, design):
    """the tube angles (v, OCC's gp_Torus: 0 outward, pi/2 along the axis) where a carved torus touches surfaces"""
    a = _unit(s['axis'])
    c = np.asarray(s['point'], float)
    R, r = float(s['major']), float(s['minor'])
    angles = []
    for d in design:
        t = d['surface']
        if t is s:
            continue
        if t['kind'] == 'plane':
            n = _unit(t['normal'])
            if 1 - abs(float(n @ a)) > 1e-6:
                continue
            h = float(t['offset']) / float(np.linalg.norm(t['normal'])) * float(np.sign(n @ a)) - float(c @ a)
            if abs(abs(h) - r) <= TOUCH:
                angles.append(math.pi / 2 if h > 0 else -math.pi / 2)
        elif t['kind'] == 'cylinder':
            b = _unit(t['axis'])
            if 1 - abs(float(a @ b)) > 1e-9:
                continue
            q = np.asarray(t['point'], float) - c
            if float(np.linalg.norm(q - (q @ a) * a)) > 1e-6:
                continue                                    # not coaxial
            Rc = float(t['radius'])
            if abs(Rc - (R + r)) <= TOUCH:
                angles.append(0.0)
            elif abs(Rc - (R - r)) <= TOUCH:
                angles.append(math.pi)
    return angles


def support_tube_angles(s, pts):
    a = _unit(s['axis'])
    c = np.asarray(s['point'], float)
    q = np.asarray(pts, float) - c
    h = q @ a
    radial = q - np.outer(h, a)
    rho = np.linalg.norm(radial, axis=1)
    return np.arctan2(h, rho - float(s['major']))


def loosen_arc_edges(face, tol=1e-5):
    """the face's boundary edges a little looser, so the splitter joins them to the faces along its tangent lines"""
    from OCP.BRep import BRep_Builder
    from OCP.TopExp import TopExp
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS
    b = BRep_Builder()
    exp = TopExp_Explorer(face, TopAbs_EDGE)
    while exp.More():
        e = TopoDS.Edge_s(exp.Current())
        b.UpdateEdge(e, tol)
        for v in (TopExp.FirstVertex_s(e), TopExp.LastVertex_s(e)):
            b.UpdateVertex(v, tol)
        exp.Next()
    return face


def carved_arc_tool(d, centre, grow, extra=None, clip=None):
    """a carved round's tool: the exact arc between its tangent lines (d['_arc'], tangent_arcs), its length grown"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Ax3, gp_Cylinder, gp_Dir, gp_Pnt, gp_Torus
    s = d['surface']
    kind, arc = d['_arc']
    pts = np.asarray(d['_support'], float)
    if extra is not None and len(extra):
        pts = np.vstack([pts, np.asarray(extra, float)])
    a = geom.unit(np.asarray(s['axis'], float))
    x, y = _axis_frame(a, d.get('seam'))
    if kind == 'u':
        p0 = np.asarray(s['point'], float)
        on = p0 + ((centre - p0) @ a) * a
        h = (pts - on) @ a
        h0, h1 = float(h.min() - grow), float(h.max() + grow)
        if clip is not None and len(clip):
            # a sheet or fitted piece at an end of its length: no growth there (it would run on over the piece)
            hs = (np.asarray(d['_support'], float) - on) @ a
            ch = (np.asarray(clip, float).reshape(-1, 3) - on) @ a
            if (np.abs(ch - hs.min()) < grow).mean() >= 0.3:
                h0 = float(hs.min())
            if (np.abs(ch - hs.max()) < grow).mean() >= 0.3:
                h1 = float(hs.max())
        ax3 = gp_Ax3(gp_Pnt(*map(float, on)), gp_Dir(*map(float, a)), gp_Dir(*map(float, x)))
        f = BRepBuilderAPI_MakeFace(gp_Cylinder(ax3, float(s['radius'])), float(arc[0]), float(arc[1]),
                                    h0, h1).Face()
    else:
        c = np.asarray(s['point'], float)
        rel = pts - c
        ar = _angle_range(np.arctan2(rel @ y, rel @ x), grow / float(s['major']))
        u0, u1 = (0.0, 2 * math.pi) if ar is None else ar
        ax3 = gp_Ax3(gp_Pnt(*map(float, c)), gp_Dir(*map(float, a)), gp_Dir(*map(float, x)))
        f = BRepBuilderAPI_MakeFace(gp_Torus(ax3, float(s['major']), float(s['minor'])), float(u0), float(u1),
                                    float(arc[0]), float(arc[1])).Face()
    return loosen_arc_edges(f, float(d.get('_arc_tol', 1e-5)))


def arc_tolerance(d, pool):
    """twice the distance of a round's tangent lines (d['_arc']) to the nearest other surface of `pool` at each, at
    least 1e-5 mm: loose enough that the split finds them on the faces that run on past them"""
    s = d['surface']
    kind, (lo, hi) = d['_arc']
    a = geom.unit(np.asarray(s['axis'], float))
    x, y = _axis_frame(a, d.get('seam'))
    c = np.asarray(s['point'], float)
    pts = np.asarray(d['_support'], float)
    gaps = []
    for ang in (lo, hi):
        if kind == 'u':
            h = (pts - c) @ a
            line = [c + float(s['radius']) * (math.cos(ang) * x + math.sin(ang) * y) + q * a
                    for q in np.linspace(h.min(), h.max(), 5)]
        else:
            R, r = float(s['major']), float(s['minor'])
            line = [c + (R + r * math.cos(ang)) * (math.cos(u) * x + math.sin(u) * y) + r * math.sin(ang) * a
                    for u in np.linspace(0, 2 * math.pi, 8, endpoint=False)]
        line = np.asarray(line)
        near = [float(geom.distance(q['surface'], line).max()) for q in pool if q is not d]
        near = [g for g in near if g <= 1e-3]
        gaps.append(min(near) if near else 0.0)
    return max(1e-5, 2 * max(gaps))


def tangent_arcs(design, carved_only=True, vertices=None, triangles=None, seen=None):
    """d['_arc'] for each carved (or, with carved_only False, any) cylinder or torus touching two design surfaces:
    ('u' or 'v', (start, end)), when the arc holds all of its support's angles (2 degrees to spare). `seen` (opt-in
    design_arc_seen, with the STL): a design cylinder's arc only where the STL shows both of its tangent lines along at
    least that share of the round (seen_share)"""
    n = 0
    edges = None
    if seen and vertices is not None and triangles is not None:
        T_ = np.asarray(triangles)
        edges = np.unique(np.sort(np.vstack([T_[:, [0, 1]], T_[:, [1, 2]], T_[:, [2, 0]]]), axis=1), axis=0)
    for d in design:
        if (carved_only and not d.get('_carved')) or d['surface']['kind'] not in ('cylinder', 'torus'):
            continue
        if d.get('_arc') is not None or d.get('_pairs_change'):
            continue                # a round whose pair changes along it: no one arc fits it (Hebelhalter)
        if d.get('_support') is None:
            continue                # a surface given in the config with no support (Right magazine's two)
        s = d['surface']
        pts = np.asarray(d['_support'], float)
        if not len(pts):
            continue
        # a design round: only between planes, which run on past its tangent lines (two rounds cut at each other's
        # lines meet edge to edge: Hebelhalter's profile arcs, which leaked)
        pool = design if d.get('_carved') else [q for q in design if q is d or q['surface']['kind'] == 'plane']
        if s['kind'] == 'cylinder':
            a = geom.unit(np.asarray(s['axis'], float))
            x, y = _axis_frame(a, d.get('seam'))
            rel = pts - np.asarray(s['point'], float)
            sup = np.arctan2(rel @ y, rel @ x)
            ang = cylinder_arc(s, pool, (x, y))
            kind = 'u'
        else:
            sup = support_tube_angles(s, pts)
            ang = torus_arc(s, pool)
            kind = 'v'
        # tangent lines closer than 5 um along the round are one line
        arc = _arc(ang, sup, 0.005 / float(s['radius'] if kind == 'u' else s['minor'])) if len(ang) >= 2 else None
        if arc is not None and edges is not None and kind == 'u' and not d.get('_carved'):
            shares = [seen_share(d, pool, (x, y), end, vertices, edges, pts) for end in arc]
            if min(shares) < float(seen):
                fl.log('  design round S%d (r %g): no exact arc, the STL shows its tangent lines along %s of it' % (
                    next(i_ for i_, q_ in enumerate(design) if q_ is d), float(s['radius']), ', '.join('%.0f%%' % (100 * q) for q in shares)))
                arc = None
        if arc is not None:
            spare = math.radians(2.0)
            rel_ = np.mod(np.asarray(sup, float) - arc[0] + spare, 2 * math.pi)
            if d.get('_carved') or np.all(rel_ <= (arc[1] - arc[0]) + 2 * spare):
                d['_arc'] = (kind, arc)
                d['_arc_tol'] = arc_tolerance(d, pool)
                n += 1
    return n


def seen_share(d, pool, frame, end, vertices, edges, support, on=0.005):
    """(design_arc_seen) how much of a cylinder round's tangent line at angle `end` the STL shows: the length of STL
    edges lying on it (both ends within `on` of the round and of a plane tangent there) over the support's span along
    the axis; the best plane where several touch the same line"""
    s = d['surface']
    a = _unit(s['axis'])
    p0 = np.asarray(s['point'], float)
    r = float(s['radius'])
    x, y = frame
    t_sup = (np.asarray(support, float) - p0) @ a
    lo, hi = float(t_sup.min()), float(t_sup.max())
    if hi - lo <= 1e-9:
        return 1.0
    on_d = np.abs(geom.distance(s, vertices)) <= on
    best = 0.0
    for q in pool:
        t = q['surface']
        if t['kind'] != 'plane':
            continue
        n = _unit(t['normal'])
        if abs(float(n @ a)) > 1e-6:
            continue
        off_ = float(t['offset']) / float(np.linalg.norm(t['normal']))
        off = float(n @ p0) - off_
        if abs(abs(off) - r) > TOUCH:
            continue
        v = -np.sign(off) * n
        ang = math.atan2(float(v @ y), float(v @ x))
        if abs(math.remainder(ang - end, 2 * math.pi)) > 1e-4:
            continue
        both = on_d & (np.abs(vertices @ n - off_) <= on)
        ee = edges[both[edges[:, 0]] & both[edges[:, 1]]]
        iv = sorted((max(lo, float(min(t0, t1))), min(hi, float(max(t0, t1))))
                    for t0, t1 in ((vertices[ee] - p0) @ a) if min(hi, max(t0, t1)) > max(lo, min(t0, t1)))
        total, cur = 0.0, None
        for x0, x1 in iv:
            if cur is None or x0 > cur[1]:
                if cur is not None:
                    total += cur[1] - cur[0]
                cur = [x0, x1]
            else:
                cur[1] = max(cur[1], x1)
        if cur is not None:
            total += cur[1] - cur[0]
        best = max(best, total / (hi - lo))
    return best


def bounded_tool(d, centre, reach, grow, full=False, extra=None, clip=None):
    """(face, how): the design surface bounded to its STL support (and `extra` points: the cells it must cross) grown
    by `grow`, or whole"""
    if d.get('_exact_tool') is not None:
        return None, 'with its fitted pieces'       # in their shape (exact_borders)
    s = d['surface']
    pts = d.get('_support')
    if pts is None or not len(pts):
        pts = d.get('_pts')
    n_support = None if pts is None else len(pts)
    if extra is not None and len(extra) and pts is not None and len(pts) >= 3:
        pts = np.vstack([np.asarray(pts, float), np.asarray(extra, float)])
    if d.get('_arc') is not None and pts is not None and len(pts) >= 3:
        # a carved round stays within its tangent lines even when made whole (whole, it grazed its faces again)
        try:
            return carved_arc_tool(d, centre, reach if full else grow, extra, clip), 'bounded'
        except Exception:       # noqa: BLE001 - as any other tool
            pass
    if full or pts is None or len(pts) < 3 or s['kind'] == 'sphere':
        return geom.tool_face(s, centre, reach, d.get('seam')), 'whole'
    pts = np.asarray(pts, float)
    try:
        if s['kind'] == 'plane':
            f = plane_tool(s, pts, grow, clip, n_support)
        elif s['kind'] == 'cylinder':
            f = cylinder_tool(s, pts, grow, centre, d.get('seam'), clip, n_support)
        elif s['kind'] == 'cone':
            f = cone_tool(s, pts, grow, d.get('seam'))
        elif s['kind'] == 'torus':
            f = torus_tool(s, pts, grow, d.get('seam'))
        else:
            f = None
    except Exception:       # noqa: BLE001 - a degenerate footprint: the whole surface, as before
        f = None
    if f is None:
        return geom.tool_face(s, centre, reach, d.get('seam')), 'whole'
    return f, 'bounded'


# ------------------------------------------------------------------------------------------------- the carve

def split(design, lo, hi, margin, grow, full=frozenset(), extend=None, extra=(), clip=None):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    centre = (lo + hi) / 2
    reach = 4 * float(np.linalg.norm(hi - lo) + margin)
    stock = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo - margin)), gp_Pnt(*map(float, hi + margin))).Solid()
    tools, how = [], []
    for k, d in enumerate(design):
        f, h = bounded_tool(d, centre, reach, grow, k in full, (extend or {}).get(k), (clip or {}).get(k))
        if f is not None:
            tools.append(f)
        how.append(h)
    tools.extend(extra)                     # facet sheets: whole as they are
    sp = BRepAlgoAPI_Splitter()
    sp.SetArguments(fl.shape_list([stock]))
    sp.SetTools(fl.shape_list(tools))
    sp.SetNonDestructive(True)
    sp.SetRunParallel(True)
    sp.SetUseOBB(True)
    sp.Build()
    if not sp.IsDone():
        raise RuntimeError('splitter failed')
    return sp.Shape(), how


GUARD_SPLITS = 12          # (split_guard) splits a failed re-split may spend finding the extensions that broke it


def internal_faces(cells):
    """(cell index, face) for every INTERNAL face: a bounded tool that ended inside the cell"""
    from OCP.TopAbs import TopAbs_INTERNAL
    from OCP.TopExp import TopExp_Explorer
    out = []
    for k, c in enumerate(cells):
        exp = TopExp_Explorer(c, fl.TopAbs_FACE)
        while exp.More():
            f = exp.Current()
            if f.Orientation() == TopAbs_INTERNAL:
                out.append((k, f))
            exp.Next()
    return out


def face_indices(internal, design):
    """(performance) the design surface of each INTERNAL face, blendfit.face_surface_index's answer, found once a
    round for touching_tools and sheet_face_cells (both asked it of every face), with a geom.SurfaceTable"""
    from blendfit import face_surface_index
    surfs = [d['surface'] for d in design]
    table = geom.SurfaceTable(surfs)
    return [face_surface_index(fl.TopoDS.Face_s(f), surfs, table)[0] for _, f in internal]


class OnSurface:
    """(performance) per design surface, the STL vertices that can lie on it (geom.distance within ON_STL + 1e-6: all
    those touching_tools can find, perhaps a few more) in a kd-tree of their own. few() says when fewer than three of
    them lie near a face: touching_tools' own test, from the whole STL's ball query, then finds fewer than three too
    (its distances differ from these by far less than the 1e-6 spared), so it skips the face without that query.
    Found once per surface; the surfaces and the STL do not change during the carve."""

    def __init__(self, surfs, vertices):
        from scipy.spatial import cKDTree
        self.surfs, self.vertices, self.trees, self.kd = surfs, vertices, {}, cKDTree

    def few(self, si, centre, radius):
        if si not in self.trees:
            ids = np.flatnonzero(~(geom.distance(self.surfs[si], self.vertices) > ON_STL + 1e-6))
            self.trees[si] = self.kd(self.vertices[ids]) if len(ids) >= 3 else None
        t = self.trees[si]
        return t is None or t.query_ball_point(centre, radius + 1e-6, return_length=True) < 3


def touching_tools(internal, design, vertices, triangles, tree, sis=None, near=None):
    """design surfaces whose INTERNAL faces hold STL triangles: their tools had to cut there. Triangle centres, not
    vertices: a tool's overhang past a real edge is an internal face whose border runs along that edge, so the edge's
    own vertices lie on it (that flagged 30 of 34 tools on pikatinirail_lang). `sis`: face_indices(internal, design),
    if already found; `near`: an OnSurface of these surfaces and vertices, if already made"""
    from blendfit import face_surface_index
    surfs = [d['surface'] for d in design]
    table = geom.SurfaceTable(surfs) if sis is None else None
    near = OnSurface(surfs, vertices) if near is None else near
    need = {}                                   # surface -> the cells it ends in on the STL
    for i_, (k, f) in enumerate(internal):
        face = fl.TopoDS.Face_s(f)
        si = sis[i_] if sis is not None else face_surface_index(face, surfs, table)[0]
        if si < 0 or k in need.get(si, ()):
            continue
        lo, hi = sharp.bbox(face)
        centre, radius = (lo + hi) / 2, 0.5 * float(np.linalg.norm(hi - lo)) + ON_STL
        if near.few(si, centre, radius):
            continue            # (performance) fewer than three STL vertices on the surface near the face: as below
        idx = tree.query_ball_point(centre, radius)
        if not idx:
            continue
        cand = tree.data[idx]
        on = geom.distance(surfs[si], cand) <= ON_STL
        if on.sum() < 3:
            continue
        # triangles lying on the surface near the face: their centres
        near_v = set(np.asarray(idx)[on].tolist())
        rows = [i for i in tree_tris(tree, triangles, near_v)]
        if not rows:
            continue
        cent = vertices[triangles[rows]].mean(axis=1)
        try:
            d = fl.points_to_faces_exact(cent, face)[0]
        except Exception:       # noqa: BLE001 - a face too small to tessellate (slide block): no evidence from it
            continue
        if (d <= ON_STL).any():
            need.setdefault(si, set()).add(k)
    return need


PARALLEL_MIN = 200      # cells: fewer are classified in the process itself
CLASSIFY_SUBSET_MB = 40     # (performance) a split this big or bigger: each classify worker reads only its own cells


def cell_key(c):
    """a cell's signature: its volume and centre of mass, rounded. The splitter rebuilds every cell at each re-split;
    one that comes out as it was (the same geometry, perhaps with other edge splits) has the same signature, and its
    votes are reused"""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(c, props)
    g = props.CentreOfMass()
    return '%.7f|%.6f|%.6f|%.6f' % (props.Mass(), g.X(), g.Y(), g.Z())


def cell_seed(key):
    """the sampling seed of a cell, from its signature (a stable hash: the same in every process)"""
    import hashlib
    return int(hashlib.sha1(key.encode()).hexdigest()[:12], 16)


def _vertices_inside(c, pts, tol=0.005, stop_at=None):
    """how many of the points (STL vertices in the cell's box) the cell holds strictly inside (IN at `tol`), at most
    `stop_at` (performance): counting stops when it gets there. votes_of reads the count only as > 0, and on 022 two
    cells round the whole part (11,700 faces, every STL vertex in their boxes) took 800 s each to count all"""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN
    if not len(pts):
        return 0
    cl = BRepClass3d_SolidClassifier(c)
    n = 0
    for q in pts:
        cl.Perform(gp_Pnt(*map(float, q)), tol)
        if cl.State() == TopAbs_IN:
            n += 1
            if stop_at is not None and n >= stop_at:
                break
    return n


def _box_vertices(c, vertices, tree=None):
    lo, hi = sharp.bbox(c)
    if tree is not None:
        idx = tree.query_ball_point((lo + hi) / 2, 0.5 * float(np.linalg.norm(hi - lo)))
        cand = vertices[np.asarray(idx, dtype=int)] if idx else np.zeros((0, 3))
    else:
        cand = vertices
    m = np.all((cand >= lo) & (cand <= hi), axis=1)
    return cand[m]


def _sample_cell(c, seed, wanted):
    """points inside a cell: random points in its box kept where the classifier says IN; a thin cell, its centre of
    mass. The seed comes from the cell's signature (cell_seed): the same points whichever process samples it, and
    whichever index or round the cell has"""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN
    rng = np.random.default_rng(seed)
    cl = BRepClass3d_SolidClassifier(c)
    lo, hi = sharp.bbox(c)
    pts = []
    for _ in range(wanted * 25):
        if len(pts) >= wanted:
            break
        q = lo + rng.random(3) * (hi - lo)
        cl.Perform(gp_Pnt(*map(float, q)), 1e-7)
        if cl.State() == TopAbs_IN:
            pts.append(q)
    if not pts:
        pts, _ = sharp.cell_points(c, rng)
    return pts


def _compound(shapes):
    """(performance) a compound of the shapes, in their order"""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    b = BRep_Builder()
    out = TopoDS_Compound()
    b.MakeCompound(out)
    for s in shapes:
        b.Add(out, s)
    return out


def write_brep(shape, path):
    from OCP.BRepTools import BRepTools
    if not BRepTools.Write_s(shape, path):
        raise RuntimeError('could not write ' + path)


def read_brep(path):
    from OCP.BRep import BRep_Builder
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape
    s = TopoDS_Shape()
    if not BRepTools.Read_s(s, path, BRep_Builder()):
        raise RuntimeError('could not read ' + path)
    return s


def classify_cells(cells, inside, wanted=8, jobs=1, brep=None, stl=None, seeds=None, todo=None, vertices=None):
    """{cell: (inside, samples)} for the cells in `todo` (all by default): how many of a cell's sample points lie
    inside the STL. Several points per cell, always: a bounded carve has bigger cells, and one that straddles a real
    face shows as mixed votes. `seeds`: per cell (cell_seed); by default from each cell's signature.
    With `jobs` > 1 (and `brep`: the split written as a .brep, `cells` read back from it in the same order), worker
    processes each sample every jobs-th cell of `todo`; the votes are the same as in one process."""
    if todo is None:
        todo = list(range(len(cells)))
    if seeds is None:
        seeds = [cell_seed(cell_key(c)) for c in cells]
    res = {}
    if jobs > 1 and brep and stl and len(todo) >= PARALLEL_MIN:
        import concurrent.futures as cf
        import batch
        todo_file = brep + '.todo.json'
        json.dump([[int(k), int(seeds[k])] for k in todo], open(todo_file, 'w'))
        # (performance) every worker reads the whole split the cells here came from (two reads of one file give the same
        # cells, bit for bit). From CLASSIFY_SUBSET_MB up each reads a .brep of its own cells (every jobs-th of `todo`)
        # instead: on 022 a mixed-cell round's split was 111 MB, about 1 GB in each of 8 workers. Those cells are
        # written again from the cells read back, and a write and read is not the identity (boxes move by up to
        # 1.4e-14 mm), so only there a vote could in principle differ from one process's.
        whole = os.path.getsize(brep) < CLASSIFY_SUBSET_MB * 1e6
        parts = []
        for i in range(0 if whole else jobs):
            parts.append('%s.part%d.brep' % (brep, i))
            write_brep(_compound([cells[k] for k in todo[i::jobs]]), parts[-1])

        def run(i):
            out = '%s.votes%d.json' % (brep, i)
            if os.path.exists(out):
                os.remove(out)
            code, secs, peak = batch.run([batch.PY, '-I', os.path.abspath(__file__), '--classify',
                                          brep if whole else parts[i], stl, todo_file, str(i), str(jobs), str(wanted),
                                          out, '1' if vertices is not None else '0'] + ([] if whole else ['subset']),
                                         out + '.log', 3600)
            return i, code, out
        with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
            results = list(ex.map(run, range(jobs)))
        for i, code, out in results:
            if str(code) != '0' or not os.path.exists(out):
                raise RuntimeError('classify worker %d failed (exit %s)' % (i, code))
            for k, r in json.load(open(out)).items():
                res[int(k)] = tuple(r)
        for part in parts:
            os.remove(part)
    else:
        allpts, owner_cell = [], []
        for k in todo:
            for q in _sample_cell(cells[k], seeds[k], wanted):
                allpts.append(q)
                owner_cell.append(k)
        w = inside(np.array(allpts)) if allpts else np.zeros(0)
        for k in todo:
            res[int(k)] = (0, 0)
        for k, wi in zip(owner_cell, w):
            n_in, n = res[int(k)]
            res[int(k)] = (n_in + int(wi > 0.5), n + 1)
        if vertices is not None:
            from scipy.spatial import cKDTree
            tree = cKDTree(vertices)
            for k in todo:
                res[int(k)] = res[int(k)] + (_vertices_inside(cells[k], _box_vertices(cells[k], vertices, tree),
                                                              stop_at=1),)
    return res


def votes_of(table):
    """(votes, counts) per cell from [(inside, samples[, STL vertices inside])]; a cell holding STL vertices strictly
    inside straddles the STL's surface: its count is negated, which is_mixed reads as mixed"""
    votes = [float(r[0] / r[1]) if r[1] else None for r in table]
    counts = np.array([-r[1] if (len(r) > 2 and r[2] > 0 and r[1]) else r[1] for r in table], float)
    return votes, counts


def classify_worker(brep, stl, todo_file, i, n, wanted, out, with_vertices=False, subset=False):
    """--classify: every n-th cell of the todo list, from the i-th: inside votes, written as {cell: [inside,
    samples]}. `subset` (performance): the .brep holds only those cells, in that order"""
    shape = read_brep(brep)
    cells = fl.items(shape, fl.TopAbs_SOLID)
    vertices, triangles = fl.read_stl(stl)
    inside = fl.Inside(vertices, triangles)
    todo = json.load(open(todo_file))
    if subset:
        if len(cells) != len(todo[i::n]):
            raise RuntimeError('%s holds %d cells, %d expected' % (brep, len(cells), len(todo[i::n])))
        cells = dict(zip((int(k) for k, _ in todo[i::n]), cells))
    pts, owner = [], []
    for k, seed in todo[i::n]:
        for q in _sample_cell(cells[k], seed, wanted):
            pts.append(q)
            owner.append(k)
    w = inside(np.array(pts)) if pts else np.zeros(0)
    res = {int(k): [0, 0] for k, _ in todo[i::n]}
    for k, wi in zip(owner, w):
        r = res[int(k)]
        r[0] += int(wi > 0.5)
        r[1] += 1
    if with_vertices:
        from scipy.spatial import cKDTree
        tree = cKDTree(vertices)
        for k, _ in todo[i::n]:
            res[int(k)].append(_vertices_inside(cells[k], _box_vertices(cells[k], vertices, tree), stop_at=1))
    json.dump(res, open(out, 'w'))


def is_mixed(v, n):
    """sample points on both sides of the STL, at least two on each: a single stray point (the inside test can be
    wrong some 30 um from a sharp corner) does not make a cell mixed. A negative count marks a cell holding STL vertices
    strictly inside (votes_of): mixed whatever its samples say."""
    if v is not None and n < 0:
        return True
    return v is not None and n >= 4 and round(v * n) >= 2 and round((1 - v) * n) >= 2


def segment_hits(a, b, vertices, triangles, tri_lo, tri_hi):
    """the STL triangles the segment a-b crosses (Moller-Trumbore on the triangles whose boxes meet the segment's)"""
    slo, shi = np.minimum(a, b) - 1e-9, np.maximum(a, b) + 1e-9
    cand = np.flatnonzero(np.all((tri_hi >= slo) & (tri_lo <= shi), axis=1))
    if not len(cand):
        return cand
    p0, p1, p2 = (vertices[triangles[cand, i]] for i in range(3))
    d = b - a
    e1, e2 = p1 - p0, p2 - p0
    h = np.cross(d, e2)
    det = np.einsum('ij,ij->i', e1, h)
    ok = np.abs(det) > 1e-15
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = a - p0
    u = inv * np.einsum('ij,ij->i', s, h)
    q = np.cross(s, e1)
    v = inv * (q @ d)
    w = inv * np.einsum('ij,ij->i', e2, q)
    hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (w >= 0) & (w <= 1)
    return cand[hit]


def straddling_tools(cells, votes, counts, whole, tri_owner, vertices, triangles, surfs, inside, tri_box,
                     pairs=12, blend_done=frozenset(), seeds=None, sheet_walls=None):
    """bounded design surfaces that did not cut a mixed cell (sample points on both sides of the STL). Between a
    material sample and an air sample of the same cell the STL surface crosses: the triangles a segment between them
    hits name the real boundary inside the cell.
    - a triangle on a design surface: that surface must reach across the cell;
    - a blend triangle: the two design surfaces nearest its vertices (the round's own faces, as the zone pass's wedge
      rule finds them) must, so that the cell can be cut at the round's design corner.
    (Triangle centres inside the cell missed the cells across Hebelhalter's large round: its triangles are bigger
    than the cells. Every surface with support in the cell's box was too blunt: 45 tools whole, all cells back.)"""
    from blendfit import face_surface_index
    from OCP.TopAbs import TopAbs_INTERNAL
    tri_lo, tri_hi = tri_box
    table = geom.SurfaceTable(surfs)
    need = {}
    for k, (v, n) in enumerate(zip(votes, counts)):
        if not is_mixed(v, n):
            continue
        # surfaces that already bound the cell: extending them cannot split it (the STL's face there lies a little
        # off the design surface, a facet or a sliver); on slide block those were extended three times, then whole
        bounding = set()
        for f in fl.items(cells[k], fl.TopAbs_FACE):
            if f.Orientation() == TopAbs_INTERNAL:
                continue                # a tool ending inside the cell does not bound it
            si, _ = face_surface_index(f, surfs, table)
            if si >= 0:
                bounding.add(si)
        pts = np.array(_sample_cell(cells[k], seeds[k] if seeds is not None else cell_seed(cell_key(cells[k])), 8))
        hits = set()
        if len(pts) >= 2:
            side = inside(pts) > 0.5
            ins, outs = pts[side], pts[~side]
            for i in range(min(pairs, len(ins) * len(outs))):
                a, b = ins[i % len(ins)], outs[(i // len(ins)) % len(outs)]
                hits.update(int(x) for x in segment_hits(a, b, vertices, triangles, tri_lo, tri_hi))
        if not hits and n < 0:
            # every sample on one side, but STL vertices strictly inside (votes_of): the triangles round them
            hits = _triangles_inside(cells[k], vertices, triangles)
        if not hits:
            continue
        blend_v = []
        for t_ in hits:
            o = int(tri_owner[t_])
            if o >= 0:
                if o not in whole and o not in bounding:
                    need.setdefault(o, set()).add(k)
            elif o == -1:
                blend_v.extend(int(x) for x in triangles[t_])
            elif sheet_walls and t_ in sheet_walls:
                # a facet sheet's triangle: the sheet cuts there only where the walls its border lies on reach
                for w in sheet_walls[t_]:
                    if w not in whole and w not in bounding:
                        need.setdefault(w, set()).add(k)
        if blend_v:
            bp = vertices[np.unique(blend_v)]
            dist = np.array([geom.distance(s, bp) for s in surfs])           # surfaces x points
            dist[dist <= 0.002] = np.inf                                     # surfaces a vertex lies on
            two = np.argsort(dist, axis=0)[:2]                               # per point its two nearest
            ks, cnt = np.unique(two.ravel(), return_counts=True)
            for kk in ks[np.argsort(-cnt)][:4]:
                # a round's faces are extended once for it; the cell may stay mixed across the round itself (no
                # tool makes a round): the zone pass decides it at the design corner, as in the full-extent carve
                if int(kk) not in whole and int(kk) not in blend_done and int(kk) not in bounding:
                    need.setdefault(int(kk), set()).add(k)
                    need.setdefault(('blend', int(kk)), set()).add(k)
    return need


def sheet_face_cells(inner, surfs, locator, sheet_of, tol=1e-4, fitted_tol=0.035, sis=None):
    """{sheet: cells}: cells holding an INTERNAL face that lies on a facet sheet. A sheet ends inside such a cell, so
    it does not divide it: the walls it borders end there too (its border lies on them). `sis`: face_indices(inner,
    design) for these surfaces, if already found"""
    from blendfit import face_surface_index
    table = geom.SurfaceTable(surfs) if sis is None else None
    out = {}
    for i_, (k, f) in enumerate(inner):
        face = fl.TopoDS.Face_s(f)
        si = sis[i_] if sis is not None else face_surface_index(face, surfs, table)[0]
        if si >= 0:
            continue
        _, c = fl.face_area(face)
        d, tid, _ = locator.query(np.asarray(c, float)[None, :])
        # a fitted piece (patchfit: the only B-spline tools here, design surfaces being analytic) holds its STL
        # vertices within 5 um but strays up to 30 um between them
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.GeomAbs import GeomAbs_BSplineSurface
        lim = fitted_tol if BRepAdaptor_Surface(face).GetType() == GeomAbs_BSplineSurface else tol
        if d[0] <= lim:
            out.setdefault(sheet_of[int(tid[0])], set()).add(k)
    return out


_V_INDEX = {}


def _triangles_inside(c, vertices, triangles):
    """the STL triangles round the vertices a cell holds strictly inside"""
    from collections import defaultdict
    from scipy.spatial import cKDTree
    key = (id(vertices), id(triangles))
    if key not in _V_INDEX:
        v2t = defaultdict(list)
        for t_, tri in enumerate(triangles):
            for v_ in tri:
                v2t[int(v_)].append(t_)
        _V_INDEX[key] = (cKDTree(vertices), v2t)
    tree, v2t = _V_INDEX[key]
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN
    lo, hi = sharp.bbox(c)
    idx = tree.query_ball_point((lo + hi) / 2, 0.5 * float(np.linalg.norm(hi - lo)))
    cl = BRepClass3d_SolidClassifier(c)
    out = set()
    for vi in idx:
        q = vertices[vi]
        if np.any(q < lo) or np.any(q > hi):
            continue
        cl.Perform(gp_Pnt(*map(float, q)), 0.005)
        if cl.State() == TopAbs_IN:
            out.update(v2t[int(vi)])
    return out


_TRI_INDEX = {}


def tree_tris(tree, triangles, vids):
    """the triangles whose three vertices are all in `vids`"""
    key = id(triangles)
    if key not in _TRI_INDEX:
        from collections import defaultdict
        by_v = defaultdict(list)
        for t_, tri in enumerate(triangles):
            for v_ in tri:
                by_v[int(v_)].append(t_)
        _TRI_INDEX[key] = by_v
    by_v = _TRI_INDEX[key]
    cand = set()
    for v_ in vids:
        cand.update(by_v.get(v_, ()))
    return [t_ for t_ in cand if all(int(x) in vids for x in triangles[t_])]


def sheet_regions(design, vertices, triangles, min_triangles=20, probes=60, local_share=0.5, boxes=None, origin=None):
    """blend patches that no edge or corner rule can decide, of `min_triangles` or more: free-form regions, cut with
    their own triangles (facet sheets).
    - Undecided as a whole: release/carve-corners' describe_patches (its two or three longest neighbours and their
      convexity).
    - And undecided locally: a chain of ordinary rounds along an outline borders many walls, so as a whole it tells
      nothing, yet each piece of it is a round between two walls. Up to `probes` of its triangles are read as the
      zone pass reads them (sharp.CornerRule: the patch within 3 mm, its neighbours there, their convexity, without
      the STL fallback); a patch at least `local_share` of whose probes read as rounds is no sheet. Slide block's R1
      r 1.25 chains (2,693 and 2,802 triangles) became sheets without this: 5,743 faces and worse against the
      STL.
    `origin` (a list, optional) receives per region the index of the box that named it, None for the rules' own."""
    import importlib
    sharp.corners_module()                                  # release/carve-corners on sys.path
    bc = importlib.import_module('blend_cells')
    from blendfind import classify_triangles, components, lettering_mask
    surfs = [d['surface'] for d in design]
    owner, _ = classify_triangles(vertices, triangles, surfs)
    blend = np.flatnonzero(owner < 0)
    masked = lettering_mask(len(triangles))
    if masked is not None:
        blend = blend[~masked[blend]]
    comps = components(triangles, blend)
    signs = bc.support_signs(vertices, triangles, owner, surfs)
    patches = bc.describe_patches(vertices, triangles, owner, surfs, signs, blend, comps, 0.02)
    rule = None
    regions = []
    for p in patches:
        if 'undecided' not in p or p['triangles'] < min_triangles:
            continue
        comp = sorted(int(t) for t in comps[p['patch']])
        if rule is None:
            rule = sharp.CornerRule(vertices, triangles, blend, owner, design, signs)
        pick = comp if len(comp) <= probes else \
            sorted(np.random.default_rng(5).choice(comp, probes, replace=False).tolist())
        told = sum(1 for c in vertices[triangles[pick]].mean(axis=1) if rule(c)[0] is not None)
        p['local_reads'] = [told, len(pick)]
        if told >= local_share * len(pick):
            fl.log('  blend patch of %d triangles: undecided as a whole, but %d of %d local probes read it as rounds: '
                   'no sheet' % (len(comp), told, len(pick)))
            continue
        regions.append(comp)
        if origin is not None:
            origin.append(None)
    if boxes:
        # regions named by boxes: every blend component with a triangle centred in one (the grouping worker's
        # route_bridge.box_regions), of min_triangles or more
        cent = vertices[triangles].mean(axis=1)
        have = {t for r in regions for t in r}
        for comp in comps:
            comp = sorted(int(t) for t in comp)
            if len(comp) < min_triangles or have.intersection(comp):
                continue
            c = cent[comp]
            for bi, b in enumerate(boxes):
                lo_b, hi_b = np.array(b[0::2], float), np.array(b[1::2], float)
                if np.any(np.all((c >= lo_b) & (c <= hi_b), axis=1)):
                    regions.append(comp)
                    if origin is not None:
                        origin.append(bi)
                    have.update(comp)
                    fl.log('  blend patch of %d triangles named by box %s: a region' % (len(comp), b))
                    break
    return regions, patches


def loosen_sheet_border(shape, surfs, walls, factor=2.0):
    """(edges, largest tolerance): the sheet's outline edges whose two ends lie on a curved wall get a tolerance of
    `factor` x how far their middle lies off it. A straight edge between two points of a cylinder runs inside it by
    the chord's sagitta (Hebelhalter's r 6 wall: up to 1.8 um), so the splitter saw a gap between the sheet's border
    and the wall: the sheet then divided no cell there (354 of its faces were INTERNAL, even with every design surface
    at full extent). With the tolerance it divides them all."""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    anc = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, anc)
    b = BRep_Builder()
    n, worst = 0, 0.0
    for i in range(1, anc.Extent() + 1):
        if anc.FindFromIndex(i).Extent() != 1:
            continue                            # an inner edge of the sheet
        e = fl.TopoDS.Edge_s(anc.FindKey(i))
        v1, v2 = TopExp.FirstVertex_s(e), TopExp.LastVertex_s(e)
        ends = np.array([fl.xyz(BRep_Tool.Pnt_s(v1)), fl.xyz(BRep_Tool.Pnt_s(v2))], float)
        for w in walls:
            s = surfs[w]
            if s['kind'] == 'plane' or geom.distance(s, ends).max() > 1e-6:
                continue
            gap = float(geom.distance(s, ends.mean(axis=0)[None, :])[0])
            if gap > 1e-7:
                tol_ = factor * gap
                b.UpdateEdge(e, tol_)
                for v in (v1, v2):
                    if BRep_Tool.Tolerance_s(v) < tol_:
                        b.UpdateVertex(v, tol_)
                n += 1
                worst = max(worst, tol_)
            break
    return n, worst


def corner_feet(design, vertices, triangles, limit=10.0, probes=40, sheet_tris=frozenset()):
    """{surface: points}: for each blend patch, the design edge it replaced, as points to add to the footprints of
    the two surfaces it rolls between (config "bounded_corner_feet"). A round in an acute corner has its design edge
    far from its own triangles: Hebelhalter's r 1 round between the x = -76.3 wall and the R 26.855 arc turns 148
    degrees, and their edge lies 3.5-4 mm above it, past the arc's 3 mm grow. Without the edge the sharp solid had no
    edge to fillet there, and the result lay 1.24 mm off the STL.
    The pair is read locally (sharp.CornerRule: the patch within 3 mm of a probe triangle and its two longest
    neighbours); each of the probe's vertices is moved onto the pair's edge (blend_cells.edge_foot), and feet farther
    than `limit` mm from it are dropped (a wrong pair, or near-tangent surfaces)."""
    import importlib
    sharp.corners_module()
    bc = importlib.import_module('blend_cells')
    from blendfind import classify_triangles, components, lettering_mask
    surfs = [d['surface'] for d in design]
    owner, _ = classify_triangles(vertices, triangles, surfs)
    if sheet_tris:
        owner[np.asarray(sorted(sheet_tris), dtype=int)] = -2
    blend = np.flatnonzero(owner == -1)
    masked = lettering_mask(len(triangles))
    if masked is not None:
        blend = blend[~masked[blend]]
    if not len(blend):
        return {}
    signs = bc.support_signs(vertices, triangles, owner, surfs)
    rule = sharp.CornerRule(vertices, triangles, blend, owner, design, signs)
    feet = {}
    rng = np.random.default_rng(13)
    for comp in components(triangles, blend):
        comp = sorted(int(t) for t in comp)
        pick = comp if len(comp) <= probes else sorted(rng.choice(comp, probes, replace=False).tolist())
        for t in pick:
            c = vertices[triangles[t]].mean(axis=0)
            m, how = rule(c)
            if how is None or 'surfaces' not in how:
                continue
            group = [int(s) for s in how['surfaces']]
            if any(design[s].get('_carved') or design[s].get('_arc') is not None for s in group):
                # a round cut at its exact tangent arc is not stretched to a design edge: on slide block that made
                # the carve with its 16 carved rounds invalid (valid without it)
                continue
            for p in vertices[triangles[t]]:
                # the edge of a pair, or the corner of three
                foot = bc.edge_foot([surfs[s] for s in group], p) if len(group) == 2 else \
                    rule.c.corner_point([surfs[s] for s in group], p)
                if foot is None or float(np.linalg.norm(foot - p)) > limit:
                    continue
                for s in group:
                    feet.setdefault(s, []).append(foot)
    return {k: np.unique(np.round(np.asarray(v, float), 6), axis=0) for k, v in feet.items()}


def split_rounds(design, vertices, triangles, sheet_tris=frozenset(), min_triangles=12, min_length=2.0):
    """(config "carve_split_rounds") straight rounds whose pair of surfaces changes along their length, read by the
    corner-solver's rounds.RoundReader (segments), carved as design cylinders instead of left to OpenCascade.
    Hebelhalter's bottom r 2 round meets the R 41.825 arc in the outer slabs and the x = -101 wall in the middle one:
    the sharp solid then steps at the slab planes, and OpenCascade's r 2 fillet fails at the step's two vertices
    (none built), although the STL's round is one ball along all of it."""
    import importlib
    sharp.corners_module()
    rounds_mod = importlib.import_module('rounds')
    bc = importlib.import_module('blend_cells')
    from blendfind import classify_triangles, lettering_mask
    surfs = [d['surface'] for d in design]
    owner, _ = classify_triangles(vertices, triangles, surfs)
    if sheet_tris:
        owner[np.asarray(sorted(sheet_tris), dtype=int)] = -2
    blend = np.flatnonzero(owner == -1)
    masked = lettering_mask(len(triangles))
    if masked is not None:
        blend = blend[~masked[blend]]
    if not len(blend):
        return []
    signs = bc.support_signs(vertices, triangles, owner, surfs)
    loc = fl.MeshLocator(vertices, triangles)
    rr = rounds_mod.RoundReader(vertices, triangles, owner, surfs, signs, lambda q: loc.query(q)[2], blend=blend)
    out = []
    for i, r in enumerate(rr.rounds):
        ball = r['ball']
        # a round needs evidence: Right magazine rear's "round" of 3 triangles (R 4.657 on an axis 0.2 degrees off z)
        # was carved, and that run's sharp solid came out in 2 pieces
        if len(r['triangles']) < min_triangles or float(ball['hi'] - ball['lo']) < min_length:
            continue
        pairs = sorted({tuple(s['pair']) for s in rr.segments(i) if s['pair']})
        if len(pairs) < 2:
            continue
        axis = geom.canonical_axis(np.asarray(ball['axis'], float))
        s = {'kind': 'cylinder', 'axis': axis, 'point': geom.foot(np.asarray(ball['point'], float), axis),
             'radius': float(ball['radius'])}
        pts = vertices[np.unique(triangles[np.asarray(r['triangles'] + r['islands'], dtype=int)].ravel())]
        snapped, notes_, before, after = geom.snap_surface(s, pts)
        dev = float(geom.distance(snapped, pts).max())
        out.append({'surface': snapped, 'fitted': s, 'faces': [], 'points': len(pts), 'fit_max': before,
                    'snapped_max': dev, 'snaps': notes_ + ['round read along, pairs %s' % [list(p) for p in pairs]],
                    'seam': sharp.seam_direction(snapped, pts), 'described': geom.describe(snapped),
                    '_support': pts, '_hole': None, '_carved': True, '_pairs_change': True})
        fl.log('  round %d (%d triangles, %d islands): pairs %s along it: carved as %s (%d STL vertices, %.4f mm '
               'off)' % (i, len(r['triangles']), len(r['islands']), [list(p) for p in pairs], geom.describe(snapped),
                         len(pts), dev))
    return out


def patchfit_module():
    """the grouping worker's patchfit.py (release/face-reduction/experiments/grouping/patchfit, or FEATURE_PATCHFIT)"""
    import importlib
    d = os.environ.get('FEATURE_PATCHFIT') or os.path.normpath(os.path.join(HERE, '..', 'grouping', 'patchfit'))
    if not os.path.exists(os.path.join(d, 'patchfit.py')):
        raise RuntimeError('sheets_fit needs patchfit.py in %s (or FEATURE_PATCHFIT)' % d)
    if d not in sys.path:
        sys.path.append(d)
    return importlib.import_module('patchfit')


# ------------------------------------------------------------------- fitted pieces' borders on their tangent walls

PIECE_EDGE_GAP = 0.02    # mm: a fitted piece's edge lies on a design surface when all of it is this close


def _shape_edges(shape):
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    out, exp = [], TopExp_Explorer(shape, TopAbs_EDGE)
    while exp.More():
        e = TopoDS.Edge_s(exp.Current())
        if not BRep_Tool.Degenerated_s(e) and not any(e.IsSame(q) for q in out):
            out.append(e)
        exp.Next()
    return out


def _edge_samples(e, n=25):
    """(parameters, points) along an edge's 3D curve"""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    c = BRepAdaptor_Curve(e)
    ts = np.linspace(c.FirstParameter(), c.LastParameter(), n)
    pts = []
    for t_ in ts:
        q = c.Value(float(t_))
        pts.append((q.X(), q.Y(), q.Z()))
    return ts, np.array(pts)


def _loosen(e, tol):
    """an edge's tolerance, and its vertices', raised to `tol` (never lowered)"""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.TopExp import TopExp
    b = BRep_Builder()
    if BRep_Tool.Tolerance_s(e) < tol:
        b.UpdateEdge(e, tol)
    for v in (TopExp.FirstVertex_s(e), TopExp.LastVertex_s(e)):
        if BRep_Tool.Tolerance_s(v) < tol:
            b.UpdateVertex(v, tol)


def piece_border_edges(design, face, gap=PIECE_EDGE_GAP):
    """[(edge, k, distance)]: the fitted piece's edges lying on design surface k within `gap` (its walls, and surfaces
    walls_of did not count: the STL's border vertices lie farther from them than its tolerance, Hebel's chamfer plane
    18)"""
    surfs = [d['surface'] for d in design]
    out = []
    for e in _shape_edges(face):
        _, pts = _edge_samples(e)
        best = None
        for k, s in enumerate(surfs):
            g = float(geom.distance(s, pts).max())
            if g <= gap and (best is None or g < best[1]):
                best = (k, g)
        if best is not None:
            out.append((e, best[0], best[1]))
    return out


def exact_arc_tool(d, edges, grow, surfs=(), end_tol=0.02):
    """a round cut at its tangent arc (d['_arc'], a cylinder) whose length ends on fitted pieces' borders: the
    cylinder face between its two tangent lines, ended there by the pieces' own border edges (those very edges, given
    a curve on the cylinder, so the split shares them with the pieces, as the faces beside a carved round share its
    edges) and, at an end with none, by a cross-section `grow` past its support. None when an end's borders do not
    run as one chain from one tangent line to the other (within `end_tol` mm)."""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeVertex
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepLib import BRepLib
    from OCP.Geom import Geom_CylindricalSurface
    from OCP.Geom2d import Geom2d_Line
    from OCP.Geom2dAPI import Geom2dAPI_Interpolate
    from OCP.TColgp import TColgp_HArray1OfPnt2d
    from OCP.TColStd import TColStd_HArray1OfReal
    from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED
    from OCP.TopExp import TopExp
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS_Face, TopoDS_Wire
    from OCP.gp import gp_Ax3, gp_Dir, gp_Dir2d, gp_Pnt, gp_Pnt2d
    s = d['surface']
    if s['kind'] != 'cylinder' or d.get('_arc') is None or d['_arc'][0] != 'u' or not edges:
        return None
    u0, u1 = (float(q) for q in d['_arc'][1])
    a = geom.unit(np.asarray(s['axis'], float))
    x, _ = _axis_frame(a, d.get('seam'))
    p0 = np.asarray(s['point'], float)
    r = float(s['radius'])
    ax3 = gp_Ax3(gp_Pnt(*map(float, p0)), gp_Dir(*map(float, a)), gp_Dir(*map(float, x)))
    yd = ax3.YDirection()
    y = np.array([yd.X(), yd.Y(), yd.Z()])
    surf = Geom_CylindricalSurface(ax3, r)
    b = BRep_Builder()
    loc = TopLoc_Location()

    def uvr(pts_):
        rel = np.asarray(pts_, float).reshape(-1, 3) - p0
        h = rel @ a
        u = np.arctan2(rel @ y, rel @ x)
        u = u0 - 0.5 + np.mod(u - u0 + 0.5, 2 * math.pi)        # by the arc, not across the seam
        return u, h, np.linalg.norm(rel - np.outer(h, a), axis=1)

    def pnt(v_):
        q = BRep_Tool.Pnt_s(v_)
        return np.array([q.X(), q.Y(), q.Z()])

    def at(u, h):
        q = surf.Value(float(u), float(h))
        return np.array([q.X(), q.Y(), q.Z()])

    sup_h = uvr(d['_support'])[1]
    mid = 0.5 * (sup_h.min() + sup_h.max())
    ends = {'low': [], 'high': []}
    for e in edges:
        ts, pts = _edge_samples(e, 41)
        u, h, rho = uvr(pts)
        if u.min() < u0 - end_tol / r or u.max() > u1 + end_tol / r:
            return None
        ends['low' if h.mean() < mid else 'high'].append({
            'edge': e, 'ts': ts, 'u': u, 'h': h, 'gap': float(np.abs(rho - r).max()),
            'first': (TopExp.FirstVertex_s(e), float(u[0]), float(h[0])),
            'last': (TopExp.LastVertex_s(e), float(u[-1]), float(h[-1]))})
    corners, loops = {}, {}
    for end, items in ends.items():
        if not items:
            continue
        start_u, stop_u = (u0, u1) if end == 'low' else (u1, u0)
        it0 = min(items, key=lambda it: min(abs(it['first'][1] - start_u), abs(it['last'][1] - start_u)))
        cur = it0['first'] if abs(it0['first'][1] - start_u) <= abs(it0['last'][1] - start_u) else it0['last']
        if abs(cur[1] - start_u) * r > end_tol:
            return None
        corners[(end, 'u0' if end == 'low' else 'u1')] = (cur[0], cur[2])
        left, seq = list(items), []
        while left:
            step = None
            for it in left:
                if it['first'][0].IsSame(cur[0]):
                    step = (it, TopAbs_FORWARD, it['last'])
                    break
                if it['last'][0].IsSame(cur[0]):
                    step = (it, TopAbs_REVERSED, it['first'])
                    break
            if step is None:
                return None                     # the end's borders are not one chain
            left.remove(step[0])
            seq.append((step[0], step[1]))
            cur = step[2]
        if abs(cur[1] - stop_u) * r > end_tol:
            return None
        corners[(end, 'u1' if end == 'low' else 'u0')] = (cur[0], cur[2])
        loops[end] = seq
    # the border edges' curves on the cylinder, in their own parameters (the 3D curve's), tolerance twice their gap
    for seq in loops.values():
        for it, _ in seq:
            n_ = len(it['ts'])
            p2 = TColgp_HArray1OfPnt2d(1, n_)
            par = TColStd_HArray1OfReal(1, n_)
            for i in range(n_):
                p2.SetValue(i + 1, gp_Pnt2d(float(it['u'][i]), float(it['h'][i])))
                par.SetValue(i + 1, float(it['ts'][i]))
            ip = Geom2dAPI_Interpolate(p2, par, False, 1e-9)
            ip.Perform()
            if not ip.IsDone():
                return None
            tol = max(2 * it['gap'], 1e-5)
            b.UpdateEdge(it['edge'], ip.Curve(), surf, loc, max(tol, BRep_Tool.Tolerance_s(it['edge'])))
            b.Range(it['edge'], surf, loc, float(it['ts'][0]), float(it['ts'][-1]))
            _loosen(it['edge'], tol)
    new_edges = []
    for end in ('low', 'high'):
        if end in loops:
            continue
        h_end = float(sup_h.min() - grow) if end == 'low' else float(sup_h.max() + grow)
        va = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, at(u0, h_end)))).Vertex()
        vb = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, at(u1, h_end)))).Vertex()
        mk = BRepBuilderAPI_MakeEdge(Geom2d_Line(gp_Pnt2d(0.0, h_end), gp_Dir2d(1.0, 0.0)), surf, va, vb, u0, u1)
        if not mk.IsDone():
            return None
        corners[(end, 'u0')], corners[(end, 'u1')] = (va, h_end), (vb, h_end)
        loops[end] = [({'edge': mk.Edge()}, TopAbs_FORWARD if end == 'low' else TopAbs_REVERSED)]
        new_edges.append(mk.Edge())
    rulings = {}
    for side, u in (('u0', u0), ('u1', u1)):
        (vl, hl), (vh, hh) = corners[('low', side)], corners[('high', side)]
        if hh - hl <= 1e-6:
            return None
        for v_, h_ in ((vl, hl), (vh, hh)):
            dist = float(np.linalg.norm(pnt(v_) - at(u, h_)))
            if dist > end_tol:
                return None
            if BRep_Tool.Tolerance_s(v_) < 2 * dist + 1e-6:
                b.UpdateVertex(v_, 2 * dist + 1e-6)
        mk = BRepBuilderAPI_MakeEdge(Geom2d_Line(gp_Pnt2d(u, 0.0), gp_Dir2d(0.0, 1.0)), surf, vl, vh, hl, hh)
        if not mk.IsDone():
            return None
        rulings[side] = mk.Edge()
        new_edges.append(mk.Edge())
    w = TopoDS_Wire()
    b.MakeWire(w)
    for it, ori in loops['low']:
        b.Add(w, it['edge'].Oriented(ori))
    b.Add(w, rulings['u1'].Oriented(TopAbs_FORWARD))
    for it, ori in loops['high']:
        b.Add(w, it['edge'].Oriented(ori))
    b.Add(w, rulings['u0'].Oriented(TopAbs_REVERSED))
    w.Closed(True)
    f = TopoDS_Face()
    b.MakeFace(f, surf, loc, 1e-7)
    b.Add(f, w)
    for e in new_edges:
        BRepLib.BuildCurves3d_s(e)
        # the tangent lines lie on the surfaces beside the round within TOUCH: loose enough that the split finds
        # them there, as a carved round's edges (loosen_arc_edges)
        _, pts = _edge_samples(e, 9)
        near = [float(geom.distance(s_, pts).max()) for s_ in surfs]
        near = [g for g in near if g <= 1e-3]
        _loosen(e, max([1e-5] + [2 * g for g in near]))
    if not BRepCheck_Analyzer(f).IsValid():
        return None
    return f


def exact_borders(fits, design):
    """For the fitted regions (fit_region's results, None or not ok where unfitted), all at once (a round may end on
    pieces of two regions: Hebel's R2, one at each end), the pieces that meet a wall tangentially: each edge of theirs
    that lies on a design surface loosened to twice its gap (their walls run on past them: facet_sheets clips none),
    and each cylinder round they continue (a curved tangent wall) given an exact tool ending on their borders
    (exact_arc_tool). Pieces with crease walls only stay as they were (Hebelhalter's, which Fusion took). Regions whose round cannot be so cut are marked not ok (their facet
    sheet), and the rest tried again without them. (shapes, joined, exact): each round's tool with the pieces that
    share its edges as one shape, so the split does not intersect faces that only touch along those edges; the
    (region, piece) pairs in them; the rounds cut so."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.TopoDS import TopoDS_Compound
    surfs = [d['surface'] for d in design]
    on = {}
    for i, fr in enumerate(fits):
        if fr is None or not fr['ok']:
            continue
        for j, piece in enumerate(fr['pieces']):
            on[(i, j)] = piece_border_edges(design, piece['shape']) if piece['tangent_walls'] else []
            for e_, k, g in on[(i, j)]:
                _loosen(e_, max(2 * g, 1e-5))
    while True:
        active = [i for i, fr in enumerate(fits) if fr is not None and fr['ok']]
        tangent_to, by_wall, users = {}, {}, {}
        for i in active:
            for j, piece in enumerate(fits[i]['pieces']):
                for w in piece['tangent_walls']:
                    if surfs[w]['kind'] != 'plane':
                        tangent_to.setdefault(w, set()).add(i)
                for e_, k, g in on[(i, j)]:
                    if k in piece['tangent_walls'] and surfs[k]['kind'] != 'plane':
                        by_wall.setdefault(k, []).append(e_)
                        users.setdefault(k, set()).add((i, j))
        exact, bad = {}, {}
        for k in sorted(tangent_to):
            missing = [(i, j) for i in tangent_to[k] for j, piece in enumerate(fits[i]['pieces'])
                       if k in piece['tangent_walls'] and (i, j) not in users.get(k, set())]
            f_ = None if missing else exact_arc_tool(design[k], by_wall.get(k, []), GROW, surfs)
            if f_ is None:
                for i in tangent_to[k]:
                    bad[i] = 'a piece continues round %d, whose tool cannot end on its border' % k
            else:
                exact[k] = f_
        joined = sorted(set().union(*[users[k] for k in exact])) if exact else []
        for a_ in range(len(joined)):
            for b_ in range(a_ + 1, len(joined)):
                (i, j), (i2, j2) = joined[a_], joined[b_]
                dss = BRepExtrema_DistShapeShape(fits[i]['pieces'][j]['shape'], fits[i2]['pieces'][j2]['shape'])
                if dss.IsDone() and dss.Value() < 0.01:
                    bad[i] = bad[i2] = 'its pieces touch others that a round ends on: one shape would not join them'
        for i, j in joined:
            if not BRepCheck_Analyzer(fits[i]['pieces'][j]['shape']).IsValid():
                bad[i] = 'a piece is not valid with its borders on a round'
        if not bad:
            break
        for i, why in bad.items():
            fits[i] = dict(fits[i], ok=False, why=why)
    # one shape per group of rounds and pieces that share edges
    group = {}
    for k in exact:
        group[k] = {('w', k)} | {('p',) + ij for ij in users[k]}
    merged = []
    for k in sorted(group):
        g = set(group[k])
        for m in [m for m in merged if m & g]:
            g |= m
            merged.remove(m)
        merged.append(g)
    shapes = []
    b = BRep_Builder()
    for g in merged:
        comp = TopoDS_Compound()
        b.MakeCompound(comp)
        for item in sorted(g, key=str):
            b.Add(comp, exact[item[1]] if item[0] == 'w' else fits[item[1]]['pieces'][item[2]]['shape'])
        shapes.append(comp)
    return shapes, set(joined), sorted(exact)


def facet_sheets(design, vertices, triangles, min_triangles=20, tol=0.005, fit=False, boxes=None, margin=0.0,
                 tangent_mode='exact', boxes_fitted_only=False, dropped=None, clip_segments=False):
    """(tools, triangles, notes, clip, info): per free-form region (sheet_regions), with `fit` the grouping worker's
    fitted pieces (patchfit.fit_region: smooth C2 B-spline faces, no kinked knot lines, so no Fusion splits; ending on
    their walls with margin 0), else, or where the fit fails, one facet sheet. `tangent_mode` (sheets_fit_tangent),
    for pieces that meet a wall tangentially: "exact" (exact_borders: their edges there loosened, the rounds they
    continue ending exactly on their borders; the facet sheet where that fails), "auto" (the facet sheet where a piece
    continues a round), "sheet" (the facet sheet wherever a piece has a tangent wall), "fit" (as fitted).
    `boxes_fitted_only` (sheet_boxes_fitted_only): a box keeps its regions only when the fit takes every one of them,
    exact borders included; the others' regions stay blend patches, as the first pass left them, and the boxes go to
    `dropped` (a list) for the blend list. In 1a a refused fit in a box gave the trigger (018) 864 + 904 facet
    triangles and the slide block (017) 64 + 314 with an invalid solid."""
    import importlib
    sharp.corners_module()
    sh = importlib.import_module('sheets')
    origin = []
    regions, patches = sheet_regions(design, vertices, triangles, min_triangles, boxes=boxes, origin=origin)
    tools, tris, notes, clip, info = [], set(), [], {}, []
    surfs = [d['surface'] for d in design]
    pf = patchfit_module() if fit and regions else None
    fits = [None] * len(regions)
    if pf is not None:
        for i, reg in enumerate(regions):
            t0 = time.perf_counter()
            try:
                fr = pf.fit_region(vertices, triangles, reg, design, tol=tol, margin=margin)
            except Exception as error:      # noqa: BLE001 - the fit failing: the facet sheet, as a refused fit
                fr = {'ok': False, 'pieces': [], 'why': 'the fit failed (%s: %s)' % (type(error).__name__, error)}
            fr['seconds'] = time.perf_counter() - t0
            if fr['ok'] and tangent_mode == 'sheet' and any(piece['tangent_walls'] for piece in fr['pieces']):
                fr = dict(fr, ok=False, why='a piece meets a wall tangentially (sheets_fit_tangent: sheet)')
            if fr['ok'] and tangent_mode == 'auto' and any(
                    surfs[w]['kind'] != 'plane' for piece in fr['pieces'] for w in piece['tangent_walls']):
                # a piece carrying a round on past the round's end: no shared edge with it in the split (Hebel)
                fr = dict(fr, ok=False, why='a piece continues a round tangentially')
            fits[i] = fr
    fitted0 = list(fits)
    gone = set()

    def drop_boxes():
        """(boxes_fitted_only) the boxes with a region not fitted: all their regions dropped; the new ones"""
        bad = {origin[i] for i in range(len(regions)) if origin[i] is not None and origin[i] not in gone
               and not (fits[i] is not None and fits[i]['ok'])}
        for i in range(len(regions)):
            if origin[i] in bad:
                why = (fits[i] or {}).get('why', 'not fitted') if not (fits[i] is not None and fits[i]['ok']) else \
                    'another region of its box was not fitted'
                fits[i] = {'ok': False, 'pieces': [], 'dropped': True, 'why': why}
        gone.update(bad)
        if bad:
            fl.log('  boxes with a region the fit did not take, left out: %s' % [boxes[b] for b in sorted(bad)])
        return bad
    if boxes_fitted_only and boxes:
        drop_boxes()
    shapes, joined, exact = [], set(), []
    if pf is not None and tangent_mode == 'exact':
        shapes, joined, exact = exact_borders(fits, design)
        while boxes_fitted_only and boxes and drop_boxes():
            # again from the fits as fitted, without the dropped boxes' regions (exact_borders refused one of theirs)
            fits[:] = [fits[i] if (fits[i] is not None and fits[i].get('dropped')) else fitted0[i]
                       for i in range(len(regions))]
            shapes, joined, exact = exact_borders(fits, design)
        for k in exact:
            design[k]['_exact_tool'] = True
        if exact:
            fl.log('  rounds %s end exactly on the fitted pieces\' borders (%d pieces with them, %d shape(s))' % (
                exact, len(joined), len(shapes)))
    tools.extend(shapes)
    for i, reg in enumerate(regions):
        fr = fits[i]
        if fr is not None and fr['ok']:
            for j, piece in enumerate(fr['pieces']):
                ids = [int(x) for x in piece['triangles']]
                if (i, j) not in joined:
                    tools.append(piece['shape'])
                tris |= set(ids)
                info.append((set(ids), [w for w in piece['walls'] if w not in piece['tangent_walls']]))
                outline = np.array(pf.outline_of(triangles, ids), int).reshape(-1, 2)
                # ending on its walls (margin 0), a piece is closed off by them as a facet sheet is: its walls are
                # clipped at its border. With "exact", a piece that meets a wall tangentially is closed off as a carved
                # round is: its walls run on past its border, which lies on them, and a round it continues ends
                # exactly on it (exact_borders); one with crease walls only, as before.
                walls_ = piece['walls'] if margin <= 0 else piece['tangent_walls']
                if tangent_mode == 'exact' and piece['tangent_walls']:
                    walls_ = []         # all its walls run on past its border, which lies on them (exact_borders)
                for k in [w for w in walls_ if not (w in piece['tangent_walls']
                                                   and surfs[w]['kind'] == 'plane') and w not in exact]:
                    on_ = geom.distance(surfs[k], vertices[outline.ravel()]).reshape(-1, 2) <= tol
                    clip.setdefault(k, []).extend(vertices[outline[on_.all(axis=1)]].reshape(
                        (-1, 2, 3) if clip_segments else (-1, 3)).tolist())
                notes.append({'fitted': True, 'triangles': len(ids), 'walls': list(piece['walls']),
                              'tangent_walls': list(piece['tangent_walls']), 'exact_rounds': [
                                  k for k in exact if k in piece['tangent_walls']],
                              'fit': {k: piece['fit'].get(k) for k in ('max_mm', 'rms_mm', 'surface_to_stl_max_mm',
                                                                       'poles')}})
                fl.log('  fitted piece: %d triangles, walls %s (tangent %s), STL vertices within %.4f mm, '
                       'between %.4f mm (%.1f s)' % (len(ids), piece['walls'], piece['tangent_walls'],
                                                     piece['fit']['max_mm'], piece['fit']['surface_to_stl_max_mm'],
                                                     fr['seconds']))
            continue
        if fr is not None and fr.get('dropped'):
            fl.log('  region of %d triangles left as a blend patch (%s)' % (len(reg), fr['why']))
            continue
        if fr is not None:
            fl.log('  region of %d triangles not fitted (%s): facet sheet' % (len(reg), fr['why']))
        r = sh.facet_sheet(vertices, triangles, reg, design, tol)
        if r is None or not r['valid']:
            fl.log('  facet sheet over %d triangles: %s, left out' % (len(reg), 'none' if r is None else 'invalid'))
            continue
        from collections import Counter
        edges = Counter()
        for t_ in r['triangles']:
            a_, b_, c_ = (int(x) for x in triangles[t_])
            for u_, v_ in ((a_, b_), (b_, c_), (c_, a_)):
                edges[(min(u_, v_), max(u_, v_))] += 1
        outline = np.array([e for e, n_ in edges.items() if n_ == 1], dtype=int).reshape(-1, 2)
        walls = []
        for k, s in enumerate(surfs):
            on_ = geom.distance(s, vertices[outline.ravel()]).reshape(-1, 2) <= tol
            both = outline[on_.all(axis=1)]
            if len(both) >= 2:
                walls.append(k)
                clip.setdefault(k, []).extend(vertices[both].tolist())
        loosened, worst = loosen_sheet_border(r['shape'], surfs, walls)
        tools.append(r['shape'])
        tris |= set(int(t) for t in r['triangles'])
        info.append((set(int(t) for t in r['triangles']), walls))
        rec = {k: r[k] for k in ('snapped', 'max_move', 'free_edges', 'outline_edges', 'pieces', 'valid')}
        rec.update(triangles=len(r['triangles']), skipped=len(r['skipped']), walls=walls, loosened=loosened,
                   loosened_max=worst)
        notes.append(rec)
        fl.log('  facet sheet: %d triangles (%d skipped), %d border vertices snapped (max %.4f mm), %d free edges of '
               '%d outline edges, %d piece(s); walls it borders: %s; %d border edges on curved walls loosened to %.1e '
               'mm at most' % (rec['triangles'], rec['skipped'], rec['snapped'], rec['max_move'], rec['free_edges'],
                               rec['outline_edges'], rec['pieces'], walls, loosened, worst))
    if dropped is not None:
        dropped.extend([list(map(float, boxes[b])) for b in sorted(gone)])
    return tools, tris, notes, {k: _clip_array(v) for k, v in clip.items()}, info


def _clip_array(v):
    """a wall's border clip as an array: facet sheets give segments (m, 2, 3), fitted pieces points (n, 3); a list
    mixing both (022) is taken as points"""
    try:
        return np.asarray(v, float)
    except ValueError:
        return np.asarray([p for item in v for p in (item if np.ndim(item) == 2 else [item])], float).reshape(-1, 3)


def carve_bounded(design, vertices, triangles, lo, hi, margin, grow=GROW, stl=None, jobs=1, prefix=None,
                  extra=(), sheet_tris=frozenset(), clip=None, sheets_info=(), extend0=None, vertex_mixed=False,
                  split_guard=False, mixed_cap=None, mixed_undo=False):
    """(split, cells, votes, notes): sharp.carve with bounded tools, split again with full extent for tools whose
    internal faces touch the STL. `split_guard` (opt-in): a re-split that loses cells is undone (guarded).
    `mixed_cap` (opt-in mixed_split_cap): once a split has more cells than this, no further mixed round runs, and the
    cells still mixed are decided by their votes, as after the last round; with `mixed_undo` (mixed_split_cap_undo) a
    mixed round whose split passes the cap is undone, so no split past the cap is classified"""
    from scipy.spatial import cKDTree
    notes = {'grow': grow}
    t0 = time.perf_counter()
    # footprints reach the design edges the blends replaced (corner_feet), from the first split on
    first_extend = {k: np.asarray(v, float) for k, v in (extend0 or {}).items()}
    shape, how = split(design, lo, hi, margin, grow, extend=first_extend, extra=extra, clip=clip)
    cells = fl.items(shape, fl.TopAbs_SOLID)
    notes['split_seconds'] = round(time.perf_counter() - t0, 1)
    notes['tools_bounded'] = how.count('bounded')
    notes['tools_whole'] = how.count('whole')
    inner = internal_faces(cells)
    notes['cells_first'] = len(cells)
    notes['internal_faces_first'] = len(inner)
    fl.log('bounded split: %d cells in %.1f s (%d tools bounded, %d whole), %d internal faces' % (
        len(cells), notes['split_seconds'], notes['tools_bounded'], notes['tools_whole'], len(inner)))
    whole, extend, tries = set(), dict(first_extend), {}
    tree = cKDTree(vertices) if inner else None
    notes['resplits'] = []
    # facet sheets: which sheet each of their triangles belongs to, and the walls each sheet's border lies on
    sheet_tri_ids = sorted(t_ for tris_, _ in sheets_info for t_ in tris_)
    sheet_of_tri = {t_: i for i, (tris_, _) in enumerate(sheets_info) for t_ in tris_}
    sheet_locator = fl.MeshLocator(vertices, triangles[sheet_tri_ids]) if sheet_tri_ids else None
    sheet_of = [sheet_of_tri[t_] for t_ in sheet_tri_ids]          # locator row -> sheet
    walls_of_tri = {t_: list(sheets_info[i][1]) for t_, i in sheet_of_tri.items()}
    surfs_ = [d['surface'] for d in design]

    def apply(need):
        """each surface reaches across the cells it must cross (their boxes' corners join its footprint); after three
        extensions it is whole. Whole at once cut the entire part again: on Hebelhalter that brought back 7,557 of the
        11,109 cells."""
        n_ext = n_whole = 0
        for si, ks in need.items():
            if si in whole:
                continue
            tries[si] = tries.get(si, 0) + 1
            if tries[si] > 3:
                whole.add(si)
                n_whole += 1
                continue
            corners = []
            for k in ks:
                clo, chi = sharp.bbox(cells[k])
                corners.append(np.array([[x, y, z] for x in (clo[0], chi[0]) for y in (clo[1], chi[1])
                                         for z in (clo[2], chi[2])]))
            extend[si] = np.vstack([extend[si]] + corners) if si in extend else np.vstack(corners)
            n_ext += 1
        return n_ext, n_whole

    def resplit():
        s_, h_ = split(design, lo, hi, margin, grow, frozenset(whole), extend, extra=extra, clip=clip)
        return s_, h_, fl.items(s_, fl.TopAbs_SOLID)
    broken = set()                  # (split_guard) tools whose extension broke the splitter: kept as they were
    near = None                     # (performance) OnSurface, made at the first check

    def restore(state):
        extend.clear()
        extend.update(state[0])
        whole.clear()
        whole.update(state[1])
        tries.clear()
        tries.update(state[2])

    def guarded(need, before):
        """(split_guard) `need` applied and the part split again. A tool reaching further can only divide cells, so
        a split with fewer cells failed (OCC's splitter reported done and left the stock whole, one cell and no
        internal faces, on 012 and 023): it is undone and the extensions are tried in halves on top of those that
        held. An extension that breaks the splitter on its own keeps its tool's earlier extent and is not asked
        again. (shape, how, cells, extended, whole) of the last split that held, or None"""
        snap = (dict(extend), set(whole), dict(tries))
        n_ext, n_whole = apply(need)
        s_, h_, c_ = resplit()
        if len(c_) >= before:
            return s_, h_, c_, n_ext, n_whole
        restore(snap)
        lost, before0, splits = len(c_), before, 1
        held, n_ext, n_whole = None, 0, 0
        keys = sorted(need)
        groups = [keys[:len(keys) // 2], keys[len(keys) // 2:]] if len(keys) > 1 else []
        if len(keys) == 1:
            broken.update(keys)
        while groups:
            g = groups.pop(0)
            if splits >= GUARD_SPLITS:
                broken.update(g)
                continue
            snap = (dict(extend), set(whole), dict(tries))
            e_, w_ = apply({k: need[k] for k in g})
            s_, h_, c_ = resplit()
            splits += 1
            if len(c_) >= before:
                held, before = (s_, h_, c_), len(c_)
                n_ext, n_whole = n_ext + e_, n_whole + w_
                continue
            restore(snap)
            if len(g) == 1:
                broken.add(g[0])
            else:
                groups[:0] = [g[:len(g) // 2], g[len(g) // 2:]]
        notes.setdefault('split_guard', []).append({'tools': len(keys), 'cells_before': before0, 'cells_after': lost,
                                                   'splits': splits, 'held': held is not None,
                                                   'broken': sorted(broken)})
        fl.log('  split guard: the split lost cells (%d -> %d): %d splits on halves of %d tools, %s; tools kept as they '
               'were: %s' % (before0, lost, splits, len(keys), ('%d cells' % len(held[2])) if held else 'none held',
                             sorted(broken)))
        return None if held is None else held + (n_ext, n_whole)
    for rnd in range(4):
        # tools that end inside a cell where the STL has a face on them: extended across that cell
        if not inner:
            break
        t1 = time.perf_counter()
        sis = face_indices(inner, design)       # (performance) once for both checks
        if near is None:
            near = OnSurface(surfs_, vertices)  # (performance) once for every round
        need = touching_tools(inner, design, vertices, triangles, tree, sis=sis, near=near)
        if sheet_locator is not None:
            # a sheet that ends inside a cell: the walls its border lies on, extended across that cell
            for i, ks in sheet_face_cells(inner, surfs_, sheet_locator, sheet_of, sis=sis).items():
                for w in sheets_info[i][1]:
                    need.setdefault(w, set()).update(ks)
        need = {si: ks for si, ks in need.items() if si not in whole and si not in broken}
        if not need:
            break
        if split_guard:
            t2 = time.perf_counter()
            r_ = guarded(need, len(cells))
            if r_ is None:
                break
            shape, how, cells, n_ext, n_whole = r_
        else:
            n_ext, n_whole = apply(need)
            t2 = time.perf_counter()
            shape, how, cells = resplit()
        inner = internal_faces(cells)
        notes['resplits'].append({'extended': n_ext, 'whole': n_whole, 'check_seconds': round(t2 - t1, 1),
                                  'split_seconds': round(time.perf_counter() - t2, 1), 'cells': len(cells),
                                  'internal_faces': len(inner)})
        fl.log('  %d tools end inside cells on the STL: %d extended, %d whole; split again: %d cells in %.1f s, '
               '%d internal faces' % (len(need), n_ext, n_whole, len(cells), time.perf_counter() - t2, len(inner)))
    t3 = time.perf_counter()
    inside = fl.Inside(vertices, triangles)
    # the split goes through a .brep whatever `jobs` is: the cells' order (and so each cell's seed) is the file's, so
    # one process and several give the same votes
    brep = (prefix + '-split.brep') if (stl and prefix) else None

    memo = {}                   # cell signature -> (inside, samples): votes of cells a re-split left as they were
    seeds = []
    notes['classified'] = []

    def classify(shape_):
        nonlocal cells, seeds
        if brep and len(cells) >= PARALLEL_MIN:
            write_brep(shape_, brep)
            cells = fl.items(read_brep(brep), fl.TopAbs_SOLID)      # the order the workers see
        keys = [cell_key(c) for c in cells]
        seeds = [cell_seed(key) for key in keys]
        todo = [k for k, key in enumerate(keys) if key not in memo]
        new = classify_cells(cells, inside, jobs=jobs, brep=brep, stl=stl, seeds=seeds, todo=todo,
                             vertices=vertices if vertex_mixed else None)
        for k, r in new.items():
            memo[keys[k]] = r
        notes['classified'].append({'cells': len(cells), 'sampled': len(todo), 'reused': len(cells) - len(todo)})
        return votes_of([memo[key] for key in keys])
    votes, counts = classify(shape)
    notes['classify_jobs'] = jobs
    notes['mixed_rounds'] = []
    from blendfind import classify_triangles
    tri_owner, _ = classify_triangles(vertices, triangles, [d['surface'] for d in design])
    if sheet_tris:
        tri_owner[np.asarray(sorted(sheet_tris), dtype=int)] = -2
    tri_pts = vertices[triangles]
    tri_box = (tri_pts.min(axis=1), tri_pts.max(axis=1))
    blend_done = set()
    for rnd in range(6):
        if mixed_cap and len(cells) > mixed_cap:
            # (mixed_split_cap) the split is past the cap: no further mixed round; the cells still mixed are decided by
            # their votes, as after the last round
            notes['mixed_cells'] = sum(1 for v, n in zip(votes, counts) if is_mixed(v, n))
            notes['mixed_split_capped'] = {'round': rnd + 1, 'cells': len(cells), 'cap': mixed_cap}
            fl.log('  mixed rounds stop: the split has %d cells, over mixed_split_cap %d; %d mixed cells go by their '
                   'votes' % (len(cells), mixed_cap, notes['mixed_cells']))
            break
        # a mixed cell straddles a real face: the surfaces that should cut it, extended across it, and split again
        need = straddling_tools(cells, votes, counts, whole, tri_owner, vertices, triangles,
                                [d['surface'] for d in design], inside, tri_box, blend_done=frozenset(blend_done),
                                seeds=seeds, sheet_walls=walls_of_tri)
        for key in [k_ for k_ in need if isinstance(k_, tuple)]:
            blend_done.add(key[1])
            del need[key]
        mixed = sum(1 for v, n in zip(votes, counts) if is_mixed(v, n))
        if not need:
            notes['mixed_cells'] = mixed
            break
        # (mixed_split_cap_undo) the split, its extensions and votes as they are, to come back to
        before_ = (shape, how, cells, (dict(extend), set(whole), dict(tries))) if (mixed_cap and mixed_undo) else None
        if split_guard:
            t4 = time.perf_counter()
            need = {si: ks for si, ks in need.items() if si not in broken}
            r_ = guarded(need, len(cells)) if need else None
            if r_ is None:
                notes['mixed_cells'] = mixed
                break
            shape, how, cells, n_ext, n_whole = r_
        else:
            n_ext, n_whole = apply(need)
            t4 = time.perf_counter()
            shape, how, cells = resplit()
        if before_ is not None and len(cells) > mixed_cap:
            # (mixed_split_cap_undo) the round's split passed the cap: undone, and the cells still mixed go by their
            # votes, so no split past the cap is classified (on 023, 29,510 cells took 13 min to classify, then 18 min
            # in the zone pass)
            notes['mixed_split_capped'] = {'round': rnd + 1, 'cells': len(cells), 'cap': mixed_cap, 'undone': True}
            fl.log('  mixed round %d undone: its split has %d cells, over mixed_split_cap %d; %d mixed cells go by '
                   'their votes' % (rnd + 1, len(cells), mixed_cap, mixed))
            shape, how, cells = before_[:3]
            restore(before_[3])
            notes['mixed_cells'] = mixed
            break
        votes, counts = classify(shape)
        notes['mixed_rounds'].append({'mixed_cells': mixed, 'extended': n_ext, 'whole': n_whole,
                                      'cells': len(cells), 'seconds': round(time.perf_counter() - t4, 1)})
        fl.log('  %d mixed cells: %d tools extended, %d whole; split again: %d cells (%d sampled, %d votes reused)' % (
            mixed, n_ext, n_whole, len(cells), notes['classified'][-1]['sampled'], notes['classified'][-1]['reused']))
    else:
        notes['mixed_cells'] = sum(1 for v, n in zip(votes, counts) if is_mixed(v, n))
    notes['cells'] = len(cells)
    notes['internal_faces'] = len(internal_faces(cells))
    notes['tools_made_whole'] = sorted(whole)
    notes['tools_extended'] = sorted(extend)
    notes['classify_seconds'] = round(time.perf_counter() - t3, 1)
    fl.log('classified %d cells in %.1f s, %d mixed' % (len(cells), notes['classify_seconds'], notes['mixed_cells']))
    return shape, cells, votes, notes


def kernel_check(shape):
    """the engine's final check (flatface.rebuild_kernel.self_check): faces, edges and vertices that meet where they
    are not joined, and edges too short for their tolerances; True when it finds nothing"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Check
    check = BRepAlgoAPI_Check()
    check.SetData(shape, True, True)
    check.SetRunParallel(False)             # one thread: the route's workers already fill the machine
    check.Perform()
    return bool(check.IsValid())


def group_sheets(shape, vertices, triangles):
    """(merged or None, stage): the shipped grouping pass (flatface.grouping.merge_smooth_patches, Demeshify 0.6.0's
    opt-in "Merge smooth facet patches"), read-only from the engine at FEATURE_ENGINE_ROOT (default: four folders up).
    Hebelhalter's 725-triangle sheet: 756 -> 36 faces, valid, 11 s, the solid unchanged against the STL."""
    root = os.environ.get('FEATURE_ENGINE_ROOT') or os.path.normpath(os.path.join(HERE, '..', '..', '..', '..'))
    if root not in sys.path:
        sys.path.append(root)
    try:
        from flatface.grouping.merge import merge_smooth_patches
    except Exception as error:      # noqa: BLE001 - no engine here: keep the facets
        return None, {'error': 'no grouping pass: %s' % error}
    try:
        return merge_smooth_patches(shape, vertices, triangles)
    except Exception as error:      # noqa: BLE001
        return None, {'error': str(error)}


def boundary_solid(cells, keep, drop_slivers=True):
    """sharp.boundary_solid_oriented with INTERNAL faces left out (a bounded tool ending inside a kept cell)"""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.BRepTools import BRepTools_ReShape
    from OCP.TopAbs import TopAbs_INTERNAL
    from OCP.TopExp import TopExp_Explorer
    clean = []
    for c, k in zip(cells, keep):
        if not k:
            clean.append(c)
            continue
        inner = []
        exp = TopExp_Explorer(c, fl.TopAbs_FACE)
        while exp.More():
            if exp.Current().Orientation() == TopAbs_INTERNAL:
                inner.append(exp.Current())
            exp.Next()
        if not inner:
            clean.append(c)
            continue
        rs = BRepTools_ReShape()
        for f in inner:
            rs.Remove(f)
        clean.append(rs.Apply(c))
    return sharp.boundary_solid_oriented(clean, keep, drop_slivers)


def unify_retry(solid, raw, prefix):
    """(shape, facts) when unify breaks a valid raw solid in memory, tried in turn, each kept only as the raw solid's
    own solids, shells and volume: unify after a STEP round trip of the raw solid (slide block's carved rounds: 886
    -> 148 faces); that result read back through STEP; unify keeping unmerged the raw edges where a piece of the
    merged boundary came apart as a shell of its own (Right magazine: two faces of an r 1.6 hole's wall; 70 edges
    kept, 2,722 -> 323 faces), read back through STEP. Else the raw solid."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_SHELL

    def same(f):
        return (f['valid'] and f['solids'] == raw['solids'] and f['shells'] == raw['shells']
                and abs(f['volume'] - raw['volume']) <= 1e-6 * abs(raw['volume']) + 0.01)

    def round_trip(shape, tag):
        path = prefix + '-%s.step' % tag
        fl.write_step(shape, path, tag)
        s = fl.read_step(path)
        return s, fl.check(s)

    healed, _ = round_trip(solid, 'raw')
    again = sharp.unify(healed)
    afacts = fl.check(again)
    fl.log('  unify after a STEP round trip: %s' % afacts)
    if same(afacts):
        return again, afacts
    back, bfacts = round_trip(again, 'unified')
    fl.log('  that read back through STEP: %s' % bfacts)
    if same(bfacts):
        return back, bfacts

    def area(s):
        g = GProp_GProps()
        BRepGProp.SurfaceProperties_s(s, g)
        return g.Mass()

    shells = sorted(fl.items(back, TopAbs_SHELL), key=area, reverse=True)
    boxes = []
    for s in shells[1:]:
        b = Bnd_Box()
        BRepBndLib.Add_s(s, b)
        b.Enlarge(0.5)
        boxes.append(b)
    if boxes:
        u = ShapeUpgrade_UnifySameDomain(healed, True, True, False)
        u.SetLinearTolerance(1e-6)
        u.SetAngularTolerance(1e-7)
        kept = 0
        for e in fl.items(healed, TopAbs_EDGE):
            b = Bnd_Box()
            BRepBndLib.Add_s(e, b)
            if any(not b.IsOut(x) for x in boxes):
                u.KeepShape(e)
                kept += 1
        u.Build()
        keep, kfacts = round_trip(u.Shape(), 'unified-keep')
        fl.log('  unify keeping %d raw edges where %d piece(s) came apart, read back through STEP: %s' % (
            kept, len(boxes), kfacts))
        if same(kfacts):
            return keep, kfacts
    fl.log('  unify failed: the raw solid kept')
    return solid, raw


def zone_jobs_args(zone_fix, config, prefix, cells):
    """(performance) the zone pass's workers, for a zone_fix that takes them (zone_fix_parallel.py): bounded_jobs, a
    work folder and the split these cells were read from; nothing for an older zone_fix, which runs as before"""
    import inspect
    if 'jobs' not in inspect.signature(zone_fix.zone_reclassify).parameters:
        return {}
    return {'jobs': int(config.get('bounded_jobs', 1)), 'workdir': (prefix + '-zone') if prefix else None,
            'cells_from': (prefix + '-split.brep') if (prefix and len(cells) >= PARALLEL_MIN) else None}


def main():
    split_only = '--split-only' in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    step, stl, prefix = args[0], args[1], args[2]
    config = json.load(open(args[3])) if len(args) > 3 else {}
    t0 = time.perf_counter()
    shape = fl.read_step(step)
    vertices, triangles = fl.read_stl(stl)
    design, faces, infos, owner = sharp.design_surfaces(shape, vertices, triangles, config)
    fl.log('design surfaces: %d' % len(design))
    if config.get('carve_split_rounds'):
        added = split_rounds(design, vertices, triangles)
        design.extend(added)
        fl.log('rounds whose pair changes along them, carved: %d' % len(added))
    if config.get('carved_arcs', True):
        fl.log('carved rounds cut exactly between their tangent lines: %d' % tangent_arcs(design))
    if config.get('design_arcs', True):
        # every other design round two design surfaces touch, as the carved ones (Hebel's R2 round)
        seen_ = config.get('design_arc_seen')
        fl.log('design rounds cut exactly between their tangent lines: %d' % tangent_arcs(
            design, carved_only=False, vertices=vertices, triangles=triangles,
            seen=(0.5 if seen_ is True else seen_) if seen_ else None))
    lo, hi = vertices.min(axis=0), vertices.max(axis=0)
    margin = float(config.get('stock_margin', 1.0))
    grow = float(config.get('bounded_grow', GROW))
    extra, sheet_tris, sheet_notes, clip, sheets_info = [], set(), [], {}, []
    dropped_boxes = []
    if config.get('sheets'):
        extra, sheet_tris, sheet_notes, clip, sheets_info = facet_sheets(
            design, vertices, triangles, int(config.get('sheet_min_triangles', 20)),
            fit=bool(config.get('sheets_fit')), boxes=config.get('sheet_boxes'),
            margin=float(config.get('sheets_fit_margin', 0.0)),
            tangent_mode=str(config.get('sheets_fit_tangent', 'exact')),
            boxes_fitted_only=bool(config.get('sheet_boxes_fitted_only')), dropped=dropped_boxes,
            clip_segments=bool(config.get('sheet_clip_segments')))
        if not config.get('sheet_clip', True):
            clip = {}
        sharp.SHEET_TRIANGLES = sheet_tris or None
    feet = {}
    if config.get('bounded_corner_feet'):
        tf = time.perf_counter()
        feet = corner_feet(design, vertices, triangles, sheet_tris=frozenset(sheet_tris))
        fl.log('corner feet: %d surfaces reach the design edges their blends replaced (%d points, %.1f s)' % (
            len(feet), sum(len(v) for v in feet.values()), time.perf_counter() - tf))
    split_shape, cells, votes, notes = carve_bounded(design, vertices, triangles, lo, hi, margin, grow, stl=stl,
                                                     jobs=int(config.get('bounded_jobs', 1)), prefix=prefix,
                                                     extra=extra, sheet_tris=frozenset(sheet_tris), clip=clip,
                                                     sheets_info=sheets_info, extend0=feet,
                                                     vertex_mixed=bool(config.get('bounded_vertex_mixed', True)),
                                                     split_guard=bool(config.get('split_guard')),
                                                     mixed_cap=(int(config['mixed_split_cap'])
                                                                if config.get('mixed_split_cap') else None),
                                                     mixed_undo=bool(config.get('mixed_split_cap_undo')))
    notes['sheets'] = sheet_notes
    if dropped_boxes:
        notes['sheet_boxes_dropped'] = dropped_boxes        # features_auto asks OCC for their blends again
    keep = [v is not None and v >= 0.5 for v in votes]
    notes.update(design_surfaces=len(design), kept=int(sum(keep)),
                 mixed=int(sum(1 for v in votes if v is not None and 0 < v < 1)),
                 unsampled=int(sum(v is None for v in votes)))
    tb = time.perf_counter()
    raw, nfaces = boundary_solid(cells, keep)
    notes['raw'] = fl.check(raw)
    notes['raw_faces'] = nfaces
    notes['votes'] = votes                  # per cell, in the .brep's order: to compare runs (1 job against several)
    notes['boundary_seconds'] = round(time.perf_counter() - tb, 1)
    fl.log('raw boundary: %s' % notes['raw'])
    if split_only:
        notes['seconds'] = round(time.perf_counter() - t0, 1)
        json.dump(fl.jsonable(notes), open(prefix + '-bounded.json', 'w'), indent=1)
        fl.log('split only: %s' % {k: v for k, v in notes.items() if k not in ('tools_made_whole', 'votes')})
        return
    sharp.ZONE_REACH = config.get('zone_reach', 'triangle')         # as sharp.main
    sharp.ZONE_RULE = config.get('zone_rule', 'wedge')
    sharp.ZONE_POINTS = bool(config.get('zone_points', False))
    if config.get('zone_pass', True):
        first, _ = boundary_solid(cells, keep)
        if config.get('zone_guards'):
            # (opt-in) the corner-solver's guarded pass (release/carve-corners/zone_fix.py): sharp.zone_reclassify
            # step for step with every guard off; true: all guards, a dict: those settings
            sharp.corners_module()
            import zone_fix
            g_ = config['zone_guards'] if isinstance(config['zone_guards'], dict) else None
            keep, zone_notes = zone_fix.zone_reclassify(
                cells, keep, design, vertices, triangles, first, guards=g_, **zone_jobs_args(zone_fix, config, prefix, cells))
            notes['zone_guards'] = {k: zone_notes.get(k) for k in ('guards', 'signs_changed', 'overruled_points',
                                                                     'kept_first', 'undone', 'undone_all')}
        else:
            keep, zone_notes = sharp.zone_reclassify(cells, keep, design, vertices, triangles, first=first)
        notes['zone_flipped'] = len(zone_notes.get('flipped', []))
        fl.log('zone pass: %d cells flipped, %d cells only near blends' % (notes['zone_flipped'],
                                                                         zone_notes.get('zone_only', 0)))
        if 'corner_rule' in zone_notes:
            notes['corner_rule'] = zone_notes['corner_rule']
        if config.get('blend_cells'):
            keep = sharp.blend_cells_pass(cells, keep, design, vertices, triangles, zone_notes,
                                          rounds=True if config.get('blend_cells_rounds') else None)
            notes['blend_cells'] = zone_notes.get('blend_cells')
    if config.get('consumed_faces'):
        notes['keep'] = [bool(k) for k in keep]     # (opt-in) the classes after the zone pass, for consumed_retry.py
    solid, nfaces = boundary_solid(cells, keep)
    raw = fl.check(solid)
    merged = sharp.unify(solid)
    facts = fl.check(merged)
    if not facts['valid'] and raw['valid']:
        fl.log('unify failed in memory: %s' % facts)
        merged, facts = unify_retry(solid, raw, prefix)
    if any(not n.get('fitted') for n in sheet_notes) and config.get('group_sheets', True):
        # the facet sheets' triangle faces merged into single faces with exact borders by the shipped grouping pass
        fl.write_step(merged, prefix + '-sharp-facets.step', 'sharp, facet sheets')
        grouped, gstage = group_sheets(fl.read_step(prefix + '-sharp-facets.step'), vertices, triangles)
        notes['grouping'] = gstage
        if grouped is not None:
            gfacts = fl.check(grouped)
            # the pass's own guard scales with its chord-error estimate, which on a sharp solid measures the blends
            # still missing (Hebelhalter: 0.285 mm, a 0.427 mm guard): hold its faces to the STL route's own limit
            # instead, and to the engine's final check (self-interference), which the pass does not run (the
            # grouping worker: 5 of 19 merged parts in 0.6.0 failed it)
            to_stl = gstage.get('face_to_stl_max_mm')
            tol_ = float(config.get('group_sheets_tol', 0.0133))
            selfcheck = kernel_check(grouped)
            fl.log('facet sheets grouped: %d -> %d faces, %s; faces %s mm from the STL (limit %.4f), self-check %s' % (
                facts['faces'], gfacts['faces'], gfacts, to_stl, tol_, 'passed' if selfcheck else 'FAILED'))
            if gfacts['valid'] and gfacts['solids'] == facts['solids'] and to_stl is not None and to_stl <= tol_ \
                    and selfcheck:
                merged, facts = grouped, gfacts
            else:
                fl.log('  kept the facets')
        else:
            fl.log('facet sheets not grouped: %s' % {k: gstage.get(k) for k in ('patches', 'refused')})
    fl.write_step(merged, prefix + '-sharp.step', 'sharp')
    notes['seconds'] = round(time.perf_counter() - t0, 1)
    json.dump(fl.jsonable({'raw': raw, 'unified': facts, 'cells': len(cells), 'kept': int(sum(keep)),
                           'bounded': notes, 'seconds': notes['seconds']}),
              open(prefix + '-sharp.json', 'w'), indent=1)
    json.dump(fl.jsonable([{k: v for k, v in d.items() if not k.startswith('_')} for d in design]),
              open(prefix + '-surfaces.json', 'w'), indent=1)
    fl.log('sharp solid (bounded carve): %s in %.1f s' % (facts, notes['seconds']))


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--classify':
        classify_worker(sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5]), int(sys.argv[6]), int(sys.argv[7]),
                        sys.argv[8], len(sys.argv) > 9 and sys.argv[9] == '1', len(sys.argv) > 10 and sys.argv[10] == 'subset')
    else:
        main()
