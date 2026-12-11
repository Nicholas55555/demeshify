"""Regression fixtures for experimental post-recovery surface processing."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import trimesh

from flatface.converter import ConversionError
from flatface.volume_exact import enclose, load_source, recover_exact
from flatface.volume_processing import measure_mesh_error, process_surface

ROOT = Path(__file__).resolve().parents[1]


def _raised_interior_box():
    box = trimesh.creation.box(extents=(20, 20, 4))
    top = np.flatnonzero(box.vertices[:, 2] == 2)
    ring = box.vertices[top, :2]
    top = top[np.argsort(np.arctan2(ring[:, 1], ring[:, 0]))]
    keep = ~np.isin(box.faces, top).all(axis=1)
    center = len(box.vertices)
    fan = np.column_stack((top, np.roll(top, -1), np.full(4, center)))
    return trimesh.Trimesh(
        vertices=np.vstack((box.vertices, [0, 0, 2.0005])),
        faces=np.vstack((box.faces[keep], fan)),
        process=False,
    )


def _close_opposing_surfaces():
    coordinates = np.array([-20, -2, 0, 2, 20], dtype=float)
    size = len(coordinates)
    plane = np.column_stack([axis.ravel() for axis in np.meshgrid(coordinates, coordinates)])
    count = len(plane)
    top = np.column_stack((plane, np.zeros(count)))
    bottom = np.column_stack((plane, np.full(count, -2)))
    top[count // 2, 2], bottom[count // 2, 2] = 0.001, 0.0005
    faces = []
    for row in range(size - 1):
        for column in range(size - 1):
            a = row * size + column
            b, c, d = a + 1, a + size + 1, a + size
            if (row, column) in ((size // 2 - 1, size // 2), (size // 2, size // 2 - 1)):
                faces.extend(((a, b, d), (b, c, d)))
            else:
                faces.extend(((a, b, c), (a, c, d)))
    faces.extend(tuple(index + count for index in reversed(face)) for face in faces[:])
    ring = [*range(size), *range(2 * size - 1, count, size),
            *range(count - 2, count - size - 1, -1), *range(count - 2 * size, 0, -size)]
    for a, b in zip(ring, ring[1:] + ring[:1]):
        faces.extend(((b, a, a + count), (b, a + count, b + count)))
    return trimesh.Trimesh(vertices=np.vstack((top, bottom)), faces=faces, process=False)


class VolumeProcessingTest(unittest.TestCase):
    def setUp(self):
        staging = TemporaryDirectory()
        self.addCleanup(staging.cleanup)
        self.directory = Path(staging.name)

    def _load(self, mesh):
        path = self.directory / 'source.stl'
        mesh.export(path)
        source = load_source(path, units='mm')
        return source, recover_exact(source, enclose(source, 2.0))

    def test_kernel_merge_of_through_hole_plate_preserves_topology(self):
        source = load_source(ROOT / 'examples' / 'example_plate_with_hole.stl', units='mm')
        probes = ((0, 0, 0), (10, 0, 0))
        recovery = recover_exact(source, enclose(source, 2.0), probes=probes)
        base = process_surface(source, recovery)
        merged = process_surface(source, recovery, mode='exact', probes=probes)
        self.assertEqual(base.metrics['processed']['faces'], 520)
        self.assertEqual(merged.metrics['processed']['faces'], 132)
        self.assertEqual(merged.metrics['processed']['shell_genera'], [1])
        self.assertEqual([r['classification'] for r in merged.metrics['probes']], ['outside', 'inside'])
        self.assertAlmostEqual(merged.metrics['symmetric_difference_mm3'], 0)
        self.assertLess(merged.metrics['surface_error']['source_to_output']['max_mm'], 1e-7)

    def test_explicit_fit_moves_only_noisy_patch_interior(self):
        source, recovery = self._load(_raised_interior_box())
        exact = process_surface(source, recovery, mode='exact')
        self.assertEqual(exact.metrics['processed']['faces'], 9)
        approximate = process_surface(source, recovery, mode='approximate',
                                      angle_deg=0.08, distance_mm=0.001,
                                      probes=((0, 0, 0), (3, 3, 2.1)))
        self.assertEqual(approximate.metrics['processed']['faces'], 6)
        self.assertEqual(approximate.metrics['approximate_planar_regions'], 1)
        self.assertEqual(approximate.metrics['protected_vertices'], 8)
        self.assertAlmostEqual(approximate.metrics['max_vertex_move_mm'], 0.0005, places=6)
        self.assertLess(approximate.metrics['surface_error']['source_to_output']['max_mm'], 0.001)
        self.assertLess(approximate.metrics['surface_error']['output_to_source']['max_mm'], 0.001)

    def test_lossy_fit_declines_warped_protected_boundary(self):
        box = trimesh.creation.box(extents=(20, 20, 4))
        top = np.flatnonzero(box.vertices[:, 2] == 2)
        box.vertices[top[0], 2] += 0.0005
        source, recovery = self._load(box)
        candidate = process_surface(source, recovery, mode='approximate',
                                    angle_deg=0.08, distance_mm=0.001)
        self.assertEqual(candidate.metrics['approximate_planar_regions'], 0)
        self.assertGreaterEqual(candidate.metrics['skipped_regions'], 1)
        self.assertGreater(candidate.metrics['processed']['faces'], 6)
        self.assertAlmostEqual(candidate.metrics['symmetric_difference_mm3'], 0)

    def test_lossy_fit_cannot_intersect_opposing_surface(self):
        source, recovery = self._load(_close_opposing_surfaces())
        self.assertTrue(source.metrics['valid'])
        with self.assertRaisesRegex(ConversionError, 'self-intersection'):
            process_surface(source, recovery, mode='approximate', angle_deg=0.06, distance_mm=0.002)

    def test_sealed_void_can_merge_exactly_but_lossy_fit_is_declined(self):
        outer = trimesh.creation.box(extents=(12, 12, 12))
        inner = trimesh.creation.box(extents=(4, 4, 4))
        inner.invert()
        source, recovery = self._load(trimesh.util.concatenate((outer, inner)))
        result = process_surface(source, recovery, mode='exact', probes=((0, 0, 0), (4, 0, 0)))
        self.assertEqual(result.metrics['processed']['shells'], 2)
        self.assertEqual(result.metrics['processed']['faces'], 12)
        self.assertEqual([r['classification'] for r in result.metrics['probes']], ['outside', 'inside'])
        with self.assertRaisesRegex(ConversionError, 'sealed internal shells'):
            process_surface(source, recovery, mode='approximate', angle_deg=0.08, distance_mm=0.001)

    def test_explicit_settings_and_bidirectional_surface_error(self):
        mesh = trimesh.creation.box(extents=(4, 4, 4))
        source, recovery = self._load(mesh)
        with self.assertRaisesRegex(ConversionError, 'explicit angle'):
            process_surface(source, recovery, mode='approximate', distance_mm=0.001)
        shifted = mesh.copy()
        shifted.apply_translation((0.25, 0, 0))
        error = measure_mesh_error(mesh, shifted, facet_limit=12)
        self.assertAlmostEqual(error['source_to_output']['max_mm'], 0.25)
        self.assertAlmostEqual(error['output_to_source']['max_mm'], 0.25)
        self.assertEqual(error['source_to_output']['sample_count'], 92)


if __name__ == '__main__':
    unittest.main()

