"""Rolling-ball fillets between two crossing cylinders, as one exact face (prototype rebuild engine).

A fillet of radius r between two cylinders A and B that cross (a hole drilled into a round channel; the half-round
end of a slot cut into a round floor) is the surface a ball of radius r sweeps while it touches both. Its centre runs
along the spine, the curve in which A and B, each offset by r towards the ball, cross; the fillet touches A along the
curve of points of A nearest to the spine, and B likewise. No torus fits such a fillet, so the search for blends names
it piece by piece as several tori with tilted axes, and its outline against A and B is drawn on the STL's straight
edges. Here it is found as a whole and made one face: a pipe of radius r about the spine, between its two contact
curves, which are exact edges on A and on B.

The surface is a B-spline through exact points of the pipe, parameterised by u along the spine (0 to 1) and w across
it (0 on A's contact curve, 1 on B's), so that both contact curves are lines in its own coordinates and the edges are
its iso-curves: the same curves the faces of A and B carry, to well under the kernel's tolerance.
"""
from __future__ import annotations

import math
import os

import numpy as np

PIPE = True                     # whether rolling-ball fillets between crossing cylinders are drawn as one face
PIPE_FIT_MM = 0.002             # the blend's vertices lie this close to the pipe
PIPE_MIN_CROSS = 0.3            # the two cylinders cross at least at this angle (sine of the angle between their axes)
SPINE_STEP_MM = 0.04            # the spine is sampled this finely for the surface
ACROSS_POINTS = 33              # points across the pipe, from one contact curve to the other
MAX_SCRAP = 6                   # a patch of at most this many triangles that lies on a pipe goes to it
EXACT_PIPE_MM = 2e-8            # the surface and its edges stay this close to the true pipe and contact curves
_CHECK_REUSE = os.environ.get('FLATFACE_CHECK_REUSE') == '1'   # a projection kept per point is worked out again


class Pipe:
    """The rolling-ball fillet of radius `radius` between two cylinders, each given as (axis, point on it, radius).
    `signs` say on which side of each cylinder the ball runs: +1 outside it, -1 inside."""

    kind = 'pipe'

    def __init__(self, first, second, signs, radius):
        self.supports = [(np.asarray(axis, dtype=float) / np.linalg.norm(axis), np.asarray(point, dtype=float), float(size))
                         for axis, point, size in (first, second)]
        self.signs = tuple(float(sign) for sign in signs)
        self.radius = float(radius)
        self.numbers = [self.radius]
        # for code that asks any curved surface for an axis and a point: the cross of the two axes, through the first
        axis = np.cross(self.supports[0][0], self.supports[1][0])
        self.axis = axis / np.linalg.norm(axis)
        self.point = self.supports[0][1]
        self.faces = np.empty(0, dtype=int)

    def offsets(self):
        return [(axis, point, size + sign * self.radius) for (axis, point, size), sign in zip(self.supports, self.signs)]

    def spine_point(self, near, offsets=None):
        """The point of the spine nearest to `near` (Newton on the two offset cylinders); None if it does not converge."""
        offsets = offsets or self.offsets()
        spot = np.asarray(near, dtype=float).copy()
        for _ in range(60):
            gaps, rows = [], []
            for axis, point, size in offsets:
                offset = spot - point
                level = offset - (offset @ axis) * axis
                reach = float(np.linalg.norm(level))
                if reach < 1e-12:
                    return None
                gaps.append(reach - size)
                rows.append(level / reach)
            if max(abs(gap) for gap in gaps) < 1e-13:
                return spot
            spot = spot - np.linalg.pinv(np.asarray(rows)) @ np.asarray(gaps)
        return None

    def contact(self, centre, which, supports=None):
        """Where the ball with this centre touches support `which` (0 or 1)."""
        axis, point, size = (supports or self.supports)[which]
        offset = centre - point
        level = offset - (offset @ axis) * axis
        return point + (offset @ axis) * axis + size * level / np.linalg.norm(level)

    def tangent(self, centre, offsets=None):
        """The spine's direction at a point of it (square to both offset cylinders)."""
        normals = []
        for axis, point, size in (offsets or self.offsets()):
            offset = centre - point
            level = offset - (offset @ axis) * axis
            normals.append(level / np.linalg.norm(level))
        way = np.cross(normals[0], normals[1])
        return way / np.linalg.norm(way)

    def nearest(self, spot, offsets=None):
        """The point of the spine nearest to `spot`: where the line from it to `spot` is square to the spine."""
        offsets = offsets or self.offsets()
        centre = self.spine_point(spot, offsets)
        for _ in range(30):
            if centre is None:
                return None
            way = self.tangent(centre, offsets)
            along = float((spot - centre) @ way)
            if abs(along) < 1e-13:
                break
            centre = self.spine_point(centre + along * way, offsets)
        return centre

    def distance(self, points):
        """Distance of each point from the pipe (its distance from the spine, less the radius): `nearest` for all the
        points at once."""
        points = np.atleast_2d(np.asarray(points, dtype=float))
        offsets = self.offsets()
        centres, good = _spine_points(offsets, points)
        active = good.copy()
        for _ in range(30):
            if not active.any():
                break
            which = np.flatnonzero(active)
            ways = _tangents(offsets, centres[which])
            along = np.einsum('ij,ij->i', points[which] - centres[which], ways)
            still = np.abs(along) >= 1e-13
            active[which[~still]] = False
            moving = which[still]
            if not len(moving):
                break
            moved, fine = _spine_points(offsets, centres[moving] + along[still, None] * ways[still])
            centres[moving] = moved
            good[moving[~fine]] = False
            active[moving[~fine]] = False
        out = np.full(len(points), np.inf)
        out[good] = np.linalg.norm(points[good] - centres[good], axis=1) - self.radius
        return out


