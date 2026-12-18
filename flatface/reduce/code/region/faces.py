"""A new face on a surface S bounded by a region's border segments; edges shared with the re-trimmed neighbours.

Curves:
- a tangent segment keeps its curve on D (borders.build_curves: on D within 1e-7 mm, near the STL); its pcurve on S
  is that curve's projection;
- a crease segment's curve becomes the crossing of S with D (both pcurves exact), followed from its vertices.
Every curve's 3D ends sit on the segment's end vertices (shared with the faces meeting there, never moved). Each
pcurve's ends are snapped: on D to the parameters D's old wire has at those vertices (the old edges' pcurves), on S
to the vertices' feet on S, so wires join exactly in the parameters; an edge states as its tolerance the largest gap
between its 3D curve and either pcurve's image (measured), and its vertices are loosened to it if needed.

The face's wires follow the region's loops (the region on the left seen from outside); on a surface whose own normal
points inwards (sense -1) the loops are reversed and the face is reversed. A band (two loops, each once round a
u-periodic surface) gets a seam edge between a segment end on each loop.

Shared vertices are only ever loosened, and VertexGuard puts them back when a region is refused. Old edges and faces
are never changed: new edges, new faces, re-trimmed copies of neighbours.
"""
from __future__ import annotations

import numpy as np
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.gp import gp_Pnt
from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Edge

import surgery as SG
from curves import Surf, approx3d_on_samples, bspline2d, curve_data, pcurve_of, xyz

B = BRep_Builder()
JOIN_MM = 0.005          # a pcurve's end and its vertex's foot on the new surface must be this close (3D) to snap


class Refused(Exception):
    pass


class VertexGuard:
    """Saved position and tolerance of every shared vertex a candidate may loosen."""

    def __init__(self, ix):
        self.ix = ix
        self.saved = {}

    def save(self, vi):
        if vi in self.saved:
            return
        vx = self.ix.vertex(vi)
        p = BRep_Tool.Pnt_s(vx)
        self.saved[vi] = (vx.TShape(), gp_Pnt(p.X(), p.Y(), p.Z()), BRep_Tool.Tolerance_s(vx))

    def restore(self):
        for ts, p, t in self.saved.values():
            ts.Pnt(p)
            ts.Tolerance(t)
        self.saved = {}


def _period(surf):
    return surf.uperiod, surf.vperiod


def translated(c2d, du, dv):
    if not (du or dv):
        return c2d
    poles, flat, deg = curve_data(c2d)
    return bspline2d(poles + np.array([du, dv]), flat, deg)


def snapped(c2d, uv0=None, uv1=None):
    """The same clamped B-spline pcurve with its first and/or last pole (its ends) moved."""
    poles, flat, deg = curve_data(c2d)
    poles = poles.copy()
    if uv0 is not None:
        poles[0] = uv0
    if uv1 is not None:
        poles[-1] = uv1
    return bspline2d(poles, flat, deg)


def _ends2d(c2d, t0, t1):
    a, b = c2d.Value(float(t0)), c2d.Value(float(t1))
    return np.array([a.X(), a.Y()]), np.array([b.X(), b.Y()])


def old_uv_on_d(ix, sg, which):
    """D's parameters at the segment's start ('start') or end vertex, from the segment's old edge there."""
    face = ix.face(sg.outer)
    e = ix.edge(sg.edges[0] if which == 'start' else sg.edges[-1])
    vx = ix.vertex(sg.start if which == 'start' else sg.end)
    hit = BRep_Tool.CurveOnSurface_s(e, face, 0.0, 0.0)
    pc = hit[0] if isinstance(hit, tuple) else hit
    q = pc.Value(BRep_Tool.Parameter_s(vx, e))
    return np.array([q.X(), q.Y()])


