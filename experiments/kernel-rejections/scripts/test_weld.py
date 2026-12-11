"""Tests of weld.py on meshes whose answers are known.

    python -I -m unittest test_weld -v        (from this folder)
"""
import os
import sys
import unittest

import numpy as np
import trimesh

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import weld  # noqa: E402


def octahedron(split=1e-6):
    """A closed octahedron with its top vertex doubled `split` mm apart: a micro edge inside a sliver pair."""
    v = np.array([[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1], [split, 0, 1]], float)
    f = np.array([[0, 2, 4], [2, 1, 4], [1, 3, 6], [3, 0, 6], [0, 4, 6], [1, 6, 4],
                  [2, 0, 5], [1, 2, 5], [3, 1, 5], [0, 3, 5]])
    return trimesh.Trimesh(vertices=v, faces=f, process=False)


class WeldTest(unittest.TestCase):
    def test_micro_edge_goes_and_the_mesh_stays_closed(self):
        mesh = octahedron()
        self.assertTrue(mesh.is_watertight)
        welded, report = weld.weld_micro_edges(mesh, 0.002)
        self.assertEqual(report['collapsed'], 1)
        self.assertTrue(welded.is_watertight)
        self.assertEqual(len(welded.vertices), 6)
        self.assertEqual(len(welded.faces), 8)
        self.assertAlmostEqual(abs(welded.volume), 4.0 / 3.0, places=5)
        self.assertLessEqual(report['largest_move_mm'], 1e-6 + 1e-12)

    def test_nothing_shorter_than_eps_nothing_done(self):
        welded, report = weld.weld_micro_edges(octahedron(split=0.01), 0.002)
        self.assertEqual(report['collapsed'], 0)
        self.assertEqual(len(welded.faces), 10)


class SliverTest(unittest.TestCase):
    def test_sliver_on_a_diagonal(self):
        a, b, c, d = (0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)
        e = (0.5, 0.5 + 1e-6, 0.0)                         # 0.7 um off the diagonal a-c
        v = np.array([a, b, c, d, e], float)
        f = np.array([[0, 1, 2], [0, 4, 3], [4, 2, 3], [0, 2, 4]])     # [0, 2, 4] is the sliver
        mesh = trimesh.Trimesh(vertices=v, faces=f, process=False)
        out, report = weld.collapse_slivers(mesh, 0.002)
        self.assertEqual(report['collapsed'], 1)
        self.assertEqual(len(out.faces), 4)
        self.assertAlmostEqual(float(out.area), 1.0, places=9)
        self.assertTrue((out.face_normals[:, 2] > 0.99).all())          # nothing turned over
        apex = out.vertices[np.argmin(np.linalg.norm(out.vertices - np.array(e), axis=1))]
        self.assertAlmostEqual(float(apex[0] - apex[1]), 0.0, places=12)   # now on the diagonal
        self.assertLess(report['largest_move_mm'], 1e-6)


if __name__ == '__main__':
    unittest.main()
