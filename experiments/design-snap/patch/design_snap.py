"""Design-intent snapping (prototype, design-snap experiment): make the relations a designer gave the surfaces exact.

Recognition fits every surface on its own, by least squares. One design value then comes out a little off (6.199764
for 6.2), one design surface fitted in two places comes out as two (3.999674 and 4.000512), and surfaces that are
tangent, coaxial or equal in the design are so only to within a micrometre or so. A CAD program that edits the part
needs those relations exact.

This pass runs after recognition, before any outline is drawn. It

  1. makes directions exact: world axes, round angles in a world plane, and parallel families;
  2. refits each surface with its direction fixed;
  3. finds the relations among the surfaces: one surface fitted twice (or more), coaxial axes, surfaces tangent where
     they meet, equal radii, and sizes and positions that are round design values (mm and inch);
  4. fits each group of related surfaces again with those relations as exact constraints (Gauss-Newton on the
     vertices' distances, null-space method for the constraints), adding the relations one at a time, strongest
     first. A relation is kept only if afterwards every vertex of every surface it touches lies within LIMIT_MM of
     its surface (or no further than before, where it was further already) and no surface fits its own vertices much
     worse than it did (FIT_GROWTH). Otherwise it is reported, with how far it would have moved the vertices, and left.

It works on its own simple description of the surfaces (Surface) and writes the result back into the engine's planes
and surface objects (apply). A snapped surface object carries `design`, which tells _fit_stack to take its axis and
radius as they are instead of fitting a circle to the patch's vertices again.
"""
from __future__ import annotations

import math
import time
from collections import Counter, defaultdict

import numpy as np

LIMIT_MM = 0.003            # no vertex further than this from its surface after a snap (unless it was further already)
FIT_GROWTH = 3.0            # ... and a surface's RMS distance may grow at most this many times ...
FIT_FLOOR_MM = 5e-5         # ... plus this much
NOISE_FLOOR_MM = 2e-6       # a surface's distances are weighted by its own spread, never taken as finer than this
HUBER = 4.0                 # vertices further off than this many spreads count less in a fit (Huber weights) ...
HUBER_ROUNDS = 4            # ... for the first rounds of a fit; after that
TUKEY = 4.685               # vertices further off than this many spreads do not count at all (Tukey's biweight)
DIRECTION_RAD = 3e-4        # directions this close to a world axis, a round angle or each other are snapped together
RELATION_MM = 0.003         # sizes, positions and gaps this close to a relation are tried as that relation
ROUND_SHARE = 1 / 50        # a round value is tried when the fitted value is within this share of its grid ...
GRIDS_MM = (10.0, 5.0, 1.0, 0.5, 0.25, 0.1, 0.05, 0.025, 0.01, 0.005)
GRIDS_IN = tuple(25.4 * step for step in (1 / 8, 1 / 16, 1 / 32, 1 / 64, 0.1, 0.05, 0.025, 0.01, 0.005))
GRIDS_DEG = (45.0, 15.0, 5.0, 1.0, 0.5)
MIN_PLANE_AREA = 0.5        # flat groups smaller than this take part only through tangency and direction
NEAR_MM = 0.05              # two surfaces are neighbours where vertices of the two lie this close (or are shared)
TOUCH_RAD = math.radians(0.25)  # two surfaces touch where their normals agree this well where they meet
CONTACT_NEAR_MM = 2.0       # cylinders on crossing axes touch where the point lies this near both patches
import os as _os
TANGENT_FIT = _os.environ.get('FLATFACE_DESIGN_TANGENT_FIT', '1') != '0'   # tangent junctions keep fitted values
AXES = np.eye(3)


# ----------------------------------------------------------------------------------------------- surfaces

_FRAMES = {}


def frame_of(axis):
    """A right-handed frame (u, v) square to `axis`; for a world axis the other two world axes in order."""
    axis = np.asarray(axis, dtype=float)
    key = axis.tobytes()
    found = _FRAMES.get(key)
    if found is None:
        found = _FRAMES[key] = _frame_of(axis)
    return found


def _frame_of(axis):
    k = int(np.argmax(np.abs(axis)))
    if abs(abs(axis[k]) - 1.0) < 1e-15:
        u, v = AXES[(k + 1) % 3].copy(), AXES[(k + 2) % 3].copy()
        if np.cross(u, v) @ axis < 0:
            u, v = v, u
        return u, v
    helper = AXES[int(np.argmin(np.abs(axis)))]
    u = np.cross(axis, helper)
    u /= np.linalg.norm(u)
    return u, np.cross(axis, u)


class Surface:
    """One surface in the pass's own terms.

    plane     axis = normal, level: normal . x = level
    cylinder  axis, point on the axis (closest to the origin), radius
    cone      axis (towards where it widens), point = apex, angle = half angle
    torus     axis, point = centre, major, minor
    sphere    point = centre, radius
    """

    def __init__(self, kind, name, ids, axis=None, point=None, level=0.0, radius=0.0, major=0.0, angle=0.0, refs=()):
        self.kind, self.name, self.ids = kind, name, np.asarray(ids, dtype=int)
        self.axis = None if axis is None else np.asarray(axis, dtype=float) / np.linalg.norm(axis)
        self.point = np.zeros(3) if point is None else np.asarray(point, dtype=float)
        self.level, self.radius, self.major, self.angle = float(level), float(radius), float(major), float(angle)
        self.refs = list(refs)
        self.direction_snap = None
        self.area = 0.0

    # parameters with the direction held: the vector the fit works on
    def params(self):
        if self.kind == 'plane':
            return np.array([self.level])
        if self.kind == 'sphere':
            return np.r_[self.point, self.radius]
        u, v = frame_of(self.axis)
        s = np.array([self.point @ u, self.point @ v])
        if self.kind == 'cylinder':
            return np.r_[s, self.radius]
        h = float(self.point @ self.axis)
        if self.kind == 'cone':
            return np.r_[s, h, self.angle]
        return np.r_[s, h, self.major, self.radius]

    def names(self):
        return {'plane': ('level',), 'sphere': ('x', 'y', 'z', 'radius'), 'cylinder': ('s1', 's2', 'radius'),
                'cone': ('s1', 's2', 'h', 'angle'), 'torus': ('s1', 's2', 'h', 'major', 'minor')}[self.kind]

    def with_params(self, values):
        values = np.asarray(values, dtype=float)
        copy = Surface(self.kind, self.name, self.ids, self.axis, self.point, self.level, self.radius, self.major,
                       self.angle, self.refs)
        if self.kind == 'plane':
            copy.level = float(values[0])
            return copy
        if self.kind == 'sphere':
            copy.point, copy.radius = values[:3].copy(), float(values[3])
            return copy
        u, v = frame_of(self.axis)
        place = values[0] * u + values[1] * v
        if self.kind == 'cylinder':
            copy.point, copy.radius = place, float(values[2])
        elif self.kind == 'cone':
            copy.point, copy.angle = place + values[2] * self.axis, float(values[3])
        else:
            copy.point, copy.major, copy.radius = place + values[2] * self.axis, float(values[3]), float(values[4])
        return copy

    def distance(self, points):
        points = np.atleast_2d(points)
        if self.kind == 'plane':
            return points @ self.axis - self.level
        if self.kind == 'sphere':
            return np.linalg.norm(points - self.point, axis=1) - self.radius
        offset = points - self.point
        along = offset @ self.axis
        away = np.linalg.norm(offset - np.outer(along, self.axis), axis=1)
        if self.kind == 'cylinder':
            return away - self.radius
        if self.kind == 'cone':
            return away * math.cos(self.angle) - along * math.sin(self.angle)
        return np.hypot(along, away - self.major) - self.radius

    def normals(self, points):
        points = np.atleast_2d(points)
        if self.kind == 'plane':
            return np.tile(self.axis, (len(points), 1))
        step = 1e-6
        grad = np.stack([(self.distance(points + step * AXES[k]) - self.distance(points - step * AXES[k])) / (2 * step)
                         for k in range(3)], axis=1)
        return grad / np.maximum(np.linalg.norm(grad, axis=1), 1e-12)[:, None]

    def describe(self):
        if self.kind == 'plane':
            return f'plane n={_short(self.axis)} level={self.level:.7f}'
        if self.kind == 'sphere':
            return f'sphere c={_short(self.point)} r={self.radius:.7f}'
        if self.kind == 'cylinder':
            u, v = frame_of(self.axis)
            return f'cylinder axis={_short(self.axis)} at ({self.point @ u:.7f}, {self.point @ v:.7f}) r={self.radius:.7f}'
        if self.kind == 'cone':
            return f'cone axis={_short(self.axis)} apex={_short(self.point)} half angle={math.degrees(self.angle):.6f} deg'
        return f'torus axis={_short(self.axis)} c={_short(self.point)} R={self.major:.7f} r={self.radius:.7f}'


def _short(vector):
    return '(' + ', '.join(f'{value:.7g}' for value in np.asarray(vector, dtype=float)) + ')'


# ----------------------------------------------------------------------------------------------- fitting

def _residuals(surfaces, values, slices, points):
    parts = []
    for surface, part, place in zip(surfaces, slices, points):
        parts.append(surface.with_params(values[part]).distance(place))
    return np.concatenate(parts) if parts else np.empty(0)