def align_on_d(ix, sg):
    """The segment's pcurve on D shifted by whole periods to D's old wire, its ends snapped to the old parameters
    (kept as they are when those disagree by more than rounding: then the gap shows in the edge's tolerance)."""
    s = sg.surf_d
    pu, pv = _period(s)
    c = sg.curve
    c2d = c.pcurves[id(s)]
    want0, want1 = old_uv_on_d(ix, sg, 'start'), old_uv_on_d(ix, sg, 'end')
    have0, _ = _ends2d(c2d, c.t0, c.t1)
    du = pu * round((want0[0] - have0[0]) / pu) if pu else 0.0
    dv = pv * round((want0[1] - have0[1]) / pv) if pv else 0.0
    c2d = translated(c2d, du, dv)
    a, b = _ends2d(c2d, c.t0, c.t1)
    sg.d_snap = float(max(np.linalg.norm(a - want0), np.linalg.norm(b - want1)))
    if sg.d_snap > 1e-3 * (1 + max(np.linalg.norm(want0), np.linalg.norm(want1))):
        sg.c2d_d = c2d
        return
    sg.c2d_d = snapped(c2d, want0, want1)


def crease_curve(ix, S, sg):
    """The crossing of S with the segment's D near its vertices (curves.curve_on_two, both pcurves exact), its 3D
    ends pinned to the segment's end vertices."""
    from curves import curve_on_two
    pts = ix.point[sg.vids]
    seeds = [pts[0]]
    for a, b in zip(pts[:-1], pts[1:]):
        n = max(1, int(np.ceil(np.linalg.norm(b - a) / 0.5)))
        for j in range(1, n + 1):
            seeds.append(a + (b - a) * j / n)
    c = curve_on_two(S, sg.surf_d, np.array(seeds), tol=1e-6)
    c.c3d.SetPole(1, gp_Pnt(*map(float, pts[0])))
    c.c3d.SetPole(c.c3d.NbPoles(), gp_Pnt(*map(float, pts[-1])))
    return c


def pcurves_on_s(ix, geom, segs):
    """Every segment's pcurve on S (a crease segment's curve first becomes the crossing of S with D, or keeps its
    seed curve and a projection where the crossing cannot be followed), ends snapped to the vertices' feet on S.
    Returns (S, {vertex: distance to S})."""
    S = Surf(geom)
    feet = {}
    for sg in segs:
        done = False
        if not sg.tangent:
            try:
                c = crease_curve(ix, S, sg)
                pc = c.pcurves[id(S)]
                a, b = _ends2d(pc, c.t0, c.t1)
                off = max(float(np.linalg.norm(S.value(*a) - ix.point[sg.start])),
                          float(np.linalg.norm(S.value(*b) - ix.point[sg.end])))
                if off > JOIN_MM:
                    # the crossing runs off the vertices (the border turns tangent towards an end): keep the curve
                    # on D, projected
                    raise RuntimeError('crossing ends %.4f mm off a vertex' % off)
                sg.curve = c
                sg.c2d_s = pc
                sg.crossing = True
                done = True
            except Exception as exc:                        # noqa: BLE001 (no crossing near a seed)
                sg.crossing = 'failed: %s' % exc
                sg.curve = sg.curve0 if hasattr(sg, 'curve0') else sg.curve
        if not done:
            c = sg.curve
            sg.c2d_s, _, _ = pcurve_of(S, c.c3d, c.t0, c.t1)
        align_on_d(ix, sg)
        c = sg.curve
        a, b = _ends2d(sg.c2d_s, c.t0, c.t1)
        ends = []
        for vid, guess in ((sg.start, a), (sg.end, b)):
            r = S.project(ix.point[vid], tuple(guess))
            if r is None:
                raise Refused('a vertex has no foot on the new surface')
            ends.append(np.array(r[:2]))
            feet[vid] = max(feet.get(vid, 0.0), r[2])
        jump = max(float(np.linalg.norm(S.value(*a) - S.value(*ends[0]))),
                   float(np.linalg.norm(S.value(*b) - S.value(*ends[1]))))
        if jump > JOIN_MM:
            raise Refused("a pcurve on the new surface ends %.4f mm from its vertex's foot" % jump)
        sg.c2d_s = snapped(sg.c2d_s, ends[0], ends[1])
    return S, feet


