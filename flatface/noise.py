"""What float32 input noise can do to a triangle's normal, and flatness tests that do not flip on it.

A binary STL stores each coordinate as a float32: up to half a float32 step off the design. A 3MF printed from those
values, or the same part exported again, moves it by about one step more, and keeps equal values equal. So a
coordinate x is good to COORDINATE_STEPS * |x| * 2^-23 (at least 1.5 steps; smooth across powers of two, where the
step doubles), and a vertex is good to the sum of its coordinates' bounds weighted by a plane's normal, along that
normal: a face square to an axis near the origin is good to nanometres even on a large part.

A triangle's normal is only as good as its corners: corners off by e turn it by up to 2e/h about its longest edge (h
its height over that edge) and 2e/L the other way. A sliver with h under a micrometre turns by tenths of a degree from
nanometres, and comparing its normal with a 0.06 degree line decides nothing. `Shapes.lies_flat` asks instead whether
the triangle's lean against the reference, part by part, is more than noise can explain, and keeps the plain angle
test for every triangle that noise cannot turn by half the limit (FRAGILE_SHARE): there real noise cannot carry a pair
across the line, and a wider line would only move the coin-flip onto curved patches whose facets lean by a little more.
A normal that agrees exactly with what the stored values fix (an axis-square face; a neighbour's normal to 1e-10) has
no noise at all.
"""
from __future__ import annotations

import math

import numpy as np

COORDINATE_STEPS = 2.0       # each coordinate is good to this times |x| * 2^-23
NOISE_FLOOR_MM = 1e-12
NO_DIRECTION_TAN = 0.01      # a triangle or region whose normal noise can turn it further (0.57 degrees) has no
                             # direction of its own: recognition makes no plane of it and carving no cutting plane
                             # (a flat face of it is still made when its corners lie in one plane)
FRAGILE_SHARE = 0.5          # a normal whose noise can turn it by less than this share of the angle limit is taken as
                             # it is, by the plain angle test
CORROBORATED_TAN = 1e-10     # two triangles sharing an edge whose normals agree this closely lie in one plane exactly


def slack_of(noise, tan_limit):
    """The share of a normal's noise an angle test should allow: all of it for a fragile normal, none otherwise."""
    return float(noise) if noise > FRAGILE_SHARE * tan_limit else 0.0


def coordinate_noise(vertices):
    """How far each coordinate of each vertex may be off its design value, (n, 3) in mm."""
    return np.maximum(NOISE_FLOOR_MM, COORDINATE_STEPS * np.abs(np.asarray(vertices, dtype=float)) * 2.0 ** -23)


def square_to_an_axis(points):
    """True when all the points share one coordinate exactly: a flat square to that axis, its normal exact."""
    points = np.asarray(points, dtype=float)
    return bool(len(points) and (points == points[0]).all(axis=0).any())


class Shapes:
    """Per triangle: unit direction of the longest edge, its length L, the height h over it, how far its corners may
    be off its plane (`noise`, mm), and how far that can turn its normal (`turn`, a tangent), 0 where the normal is
    exact (`exact`).

    `adjacency` (pairs of triangles sharing an edge, as trimesh's face_adjacency) lets a normal count as exact when a
    neighbour's agrees with it to CORROBORATED_TAN: independent rounding never makes two normals agree that closely, so
    they lie in one plane in the stored values, as an extruded or symmetric design puts them, and every export that
    keeps equal values equal keeps that plane."""

    def __init__(self, vertices, faces, adjacency=None):
        self.vertices = np.asarray(vertices, dtype=float)
        self.faces = np.asarray(faces)
        self.vertex_noise = coordinate_noise(self.vertices)
        corners = self.vertices[self.faces]
        edges = np.roll(corners, -1, axis=1) - corners                 # edge k runs from corner k to corner k+1
        lengths = np.linalg.norm(edges, axis=2)
        longest = np.argmax(lengths, axis=1)
        rows = np.arange(len(corners))
        self.length = lengths[rows, longest]
        safe = np.where(self.length > 0, self.length, 1.0)
        self.along = edges[rows, longest] / safe[:, None]
        cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        size = np.linalg.norm(cross, axis=1)
        unit = np.divide(cross, size[:, None], out=np.zeros_like(cross), where=size[:, None] > 0)
        self.height = np.where(self.length > 0, size / safe, 0.0)
        # each corner's bound along the triangle's own normal; the worst corner
        self.noise = np.einsum('fcj,fj->fc', self.vertex_noise[self.faces], np.abs(unit)).max(axis=1)
        with np.errstate(divide='ignore', invalid='ignore'):
            self.turn = np.where(self.height > 0, 2 * self.noise / np.where(self.height > 0, self.height, 1.0), np.inf)
        # Corners that share one coordinate exactly lie in a plane square to that axis, as the design put them: the
        # same design value rounds to the same float32 in every export, and the normal is then exactly the axis.
        self.exact = ((corners[:, 0] == corners[:, 1]) & (corners[:, 1] == corners[:, 2])).any(axis=1) & (self.height > 0)
        if adjacency is not None and len(adjacency):
            pairs = np.asarray(adjacency, dtype=int).reshape(-1, 2)
            first, second = unit[pairs[:, 0]], unit[pairs[:, 1]]
            agree = ((np.einsum('ij,ij->i', first, second) > 0)
                     & (np.linalg.norm(np.cross(first, second), axis=1) <= CORROBORATED_TAN)
                     & (size[pairs[:, 0]] > 0) & (size[pairs[:, 1]] > 0))
            self.exact[pairs[agree].ravel()] = True
        self.turn[self.exact] = 0.0

    def excess(self, face, normal, reference, tan_limit=0.0):
        """Tilt of one triangle against a reference normal, less what noise can explain (a tangent); inf if it faces
        the other way. A normal that noise cannot turn by FRAGILE_SHARE of `tan_limit` explains nothing."""
        along = self.along[face]
        facing = float(normal @ reference)
        if facing <= 0:
            return math.inf
        # Directions in the reference plane: the longest edge as it lies over that plane, and square to it.
        first = along - float(along @ reference) * reference
        size = math.sqrt(float(first @ first))
        if size < 1e-12:                                # the edge stands square to the plane
            return math.inf
        first = first / size
        second = np.array((reference[1] * first[2] - reference[2] * first[1],
                           reference[2] * first[0] - reference[0] * first[2],
                           reference[0] * first[1] - reference[1] * first[0]))
        tilt_along = abs(float(normal @ first)) / facing
        tilt_across = abs(float(normal @ second)) / facing
        length, height = self.length[face], self.height[face]
        if height <= 0:
            return 0.0                                    # collapsed: it has no direction of its own to disagree with
        # an exact normal has no noise to discount, and a sturdy one is taken as it is
        noise = 0.0 if self.exact[face] or self.turn[face] <= FRAGILE_SHARE * tan_limit else 2 * float(self.noise[face])
        along_left = max(0.0, tilt_along - noise / length)
        across_left = max(0.0, tilt_across - noise / height)
        return math.sqrt(along_left * along_left + across_left * across_left)

    def lies_flat(self, face, normal, reference, tan_limit, slack=0.0):
        """The angle test made safe for slivers: True when the triangle faces the reference's way and its tilt, less
        what noise can explain, is within the limit (plus `slack`, the reference normal's own noise, from slack_of).
        For a triangle that is not fragile and a slack of 0 this is the plain angle test."""
        facing = float(normal @ reference)
        if facing <= 0:
            return False
        # Noise explains at most turn * sqrt(2) of the tilt (2e/h across, 2e/L <= 2e/h along): a tilt beyond that and
        # the limit needs no closer look (every triangle of a curved surface beside a flat ends here).
        tilt = math.sqrt(max(0.0, 1.0 - facing * facing)) / facing
        turn = float(self.turn[face])
        if tilt > tan_limit + slack + (1.4143 * turn if turn > FRAGILE_SHARE * tan_limit else 0.0):
            return False
        return self.excess(face, normal, reference, tan_limit) <= tan_limit + slack

    def points_noise(self, ids, normal):
        """How far the given vertices may be off a plane with this normal: the worst of them (mm)."""
        return float((self.vertex_noise[np.asarray(ids, dtype=int)] @ np.abs(np.asarray(normal, dtype=float))).max())


