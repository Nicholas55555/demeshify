"""Run from project root: python -m unittest discover -s tests -v"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cadquery as cq
import numpy as np
import trimesh
from flatface import ConversionError, Options, convert, inspect
from flatface_files import _publication_lock, filesystem_path, output_snapshot, publish_step
from OCP.IFSelect import IFSelect_RetDone, IFSelect_RetError


class ConverterTest(unittest.TestCase):
    def test_box_converts_to_six_planar_faces(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'cube.stl'
            dst = Path(td) / 'cube.step'
            trimesh.creation.box(extents=[40, 25, 12]).export(src)
            stats = inspect(src)
            self.assertEqual(stats.input_triangles, 12)
            self.assertEqual(stats.output_cad_faces, 6)
            self.assertFalse(dst.exists())
            result = convert(src, dst)
            self.assertTrue(result.output_valid)
            self.assertLess(result.volume_change_percent, 0.0001)
            self.assertTrue(dst.with_suffix('.report.json').exists())
            solid = cq.importers.importStep(str(dst)).solids().val()
            self.assertEqual(len(solid.Faces()), 6)
            self.assertTrue(solid.isValid())

    def test_circular_hole_is_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'plate.stl'
            dst = Path(td) / 'plate.step'
            part = cq.Workplane('XY').box(50, 30, 10).faces('>Z').workplane().hole(9)
            cq.exporters.export(part, str(src), tolerance=0.1, angularTolerance=0.1)
            stats = inspect(src)
            self.assertLess(stats.output_cad_faces, stats.input_triangles)
            report = convert(src, dst)
            solid = cq.importers.importStep(str(dst)).solids().val()
            self.assertTrue(solid.isValid())
            self.assertAlmostEqual(solid.Volume(), part.val().Volume(), delta=2.0)
            self.assertLess(report.volume_change_percent, 0.001)

    def test_organic_sphere_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'sphere.stl'
            dst = Path(td) / 'sphere.step'
            trimesh.creation.icosphere(subdivisions=3).export(src)
            with self.assertRaises(ConversionError):
                convert(src, dst)
            self.assertFalse(dst.exists())

    def test_brep_safety_cap_is_enforced(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'plate.stl'
            dst = Path(td) / 'plate.step'
            part = cq.Workplane('XY').box(50, 30, 10).faces('>Z').workplane().hole(9)
            cq.exporters.export(part, str(src), tolerance=0.1, angularTolerance=0.1)
            with self.assertRaises(ConversionError):
                convert(src, dst, Options(max_faces=20))
            self.assertFalse(dst.exists())
            stats = inspect(src, Options(max_faces=20), allow_over_cap=True)
            self.assertTrue(stats.over_face_cap)
            self.assertGreater(stats.output_cad_faces, 20)

    def test_invalid_settings_stop_before_loading(self):
        for options in (
            Options(units_to_mm=0),
            Options(units_to_mm=float('nan')),
            Options(plane_tolerance_mm=-0.01),
            Options(angle_deg=float('inf')),
            Options(max_volume_change_percent=float('nan')),
        ):
            with self.subTest(options=options), self.assertRaises(ConversionError):
                inspect('missing.stl', options)

    def test_malformed_open_nonmanifold_and_disconnected_stls_are_rejected(self):
        box = trimesh.creation.box(extents=[12, 8, 4])
        separate = box.copy()
        separate.apply_translation((30, 0, 0))
        touching = box.copy()
        touching.apply_translation((12, 8, 4))
        variants = (
            ('malformed', b'this is not an STL', 'usable STL'),
            ('open', trimesh.Trimesh(box.vertices, box.faces[:-1], process=False), 'not watertight'),
            ('nonmanifold', trimesh.Trimesh(box.vertices, np.vstack((box.faces, box.faces[0])),
                                           process=False), 'non-manifold'),
            ('separate', trimesh.util.concatenate([box, separate]), 'disconnected'),
            ('point-touching', trimesh.util.concatenate([box, touching]), 'disconnected'),
        )
        with tempfile.TemporaryDirectory() as td:
            for name, fixture, expected in variants:
                with self.subTest(name=name):
                    src = Path(td) / f'{name}.stl'
                    dst = src.with_suffix('.step')
                    if isinstance(fixture, bytes):
                        src.write_bytes(fixture)
                    else:
                        fixture.export(src)
                    original = src.read_bytes()
                    with self.assertRaisesRegex(ConversionError, expected):
                        convert(src, dst)
                    self.assertFalse(dst.exists())
                    self.assertFalse(dst.with_suffix('.report.json').exists())
                    self.assertEqual(src.read_bytes(), original)

    def test_thin_wall_keeps_its_inner_loop_and_volume(self):
        part = cq.Workplane('XY').rect(12, 8).rect(11.98, 7.98).extrude(2)
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / 'tube.stl', Path(td) / 'tube.step'
            cq.exporters.export(part, str(src))
            strict = Options(angle_deg=0.01, plane_tolerance_mm=0.00002)
            result = convert(src, dst, strict)
            solid = cq.importers.importStep(str(dst)).solids().val()
            self.assertTrue(solid.isValid())
            self.assertEqual(len(solid.Faces()), 10)
            self.assertFalse(solid.isInside((0, 0, 1)))
            self.assertTrue(solid.isInside((5.995, 0, 1)))
            self.assertAlmostEqual(solid.Volume(), part.val().Volume(), delta=0.001)
            self.assertLessEqual(result.max_vertex_move_mm, strict.plane_tolerance_mm)

    def test_fillet_stays_faceted_and_corner_remains_open(self):
        part = cq.Workplane('XY').box(20, 12, 4).edges('|Z').fillet(1)
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / 'fillet.stl', Path(td) / 'fillet.step'
            cq.exporters.export(part, str(src), tolerance=0.05, angularTolerance=0.15)
            result = convert(src, dst, Options(angle_deg=0.01, plane_tolerance_mm=0.00002))
            solid = cq.importers.importStep(str(dst)).solids().val()
            self.assertTrue(solid.isValid())
            self.assertGreater(len(solid.Faces()), 10)
            self.assertLess(result.output_cad_faces, result.input_triangles)
            self.assertFalse(solid.isInside((9.9, 5.9, 0)))
            self.assertTrue(solid.isInside((9.0, 5.0, 0)))
            self.assertAlmostEqual(solid.Volume(), part.val().Volume(), delta=0.2)

    def test_sloped_coplanar_face_merges(self):
        part = cq.Workplane('XZ').polyline([(-8, 0), (8, 0), (8, 3), (-8, 7)]).close().extrude(8)
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / 'slope.stl', Path(td) / 'slope.step'
            cq.exporters.export(part, str(src))
            result = convert(src, dst, Options(angle_deg=0.01, plane_tolerance_mm=0.00002))
            self.assertEqual(result.output_cad_faces, 6)
            self.assertEqual(result.exact_planar_regions, 6)
            self.assertEqual(result.approximate_planar_regions, 0)

    def test_noisy_plane_reports_bounded_approximation(self):
        mesh = trimesh.creation.box(extents=[30, 20, 10])
        corner = np.flatnonzero(np.all(mesh.vertices > 0, axis=1))[0]
        mesh.vertices[corner, 2] += 0.0002
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / 'noisy.stl', Path(td) / 'noisy.step'
            mesh.export(src)
            loose = Options()
            strict = Options(angle_deg=0.01, plane_tolerance_mm=0.00002)
            result = convert(src, dst, loose)
            self.assertEqual(result.output_cad_faces, 6)
            self.assertGreater(result.approximate_planar_regions, 0)
            self.assertGreater(result.max_vertex_move_mm, strict.plane_tolerance_mm)
            self.assertLessEqual(result.max_plane_residual_mm, loose.plane_tolerance_mm)
            self.assertLessEqual(result.max_vertex_move_mm, loose.plane_tolerance_mm)
            stats = inspect(src, strict)
            self.assertGreater(stats.output_cad_faces, result.output_cad_faces)
            self.assertLessEqual(stats.max_vertex_move_mm, strict.plane_tolerance_mm)

    def test_long_unicode_paths_and_units(self):
        with tempfile.TemporaryDirectory() as td:
            folder = (Path(td) / ('工程設計 résumé ' * 5).strip() / ('mechanical parts ' * 5).strip()
                      / ('tolerance data ' * 6).strip())
            src, dst = folder / '尺寸.stl', folder / 'résultat étape.step'
            self.assertGreater(len(str(dst)), 260)
            filesystem_path(folder).mkdir(parents=True)
            trimesh.creation.box(extents=[2, 3, 4]).export(filesystem_path(src), file_type='stl')
            result = convert(src, dst, Options(units_to_mm=25.4))
            self.assertTrue(filesystem_path(dst).is_file())
            self.assertAlmostEqual(result.output_volume_mm3, 24 * 25.4**3, places=5)
            report = json.loads(filesystem_path(dst.with_suffix('.report.json')).read_text(encoding='utf-8'))
            self.assertEqual(report['output_file'], str(dst))

    def test_cannot_use_source_as_step_or_report(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'source.stl'
            trimesh.creation.box().export(src)
            original = src.read_bytes()
            alias = Path(td) / 'alias.report.json'
            os.link(src, alias)
            for dst in (src, alias.with_name('alias.step')):
                with self.subTest(dst=dst), self.assertRaisesRegex(ConversionError, 'differ from the source'):
                    convert(src, dst)
            self.assertEqual(src.read_bytes(), original)

    def test_failed_step_write_does_not_replace_previous_output(self):
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / 'box.stl', Path(td) / 'box.step'
            sidecar = dst.with_suffix('.report.json')
            trimesh.creation.box().export(src)
            dst.write_bytes(b'old STEP')
            sidecar.write_bytes(b'old report')

            def fail_write(stream):
                stream.write(b'incomplete STEP')
                return IFSelect_RetError

            with patch('flatface.converter.STEPControl_Writer') as factory:
                writer = factory.return_value
                writer.Transfer.return_value = IFSelect_RetDone
                writer.WriteStream.side_effect = fail_write
                with self.assertRaisesRegex(ConversionError, 'STEP export failed'):
                    convert(src, dst)
            self.assertEqual(dst.read_bytes(), b'old STEP')
            self.assertEqual(sidecar.read_bytes(), b'old report')
            self.assertCountEqual(Path(td).iterdir(), [src, dst, sidecar])

    def test_failed_final_rename_restores_previous_report(self):
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / 'box.stl', Path(td) / 'box.step'
            sidecar = dst.with_suffix('.report.json')
            trimesh.creation.box().export(src)
            dst.write_bytes(b'old STEP')
            sidecar.write_bytes(b'old report')
            replace = os.replace

            def block_step_replacement(staged, target):
                if target == dst:
                    raise PermissionError('simulated file in use')
                replace(staged, target)

            with patch('flatface_files.os.replace', side_effect=block_step_replacement):
                with self.assertRaisesRegex(PermissionError, 'file in use'):
                    convert(src, dst)
            self.assertEqual(dst.read_bytes(), b'old STEP')
            self.assertEqual(sidecar.read_bytes(), b'old report')
            self.assertCountEqual(Path(td).iterdir(), [src, dst, sidecar])

    def test_concurrent_publication_cannot_replace_an_authorized_output(self):
        with tempfile.TemporaryDirectory() as td:
            src, dst = Path(td) / 'box.stl', Path(td) / 'box.step'
            sidecar = dst.with_suffix('.report.json')
            staged = Path(td) / 'validated.step'
            src.write_bytes(b'STL')
            dst.write_bytes(b'old STEP')
            sidecar.write_bytes(b'old report')
            staged.write_bytes(b'new STEP')
            previous = output_snapshot(dst)
            with _publication_lock(Path(td), sidecar):
                with self.assertRaisesRegex(FileExistsError, 'Another conversion'):
                    publish_step(src, staged, dst, {}, expected_outputs=previous)
            self.assertEqual(dst.read_bytes(), b'old STEP')
            self.assertEqual(sidecar.read_bytes(), b'old report')
            publish_step(src, staged, dst, {}, expected_outputs=previous)
            self.assertEqual(dst.read_bytes(), b'new STEP')
            self.assertEqual(json.loads(sidecar.read_text())['output_file'], str(dst))


if __name__ == '__main__':
    unittest.main()