def chain(S, segs, backwards=False):
    """Shift each segment's pcurve on S by whole periods to start where the previous one ends (walking each segment
    from its end to its start when `backwards`). Returns (wrap in u, wrap in v, largest jump left, signed area of
    the loop in the parameters)."""
    pu, pv = _period(S)
    jump = 0.0
    prev = None
    poly = []
    for sg in segs:
        c = sg.curve
        a, b = _ends2d(sg.c2d_s, c.t0, c.t1)
        enter, leave = (b, a) if backwards else (a, b)
        if prev is not None:
            du = pu * round((prev[0] - enter[0]) / pu) if pu else 0.0
            dv = pv * round((prev[1] - enter[1]) / pv) if pv else 0.0
            if du or dv:
                sg.c2d_s = translated(sg.c2d_s, du, dv)
                enter, leave = enter + [du, dv], leave + [du, dv]
            jump = max(jump, float(np.linalg.norm(enter - prev)))
        ts = np.linspace(c.t1, c.t0, 9)[:-1] if backwards else np.linspace(c.t0, c.t1, 9)[:-1]
        for t in ts:
            q = sg.c2d_s.Value(float(t))
            poly.append((q.X(), q.Y()))
        prev = leave
    c0 = segs[0].curve
    a0, b0 = _ends2d(segs[0].c2d_s, c0.t0, c0.t1)
    first = b0 if backwards else a0
    d = prev - first
    wu = int(round(d[0] / pu)) if pu else 0
    wv = int(round(d[1] / pv)) if pv else 0
    close = d - [wu * (pu or 0), wv * (pv or 0)]
    jump = max(jump, float(np.linalg.norm(close)))
    poly = np.array(poly)
    area = 0.5 * float(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) - np.roll(poly[:, 0], -1) * poly[:, 1]))
    return wu, wv, jump, area


def make_edges(ix, segs, geom, guard, face_d):
    """The new edge of every segment, with pcurves on D (its current face) and on S."""
    loc = TopLoc_Location()
    for sg in segs:
        c = sg.curve
        guard.save(sg.start)
        guard.save(sg.end)
        va, vb = ix.vertex(sg.start), ix.vertex(sg.end)
        e, dev = SG.make_edge(c.c3d, c.t0, c.t1, va, vb, [(face_d[sg.outer], sg.c2d_d), ((geom, loc), sg.c2d_s)])
        sg.edge, sg.dev = e, dev
        sg.pieces = [e]


def seam_edge(ix, geom, S, va, uv_a, vb, uv_b, pu):
    """A seam from vertex a to vertex b on a u-periodic surface: a straight line in the parameters, used FORWARD with
    the pcurve shifted by one period and REVERSED with the plain one (the face's wire runs the lower loop, up the
    seam, the upper loop, down the seam)."""
    uv_a = np.asarray(uv_a, float)
    uv_b = np.array(uv_b, float)
    uv_b[0] -= pu * round((uv_b[0] - uv_a[0]) / pu)
    pa, pb = S.value(*uv_a), S.value(*uv_b)
    length = max(float(np.linalg.norm(pb - pa)), 1e-6)

    def on_s(t):
        f = t / length
        q = (1 - f) * uv_a + f * uv_b
        return S.value(q[0], q[1])
    c3d, err = approx3d_on_samples(on_s, 0.0, length, tol=1e-7)
    plain = SG.line2d(uv_a, uv_b, 0.0, length)
    shifted = SG.line2d(uv_a + [pu, 0], uv_b + [pu, 0], 0.0, length)
    e = TopoDS_Edge()
    B.MakeEdge(e, c3d, SG.MIN_TOL)
    B.Add(e, va.Oriented(TopAbs_FORWARD))
    B.Add(e, vb.Oriented(TopAbs_REVERSED))
    B.Range(e, 0.0, length)
    loc = TopLoc_Location()
    B.UpdateEdge(e, shifted, plain, geom, loc, SG.MIN_TOL)
    ts = np.linspace(0.0, length, 201)
    cur = np.array([xyz(c3d.Value(float(t))) for t in ts])
    dev = err
    for pc in (shifted, plain):
        img = np.array([S.value(pc.Value(float(t)).X(), pc.Value(float(t)).Y()) for t in ts])
        dev = max(dev, float(np.linalg.norm(img - cur, axis=1).max()))
    for v, t in ((va, 0.0), (vb, length)):
        dv = float(np.linalg.norm(xyz(BRep_Tool.Pnt_s(v)) - xyz(c3d.Value(t))))
        if dv > BRep_Tool.Tolerance_s(v):
            B.UpdateVertex(v, dv * 1.01)
    tol = max(SG.MIN_TOL, dev * 1.01)
    B.UpdateEdge(e, tol)
    B.SameParameter(e, True)
    B.SameRange(e, True)
    for v in (va, vb):
        if BRep_Tool.Tolerance_s(v) < tol:
            B.UpdateVertex(v, tol)
    return e, dev


