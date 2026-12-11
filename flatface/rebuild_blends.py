"""Names for the curved triangles recognition leaves without one (prototype rebuild engine).

Recognition names a patch only when the whole patch is one surface. A run of fillets is not: a
straight fillet is a cylinder, the fillet round a rounded corner or a hole is a torus, and where
three fillets meet there is a sphere. Joined by gentle creases they form one patch, and all of it
stays unnamed. This module names the pieces, for the solid that is built on the STL surface:

  from a strip      the longest edge of a strip of a cylinder is a ruling. Strips with the same
                    ruling lie on one cylinder. A thin slice of a torus passes that test too, so
                    the strip beside it is asked: if its rulings point another way, both are chords
                    of circles about one axis, and that axis is tried first
  from an axis      a blend shares its axis with what it runs round. Turned about the axis of a
                    cylinder, cone or torus that is known, the outline of the triangles beside it
                    is a line (cylinder, cone) or a circle (torus, sphere), found without a search
  from scratch      a small neighbourhood is fitted with a sphere or a cone where neither applies

Whatever is found must pass through the vertices to the tolerance recognition itself uses, and
its facets must stay within the deviation limit. A small flat region whose corners all lie on a
surface is a strip of it and is taken along, whole or not at all.
"""
from __future__ import annotations

import math

import numpy as np

from . import native
from .stopping import checkpoint
from .rebuild_recognise import TANGENCY_LIMIT, Cylinder, Revolved, _start_from_outline, frame, outline, screw_motion

HOOD = 14                 # triangles in the neighbourhood a fit starts from
MIN_HOOD = 6
MIN_RULED = 6             # triangles of a ruled neighbourhood: three strips, four rulings
MIN_CLAIM = 8             # triangles a surface must take to be named
HOOD_SHARE = 0.7          # share of the neighbourhood the fitted surface has to take
MIN_TURN_DEG = 8.0        # the normals of a neighbourhood must turn at least this much for it to be called curved
MIN_SPAN_DEG = 20.0       # how far round an axis, or round a tube, a neighbourhood must reach to say what turns there
ROUNDS = 3                # naming one surface can clear the way for its neighbour
TAKEOVER = 4              # how many times larger a surface must be to take a cylinder recognition had named
REFITS = 4                # how often a surface is fitted again to what it has taken, while that grows
BAND_RING_MM = 1e-4       # a named torus whose vertices lie on two circles about its axis to within this is a band
                          # between them: it is the cone through both (see _bands_as_cones)
REACH_MM = 0.003          # how far from a surface that is settled a vertex may be and still be taken as lying on it;
                          # the solid moves outline vertices onto the exact surface by more than this


def _polish(residual, start, steps=12):
    """A few Levenberg-Marquardt steps with a numeric Jacobian: a handful of parameters, a few dozen points."""
    values = np.asarray(start, dtype=float)
    error = residual(values)
    cost = float(error @ error)
    damping = 1e-3
    for _ in range(steps):
        jacobian = np.empty((len(error), len(values)))
        for k in range(len(values)):
            step = 1e-7 * max(1.0, abs(values[k]))
            shifted = values.copy()
            shifted[k] += step
            jacobian[:, k] = (residual(shifted) - error) / step
        gradient, normal = jacobian.T @ error, jacobian.T @ jacobian
        moved = False
        for _ in range(8):
            try:
                move = np.linalg.solve(normal + damping * (np.diag(np.diag(normal)) + 1e-15 * np.eye(len(values))), -gradient)
            except np.linalg.LinAlgError:
                damping *= 10
                continue
            trial_error = residual(values + move)
            trial_cost = float(trial_error @ trial_error)
            if trial_cost < cost:
                values, error, cost, damping, moved = values + move, trial_error, trial_cost, damping / 5, True
                break
            damping *= 10
        if not moved or np.abs(move).max() < 1e-13 or cost < 1e-22 * len(error):
            break
    return values, float(np.abs(error).max())


