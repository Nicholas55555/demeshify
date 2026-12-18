"""Edges and corners of a sharp solid, decided from its design surfaces rather than from STL samples.

For the feature route's carve (release/face-reduction/experiments/feature-rebuild, which owns the route and calls
these). Under a blend the STL has the round, but the sharp solid needs the design corner the round replaced: there,
whether a point is material follows from the two (or three) design surfaces that meet at the edge (or corner) and
from the edge's convexity, not from the STL.

Surfaces are geom.py's dicts (numpy arrays):
    plane: normal, offset          cylinder: axis, point, radius       cone: axis, apex, half_angle
    torus: axis, point, major, minor      sphere: centre, radius
and their natural normal is geom.natural_sd's: a plane's normal; away from the axis, centre or ring otherwise.
`signs[i]` is +1 when surface i's natural normal points out of the material, -1 when into it, so a point is on
surface i's material side when signs[i] * natural_sd(surface i, point) <= 0.

The material near an edge where surfaces A and B meet is (on A's material side) AND (on B's) at a convex edge, OR at a
concave one. Near a corner where A, B and C meet, it follows from the convexities of its three edges:
- all convex: A and B and C;
- all concave: A or B or C;
- one concave edge (B, C), the other two convex: A and (B or C);
- one convex edge (B, C), the other two concave: A or (B and C).
(These are the only ways three surfaces can bound a solid at a simple corner: each surface shows one face sector.)

Functions:
- natural_sd(surface, points): signed distance along the natural normal (geom.natural_sd's first return value).
- material_side(points, surface, sign): bool per point.
- corner_side(points, surfaces, signs, convex): bool per point; `convex` is a bool (one convexity for every edge) or,
  for three surfaces, a dict {(i, j): bool} over the pairs (0, 1), (0, 2), (1, 2).
- edge_convexity(blend_points, surfaces, signs): True (convex), False (concave) or None, read from a blend's own STL
  vertices: a round on a convex edge lies on the material side of both surfaces, one on a concave edge on the air
  side of both.
- blend_neighbours(patch, triangles, owner, vertices): the design surfaces a blend patch borders, by shared edge length.
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

ON_SURFACE = 1e-6          # mm: a point this close to a surface tells nothing about which side it is on


def natural_sd(s, p):
    """Signed distance along the surface's natural normal, as geom.natural_sd (first return value)."""
    p = np.atleast_2d(np.asarray(p, float))
    kind = s['kind']
    if kind == 'plane':
        return p @ np.asarray(s['normal'], float) - float(s['offset'])
    if kind == 'cylinder':
        axis = np.asarray(s['axis'], float)
        q = p - np.asarray(s['point'], float)
        radial = q - np.outer(q @ axis, axis)
        return np.linalg.norm(radial, axis=1) - float(s['radius'])
    if kind == 'sphere':
        return np.linalg.norm(p - np.asarray(s['centre'], float), axis=1) - float(s['radius'])
    if kind == 'cone':
        axis, angle = np.asarray(s['axis'], float), float(s['half_angle'])
        q = p - np.asarray(s['apex'], float)
        height = q @ axis
        rho = np.linalg.norm(q - np.outer(height, axis), axis=1)
        return rho * math.cos(angle) - height * math.sin(angle)
    if kind == 'torus':
        axis = np.asarray(s['axis'], float)
        q = p - np.asarray(s['point'], float)
        height = q @ axis
        radial = q - np.outer(height, axis)
        rho = np.linalg.norm(radial, axis=1)
        return np.hypot(rho - float(s['major']), height) - float(s['minor'])
    raise ValueError(kind)