def build_face(ix, segs, geom, sense, guard, face_d, log=print):
    """(face, figures). Raises Refused."""
    S, feet = pcurves_on_s(ix, geom, segs)
    pu, pv = _period(S)
    by_loop = {}
    for sg in segs:
        by_loop.setdefault(sg.loop_index, []).append(sg)
    loops = list(by_loop.values())
    flip = sense < 0
    if flip:
        # the wire runs against the region's loops on a surface whose normal points inwards
        loops = [list(reversed(lp)) for lp in loops]

    def oriented(sg):
        return sg.edge.Oriented(TopAbs_REVERSED if flip else TopAbs_FORWARD)

    def start_vid(sg):
        return sg.end if flip else sg.start

    def start_uv(sg):
        a, b = _ends2d(sg.c2d_s, sg.curve.t0, sg.curve.t1)
        return b if flip else a
    info = [chain(S, lp, flip) for lp in loops]
    figs = {'loops': len(loops), 'wraps': [(w[0], w[1]) for w in info],
            'chain_jump': max(w[2] for w in info), 'vertex_feet_max': max(feet.values()),
            'crossings': sum(1 for sg in segs if getattr(sg, 'crossing', None) is True),
            'crossings_failed': [sg.crossing for sg in segs if isinstance(getattr(sg, 'crossing', None), str)][:3],
            'd_snap_max': max(getattr(sg, 'd_snap', 0.0) for sg in segs)}
    if figs['chain_jump'] > 1e-9:
        raise Refused('pcurves on the new surface do not join (%.2e)' % figs['chain_jump'])
    if all(w[0] == 0 and w[1] == 0 for w in info):
        areas = [w[3] for w in info]
        outer = int(np.argmax(np.abs(areas)))
        if areas[outer] <= 0 or any(a >= 0 for k, a in enumerate(areas) if k != outer):
            raise Refused('loops turn the wrong way on the new surface (areas %s)' % [round(a, 4) for a in areas])
        make_edges(ix, segs, geom, guard, face_d)
        wires = [SG.wire_of([oriented(sg) for sg in lp]) for lp in loops]
        for sg in segs:
            sg.pieces = [sg.edge]
    elif len(loops) == 2 and all(w[1] == 0 for w in info) and sorted(w[0] for w in info) == [-1, 1] and pu:
        wires = [band_wire(ix, S, geom, loops, info, flip, guard, face_d, figs)]
    else:
        raise Refused('loops wrap %s on the new surface' % figs['wraps'])
    face = SG.face_on(geom, TopLoc_Location(), wires, TopAbs_REVERSED if flip else TopAbs_FORWARD)
    return face, figs


def _crosses(a, b, polys, pu):
    """Does the segment a-b (parameters) cross any of the polylines, copies one period either side included? Touching
    at a or b does not count."""
    d = b - a
    for q in polys:
        for shift in (-pu, 0.0, pu):
            p0 = q[:-1] + [shift, 0.0]
            p1 = q[1:] + [shift, 0.0]
            e = p1 - p0
            den = d[0] * e[:, 1] - d[1] * e[:, 0]
            ok = np.abs(den) > 1e-15
            w = p0 - a
            with np.errstate(divide='ignore', invalid='ignore'):
                t = (w[:, 0] * e[:, 1] - w[:, 1] * e[:, 0]) / den
                u = (w[:, 0] * d[1] - w[:, 1] * d[0]) / den
            hit = ok & (t > 1e-6) & (t < 1 - 1e-6) & (u >= 0) & (u <= 1)
            if hit.any():
                return True
    return False


