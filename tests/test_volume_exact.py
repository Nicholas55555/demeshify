"""Regressions for the independent volume-first exact experiment."""

import tempfile
import unittest
from pathlib import Path

import cadquery as cq
import numpy as np
import trimesh

from flatface import ConversionError
from flatface.volume_exact import (
    checked_step_bytes, classify, enclose, load_source, recover_exact,
)


class ExactVolumeTest(unittest.TestCase):
    def test_box_recovery_honors_units_and_keeps_facets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'référence in inches.stl'
            mesh = trimesh.creation.box(extents=[2, 3, 4])
            mesh.invert()
            path.write_bytes(mesh.export(file_type='stl'))
            original = path.read_bytes()

            source = load_source(path, units='in')
            cuboid = enclose(source, 5.0)
            recovery = recover_exact(source, cuboid, probes=((0, 0, 0), (28, 0, 0)))

            self.assertTrue(source.metrics['global_winding_reversed'])
            self.assertAlmostEqual(source.metrics['mesh_volume_mm3'], 24 * 25.4**3)
            np.testing.assert_allclose(cuboid.bounds, source.bounds + [[-5] * 3, [5] * 3])
            self.assertAlmostEqual(cuboid.metrics['minimum_clearance_mm'], 5.0)
            self.assertEqual(recovery.metrics['positive']['faces'], 12)
            self.assertEqual(recovery.metrics['positive']['edges'], 18)
            self.assertLess(recovery.metrics['symmetric_difference_mm3'], 1e-7)
            self.assertEqual([probe['negative'] for probe in recovery.metrics['probes']], ['outside', 'inside'])
            self.assertEqual(path.read_bytes(), original)
            self.assertIn(b'MANIFOLD_SOLID_BREP', checked_step_bytes(recovery.positive))

    def test_two_through_holes_are_negative_material_and_survive_refill(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'two-hole plate.stl'
            plate = (cq.Workplane('XY').box(20, 20, 4).faces('>Z').workplane()
                     .pushPoints([(-5, 0), (5, 0)]).hole(5))
            cq.exporters.export(plate, str(path), tolerance=0.1, angularTolerance=0.1)
            source = load_source(path)
            cuboid = enclose(source, 5)
            probes = ((-5, 0, 0), (5, 0, 0), (0, 0, 0))
            recovery = recover_exact(source, cuboid, probes=probes)

            self.assertEqual(source.metrics['shell_genera'], [2])
            self.assertEqual(recovery.metrics['positive']['shell_genera'], [2])
            self.assertEqual(recovery.metrics['positive']['faces'], source.metrics['input_triangles'])
            self.assertAlmostEqual(recovery.metrics['negative_volume_balance_error_mm3'], 0.0, places=6)
            self.assertAlmostEqual(recovery.metrics['positive_volume_error_mm3'], 0.0, places=6)
            self.assertLess(recovery.metrics['symmetric_difference_mm3'], 1e-7)
            self.assertEqual([probe['negative'] for probe in recovery.metrics['probes']],
                             ['inside', 'inside', 'outside'])
            self.assertEqual([probe['positive'] for probe in recovery.metrics['probes']],
                             ['outside', 'outside', 'inside'])

    def test_blind_recess_and_sealed_void_remain_distinct(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'blind-and-sealed.stl'
            outside = cq.Workplane('XY').box(20, 20, 8)
            void = cq.Workplane('XY').box(3, 4, 2).translate((-5, 0, 0))
            part = outside.cut(void).faces('>Z').workplane().center(5, 0).hole(4, depth=3)
            cq.exporters.export(part, str(path), tolerance=0.1, angularTolerance=0.2)
            source = load_source(path)
            cuboid = enclose(source, 5)
            probes = ((-5, 0, 0), (5, 0, 3), (5, 0, -2), (0, 0, 0))
            recovery = recover_exact(source, cuboid, probes=probes)

            self.assertEqual(source.metrics['sealed_cavities'], 1)
            self.assertEqual(recovery.metrics['negative']['solids'], 2)
            self.assertEqual(recovery.metrics['positive']['shell_genera'], [0, 0])
            self.assertEqual([probe['negative'] for probe in recovery.metrics['probes']],
                             ['inside', 'inside', 'outside', 'outside'])
            self.assertEqual([probe['positive'] for probe in recovery.metrics['probes']],
                             ['outside', 'outside', 'inside', 'inside'])
            self.assertIn(b'BREP_WITH_VOIDS', checked_step_bytes(recovery.positive))
            self.assertIn(b'MANIFOLD_SOLID_BREP', checked_step_bytes(recovery.mold))

    def test_rotated_box_has_strict_clearance_and_unchanged_topology(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'rotated.stl'
            box = trimesh.creation.box(extents=[20, 12, 4])
            box.apply_transform(trimesh.transformations.rotation_matrix(np.radians(25), (1, 1, 1)))
            box.apply_translation((100, -50, 70))
            box.export(path)
            source = load_source(path)
            cuboid = enclose(source, 0.25)
            recovery = recover_exact(source, cuboid, probes=((100, -50, 70),))
            self.assertAlmostEqual(cuboid.metrics['minimum_clearance_mm'], 0.25)
            self.assertEqual(recovery.metrics['positive']['faces'], 12)
            self.assertEqual(classify(recovery.positive, (100, -50, 70)), 'inside')
            self.assertIn(b'MANIFOLD_SOLID_BREP', checked_step_bytes(recovery.positive))

    def test_disconnected_open_and_inconsistently_oriented_cavities_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'bad.stl'
            box = trimesh.creation.box(extents=[20, 20, 20])
            separate = trimesh.creation.box()
            separate.apply_translation((20, 0, 0))
            outside_with_open_face = trimesh.Trimesh(box.vertices, box.faces[1:], process=False)

            for fixture, reason in (
                (trimesh.util.concatenate((box, separate)), 'Disconnected bodies'),
                (outside_with_open_face, 'watertight'),
                (trimesh.util.concatenate((box, trimesh.creation.box())), 'wind oppositely'),
            ):
                with self.subTest(reason=reason):
                    fixture.export(path)
                    with self.assertRaisesRegex(ConversionError, reason):
                        load_source(path)

    def test_cavity_intersecting_a_through_hole_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'interference.stl'
            plate = cq.Workplane('XY').box(20, 20, 6).faces('>Z').workplane().hole(5)
            cq.exporters.export(plate, str(path), tolerance=0.1, angularTolerance=0.3)
            mesh = trimesh.load_mesh(path)
            cavity = trimesh.creation.box(extents=[7, 2, 2])
            cavity.apply_translation((-3, 0, 0))
            cavity.invert()
            trimesh.util.concatenate((mesh, cavity)).export(path)
            with self.assertRaisesRegex(ConversionError, 'self-intersections|invalid or incomplete|outside or touches'):
                load_source(path)

    def test_invalid_clearance_probe_and_triangle_limit_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'box.stl'
            trimesh.creation.box(extents=[8, 10, 12]).export(path)
            with self.assertRaisesRegex(ConversionError, 'triangles exceeds safety limit'):
                load_source(path, max_triangles=11)
            source = load_source(path)
            for margin in (0, -1, 1e-8, float('inf'), float('nan')):
                with self.subTest(margin=margin), self.assertRaisesRegex(ConversionError, 'margin'):
                    enclose(source, margin)
            cuboid = enclose(source, 1)
            with self.assertRaisesRegex(ConversionError, 'source boundary'):
                recover_exact(source, cuboid, probes=((4, 0, 0),))
            with self.assertRaisesRegex(ConversionError, 'strictly inside'):
                recover_exact(source, cuboid, probes=((0, 0, 8),))