def natural_gradient(s, p):
    """The unit gradient of natural_sd at each point (geom.natural_sd's second return value)."""
    p = np.atleast_2d(np.asarray(p, float))
    kind = s['kind']
    if kind == 'plane':
        return np.tile(np.asarray(s['normal'], float), (len(p), 1))
    if kind == 'cylinder':
        axis = np.asarray(s['axis'], float)
        q = p - np.asarray(s['point'], float)
        radial = q - np.outer(q @ axis, axis)
        return radial / np.maximum(np.linalg.norm(radial, axis=1), 1e-15)[:, None]
    if kind == 'sphere':
        q = p - np.asarray(s['centre'], float)
        return q / np.maximum(np.linalg.norm(q, axis=1), 1e-15)[:, None]
    if kind == 'cone':
        axis, angle = np.asarray(s['axis'], float), float(s['half_angle'])
        q = p - np.asarray(s['apex'], float)
        radial = q - np.outer(q @ axis, axis)
        unit = radial / np.maximum(np.linalg.norm(radial, axis=1), 1e-15)[:, None]
        return unit * math.cos(angle) - np.outer(np.full(len(p), math.sin(angle)), axis)
    if kind == 'torus':
        axis = np.asarray(s['axis'], float)
        q = p - np.asarray(s['point'], float)
        radial = q - np.outer(q @ axis, axis)
        unit = radial / np.maximum(np.linalg.norm(radial, axis=1), 1e-15)[:, None]
        d = p - (np.asarray(s['point'], float) + unit * float(s['major']))
        return d / np.maximum(np.linalg.norm(d, axis=1), 1e-15)[:, None]
    raise ValueError(kind)


def solve_offsets(surfaces, offsets, start, iterations=60, tolerance=1e-12):
    """The point c nearest `start` with natural_sd(surfaces[i], c) = offsets[i] for each of three surfaces (Newton).
    None when it does not converge or the surfaces meet too obliquely there (the system is singular)."""
    c = np.asarray(start, float).copy()
    for _ in range(iterations):
        values = np.array([natural_sd(s, c)[0] for s in surfaces]) - np.asarray(offsets, float)
        if float(np.abs(values).max()) < tolerance:
            return c
        jacobian = np.vstack([natural_gradient(s, c)[0] for s in surfaces])
        if abs(float(np.linalg.det(jacobian))) < 1e-9:
            return None
        c = c - np.linalg.solve(jacobian, values)
    values = np.array([natural_sd(s, c)[0] for s in surfaces]) - np.asarray(offsets, float)
    return c if float(np.abs(values).max()) < 1e-9 else None


def corner_point(surfaces, start):
    """Where three design surfaces meet, nearest `start` (a point of the corner region, e.g. a blend vertex)."""
    return solve_offsets(surfaces, [0.0, 0.0, 0.0], start)


def vertex_ball(surfaces, signs, convex, radius, start):
    """The vertex blend of a corner whose three edges carry fillets of one radius: the ball that touches all three
    surfaces, as {'kind': 'sphere', 'centre', 'radius'}, with the corner point. At a convex corner the ball sits on the
    material side of every surface, at a concave one on the air side; a corner of mixed convexity has no such ball
    (None). The sphere is exact for equal radii whatever the surfaces are; for unequal radii there is none either."""
    if not isinstance(convex, (bool, np.bool_)):
        kinds = set(bool(value) for value in dict(convex).values())
        if len(kinds) != 1:
            return None
        convex = kinds.pop()
    offset = -float(radius) if convex else float(radius)
    centre = solve_offsets(surfaces, [offset * float(sign) for sign in signs], start)
    if centre is None:
        return None
    return {'kind': 'sphere', 'centre': centre, 'radius': float(radius), 'corner': corner_point(surfaces, centre)}


def material_side(points, surface, sign):
    """Whether each point lies on the surface's material side (on the surface counts as material)."""
    return float(sign) * natural_sd(surface, points) <= 0.0