def retrim_neighbours(ix, segs):
    """{D: re-trimmed face}: every run of old edges against D replaced by its segments' new edges."""
    runs = {}
    for sg in segs:
        runs.setdefault((sg.loop_index, sg.run_id), []).append(sg)
    reps = {}
    for (li, rid), lst in runs.items():
        d = lst[0].outer
        old = frozenset(e for sg in lst for e in sg.edges)
        walk = {}
        for sg in lst:
            for k, e in enumerate(sg.edges):
                walk[e] = (sg.vids[k], sg.vids[k + 1])
        closed = lst[0].vids[0] == lst[-1].vids[-1]

        def make(first_edge, v_from, lst=lst, walk=walk, closed=closed):
            k = next(i for i, sg in enumerate(lst) if first_edge in sg.edges)
            if v_from == walk[first_edge][0]:
                # D walks the run as the loop does
                seq = lst[k:] + lst[:k] if closed else lst
                return [e.Oriented(TopAbs_FORWARD) for sg in seq for e in sg.pieces]
            rev = list(reversed(lst))
            if closed:
                j = rev.index(lst[k])
                rev = rev[j:] + rev[:j]
            return [e.Oriented(TopAbs_REVERSED) for sg in rev for e in reversed(sg.pieces)]
        reps.setdefault(d, {})[old] = make
    return {d: SG.retrim_face(ix, d, r) for d, r in reps.items()}


def _solve_u(c2d, t0, t1, target, iters=60):
    """t in [t0, t1] where the pcurve's u equals target (bisection; u(t0) - target and u(t1) - target differ in sign)."""
    fa = c2d.Value(float(t0)).X() - target
    for _ in range(iters):
        tm = 0.5 * (t0 + t1)
        fm = c2d.Value(float(tm)).X() - target
        if (fm <= 0) == (fa <= 0):
            t0, fa = tm, fm
        else:
            t1 = tm
    return 0.5 * (t0 + t1)


def _crossings(sg, target_mod, pu, n=201):
    """Parameters t (inside the segment) where its pcurve on S has u = target (mod pu)."""
    c = sg.curve
    ts = np.linspace(c.t0, c.t1, n)
    U = np.array([sg.c2d_s.Value(float(t)).X() for t in ts])
    out = []
    for m in range(int(np.floor((U.min() - target_mod) / pu)) - 1, int(np.ceil((U.max() - target_mod) / pu)) + 2):
        target = target_mod + m * pu
        f = U - target
        for k in np.flatnonzero(np.sign(f[:-1]) * np.sign(f[1:]) < 0):
            out.append(_solve_u(sg.c2d_s, ts[k], ts[k + 1], target))
        out += [float(ts[k]) for k in np.flatnonzero(f == 0)]
    return out


def _split_loop(ix, S, geom, lp, j, tstar, u_begin, wrap, flip, guard, face_d):
    """Split segment j of a loop (wire order) at t*, a new vertex there; frames shifted so the loop starts at the new
    vertex with u = u_begin and ends there with u = u_begin + wrap * period. Returns (oriented edges of the loop from
    the new vertex round to it, the new vertex). Edges of the loop's other segments are made here too."""
    pu = S.uperiod
    sb = lp[j]
    c = sb.curve
    delta = u_begin - sb.c2d_s.Value(float(tstar)).X()
    after, before = lp[j + 1:], lp[:j]
    for sg in after:
        sg.c2d_s = translated(sg.c2d_s, delta, 0.0)
    for sg in before:
        sg.c2d_s = translated(sg.c2d_s, delta + wrap * pu, 0.0)
    pc_first = translated(sb.c2d_s, delta, 0.0)
    pc_last = translated(sb.c2d_s, delta + wrap * pu, 0.0)
    make_edges(ix, after + before, geom, guard, face_d)
    loc = TopLoc_Location()
    guard.save(sb.start)
    guard.save(sb.end)
    v_new = SG.make_vertex(xyz(c.c3d.Value(float(tstar))))
    va_x, vb_x = ix.vertex(sb.start), ix.vertex(sb.end)
    # forward pieces [t0, t*] and [t*, t1]; the piece the wire starts with (from the new vertex) carries pc_first
    p1_pc, p2_pc = (pc_last, pc_first) if not flip else (pc_first, pc_last)
    e1, d1 = SG.make_edge(c.c3d, c.t0, tstar, va_x, v_new, [(face_d[sb.outer], sb.c2d_d), ((geom, loc), p1_pc)])
    e2, d2 = SG.make_edge(c.c3d, tstar, c.t1, v_new, vb_x, [(face_d[sb.outer], sb.c2d_d), ((geom, loc), p2_pc)])
    sb.edge, sb.dev, sb.pieces = e1, max(d1, d2), [e1, e2]
    for sg in after + before:
        sg.pieces = [sg.edge]
    o = TopAbs_REVERSED if flip else TopAbs_FORWARD
    first, last = (e2, e1) if not flip else (e1, e2)
    edges = [first.Oriented(o)] + [sg.edge.Oriented(o) for sg in after] + [sg.edge.Oriented(o) for sg in before] \
        + [last.Oriented(o)]
    return edges, v_new