def _spine_points(offsets, spots):
    """Pipe.spine_point for many points at once: (the points, which of them converged)."""
    spots = np.array(spots, dtype=float, copy=True)
    good = np.ones(len(spots), dtype=bool)
    done = np.zeros(len(spots), dtype=bool)
    for _ in range(60):
        which = np.flatnonzero(good & ~done)
        if not len(which):
            break
        gaps, rows = np.empty((len(which), 2)), np.empty((len(which), 2, 3))
        for index, (axis, point, size) in enumerate(offsets):
            offset = spots[which] - point
            level = offset - np.outer(offset @ axis, axis)
            reach = np.linalg.norm(level, axis=1)
            flat = reach < 1e-12
            reach[flat] = 1.0
            good[which[flat]] = False
            gaps[:, index] = reach - size
            rows[:, index, :] = level / reach[:, None]
        settled = np.abs(gaps).max(axis=1) < 1e-13
        done[which[settled]] = True
        moving = ~settled & good[which]
        if moving.any():
            spots[which[moving]] -= np.einsum('nij,nj->ni', np.linalg.pinv(rows[moving]), gaps[moving])
    return spots, good & done


def _tangents(offsets, centres):
    """Pipe.tangent for many spine points at once."""
    normals = []
    for axis, point, size in offsets:
        offset = centres - point
        level = offset - np.outer(offset @ axis, axis)
        normals.append(level / np.linalg.norm(level, axis=1)[:, None])
    ways = np.cross(normals[0], normals[1])
    return ways / np.linalg.norm(ways, axis=1)[:, None]


def fit_pipe(first, second, radius, points):
    """The pipe between two cylinders (axis, point, radius) that the points lie on, or None: the side of each cylinder
    the ball runs on is the one that fits."""
    cross = float(np.linalg.norm(np.cross(first[0] / np.linalg.norm(first[0]), second[0] / np.linalg.norm(second[0]))))
    if cross < PIPE_MIN_CROSS:
        return None
    best = None
    for signs in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
        pipe = Pipe(first, second, signs, radius)
        gaps = np.abs(pipe.distance(points))
        worst = float(gaps.max())
        if worst <= PIPE_FIT_MM and (best is None or worst < best[0]):
            best = (worst, pipe)
    return None if best is None else best[1]


