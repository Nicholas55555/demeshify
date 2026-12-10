"""Flat grouping and recognition give the same answer when the input moves by float32 noise.

Synthetic parts only, stored through float32 as an STL stores them, then jittered by one float32 step per coordinate
(every vertex on its own, the harshest case) or per value (equal coordinates stay equal, as in a re-export).
"""
import math
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import numpy as np  # noqa: E402
import trimesh  # noqa: E402

from flatface import noise  # noqa: E402
from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.converter import Options, _face_normals_and_groups  # noqa: E402


def rotation(x_deg, z_deg):
    a, b = math.radians(x_deg), math.radians(z_deg)
    about_x = np.array([[1, 0, 0], [0, math.cos(a), -math.sin(a)], [0, math.sin(a), math.cos(a)]])
    about_z = np.array([[math.cos(b), -math.sin(b), 0], [math.sin(b), math.cos(b), 0], [0, 0, 1]])
    return about_z @ about_x


def stored(vertices):
    """As a binary STL holds them: float32, read back as float64."""
    return np.asarray(vertices, dtype=np.float32).astype(np.float64)


def jittered(vertices, seed, per_value=False):
    values = np.asarray(vertices, dtype=np.float32)
    rng = np.random.default_rng(seed)
    if per_value:
        distinct, back = np.unique(values.ravel(), return_inverse=True)
        steps = rng.choice([-1, 1], size=len(distinct))[back.ravel()].reshape(values.shape)
    else:
        steps = rng.choice([-1, 1], size=values.shape)
    up = np.nextafter(values, np.float32(np.inf))
    down = np.nextafter(values, np.float32(-np.inf))
    return np.where(steps > 0, up, down).astype(np.float64)


def closed(vertices, faces):
    mesh = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
    assert mesh.is_watertight and mesh.is_winding_consistent
    if mesh.volume < 0:
        mesh.invert()
    return mesh


def needle_box():
    """A 100 x 60 x 10 box, tilted and moved out to about 150 mm, whose top is a fan round a point 1 um inside one
    long edge: the triangle along that edge is a needle 100 mm long and 1 um high."""
    corners = [(0, 0, 10), (100, 0, 10), (100, 60, 10), (0, 60, 10),     # A B C D: top
               (0, 0, 0), (100, 0, 0), (100, 60, 0), (0, 60, 0),         # bottom
               (50, 1e-3, 10)]                                           # E: 1 um inside AB
    faces = [(0, 1, 8), (1, 2, 8), (2, 3, 8), (3, 0, 8),                 # top: fan round E (0 1 8 is the needle)
             (4, 6, 5), (4, 7, 6),                                       # bottom
             (0, 4, 5), (0, 5, 1), (1, 5, 6), (1, 6, 2), (2, 6, 7), (2, 7, 3), (3, 7, 4), (3, 4, 0)]
    points = np.asarray(corners, dtype=float) @ rotation(30, 20).T + np.array([120.0, 80.0, 40.0])
    return points, np.asarray(faces)


def chamfer_prism():
    """A block whose corner is an R1 fillet (5 strips of 9 degrees), a 45 degree flat 1.586 mm wide, and another R1
    fillet, extruded 9 mm along y and placed near x = 85 mm, as on Magazine_lock. Returns vertices, faces and the
    triangles of the flat."""
    profile = [(0.0, 0.0)]
    first = np.array([5.0, 4.0])
    unit = math.sqrt(0.5)
    start = first + np.array([unit, unit])
    end = start + 1.586 * np.array([unit, -unit])
    second = end - np.array([unit, unit])
    side = second[0] + 1.0
    profile.append((side, 0.0))
    for degrees in range(0, 46, 9):                                     # second fillet, side face up to the flat
        angle = math.radians(degrees)
        profile.append(tuple(second + np.array([math.cos(angle), math.sin(angle)])))
    for degrees in range(45, 91, 9):                                    # first fillet, the flat up to the top face
        angle = math.radians(degrees)
        profile.append(tuple(first + np.array([math.cos(angle), math.sin(angle)])))
    profile.append((0.0, 5.0))
    count = len(profile)
    levels = (-4.5, 0.0, 4.5)                     # walls in two rows: 4 triangles a strip, as on Magazine_lock
    points = []
    for y in levels:
        points += [(x + 85.0, y, z) for x, z in profile]
    faces = []
    flat = []
    for row in range(len(levels) - 1):
        low, high = row * count, (row + 1) * count
        for k in range(count):                                          # walls (inward; closed() turns them out)
            a, b = k, (k + 1) % count
            faces += [(low + a, low + b, high + b), (low + a, high + b, high + a)]
            if np.allclose(profile[a], end) and np.allclose(profile[b], start):
                flat += [len(faces) - 2, len(faces) - 1]
    last = (len(levels) - 1) * count
    for k in range(1, count - 1):                                       # caps: fans from the first corner
        faces.append((0, k + 1, k))
        faces.append((last, last + k, last + k + 1))
    return np.asarray(points, dtype=float), np.asarray(faces), flat