def band_wire(ix, S, geom, loops, info, flip, guard, face_d, figs):
    """The one wire of a band face on a u-periodic surface. The seam runs along an iso-line u = u_s that crosses each
    loop once, between new vertices where it crosses them (splitting a segment of each); the wire runs the lower loop
    (wrapping +1 in u), up the seam, the upper loop (wrapping -1), down the seam. u_s is a knot of a periodic
    B-spline, which then takes it as its u origin (same points, parameter range [u_s, u_s + period]), or 0 on an
    analytic surface: the face spans exactly the surface's own period, as OpenCascade's classification and
    projections expect. Raises Refused."""
    from OCP.Geom import Geom_BSplineSurface
    pu = S.uperiod
    lower = loops[[w[0] for w in info].index(1)]
    upper = loops[[w[0] for w in info].index(-1)]
    bs = geom if isinstance(geom, Geom_BSplineSurface) else None
    if bs is not None:
        knots = [(i, bs.UKnot(i)) for i in range(1, bs.NbUKnots())]
    else:
        knots = [(None, 0.0)]
    best = None
    for idx, us in knots:
        cl = [(j, t) for j, sg in enumerate(lower) for t in _crossings(sg, us, pu)]
        cu = [(j, t) for j, sg in enumerate(upper) for t in _crossings(sg, us, pu)]
        if len(cl) != 1 or len(cu) != 1:
            continue
        (jl, tl), (ju, tu) = cl[0], cu[0]
        ok = True
        for (lp, j, t) in ((lower, jl, tl), (upper, ju, tu)):
            c = lp[j].curve
            if t - c.t0 < 1e-6 * (c.t1 - c.t0) or c.t1 - t < 1e-6 * (c.t1 - c.t0):
                ok = False
        if not ok:
            continue
        vl = lower[jl].c2d_s.Value(float(tl)).Y()
        vu = upper[ju].c2d_s.Value(float(tu)).Y()
        if vu <= vl:
            continue
        if best is None or vu - vl < best[0]:
            best = (vu - vl, idx, us, jl, tl, ju, tu)
    if best is None:
        raise Refused('no iso-line seam crossing each loop once (%d candidates)' % len(knots))
    _, idx, us, jl, tl, ju, tu = best
    low_edges, v_low = _split_loop(ix, S, geom, lower, jl, tl, us, +1, flip, guard, face_d)
    up_edges, v_up = _split_loop(ix, S, geom, upper, ju, tu, us + pu, -1, flip, guard, face_d)
    vl = lower[jl].c2d_s.Value(float(tl)).Y()
    vu = upper[ju].c2d_s.Value(float(tu)).Y()
    seam, dev = seam_edge(ix, geom, S, v_low, (us, vl), v_up, (us, vu), pu)
    figs.update(seam_dev=dev, seam_u=us, seam_length_param=vu - vl)
    if idx is not None and idx != 1:
        bs.SetUOrigin(idx)
        S.bounds = bs.Bounds()
    wire = low_edges + [seam.Oriented(TopAbs_FORWARD)] + up_edges + [seam.Oriented(TopAbs_REVERSED)]
    return SG.wire_of(wire)