def _corner_function(convex):
    """The material rule of a three-surface corner as a function of the three material-side arrays."""
    if isinstance(convex, (bool, np.bool_)):
        return (lambda a, b, c: a & b & c) if convex else (lambda a, b, c: a | b | c)
    def pair_of(key):                              # (i, j), or "i-j" as JSON keeps it
        if isinstance(key, str):
            key = tuple(int(part) for part in key.split('-'))
        return tuple(sorted(key))

    edges = {pair_of(pair): bool(value) for pair, value in dict(convex).items()}
    if set(edges) != {(0, 1), (0, 2), (1, 2)}:
        raise ValueError('a three-surface corner needs the convexity of its edges (0, 1), (0, 2) and (1, 2)')
    concave = [pair for pair, value in edges.items() if not value]
    if not concave:
        return lambda a, b, c: a & b & c
    if len(concave) == 3:
        return lambda a, b, c: a | b | c
    if len(concave) == 1:                         # A and (B or C), the concave edge being (B, C)
        i, j = concave[0]
        k = ({0, 1, 2} - {i, j}).pop()
        return lambda *sides: sides[k] & (sides[i] | sides[j])
    convex_pair = next(pair for pair, value in edges.items() if value)     # A or (B and C), the convex edge (B, C)
    i, j = convex_pair
    k = ({0, 1, 2} - {i, j}).pop()
    return lambda *sides: sides[k] | (sides[i] & sides[j])


def corner_side(points, surfaces, signs, convex):
    """Whether each point is material at a sharp edge (two surfaces) or corner (three), as the sharp solid has it.

    points (n, 3); surfaces, signs: two or three of each; convex: bool for an edge, or for a corner a bool (all edges
    alike) or {(i, j): bool} for its three edges. Returns a bool array (n,)."""
    points = np.atleast_2d(np.asarray(points, float))
    if len(surfaces) != len(signs) or len(surfaces) not in (2, 3):
        raise ValueError('corner_side takes two or three surfaces, each with its sign')
    sides = [material_side(points, surface, sign) for surface, sign in zip(surfaces, signs)]
    if len(surfaces) == 2:
        if not isinstance(convex, (bool, np.bool_)):
            raise ValueError('an edge of two surfaces needs one convexity')
        return (sides[0] & sides[1]) if convex else (sides[0] | sides[1])
    return _corner_function(convex)(*sides)


def edge_convexity(blend_points, surfaces, signs, least=3):
    """Whether the edge of two surfaces that a blend replaced was convex, from the blend's own STL vertices.

    A fillet on a convex edge cuts the corner off: its vertices lie on the material side of both surfaces. One on a
    concave edge fills the corner: its vertices lie on the air side of both. Vertices on either surface (its tangent
    lines) say nothing. Returns True, False, or None when fewer than `least` vertices say anything or they disagree."""
    points = np.atleast_2d(np.asarray(blend_points, float))
    distances = [float(sign) * natural_sd(surface, points) for surface, sign in zip(surfaces, signs)]
    away = (np.abs(distances[0]) > ON_SURFACE) & (np.abs(distances[1]) > ON_SURFACE)
    inside_both = int(np.count_nonzero(away & (distances[0] < 0) & (distances[1] < 0)))
    outside_both = int(np.count_nonzero(away & (distances[0] > 0) & (distances[1] > 0)))
    if inside_both + outside_both < least:
        return None
    if inside_both >= 4 * max(outside_both, 1) or (outside_both == 0 and inside_both >= least):
        return True
    if outside_both >= 4 * max(inside_both, 1) or (inside_both == 0 and outside_both >= least):
        return False
    return None


def _edge_foot(surfaces, point, iterations=40):
    """The nearest point to `point` on the edge where two surfaces meet (Newton, least-norm steps), or None."""
    c = np.asarray(point, float).copy()
    for _ in range(iterations):
        values = np.array([natural_sd(s, c)[0] for s in surfaces])
        if float(np.abs(values).max()) < 1e-10:
            return c
        jacobian = np.vstack([natural_gradient(s, c)[0] for s in surfaces])
        gram = jacobian @ jacobian.T
        if abs(float(np.linalg.det(gram))) < 1e-12:
            return None
        c = c - jacobian.T @ np.linalg.solve(gram, values)
    return c if float(np.abs([natural_sd(s, c)[0] for s in surfaces]).max()) < 1e-8 else None


TANGENT_SIN = math.sin(math.radians(2.0))     # surfaces meeting closer to tangent than this have no sharp edge