def _jacobian(function, values, base=None, step=1e-7):
    base = function(values) if base is None else base
    jac = np.empty((len(base), len(values)))
    for k in range(len(values)):
        shifted = values.copy()
        shifted[k] += step
        jac[:, k] = (function(shifted) - base) / step
    return jac


def constrained_fit(surfaces, points, constraints, iterations=25, weights=None, robust=True):
    """Fit the surfaces' free parameters (direction held) to their points, with `constraints` exact.

    `constraints` are functions of (list of surfaces as they stand) returning a list of gaps that must be zero.
    Each surface's distances depend on its own parameters only, so the Jacobian is built block by block. With
    `robust`, vertices far off a surface (beyond HUBER spreads of it: vertices of a neighbouring feature that a patch
    took in) count less and less (Huber weights, refreshed each round), so they do not pull the fit.
    Returns (fitted surfaces, largest constraint gap left).
    """
    sizes = [len(surface.params()) for surface in surfaces]
    slices, start = [], 0
    for size in sizes:
        slices.append(slice(start, start + size))
        start += size
    rows, row = [], 0
    for place in points:
        rows.append(slice(row, row + len(place)))
        row += len(place)
    values = np.concatenate([surface.params() for surface in surfaces])
    current = [surface.with_params(values[part]) for surface, part in zip(surfaces, slices)]
    base_scale = [1.0 / (weights[index] if weights is not None else 1.0) for index in range(len(points))]
    scale = np.concatenate([np.full(len(place), base_scale[index]) for index, place in enumerate(points)]) if row else np.empty(0)

    def gaps_of(built):
        out = []
        for positions, gap in constraints:
            out += list(gap(*[built[p] for p in positions]))
        return np.asarray(out, dtype=float)

    spans, at = [], 0                                     # the rows of each constraint
    for positions, gap in constraints:
        size = len(list(gap(*[current[p] for p in positions])))
        spans.append(slice(at, at + size))
        at += size

    step_size = 1e-7
    for round_ in range(iterations):
        if constraints:
            g = gaps_of(current)
            gjac = np.zeros((len(g), len(values)))
            for (positions, gap), span in zip(constraints, spans):
                members = [current[p] for p in positions]
                for slot, index in enumerate(positions):
                    part = slices[index]
                    for k in range(part.start, part.stop):
                        shifted = values[part].copy()
                        shifted[k - part.start] += 1e-8
                        trial = list(members)
                        trial[slot] = surfaces[index].with_params(shifted)
                        gjac[span, k] += (np.asarray(gap(*trial), dtype=float) - g[span]) / 1e-8
            _, singular, vt = np.linalg.svd(gjac, full_matrices=True)
            rank = int((singular > 1e-9 * max(1.0, singular[0] if len(singular) else 1.0)).sum())
            particular = -np.linalg.pinv(gjac, rcond=1e-9) @ g
            null = vt[rank:].T
            if not null.shape[1]:                        # the constraints fix every parameter
                values = values + particular
                current = [surface.with_params(values[part]) for surface, part in zip(surfaces, slices)]
                if np.abs(particular).max() < 1e-12:
                    break
                continue
        f = np.concatenate([surface.distance(place) for surface, place in zip(current, points)]) if row else np.empty(0)
        if robust and row and round_ < iterations - 1:
            parts = []
            for index, block in enumerate(rows):
                d = np.abs(f[block])
                spread = max(1.4826 * float(np.median(d)) if len(d) else 0.0, NOISE_FLOOR_MM)
                if round_ < HUBER_ROUNDS:                # Huber first, from wherever the fit starts ...
                    weight = np.minimum(1.0, HUBER * spread / np.maximum(d, 1e-300))
                else:                                    # ... then Tukey's biweight: vertices far off drop out
                    weight = np.clip(1.0 - (d / (TUKEY * spread)) ** 2, 0.0, None) ** 2
                    if float(weight.sum()) < 0.5 * len(d):   # never on fewer than half of the vertices
                        weight = np.minimum(1.0, HUBER * spread / np.maximum(d, 1e-300))
                parts.append(base_scale[index] * weight ** 0.5)
            scale = np.concatenate(parts)
        jac = np.zeros((row, len(values)))
        for index, (surface, part, place, block) in enumerate(zip(surfaces, slices, points, rows)):
            if not len(place):
                continue
            base = f[block]
            for k in range(part.start, part.stop):
                shifted = values[part].copy()
                shifted[k - part.start] += step_size
                jac[block, k] = (surface.with_params(shifted).distance(place) - base) / step_size
        f, jac = f * scale, jac * scale[:, None]
        if constraints:
            if null.shape[1] and row:
                z = np.linalg.lstsq(jac @ null, -(f + jac @ particular), rcond=None)[0]
                step = particular + null @ z
            else:
                step = particular
        else:
            step = np.linalg.lstsq(jac, -f, rcond=None)[0] if row else np.zeros(len(values))
        values = values + step
        current = [surface.with_params(values[part]) for surface, part in zip(surfaces, slices)]
        if np.abs(step).max() < 1e-12 and round_ >= HUBER_ROUNDS + 2:
            break
    left = float(np.abs(gaps_of(current)).max()) if constraints else 0.0
    return current, left


def fit_with_axis(surface, points):
    """Least-squares refit of one surface with its direction held (Huber weights, as constrained_fit uses)."""
    if surface.kind == 'plane':
        heights = points @ surface.axis
        level = float(np.median(heights)) if len(heights) else surface.level
        for round_ in range(10):
            d = np.abs(heights - level)
            spread = max(1.4826 * float(np.median(d)) if len(d) else 0.0, NOISE_FLOOR_MM)
            weight = np.minimum(1.0, HUBER * spread / np.maximum(d, 1e-300))
            if round_ >= HUBER_ROUNDS:
                tukey = np.clip(1.0 - (d / (TUKEY * spread)) ** 2, 0.0, None) ** 2
                if float(tukey.sum()) >= 0.5 * len(d):
                    weight = tukey
            level = float((weight * heights).sum() / weight.sum()) if len(heights) else level
        return surface.with_params([level])
    fitted, _ = constrained_fit([surface], [points], [])
    return fitted[0]


def _stats(surface, points):
    """(largest distance, robust spread: 1.4826 x the median distance) of the points from the surface."""
    d = np.abs(surface.distance(points))
    if not len(d):
        return 0.0, 0.0
    return float(d.max()), float(1.4826 * np.median(d))


def _refit_free(surface, points):
    """Least-squares fit of every parameter, direction included (for the starting values of a direction snap)."""
    if surface.kind in ('plane', 'sphere'):
        return surface
    u, v = frame_of(surface.axis)

    def build(vector):
        axis = surface.axis + vector[0] * u + vector[1] * v
        copy = Surface(surface.kind, surface.name, surface.ids, axis, surface.point, surface.level, surface.radius,
                       surface.major, surface.angle, surface.refs)
        return copy.with_params(vector[2:])

    start = np.r_[0.0, 0.0, surface.params()]
    from scipy.optimize import least_squares
    solution = least_squares(lambda vector: build(vector).distance(points), start, method='lm', xtol=1e-15, ftol=1e-15)
    return build(solution.x)


# ----------------------------------------------------------------------------------------------- round values

def round_candidates(value, grids=GRIDS_MM + GRIDS_IN, share=ROUND_SHARE, cap=RELATION_MM, noise=1e-4):
    """Round values near `value`, in the order they are tried: (value, grid, distance).

    Values within `noise` of the fitted value come first, coarsest grid first (millimetres before inches where both
    give the same grid); then the rest, nearest first."""
    seen, out = set(), []
    for grid in grids:
        target = round(value / grid) * grid
        gap = abs(target - value)
        if gap <= min(share * grid, cap):
            key = round(target, 9)
            if key not in seen:
                seen.add(key)
                out.append((float(target), grid, gap))
    metric = set(GRIDS_MM)
    out.sort(key=lambda item: (item[2] > noise, -item[1] if item[2] <= noise else item[2], item[1] not in metric))
    return out


def unit_label(grid):
    for step in GRIDS_IN:
        if abs(grid - step) < 1e-12:
            return f'{grid / 25.4:g} in'
    return f'{grid:g} mm'


# ----------------------------------------------------------------------------------------------- directions