def _polish_compiled(kind, points, axis, point, u, v, start, steps):
    """`_polish` with the residual of fit_cylinder or fit_revolved, in the compiled kernels; None without them."""
    kernels = native.kernels
    if kernels is None:
        return None
    values, worst = kernels.polish_revolved(kind, np.ascontiguousarray(points, dtype=float), native.triple(axis),
                                            native.triple(point), native.triple(u), native.triple(v),
                                            [float(x) for x in start], steps)
    return np.asarray(values), worst


def _split(points, axis, point):
    """How far along an axis each point is, and how far from it."""
    offset = points - point
    along = offset @ axis
    return along, np.sqrt(np.maximum(np.einsum('ij,ij->i', offset, offset) - along * along, 0.0))


def _circle(flat):
    system = np.c_[flat, np.ones(len(flat))]
    d, e, f = np.linalg.lstsq(system, -(flat ** 2).sum(axis=1), rcond=None)[0]
    centre = np.array([-d / 2, -e / 2])
    return centre, math.sqrt(max(centre @ centre - f, 0.0))


def fit_cylinder(points, axis, tolerance, gate, steps=12):
    """The cylinder through points along a guessed axis, or None when they are not within the tolerance of one."""
    u, v = frame(axis)
    origin = points.mean(axis=0)
    centre, radius = _circle(np.c_[(points - origin) @ u, (points - origin) @ v])
    point = origin + centre[0] * u + centre[1] * v
    worst = float(np.abs(_split(points, axis, point)[1] - radius).max())
    if worst > gate:
        return None
    if worst > 0.2 * tolerance:
        def residual(p):
            tilted = axis + p[0] * u + p[1] * v
            return _split(points, tilted / math.sqrt(tilted @ tilted), point + p[2] * u + p[3] * v)[1] - p[4]

        start = [0.0, 0.0, 0.0, 0.0, radius]
        p, worst = _polish_compiled('cylinder', points, axis, point, u, v, start, steps) or _polish(residual, start, steps)
        axis, point, radius = axis + p[0] * u + p[1] * v, point + p[2] * u + p[3] * v, p[4]
    if worst > tolerance or radius <= 0:
        return None
    return Cylinder(axis, point, radius)


def fit_revolved(kind, points, start, tolerance, gate, steps=12):
    """A cone or torus through points, polished from a first guess, or None."""
    if float(np.abs(start.distance(points)).max()) > gate:
        return None
    axis, point = start.axis, np.asarray(start.point, dtype=float)
    u, v = frame(axis)

    def parts(p):
        tilted = axis + p[0] * u + p[1] * v
        return tilted / math.sqrt(tilted @ tilted), point + p[2] * u + p[3] * v + p[4] * axis

    if kind == 'cone':
        def residual(p):
            along, away = _split(points, *parts(p))
            return away * math.cos(p[5]) - along * math.sin(p[5])
    else:
        def residual(p):
            along, away = _split(points, *parts(p))
            return np.hypot(along, away - p[5]) - p[6]

    first = [0.0, 0.0, 0.0, 0.0, 0.0, *start.numbers]
    p, worst = _polish_compiled(kind, points, axis, point, u, v, first, steps) or _polish(residual, first, steps)
    if worst > tolerance:
        return None
    return Revolved(kind, *parts(p), p[5:])


def fit_sphere(points, tolerance):
    system = np.c_[2 * points, np.ones(len(points))]
    solution = np.linalg.lstsq(system, (points ** 2).sum(axis=1), rcond=None)[0]
    centre = solution[:3]
    sphere = Revolved('sphere', np.array([0.0, 0.0, 1.0]), centre, [math.sqrt(max(solution[3] + centre @ centre, 0.0))])
    return sphere if float(np.abs(sphere.distance(points)).max()) <= tolerance else None


def _away(surface, points):
    """Distance of points from a Cylinder or a Revolved."""
    if isinstance(surface, Cylinder):
        return _split(points, surface.axis, surface.point)[1] - surface.radius
    return surface.distance(points)


def _normals(surface, points):
    if isinstance(surface, Cylinder):
        offset = points - surface.point
        radial = offset - np.outer(offset @ surface.axis, surface.axis)
        return radial / np.maximum(np.linalg.norm(radial, axis=1), 1e-12)[:, None]
    return surface.normals(points)