def build_absorb(ix, segs, host, guard, face_d):
    """The host neighbour grows over the item (one loop, touching the host along one run): every other segment gets
    its new edge with a pcurve on the host's own surface (a crease: the crossing of the host with its D), and the
    host's run is replaced in its wire by those edges. Returns (re-trimmed host face, the other segments, figures).
    Raises Refused."""
    loops = {sg.loop_index for sg in segs}
    if len(loops) != 1:
        raise Refused('absorb: %d loops' % len(loops))
    on_host = [k for k, sg in enumerate(segs) if sg.outer == host]
    runs = {segs[k].run_id for k in on_host}
    if len(runs) != 1:
        raise Refused('absorb: the host touches the item along %d runs' % len(runs))
    if len(on_host) == len(segs):
        raise Refused('absorb: the item lies inside the host')
    # the loop from the end of the host's run round to its start
    n = len(segs)
    last = max(on_host, key=lambda k: (k - on_host[0]) % n)
    others = [segs[(last + 1 + j) % n] for j in range(n - len(on_host))]
    if any(sg.outer == host for sg in others):
        raise Refused('absorb: host run not contiguous')
    hface = ix.face(host)
    geom, loc = SG.face_surface(hface)
    if not loc.IsIdentity():
        raise Refused('absorb: host has a location')
    S, feet = pcurves_on_s(ix, geom, others)
    host_segs = [segs[k] for k in sorted(on_host, key=lambda k: (k - on_host[0]) % n)]
    # the host's own parameters at the ends of its run: the others' pcurves start and end there exactly (on a
    # periodic host, in the period its wire uses)
    uv_b = old_uv_on_d(ix, host_segs[-1], 'end')
    uv_a = old_uv_on_d(ix, host_segs[0], 'start')
    pu, pv = _period(S)
    first = others[0]
    a0, _ = _ends2d(first.c2d_s, first.curve.t0, first.curve.t1)
    du = pu * round((uv_b[0] - a0[0]) / pu) if pu else 0.0
    dv = pv * round((uv_b[1] - a0[1]) / pv) if pv else 0.0
    first.c2d_s = translated(first.c2d_s, du, dv)
    chain(S, others)
    last = others[-1]
    a0, _ = _ends2d(first.c2d_s, first.curve.t0, first.curve.t1)
    _, b1 = _ends2d(last.c2d_s, last.curve.t0, last.curve.t1)
    if S.value(*a0) is None or np.linalg.norm(S.value(*a0) - S.value(*uv_b)) > JOIN_MM or \
            np.linalg.norm(S.value(*b1) - S.value(*uv_a)) > JOIN_MM or \
            np.linalg.norm(a0 - uv_b) > 0.25 * (pu or 1e9) or np.linalg.norm(b1 - uv_a) > 0.25 * (pu or 1e9):
        raise Refused('absorb: the new edges do not meet the host\'s wire')
    first.c2d_s = snapped(first.c2d_s, uv_b, None)
    last.c2d_s = snapped(last.c2d_s, None, uv_a)
    make_edges(ix, others, geom, guard, face_d)
    for sg in others:
        sg.pieces = [sg.edge]
    old = frozenset(e for sg in host_segs for e in sg.edges)
    a, b = host_segs[0].vids[0], host_segs[-1].vids[-1]      # the host's run walks a -> b with the loop

    def make(first_edge, v_from):
        if v_from == b:
            # the host walks its run b -> a: it now goes from b round the other side of the item to a, as the loop
            return [sg.edge.Oriented(TopAbs_FORWARD) for sg in others]
        return [sg.edge.Oriented(TopAbs_REVERSED) for sg in reversed(others)]
    new_host = SG.retrim_face(ix, host, {old: make})
    figs = {'host': int(host), 'host_kind': ix.kind[host], 'vertex_feet_max': max(feet.values()) if feet else 0.0,
            'crossings': sum(1 for sg in others if getattr(sg, 'crossing', None) is True)}
    return new_host, others, figs
