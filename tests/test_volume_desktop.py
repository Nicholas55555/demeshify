"""Verify the frozen worker's desktop data contract without a display."""

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import trimesh

from flatface.volume import run_desktop_volume
from flatface_volume_runtime import finalize_desktop_volume


class VolumeDesktopTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source = root / 'box é.stl'
        trimesh.creation.box(extents=(4, 4, 4)).export(self.source)
        self.source_bytes = self.source.read_bytes()
        self.staging = root / 'worker staging'
        self.staging.mkdir()
        self.directory = root / 'saved diagnostics'
        self.directory.mkdir()
        self.request_path = self.staging / 'job.json'

    def run_volume(self, *, analyze=False, **options):
        request = {
            'source': str(self.source),
            'analyze': analyze,
            'volume_directory': str(self.directory),
            'volume': {'units': 'mm', **options},
        }
        code = run_desktop_volume(self.request_path, request)
        report = json.loads((self.staging / 'result.json').read_text(encoding='utf-8'))['report']
        self.assertEqual(report, json.loads((self.directory / 'report.json').read_text(encoding='utf-8')))
        self.assertTrue((self.directory / 'validation.txt').is_file())
        self.assertEqual(self.source_bytes, self.source.read_bytes())
        return code, report

    def test_analysis_reports_face_cap_without_geometry_publication(self):
        code, report = self.run_volume(analyze=True, max_faces=10)
        self.assertEqual((code, report['status']), (0, 'analysis_complete'))
        self.assertIsNone(report['accepted_step'])
        analysis = report['stages']['analysis']
        self.assertTrue(analysis['over_face_cap'])
        self.assertEqual(analysis['projected_face_upper_bound'], 12)
        self.assertGreater(analysis['estimated_working_set_bytes'], 0)
        self.assertFalse(list(self.directory.glob('*.step')))
        self.assertFalse((self.staging / 'result.step').exists())

    def test_exact_build_stages_the_same_verified_step_as_saved_diagnostics(self):
        code, report = self.run_volume(surface='exact')
        self.assertEqual((code, report['status']), (0, 'accepted'))
        self.assertEqual(report['stages']['negative_and_refill']['positive']['faces'], 12)
        self.assertEqual(report['stages']['comparison']['topology']['faces'], 6)
        for artifact in ('source-faceted.step', 'negative-mold.step', 'recovered.step'):
            self.assertTrue((self.directory / artifact).is_file())
        accepted = self.directory / report['accepted_step']
        self.assertEqual(accepted.read_bytes(), (self.staging / 'result.step').read_bytes())
        stopped = finalize_desktop_volume(
            self.directory, self.source, {'method': 'exact', 'units': 'mm'},
            stopped_reason='Worker exceeded its memory budget.',
            process_metrics={'parent_observed_peak_bytes': 3072},
        )
        self.assertEqual(stopped['status'], 'rejected')
        self.assertIsNone(stopped['accepted_step'])
        self.assertTrue(accepted.is_file())

    def test_sampled_build_persists_fields_without_a_publishable_step(self):
        code, report = self.run_volume(method='sdf', pitch_mm=1)
        self.assertEqual((code, report['status']), (0, 'diagnostics_only'))
        self.assertIsNone(report['accepted_step'])
        self.assertFalse(list(self.directory.glob('*.step')))
        self.assertFalse((self.staging / 'result.step').exists())
        with np.load(self.directory / 'volume-fields.npz') as bundle:
            np.testing.assert_array_equal(bundle['negative_occupied'], ~bundle['recovered_occupied'])
        self.assertTrue(report['stages']['sampled_negative_and_refill']['grid']['points'])

    def test_over_budget_run_preserves_rejection_before_sewing(self):
        code, report = self.run_volume(memory_mib=1)
        self.assertEqual((code, report['status']), (2, 'rejected'))
        self.assertIn('before CAD construction', report['error'])
        self.assertNotIn('source', report['stages'])
        self.assertIsNone(report['accepted_step'])
        self.assertFalse((self.staging / 'result.step').exists())


if __name__ == '__main__':
    unittest.main()
