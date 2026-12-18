"""Straight rounds read by their rolling ball: which design surfaces a round runs between, at each place.

A round along a straight edge is the sweep of a ball of radius r along a straight centre line, and every design surface
it blends touches that ball. Reading a round's two surfaces from the STL's topology (corners.blend_neighbours: which
owned triangles border the patch) goes wrong where
- a third design surface grazes the ball. On Hebelhalter, the outer arc S7 (R 41.825) passes 2.6 um inside the bottom
  r 2 round at its 218 degree point. STL triangles there count as S7's, split the round in two, and S7 borders both
  halves.
- the round's STL triangles are long strips across lengths of the round that end on different walls. Hebelhalter's
  round runs S5 -> S7 in the outer slabs and S5 -> the x = -101 wall S17 in the middle one, on strips spanning
  y -7.7..7.7. A reading from those triangles mixes the slabs.

Here a round is read at a place instead:
1. take the ball centre nearest the place on the centre line, and every design surface the ball touches there along
   the round's length (its normal square to the round);
2. for each, step along the surface from its tangent line, square to the round, both ways, at the place's position
   along the round;
3. where the STL lies on the surface there, and not on the ball, the round runs onto that surface at this place. The
   two surfaces it runs onto are its pair.
The ball's centre gives the edge's convexity: on the material side of both surfaces (a convex edge's round) or on the
air side of both (a concave one's).

round_ball       the ball of a straight round from its STL vertices
continuing       per touched surface, how well the STL runs on along it beyond its tangent line, at a place
round_pair       the pair, convexity and reach at a place
RoundReader      a part's straight rounds from its blend triangles (pieces on one ball merged, owned triangles on the
                 ball taken in), and the corner rule's verdict for a point
mesh_closest     the nearest mesh points by brute force, for tests and probes (the feature route has its locator)
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

import corners
from blend_cells import edge_foot
from recognise import _circle_2d, _frame

RUNS_ON = 0.5           # the STL runs on along a surface where its distance from a probe is under this share of the
#                         probe's gap to the ball; following the ball instead puts it about one gap away
PROBE_SHARES = (0.5, 1.0)   # probe steps along a surface from its tangent line, as shares of the ball's radius
LEAST_GAP = 0.02        # mm: probes nearer the ball than this tell nothing
ALONG_NORMAL = 0.9      # the STL's nearest point to a probe lies along the surface's normal (|cos| >= this) where the
#                         STL runs on along that surface; a face crossing near the probe lies another way
SAG_FLOOR = 0.001       # mm: an STL this near a probe needs no direction
ISLAND_AXIS_SIN = 0.1   # an owned triangle taken into a round lies along it: its normal within ~6 degrees of square
#                         to the round (an end face's fan of chords across the arc has all its corners on the ball too)


def _unit(v):
    v = np.asarray(v, float)
    return v / max(float(np.linalg.norm(v)), 1e-15)


def _span_degrees(angles):
    """the smallest arc (degrees) holding all the angles"""
    a = np.sort(np.mod(np.asarray(angles, float), 360.0))
    if len(a) < 2:
        return 0.0
    gaps = np.diff(np.r_[a, a[0] + 360.0])
    return float(360.0 - gaps.max())


def axis_frames(axes):
    """(performance) round_ball's frame of each candidate axis, _frame(_unit(a)): it depends on the axis only, so a
    caller trying many point sets against one axis list (RoundReader) finds them once"""
    return [_frame(_unit(a)) for a in axes]


def _three_distinct(r):
    """(performance) len(np.unique(r, axis=0)) >= 3 for an (n, 2) array of finite numbers, without sorting: rows
    compared with != field by field, as np.unique does (so -0.0 and 0.0 are one value)"""
    if len(r) < 3:
        return False
    d0 = (r[:, 0] != r[0, 0]) | (r[:, 1] != r[0, 1])
    j = int(np.argmax(d0))
    if not d0[j]:
        return False
    return bool((d0 & ((r[:, 0] != r[j, 0]) | (r[:, 1] != r[j, 1]))).any())


def round_ball(points, axes=(), tol=0.005, least_span=10.0, radius_range=(0.05, 50.0), frames=None):
    """The ball of a straight round from its STL vertices, or None.

    Tries each candidate axis (`axes`, e.g. design_axes(surfaces), then the vertices' widest spread). An axis
    qualifies when the vertices, seen end on, fit one circle within `tol` (mm), with at least three distinct points
    spanning `least_span` degrees and a radius in `radius_range`. Of those it keeps the axis along which the vertices
    spread farthest (a few points fit a circle along almost any axis; a round's length runs along its own), then
    the smallest residual.
    `frames` (optional, performance): axis_frames(axes), found once for many calls; the answer is the same.

    Returns {'point', 'axis', 'radius', 'max' (worst vertex off the circle, mm), 'span' (degrees), 'lo', 'hi'
    (the vertices' extent along the axis from 'point')}."""
    points = np.asarray(points, float)
    if len(points) < 3:
        return None
    origin = points.mean(axis=0)
    q = points - origin
    if frames is None:
        frames = axis_frames(axes)
    _, _, vt = np.linalg.svd(q, full_matrices=False)
    best = None
    for axis, u, v in list(frames) + [_frame(vt[0])]:
        xy = np.column_stack((q @ u, q @ v))
        r_ = np.round(xy / max(tol, 1e-9))
        if not (_three_distinct(r_) if np.isfinite(r_).all() else len(np.unique(r_, axis=0)) >= 3):
            continue
        centre2, radius = _circle_2d(xy)
        if not radius_range[0] <= radius <= radius_range[1]:
            continue
        rel = xy - centre2
        worst = float(np.abs(np.linalg.norm(rel, axis=1) - radius).max())
        if worst > tol:
            continue
        span = _span_degrees(np.degrees(np.arctan2(rel[:, 1], rel[:, 0])))
        if span < least_span:
            continue
        along = q @ axis
        key = (-round(float(along.max() - along.min()), 3), worst)
        if best is None or key < best[0]:
            point = origin + centre2[0] * u + centre2[1] * v
            along = (points - point) @ axis
            best = (key, {'point': point, 'axis': axis.copy(), 'radius': float(radius), 'max': worst, 'span': span,
                          'lo': float(along.min()), 'hi': float(along.max())})
    return None if best is None else best[1]


_BALLS = {}         # (performance) round_ball's answers in this process, by the exact bytes of its inputs
_AXES = {}          # (performance) an axis list's bytes -> a small number standing for it in those keys


def axes_id(axes):
    """(performance) the number standing for this axis list (its exact bytes) in remembered_ball's keys"""
    raw = np.ascontiguousarray(np.asarray([np.asarray(a, float) for a in axes], float).reshape(-1, 3)).tobytes()
    return _AXES.setdefault(raw, len(_AXES))


def remembered_ball(points, axes, ident, tol, least_span, frames, first=None):
    """(performance) round_ball(points, [first] + axes or axes, tol, least_span), each answer kept for this process
    by the exact bytes of its inputs (`ident`: axes_id(axes)): a second reader of the same pieces (the zone pass after
    split_rounds, with the same design surfaces) gets the same balls without fitting them again. A copy each time."""
    points = np.asarray(points, float)
    extra = None if first is None else np.asarray(first, float).tobytes()
    key = (ident, extra, points.shape, points.tobytes(), float(tol), float(least_span))
    if key not in _BALLS:
        if first is None:
            _BALLS[key] = round_ball(points, axes, tol, least_span, frames=frames)
        else:
            _BALLS[key] = round_ball(points, [first] + list(axes), tol, least_span,
                                     frames=axis_frames([first]) + list(frames))
    ball = _BALLS[key]
    return None if ball is None else {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in ball.items()}


def design_axes(surfaces, parallel=1e-6):
    """Directions a straight round of these surfaces can run along: the axes of cylinders, cones and tori, and the
    edge directions of every two planes that are not parallel. One per direction, either sense.
    Each new direction is tested against all kept ones at once (an array of them). The array's norms can differ from
    one-by-one norms in the last bits, so a test within 1e-9 (relative) of `parallel`, or not a number, is made again
    one by one: the kept directions are exactly those of testing them one by one (022 Magazine_body, 559 surfaces:
    minutes before the carve's first split)."""
    out = []
    kept = np.zeros((64, 3))
    lo, hi = parallel * (1 - 1e-9), parallel * (1 + 1e-9)

    def add(d):
        nonlocal kept
        d = np.asarray(d, float)
        n = float(np.linalg.norm(d))
        if n < 1e-9:
            return
        d = d / n
        m = len(out)
        if m:
            s = np.linalg.norm(np.cross(d, kept[:m]), axis=1)
            if (s <= lo).any():
                return
            for i in np.flatnonzero(~(s > hi)):         # near the limit, or not a number: one by one, as before
                if not float(np.linalg.norm(np.cross(d, out[i]))) > parallel:
                    return
        if m == len(kept):
            kept = np.vstack([kept, np.zeros_like(kept)])
        kept[m] = d
        out.append(d)

    normals = []
    for s in surfaces:
        if s['kind'] in ('cylinder', 'cone', 'torus'):
            add(s['axis'])
        elif s['kind'] == 'plane':
            normals.append(_unit(s['normal']))
    for i in range(len(normals)):
        for j in range(i + 1, len(normals)):
            add(np.cross(normals[i], normals[j]))
    return out


def ball_centre(ball, place):
    """the ball's centre nearest `place` on the round's centre line"""
    p = np.asarray(place, float)
    return ball['point'] + float((p - ball['point']) @ ball['axis']) * ball['axis']


def ball_gap(ball, points):
    """distance of each point from the swept ball's surface (positive outside it)"""
    q = np.atleast_2d(np.asarray(points, float)) - ball['point']
    radial = q - np.outer(q @ ball['axis'], ball['axis'])
    return np.linalg.norm(radial, axis=1) - ball['radius']


def foot(surface, point, iterations=4):
    """the point of a surface nearest `point` (Newton on its natural signed distance, exact in one step for the
    analytic kinds)"""
    q = np.asarray(point, float).copy()
    for _ in range(iterations):
        sd = float(corners.natural_sd(surface, q)[0])
        if abs(sd) < 1e-12:
            break
        g = corners.natural_gradient(surface, q)[0]
        q = q - sd * g / max(float(g @ g), 1e-24)
    return q


class SurfaceTable:
    """(performance) the surfaces as arrays, to find at once those whose |corners.natural_sd| at a point could lie in
    a band: band(p, centre, half) gives, in ascending order, every surface whose |natural_sd(s, p)| could be within
    `half` of `centre`, perhaps a few more (1e-6 mm to spare: the arrays' values can differ from natural_sd's in the
    last bits). A surface of another kind, or with a parameter that is not a number, is always given. The caller tests
    each one given as before, so it finds exactly the surfaces testing every one finds."""

    def __init__(self, surfaces):
        rows, ids, other = {}, {}, []
        for k, s in enumerate(surfaces):
            kind = s.get('kind') if isinstance(s, dict) else None
            try:
                if kind == 'plane':
                    r = [*np.asarray(s['normal'], float).reshape(3), float(s['offset'])]
                elif kind == 'cylinder':
                    r = [*np.asarray(s['point'], float).reshape(3), *np.asarray(s['axis'], float).reshape(3),
                         float(s['radius'])]
                elif kind == 'cone':
                    a = float(s['half_angle'])
                    r = [*np.asarray(s['apex'], float).reshape(3), *np.asarray(s['axis'], float).reshape(3),
                         math.cos(a), math.sin(a)]
                elif kind == 'sphere':
                    r = [*np.asarray(s['centre'], float).reshape(3), float(s['radius'])]
                elif kind == 'torus':
                    r = [*np.asarray(s['point'], float).reshape(3), *np.asarray(s['axis'], float).reshape(3),
                         float(s['major']), float(s['minor'])]
                else:
                    other.append(k)
                    continue
            except (KeyError, TypeError, ValueError):
                other.append(k)
                continue
            rows.setdefault(kind, []).append(r)
            ids.setdefault(kind, []).append(k)
        self.groups = [(kind, np.asarray(ids[kind], int), np.asarray(rows[kind], float)) for kind in rows]
        self.other = np.asarray(other, int)

    def band(self, p, centre, half):
        p = np.asarray(p, float).reshape(3)
        parts = [self.other]
        for kind, ids, a in self.groups:
            if kind == 'plane':
                d = a[:, :3] @ p - a[:, 3]
            elif kind == 'sphere':
                d = np.linalg.norm(p - a[:, :3], axis=1) - a[:, 3]
            else:
                q = p - a[:, :3]
                h = np.einsum('ij,ij->i', q, a[:, 3:6])
                r = np.linalg.norm(q - h[:, None] * a[:, 3:6], axis=1)
                if kind == 'cylinder':
                    d = r - a[:, 6]
                elif kind == 'cone':
                    d = r * a[:, 6] - h * a[:, 7]
                else:
                    d = np.hypot(r - a[:, 6], h) - a[:, 7]
            parts.append(ids[~(np.abs(np.abs(d) - centre) > half + 1e-6)])     # in the band, or not a number
        return np.sort(np.concatenate(parts)).tolist()


def touching(ball, surfaces, place, tol=None, square=corners.TANGENT_SIN, table=None):
    """{surface index: centre distance - radius (mm)} for each surface the ball touches at `place` along the round's
    length: within `tol` of the radius (default 5 um + 1% of it), and with its normal there square to the round
    (within `square`, a sine); an end face of the round touches one ball only, not the round. `table` (optional,
    performance): SurfaceTable(surfaces); only the surfaces it gives are tested, with the same tests."""
    tol = 0.005 + 0.01 * ball['radius'] if tol is None else tol
    c = ball_centre(ball, place)
    out = {}
    for k in (range(len(surfaces)) if table is None else table.band(c, ball['radius'], tol)):
        s = surfaces[k]
        off = abs(float(corners.natural_sd(s, c)[0])) - ball['radius']
        if abs(off) > tol:
            continue
        if abs(float(corners.natural_gradient(s, c)[0] @ ball['axis'])) > square:
            continue
        out[k] = off
    return out


def continuing(place, ball, surfaces, stl_closest, candidates, shares=PROBE_SHARES, least_gap=LEAST_GAP):
    """For each candidate surface, whether the STL runs on along it beyond the ball's tangent line, at `place`.

    From the tangent point (the surface's point nearest the ball centre), step along the surface square to the
    round, both ways, by each share of the radius, back onto the surface, and find the STL's nearest point there
    (stl_closest: (n, 3) points -> (n, 3) nearest STL points). A probe counts when it lies at least `least_gap` off
    the ball and the STL's nearest point lies along the surface's normal from it (within ALONG_NORMAL; the STL runs
    parallel to the surface there, where a face crossing nearby would not), or within SAG_FLOOR of it. Its score is
    its distance from the STL over its gap to the ball: about 0 where the STL runs on along the surface, about 1
    where it follows the ball. A surface's score is its best counting probe's. Returns {index: {'score', 'runs_on'
    (score <= RUNS_ON), 'tangent', 'probes': {+1|-1: [(step, gap, distance, share of the offset along the normal),
    ...]}}}."""
    r = ball['radius']
    axis = ball['axis']
    c = ball_centre(ball, place)
    plan = []
    for k in candidates:
        s = surfaces[k]
        tangent = foot(s, c)
        n = tangent - c
        if float(np.linalg.norm(n)) < 1e-9:
            continue
        t = np.cross(axis, _unit(n))
        if float(np.linalg.norm(t)) < 1e-6:
            continue
        t = _unit(t)
        for sense in (1, -1):
            for share in shares:
                plan.append((k, tangent, sense, share * r, foot(s, tangent + sense * share * r * t)))
    out = {}
    if not plan:
        return out
    probes = np.array([p[4] for p in plan])
    offset = np.asarray(stl_closest(probes), float).reshape(-1, 3) - probes
    distance = np.linalg.norm(offset, axis=1)
    gap = ball_gap(ball, probes)
    for (k, tangent, sense, step, probe), d, g, off in zip(plan, distance, gap, offset):
        normal = corners.natural_gradient(surfaces[k], probe)[0]
        along = 1.0 if d <= SAG_FLOOR else abs(float(off @ normal)) / float(d)
        rec = out.setdefault(k, {'score': math.inf, 'tangent': tangent, 'probes': {1: [], -1: []}})
        rec['probes'][sense].append((step, float(g), float(d), round(along, 3)))
        if g >= least_gap and along >= ALONG_NORMAL:
            rec['score'] = min(rec['score'], float(d) / float(g))
    for rec in out.values():
        rec['runs_on'] = rec['score'] <= RUNS_ON
    return out


def round_pair(place, ball, surfaces, stl_closest, signs=None, touch_tol=None, table=None):
    """The design surfaces the round runs between at `place`: (pair or None, info).

    pair: the two surfaces the STL runs on along beyond their tangent lines with the lowest scores whose tangent
    lines differ (two surfaces touching the ball on one line are tangent to each other there, no edge), lowest score
    first. info: {'touching', 'scores', 'convex' (True: the ball centre lies on the material side of both, a convex
    edge's round; False: the air side of both; None: no signs, or mixed), 'reach' (mm: how far the round's tangent
    lines lie from the design edge it replaced, + 20 um), 'edge' (that edge's point at the ball centre)}."""
    touched = touching(ball, surfaces, place, touch_tol, table=table)
    runs = continuing(place, ball, surfaces, stl_closest, sorted(touched))
    info = {'touching': {k: round(v, 6) for k, v in touched.items()},
            'scores': {k: (None if math.isinf(v['score']) else round(v['score'], 4)) for k, v in runs.items()}}
    c = ball_centre(ball, place)
    ranked = sorted((k for k in runs if runs[k]['runs_on']), key=lambda k: (runs[k]['score'], k))
    pair = None
    for i, a in enumerate(ranked):
        na = _unit(runs[a]['tangent'] - c)
        for b in ranked[i + 1:]:
            nb = _unit(runs[b]['tangent'] - c)
            if float(np.linalg.norm(np.cross(na, nb))) > corners.TANGENT_SIN:
                pair = [a, b]
                break
        if pair:
            break
    if pair is None:
        return None, info
    pa, pb = (surfaces[k] for k in pair)
    convex = None
    if signs is not None and all(k in signs for k in pair):
        sides = [signs[k] * float(corners.natural_sd(surfaces[k], c)[0]) for k in pair]
        convex = True if all(x < 0 for x in sides) else False if all(x > 0 for x in sides) else None
    edge = edge_foot([pa, pb], c)
    info['convex'] = convex
    info['edge'] = edge
    info['reach'] = None if edge is None else round(
        max(float(np.linalg.norm(runs[k]['tangent'] - edge)) for k in pair) + 0.02, 6)
    return pair, info


def components(triangles, members):
    """edge-connected components of the triangles in `members`, each a sorted list"""
    members = sorted(set(int(m) for m in members))
    member = set(members)
    by_edge = defaultdict(list)
    for t in members:
        a, b, c = (int(x) for x in triangles[t])
        for e in ((a, b), (b, c), (c, a)):
            by_edge[(min(e), max(e))].append(t)
    seen, out = set(), []
    for t in members:
        if t in seen:
            continue
        stack, comp = [t], []
        seen.add(t)
        while stack:
            u = stack.pop()
            comp.append(u)
            a, b, c = (int(x) for x in triangles[u])
            for e in ((a, b), (b, c), (c, a)):
                for w in by_edge[(min(e), max(e))]:
                    if w not in seen and w in member:
                        seen.add(w)
                        stack.append(w)
        out.append(sorted(comp))
    return out


def same_ball(a, b, tol=0.005):
    """two balls of one straight round: parallel axes, centre lines within tol, radii within tol"""
    length = max(a['hi'] - a['lo'], b['hi'] - b['lo'], 1.0)
    if float(np.linalg.norm(np.cross(a['axis'], b['axis']))) * length > tol:
        return False
    if abs(a['radius'] - b['radius']) > tol:
        return False
    return float(np.linalg.norm(ball_centre(a, b['point']) - b['point'])) <= tol


class RoundReader:
    """A part's straight rounds, read place by place.

    From the blend triangles (default: owner == -1): each edge-connected piece whose vertices fit one ball sweep
    (round_ball, within fit_tol) is a round; pieces on one ball are one round (a round split by triangles a grazing
    surface owns). A piece too small to fit alone joins a round whose ball all its vertices lie on. Owned triangles
    sharing an edge with a round, whose vertices all lie on its ball within its length, are taken in as `islands`
    (Hebelhalter: the 4 triangles counted as S7's at its tangent line); the zone pass can treat them as blend.

    stl_closest: (n, 3) points -> (n, 3) nearest STL points. signs: {surface index: +1/-1} as the feature route's
    surface_signs. Attributes: rounds [{'ball', 'triangles', 'islands'}], round_of {triangle: round index}.
    read(place, t=None) -> (pair, info); point(place, t=None) -> material by the corner rule, or None."""

    def __init__(self, vertices, triangles, owner, surfaces, signs, stl_closest, blend=None, axes=None,
                 fit_tol=0.005, least_span=10.0, cache_step=0.01):
        self.vertices = np.asarray(vertices, float)
        self.triangles = np.asarray(triangles)
        self.owner = np.asarray(owner)
        self.surfaces = surfaces
        self.table = SurfaceTable(surfaces)     # (performance) for round_pair's touching surfaces
        self.signs = signs
        self.stl_closest = stl_closest
        self.fit_tol = fit_tol
        self.cache_step = cache_step
        self.cache = {}
        blend = np.flatnonzero(self.owner == -1) if blend is None else np.asarray(sorted(int(t) for t in blend))
        axes = design_axes(surfaces) if axes is None else axes
        frames = axis_frames(axes)          # (performance) once for every piece
        ident = axes_id(axes)
        rounds, loose = [], []
        for piece in components(self.triangles, blend):
            ball = remembered_ball(self._points(piece), axes, ident, fit_tol, least_span, frames)
            if ball is None:
                loose.append(piece)
                continue
            for r in rounds:
                if same_ball(r['ball'], ball, fit_tol):
                    r['triangles'] += piece
                    break
            else:
                rounds.append({'ball': ball, 'triangles': list(piece)})
        for r in rounds:            # one fit over all its pieces
            ball = remembered_ball(self._points(r['triangles']), axes, ident, fit_tol, least_span, frames,
                                   first=r['ball']['axis'])
            if ball is not None:
                r['ball'] = ball
        for piece in loose:
            pts = self._points(piece)
            for r in rounds:
                if self._on(r['ball'], pts):
                    r['triangles'] += piece
                    break
        by_edge = defaultdict(list)
        for t, (a, b, c) in enumerate(self.triangles):
            for e in ((a, b), (b, c), (c, a)):
                by_edge[(int(min(e)), int(max(e)))].append(t)
        for r in rounds:
            r['triangles'] = sorted(set(r['triangles']))
            r['islands'] = []
            member = set(r['triangles'])
            frontier = list(member)
            while frontier:
                found = []
                for t in frontier:
                    a, b, c = (int(x) for x in self.triangles[t])
                    for e in ((a, b), (b, c), (c, a)):
                        for w in by_edge[(min(e), max(e))]:
                            if w in member or self.owner[w] < 0:
                                continue
                            if self._on(r['ball'], self._points([w])) and self._along(r['ball'], w):
                                member.add(w)
                                found.append(w)
                r['islands'] += found
                frontier = found
            r['islands'] = sorted(r['islands'])
        self.rounds = rounds
        self.round_of = {}
        for i, r in enumerate(rounds):
            for t in r['triangles'] + r['islands']:
                self.round_of.setdefault(int(t), i)

    def _points(self, tris):
        return self.vertices[np.unique(self.triangles[np.asarray(tris, dtype=int)].ravel())]

    def _along(self, ball, t):
        a, b, c = self.vertices[self.triangles[int(t)]]
        n = np.cross(b - a, c - a)
        return abs(float(_unit(n) @ ball['axis'])) <= ISLAND_AXIS_SIN

    def _on(self, ball, pts):
        along = (pts - ball['point']) @ ball['axis']
        r = ball['radius']
        return bool(np.all(np.abs(ball_gap(ball, pts)) <= self.fit_tol)
                    and along.min() >= ball['lo'] - r and along.max() <= ball['hi'] + r)

    def round_near(self, place, t=None):
        """the round of STL triangle t if it has one, else the round whose ball lies nearest the place within its
        length; None when no round is within two radii"""
        if t is not None and int(t) in self.round_of:
            return self.round_of[int(t)]
        p = np.asarray(place, float)
        best = None
        for i, r in enumerate(self.rounds):
            ball = r['ball']
            along = float((p - ball['point']) @ ball['axis'])
            if not ball['lo'] - 1e-6 <= along <= ball['hi'] + 1e-6:
                continue
            gap = abs(float(ball_gap(ball, p)[0]))
            if gap <= 2 * ball['radius'] and (best is None or gap < best[0]):
                best = (gap, i)
        return None if best is None else best[1]

    def read(self, place, t=None):
        """(pair, info) of the round nearest the place (round_near), read at the place's position along it; cached
        per round and cache_step of that position. (None, {'round': None}) away from every round."""
        i = self.round_near(place, t)
        if i is None:
            return None, {'round': None}
        ball = self.rounds[i]['ball']
        along = float((np.asarray(place, float) - ball['point']) @ ball['axis'])
        key = (i, int(round(along / self.cache_step)))
        if key not in self.cache:
            at = ball['point'] + key[1] * self.cache_step * ball['axis']
            pair, info = round_pair(at, ball, self.surfaces, self.stl_closest, self.signs, table=self.table)
            info['round'] = i
            self.cache[key] = (pair, info)
        return self.cache[key]

    def point(self, place, t=None):
        """material (True) or air (False) by the corner rule of the round's pair at this place, when the place lies
        within the pair's reach of the design edge; None when there is no pair, convexity or edge, or it lies
        farther"""
        pair, info = self.read(place, t)
        if pair is None or info.get('convex') is None or info.get('reach') is None:
            return None
        surfs = [self.surfaces[k] for k in pair]
        p = np.asarray(place, float)
        edge = edge_foot(surfs, p)
        if edge is None or float(np.linalg.norm(edge - p)) > info['reach']:
            return None
        return bool(corners.corner_side(p[None, :], surfs, [self.signs[k] for k in pair], info['convex'])[0])

    def segments(self, i, step=None):
        """[{'along': (lo, hi), 'from', 'to', 'pair'}] along round i: the pair read midway between each two levels
        of STL vertices within two radii of its centre line (end faces and step faces lie at those levels, where
        every surface seems to run on), runs of one pair merged. 'along' is measured from the ball's 'point', 'from'
        and 'to' are points on the centre line. For a blend list: which edges of the sharp solid the round replaces,
        where. `step` adds levels at that spacing."""
        ball = self.rounds[i]['ball']
        rel = self.vertices - ball['point']
        along = rel @ ball['axis']
        radial = np.linalg.norm(rel - np.outer(along, ball['axis']), axis=1)
        near = (radial <= 2 * ball['radius']) & (along >= ball['lo'] - 1e-6) & (along <= ball['hi'] + 1e-6)
        levels = set(np.round(along[near], 4).tolist()) | {round(ball['lo'], 4), round(ball['hi'], 4)}
        if step:
            levels |= set(np.round(np.arange(ball['lo'], ball['hi'], step), 4).tolist())
        levels = sorted(levels)
        out = []
        for a, b in zip(levels[:-1], levels[1:]):
            if b - a < 1e-6:
                continue
            pair, _ = round_pair(ball['point'] + (a + b) / 2 * ball['axis'], ball, self.surfaces, self.stl_closest,
                                 self.signs, table=self.table)
            key = None if pair is None else sorted(pair)
            if out and out[-1]['pair'] == key and abs(out[-1]['along'][1] - a) < 1e-6:
                out[-1]['along'] = (out[-1]['along'][0], b)
            else:
                out.append({'along': (a, b), 'pair': key})
        for s in out:
            s['from'] = (ball['point'] + s['along'][0] * ball['axis']).round(4).tolist()
            s['to'] = (ball['point'] + s['along'][1] * ball['axis']).round(4).tolist()
        return out


def _closest_on_triangles(p, a, b, c):
    """closest point to p on each triangle (a, b, c: (m, 3)) (Ericson, Real-Time Collision Detection 5.1.5)"""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = (ab * ap).sum(1), (ac * ap).sum(1)
    bp = p - b
    d3, d4 = (ab * bp).sum(1), (ac * bp).sum(1)
    cp = p - c
    d5, d6 = (ab * cp).sum(1), (ac * cp).sum(1)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    denom = va + vb + vc
    denom = np.where(np.abs(denom) < 1e-300, 1.0, denom)
    out = a + ab * (vb / denom)[:, None] + ac * (vc / denom)[:, None]          # inside the face
    with np.errstate(divide='ignore', invalid='ignore'):
        m = (va <= 0) & (d4 - d3 >= 0) & (d5 - d6 >= 0)                           # edge bc
        w = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        out = np.where(m[:, None], b + (c - b) * np.nan_to_num(w)[:, None], out)
        m = (vb <= 0) & (d2 >= 0) & (d6 <= 0)                                     # edge ac
        out = np.where(m[:, None], a + ac * np.nan_to_num(d2 / (d2 - d6))[:, None], out)
        m = (vc <= 0) & (d1 >= 0) & (d3 <= 0)                                     # edge ab
        out = np.where(m[:, None], a + ab * np.nan_to_num(d1 / (d1 - d3))[:, None], out)
    out = np.where(((d6 >= 0) & (d5 <= d6))[:, None], c, out)                     # vertex c
    out = np.where(((d3 >= 0) & (d4 <= d3))[:, None], b, out)                     # vertex b
    out = np.where(((d1 <= 0) & (d2 <= 0))[:, None], a, out)                      # vertex a
    return out


def mesh_closest(vertices, triangles):
    """(n, 3) points -> (n, 3) nearest points of the mesh, by brute force (tests and probes on small meshes; the
    feature route passes its locator: lambda p: MeshLocator(...).query(p)[2])"""
    tri = np.asarray(vertices, float)[np.asarray(triangles)]
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]

    def closest(points):
        points = np.atleast_2d(np.asarray(points, float))
        out = np.empty_like(points)
        for i, p in enumerate(points):
            q = _closest_on_triangles(p, a, b, c)
            out[i] = q[int(np.argmin(np.linalg.norm(q - p, axis=1)))]
        return out
    return closest
