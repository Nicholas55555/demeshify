"""The micro-edge weld (flatface.weld) and where the engine applies it: as the mesh is read (rebuild_recognise)."""

import tempfile
import unittest
from pathlib import Path

import numpy as np
import trimesh

from flatface.rebuild_recognise import WELD_MM, load_mesh
from flatface.weld import weld_micro_edges

TOP = 4                         # the octahedron's top vertex


def octahedron():
    vertices = np.array([[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]], dtype=float) * 10
    faces = np.array([[0, 2, 4], [2, 1, 4], [1, 3, 4], [3, 0, 4], [2, 0, 5], [1, 2, 5], [3, 1, 5], [0, 3, 5]])
    return vertices, faces


def split_top(gap):
    """The octahedron with its top vertex split in two, `gap` mm apart: the two triangles towards +x keep the new
    vertex, and two slivers close the seam between them. The edge between the two is a micro edge of the kind CAD
    exports leave where two patches meet."""
    vertices, faces = octahedron()
    vertices = np.vstack([vertices, vertices[TOP] + [gap, 0, 0]])
    new = len(vertices) - 1
    faces = np.vstack([[[0, 2, new], [2, 1, TOP], [1, 3, TOP], [3, 0, new], [new, 2, TOP], [TOP, 3, new]], faces[4:]])
    return trimesh.Trimesh(vertices=vertices, faces=faces, process=False)


class WeldTest(unittest.TestCase):
    def test_the_split_mesh_is_closed(self):
        mesh = split_top(0.001)
        self.assertTrue(mesh.is_watertight)
        self.assertTrue(mesh.is_winding_consistent)

    def test_a_micro_edge_is_collapsed_and_the_busier_end_stays(self):
        mesh = split_top(0.001)
        welded, report = weld_micro_edges(mesh, 0.002)
        self.assertEqual(report['collapsed'], 1)
        self.assertEqual((report['skipped_link'], report['skipped_flip']), (0, 0))
        self.assertEqual(len(welded.faces), 8)
        self.assertEqual(len(welded.vertices), 6)
        self.assertTrue(welded.is_watertight)
        self.assertTrue(welded.is_winding_consistent)
        self.assertAlmostEqual(report['largest_move_mm'], 0.001, places=12)
        reference = trimesh.Trimesh(*octahedron(), process=False)
        self.assertAlmostEqual(float(welded.volume), float(reference.volume), places=9)
        # the vertex that stays is the original top, exactly where it was
        self.assertEqual(int(np.sum(np.all(welded.vertices == [0.0, 0.0, 10.0], axis=1))), 1)

    def test_a_longer_edge_is_left_alone(self):
        mesh = split_top(0.003)
        welded, report = weld_micro_edges(mesh, 0.002)
        self.assertEqual(report['collapsed'], 0)
        self.assertEqual(len(welded.faces), len(mesh.faces))
        self.assertTrue(np.array_equal(welded.vertices, mesh.vertices))
        self.assertTrue(np.array_equal(welded.faces, mesh.faces))

    def test_the_engine_welds_as_it_reads(self):
        self.assertGreater(WELD_MM, 0.001)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'split.stl'
            split_top(0.001).export(path)
            mesh, facts = load_mesh(path)
        self.assertEqual(facts['micro_edges_welded'], 1)
        self.assertEqual(len(mesh.faces), 8)
        self.assertTrue(mesh.is_watertight)


if __name__ == '__main__':
    unittest.main()
