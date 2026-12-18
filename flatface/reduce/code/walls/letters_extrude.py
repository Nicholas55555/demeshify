"""Engraved-lettering walls as extruded faces (approaches step 1).

Usage: python -I letters_extrude.py <0.6.1 step> <out step> <out report.json> [--axis 0,1,0] [--only N,N]

Each letter-wall region of the 0.6.1 solid (facets whose normals are all square to AXIS, bounded above and below by
planes square to AXIS: the host or an island top, and the letter's floor) is rebuilt as extruded walls:
- the region's top chain is projected along AXIS, split into stretches at corners and where a straight run meets a
  curve, and each stretch is fitted (a line, or a cubic B-spline pinned at both ends that holds every STL vertex of
  the region within FIT_TOL and stays within the chord sag between them);
- each stretch becomes one wall face (a plane or a degree (3,1) B-spline surface between the same curve on the two
  planes); its top and bottom edges carry pcurves on the host/floor planes and on the wall, so they are exact;
- the host and floor faces are rebuilt on their own surfaces with the region's edge runs replaced (grouping's
  surgery.retrim_face); edges where the band meets a wall face 0.6.1 already drew exactly (a plane or cylinder) are
  kept as they are and get a pcurve on the new wall;
- regions that do not fit this shape (other faces on their border, slanted ends such as the 200 mm body's joint)
  keep their facets.
The solid is reassembled (surgery.assemble) and checked (valid, closed, volume); faulty regions are dropped and the
solid rebuilt. Reads the input only; writes <out step> and <report.json>.
"""
import json
import math
import os
import sys
import time
from collections import defaultdict

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'vendor'))
sys.path.insert(0, HERE)
import surgery as S  # noqa: E402
from brep_index import BrepIndex, only_solid, read_step, xyz  # noqa: E402
from letters_inspect import border_loops, wall_regions  # noqa: E402

from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.Geom import Geom_BSplineCurve, Geom_BSplineSurface  # noqa: E402
from OCP.Geom2d import Geom2d_BSplineCurve  # noqa: E402
from OCP.TColgp import TColgp_Array1OfPnt, TColgp_Array1OfPnt2d, TColgp_Array2OfPnt  # noqa: E402
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal  # noqa: E402
from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED  # noqa: E402
from OCP.TopLoc import TopLoc_Location  # noqa: E402
from OCP.gp import gp_Pnt, gp_Pnt2d  # noqa: E402

FIT_TOL = 0.0045         # mm: every STL vertex of the region this close to its wall's profile curve (accept: 5 um)
# (the letter outlines in these STLs zig-zag by +-1-8 um around any smooth curve: a polyline source; see RESULTS.md)
COLLINEAR_TOL = 0.0002   # mm: a stretch whose points lie this close to their chord is a line (a plane wall)
CORNER_DEG = 30.0        # turn between neighbouring chords that starts a new stretch
LONG_RATIO = 3.0         # a chord this many times longer than its neighbour starts a new stretch (line meets curve)
SAG_FACTOR = 1.5         # the curve may leave a chord by at most this x the chord sag of the local circle + SAG_ADD
SAG_ADD = FIT_TOL        # mm: a chord's ends may each be FIT_TOL off the curve, so may the chord
LEVEL_TOL = 1e-5         # mm: a top/bottom chain vertex lies on its plane's level within this
PROFILE_TOL = 1e-4       # mm: the bottom chain's points lie on the top chain's polyline within this (vertical walls)
PARALLEL_SIN = 1e-6      # a junction edge runs along AXIS within this
TANGENT_JOINTS = False   # tried for v3: only some smooth joints can be made tangent within FIT_TOL (zig-zag outlines)
RUN_ON_MM = 1.0          # v3: each B-spline wall's surface runs on this far past its edges (grouping's margins.py), so
                         # Fusion can trim a neighbour on its own surface when it offsets a wall (no extrapolation)
TANGENT_DEG = 0.5        # a line counts as following a tangent within this
SPLIT_DEPTH = 3          # a stretch that no single curve fits is split at its worst vertex up to this deep (v2: 3)
CIRCLE_TOL = 0.002       # mm: a stretch whose points lie this close to a circle through its two ends is an arc (a
                         # cylinder wall: the exact surface of a fillet strip or a round part of an outline)


# ------------------------------------------------------------------------------------------------ curve fitting

def centripetal(P):
    d = np.sqrt(np.linalg.norm(np.diff(P, axis=0), axis=1))
    t = np.concatenate([[0.0], np.cumsum(d)])
    return t / t[-1]


def flat_knots(spans, degree=3):
    inner = np.linspace(0.0, 1.0, spans + 1)[1:-1]
    return np.concatenate([np.zeros(degree + 1), inner, np.ones(degree + 1)])


def basis_matrix(t, flat, degree=3):
    """B-spline basis values (len(t), n_poles) by Cox-de Boor."""
    n = len(flat) - degree - 1
    t = np.clip(np.asarray(t, float), flat[degree], flat[-degree - 1] - 1e-14)
    N = np.zeros((len(t), len(flat) - 1))
    for i in range(len(flat) - 1):
        N[:, i] = (flat[i] <= t) & (t < flat[i + 1])
    for k in range(1, degree + 1):
        M = np.zeros((len(t), len(flat) - k - 1))
        for i in range(len(flat) - k - 1):
            d1 = flat[i + k] - flat[i]
            d2 = flat[i + k + 1] - flat[i + 1]
            a = (t - flat[i]) / d1 * N[:, i] if d1 > 0 else 0.0
            b = (flat[i + k + 1] - t) / d2 * N[:, i + 1] if d2 > 0 else 0.0
            M[:, i] = a + b
        N = M
    return N[:, :n]


def evaluate(poles, flat, t, degree=3):
    return basis_matrix(t, flat, degree) @ poles


def averaged_knots(t, spans, degree=3):
    """clamped knot vector with interior knots placed so every span holds points (Piegl and Tiller, eq. 9.69)."""
    m = len(t) - 1                       # points 0..m
    n = spans + degree - 1               # poles 0..n
    d = (m + 1) / (n - degree + 1)
    inner = []
    for j in range(1, n - degree + 1):
        i = int(j * d)
        alpha = j * d - i
        inner.append((1 - alpha) * t[max(i - 1, 0)] + alpha * t[min(i, m)])
    return np.concatenate([np.zeros(degree + 1), np.array(inner), np.ones(degree + 1)])