class _Namer:
    """The mesh as plain arrays, and the tests a surface has to pass to take triangles."""

    def __init__(self, mesh, found, across, groups, max_deviation):
        self.vertices = np.array(mesh.vertices, dtype=float)
        self.faces = np.array(mesh.faces)
        self.normals = np.array(mesh.face_normals, dtype=float)
        self.areas = np.array(mesh.area_faces, dtype=float)
        triangles = self.vertices[self.faces]
        self.centres = triangles.mean(axis=1)
        self.middles = (triangles + np.roll(triangles, 1, axis=1)) / 2
        self.across, self.max_deviation = across, max_deviation
        self.tolerance = max(found['vertex_tol'], 5e-4)
        self.group_of = np.full(len(self.faces), -1)
        self.group_size = np.zeros(len(groups) + 1, dtype=int)
        for number, group in enumerate(groups):
            self.group_of[np.asarray(group.face_ids, dtype=int)] = number
            self.group_size[number] = len(group.face_ids)
        kinds = np.array([kind for kind, _ in found['label']])
        self.unnamed = np.asarray(found['unnamed'], dtype=bool)
        # what a surface may take besides unnamed triangles: whole small flat regions whose corners all lie on it
        self.flat = np.isin(kinds, ('plane', 'raw')) & ~self.unnamed & ~np.asarray(found['threaded'], dtype=bool)
        # and whole cylinders that recognition named but that are far smaller than it: a few strips of a torus
        # near its rim pass for a cylinder of their own
        self.strips = np.full(len(self.faces), -1)
        self.strip_size = np.zeros(len(found['cylinders']) + 1, dtype=int)
        for number, cylinder in enumerate(found['cylinders']):
            if cylinder.thread is None and len(cylinder.faces):
                self.strips[np.asarray(cylinder.faces, dtype=int)] = number
                self.strip_size[number] = len(cylinder.faces)

    def ruling(self, face, rank=0):
        """Direction and middle of a triangle's longest edge (rank 0) or its second longest (rank 1)."""
        corners = self.vertices[self.faces[face]]
        edges = corners[[1, 2, 0]] - corners
        chosen = int(np.argsort(-np.einsum('ij,ij->i', edges, edges))[rank])
        return edges[chosen] / math.sqrt(edges[chosen] @ edges[chosen]), corners[chosen] + edges[chosen] / 2

    def ruled_only(self, faces, axis):
        """Those of the triangles that have an edge along the axis: a strip of a cylinder has, a slice of a torus has not."""
        corners = self.vertices[self.faces[faces]]
        edges = corners[:, [1, 2, 0]] - corners
        lengths = np.sqrt(np.einsum('ijk,ijk->ij', edges, edges))
        return faces[(np.abs(edges @ axis) >= math.cos(math.radians(0.5)) * lengths).any(axis=1)]

    def strip(self, seed, free, size=2 * HOOD, rank=0):
        """The seed and the free triangles round it that have an edge along one of the seed's long edges."""
        axis, _ = self.ruling(seed, rank)
        along, square = math.cos(math.radians(0.5)), math.sin(math.radians(2.0))
        hood, queue, seen = [], [seed], {seed}
        while queue and len(hood) < size:
            face = queue.pop(0)
            hood.append(face)
            for other in self.across[face].tolist():
                if other in seen or not free[other] or abs(self.normals[other] @ axis) > square:
                    continue
                corners = self.vertices[self.faces[other]]
                edges = corners[[1, 2, 0]] - corners
                if (np.abs(edges @ axis) >= along * np.sqrt(np.einsum('ij,ij->i', edges, edges))).any():
                    seen.add(other)
                    queue.append(other)
        return axis, np.asarray(hood)

    def ruled(self, seed, free):
        """A cylinder through a strip and the strips beside it that share its ruling, with the strip and which of
        the seed's long edges is the ruling; or None.

        Where a wall is cut into a zigzag of thin triangles, each has two long edges, a ruling and
        a diagonal, and the diagonal is the longer. So both are tried.
        """
        for rank in (0, 1):
            axis, hood = self.strip(seed, free, rank=rank)
            if len(hood) < MIN_RULED:
                continue
            normals = self.normals[hood]
            if math.degrees(math.acos(float(np.clip((normals @ normals[0]).min(), -1, 1)))) < MIN_TURN_DEG:
                continue
            points = self.vertices[np.unique(self.faces[hood])]
            cylinder = fit_cylinder(points, axis, self.tolerance, max(0.02, 0.05 * float(np.ptp(points, axis=0).max())), steps=6)
            if cylinder is None:
                continue
            u, v = frame(cylinder.axis)
            turns = np.arctan2((points - cylinder.point) @ v, (points - cylinder.point) @ u)
            if len(np.unique(np.round(turns / math.radians(0.5)))) >= 4:  # three rulings always lie on some cylinder
                return cylinder, hood, rank
        return None

    def turned(self, hood, rank, free):
        """Axes about which the strips beside a strip are turned, as (axis, point on it, the strip beside).

        A thin slice of a torus passes for a cylinder. The slice beside it gives it away: its rulings
        point another way, and both sets of rulings are chords of circles about the torus's axis.
        `rank` says which long edge of the strip's first triangle is its ruling.
        """
        first, middle = self.ruling(int(hood[0]), rank)
        inside = set(hood.tolist())
        tested = 0
        for face in hood.tolist():
            for other in self.across[face].tolist():
                if other in inside or not free[other]:
                    continue
                inside.add(other)
                for edge in (0, 1):
                    second, middle2 = self.ruling(other, edge)
                    lean = abs(float(first @ second))
                    if lean > math.cos(math.radians(0.5)) or lean < math.cos(math.radians(35.0)):
                        continue
                    axis = np.cross(first, second)
                    axis /= np.linalg.norm(axis)
                    try:
                        point = np.linalg.solve(np.array([first, second, axis]),
                                                np.array([first @ middle, second @ middle2, axis @ middle]))
                    except np.linalg.LinAlgError:
                        continue
                    yield axis, point, self.strip(other, free, HOOD, edge)[1]
                    tested += 1
                    if tested == 6:
                        return

    def about(self, hood, axis, point):
        """What a neighbourhood is when it is turned about a known axis: its outline there is a line or a circle."""
        points = self.vertices[np.unique(self.faces[hood])]
        along, away = _split(points, axis, point)
        if along.max() - along.min() > 1e-6:
            slope, level = np.polyfit(along, away, 1)
            if np.abs(away - (slope * along + level)).max() <= self.tolerance:
                if abs(slope) < 2e-3:
                    yield 'cylinder', Cylinder(axis, point, float(away.mean()))
                else:
                    yield 'cone', _start_from_outline('cone', points, {'axis': axis, 'point': point})
                return
        if len(points) < 5:
            return
        system = np.c_[along, away, np.ones(len(along))]
        d, e, f = np.linalg.lstsq(system, -(along ** 2 + away ** 2), rcond=None)[0]
        centre_along, centre_away = -d / 2, -e / 2
        minor = math.sqrt(max(centre_along ** 2 + centre_away ** 2 - f, 0.0))
        extent = float(np.linalg.norm(points.max(axis=0) - points.min(axis=0)))
        if not 0 < minor <= 20 * extent:
            return
        if np.abs(np.hypot(along - centre_along, away - centre_away) - minor).max() > self.tolerance:
            return
        tube = np.sort(np.arctan2(along - centre_along, away - centre_away))
        if 360.0 - math.degrees(float(np.diff(np.r_[tube, tube[0] + 2 * math.pi]).max())) < MIN_SPAN_DEG:
            return                                         # too little of the round to tell a circle from a line
        centre = point + axis * centre_along
        if abs(centre_away) <= max(self.tolerance, 0.02 * minor):
            yield 'sphere', Revolved('sphere', axis, centre, [minor])
        else:
            yield 'torus', Revolved('torus', axis, centre, [abs(centre_away), minor])

    def alone(self, hood):
        """Surfaces through a neighbourhood that needs no neighbour to tell what it is: a cone, a sphere, a torus."""
        points = self.vertices[np.unique(self.faces[hood])]
        normals, areas, centres = self.normals[hood], self.areas[hood], self.centres[hood]
        extent = float(np.linalg.norm(points.max(axis=0) - points.min(axis=0)))
        mean = normals.T @ areas
        if math.degrees(math.acos(float(np.clip((normals @ (mean / max(np.linalg.norm(mean), 1e-12))).min(), -1, 1)))) < MIN_TURN_DEG:
            return
        gate = max(0.005, 0.01 * extent)
        try:
            motion = screw_motion(centres, normals, areas)
        except Exception:
            motion = None
        turning = motion is not None and motion['rms'] <= TANGENCY_LIMIT
        if turning:
            along, away = outline(points, motion)
            slope, level = np.polyfit(along, away, 1)
            if abs(slope) >= 1e-3 and np.abs(away - (slope * along + level)).max() <= gate:
                try:
                    cone = fit_revolved('cone', points, _start_from_outline('cone', points, motion), self.tolerance, gate)
                    if cone is not None and 1.0 < math.degrees(cone.numbers[0]) < 89.0:
                        yield 'cone', cone
                except Exception:
                    pass
        sphere = fit_sphere(points, self.tolerance)
        if sphere is not None and sphere.numbers[0] < 20 * extent:
            spread = normals - normals.mean(axis=0)
            widths = np.sqrt(np.maximum(np.linalg.eigvalsh(spread.T @ spread / len(spread)), 0.0))
            if widths[1] >= 0.25 * widths[2]:          # a strip turns one way only and says nothing about a sphere
                yield 'sphere', sphere
        if turning:
            try:
                start = _start_from_outline('torus', points, motion)
                if start.numbers[0] > max(self.tolerance, 0.02 * start.numbers[1]):
                    torus = fit_revolved('torus', points, start, self.tolerance, gate)
                    if torus is not None and 0 < torus.numbers[1] < 20 * extent and 0 < torus.numbers[0] < 200 * extent:
                        yield 'torus', torus
            except Exception:
                pass

    def claim(self, surface, free, tolerance=None):
        """Free triangles whose corners are on the surface and whose facet stays within the deviation of it."""
        on = np.abs(_away(surface, self.vertices)) <= (self.tolerance if tolerance is None else tolerance)
        chosen = np.flatnonzero((free | self.flat | (self.strips >= 0)) & on[self.faces].all(axis=1))
        if not len(chosen):
            return chosen
        centres = self.centres[chosen]
        deviation = np.abs(_away(surface, centres))
        for corner in range(3):
            deviation = np.maximum(deviation, np.abs(_away(surface, self.middles[chosen, corner])))
        agree = np.abs((_normals(surface, centres) * self.normals[chosen]).sum(axis=1)) >= math.cos(math.radians(30))
        chosen = chosen[(deviation <= self.max_deviation) & agree]
        flat = self.flat[chosen]
        if flat.any():                                 # a flat region is taken whole or not at all
            group = self.group_of[chosen]
            grouped = flat & (group >= 0)
            taken = np.bincount(group[grouped], minlength=len(self.group_size))
            chosen = chosen[~grouped | (taken[np.maximum(group, 0)] == self.group_size[np.maximum(group, 0)])]
        strip = self.strips[chosen]
        if (strip >= 0).any():                         # a recognised cylinder is taken whole, and only by something far larger
            own = int((strip < 0).sum())
            taken = np.bincount(strip[strip >= 0], minlength=len(self.strip_size))
            size = self.strip_size[np.maximum(strip, 0)]
            chosen = chosen[(strip < 0) | ((taken[np.maximum(strip, 0)] == size) & (own >= TAKEOVER * size))]
        return chosen

    def round_axis(self, surface, chosen):
        """How many degrees round the surface's axis the triangles reach."""
        offset = self.vertices[np.unique(self.faces[chosen])] - surface.point
        u, v = frame(surface.axis)
        turns = np.sort(np.arctan2(offset @ v, offset @ u))
        return 360.0 - math.degrees(float(np.diff(np.r_[turns, turns[0] + 2 * math.pi]).max()))

    def refit(self, kind, surface, chosen):
        points = self.vertices[np.unique(self.faces[chosen])]
        if kind == 'cylinder':
            return fit_cylinder(points, surface.axis, self.tolerance, self.tolerance, steps=25)
        if kind == 'sphere':
            return fit_sphere(points, self.tolerance)
        return fit_revolved(kind, points, surface, self.tolerance, self.tolerance, steps=25)