def touching(pipe, axis, point, near=None, offsets=None, limit=0.002):
    """Where a line (the axis of a straight fillet that continues the pipe) touches the pipe's spine: that spine point,
    or None. Such a fillet lies along one support, so its axis lies on that support's offset cylinder, and touches the
    other support's offset cylinder where it comes closest to that support's axis."""
    offsets = offsets or pipe.offsets()
    axis = np.asarray(axis, dtype=float) / np.linalg.norm(axis)
    point = np.asarray(point, dtype=float)
    for (along, base, _), (other_axis, other_point, other_size) in ((offsets[0], offsets[1]), (offsets[1], offsets[0])):
        if abs(float(along @ axis)) < 1 - 1e-6 or abs(float(other_axis @ axis)) > 1 - 1e-6:
            continue                                   # not along this support, or along both
        lean = float(other_axis @ axis)
        apart = point - other_point
        # the point of the line nearest to the other support's axis
        t = (lean * float(other_axis @ apart) - float(axis @ apart)) / (1 - lean * lean)
        spot = point + t * axis
        centre = pipe.spine_point(spot, offsets)
        if centre is None or float(np.linalg.norm(centre - spot)) > limit:
            continue
        if near is not None and float(np.linalg.norm(centre - near)) > 10 * pipe.radius:
            continue
        return centre
    return None


def trace_spine(pipe, start, end, supports=None, step=SPINE_STEP_MM):
    """Points of the spine from the centre nearest `start` to the one nearest `end`, about `step` apart, following the
    curve (not the chord). Returns an array, or None when the spine cannot be followed between them."""
    if supports is not None:
        pipe = Pipe(supports[0], supports[1], pipe.signs, pipe.radius)
    offsets = pipe.offsets()
    first, last = pipe.spine_point(start, offsets), pipe.spine_point(end, offsets)
    if first is None or last is None:
        return None
    trail, spot = [first], first
    for _ in range(100000):
        if float(np.linalg.norm(last - spot)) <= step:
            trail.append(last)
            return np.asarray(trail)
        normals = []
        for axis, point, size in offsets:
            offset = spot - point
            level = offset - (offset @ axis) * axis
            normals.append(level / np.linalg.norm(level))
        way = np.cross(normals[0], normals[1])
        way /= np.linalg.norm(way)
        if way @ (last - spot) < 0 and len(trail) == 1:
            way = -way
        elif len(trail) > 1 and way @ (trail[-1] - trail[-2]) < 0:
            way = -way
        nxt = pipe.spine_point(spot + step * way, offsets)
        if nxt is None:
            return None
        trail.append(nxt)
        spot = nxt
    return None


def _support_of(pipe, surface):
    """Which support of the pipe a cylinder is (0 or 1), by identity with the surface it was found from; else None."""
    ids = getattr(pipe, 'support_ids', ())
    return ids.index(id(surface)) if id(surface) in ids else None


