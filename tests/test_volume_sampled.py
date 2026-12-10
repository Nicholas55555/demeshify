"""Sampled volume diagnostics with reproducible mechanical fixtures."""
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cadquery as cq
import numpy as np
import trimesh

from flatface import ConversionError
from flatface.volume_exact import load_source
from flatface.volume_sampled import sample_volume


class SampledVolumeTest(unittest.TestCase):
    def test_sdf_reverses_contour_winding_and_keeps_volume_measures_separate(self):
        mesh = trimesh.creation.box(extents=(3, 5, 7))
        result = sample_volume(mesh, margin_mm=0.25, pitch_mm=0.5, representation="sdf",
                               test_points=((0, 0, 0),))
        self.assertEqual(result.report["status"], "diagnostics_only")
        self.assertFalse(result.report["accepted_step"])
        grid = result.report["grid"]
        self.assertEqual(grid["shape_xyz"], [10, 14, 18])
        np.testing.assert_allclose(grid["minimum_axis_clearance_mm"], [1, 1, 1])
        stages = result.report["stages"]
        self.assertAlmostEqual(stages["source"]["mesh_volume_mm3"], 105)
        self.assertAlmostEqual(stages["recovered"]["cell_volume_estimate_mm3"], 105)
        self.assertAlmostEqual(
            stages["negative"]["cell_volume_estimate_mm3"] + stages["recovered"]["cell_volume_estimate_mm3"],
            grid["cuboid_volume_mm3"],
        )
        contour = stages["contour"]
        self.assertAlmostEqual(contour["physical_volume_mm3"], abs(contour["raw_signed_volume_mm3"]))
        self.assertEqual(contour["winding_reversed"], contour["raw_signed_volume_mm3"] < 0)
        self.assertNotAlmostEqual(contour["physical_volume_mm3"], 105)
        self.assertGreater(result.contour.volume, 0)
        self.assertTrue(result.contour.is_watertight)
        self.assertTrue(result.contour.is_winding_consistent)
        self.assertEqual(result.report["test_points"][0]["contour"], "inside")
        self.assertEqual(contour["sampled_distances"]["source_to_contour"]["count"], 1024)

    def test_artifacts_preserve_all_three_fields_and_refuse_overwrite(self):
        mesh = trimesh.creation.box(extents=(2, 4, 6))
        result = sample_volume(mesh, margin_mm=1, pitch_mm=0.5, representation="sdf")
        with TemporaryDirectory() as temp:
            fields = Path(temp) / "fields.npz"
            contour = Path(temp) / "contour.stl"
            result.save_fields(fields)
            result.save_contour(contour)
            with np.load(fields) as archive:
                np.testing.assert_array_equal(archive["source_occupied"], ~archive["negative_occupied"])
                np.testing.assert_array_equal(archive["source_occupied"], archive["recovered_occupied"])
                np.testing.assert_array_equal(archive["source_sdf_mm"], -archive["negative_sdf_mm"])
                np.testing.assert_array_equal(archive["source_sdf_mm"], archive["recovered_sdf_mm"])
            output = trimesh.load_mesh(contour, file_type="stl")
            self.assertAlmostEqual(output.volume, result.contour.volume)
            for save, path in ((result.save_fields, fields), (result.save_contour, contour)):
                previous = path.read_bytes()
                with self.assertRaises(FileExistsError):
                    save(path)
                self.assertEqual(path.read_bytes(), previous)

    def test_two_through_holes_stay_connected_to_the_exterior(self):
        part = (cq.Workplane("XY").box(12, 8, 4).faces(">Z").workplane()
                .pushPoints([(-2.5, 0), (2.5, 0)]).hole(2.2))
        with TemporaryDirectory() as temp:
            source = self._cad_source(temp, part)
            for method in ("occupancy", "sdf"):
                with self.subTest(method=method):
                    result = sample_volume(source, margin_mm=1, pitch_mm=0.5, representation=method,
                                           test_points=((-2.5, 0, 0), (2.5, 0, 0), (0, 0, 0)))
                    self.assertEqual(result.report["status"], "diagnostics_only")
                    self.assertEqual(result.report["stages"]["contour"]["outer_shell_genera"], [2])
                    self.assertEqual(result.report["stages"]["negative"]["components"], 1)
                    self.assertEqual(
                        [(probe["contour"], probe["negative_component"]) for probe in result.report["test_points"]],
                        [("outside", "exterior"), ("outside", "exterior"), ("inside", None)],
                    )

    def test_blind_recess_is_open_to_exterior_but_leaves_material_underneath(self):
        part = cq.Workplane("XY").box(12, 8, 4).faces(">Z").workplane().hole(2.2, depth=1.5)
        with TemporaryDirectory() as temp:
            source = self._cad_source(temp, part)
            result = sample_volume(source, margin_mm=1, pitch_mm=0.25,
                                   test_points=((0, 0, 1.5), (0, 0, 0)))
        self.assertEqual(result.report["status"], "diagnostics_only")
        self.assertEqual(
            [(probe["contour"], probe["negative_component"]) for probe in result.report["test_points"]],
            [("outside", "exterior"), ("inside", None)])

    def test_rotated_translated_box_samples_and_contours_in_world_coordinates(self):
        center = (111, -19, 11)
        mesh = trimesh.creation.box(extents=(8, 5, 3))
        mesh.apply_transform(trimesh.transformations.rotation_matrix(math.radians(25), (0, 0, 1)))
        mesh.apply_translation(center)
        for method in ("occupancy", "sdf"):
            with self.subTest(method=method):
                result = sample_volume(mesh, margin_mm=1, pitch_mm=0.35, representation=method,
                                       test_points=(center,))
                self.assertEqual(result.report["status"], "diagnostics_only")
                self.assertEqual(result.report["test_points"][0]["contour"], "inside")
                np.testing.assert_allclose(result.contour.bounds.mean(axis=0), center, atol=0.35)

    def test_contour_stl_preserves_precision_far_from_origin(self):
        mesh = trimesh.creation.box(extents=(20, 5, 7))
        mesh.apply_translation((1e8, 0, 0))
        result = sample_volume(mesh, margin_mm=1, pitch_mm=0.5, representation="sdf")
        with TemporaryDirectory() as temp:
            stl = Path(temp) / "contour.stl"
            result.save_contour(stl)
            output = trimesh.load_mesh(stl, file_type="stl")
        self.assertEqual(len(output.faces), len(result.contour.faces))
        self.assertTrue(output.is_watertight)
        self.assertTrue(output.is_winding_consistent)
        self.assertTrue(np.all(output.area_faces > 0))
        self.assertAlmostEqual(output.volume, result.report["stages"]["contour"]["physical_volume_mm3"])

    def test_sealed_cavity_remains_a_disconnected_negative(self):
        outer = trimesh.creation.box(extents=(10, 8, 6))
        inner = trimesh.creation.box(extents=(4, 3, 2))
        inner.invert()
        mesh = trimesh.util.concatenate([outer, inner])
        with TemporaryDirectory() as temp:
            stl = Path(temp) / "sealed.stl"
            mesh.export(stl)
            source = load_source(stl)
            for method in ("occupancy", "sdf"):
                with self.subTest(method=method):
                    result = sample_volume(source, margin_mm=1, pitch_mm=0.5, representation=method,
                                           test_points=((0, 0, 0), (4, 0, 0)))
                    self.assertEqual(result.report["status"], "diagnostics_only")
                    stages = result.report["stages"]
                    self.assertEqual(stages["negative"]["components"], 2)
                    self.assertEqual(stages["negative"]["sealed_cavities"], 1)
                    self.assertEqual(stages["negative"]["sealed_cavity_cell_counts"], [192])
                    self.assertEqual(stages["contour"]["sealed_cavities"], 1)
                    self.assertEqual(stages["contour"]["shells"], 2)
                    self.assertEqual(result.report["test_points"][0]["negative_component"], "sealed")
                    self.assertEqual(result.report["test_points"][1]["recovered"], "inside")

    def test_coarse_grid_loses_1_2_mm_hole_and_is_rejected(self):
        part = cq.Workplane("XY").box(12, 8, 4).faces(">Z").workplane().hole(1.2)
        with TemporaryDirectory() as temp:
            source = self._cad_source(temp, part)
            for method in ("occupancy", "sdf"):
                with self.subTest(method=method):
                    coarse = sample_volume(source, margin_mm=1, pitch_mm=1, representation=method,
                                           test_points=((0, 0, 0),))
                    fine = sample_volume(source, margin_mm=1, pitch_mm=0.5, representation=method,
                                         test_points=((0, 0, 0),))
                    self.assertEqual(coarse.report["status"], "rejected")
                    self.assertFalse(coarse.report["accepted_step"])
                    self.assertEqual(coarse.report["stages"]["source"]["outer_shell_genera"], [1])
                    self.assertEqual(coarse.report["stages"]["contour"]["outer_shell_genera"], [0])
                    self.assertEqual(coarse.report["test_points"][0]["recovered"], "inside")
                    self.assertEqual(fine.report["status"], "diagnostics_only")
                    self.assertEqual(fine.report["test_points"][0]["contour"], "outside")

    def test_grid_caps_and_ambiguous_input_are_rejected_before_sampling(self):
        mesh = trimesh.creation.box()
        with self.assertRaisesRegex(ConversionError, "point budget|above"):
            sample_volume(mesh, margin_mm=1, pitch_mm=0.01, max_grid_points=10000)
        with self.assertRaisesRegex(ConversionError, "pitch"):
            sample_volume(mesh, margin_mm=1, pitch_mm=float("nan"))
        with self.assertRaisesRegex(ConversionError, "margin"):
            sample_volume(mesh, margin_mm=0, pitch_mm=0.5)
        with self.assertRaisesRegex(ConversionError, "representable"):
            sample_volume(mesh, margin_mm=1, pitch_mm=1e104)
        not_closed = trimesh.Trimesh(vertices=mesh.vertices, faces=mesh.faces[1:], process=False)
        with self.assertRaisesRegex(ConversionError, "closed manifold"):
            sample_volume(not_closed, margin_mm=1, pitch_mm=0.5)
        separate = mesh.copy()
        separate.apply_translation((2, 0, 0))
        with self.assertRaisesRegex(ConversionError, "one solid"):
            sample_volume(trimesh.util.concatenate([mesh, separate]), margin_mm=1, pitch_mm=0.5)

    @staticmethod
    def _cad_source(temp, part):
        stl = Path(temp) / "sample.stl"
        cq.exporters.export(part, str(stl), tolerance=0.1, angularTolerance=0.25)
        return load_source(stl)