def _hood(seed, free, across, size=HOOD):
    """A triangle and the free triangles nearest to it across edges."""
    hood, queue, seen = [], [seed], {seed}
    while queue and len(hood) < size:
        face = queue.pop(0)
        hood.append(face)
        for other in across[face].tolist():
            if other not in seen and free[other]:
                seen.add(other)
                queue.append(other)
    return np.asarray(hood)


def name_blends(mesh, found, across, groups, max_deviation):
    """Cylinders, cones, tori and spheres among the triangles recognition left unnamed.

    `across` gives the triangle on the other side of each edge of each triangle, `groups` the flat
    regions of the mesh. Returns a list of (kind, surface, triangles); a surface is a Cylinder or a
    Revolved as recognition makes them.
    """
    namer = _Namer(mesh, found, across, groups, max_deviation)
    free = namer.unnamed.copy()
    for surface in found['revolved']:                   # what recognition named stays as it is
        if len(surface.faces):
            free[surface.faces] = False
    tried = np.zeros(len(namer.faces), dtype=bool)
    named = []

    def take(kind, surface, hood, least=MIN_CLAIM, ruled=False):
        def claim(surface, tolerance=None):
            chosen = namer.claim(surface, free, tolerance)
            return namer.ruled_only(chosen, surface.axis) if ruled and len(chosen) else chosen

        chosen = claim(surface)
        if len(chosen) < least or np.isin(hood, chosen).mean() < HOOD_SHARE:
            return False
        for _ in range(REFITS):                        # the whole patch says more than the neighbourhood it started from
            better = namer.refit(kind, surface, chosen)
            again = claim(better) if better is not None else chosen
            if better is None or len(again) < len(chosen):
                break
            grown = len(again) > len(chosen)
            surface, chosen = better, again
            if not grown:
                break
        if not ruled and kind != 'sphere' and namer.round_axis(surface, chosen) < MIN_SPAN_DEG:
            return False                               # a strip that hardly goes round an axis fits many surfaces about it:
                                                       # the end of a fillet and a slice of the torus beside it fit a torus
                                                       # of enormous radius. What turns about an axis reaches round it
        chosen = np.union1d(chosen, claim(surface, REACH_MM))   # settled: the rows at its rim that rounding kept off it
        free[chosen] = False
        namer.flat[chosen] = False
        namer.strips[chosen] = -1
        tried[chosen] = True
        named.append((kind, surface, chosen))
        return True

    def from_strips_and_scratch():
        for seed in np.argsort(-namer.areas).tolist():
            checkpoint()
            if not free[seed] or tried[seed]:
                continue
            tried[seed] = True
            strip = namer.ruled(seed, free)
            while strip is not None and free[seed]:
                # a slice of something turned about an axis? then that takes it, and the strip is looked at again
                if any(take(kind, surface, beside) for axis, point, beside in namer.turned(strip[1], strip[2], free)
                       for kind, surface in namer.about(beside, axis, point) if kind != 'cylinder'):
                    strip = namer.ruled(seed, free) if free[seed] else None
                    continue
                take('cylinder', strip[0], strip[1], MIN_RULED, True)
                break
            if not free[seed]:
                continue
            hood = _hood(seed, free, across)
            if len(hood) >= MIN_HOOD and not any(take(kind, surface, hood) for kind, surface in namer.alone(hood)):
                tried[hood[:4]] = True                 # nothing passes through this neighbourhood

    def from_axes(queue):
        done = 0
        while done < len(queue):
            axis, point, ids = queue[done]
            done += 1
            beside = np.unique(across[ids].ravel())
            for start in beside[free[beside]].tolist():
                if not free[start]:
                    continue
                hood = _hood(start, free, across)
                if len(hood) < MIN_HOOD:
                    continue
                before = len(named)
                if any(take(kind, surface, hood) for kind, surface in namer.about(hood, axis, point)):
                    kind, surface, chosen = named[before]
                    if kind != 'sphere':
                        queue.append((surface.axis, surface.point, chosen))

    known = [(surface.axis, surface.point, np.asarray(surface.faces, dtype=int)) for surface in found['cylinders']
             if surface.thread is None and len(surface.faces)]
    known += [(surface.axis, surface.point, np.asarray(surface.faces, dtype=int)) for surface in found['revolved']
              if surface.kind in ('cone', 'torus') and len(surface.faces)]
    for _ in range(ROUNDS):
        before = len(named)
        from_strips_and_scratch()
        from_axes(known + [(surface.axis, surface.point, ids) for kind, surface, ids in named if kind != 'sphere'])
        if len(named) == before:
            break
        tried[free] = False                            # what was named may have cleared the way for a neighbour
        known = []
    return _bands_as_cones(namer, _joined(namer, named))