def snap_directions(surfaces, points_of, report):
    """Make every direction exact: a world axis, a round angle in a world plane, or the shared direction of a family.

    Flat faces that share one normal in the engine (a family _regularise made exactly parallel) turn together, so they
    stay exactly parallel: all of them must take the new direction, or none does."""
    units = defaultdict(list)
    for surface in surfaces:
        if surface.kind == 'sphere':
            continue
        if surface.kind == 'plane':
            # flat faces are not turned here: the engine's _regularise makes families exactly parallel or square to one
            # another, and (with the pass) world-axis families exact; turning one face would break those relations
            k = int(np.argmax(np.abs(surface.axis)))
            if abs(surface.axis[k]) == 1.0:
                surface.direction_snap = 'world axis ' + 'xyz'[k]
            continue
        if False:
            axis = surface.axis
            lead = next((value for value in axis if abs(value) > 1e-12), 1.0)
            units[('plane',) + tuple((axis * (1.0 if lead > 0 else -1.0)).tolist())].append(surface)
        else:
            units[('curved', surface.name)].append(surface)
    order = sorted(units.values(), key=lambda members: -sum(len(s.ids) for s in members))
    exact = np.empty((0, 3))                             # directions decided so far

    def try_direction(members, target, label):
        target = np.asarray(target, dtype=float)
        target = target / np.linalg.norm(target)
        trials, entries = [], []
        for surface in members:
            aimed = target * (1.0 if target @ surface.axis >= 0 else -1.0)
            if np.array_equal(aimed, surface.axis):
                trials.append(None)
                continue
            points = points_of[surface.name]
            before_max, before_rms = _stats(surface, points)
            trial = Surface(surface.kind, surface.name, surface.ids, aimed, surface.point, surface.level, surface.radius,
                            surface.major, surface.angle, surface.refs)
            trial = fit_with_axis(trial, points)
            after_max, after_rms = _stats(trial, points)    # (robust spreads)
            # Held to the vertices' limit only, as the engine itself would stand the surface on a flat end's exact normal
            # (it does so within SQUARE_DEG): how much the spread grows is reported, not judged.
            ok = after_max <= max(LIMIT_MM, 1.1 * before_max)
            moved = float(np.abs(trial.distance(points) - surface.distance(points)).max()) if len(points) else 0.0
            turn = math.degrees(math.acos(min(1.0, abs(float(aimed @ surface.axis))))) * 3600
            entry = {'relation': 'direction', 'what': label, 'surfaces': [surface.name], 'kept': ok,
                     'turn_arcsec': turn, 'moved_mm': moved, 'max_before_mm': before_max, 'max_after_mm': after_max}
            if not ok:
                entry['why'] = (f'largest distance {before_max * 1000:.4f} -> {after_max * 1000:.4f} um, spread '
                                f'{before_rms * 1000:.4f} -> {after_rms * 1000:.4f} um')
            entries.append(entry)
            trials.append(trial if ok else False)
        good = all(trial is not False for trial in trials)
        if not good and len(members) > 1:
            for entry in entries:
                if entry['kept']:
                    entry.update(kept=False, why='another flat face of its family could not turn with it')
        report.extend(entries)
        if not good:
            return False
        for surface, trial in zip(members, trials):
            surface.direction_snap = label
            if trial is None:
                continue                              # exact already
            surface.axis, surface.point, surface.level = trial.axis, trial.point, trial.level
            surface.radius, surface.major, surface.angle = trial.radius, trial.major, trial.angle
            surface.turned = True
        return True

    for members in order:
        axis = members[0].axis
        flat = members[0].kind == 'plane'
        small = flat and sum(s.area for s in members) < MIN_PLANE_AREA
        done = False
        # a world axis
        k = int(np.argmax(np.abs(axis)))
        if math.acos(min(1.0, abs(axis[k]))) <= DIRECTION_RAD:
            done = try_direction(members, AXES[k] * np.sign(axis[k]), 'world axis ' + 'xyz'[k])
        if done or small:
            if not done:
                exact = np.vstack([exact, axis])
            continue
        # a direction already decided (a parallel family)
        if len(exact):
            near = np.flatnonzero(np.abs(exact @ axis) >= math.cos(DIRECTION_RAD))
            for index in near:
                if np.array_equal(np.abs(exact[index]), np.abs(axis)):
                    done = True                       # the same direction exactly: nothing to do
                    break
                if try_direction(members, exact[index], 'parallel to another surface'):
                    done = True
                    break
        if done:
            continue
        # a round angle in a world plane
        k = int(np.argmin(np.abs(axis)))
        if abs(axis[k]) <= math.sin(DIRECTION_RAD):
            u, v = AXES[(k + 1) % 3], AXES[(k + 2) % 3]
            angle = math.degrees(math.atan2(axis @ v, axis @ u))
            for target_deg, grid, _ in round_candidates(angle, GRIDS_DEG, share=1.0, cap=math.degrees(DIRECTION_RAD)):
                target = math.cos(math.radians(target_deg)) * u + math.sin(math.radians(target_deg)) * v
                if try_direction(members, target, f'{target_deg:g} deg in the {"xyz"[(k + 1) % 3]}{"xyz"[(k + 2) % 3]} plane'):
                    done = True
                    break
        exact = np.vstack([exact, members[0].axis])


# ----------------------------------------------------------------------------------------------- relations

class Relation:
    def __init__(self, kind, members, gap, detail, priority, value=None):
        self.kind, self.members, self.gap, self.detail, self.priority, self.value = kind, list(members), gap, detail, priority, value

    def function(self, index_of):
        """This relation bound to the component: (positions of its surfaces, function of those surfaces -> gaps)."""
        return [index_of[name] for name in self.members], self.gap


def _parallel(one, two, tolerance=1e-12):
    return one.axis is not None and two.axis is not None and abs(abs(float(one.axis @ two.axis)) - 1.0) <= tolerance


def _axis_gap(one, two):
    """Distance between two parallel axis lines."""
    offset = two.point - one.point
    return float(np.linalg.norm(offset - (offset @ one.axis) * one.axis))


def _line_distance(one, two):
    """Distance between two non-parallel axis lines, and the parameter of the closest points."""
    cross = np.cross(one.axis, two.axis)
    norm = float(np.linalg.norm(cross))
    return abs(float((two.point - one.point) @ cross)) / norm


def _sign(value):
    return 1.0 if value >= 0 else -1.0