def find_pipes(candidates, mesh, across, recognised, max_radius=3.0):
    """Replace the blend pieces that together are one rolling-ball fillet between two crossing cylinders by one 'pipe'
    patch, which also takes the facets between those pieces that lie on it. Returns (candidates, pipes found)."""
    from collections import Counter, defaultdict

    if not PIPE or not candidates:
        return candidates, 0
    faces, vertices = np.asarray(mesh.faces), np.asarray(mesh.vertices, dtype=float)
    owner = np.full(len(faces), -1)
    for index, (_, _, ids) in enumerate(candidates):
        owner[ids] = index

    def size_of(kind, surface):
        if kind == 'cylinder':
            return float(surface.radius)
        return float(surface.numbers[-1]) if kind == 'torus' else None

    beside = defaultdict(Counter)
    for index, (_, _, ids) in enumerate(candidates):
        for other in owner[across[ids].ravel()].tolist():
            if other >= 0 and other != index:
                beside[index][other] += 1
    pieces = [index for index, (kind, surface, ids) in enumerate(candidates)
              if kind in ('torus', 'cylinder') and id(surface) not in recognised
              and size_of(kind, surface) is not None and size_of(kind, surface) <= max_radius]
    used, found = set(), []
    for seed in sorted(pieces, key=lambda index: -len(candidates[index][2])):
        if seed in used:
            continue
        kind, surface, ids = candidates[seed]
        radius = size_of(kind, surface)
        supports = sorted((other for other in beside[seed] if candidates[other][0] == 'cylinder'
                           and abs(float(candidates[other][1].radius) - radius) > 0.1 * radius),
                          key=lambda other: -beside[seed][other])
        best = None
        for a in range(len(supports)):
            for b in range(a + 1, len(supports)):
                one, two = candidates[supports[a]][1], candidates[supports[b]][1]
                pipe = fit_pipe((one.axis, one.point, one.radius), (two.axis, two.point, two.radius), radius,
                                vertices[np.unique(faces[ids])])
                if pipe is not None:
                    best = (pipe, supports[a], supports[b])
                    break
            if best:
                break
        if best is None:
            continue
        pipe, first, second = best
        pipe.support_ids = (id(candidates[first][1]), id(candidates[second][1]))
        region, members, frontier = set(ids.tolist()), {seed}, list(beside[seed])
        on_pipe = {}

        def fits(corners):
            missing = [corner for corner in corners if corner not in on_pipe]
            if missing:
                gaps = np.abs(pipe.distance(vertices[missing]))
                on_pipe.update(zip(missing, (gaps <= PIPE_FIT_MM).tolist()))
            return all(on_pipe[corner] for corner in corners)

        while frontier:                                # other pieces of the same fillet, and scraps lying on it
            other = frontier.pop()
            if other in members or other in used or other in (first, second):
                continue
            o_kind, o_surface, o_ids = candidates[other]
            scrap = len(o_ids) <= MAX_SCRAP
            if other not in pieces and not scrap:
                continue
            if not scrap and abs(size_of(o_kind, o_surface) - radius) > 0.05 * radius:
                continue
            if not fits(np.unique(faces[o_ids]).tolist()):
                continue
            members.add(other)
            region.update(o_ids.tolist())
            frontier += list(beside[other])
        grown = True                                   # facets between and beside them that lie on it
        while grown:
            grown = False
            for face in np.unique(across[sorted(region)].ravel()).tolist():
                if face in region or owner[face] >= 0:
                    continue
                if fits(faces[face].tolist()):
                    region.add(face)
                    grown = True
        if len(members) < 2:
            continue
        used.update(members)
        # Straight fillets that continue the pipe, of its radius, whose axis touches the spine and runs along it there (the
        # straight sides of a slot whose end the pipe rounds). The pipe ends at the plane through that point square to
        # their axis, and so do they: the triangles on the wrong side of it change hands, and the two meet in one arc.
        pipe.continuation_ids, moves = [], {}
        centres = np.asarray(mesh.triangles_center)
        for other in sorted({o for member in members for o in beside[member]} - members - {first, second}):
            o_kind, o_surface, o_ids = candidates[other]
            if o_kind != 'cylinder' or abs(float(o_surface.radius) - radius) > 0.02 * radius or other in used:
                continue
            next_to = [face for face in o_ids.tolist() if any(int(o) in region for o in across[face])]
            if not next_to:
                continue
            spot = touching(pipe, o_surface.axis, o_surface.point, centres[next_to].mean(axis=0))
            if spot is None:
                continue
            way = np.asarray(o_surface.axis, dtype=float) / np.linalg.norm(o_surface.axis)
            if float(((centres[o_ids] - spot) @ way).mean()) < 0:
                way = -way                             # from the pipe towards the fillet
            near = 4 * radius
            mine = np.asarray(sorted(region), dtype=int)
            close = np.linalg.norm(centres[mine] - spot, axis=1) <= near
            give = mine[close & ((centres[mine] - spot) @ way > 0)]
            close = np.linalg.norm(centres[o_ids] - spot, axis=1) <= near
            take = o_ids[close & ((centres[o_ids] - spot) @ way < 0)]
            region.difference_update(give.tolist())
            region.update(take.tolist())
            moves[other] = (give, take)
            pipe.continuation_ids.append(id(o_surface))
        found.append(('pipe', pipe, np.asarray(sorted(region), dtype=int), sorted(members), moves))
    if not found:
        return candidates, 0
    gone = set(index for item in found for index in item[3])
    taken = np.zeros(len(faces), dtype=bool)
    for item in found:
        taken[item[2]] = True
    given = {}
    for item in found:
        for other, (give, take) in item[4].items():
            given.setdefault(other, []).append(give)
    kept = []
    for index, (kind, surface, ids) in enumerate(candidates):
        if index in gone:
            continue
        ids = ids[~taken[ids]]
        if index in given:
            ids = np.union1d(ids, np.concatenate(given[index])).astype(int)
        if len(ids):
            kept.append((kind, surface, ids))
    for kind, pipe, ids, members, _ in found:
        pipe.pieces = [candidates[index] for index in members]
        kept.append((kind, pipe, ids))
    kept.sort(key=lambda item: -len(item[2]))
    return kept, len(found)