def shapes_of(mesh):
    """The mesh's Shapes, worked out once per mesh object (recognition asks for them region by region)."""
    cached = getattr(mesh, '_flatface_shapes', None)
    if cached is None or len(cached.length) != len(mesh.faces):
        cached = Shapes(np.asarray(mesh.vertices), np.asarray(mesh.faces), adjacency=np.asarray(mesh.face_adjacency))
        cached.regions = {}                             # region_noise answers by set of triangles
        mesh._flatface_shapes = cached
    return cached


def outline_noise(shapes, loops, area, normal):
    """How far noise can turn the area-weighted normal of a flat region: e * P / A, e the outline corners' noise along
    the normal and P the outline's length (inside the outline, each corner's move adds to one triangle what it takes
    from the next). Zero for a flat whose outline corners share one coordinate exactly: its normal is that axis."""
    if area <= 0:
        return math.inf
    ids = np.unique(np.concatenate([np.asarray(loop, dtype=int) for loop in loops]))
    if square_to_an_axis(shapes.vertices[ids]):
        return 0.0
    outline = 0.0
    for loop in loops:
        points = shapes.vertices[np.asarray(loop, dtype=int)]
        outline += float(np.linalg.norm(points - np.roll(points, -1, axis=0), axis=1).sum())
    return shapes.points_noise(ids, normal) * outline / area


def region_noise(shapes, ids, area, normal, cache=None):
    """outline_noise for a set of triangles given by their ids, the outline found from their edges; a triangle alone
    has its own `turn`. `cache`, a dict, keeps the answer per set of triangles (recognition asks again for regions a
    later split left as they were)."""
    ids = np.asarray(ids, dtype=int)
    if area <= 0 or not len(ids):
        return math.inf
    if len(ids) == 1:
        return float(shapes.turn[ids[0]])
    key = None
    if cache is not None:
        key = np.sort(ids).tobytes()
        if key in cache:
            return cache[key]
    corners = shapes.faces[ids]
    if len(ids) <= 32:                                  # small regions: plain Python beats NumPy's sorting
        count = {}
        for a, b, c in corners.tolist():
            for edge in ((a, b) if a < b else (b, a), (b, c) if b < c else (c, b), (c, a) if c < a else (a, c)):
                count[edge] = count.get(edge, 0) + 1
        outline = np.asarray([edge for edge, seen in count.items() if seen == 1], dtype=int).reshape(-1, 2)
    else:
        edges = np.sort(np.stack([corners, np.roll(corners, -1, axis=1)], axis=2).reshape(-1, 2), axis=1)
        unique, counts = np.unique(edges, axis=0, return_counts=True)
        outline = unique[counts == 1]
    rim = np.unique(outline)
    if not len(rim) or square_to_an_axis(shapes.vertices[rim]):
        answer = 0.0
    else:
        length = float(np.linalg.norm(shapes.vertices[outline[:, 0]] - shapes.vertices[outline[:, 1]], axis=1).sum())
        answer = shapes.points_noise(rim, normal) * length / area
    if cache is not None:
        cache[key] = answer
    return answer