def sharp_edge_convexity(surfaces, signs, point_on_edge, inside, steps=(0.05, 0.1, 0.2), along=0.5, details=False):
    """Whether a sharp edge (no blend along it) is convex, read from the STL itself.

    At a few points of the edge (the given point projected onto it, and `along` mm either way along it), the STL's
    inside test (`inside(points)` -> values > 0.5 for material, as the route's fl.Inside) is asked at `steps` mm into
    the four sectors the two surfaces make. The sector on both material sides must be material and the one on both
    air sides air, or the edge is not this surface pair's edge there. Then the two mixed sectors decide: both air,
    convex (the material is A and B); both material, concave (A or B). Returns True, False or None (tangent surfaces,
    no edge found, or the probes disagree); with details=True, (answer, the counts of convex, concave and unclear)."""
    first = _edge_foot(surfaces, point_on_edge)
    if first is None:
        return (None, {'reason': 'no edge'}) if details else None
    tally = {'convex': 0, 'concave': 0, 'unclear': 0}
    for shift in (-along, 0.0, along):
        g0, g1 = (natural_gradient(s, first)[0] for s in surfaces)
        direction = np.cross(g0, g1)
        if float(np.linalg.norm(direction)) < TANGENT_SIN:
            return (None, {'reason': 'tangent'}) if details else None
        c = _edge_foot(surfaces, first + shift * direction / np.linalg.norm(direction))
        if c is None:
            tally['unclear'] += len(steps)
            continue
        out_a, out_b = (float(sign) * natural_gradient(s, c)[0] for s, sign in zip(surfaces, signs))
        sectors = []
        for d in (-out_a - out_b, out_a + out_b, -out_a + out_b, out_a - out_b):     # both in, both out, mixed, mixed
            length = float(np.linalg.norm(d))
            sectors.append(d / length if length > 1e-12 else None)
        if any(d is None for d in sectors):
            tally['unclear'] += len(steps)
            continue
        probes = np.array([c + step * d for step in steps for d in sectors])
        material = (np.asarray(inside(probes), float) > 0.5).reshape(len(steps), 4)
        for both_in, both_out, mixed_one, mixed_two in material.tolist():
            if not both_in or both_out or mixed_one != mixed_two:
                tally['unclear'] += 1
            elif mixed_one:
                tally['concave'] += 1
            else:
                tally['convex'] += 1
    convex, concave, unclear = tally['convex'], tally['concave'], tally['unclear']
    answer = None
    if convex + concave and convex + concave >= 2 * unclear:      # most probes tell, and they agree 4 to 1
        if convex >= 4 * concave:
            answer = True
        elif concave >= 4 * convex:
            answer = False
    return (answer, tally) if details else answer


def blend_neighbours(patch, triangles, owner, vertices):
    """The design surfaces a blend patch borders: [(surface index, length of shared edges)], longest first.

    patch: the patch's triangle indices; triangles (m, 3) vertex indices; owner (m,): each triangle's design surface,
    or a negative number for triangles on none (blends, facets); vertices (k, 3)."""
    patch = np.asarray(patch, dtype=int)
    triangles = np.asarray(triangles, dtype=int)
    inside = np.zeros(len(triangles), dtype=bool)
    inside[patch] = True
    edge_owner = defaultdict(list)
    for t in range(len(triangles)):
        a, b, c = triangles[t]
        for u, v in ((a, b), (b, c), (c, a)):
            edge_owner[(min(u, v), max(u, v))].append(t)
    shared = defaultdict(float)
    vertices = np.asarray(vertices, float)
    for t in patch.tolist():
        a, b, c = triangles[t]
        for u, v in ((a, b), (b, c), (c, a)):
            for other in edge_owner[(min(u, v), max(u, v))]:
                if other != t and not inside[other] and owner[other] >= 0:
                    shared[int(owner[other])] += float(np.linalg.norm(vertices[u] - vertices[v]))
    # longest first; lengths equal to a nanometre (sums in another order) go by surface index, so callers agree
    return sorted(shared.items(), key=lambda item: (-round(item[1], 6), item[0]))