class PipeGeometry:
    """A pipe's face geometry: the B-spline `surface` (u along the spine 0..1, w across: 0 on the first support's
    contact curve, 1 on the second's), the two contact curves `iso` (its iso-curves at w 0 and 1), and how far the
    surface strays from the true pipe (`error`)."""

    def __init__(self, surface, iso, error, trail):
        self.surface, self.iso, self.error, self.trail = surface, iso, error, trail
        self.w_of = (0.0, 1.0)
        self._uv = {}                   # a point's exact coordinates -> where it lies on the surface (see uv)

    def param(self, which, point):
        from OCP.GeomAPI import GeomAPI_ProjectPointOnCurve
        from OCP.gp import gp_Pnt

        projection = GeomAPI_ProjectPointOnCurve(gp_Pnt(*(float(value) for value in point)), self.iso[which])
        if projection.NbPoints() == 0:
            return None
        return float(projection.LowerDistanceParameter())

    def uv(self, point):
        """Where on the surface the point of it nearest `point` lies, (u, v), or None.

        Kept per point, by its exact coordinates. The surface is never changed once made, and the projection depends
        only on it and the point. This geometry is kept from one attempt of the STL-surface route to the next
        (rebuild_patches._assemble's pipe_geometry), and each round projects the same corners and edge points again:
        they give what they gave the first time. With FLATFACE_CHECK_REUSE=1 a kept point is projected again and must
        give the same."""
        from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
        from OCP.gp import gp_Pnt

        key = np.asarray(point, dtype=float).tobytes()
        if key in self._uv and not _CHECK_REUSE:
            return self._uv[key]
        projection = GeomAPI_ProjectPointOnSurf(gp_Pnt(*(float(value) for value in point)), self.surface)
        if projection.NbPoints() == 0:
            found = None
        else:
            u, v = projection.LowerDistanceParameters()
            found = float(u), float(v)
        if key in self._uv and repr(self._uv[key]) != repr(found):
            import sys
            message = f'reused projection differs from the one worked out again: {self._uv[key]!r} != {found!r}'
            sys.stderr.write('FLATFACE_CHECK_REUSE: ' + message + '\n')
            raise AssertionError(message)
        self._uv[key] = found
        return found


def _occ_knots(knots):
    values, counts = [], []
    for knot in knots:
        if values and abs(knot - values[-1]) < 1e-14:
            counts[-1] += 1
        else:
            values.append(float(knot))
            counts.append(1)
    return values, counts


def pipe_surface(pipe, near_points, margin=0.15):
    """The geometry of the face of `pipe` that covers points near `near_points` (the vertices of its outline), with
    a margin along the spine at both ends. Across the pipe the surface is a rational quadratic in two spans: an exact
    circular arc from one curve of contact to the other. Along it a cubic through cross-sections set closer together
    until the surface is exact (EXACT_PIPE_MM). None when the spine cannot be followed."""
    geometry = None
    for step in (0.2, 0.1, 0.05, 0.025):
        geometry = _pipe_surface(pipe, near_points, margin, step)
        if geometry is None or geometry.error <= EXACT_PIPE_MM:
            break
    return geometry