def fit_pinned(P, spans, smooth=1e-9, iters=4, t0=None, t1=None):
    """Least-squares cubic B-spline through P[0] and P[-1] exactly, knots averaged over the point parameters,
    with parameter correction. t0 / t1 (unit 2D vectors along the travel direction): the curve leaves P[0] along t0
    and arrives at P[-1] along t1 (G1 with a neighbour): pole 1 = P[0] + a0 t0, pole n-2 = P[-1] - a1 t1, a0, a1 > 0."""
    t = centripetal(P)
    flat = averaged_knots(t, spans)
    n = spans + 3
    for _ in range(iters):
        B = basis_matrix(t, flat)
        if t0 is None and t1 is None:
            # unknowns: poles 1..n-2; poles 0 and n-1 pinned to the ends
            A = B[:, 1:-1]
            rhs = P - np.outer(B[:, 0], P[0]) - np.outer(B[:, -1], P[-1])
            D = np.zeros((max(0, n - 4), n - 2))
            for i in range(n - 4):
                D[i, i:i + 3] = (1.0, -2.0, 1.0)
            lhs = A.T @ A + smooth * (D.T @ D)
            X = np.linalg.solve(lhs, A.T @ rhs)
            poles = np.vstack([P[0], X, P[-1]])
        else:
            N = len(P)
            free = [i for i in range(1, n - 1) if not (i == 1 and t0 is not None) and not (i == n - 2 and t1 is not None)]
            cols, rhs = [], np.concatenate([P[:, 0], P[:, 1]]) - np.concatenate([B[:, 0] * P[0][0], B[:, 0] * P[0][1]]) \
                - np.concatenate([B[:, -1] * P[-1][0], B[:, -1] * P[-1][1]])
            if t0 is not None:
                cols.append(np.concatenate([B[:, 1] * t0[0], B[:, 1] * t0[1]]))
                rhs = rhs - np.concatenate([B[:, 1] * P[0][0], B[:, 1] * P[0][1]])
            if t1 is not None:
                cols.append(np.concatenate([-B[:, n - 2] * t1[0], -B[:, n - 2] * t1[1]]))
                rhs = rhs - np.concatenate([B[:, n - 2] * P[-1][0], B[:, n - 2] * P[-1][1]])
            for i in free:
                cols.append(np.concatenate([B[:, i], np.zeros(N)]))
                cols.append(np.concatenate([np.zeros(N), B[:, i]]))
            A = np.stack(cols, axis=1)
            lhs = A.T @ A + 1e-12 * np.eye(A.shape[1])
            X = np.linalg.solve(lhs, A.T @ rhs)
            k = 0
            poles = np.zeros((n, 2))
            poles[0], poles[-1] = P[0], P[-1]
            if t0 is not None:
                if X[k] <= 1e-9:
                    raise np.linalg.LinAlgError('start tangent reversed')
                poles[1] = P[0] + X[k] * np.asarray(t0)
                k += 1
            if t1 is not None:
                if X[k] <= 1e-9:
                    raise np.linalg.LinAlgError('end tangent reversed')
                poles[n - 2] = P[-1] - X[k] * np.asarray(t1)
                k += 1
            for i in free:
                poles[i] = (X[k], X[k + 1])
                k += 2
        # parameter correction: each point to its nearest curve parameter (a few Newton steps on a dense table)
        ts = np.linspace(0.0, 1.0, 40 * len(P) + 1)
        C = evaluate(poles, flat, ts)
        j = np.array([np.argmin(np.linalg.norm(C - p, axis=1)) for p in P])
        t = ts[j]
        t[0], t[-1] = 0.0, 1.0
    return poles, flat, t


def point_polyline(P, C):
    """distance from each point of P to the polyline C (dense curve samples)."""
    A, Bv = C[:-1], C[1:]
    AB = Bv - A
    L2 = np.maximum(np.einsum('ij,ij->i', AB, AB), 1e-30)
    out = np.empty(len(P))
    for k, p in enumerate(P):
        t = np.clip(((p - A) * AB).sum(axis=1) / L2, 0.0, 1.0)
        out[k] = np.min(np.linalg.norm(A + AB * t[:, None] - p, axis=1))
    return out


def deviations(poles, flat, P):
    ts = np.linspace(0.0, 1.0, 60 * len(P) + 1)
    C = evaluate(poles, flat, ts)
    return point_polyline(P, C), C


def chord_sag_ok(P, C, poles=None, flat=None, t=None):
    """does the curve stay within SAG_FACTOR x the local chord sag (+ SAG_ADD) of each chord of the polyline P,
    between that chord's own end parameters t[i], t[i+1]?"""
    n = len(P)
    kap = np.zeros(n)
    for i in range(1, n - 1):
        a, b, c = P[i - 1], P[i], P[i + 1]
        ab, bc, ca = np.linalg.norm(b - a), np.linalg.norm(c - b), np.linalg.norm(a - c)
        area2 = abs((b - a)[0] * (c - a)[1] - (b - a)[1] * (c - a)[0])
        kap[i] = 2.0 * area2 / max(ab * bc * ca, 1e-30)
    worst = 0.0
    for i in range(n - 1):
        p0, p1 = P[i], P[i + 1]
        L = np.linalg.norm(p1 - p0)
        k = max(kap[i], kap[i + 1])
        allowed = SAG_FACTOR * k * L * L / 8.0 + SAG_ADD
        ab = p1 - p0
        Q = evaluate(poles, flat, np.linspace(t[i], t[i + 1], 14)[1:-1])
        tt = np.clip(((Q - p0) @ ab) / max(L * L, 1e-30), 0.0, 1.0)
        dist = np.linalg.norm(Q - (p0 + np.outer(tt, ab)), axis=1)
        worst = max(worst, float(np.max(dist) - allowed))
    return worst <= 0.0, worst


def fit_arc(P, allp):
    """a circle through P[0] and P[-1] holding every point of allp within CIRCLE_TOL, the points' angles running
    one way: {'center', 'r', 'theta0', 'theta1', 'ccw', 'max_um'} or None."""
    a, b = P[0], P[-1]
    chord = b - a
    L = np.linalg.norm(chord)
    if L < 1e-9 or len(P) < 4:
        return None
    M = 0.5 * (a + b)
    N = np.array([-chord[1], chord[0]]) / L

    def resid(sv):
        c = M + sv * N
        return np.linalg.norm(allp - c, axis=1) - np.linalg.norm(a - c)
    # start from the algebraic circle's centre, projected on the bisector
    A = np.column_stack([2 * P, np.ones(len(P))])
    sol, *_ = np.linalg.lstsq(A, (P ** 2).sum(axis=1), rcond=None)
    sv = float((sol[:2] - M) @ N)
    for _ in range(30):                              # Gauss-Newton in the one free number
        h = 1e-7 * max(1.0, abs(sv))
        r0 = resid(sv)
        J = (resid(sv + h) - r0) / h
        step = -float(J @ r0) / max(float(J @ J), 1e-30)
        sv += step
        if abs(step) < 1e-12:
            break
    dev = float(np.max(np.abs(resid(sv))))
    if dev > CIRCLE_TOL:
        return None
    c = M + sv * N
    r = float(np.linalg.norm(a - c))
    th = np.unwrap(np.arctan2(P[:, 1] - c[1], P[:, 0] - c[0]))
    d = np.diff(th)
    if not (np.all(d > 0) or np.all(d < 0)) or abs(th[-1] - th[0]) >= 2 * math.pi - 1e-3:
        return None
    return {'center': c, 'r': r, 'theta0': float(th[0]), 'theta1': float(th[-1]), 'ccw': bool(th[-1] > th[0]),
            'max_um': round(dev * 1000, 3)}