def _bands_as_cones(namer, named):
    """A torus named on a band whose vertices all lie on two circles about its axis is the cone through those circles.

    Through two circles about one axis pass many tori and one cone. A narrow band between two chamfer faces, say, has no
    vertex but on its two edges, and a torus fitted to it from a poorly judged axis passes through both circles all the
    same, bulging past the band's flat triangles in the middle; the cone is what the band's triangles say, and it lies
    on the same axis, so it is drawn with the surfaces about that axis."""
    out = []
    for kind, surface, chosen in named:
        if kind == 'torus':
            offset = namer.vertices[np.unique(namer.faces[chosen])] - surface.point
            along = offset @ surface.axis
            away = np.linalg.norm(offset - np.outer(along, surface.axis), axis=1)
            low = along <= along.min() + BAND_RING_MM
            high = along >= along.max() - BAND_RING_MM
            if (low | high).all() and np.ptp(away[low]) <= BAND_RING_MM and np.ptp(away[high]) <= BAND_RING_MM:
                (h1, r1), (h2, r2) = (float(along[low].mean()), float(away[low].mean())), (float(along[high].mean()),
                                                                                       float(away[high].mean()))
                slope = (r2 - r1) / (h2 - h1)
                angle = math.atan(abs(slope))
                if math.radians(1.0) < angle < math.radians(89.0):
                    way = surface.axis * (1.0 if slope > 0 else -1.0)
                    apex = surface.point + (h1 - r1 / slope) * surface.axis
                    cone = Revolved('cone', way, apex, [angle])
                    if np.abs(cone.distance(namer.vertices[np.unique(namer.faces[chosen])])).max() <= BAND_RING_MM:
                        cone.faces = surface.faces
                        out.append(('cone', cone, chosen))
                        continue
        out.append((kind, surface, chosen))
    return out