def _pipe_surface(pipe, near_points, margin, step):
    from OCP.Geom import Geom_BSplineSurface
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal, TColStd_Array2OfReal
    from OCP.gp import gp_Pnt
    from scipy.interpolate import make_interp_spline

    offsets = pipe.offsets()
    centres = [pipe.spine_point(point, offsets) for point in np.asarray(near_points, dtype=float)]
    centres = np.asarray([centre for centre in centres if centre is not None])
    if len(centres) < 2:
        return None
    apart = np.linalg.norm(centres[:, None, :] - centres[None, :, :], axis=2)
    a, b = np.unravel_index(int(np.argmax(apart)), apart.shape)
    # The spine may close on itself (round a hole), so it is followed through the point most in between the two ends,
    # which lies on the fillet: from one end to it, and from it to the other.
    middle = int(np.argmax(np.minimum(apart[a], apart[b])))
    fine = min(step, SPINE_STEP_MM)
    one = trace_spine(pipe, centres[a], centres[middle], step=fine)
    two = trace_spine(pipe, centres[middle], centres[b], step=fine)
    if one is None or two is None:
        return None
    trail = np.vstack([one, two[1:]])

    def extend(points, end):
        """`margin` more of the spine beyond one end, in steps."""
        spot, before = (points[-1], points[-2]) if end else (points[0], points[1])
        more = []
        for _ in range(max(1, int(math.ceil(margin / fine)))):
            way = (spot - before) / np.linalg.norm(spot - before) * fine
            nxt = pipe.spine_point(spot + way, offsets)
            if nxt is None:
                break
            more.append(nxt)
            spot, before = nxt, spot
        return more

    trail = np.vstack([np.asarray(extend(trail, False)[::-1]).reshape(-1, 3), trail,
                       np.asarray(extend(trail, True)).reshape(-1, 3)])
    lengths = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(trail, axis=0), axis=1))]
    if lengths[-1] <= 4 * step:
        return None
    # cross-sections about `step` apart along the spine, the ends included
    count = max(5, int(math.ceil(lengths[-1] / step)) + 1)
    targets = np.linspace(0.0, lengths[-1], count)
    sections = []
    for target in targets:
        index = min(max(int(np.searchsorted(lengths, target)), 1), len(lengths) - 1)
        share = (target - lengths[index - 1]) / max(lengths[index] - lengths[index - 1], 1e-15)
        centre = pipe.spine_point(trail[index - 1] + share * (trail[index] - trail[index - 1]), offsets)
        if centre is None:
            return None
        sections.append(centre)
    sections = np.asarray(sections)
    u = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(sections, axis=0), axis=1))]
    u /= u[-1]
    rows = []                                              # per section: the arc's five poles (homogeneous) in two spans
    for centre in sections:
        tangent = pipe.tangent(centre, offsets)
        first = (pipe.contact(centre, 0) - centre) / pipe.radius
        second = (pipe.contact(centre, 1) - centre) / pipe.radius
        angle = math.atan2(float(np.cross(first, second) @ tangent), float(first @ second))
        turned = np.cross(tangent, first)

        def on_arc(fraction):
            return centre + pipe.radius * (math.cos(fraction * angle) * first + math.sin(fraction * angle) * turned)

        quarter = math.cos(angle / 4)                      # each span is half the arc: weight cos(span / 2)
        corner = lambda low, high: centre + (on_arc(low) + on_arc(high) - 2 * centre) / 2 / quarter ** 2
        poles = [on_arc(0.0), corner(0.0, 0.5), on_arc(0.5), corner(0.5, 1.0), on_arc(1.0)]
        weights = [1.0, quarter, 1.0, quarter, 1.0]
        rows.append([np.r_[weight * pole, weight] for pole, weight in zip(poles, weights)])
    rows = np.asarray(rows)                                # [section, pole across, xyzw]
    along = make_interp_spline(u, rows, k=3, axis=0)
    homogeneous = along.c                                  # [pole along, pole across, xyzw]
    count_u, count_w = homogeneous.shape[:2]
    array, weights = TColgp_Array2OfPnt(1, count_u, 1, count_w), TColStd_Array2OfReal(1, count_u, 1, count_w)
    for i in range(count_u):
        for j in range(count_w):
            weight = float(homogeneous[i, j, 3])
            if weight <= 0:
                return None
            array.SetValue(i + 1, j + 1, gp_Pnt(*(float(value) / weight for value in homogeneous[i, j, :3])))
            weights.SetValue(i + 1, j + 1, weight)
    values, counts = _occ_knots(along.t)
    u_knots, u_counts = TColStd_Array1OfReal(1, len(values)), TColStd_Array1OfInteger(1, len(values))
    for index, (value, times) in enumerate(zip(values, counts), start=1):
        u_knots.SetValue(index, value)
        u_counts.SetValue(index, times)
    w_knots, w_counts = TColStd_Array1OfReal(1, 3), TColStd_Array1OfInteger(1, 3)
    for index, (value, times) in enumerate(((0.0, 3), (0.5, 2), (1.0, 3)), start=1):
        w_knots.SetValue(index, value)
        w_counts.SetValue(index, times)
    surface = Geom_BSplineSurface(array, weights, u_knots, w_knots, u_counts, w_counts, 3, 2)
    iso = (surface.VIso(0.0), surface.VIso(1.0))
    # how far the surface strays from the true pipe between the sections, and its curves of contact from the supports
    probes = np.r_[(u[:-1] + u[1:]) / 2, u]
    spots = np.array([surface.Value(float(share), float(w)).Coord() for share in probes.tolist()
                      for w in (0.0, 0.25, 0.5, 0.75, 1.0)])
    error = float(np.abs(pipe.distance(spots)).max())         # all at once: the same distances, one Newton for all
    for which in (0, 1):
        axis, point, size = pipe.supports[which]
        for share in probes.tolist():
            spot = iso[which].Value(float(share))
            offset = np.array([spot.X(), spot.Y(), spot.Z()]) - point
            error = max(error, abs(float(np.linalg.norm(offset - (offset @ axis) * axis)) - size))
    return PipeGeometry(surface, iso, error, sections)