def fit_stretch(P, extra=None, t0=None, t1=None):
    """('line', None) or ('bspline', (poles, flat)) for the 2D points P (ends exact); extra: more points (the bottom
    chain's) that must also lie within FIT_TOL. None if no fit passes."""
    chord = P[-1] - P[0]
    L = np.linalg.norm(chord)
    allp = P if extra is None or len(extra) == 0 else np.vstack([P, extra])
    if L > 0:
        dist = np.abs((allp - P[0])[:, 0] * chord[1] - (allp - P[0])[:, 1] * chord[0]) / L
        along = ((allp - P[0]) @ chord) / (L * L)
        if np.max(dist) <= COLLINEAR_TOL and np.min(along) > -1e-6 and np.max(along) < 1 + 1e-6:
            u = chord / L
            for tt in (t0, t1):
                if tt is not None and float(np.asarray(tt) @ u) < math.cos(math.radians(TANGENT_DEG)):
                    return None, None, {'why': 'a line cannot follow the tangent', 'worst_index': len(P) // 2}
            return 'line', None, {'max_um': round(float(np.max(dist)) * 1000, 3)}
    if len(P) < 4:
        return None, None, {'why': 'too few points for a curve', 'worst_index': len(P) // 2}
    if t0 is None and t1 is None:
        arc = fit_arc(P, allp)
        if arc is not None:
            return 'arc', arc, {'max_um': arc['max_um'], 'r': round(arc['r'], 5)}
    best = None
    for spans in range(1, max(1, (len(P) - 1) // 2) + 1):
        try:
            poles, flat, tpar = fit_pinned(P, spans, t0=t0, t1=t1)
        except np.linalg.LinAlgError:
            continue
        d, C = deviations(poles, flat, allp)
        dP = d[:len(P)]
        if best is None or np.max(dP) < best[0]:
            best = (float(np.max(dP)), int(np.argmax(dP)))
        if np.max(d) > FIT_TOL:
            continue
        ok, worst = chord_sag_ok(P, C, poles, flat, tpar)
        if ok:
            return 'bspline', (poles, flat), {'max_um': round(float(np.max(d)) * 1000, 3), 'spans': spans,
                                               'sag_margin_um': round(-worst * 1000, 2)}
    wi = best[1] if best else len(P) // 2
    wi = min(max(wi, 1), len(P) - 2)
    return None, None, {'why': 'no fit within %.1f um and the chord sag' % (FIT_TOL * 1000), 'worst_index': wi,
                        'best_max_um': round(best[0] * 1000, 3) if best else 1e9}


def split_points(P, closed):
    """indices where stretches start/end: corners and line/curve changes (ends of an open chain included)."""
    n = len(P)
    seg = np.diff(P, axis=0)
    L = np.linalg.norm(seg, axis=1)
    u = seg / L[:, None]
    cuts = set()
    rng = range(1, n - 1) if not closed else range(0, n - 1)
    for i in rng:
        a = u[i - 1] if i > 0 else u[-1]
        b = u[i]
        la = L[i - 1] if i > 0 else L[-1]
        lb = L[i]
        turn = math.degrees(math.acos(max(-1.0, min(1.0, float(a @ b)))))
        if turn >= CORNER_DEG or max(la / lb, lb / la) >= LONG_RATIO:
            cuts.add(i)
    if not closed:
        cuts |= {0, n - 1}
    return sorted(cuts)


# ------------------------------------------------------------------------------------------------ OCP builders

def flat_to_km(flat):
    ks, ms = [], []
    for x in flat:
        if ks and abs(x - ks[-1]) < 1e-14:
            ms[-1] += 1
        else:
            ks.append(float(x))
            ms.append(1)
    K = TColStd_Array1OfReal(1, len(ks))
    M = TColStd_Array1OfInteger(1, len(ms))
    for i, (k, m) in enumerate(zip(ks, ms)):
        K.SetValue(i + 1, k)
        M.SetValue(i + 1, m)
    return K, M


def curve3d(poles3, flat, degree):
    P = TColgp_Array1OfPnt(1, len(poles3))
    for i, p in enumerate(poles3):
        P.SetValue(i + 1, gp_Pnt(*map(float, p)))
    K, M = flat_to_km(flat)
    return Geom_BSplineCurve(P, K, M, degree)


def curve2d(poles2, flat, degree):
    P = TColgp_Array1OfPnt2d(1, len(poles2))
    for i, p in enumerate(poles2):
        P.SetValue(i + 1, gp_Pnt2d(float(p[0]), float(p[1])))
    K, M = flat_to_km(flat)
    return Geom2d_BSplineCurve(P, K, M, degree)


def wall_surface(top3, bot3, flat, degree):
    n = len(top3)
    P = TColgp_Array2OfPnt(1, n, 1, 2)
    for i in range(n):
        P.SetValue(i + 1, 1, gp_Pnt(*map(float, top3[i])))
        P.SetValue(i + 1, 2, gp_Pnt(*map(float, bot3[i])))
    UK, UM = flat_to_km(flat)
    VK, VM = flat_to_km([0.0, 0.0, 1.0, 1.0])
    return Geom_BSplineSurface(P, UK, VK, UM, VM, degree, 1)


def line_curve(p0, p1):
    """a true line from p0 (parameter 0) towards p1 (parameter = length)."""
    from OCP.Geom import Geom_Line
    from OCP.gp import gp_Dir
    d = np.asarray(p1, float) - np.asarray(p0, float)
    return Geom_Line(gp_Pnt(*map(float, p0)), gp_Dir(*map(float, d / np.linalg.norm(d))))


def arc_wall(arc, p_start2, to3, a, y_top, y_bot):
    """(cylinder, uv_of, top circle, bottom circle, sweep) for an arc stretch: u runs from the stretch's start to its
    end (0..sweep), v downwards from the top plane (0..depth), like the B-spline walls' (u, v)."""
    from OCP.Geom import Geom_Circle, Geom_CylindricalSurface
    from OCP.gp import gp_Ax2, gp_Ax3, gp_Dir
    c2, r, ccw = arc['center'], arc['r'], arc['ccw']
    sweep = abs(arc['theta1'] - arc['theta0'])
    O = to3(c2, y_top)
    X = to3(p_start2, y_top) - O
    X /= np.linalg.norm(X)
    ax3 = gp_Ax3(gp_Pnt(*map(float, O)), gp_Dir(*map(float, -a)), gp_Dir(*map(float, X)))
    if ccw:                     # travel runs counter-clockwise about +a: u must increase that way
        ax3.YReverse()
    surf = Geom_CylindricalSurface(ax3, float(r))
    caxis = a if ccw else -a
    ctop = Geom_Circle(gp_Ax2(gp_Pnt(*map(float, O)), gp_Dir(*map(float, caxis)), gp_Dir(*map(float, X))), float(r))
    Ob = to3(c2, y_bot)
    cbot = Geom_Circle(gp_Ax2(gp_Pnt(*map(float, Ob)), gp_Dir(*map(float, caxis)), gp_Dir(*map(float, X))), float(r))
    Y = np.array([ax3.YDirection().X(), ax3.YDirection().Y(), ax3.YDirection().Z()])

    def uv_of(p):
        q = np.asarray(p, float) - O
        u = math.atan2(float(q @ Y), float(q @ X))
        if u < -1e-9:
            u += 2 * math.pi
        return u, float(y_top - np.asarray(p, float) @ a)
    return surf, uv_of, ctop, cbot, float(sweep)


def plane_uv(face, pts3):
    """parameters of 3D points on a planar face's surface (in its own frame and location)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    s, loc = S.face_surface(face)
    ax = BRepAdaptor_Surface(face, False).Plane().Position()     # global frame: same (u, v) as the local surface
    O, X, Y = xyz(ax.Location()), xyz(ax.XDirection()), xyz(ax.YDirection())
    out = [((np.asarray(p, float) - O) @ X, (np.asarray(p, float) - O) @ Y) for p in pts3]
    return np.array(out), (s, loc)


def plane_wall(p_top_a, p_top_b, axis_down):
    """a Geom_Plane through a vertical rectangle: X along the top edge (a->b), Y downwards (the B-spline walls'
    v direction), so its (u, v) runs like theirs and its natural normal is X x down."""
    from OCP.Geom import Geom_Plane
    from OCP.gp import gp_Ax3, gp_Dir
    X = np.asarray(p_top_b, float) - np.asarray(p_top_a, float)
    X /= np.linalg.norm(X)
    N = np.cross(X, axis_down)
    ax = gp_Ax3(gp_Pnt(*map(float, p_top_a)), gp_Dir(*map(float, N)), gp_Dir(*map(float, X)))
    pl = Geom_Plane(ax)
    O = np.asarray(p_top_a, float)
    Y = np.cross(N, X)

    def uv(p):
        q = np.asarray(p, float) - O
        return float(q @ X), float(q @ Y)
    return pl, uv


# ------------------------------------------------------------------------------------------------ regions

class Skip(Exception):
    pass


def frame(axis):
    a = axis / np.linalg.norm(axis)
    u = np.cross(a, [1.0, 0.0, 0.0] if abs(a[0]) < 0.9 else [0.0, 0.0, 1.0])
    u /= np.linalg.norm(u)
    v = np.cross(a, u)
    return a, u, v


def chain_vertices(ix, edges, start_v):
    """the vertex sequence along an edge chain starting at start_v (edges in chain order)."""
    seq = [start_v]
    cur = start_v
    for e in edges:
        a, b = ix.edge_ends[e]
        nxt = b if a == cur else a
        if a != cur and b != cur:
            raise Skip('chain not connected')
        seq.append(nxt)
        cur = nxt
    return seq


def order_chain(ix, edges, start_v=None):
    """order an edge set into one chain; returns (ordered edges, vertex sequence, closed)."""
    by_v = defaultdict(list)
    for e in edges:
        a, b = ix.edge_ends[e]
        by_v[a].append(e)
        by_v[b].append(e)
    ends = [v for v, es in by_v.items() if len(es) == 1]
    if any(len(es) > 2 for es in by_v.values()):
        raise Skip('branching chain')
    closed = not ends
    if not closed and len(ends) != 2:
        raise Skip('chain with %d ends' % len(ends))
    v0 = start_v if start_v is not None else (ends[0] if ends else ix.edge_ends[edges[0]][0])
    if not closed and v0 not in ends:
        raise Skip('chain does not start at the given vertex')
    out, used, cur = [], set(), v0
    while len(out) < len(edges):
        nxt = [e for e in by_v[cur] if e not in used]
        if not nxt:
            raise Skip('chain broken')
        e = nxt[0]
        used.add(e)
        out.append(e)
        a, b = ix.edge_ends[e]
        cur = b if a == cur else a
    return out, chain_vertices(ix, out, v0), closed


def exact_face_tangent(ix, fi, p3, a, U, V):
    """unit 2D direction (in the U,V profile plane) of an exact wall face's outline at the 3D point p3, or None."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    ad = BRepAdaptor_Surface(ix.face(fi), False)
    if ad.GetType() == GeomAbs_Plane:
        n = xyz(ad.Plane().Axis().Direction())
        t3 = np.cross(a, n)
    elif ad.GetType() == GeomAbs_Cylinder:
        cyl = ad.Cylinder()
        ax = xyz(cyl.Axis().Direction())
        if np.linalg.norm(np.cross(ax, a)) > 1e-6:
            return None
        r = np.asarray(p3, float) - xyz(cyl.Location())
        r = r - (r @ a) * a
        t3 = np.cross(a, r)
    else:
        return None
    T = np.array([t3 @ U, t3 @ V])
    L = np.linalg.norm(T)
    return None if L < 1e-9 else T / L


def circle_tangent(P, j, closed):
    """unit tangent along the travel direction at point j, from the circle through j and its neighbours."""
    n = len(P)
    a, b, c = P[(j - 1) % n], P[j], P[(j + 1) % n]
    chord = c - a
    ab, bc = b - a, c - b
    cross = ab[0] * bc[1] - ab[1] * bc[0]
    if abs(cross) < 1e-15:
        return chord / np.linalg.norm(chord)
    # circumcentre
    d = 2.0 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
    ux = ((a @ a) * (b[1] - c[1]) + (b @ b) * (c[1] - a[1]) + (c @ c) * (a[1] - b[1])) / d
    uy = ((a @ a) * (c[0] - b[0]) + (b @ b) * (a[0] - c[0]) + (c @ c) * (b[0] - a[0])) / d
    r = b - np.array([ux, uy])
    t = np.array([-r[1], r[0]])
    t /= np.linalg.norm(t)
    return t if t @ chord > 0 else -t


def analyse_region(ix, region, axis):
    a, U, V = frame(axis)
    rs = set(region)
    pts = ix.point
    levels = pts[sorted({v for f in region for v in ix.face_vertices[f]})] @ a
    y_top, y_bot = float(levels.max()), float(levels.min())
    if y_top - y_bot < 0.05:
        raise Skip('no height')
    top, bot, junction = [], [], []
    junction_face = {}
    top_face = bot_face = None
    for f in region:
        for e in ix.face_edges[f]:
            o = ix.other_face(e, f)
            if o is not None and o in rs:
                continue
            if o is None:
                raise Skip('free edge on the border')
            ends = pts[ix.edge_ends[e]] @ a
            if ix.kind[o] == 'plane' and abs(abs(ix.normal[o] @ a) - 1.0) < 1e-9:
                lvl = float(ix.centre[o] @ a)
                if abs(lvl - y_top) < LEVEL_TOL and np.all(np.abs(ends - y_top) < LEVEL_TOL):
                    if top_face not in (None, o):
                        raise Skip('two top faces')
                    top_face = o
                    top.append(e)
                    continue
                if abs(lvl - y_bot) < LEVEL_TOL and np.all(np.abs(ends - y_bot) < LEVEL_TOL):
                    if bot_face not in (None, o):
                        raise Skip('two floor faces')
                    bot_face = o
                    bot.append(e)
                    continue
                raise Skip('a plane square to the axis at another level')
            # a junction: a straight edge along the axis from floor to top, on a face that contains the axis
            p0, p1 = pts[ix.edge_ends[e]]
            d = p1 - p0
            if ix.edge_kind[e] != 'line' or np.linalg.norm(np.cross(d / np.linalg.norm(d), a)) > PARALLEL_SIN \
                    or abs(abs(d @ a) - (y_top - y_bot)) > LEVEL_TOL:
                raise Skip('slanted or partial end on face %d (%s)' % (o, ix.kind[o]))
            junction.append(e)
            junction_face[e] = o
    if top_face is None or bot_face is None:
        raise Skip('no top or no floor')
    if len(junction) not in (0, 2):
        raise Skip('%d junction edges' % len(junction))
    # the top chain, from junction A's top vertex to junction B's (or closed)
    if junction:
        jtop = []
        for e in junction:
            ends = ix.edge_ends[e]
            jtop.append(ends[0] if pts[ends[0]] @ a > pts[ends[1]] @ a else ends[1])
        top_edges, top_vs, closed = order_chain(ix, top, jtop[0])
        if closed or top_vs[-1] != jtop[1]:
            raise Skip('top chain does not join the two junctions')
        jbot = []
        for e in junction:
            ends = ix.edge_ends[e]
            jbot.append(ends[1] if pts[ends[0]] @ a > pts[ends[1]] @ a else ends[0])
        bot_edges, bot_vs, closed_b = order_chain(ix, bot, jbot[0])
        if closed_b or bot_vs[-1] != jbot[1]:
            raise Skip('floor chain does not join the two junctions')
    else:
        top_edges, top_vs, closed = order_chain(ix, top)
        bot_edges, bot_vs, closed_b = order_chain(ix, bot)
        if not (closed and closed_b):
            raise Skip('closed band whose chains are not closed')
    P3 = pts[top_vs]
    P = np.stack([P3 @ U, P3 @ V], axis=1)
    Q3 = pts[bot_vs]
    Q = np.stack([Q3 @ U, Q3 @ V], axis=1)
    # vertical walls: every floor point on the top polyline
    worst = 0.0
    for q in Q:
        best = np.inf
        for p0, p1 in zip(P[:-1], P[1:]):
            ab = p1 - p0
            L2 = float(ab @ ab)
            t = 0.0 if L2 == 0 else min(1.0, max(0.0, float((q - p0) @ ab) / L2))
            best = min(best, float(np.linalg.norm(q - (p0 + t * ab))))
        worst = max(worst, best)
    if worst > PROFILE_TOL:
        raise Skip('walls not square to the axis (floor points %.4f mm off the top outline)' % worst)
    t_start = t_end = None
    if junction and TANGENT_JOINTS:
        for k_end in (0, -1):
            vtop = top_vs[k_end]
            je = next((e for e in junction if vtop in ix.edge_ends[e]), None)
            if je is None:
                continue
            T = exact_face_tangent(ix, junction_face[je], pts[vtop], a, U, V)
            if T is None:
                continue
            chord = (P[1] - P[0]) if k_end == 0 else (P[-1] - P[-2])
            chord = chord / np.linalg.norm(chord)
            if T @ chord < 0:
                T = -T
            if math.degrees(math.acos(max(-1.0, min(1.0, float(T @ chord))))) < CORNER_DEG:
                if k_end == 0:
                    t_start = T
                else:
                    t_end = T
    return {'t_start': t_start, 't_end': t_end,
            'region': region, 'top_face': top_face, 'bot_face': bot_face, 'y_top': y_top, 'y_bot': y_bot,
            'junction': junction, 'top_edges': top_edges, 'top_vs': top_vs, 'bot_edges': bot_edges, 'bot_vs': bot_vs,
            'closed': closed, 'P': P, 'Q': Q, 'frame': (a, U, V)}


def plan_stretches(info):
    P, Q, closed = info['P'], info['Q'], info['closed']
    if closed:
        P = P[:-1]                      # drop the repeated start
    n = len(P)
    cuts = split_points(np.vstack([P, P[:1]]) if closed else P, closed)
    if closed:
        cuts = sorted({c % n for c in cuts})
        if len(cuts) < 2:
            # a smooth closed loop: cut at two points far apart
            far = int(np.argmax(np.linalg.norm(P - P[0], axis=1)))
            cuts = sorted({0, far} | set(cuts))
    stretches = []
    if closed:
        order = cuts + [cuts[0] + n]
        for c0, c1 in zip(order[:-1], order[1:]):
            idx = [k % n for k in range(c0, c1 + 1)]
            stretches.append(idx)
    else:
        for c0, c1 in zip(cuts[:-1], cuts[1:]):
            stretches.append(list(range(c0, c1 + 1)))
    out = []

    def fit_rec(idx, depth):
        pts = P[idx]
        kind, geo, facts = fit_stretch(pts, extra=_nearby(Q, pts))
        if kind is not None:
            out.append({'idx': idx, 'kind': kind, 'geo': geo, 'facts': facts})
            return
        if len(idx) >= 7 and depth < SPLIT_DEPTH:
            w = facts.get('worst_index', len(idx) // 2)
            w = min(max(w, 3), len(idx) - 4)          # pieces of 4+ points
            fit_rec(idx[:w + 1], depth + 1)
            fit_rec(idx[w:], depth + 1)
            return
        # exact fallback: one plane per outline segment (0.6.1 has two triangles there)
        for i in range(len(idx) - 1):
            out.append({'idx': [idx[i], idx[i + 1]], 'kind': 'line', 'geo': None,
                        'facts': {'strip': True}})

    for idx in stretches:
        fit_rec(idx, 0)
    if not TANGENT_JOINTS:
        return out
    return tangent_pass(info, P, Q, closed, out)


def turn_deg(P, j, closed):
    n = len(P)
    if not closed and (j == 0 or j == n - 1):
        return 180.0
    a = P[j] - P[(j - 1) % n]
    b = P[(j + 1) % n] - P[j]
    c = float(a @ b) / (np.linalg.norm(a) * np.linalg.norm(b))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def tangent_pass(info, P, Q, closed, pieces):
    """v3: make the walls meet tangentially where the outline is smooth (turn < CORNER_DEG).
    - a curve next to a line takes the line's direction; a band end on 0.6.1's exact face takes that face's tangent;
    - two curves meeting at a smooth point share a tangent whose angle is searched (coarse, then fine) around the
      local chord direction, both curves refitted with it: the angle whose worse curve fits best is kept if both
      pass (STL vertices within FIT_TOL, chord-sag guard);
    - a joint that no tangent satisfies stays a kink (counted).
    The pieces themselves (where the outline is cut) come from the unconstrained pass."""
    m = len(pieces)
    n_j = m if closed else m - 1
    is_curve = [pc['kind'] == 'bspline' for pc in pieces]

    def direction(pc):
        d = P[pc['idx'][-1]] - P[pc['idx'][0]]
        return d / np.linalg.norm(d)

    t0 = [None] * m
    t1 = [None] * m
    fits = {k: (pc['geo'], pc['facts']) for k, pc in enumerate(pieces) if is_curve[k]}
    stats = {'tangent_joints': 0, 'kinked_smooth_joints': 0, 'line_joints': 0, 'end_joints': 0}

    def fit(k, a0, a1):
        pts = P[pieces[k]['idx']]
        kind, geo, facts = fit_stretch(pts, extra=_nearby(Q, pts), t0=a0, t1=a1)
        return kind == 'bspline', geo, facts

    def try_set(k, a0, a1):
        ok, geo, facts = fit(k, a0, a1)
        if ok:
            t0[k], t1[k] = a0, a1
            fits[k] = (geo, facts)
        return ok

    # fixed tangents first: band ends on exact faces, curves next to lines
    if not closed and m:
        if is_curve[0] and info.get('t_start') is not None and try_set(0, info['t_start'], t1[0]):
            stats['end_joints'] += 1
        if is_curve[m - 1] and info.get('t_end') is not None and try_set(m - 1, t0[m - 1], info['t_end']):
            stats['end_joints'] += 1
    kinds = []
    for k in range(n_j):
        left, right = (k, (k + 1) % m)
        j = pieces[left]['idx'][-1]
        if turn_deg(P, j, closed) >= CORNER_DEG:
            kinds.append('corner')
        elif is_curve[left] and is_curve[right]:
            kinds.append('curve')
        elif is_curve[left] or is_curve[right]:
            kinds.append('line')
            T = direction(pieces[right] if not is_curve[right] else pieces[left])
            if is_curve[left]:
                ok = try_set(left, t0[left], T)
            else:
                ok = try_set(right, T, t1[right])
            stats['line_joints' if ok else 'kinked_smooth_joints'] += 1
        else:
            kinds.append('planes')
    # curve-curve joints, in order (a closed loop starts after a corner when it has one)
    order = list(range(n_j))
    if closed and 'corner' in kinds:
        c = kinds.index('corner')
        order = order[c + 1:] + order[:c + 1]
    for k in order:
        if kinds[k] != 'curve':
            continue
        A, Bk = k, (k + 1) % m
        j = pieces[A]['idx'][-1]
        n = len(P)
        chord = P[(j + 1) % n] - P[(j - 1) % n]
        base = math.atan2(chord[1], chord[0])

        def score(theta):
            T = np.array([math.cos(theta), math.sin(theta)])
            okA, gA, fA = fit(A, t0[A], T)
            okB, gB, fB = fit(Bk, T, t1[Bk])
            ra = fA.get('max_um', fA.get('best_max_um', 1e9))
            rb = fB.get('max_um', fB.get('best_max_um', 1e9))
            return (0 if (okA and okB) else 1, max(ra, rb)), T, (okA, gA, fA), (okB, gB, fB)

        best = None
        for d in np.radians(np.arange(-15.0, 15.01, 2.5)):
            r = score(base + d)
            if best is None or r[0] < best[0]:
                best = r + (base + d,)
        for d in np.radians(np.arange(-2.5, 2.51, 0.5)):
            r = score(best[4] + d)
            if r[0] < best[0]:
                best = r + (best[4] + d,)
        (fail, _), T, (okA, gA, fA), (okB, gB, fB), _theta = best
        if fail == 0:
            t1[A], t0[Bk] = T, T
            fits[A], fits[Bk] = (gA, fA), (gB, fB)
            stats['tangent_joints'] += 1
        else:
            stats['kinked_smooth_joints'] += 1
    out = []
    for k, pc in enumerate(pieces):
        if is_curve[k]:
            geo, facts = fits[k]
            facts = dict(facts, tangents=[t0[k] is not None, t1[k] is not None])
            out.append({'idx': pc['idx'], 'kind': 'bspline', 'geo': geo, 'facts': facts})
        else:
            out.append(pc)
    info['tangent_stats'] = stats
    return out


def _nearby(Q, pts, tol=1e-4):
    """floor points that lie on the polyline pts."""
    keep = []
    for q in Q:
        for p0, p1 in zip(pts[:-1], pts[1:]):
            ab = p1 - p0
            L2 = float(ab @ ab)
            t = 0.0 if L2 == 0 else float((q - p0) @ ab) / L2
            if -1e-9 <= t <= 1 + 1e-9 and np.linalg.norm(q - (p0 + t * ab)) <= tol:
                keep.append(q)
                break
    return np.array(keep) if keep else np.zeros((0, 2))


# ------------------------------------------------------------------------------------------------ build

def build_region(ix, info, plan):
    """new wall faces, and run replacements for the top and floor faces: (walls, top_runs, bot_runs, facts)."""
    a, U, V = info['frame']
    y_top, y_bot = info['y_top'], info['y_bot']
    closed = info['closed']
    P = info['P'][:-1] if closed else info['P']
    n_pts = len(P)
    top_vs, bot_vs = info['top_vs'], info['bot_vs']
    to3 = lambda p2, y: p2[0] * U + p2[1] * V + y * a  # noqa: E731

    # corner vertices: existing ones at the junctions, new ones elsewhere
    def corner_vertices(k):
        """(top vertex, bottom vertex) at outline point index k."""
        if not closed and k == 0:
            return ix.vertex(top_vs[0]), ix.vertex(bot_vs[0])
        if not closed and k == n_pts - 1:
            return ix.vertex(top_vs[-1]), ix.vertex(bot_vs[-1])
        p = P[k]
        return S.make_vertex(to3(p, y_top)), S.make_vertex(to3(p, y_bot))

    corner_ids = sorted({st['idx'][0] for st in plan} | {st['idx'][-1] for st in plan})
    corners = {k: corner_vertices(k) for k in corner_ids}
    top_face, bot_face = ix.face(info['top_face']), ix.face(info['bot_face'])
    walls, top_new, bot_new, facts = [], [], [], []
    verticals = {}           # outline index -> vertical edge (top to bottom, parameter 0..1)
    region_normals = ix.normal[info['region']]
    region_centres = ix.centre[info['region']]

    for k_st, st in enumerate(plan):
        idx = st['idx']
        p_start, p_end = P[idx[0]], P[idx[-1]]
        if st['kind'] in ('line', 'arc'):
            poles2 = np.array([p_start, p_end])
            flat = np.array([0.0, 0.0, 1.0, 1.0])
            deg = 1
        else:
            poles2, flat = st['geo']
            poles2 = poles2.copy()
            poles2[0], poles2[-1] = p_start, p_end
            deg = 3
        top3 = np.array([to3(p, y_top) for p in poles2])
        bot3 = np.array([to3(p, y_bot) for p in poles2])
        ctop, cbot = curve3d(top3, flat, deg), curve3d(bot3, flat, deg)
        ident = TopLoc_Location()
        t_end = 1.0
        if st['kind'] == 'line':
            surf, uv_of = plane_wall(top3[0], top3[-1], -a)
            t_end = float(np.linalg.norm(top3[-1] - top3[0]))
            ctop, cbot = line_curve(top3[0], top3[-1]), line_curve(bot3[0], bot3[-1])
            pc_top = S.line2d(uv_of(top3[0]), uv_of(top3[-1]), 0.0, t_end)
            pc_bot = S.line2d(uv_of(bot3[0]), uv_of(bot3[-1]), 0.0, t_end)
        elif st['kind'] == 'arc':
            surf, uv_of, ctop, cbot, t_end = arc_wall(st['geo'], p_start, to3, a, y_top, y_bot)
            depth_ = y_top - y_bot
            pc_top = S.line2d((0.0, 0.0), (t_end, 0.0), 0.0, t_end)
            pc_bot = S.line2d((0.0, depth_), (t_end, depth_), 0.0, t_end)
        else:
            surf = wall_surface(top3, bot3, flat, deg)
            if RUN_ON_MM > 0:
                from margins import extended
                longer = extended(surf, RUN_ON_MM)
                if longer is not None:
                    surf = longer
            uv_of = None
            pc_top = S.line2d((0, 0), (1, 0), 0.0, 1.0)
            pc_bot = S.line2d((0, 1), (1, 1), 0.0, 1.0)

        def wall_pc(p_a, p_b, t_a, t_b, u_bs, v_a, v_b):
            """pcurve on this wall of a straight edge from p_a (parameter t_a) to p_b (t_b); for a B-spline wall the
            edge is the isoline u = u_bs from v_a to v_b"""
            if uv_of is not None:
                return S.line2d(uv_of(p_a), uv_of(p_b), t_a, t_b)
            return S.line2d((u_bs, v_a), (u_bs, v_b), t_a, t_b)
        uv_top, top_sl = plane_uv(top_face, top3)
        uv_bot, bot_sl = plane_uv(bot_face, bot3)
        vt0, vb0 = corners[idx[0]]
        vt1, vb1 = corners[idx[-1]]
        if st['kind'] == 'line':
            host_pc = S.line2d(uv_top[0], uv_top[-1], 0.0, t_end)
            floor_pc = S.line2d(uv_bot[0], uv_bot[-1], 0.0, t_end)
        elif st['kind'] == 'arc':
            from OCP.GeomProjLib import GeomProjLib
            host_pc = GeomProjLib.Curve2d_s(ctop, 0.0, t_end, top_sl[0])
            floor_pc = GeomProjLib.Curve2d_s(cbot, 0.0, t_end, bot_sl[0])
        else:
            host_pc, floor_pc = curve2d(uv_top, flat, deg), curve2d(uv_bot, flat, deg)
        e_top, dev_t = S.make_edge(ctop, 0.0, t_end, vt0, vt1, [(top_sl, host_pc), ((surf, ident), pc_top)])
        e_bot, dev_b = S.make_edge(cbot, 0.0, t_end, vb0, vb1, [(bot_sl, floor_pc), ((surf, ident), pc_bot)])
        # vertical edges at the two ends
        ends = []
        for k, u in ((idx[0], 0.0), (idx[-1], 1.0)):
            junction_end = (not closed) and (k == 0 or k == n_pts - 1)
            if junction_end:
                je = info['junction'][0] if k == 0 else info['junction'][1]
                # make sure we pick the junction at this end: its top vertex is corner k's top vertex
                for cand in info['junction']:
                    if top_vs[0 if k == 0 else -1] in ix.edge_ends[cand]:
                        je = cand
                edge = ix.edge(je)
                c3, f0, f1 = BRep_Tool.Curve_s(edge, 0.0, 0.0), *BRep_Tool.Range_s(edge)
                y0 = xyz(c3.Value(f0)) @ a
                y1 = xyz(c3.Value(f1)) @ a
                v0 = (y_top - y0) / (y_top - y_bot)
                v1 = (y_top - y1) / (y_top - y_bot)
                S.add_pcurve(edge, (surf, ident), wall_pc(xyz(c3.Value(f0)), xyz(c3.Value(f1)), f0, f1, u, v0, v1))
                dev_j = S.measure_edge(edge, [(surf, ident)])
                if dev_j > BRep_Tool.Tolerance_s(edge):
                    S.B.UpdateEdge(edge, dev_j * 1.01)
                # orientation in the wall's CCW wire: right end runs top->bottom, left end bottom->top
                top_first = y0 > y1
                ends.append((edge, top_first, dev_j))
            else:
                if k not in verticals:
                    vt, vb = corners[k]
                    p_t, p_b = to3(P[k], y_top), to3(P[k], y_bot)
                    depth = float(np.linalg.norm(p_b - p_t))
                    c3 = line_curve(p_t, p_b)
                    edge, dev_v = S.make_edge(c3, 0.0, depth, vt, vb,
                                              [((surf, ident), wall_pc(p_t, p_b, 0.0, depth, u, 0.0, 1.0))])
                    verticals[k] = edge
                else:
                    edge = verticals[k]
                    p_t, p_b = to3(P[k], y_top), to3(P[k], y_bot)
                    depth = float(np.linalg.norm(p_b - p_t))
                    S.add_pcurve(edge, (surf, ident), wall_pc(p_t, p_b, 0.0, depth, u, 0.0, 1.0))
                ends.append((edge, True, 0.0))
        (e_left, left_top_first, _), (e_right, right_top_first, _) = ends
        wire = S.wire_of([
            e_top.Oriented(TopAbs_FORWARD),
            e_right.Oriented(TopAbs_FORWARD if right_top_first else TopAbs_REVERSED),
            e_bot.Oriented(TopAbs_REVERSED),
            e_left.Oriented(TopAbs_REVERSED if left_top_first else TopAbs_FORWARD),
        ])
        # outward like the facets it replaces
        from OCP.GeomLProp import GeomLProp_SLProps
        if uv_of is not None:
            mid3 = 0.25 * (top3[0] + top3[-1] + bot3[0] + bot3[-1])
            uu, vv = uv_of(mid3)
            props = GeomLProp_SLProps(surf, uu, vv, 1, 1e-9)
        else:
            props = GeomLProp_SLProps(surf, 0.5, 0.5, 1, 1e-9)
        nrm = xyz(props.Normal())
        mid = xyz(props.Value())
        j = int(np.argmin(np.linalg.norm(region_centres - mid, axis=1)))
        orientation = TopAbs_FORWARD if nrm @ region_normals[j] > 0 else TopAbs_REVERSED
        walls.append(S.face_on(surf, ident, [wire], orientation))
        top_new.append(e_top)
        bot_new.append(e_bot)
        facts.append({'kind': st['kind'], 'points': len(idx), **st['facts'],
                      'edge_dev_um': round(max(dev_t, dev_b) * 1000, 6)})
    return walls, top_new, bot_new, facts


def run_replacer(ix, new_edges, chain_vs, closed):
    """a surgery.retrim_face replacement for one chain: given (first old edge, vertex where the traversal enters),
    the new edges in traversal order. new_edges run from chain_vs[0] (corner 0) onwards."""
    start_v = chain_vs[0]

    def make(_first_old_edge, enter_v):
        if closed:
            # whole loop: keep the old traversal direction (the old chain's vertex order decides it)
            return [e.Oriented(TopAbs_FORWARD) for e in new_edges]
        if enter_v == start_v:
            return [e.Oriented(TopAbs_FORWARD) for e in new_edges]
        return [e.Oriented(TopAbs_REVERSED) for e in reversed(new_edges)]
    return make


def signed_area(P):
    x, y = P[:, 0], P[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def closed_direction_ok(ix, fi, chain_edges, my_loop_2d, U, V):
    """for a closed chain that is a whole wire of face fi: does the face's FORWARD traversal run the same way round
    (in the U,V projection) as my_loop_2d, the new edges' order?"""
    for wire in ix.ordered_wires(fi, forward=True):
        es = [e for e, _ in wire]
        if set(es) != set(chain_edges):
            continue
        seq = []
        for e, o in wire:
            a, b = ix.edge_ends[e]
            seq.append(a if int(o) == int(TopAbs_FORWARD) else b)
        Q3 = ix.point[seq]
        Q = np.stack([Q3 @ U, Q3 @ V], axis=1)
        return (signed_area(Q) > 0) == (signed_area(my_loop_2d) > 0)
    raise Skip('closed chain is not a whole wire of its face')


def main():
    args = sys.argv[1:]
    step, out_step, out_json = args[0], args[1], args[2]
    axis = np.array([float(x) for x in args[args.index('--axis') + 1].split(',')]) if '--axis' in args \
        else np.array([0.0, 1.0, 0.0])
    only = [int(x) for x in args[args.index('--only') + 1].split(',')] if '--only' in args else None
    auto_axis = '--auto-axis' in args        # straight strips: every straight-wall region with its own axis
    t0 = time.time()
    shape = only_solid(read_step(step))
    ix = BrepIndex(shape)
    if auto_axis:
        from strips_survey import regions_with_axis
        with_axes = regions_with_axis(ix)
        regions = [r for r, _ in with_axes]
        region_axis = [ax for _, ax in with_axes]
    else:
        regions, _ = wall_regions(ix, axis)
        region_axis = [axis] * len(regions)
    report = {'input': step, 'faces_in': ix.nf, 'regions': [], 'settings': {
        'FIT_TOL': FIT_TOL, 'COLLINEAR_TOL': COLLINEAR_TOL, 'CORNER_DEG': CORNER_DEG, 'LONG_RATIO': LONG_RATIO,
        'SAG_FACTOR': SAG_FACTOR, 'SAG_ADD': SAG_ADD}}
    built = []
    for r_id, region in enumerate(regions):
        if only is not None and r_id not in only:
            continue
        row = {'id': r_id, 'facets': len(region), 'axis': [round(float(x), 5) for x in region_axis[r_id]]}
        try:
            info = analyse_region(ix, region, region_axis[r_id])
            plan = plan_stretches(info)
            row.update(tangent_stats=info.get('tangent_stats'),
                       closed=info['closed'], junctions=len(info['junction']), stretches=len(plan),
                       lines=sum(1 for p in plan if p['kind'] == 'line'), top_face=info['top_face'],
                       bot_face=info['bot_face'], depth=round(info['y_top'] - info['y_bot'], 4))
            built.append((r_id, info, plan))
        except Skip as why:
            row['skipped'] = str(why)
        report['regions'].append(row)
    # build, assemble, check; drop regions whose faces come out faulty and try again
    dropped = {}
    for attempt in range(6):
        removed, replaced, added, top_runs, bot_runs = set(), {}, [], defaultdict(dict), defaultdict(dict)
        region_of_face = {}
        facts_of = {}
        ix = BrepIndex(only_solid(read_step(step)))     # fresh edges every attempt (pcurves get added in place)
        for r_id, info, plan in built:
            if r_id in dropped:
                continue
            try:
                walls, top_new, bot_new, facts = build_region(ix, info, plan)
            except Exception as error:  # noqa: BLE001
                dropped[r_id] = 'build: %s' % str(error)[:120]
                continue
            facts_of[r_id] = facts
            removed |= set(info['region'])
            for w in walls:
                region_of_face[len(added)] = r_id
                added.append(w)
            key_t = frozenset(info['top_edges'])
            key_b = frozenset(info['bot_edges'])
            if info['closed']:
                _, U_, V_ = info['frame']
                loop2d = info['P'][:-1]
                fwd_t = closed_direction_ok(ix, info['top_face'], info['top_edges'], loop2d, U_, V_)
                fwd_b = closed_direction_ok(ix, info['bot_face'], info['bot_edges'], loop2d, U_, V_)
                tn = top_new if fwd_t else [e.Reversed() for e in reversed(top_new)]
                bn = bot_new if fwd_b else [e.Reversed() for e in reversed(bot_new)]
                top_runs[info['top_face']][key_t] = (lambda es: (lambda *_: es))(
                    [e if e.Orientation() == TopAbs_REVERSED else e.Oriented(TopAbs_FORWARD) for e in tn])
                bot_runs[info['bot_face']][key_b] = (lambda es: (lambda *_: es))(
                    [e if e.Orientation() == TopAbs_REVERSED else e.Oriented(TopAbs_FORWARD) for e in bn])
            else:
                top_runs[info['top_face']][key_t] = run_replacer(ix, top_new, info['top_vs'], False)
                bot_runs[info['bot_face']][key_b] = run_replacer(ix, bot_new, info['bot_vs'], False)
        runs = defaultdict(dict)
        for d in (top_runs, bot_runs):
            for fi, reps in d.items():
                runs[fi].update(reps)
        for fi, reps in runs.items():
            replaced[fi] = S.retrim_face(ix, fi, reps)
        new_shape = S.assemble(ix, removed, replaced, added)
        valid, closed_ok, free, volume = S.check(new_shape)
        report['attempts'] = report.get('attempts', []) + [{'valid': bool(valid), 'closed': bool(closed_ok),
                                                            'free_edges': int(free), 'volume': volume,
                                                            'regions': len(facts_of)}]
        print('attempt', attempt, 'regions', len(facts_of), 'valid', valid, 'closed', closed_ok, 'free', free,
              'volume %.4f' % volume, flush=True)
        if valid and closed_ok:
            break
        # which regions own faulty faces?
        bad = S.check_details(new_shape, limit=200)
        faulty = set()
        from OCP.TopTools import TopTools_IndexedMapOfShape
        added_map = TopTools_IndexedMapOfShape()
        for k, f in enumerate(added):
            added_map.Add(f)
        for kind, st, sub in bad:
            if kind == 'TopAbs_FACE' and added_map.Contains(sub):
                faulty.add(region_of_face[added_map.FindIndex(sub) - 1])
        if not faulty:
            # faulty edges/wires: blame regions whose walls hold them
            from OCP.TopExp import TopExp
            from OCP.TopAbs import TopAbs_EDGE
            for kind, st, sub in bad:
                for k, f in enumerate(added):
                    em = TopTools_IndexedMapOfShape()
                    TopExp.MapShapes_s(f, TopAbs_EDGE, em)
                    if em.Contains(sub):
                        faulty.add(region_of_face[k])
        if not faulty:
            report['stopped'] = 'invalid solid, no faulty region found: %s' % [(k, s) for k, s, _ in bad[:10]]
            break
        for r_id in faulty:
            dropped[r_id] = 'faulty after assembly'
    for row in report['regions']:
        if row['id'] in dropped:
            row['dropped'] = dropped[row['id']]
        if row['id'] in facts_of:
            row['walls'] = facts_of[row['id']]
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopAbs import TopAbs_FACE
    from brep_index import mapped
    report['faces_out'] = mapped(new_shape, TopAbs_FACE).Extent()
    report['regions_rebuilt'] = len(facts_of)
    report['facets_replaced'] = sum(len(info['region']) for r_id, info, _ in built if r_id in facts_of)
    report['walls_added'] = sum(len(f) for f in facts_of.values())
    report['seconds'] = round(time.time() - t0, 1)
    w = STEPControl_Writer()
    w.Transfer(new_shape, STEPControl_AsIs)
    w.Write(out_step)
    json.dump(report, open(out_json, 'w'), indent=1, default=float)
    print(json.dumps({k: report[k] for k in ('faces_in', 'faces_out', 'regions_rebuilt', 'facets_replaced',
                                              'walls_added', 'seconds')}))


if __name__ == '__main__':
    main()