def _clusters(items, linked):
    """Groups of items joined by `linked` (single linkage), each in its given order."""
    parent = list(range(len(items)))

    def root(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if linked(items[i], items[j]):
                parent[root(j)] = root(i)
    groups = defaultdict(list)
    for index, item in enumerate(items):
        groups[root(index)].append(item)
    return [group for group in groups.values() if len(group) > 1]


def _is_same(one, two):
    if one.kind != two.kind:
        return False
    if one.kind == 'sphere':
        return np.linalg.norm(one.point - two.point) <= RELATION_MM and abs(one.radius - two.radius) <= RELATION_MM
    if not _parallel(one, two) or _axis_gap(one, two) > RELATION_MM:
        return False
    along = abs(float((two.point - one.point) @ one.axis))
    if one.kind == 'cylinder':
        return abs(one.radius - two.radius) <= RELATION_MM
    if one.kind == 'cone':
        return along <= RELATION_MM and abs(one.angle - two.angle) <= 1e-4
    return along <= RELATION_MM and abs(one.major - two.major) <= RELATION_MM and abs(one.radius - two.radius) <= RELATION_MM


def tangent_bound(surfaces, meeting):
    """The surfaces to hold at their fitted values: each curved surface that meets a flat face tangentially (normals
    agreeing within TOUCH_RAD at two or more of their shared vertices), every curved surface coaxial with one (axes
    within DIRECTION_RAD and RELATION_MM; a ball centred on its axis), and those flat faces. Returns {name: why}."""
    by_name = {surface.name: surface for surface in surfaces}
    held = {}
    for (a, b), points in meeting.items():
        one, two = by_name[a], by_name[b]
        if (one.kind == 'plane') == (two.kind == 'plane') or len(points) < 2:
            continue
        plane, curved = (one, two) if one.kind == 'plane' else (two, one)
        if curved.kind not in ('cylinder', 'cone', 'torus'):
            continue
        agree = np.abs(curved.normals(points) @ plane.axis) >= math.cos(TOUCH_RAD)
        if int(agree.sum()) >= 2:
            held.setdefault(curved.name, f'meets flat face {plane.name} tangentially')
            held.setdefault(plane.name, f'meets {curved.name} tangentially')
    axial = [s for s in surfaces if s.kind in ('cylinder', 'cone', 'torus')]
    for name in [n for n in list(held) if by_name[n].kind != 'plane']:
        lead = by_name[name]
        for other in axial:
            if other.name in held:
                continue
            if math.acos(min(1.0, abs(float(other.axis @ lead.axis)))) > DIRECTION_RAD:
                continue
            offset = other.point - lead.point
            if float(np.linalg.norm(offset - (offset @ lead.axis) * lead.axis)) <= RELATION_MM:
                held[other.name] = f'coaxial with {name}, which meets a flat face tangentially'
        for ball in (s for s in surfaces if s.kind == 'sphere' and s.name not in held):
            offset = ball.point - lead.point
            if float(np.linalg.norm(offset - (offset @ lead.axis) * lead.axis)) <= RELATION_MM:
                held[ball.name] = f'centred on the axis of {name}, which meets a flat face tangentially'
    return held


def _settled(surface):
    """Whether a surface takes part in relations with others: a curved surface only once its direction was made exact
    (a sphere has none), as one on an odd direction is often a piece of another kind (a torus piece fitted as a tilted
    cylinder); a flat face always, its normal being the engine's own exact one (a draft face at an odd angle that a
    fillet runs into must stay tangent to it)."""
    if getattr(surface, 'held', None):
        return False                                     # a tangent junction depends on its fitted values
    return surface.kind in ('sphere', 'plane') or surface.direction_snap is not None


def find_relations(surfaces, points_of, neighbours):
    """Candidate relations among the surfaces (directions already exact)."""
    by_name = {surface.name: surface for surface in surfaces}
    out = []
    curved = sorted([s for s in surfaces if s.kind != 'plane' and _settled(s)], key=lambda s: -len(s.ids))
    # one surface fitted twice or more: same kind, same direction, same place and size (each joined to the largest)
    twins = set()
    for group in _clusters(curved, _is_same):
        for other in group[1:]:
            out.append(Relation('same surface', [group[0].name, other.name], _same_gap(group[0].kind),
                                f'one design surface fitted {len(group)} times: {group[0].describe()}', 0))
            twins.add(frozenset((group[0].name, other.name)))
    # coaxial: cylinders, cones and tori with parallel axes on one line (each joined to the largest)
    axial = [s for s in curved if s.kind != 'sphere']
    for group in _clusters(axial, lambda one, two: _parallel(one, two) and _axis_gap(one, two) <= RELATION_MM):
        for other in group[1:]:
            if frozenset((group[0].name, other.name)) not in twins:
                out.append(Relation('coaxial', [group[0].name, other.name], _coaxial_gap,
                                    f'{group[0].kind} and {other.kind} on one axis', 1))
    # a ball centred on the axis of a neighbour (the ball end of a channel)
    for ball in (s for s in curved if s.kind == 'sphere'):
        for other in axial:
            if tuple(sorted((ball.name, other.name))) not in neighbours:
                continue
            offset = ball.point - other.point
            if float(np.linalg.norm(offset - (offset @ other.axis) * other.axis)) <= RELATION_MM:
                out.append(Relation('coaxial', [other.name, ball.name], _centre_on_axis_gap(True),
                                    'a ball centred on the axis', 1))
    # tangent: neighbours whose surfaces touch along where they meet
    for (a, b) in sorted(neighbours):
        if not (_settled(by_name[a]) and _settled(by_name[b])):
            continue
        relation = tangency(by_name[a], by_name[b], neighbours[(a, b)])
        if relation is not None:
            out.append(relation)
    # equal radii: holes and fillets of one size (a chain in order of size), fillets and the tubes they run into
    for kind in ('cylinder', 'torus', 'sphere'):
        same_kind = sorted((s for s in curved if s.kind == kind), key=lambda s: s.radius)
        for one, two in zip(same_kind, same_kind[1:]):
            if (abs(one.radius - two.radius) <= min(RELATION_MM, 0.02 * min(one.radius, two.radius))
                    and frozenset((one.name, two.name)) not in twins):
                out.append(Relation('equal radii', [one.name, two.name], _equal_radius_gap,
                                    f'{kind}s r {one.radius:.7f} ~ {two.radius:.7f}', 6))
    for (a, b) in sorted(neighbours):
        one, two = by_name[a], by_name[b]
        if not (_settled(one) and _settled(two)):
            continue
        if {one.kind, two.kind} in ({'cylinder', 'torus'}, {'cylinder', 'sphere'}, {'torus', 'sphere'}):
            if abs(one.radius - two.radius) <= min(RELATION_MM, 0.02 * min(one.radius, two.radius)):
                out.append(Relation('equal radii', [a, b], _equal_radius_gap,
                                    f'{one.kind} r {one.radius:.7f} ~ {two.kind} r {two.radius:.7f}', 6))
    # round design values (not on a surface whose direction could not be made exact: often a piece of another kind)
    for surface in surfaces:
        if not _settled(surface):
            continue
        if surface.kind == 'plane' and (surface.area < MIN_PLANE_AREA or surface.direction_snap is None
                                        or not surface.direction_snap.startswith('world')):
            continue
        names = surface.names()
        values = surface.params()
        for index, (label, value) in enumerate(zip(names, values)):
            if label in ('s1', 's2') and not (surface.direction_snap or '').startswith('world'):
                continue                                  # a position only reads as a design value in world terms
            if label == 'h' and not (surface.direction_snap or '').startswith('world'):
                continue
            if label == 'angle':
                options = [(math.radians(t), g, abs(math.radians(t) - value))
                           for t, g, _ in round_candidates(math.degrees(value), GRIDS_DEG, share=1.0, cap=0.01)]
                unit = 'deg'
            else:
                options = round_candidates(value)
                unit = None
            for rank, (target, grid, gap) in enumerate(options):
                out.append(Relation('round value', [surface.name], _value_gap(index, target),
                                    f'{label} {value:.7f} -> {target:.7g} ({unit_label(grid) if unit is None else f"{grid:g} deg"} grid)',
                                    4 + 0.001 * rank, value=(label, target)))
    return out


def _same_gap(kind):
    def gap(one, two):
        if kind == 'sphere':
            return list(one.point - two.point) + [one.radius - two.radius]
        out = list(_perp(two.point - one.point, one.axis)) + [one.radius - two.radius]
        if kind in ('cone', 'torus'):
            out.append(float((two.point - one.point) @ one.axis))
        if kind == 'cone':
            out.append(one.angle - two.angle)
        if kind == 'torus':
            out.append(one.major - two.major)
        return out
    return gap


def _perp(offset, axis):
    u, v = frame_of(axis)
    return [float(offset @ u), float(offset @ v)]


def _coaxial_gap(one, two):
    return _perp(two.point - one.point, one.axis)


def _centre_on_axis_gap(axial_first):
    def gap(one, two):
        axial, ball = (one, two) if axial_first else (two, one)
        return _perp(ball.point - axial.point, axial.axis)
    return gap


def _equal_radius_gap(one, two):
    return [one.radius - two.radius]


def _value_gap(index, target):
    def gap(surface):
        return [float(surface.params()[index] - target)]
    return gap


def _touching(one, two, meeting):
    """Whether the two surfaces' normals agree at one of the places where they meet (a plane or a fillet that runs on
    smoothly), not just come close (a facet strip beside a fillet leans by half the angle of its strip)."""
    if meeting is None or not len(meeting):
        return False
    first, second = one.normals(meeting), two.normals(meeting)
    return bool(np.abs(np.einsum('ij,ij->i', first, second)).max() >= math.cos(TOUCH_RAD))


def tangency(one, two, meeting):
    """The tangency relation between two neighbouring surfaces, if they touch where they meet: the gap between them
    is within RELATION_MM of a tangency, and their normals agree where they meet (tested second: it is the dear part)."""
    relation = _tangency(one, two)
    if relation is None or not _touching(one, two, meeting):
        return None
    return relation


def _tangency(one, two):
    kinds = {one.kind, two.kind}
    if 'plane' in kinds and len(kinds) == 2:
        plane, other = (one, two) if one.kind == 'plane' else (two, one)
        if other.kind == 'cylinder' and abs(float(plane.axis @ other.axis)) <= 1e-12:
            away = float(plane.axis @ other.point - plane.level)
            if abs(abs(away) - other.radius) <= RELATION_MM:
                side = _sign(away)
                return Relation('tangent', [plane.name, other.name],
                                lambda p, c, side=side: [float(p.axis @ c.point - p.level) - side * c.radius],
                                'plane touches cylinder', 2)
        if other.kind == 'sphere':
            away = float(plane.axis @ other.point - plane.level)
            if abs(abs(away) - other.radius) <= RELATION_MM:
                side = _sign(away)
                return Relation('tangent', [plane.name, other.name],
                                lambda p, s, side=side: [float(p.axis @ s.point - p.level) - side * s.radius],
                                'plane touches sphere', 2)
        if other.kind == 'torus' and abs(abs(float(plane.axis @ other.axis)) - 1.0) <= 1e-12:
            away = float(plane.axis @ other.point - plane.level)
            if abs(abs(away) - other.radius) <= RELATION_MM:
                side = _sign(away)
                return Relation('tangent', [plane.name, other.name],
                                lambda p, t, side=side: [float(p.axis @ t.point - p.level) - side * t.radius],
                                'plane touches torus', 2)
        return None
    if one.kind == 'plane' or two.kind == 'plane':
        return None
    if one.kind == 'cylinder' and two.kind == 'cylinder':
        if _parallel(one, two):
            gap = _axis_gap(one, two)
            if gap <= RELATION_MM:
                return None
            for outside, total in ((1.0, one.radius + two.radius), (-1.0, abs(one.radius - two.radius))):
                if abs(gap - total) <= RELATION_MM:
                    return Relation('tangent', [one.name, two.name], _cylinders_parallel_gap(outside),
                                    'cylinders touch along a line', 2)
            return None
        gap = _line_distance(one, two)
        for outside, total in ((1.0, one.radius + two.radius), (-1.0, abs(one.radius - two.radius))):
            if abs(gap - total) <= RELATION_MM:
                return Relation('tangent', [one.name, two.name], _cylinders_crossing_gap(outside),
                                'cylinders touch at a point', 2)
        return None
    if {one.kind, two.kind} == {'cylinder', 'torus'}:
        cylinder, torus = (one, two) if one.kind == 'cylinder' else (two, one)
        if _parallel(cylinder, torus) and _axis_gap(cylinder, torus) <= RELATION_MM:
            for side in (1.0, -1.0):
                if abs(torus.major + side * torus.radius - cylinder.radius) <= RELATION_MM:
                    return Relation('tangent', [cylinder.name, torus.name],
                                    lambda c, t, side=side: [t.major + side * t.radius - c.radius],
                                    'torus runs into coaxial cylinder', 2)
        return None
    if one.kind == 'torus' and two.kind == 'torus' and _parallel(one, two) and _axis_gap(one, two) <= RELATION_MM:
        apart = math.hypot(float((two.point - one.point) @ one.axis), two.major - one.major)
        for side in (1.0, -1.0):
            if apart > RELATION_MM and abs(apart - (one.radius + side * two.radius)) <= RELATION_MM:
                return Relation('tangent', [one.name, two.name], _tori_gap(side), 'coaxial tori touch', 2)
        return None
    if {one.kind, two.kind} == {'cylinder', 'sphere'}:
        cylinder, ball = (one, two) if one.kind == 'cylinder' else (two, one)
        offset = ball.point - cylinder.point
        away = float(np.linalg.norm(offset - (offset @ cylinder.axis) * cylinder.axis))
        if away > RELATION_MM:
            for side in (1.0, -1.0):
                if abs(away - (cylinder.radius + side * ball.radius)) <= RELATION_MM:
                    return Relation('tangent', [cylinder.name, ball.name], _ball_cylinder_gap(side, cylinder is one),
                                    'ball touches cylinder', 2)
        return None
    if {one.kind, two.kind} == {'cone', 'torus'}:
        cone, torus = (one, two) if one.kind == 'cone' else (two, one)
        if _parallel(cone, torus) and _axis_gap(cone, torus) <= RELATION_MM:
            gap = _cone_torus_distance(cone, torus)
            if abs(gap) <= RELATION_MM:
                return Relation('tangent', [one.name, two.name], _cone_torus_gap(cone is one), 'cone runs into torus', 2)
        return None
    return None


def crossing_contacts(surfaces, trees):
    """Cylinders on crossing axes that touch at one point near both patches, though facets may lie between them (a
    groove whose bottom is tangent to a channel's bottom): (relation, contact point)."""
    cylinders = [s for s in surfaces if s.kind == 'cylinder' and s.name in trees and _settled(s)]
    out = []
    for i, one in enumerate(cylinders):
        for two in cylinders[i + 1:]:
            if _parallel(one, two, 1e-9):
                continue
            cross = np.cross(one.axis, two.axis)
            cross /= np.linalg.norm(cross)
            # the closest points of the two axis lines
            w = one.point - two.point
            a, b, c = 1.0, float(one.axis @ two.axis), 1.0
            d, e = float(one.axis @ w), float(two.axis @ w)
            denominator = a * c - b * b
            s = (b * e - c * d) / denominator
            t = (a * e - b * d) / denominator
            p1, p2 = one.point + s * one.axis, two.point + t * two.axis
            apart = float(np.linalg.norm(p2 - p1))
            if apart < 1e-9:
                continue
            way = (p2 - p1) / apart
            for outside, total in ((1.0, one.radius + two.radius), (-1.0, abs(one.radius - two.radius))):
                if abs(apart - total) > RELATION_MM:
                    continue
                if outside > 0:
                    contact = p1 + one.radius * way
                else:
                    # the smaller one inside the larger: the contact lies on the line through both axis points, beyond
                    # the small one's axis, at the large one's radius from the large one's axis
                    centre_big, centre_small = (p1, p2) if one.radius > two.radius else (p2, p1)
                    direction = (centre_small - centre_big) / apart
                    contact = centre_big + max(one.radius, two.radius) * direction
                near_one = trees[one.name].query(contact, k=1)[0]
                near_two = trees[two.name].query(contact, k=1)[0]
                if near_one <= CONTACT_NEAR_MM and near_two <= CONTACT_NEAR_MM:
                    out.append((Relation('tangent', [one.name, two.name], _cylinders_crossing_gap(outside),
                                         f'cylinders touch at a point near {_short(np.round(contact, 4))} '
                                         f'({near_one:.2f} / {near_two:.2f} mm from their vertices)', 2), contact))
    return out


def _cylinders_parallel_gap(outside):
    def gap(one, two):
        total = one.radius + two.radius if outside > 0 else abs(one.radius - two.radius)
        return [_axis_gap(one, two) - total]
    return gap


def _cylinders_crossing_gap(outside):
    def gap(one, two):
        total = one.radius + two.radius if outside > 0 else abs(one.radius - two.radius)
        return [_line_distance(one, two) - total]
    return gap


def _tori_gap(side):
    def gap(one, two):
        apart = math.hypot(float((two.point - one.point) @ one.axis), two.major - one.major)
        return [apart - (one.radius + side * two.radius)]
    return gap


def _ball_cylinder_gap(side, cylinder_first):
    def gap(one, two):
        cylinder, ball = (one, two) if cylinder_first else (two, one)
        offset = ball.point - cylinder.point
        away = float(np.linalg.norm(offset - (offset @ cylinder.axis) * cylinder.axis))
        return [away - (cylinder.radius + side * ball.radius)]
    return gap


def _cone_torus_distance(cone, torus):
    """Signed distance in the profile plane from the torus's tube circle to the cone's line, less the tube radius."""
    axis = cone.axis
    h_t = float((torus.point - cone.point) @ axis)      # height of the tube centre above the apex
    rho_t = torus.major
    # the cone's profile line through the apex (0, 0) with direction (sin a, cos a) in (rho, h)
    direction = np.array([math.sin(cone.angle), math.cos(cone.angle)])
    normal = np.array([direction[1], -direction[0]])
    return abs(float(normal @ np.array([rho_t, h_t]))) - torus.radius


def _cone_torus_gap(cone_first):
    def gap(one, two):
        cone, torus = (one, two) if cone_first else (two, one)
        return [_cone_torus_distance(cone, torus)]
    return gap


# ----------------------------------------------------------------------------------------------- the pass

def neighbours_of(surfaces, vertices, near=NEAR_MM):
    """Pairs of surfaces that meet: their shared vertices, or for two curved surfaces the midpoints of their vertices
    that lie within `near` of each other. Returns ({(name, name): meeting points}, KD-trees of the curved surfaces)."""
    from scipy.spatial import cKDTree

    owner = defaultdict(set)
    for surface in surfaces:
        for vertex in surface.ids.tolist():
            owner[vertex].add(surface.name)
    curved_names = {s.name for s in surfaces if s.kind != 'plane'}
    shared = defaultdict(list)
    for vertex, names in owner.items():
        if len(names) < 2 or not (names & curved_names):
            continue
        names = sorted(names)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                if a in curved_names or b in curved_names:
                    shared[(a, b)].append(vertex)
    pairs = {key: vertices[np.asarray(ids)] for key, ids in shared.items()}
    curved = [s for s in surfaces if s.kind != 'plane' and len(s.ids)]
    trees = {s.name: cKDTree(vertices[s.ids]) for s in curved}
    for i, one in enumerate(curved):
        for two in curved[i + 1:]:
            key = tuple(sorted((one.name, two.name)))
            if key in pairs:
                continue
            gaps, nearest = trees[one.name].query(vertices[two.ids], k=1, distance_upper_bound=near)
            close = np.isfinite(gaps)
            if close.any():
                pairs[key] = (vertices[two.ids][close] + vertices[one.ids][nearest[close]]) / 2
    return pairs, trees


def snap(surfaces, vertices, log=None, hold=None):
    """The pass on the pass's own surfaces. Returns (snapped surfaces by name, report). `hold`: {name: why} of
    surfaces the caller wants kept as fitted (with their coaxial families)."""
    started = time.perf_counter()
    report = []
    points_of = {surface.name: vertices[surface.ids] for surface in surfaces}
    before = {surface.name: _stats(surface, points_of[surface.name]) for surface in surfaces}
    original = {surface.name: surface.with_params(surface.params()) for surface in surfaces}
    for surface in surfaces:
        surface.was, surface.turned, surface.relations = surface.describe(), False, []
    meeting, trees = neighbours_of(surfaces, vertices)
    held = tangent_bound(surfaces, meeting) if TANGENT_FIT else {}
    tangent_held = set(held)
    for name, why in (hold or {}).items():
        held.setdefault(name, why)
    boxes = [[float(v) for v in box.split(',')] for box in _os.environ.get('FLATFACE_DESIGN_HOLD_BOX', '').split(';') if box]
    for box in boxes:                                    # (diagnostics) everything with a vertex in a box keeps its fit
        low, high = np.array(box[0::2]), np.array(box[1::2])
        for surface in surfaces:
            inside = np.all((vertices[surface.ids] >= low) & (vertices[surface.ids] <= high), axis=1)
            if surface.name not in held and inside.any():
                held[surface.name] = 'in a box held at its fitted values'
    if boxes or hold:
        for name in [n for n, s in ((s.name, s) for s in surfaces) if n in held and s.kind != 'plane']:
            lead = next(s for s in surfaces if s.name == name)
            for other in surfaces:
                if other.name in held or other.kind not in ('cylinder', 'cone', 'torus'):
                    continue
                if math.acos(min(1.0, abs(float(other.axis @ lead.axis)))) > DIRECTION_RAD:
                    continue
                offset = other.point - lead.point
                if float(np.linalg.norm(offset - (offset @ lead.axis) * lead.axis)) <= RELATION_MM:
                    held[other.name] = f'coaxial with {name}, held with it'
    for surface in surfaces:
        surface.held = held.get(surface.name)
    snap_directions([s for s in surfaces if not s.held], points_of, report)
    for surface in surfaces:                             # refit with the direction held
        if surface.held:
            continue                                     # kept as recognised: a tangent junction depends on it
        if surface.kind == 'plane' and not surface.turned:
            continue                                     # its plane is the engine's already, exact in direction
        fitted = fit_with_axis(surface, points_of[surface.name])
        surface.point, surface.level, surface.radius = fitted.point, fitted.level, fitted.radius
        surface.major, surface.angle = fitted.major, fitted.angle
    fitted = {surface.name: _stats(surface, points_of[surface.name]) for surface in surfaces}
    spread = {name: max(value[1], NOISE_FLOOR_MM) for name, value in fitted.items()}
    relations = find_relations(surfaces, points_of, meeting)
    known = {tuple(sorted(r.members)) for r in relations if r.kind == 'tangent'}
    for relation, _ in crossing_contacts(surfaces, trees):
        if tuple(sorted(relation.members)) not in known:
            relations.append(relation)
    timing = {'relations_found_s': round(time.perf_counter() - started, 3)}
    by_name = {surface.name: surface for surface in surfaces}
    # surfaces joined by kept relations are fitted together; nothing else moves when a relation is tried
    parent = {surface.name: surface.name for surface in surfaces}
    members_of = {surface.name: [surface.name] for surface in surfaces}
    kept_of = defaultdict(list)

    def root(name):
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    decided_values = {}                                  # (surface, parameter) -> value already fixed by a round value
    solves = [0]

    def commit(group, names, current, trial):
        for old, new in zip(current, trial):
            old.point, old.level, old.radius, old.major, old.angle = new.point, new.level, new.radius, new.major, new.angle
        roots = sorted({root(name) for name in names})
        new_root = roots[0]
        for key in roots[1:]:
            parent[key] = new_root
            members_of[new_root] += members_of.pop(key)
            kept_of[new_root] += kept_of.pop(key, [])
        kept_of[new_root] += group
        for relation in group:
            for name in relation.members:
                by_name[name].relations.append(relation.kind)
            if relation.kind == 'round value':
                decided_values[(relation.members[0], relation.value[0])] = relation.value[1]

    def judge(group, names, current, trial, points):
        """None if every surface passes, else why not; and each relation's movement."""
        why = None
        moved_of = {}
        for old, surface, place in zip(current, trial, points):
            if not len(place):
                continue
            after_max, after_spread = _stats(surface, place)
            _, now_spread = _stats(old, place)
            limit = max(LIMIT_MM, 1.1 * max(fitted[surface.name][0], before[surface.name][0]))
            moved_of[surface.name] = float(np.abs(surface.distance(place) - old.distance(place)).max())
            rounded = any(r.kind == 'round value' and surface.name in r.members for r in group)
            if after_max > limit:
                why = f'{surface.name}: a vertex would lie {after_max * 1000:.3f} um from it (limit {limit * 1000:.3f})'
            elif rounded and after_spread > FIT_GROWTH * now_spread + FIT_FLOOR_MM:
                why = (f'{surface.name}: the spread of its distances would grow from {now_spread * 1000:.4f} to '
                       f'{after_spread * 1000:.4f} um')
            if why:
                break
        return why, moved_of

    def settle(group):
        """Try a set of relations that touch one another's surfaces together; split it in halves where that fails."""
        roots = sorted({root(name) for relation in group for name in relation.members})
        names = sorted({name for key in roots for name in members_of[key]})
        current = [by_name[name] for name in names]
        index_of = {name: position for position, name in enumerate(names)}
        points = [points_of[name] for name in names]
        constraints = [r.function(index_of) for key in roots for r in kept_of[key]] + [r.function(index_of) for r in group]
        solves[0] += 1
        try:
            trial, left = constrained_fit(current, points, constraints, weights=[spread[name] for name in names])
        except (np.linalg.LinAlgError, ValueError, ZeroDivisionError):
            trial, left = None, float('inf')
        why = None
        if trial is None or not np.isfinite(left) or left > 1e-9:
            why = ('cannot be met together with the relations kept before it' if trial is not None else 'the fit failed')
            moved_of = {}
        else:
            why, moved_of = judge(group, names, current, trial, points)
        if why is None:
            commit(group, names, current, trial)
            for relation in group:
                report.append({'relation': relation.kind, 'what': relation.detail, 'surfaces': list(relation.members),
                               'kept': True, 'moved_mm': max(moved_of.get(name, 0.0) for name in relation.members),
                               'batch': len(group)})
            return
        if len(group) == 1:
            relation = group[0]
            report.append({'relation': relation.kind, 'what': relation.detail, 'surfaces': list(relation.members),
                           'kept': False, 'why': why,
                           'moved_mm': max((moved_of.get(name, 0.0) for name in relation.members), default=0.0)})
            return
        half = len(group) // 2
        for part in (group[:half], group[half:]):
            for joined in joined_groups(part):
                settle(joined)

    def joined_groups(batch):
        """The relations of a batch, in groups that share surfaces or kept groups of surfaces."""
        local = {}

        def find(key):
            while local.setdefault(key, key) != key:
                local[key] = local[local[key]]
                key = local[key]
            return key

        for relation in batch:
            keys = [root(name) for name in relation.members]
            for key in keys[1:]:
                local[find(key)] = find(keys[0])
            find(keys[0])
        out = defaultdict(list)
        for relation in batch:
            out[find(root(relation.members[0]))].append(relation)
        return list(out.values())

    classes = defaultdict(list)
    for relation in relations:
        classes[round(relation.priority, 6)].append(relation)
    for key in sorted(classes):
        batch = []
        for relation in classes[key]:
            if relation.kind == 'round value' and (relation.members[0], relation.value[0]) in decided_values:
                continue                                # a coarser round value was kept for this one already
            names = relation.members
            positions = list(range(len(names)))
            holds = relation.gap(*[by_name[name] for name in names])
            same_group = len({root(name) for name in names}) == 1
            if max(abs(float(x)) for x in holds) < 1e-12 and (same_group or relation.kind in ('round value', 'equal radii')):
                report.append({'relation': relation.kind, 'what': relation.detail, 'surfaces': list(names), 'kept': True,
                               'moved_mm': 0.0, 'why': 'holds already'})
                for name in names:
                    by_name[name].relations.append(relation.kind)
                if relation.kind == 'round value':
                    decided_values[(names[0], relation.value[0])] = relation.value[1]
                continue
            batch.append(relation)
        for joined in joined_groups(batch):
            settle(joined)
    timing['solves'] = solves[0]
    summary = summarise(report, surfaces, points_of, before)
    for surface in surfaces:
        surface.moved_mm = (float(np.abs(surface.distance(points_of[surface.name])
                                         - original[surface.name].distance(points_of[surface.name])).max())
                            if len(points_of[surface.name]) else 0.0)
    summary['seconds'] = round(time.perf_counter() - started, 3)
    summary.update(timing)
    summary['largest_group'] = max((len(v) for v in members_of.values()), default=0)
    summary['held_for_tangent_junctions'] = {
        'curved': sum(1 for s in surfaces if s.name in tangent_held and s.kind != 'plane'),
        'flat': sum(1 for s in surfaces if s.name in tangent_held and s.kind == 'plane')}
    summary['held_beside_solved_corners'] = {
        'curved': sum(1 for s in surfaces if s.held and s.name not in tangent_held and s.kind != 'plane'),
        'flat': sum(1 for s in surfaces if s.held and s.name not in tangent_held and s.kind == 'plane')}
    return {surface.name: surface for surface in surfaces}, {'summary': summary, 'relations': report, 'held': held}


def summarise(report, surfaces, points_of, before):
    kept, tried, moved = Counter(), Counter(), defaultdict(float)
    for entry in report:
        kind = entry['relation']
        tried[kind] += 1
        if entry.get('kept'):
            kept[kind] += 1
            moved[kind] = max(moved[kind], entry.get('moved_mm', 0.0))
    worst_after = {}
    for surface in surfaces:                             # only surfaces the pass changed can have moved
        if getattr(surface, 'turned', False) or getattr(surface, 'relations', None):
            worst_after[surface.name] = _stats(surface, points_of[surface.name])[0]
        else:
            worst_after[surface.name] = before[surface.name][0]
    return {'kept': dict(kept), 'tried': dict(tried), 'largest_move_mm': {k: round(v, 9) for k, v in moved.items()},
            'largest_vertex_distance_mm': max(worst_after.values(), default=0.0),
            'largest_vertex_distance_before_mm': max((value[0] for value in before.values()), default=0.0)}


# ----------------------------------------------------------------------------------------------- the engine's side

def from_engine(mesh, groups, planes, candidates, min_vertices=4):
    """The pass's surfaces for the engine's flat groups (one per exact plane) and curved surface objects."""
    vertices = np.asarray(mesh.vertices, dtype=float)
    faces = np.asarray(mesh.faces)
    areas = np.asarray(mesh.area_faces)
    normals, origins = planes
    surfaces, by_plane = [], {}
    for index, group in enumerate(groups):
        normal = np.asarray(normals[index], dtype=float)
        level = float(normal @ origins[index])
        key = (tuple(normal.tolist()), round(level, 10))
        ids = np.asarray(group.vertex_ids, dtype=int)
        area = float(areas[np.asarray(group.face_ids, dtype=int)].sum())
        if key in by_plane:
            surface = by_plane[key]
            surface.ids = np.union1d(surface.ids, ids)
            surface.refs.append(('group', index))
            surface.area += area
            continue
        surface = Surface('plane', f'P{index}', ids, normal, level=level, refs=[('group', index)])
        surface.area = area
        by_plane[key] = surface
        surfaces.append(surface)
    objects = {}
    for number, (kind, obj, ids) in enumerate(candidates):
        if kind not in ('cylinder', 'cone', 'torus', 'sphere'):
            continue
        if id(obj) in objects:
            entry = objects[id(obj)]
            entry[2].append(np.asarray(ids, dtype=int))
            continue
        objects[id(obj)] = (kind, obj, [np.asarray(ids, dtype=int)], number)
    for kind, obj, pieces, number in objects.values():
        triangles = np.concatenate(pieces)
        ids = np.unique(faces[triangles])
        if len(ids) < min_vertices:
            continue
        name = f'{kind[:3]}{number}'
        if kind == 'cylinder':
            surface = Surface(kind, name, ids, obj.axis, obj.point, radius=obj.radius, refs=[obj])
        elif kind == 'cone':
            surface = Surface(kind, name, ids, obj.axis, obj.point, angle=obj.numbers[0], refs=[obj])
        elif kind == 'torus':
            surface = Surface(kind, name, ids, obj.axis, obj.point, major=obj.numbers[0], radius=obj.numbers[1], refs=[obj])
        else:
            surface = Surface(kind, name, ids, None, obj.point, radius=obj.numbers[0], refs=[obj])
        surface.area = float(areas[triangles].sum())
        surfaces.append(surface)
    return surfaces


# id() of a surface object the pass wrote in the part being built -> (the object, its values as recognised). Each entry
# holds its object, so no other object can take that id while the entry is here; begin_part empties it for each part.
ORIGINALS = {}


def _values_of(obj):
    return (np.asarray(obj.axis, dtype=float).copy(), np.asarray(obj.point, dtype=float).copy(),
            getattr(obj, 'radius', None), list(getattr(obj, 'numbers', []) or []), getattr(obj, 'design', None))


def _set_values(obj, values):
    axis, point, radius, numbers, design = values
    obj.axis, obj.point = axis.copy(), point.copy()
    if radius is not None and hasattr(obj, 'radius'):
        obj.radius = radius
    if numbers:
        obj.numbers = list(numbers)
    if design is None:
        if hasattr(obj, 'design'):
            del obj.design
    else:
        obj.design = design


def unsnap_objects():
    """Give every surface object the pass wrote its values as recognised again; returns what to give back after."""
    saved = []
    for obj, original in ORIGINALS.values():
        saved.append((obj, _values_of(obj)))
        _set_values(obj, original)
    return saved


def resnap_objects(saved):
    for obj, values in saved:
        _set_values(obj, values)


def begin_part():
    """A new part (build_on_mesh): every surface object the pass wrote for the part before gets its values as
    recognised back, as the first tier of the next part gave them before, and is then forgotten. So the record of one
    part reaches no other (a warm helper or worker builds many in one process): no earlier part's object is given values
    back with this part's, or kept alive by it; and a recognition built again starts as recognised, as in a fresh
    process. The frames kept for the directions met so far go too (one for each trial direction of a free fit)."""
    unsnap_objects()
    ORIGINALS.clear()
    _FRAMES.clear()


class KeptCorners(dict):
    """state.solved in keep mode's second plan: the corners the plan without the pass solved that still hold. A
    stack whose curve through one has moved by no more than `near` (mm) since, by the fits beside it, puts the corner
    on its curve nearest to where that plan had it (rebuild_patches settle)."""
    near = 0.0


CORNER_NEAR_MM = float(_os.environ.get('FLATFACE_DESIGN_CORNER_NEAR', '1e-5'))


def _kept(corners):
    kept = KeptCorners(corners)
    kept.near = CORNER_NEAR_MM
    return kept


def keep_solved(mesh, groups, before, after, candidates, state):
    """Keep mode: which of the reference plan's corners where two stacks' curves meet (state.solved) still hold.

    A stack is fitted as one, about an axis its largest flat end (or its walls) gives: when the pass changed one of its
    surfaces, or a flat face it touches, every corner of it moves and is found again. Every other corner keeps the
    place the reference plan found for it, so that the plan made again draws there what the reference drew. Returns
    (the corners kept, a note)."""
    mode = _os.environ.get('FLATFACE_DESIGN_SOLVED', 'unchanged')
    solved = dict(state.solved)
    if mode == 'keep' or not solved:
        return _kept(solved), {'mode': mode, 'kept': len(solved), 'found_again': 0, 'near_mm': CORNER_NEAR_MM}
    if mode == 'clear':
        return {}, {'mode': mode, 'kept': 0, 'found_again': len(solved)}
    faces = np.asarray(mesh.faces)
    touched = set()
    (normals_before, origins_before), (normals_after, origins_after) = before, after
    planes_changed = 0
    for index, group in enumerate(groups):
        was, now = np.asarray(normals_before[index], dtype=float), np.asarray(normals_after[index], dtype=float)
        if (np.abs(was - now).max() > 1e-15
                or abs(float(was @ origins_before[index]) - float(now @ origins_after[index])) > 1e-12):
            planes_changed += 1
            touched.update(np.unique(faces[np.asarray(group.face_ids, dtype=int)]).tolist())
    by_id = {id(obj): obj for obj, _ in ORIGINALS.values()}
    changed = set()
    for number, (kind, obj, _) in enumerate(candidates):
        if kind == 'pipe':
            moved = any(getattr(by_id.get(key), 'design', None) is not None for key in getattr(obj, 'support_ids', ()))
        else:
            moved = getattr(obj, 'design', None) is not None
        if moved:
            changed.add(number)
    corners = {}

    def corners_of(number):
        if number not in corners:
            corners[number] = set(np.unique(faces[np.asarray(candidates[number][2], dtype=int)]).tolist())
        return corners[number]

    for number in changed:
        touched |= corners_of(number)
    moved = set(touched)
    stacks = {tuple(stack) for stack in state.mates.values()}
    stacks_moved = 0
    for stack in stacks:
        if any(number in changed or corners_of(number) & touched for number in stack):
            stacks_moved += 1
            for number in stack:
                moved |= corners_of(number)
    kept = {vertex: value for vertex, value in solved.items() if vertex not in moved}
    where = _os.environ.get('FLATFACE_DESIGN_SOLVED_REPORT')
    if where:                                            # (diagnostics) each corner, its stacks and what changed there
        import json as _json
        points = np.asarray(mesh.vertices, dtype=float)
        sources = {}
        for index, group in enumerate(groups):
            was, now = np.asarray(normals_before[index], dtype=float), np.asarray(normals_after[index], dtype=float)
            if (np.abs(was - now).max() > 1e-15
                    or abs(float(was @ origins_before[index]) - float(now @ origins_after[index])) > 1e-12):
                ids = np.asarray(group.face_ids, dtype=int)
                centre = points[np.unique(faces[ids])].mean(axis=0).round(3).tolist()
                for vertex in np.unique(faces[ids]).tolist():
                    sources.setdefault(vertex, set()).add(('flat', index, str(centre)))
        for number in changed:
            for vertex in corners_of(number):
                sources.setdefault(vertex, set()).add(('surface', number, candidates[number][0]))
        rows = []
        for vertex, (spot, times) in solved.items():
            members = [number for number in range(len(candidates)) if vertex in corners_of(number)]
            rows.append({'vertex': int(vertex), 'stl': points[vertex].tolist(), 'spot': np.asarray(spot).tolist(),
                         'times': int(times), 'kept': vertex in kept, 'touched_directly': vertex in touched,
                         'patches': [{'number': n, 'kind': candidates[n][0], 'changed': n in changed,
                                      'stack': list(state.mates.get(n, ())),
                                      'stack_changed': any(m in changed or corners_of(m) & touched
                                                           for m in state.mates.get(n, ())),
                                      'why': sorted({source for m in state.mates.get(n, ()) for v in corners_of(m)
                                                     for source in sources.get(v, ())} | {('surface', m, candidates[m][0])
                                                     for m in state.mates.get(n, ()) if m in changed})[:12],
                                      'extent': [faces_points.min(axis=0).round(3).tolist(), faces_points.max(axis=0).round(3).tolist()]
                                      if (faces_points := points[np.unique(faces[np.asarray(candidates[n][2], dtype=int)])]).size else None}
                                     for n in members],
                         'flat_groups': [{'index': index, 'changed': bool(
                             np.abs(np.asarray(normals_before[index]) - np.asarray(normals_after[index])).max() > 1e-15
                             or abs(float(np.asarray(normals_before[index]) @ origins_before[index])
                                    - float(np.asarray(normals_after[index]) @ origins_after[index])) > 1e-12)}
                                         for index, group in enumerate(groups)
                                         if vertex in set(np.unique(faces[np.asarray(group.face_ids, dtype=int)]).tolist())]})
        with open(where, 'w', encoding='utf-8') as handle:
            _json.dump(rows, handle, indent=1)
    return _kept(kept), {'mode': mode, 'kept': len(kept), 'found_again': len(solved) - len(kept),
                         'near_mm': CORNER_NEAR_MM,
                  'stacks_changed': stacks_moved, 'stacks': len(stacks), 'surfaces_changed': len(changed),
                  'flat_faces_changed': planes_changed}


def refresh_pipes(candidates):
    """A rolling-ball pipe keeps a copy of its two cylinders' values: give it their snapped values."""
    by_id = {id(obj): obj for kind, obj, _ in candidates if kind == 'cylinder'}
    by_id.update({id(obj): obj for obj, _ in ORIGINALS.values()})
    for kind, obj, _ in candidates:
        if kind != 'pipe' or not hasattr(obj, 'support_ids'):
            continue
        supports = []
        for key, (axis, point, size) in zip(obj.support_ids, obj.supports):
            cylinder = by_id.get(key)
            if cylinder is None or getattr(cylinder, 'design', None) is None:
                supports.append((axis, point, size))
            else:
                new_axis = np.asarray(cylinder.axis, dtype=float)
                new_axis = new_axis / np.linalg.norm(new_axis) * (1.0 if new_axis @ axis >= 0 else -1.0)
                supports.append((new_axis, np.asarray(cylinder.point, dtype=float), float(cylinder.radius)))
        obj.supports = supports
        cross = np.cross(supports[0][0], supports[1][0])
        obj.axis = cross / np.linalg.norm(cross)
        obj.point = supports[0][1]


def to_engine(surfaces, planes):
    """Write the snapped surfaces back: plane normals and origins of their groups, and the curved surface objects.
    Only surfaces whose direction was turned or that took part in a kept relation are written."""
    normals, origins = planes
    written = 0
    import os
    which = os.environ.get('FLATFACE_DESIGN_WRITE', 'all')    # (diagnostics: 'planes' or 'curved' writes only those)
    for surface in surfaces:
        if not (getattr(surface, 'turned', False) or getattr(surface, 'relations', None)):
            continue
        if (which == 'planes' and surface.kind != 'plane') or (which == 'curved' and surface.kind == 'plane'):
            continue
        written += 1
        if surface.kind != 'plane':
            obj = surface.refs[0]
            if id(obj) not in ORIGINALS:              # as recognised, for a plan as the engine makes it without the pass
                ORIGINALS[id(obj)] = (obj, _values_of(obj))
        if surface.kind == 'plane':
            for _, index in surface.refs:
                sign = 1.0 if float(normals[index] @ surface.axis) > 0 else -1.0
                normal = sign * surface.axis
                level = sign * surface.level
                normals[index] = normal
                origins[index] = origins[index] + (level - float(normal @ origins[index])) * normal
            continue
        obj = surface.refs[0]
        if surface.kind == 'cylinder':
            point = surface.point - float(surface.point @ surface.axis) * surface.axis
            obj.axis, obj.point, obj.radius = surface.axis.copy(), point, float(surface.radius)
        elif surface.kind == 'cone':
            obj.axis, obj.point, obj.numbers = surface.axis.copy(), surface.point.copy(), [float(surface.angle)]
        elif surface.kind == 'torus':
            obj.axis, obj.point = surface.axis.copy(), surface.point.copy()
            obj.numbers = [float(surface.major), float(surface.radius)]
        else:
            obj.point, obj.numbers = surface.point.copy(), [float(surface.radius)]
        obj.design = {'relations': list(getattr(surface, 'relations', [])), 'direction': surface.direction_snap}
    return written


def corner_hold(mesh, groups, candidates, state):
    """Keep mode: what the pass leaves as fitted so that the corners the plan without it solved (where the curves of
    two stacks meet, state.solved) stay where that plan put them: every stack with such a corner, and every surface
    and flat face touching one of its patches (a stack's axis comes from its flat ends or walls, its corners from its
    neighbours). Returns (id() of the surface objects, indices of the flat groups)."""
    if not state.solved:
        return set(), set()
    faces = np.asarray(mesh.faces)
    corners = {}

    def corners_of(number):
        if number not in corners:
            corners[number] = set(np.unique(faces[np.asarray(candidates[number][2], dtype=int)]).tolist())
        return corners[number]

    solved = set(state.solved)
    stacks = {tuple(stack) for stack in state.mates.values()}
    members = {number for stack in stacks if any(corners_of(m) & solved for m in stack) for number in stack}
    ring = set().union(*(corners_of(number) for number in members)) if members else set()
    objects = set()
    for number, (kind, obj, _) in enumerate(candidates):
        if number in members or corners_of(number) & ring:
            objects.add(id(obj))
            if kind == 'pipe':                           # a pipe follows its two cylinders
                objects.update(getattr(obj, 'support_ids', ()))
    flat_groups = {index for index, group in enumerate(groups)
                   if set(np.unique(faces[np.asarray(group.face_ids, dtype=int)]).tolist()) & ring}
    return objects, flat_groups


def snap_engine(mesh, groups, planes, candidates, hold=None):
    """The pass on the engine's own planes and candidates, in place. Returns the report. `hold`: (id() of surface
    objects, flat group indices) to keep as fitted (corner_hold)."""
    surfaces = from_engine(mesh, groups, planes, candidates)
    vertices = np.asarray(mesh.vertices, dtype=float)
    names = {}
    if hold is not None:
        objects, flat_groups = hold
        for surface in surfaces:
            if (any(index in flat_groups for _, index in surface.refs) if surface.kind == 'plane'
                    else id(surface.refs[0]) in objects):
                names[surface.name] = 'beside a corner the plan without the pass solved'
    _, report = snap(surfaces, vertices, hold=names)
    report['summary']['surfaces_written'] = to_engine(surfaces, planes)
    report['summary']['surfaces'] = len(surfaces)
    report['changed'] = [{'name': s.name, 'kind': s.kind, 'now': s.describe(), 'was': s.was,
                          'params': {'kind': s.kind, 'axis': None if s.axis is None else s.axis.tolist(),
                                     'point': s.point.tolist(), 'level': s.level, 'radius': s.radius, 'major': s.major,
                                     'angle_deg': math.degrees(s.angle)},
                          'moved_mm': getattr(s, 'moved_mm', 0.0),
                          'relations': sorted(set(getattr(s, 'relations', []))), 'direction': s.direction_snap,
                          'area_mm2': round(s.area, 4), 'near': [round(float(x), 4) for x in vertices[s.ids].mean(axis=0)]}
                         for s in surfaces if getattr(s, 'turned', False) or getattr(s, 'relations', None)]
    return report


def memo_of(planes_before, planes, candidates):
    """What the pass wrote, to give a later tier with the same planes and patches the same values without running
    the pass again (build_on_mesh's tiers often differ only in whether rolling-ball fillets are drawn)."""
    normals, origins = planes
    objects = {}
    for kind, obj, ids in candidates:
        if kind in ('cylinder', 'cone', 'torus', 'sphere'):
            objects.setdefault(id(obj), (kind, obj, []))[2].append(np.asarray(ids, dtype=int))
    values = {}
    for kind, obj, pieces in objects.values():
        key = (kind, np.unique(np.concatenate(pieces)).tobytes())
        values[key] = (np.asarray(obj.axis, dtype=float).copy(), np.asarray(obj.point, dtype=float).copy(),
                       getattr(obj, 'radius', None), list(getattr(obj, 'numbers', []) or []), getattr(obj, 'design', None))
    return {'planes_before': (planes_before[0].copy(), planes_before[1].copy()),
            'planes': (np.array(normals, copy=True), np.array(origins, copy=True)), 'values': values}


def apply_memo(memo, planes, candidates):
    """Give this tier's planes and surface objects the values the pass gave the same ones before. False (and nothing
    changed) when they are not the same."""
    normals, origins = planes
    before_normals, before_origins = memo['planes_before']
    if (normals.shape != before_normals.shape or not np.array_equal(normals, before_normals)
            or not np.array_equal(origins, before_origins)):
        return False
    objects = {}
    for kind, obj, ids in candidates:
        if kind in ('cylinder', 'cone', 'torus', 'sphere'):
            objects.setdefault(id(obj), (kind, obj, []))[2].append(np.asarray(ids, dtype=int))
    keyed = []
    for kind, obj, pieces in objects.values():
        key = (kind, np.unique(np.concatenate(pieces)).tobytes())
        if key not in memo['values']:
            return False
        keyed.append((obj, memo['values'][key]))
    normals[:], origins[:] = memo['planes'][0], memo['planes'][1]
    for obj, (axis, point, radius, numbers, design) in keyed:
        obj.axis, obj.point = axis.copy(), point.copy()
        if radius is not None and hasattr(obj, 'radius'):
            obj.radius = radius
        if numbers:
            obj.numbers = list(numbers)
        if design is not None:
            obj.design = design
    return True