def _joined(namer, named):
    """Join what is one surface: a piece whose every triangle lies on a larger surface belongs to that surface.

    A torus found from two ends comes as two tori with the same numbers, and a slice of it that
    was cut off between them passes for a small cylinder.
    """
    named = sorted(named, key=lambda item: -len(item[2]))
    gone = set()
    for first, (kind, surface, chosen) in enumerate(named):
        if first in gone:
            continue
        on = np.abs(_away(surface, namer.vertices)) <= REACH_MM
        for second in range(first + 1, len(named)):
            other = named[second][2]
            if second in gone or not on[namer.faces[other]].all():
                continue
            centres = namer.centres[other]
            deviation = np.abs(_away(surface, centres))
            for corner in range(3):
                deviation = np.maximum(deviation, np.abs(_away(surface, namer.middles[other, corner])))
            agree = np.abs((_normals(surface, centres) * namer.normals[other]).sum(axis=1)) >= math.cos(math.radians(30))
            if (deviation <= namer.max_deviation).all() and agree.all():
                chosen = np.concatenate([chosen, other])
                gone.add(second)
        if len(chosen) > len(named[first][2]):
            better = namer.refit(kind, surface, chosen)
            named[first] = (kind, better if better is not None else surface, np.sort(chosen))
    return [item for index, item in enumerate(named) if index not in gone]
