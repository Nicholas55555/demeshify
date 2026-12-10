"""The compiled kernels (flatface/_native, built from native/ with Rust) against the routes they stand in for, and
the exact shortcuts taken around OpenCascade's Python binding.

Where a kernel's numbers can differ from NumPy's in the last digits (a different order of the same sums), these
tests bound the difference; where a shortcut must give exactly what it replaces, they require equality.
"""
import json
import math
import tempfile
import unittest
from pathlib import Path

import cadquery as cq
import numpy as np

from flatface import native
from flatface.rebuild import execute_rebuild
from flatface.rebuild_blends import fit_cylinder, fit_revolved
from flatface.rebuild_kernel import Target, occ_items, triangulate
from flatface.rebuild_recognise import Cylinder, Revolved, _fit_circle, frame, refine_cylinder

ROOT = Path(__file__).resolve().parents[1]
BUILT = native._native is not None
WHY = 'flatface/_native is not built here (python scripts/build_native.py)'


def both(function, *args):
    """function(*args) with the kernels off, then on."""
    try:
        native.use_kernels(False)
        reference = function(*args)
        native.use_kernels(True)
        return reference, function(*args)
    finally:
        native.use_kernels(True)


class ExactShortcutsTest(unittest.TestCase):
    def test_triangles_are_read_exactly_as_cadquery_reads_them(self):
        from OCP.BRepTools import BRepTools

        part = (cq.Workplane('XY').box(30, 20, 8).faces('>Z').workplane().hole(6)
                .edges('|Z').fillet(2).faces('<Z').chamfer(0.8).val().wrapped)
        for tolerance, angular in ((0.01, 0.08), (0.2, 0.3)):
            BRepTools.Clean_s(part)
            vertices, triangles = cq.Shape.cast(part).tessellate(tolerance, angular)
            BRepTools.Clean_s(part)
            points, corners = triangulate(part, tolerance, angular)
            BRepTools.Clean_s(part)
            self.assertTrue(np.array_equal(np.asarray([v.toTuple() for v in vertices]), points))
            self.assertTrue(np.array_equal(np.asarray(triangles), corners))

    def test_lists_are_read_whole_and_in_order(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.TopTools import TopTools_ListOfShape

        boxes = [BRepPrimAPI_MakeBox(1 + k, 2, 3).Shape() for k in range(4)]
        for count in range(5):
            listing = TopTools_ListOfShape()
            for box in boxes[:count]:
                listing.Append(box)
            items = occ_items(listing)
            self.assertEqual(len(items), count)
            self.assertTrue(all(item.IsSame(box) for item, box in zip(items, boxes)))


@unittest.skipUnless(BUILT, WHY)
class KernelTest(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(59)

    def test_distances_agree_with_vtk(self):
        mesh = cq.Workplane('XY').box(20, 12, 6).edges().fillet(1.5).val()
        vertices, triangles = mesh.tessellate(0.02, 0.1)
        vertices, triangles = np.asarray([v.toTuple() for v in vertices]), np.asarray(triangles)
        corners = vertices[triangles[self.rng.integers(0, len(triangles), 20000)]]
        samples = np.einsum('ij,ijk->ik', self.rng.dirichlet([1, 1, 1], size=len(corners)), corners)
        samples += self.rng.normal(size=samples.shape) * self.rng.choice([1e-6, 1e-2, 1.0], size=(len(samples), 1))
        reference, compiled = both(lambda: Target(vertices, triangles).distance(samples))
        self.assertLess(float(np.abs(reference - compiled).max()), 1e-10)

    def test_circle_fits_agree_with_numpy_and_leave_a_line_to_numpy(self):
        for radius in (0.5, 7.0, 300.0):
            arc = self.rng.uniform(0.3, 2 * math.pi)
            angles = self.rng.uniform(0, arc, 30)
            points = np.c_[radius * np.cos(angles) + 3, radius * np.sin(angles) - 2] + self.rng.normal(size=(30, 2)) * 1e-4
            (centre_a, radius_a), (centre_b, radius_b) = both(_fit_circle, points)
            self.assertLess(float(np.abs(centre_a - centre_b).max()), 1e-9 * radius)
            self.assertLess(abs(radius_a - radius_b), 1e-9 * radius)
        self.assertIsNone(native.kernels.fit_circle(np.c_[np.arange(5.0), 2 * np.arange(5.0)]))

    def test_cylinder_refits_agree_with_scipy(self):
        axis = np.array([0.3, -0.5, 0.81])
        axis /= np.linalg.norm(axis)
        u, v = frame(axis)
        for radius, arc in ((4.0, 2 * math.pi), (12.0, 1.2)):
            angles, heights = self.rng.uniform(0, arc, 200), self.rng.uniform(-10, 10, 200)
            points = (np.array([1.0, 2.0, 3.0]) + np.outer(heights, axis) + radius * np.outer(np.cos(angles), u)
                      + radius * np.outer(np.sin(angles), v) + self.rng.normal(size=(200, 3)) * 2e-3)
            start = Cylinder(axis + 0.01 * u, np.array([1.05, 2.0, 3.0]), radius * 1.01)
            reference, compiled = both(refine_cylinder, points, start)
            self.assertLess(abs(reference.radius - compiled.radius), 1e-8 * radius)
            self.assertLess(float(np.abs(reference.axis - compiled.axis).max()), 1e-8)
            rms = lambda c: float(np.sqrt(np.mean(c.radial(points) ** 2)))
            self.assertLessEqual(rms(compiled), rms(reference) * (1 + 1e-9))

    def test_a_cylinder_refit_from_far_off_reaches_the_bottom_as_scipy_does(self):
        # A thin strip of a large cylinder, refitted from an estimate a sixth of its radius and tilted: the path runs
        # along a curved valley where single steps gain little long before the bottom (seen on a real part).
        axis = np.array([0.7, 0.12, 0.7])
        axis /= np.linalg.norm(axis)
        u, v = frame(axis)
        angles, heights = self.rng.uniform(0, 0.2, 12), self.rng.uniform(0, 6, 12)
        points = (np.outer(heights, axis) + 56.8 * np.outer(np.cos(angles), u) + 56.8 * np.outer(np.sin(angles), v)
                  + self.rng.normal(size=(12, 3)) * 2e-4)
        tilted = axis + 0.2 * v
        start = Cylinder(tilted, 47.0 * u, 8.4)
        reference, compiled = both(refine_cylinder, points, start)
        rms = lambda c: float(np.sqrt(np.mean(c.radial(points) ** 2)))
        self.assertLessEqual(rms(compiled), rms(reference) * (1 + 1e-6))

    def test_blend_fits_agree_with_numpy(self):
        axis = np.array([0.0, 0.2, 1.0])
        axis /= np.linalg.norm(axis)
        u, v = frame(axis)
        angles = self.rng.uniform(0, 1.5, 60)
        tube = self.rng.uniform(0, math.pi / 2, 60)
        major, minor = 9.0, 1.5
        ring = np.outer(np.cos(angles), u) + np.outer(np.sin(angles), v)
        points = (major + minor * np.cos(tube))[:, None] * ring + np.outer(minor * np.sin(tube), axis)
        points += self.rng.normal(size=points.shape) * 1e-4
        start = Revolved('torus', axis + 0.002 * u, np.array([0.01, 0.0, 0.0]), [major * 1.002, minor * 0.99])
        reference, compiled = both(fit_revolved, 'torus', points, start, 0.01, 0.5, 25)
        self.assertIsNotNone(reference)
        self.assertIsNotNone(compiled)
        self.assertLess(float(np.abs(np.r_[reference.numbers] - np.r_[compiled.numbers]).max()), 1e-6)
        heights = self.rng.uniform(-5, 5, 40)
        cylinder_points = np.outer(heights, axis) + 3.0 * (np.outer(np.cos(angles[:40]), u) + np.outer(np.sin(angles[:40]), v))
        reference, compiled = both(fit_cylinder, cylinder_points + self.rng.normal(size=(40, 3)) * 1e-3, axis + 0.003 * v,
                                   0.01, 0.5)
        self.assertLess(abs(reference.radius - compiled.radius), 1e-8)

    def test_example_parts_get_the_same_faces_with_or_without_the_kernels(self):
        for name in ('example_twisted_boss.stl', 'example_filleted_pocket.stl', 'example_channel_with_free_form_end.stl'):
            kinds = []
            for on in (False, True):
                native.use_kernels(on)
                try:
                    with tempfile.TemporaryDirectory() as directory:
                        report = execute_rebuild(Path(directory), {'stl': str(ROOT / 'examples' / name), 'units': 'mm',
                                                                   'workers': 1}, analyze=False)
                finally:
                    native.use_kernels(True)
                result = report['stages']['result']
                kinds.append((report['status'], result['route'], result['faces'], json.dumps(result['face_kinds'], sort_keys=True)))
            self.assertEqual(kinds[0], kinds[1], name)


if __name__ == '__main__':
    unittest.main()