def contact_meeting(pipe, which, locus, near, limit=0.01):
    """Where the pipe's curve of contact with support `which` meets a corner's locus on that support, nearest to
    `near`: a ruling of the support (('line', point, direction)) or a circle about its axis (('circle', centre, normal,
    radius)). None when it does not, within `limit` of `near`."""
    axis, point, size = pipe.supports[which]
    offsets = pipe.offsets()
    if locus[0] == 'line':
        offset = locus[1] - point
        level = offset - (offset @ axis) * axis
        if np.linalg.norm(level) < 1e-12 or abs(abs(float(locus[2] @ axis)) - 1) > 1e-9:
            return None
        first = level / np.linalg.norm(level)
        second = np.cross(axis, first)

        def miss(centre):                               # how far round the axis from the ruling, as a length
            offset = centre - point
            return float(offset @ second) / max(float(np.linalg.norm(offset - (offset @ axis) * axis)), 1e-12) * size
    elif locus[0] == 'circle':
        if abs(abs(float(locus[2] @ axis)) - 1) > 1e-9:
            return None
        height = float((locus[1] - point) @ axis)

        def miss(centre):                               # how far up the axis from the circle
            return float((centre - point) @ axis) - height
    else:
        return None
    # the ball touches the support at the same angle about its axis and the same height as its centre
    centre = pipe.nearest(np.asarray(near, dtype=float) + pipe.signs[which] * pipe.radius * (
        (np.asarray(near) - point - ((np.asarray(near) - point) @ axis) * axis)
        / max(np.linalg.norm(np.asarray(near) - point - ((np.asarray(near) - point) @ axis) * axis), 1e-12)), offsets)
    if centre is None:
        return None
    step = 1e-4
    for _ in range(50):
        here = miss(centre)
        if abs(here) < 1e-13:
            break
        way = pipe.tangent(centre, offsets)
        ahead = pipe.spine_point(centre + step * way, offsets)
        if ahead is None:
            return None
        slope = (miss(ahead) - here) / step
        if abs(slope) < 1e-9:
            return None
        centre = pipe.spine_point(centre - here / slope * way, offsets)
        if centre is None:
            return None
    else:
        return None
    spot = pipe.contact(centre, which)
    return spot if float(np.linalg.norm(spot - near)) <= limit else None