class NoiseModel(unittest.TestCase):
    def test_noise_is_smooth_across_powers_of_two_and_covers_the_rounding(self):
        below = noise.coordinate_noise(np.array([[127.99999, 0, 0]]))[0, 0]
        above = noise.coordinate_noise(np.array([[128.00001, 0, 0]]))[0, 0]
        self.assertAlmostEqual(below / above, 1.0, places=5)
        for value in (0.37, 1.0, 9.5, 63.99, 64.0, 100.0, 150.0, 255.9):
            step = noise.float32_spacing(value) if hasattr(noise, 'float32_spacing') else 2.0 ** (math.floor(math.log2(value)) - 23)
            self.assertGreaterEqual(noise.coordinate_noise(np.array([[value, 0, 0]]))[0, 0], 1.5 * step)

    def test_a_face_square_to_an_axis_near_the_origin_is_quiet_on_a_large_part(self):
        # a triangle in z = 2 near the origin, on a part reaching 150 mm in x elsewhere: its noise along z is tiny
        vertices = np.array([[1.0, 1.0, 2.0], [1.3, 1.0, 2.0001], [1.0, 1.2, 2.0], [150.0, 0, 0]])
        shapes = noise.Shapes(vertices, np.array([[0, 1, 2]]))
        self.assertLess(float(shapes.noise[0]), 2e-6)

    def test_exact_axis_triangles_have_exact_normals(self):
        vertices = np.array([[100.0, 0, 5], [109.0, 0, 5], [100.0, 0.0027, 5]])
        shapes = noise.Shapes(vertices, np.array([[0, 1, 2]]))
        self.assertEqual(float(shapes.turn[0]), 0.0)

    def test_sliver_normal_noise(self):
        vertices = stored(np.array([[150.0, 0, 0], [158.3, 0, 0], [150.0, 1e-3, 0.0]]) @ rotation(30, 20).T)
        shapes = noise.Shapes(vertices, np.array([[0, 1, 2]]))
        self.assertGreater(float(shapes.turn[0]), math.tan(math.radians(0.06)))


class FlatGrouping(unittest.TestCase):
    def groups_of(self, vertices, faces):
        mesh = closed(vertices, faces)
        groups = _face_normals_and_groups(mesh, Options(max_triangles=10**9, max_faces=10**9))[0]
        return {frozenset(int(i) for i in group.face_ids) for group in groups}

    def test_needle_joins_its_face_under_every_jitter(self):
        points, faces = needle_box()
        top = frozenset({0, 1, 2, 3})
        for vertices in [stored(points)] + [jittered(points, seed, per_value) for seed in (1, 2, 3)
                                            for per_value in (False, True)]:
            groups = self.groups_of(vertices, faces)
            self.assertIn(top, groups)

    def test_recognition_regions_take_the_needle(self):
        points, faces = needle_box()
        for vertices in [stored(points)] + [jittered(points, seed) for seed in (1, 2, 3)]:
            mesh = closed(vertices, faces)
            regions, _ = rr.planar_regions(mesh)
            holding = [region for region in regions if 0 in region['faces']]
            self.assertEqual(sorted(int(i) for i in holding[0]['faces']), [0, 1, 2, 3])


class Recognition(unittest.TestCase):
    def test_flat_between_fillets_stays_a_plane(self):
        points, faces, flat = chamfer_prism()
        self.assertEqual(len(flat), 4)
        for vertices in [stored(points)] + [jittered(points, seed, per_value) for seed in (1, 2, 3, 4, 5)
                                            for per_value in (False, True)]:
            mesh = closed(vertices, faces)
            found = rr.recognise(mesh, 0.1)
            radii = sorted(round(cylinder.radius, 3) for cylinder in found['cylinders'])
            self.assertEqual(radii, [1.0, 1.0])
            self.assertTrue(all(found['label'][face][0] == 'plane' for face in flat))

    def test_two_small_faces_of_one_plane_far_from_the_origin_are_one_plane(self):
        # Two posts 0.4 x 5 x 2 mm, 3 mm apart, tilted and moved about 160 mm out: their tops lie in one plane, and a
        # normal good to 2e-4 moves an offset taken from the origin by tens of micrometres there.
        box = trimesh.creation.box(extents=(0.4, 5.0, 2.0))
        parts = [box.vertices + np.array([shift, 0.0, 0.0]) for shift in (0.0, 3.0)]
        vertices = np.vstack(parts)
        faces = np.vstack([box.faces, box.faces + len(box.vertices)])
        points = vertices @ rotation(25, 35).T + np.array([140.0, 60.0, 80.0])
        tops = [face for face in range(len(faces)) if np.allclose(vertices[faces[face]][:, 2], 1.0)]
        self.assertEqual(len(tops), 4)
        for corners in [stored(points)] + [jittered(points, seed, per_value) for seed in (1, 2, 3)
                                           for per_value in (False, True)]:
            mesh = closed(corners, faces)
            found = rr.recognise(mesh, 0.1)
            owners = {found['label'][face] for face in tops}
            self.assertEqual(len(owners), 1, owners)


if __name__ == '__main__':
    unittest.main()
