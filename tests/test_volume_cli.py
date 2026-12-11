"""Exercise the research CLI and its independent worker on local artifacts."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[1]


class VolumeCLITest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / 'box café.stl'
        trimesh.creation.box(extents=(3, 5, 7)).export(self.source)
        self.source_bytes = self.source.read_bytes()
        self.output = self.root / 'results 機械'

    def invoke(self, *options):
        return subprocess.run(
            [sys.executable, '-m', 'flatface.volume', str(self.source), '--units', 'mm',
             '--output-dir', str(self.output), *options],
            cwd=ROOT, capture_output=True, timeout=30,
        )

    def report(self):
        return json.loads((self.output / 'report.json').read_text(encoding='utf-8'))

    def test_exact_default_saves_checked_artifacts_without_overwriting(self):
        process = self.invoke('--probe', '0', '0', '0')
        self.assertEqual(process.returncode, 0, process.stderr)
        report = self.report()
        self.assertEqual(report['status'], 'accepted')
        self.assertEqual(report['accepted_step'], 'recovered.step')
        self.assertEqual(report['stages']['comparison']['topology']['faces'], 12)
        self.assertEqual(report['stages']['negative_and_refill']['probes'][0]['negative'], 'outside')
        self.assertEqual(report['source']['sha256'], hashlib.sha256(self.source_bytes).hexdigest())
        for artifact in ('source-faceted', 'negative-mold', 'recovered'):
            item = report['artifacts'][artifact]
            payload = (self.output / item['path']).read_bytes()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), item['sha256'])
        previous_report = (self.output / 'report.json').read_bytes()
        self.assertEqual(self.invoke('--surface', 'exact').returncode, 2)
        self.assertEqual(previous_report, (self.output / 'report.json').read_bytes())
        self.assertEqual(self.source.read_bytes(), self.source_bytes)

    def test_sampled_saves_fields_and_never_accepts_step(self):
        process = self.invoke('--method', 'sdf', '--pitch-mm', '0.5', '--probe', '0', '0', '0')
        self.assertEqual(process.returncode, 0, process.stderr)
        report = self.report()
        self.assertEqual(report['status'], 'diagnostics_only')
        self.assertIsNone(report['accepted_step'])
        self.assertFalse(list(self.output.glob('*.step')))
        self.assertFalse(list(self.output.glob('*.incomplete')))
        with np.load(self.output / 'volume-fields.npz') as fields:
            np.testing.assert_array_equal(fields['negative_occupied'], ~fields['recovered_occupied'])
            np.testing.assert_array_equal(fields['negative_sdf_mm'], -fields['source_sdf_mm'])

    def test_face_limit_and_watchdog_never_publish_accepted_step(self):
        for limit, value, error in (
            ('--max-faces', '10', 'face cap'),
            ('--timeout-seconds', '0.01', 'timeout'),
        ):
            with self.subTest(limit=limit):
                self.output = self.root / limit.removeprefix('--')
                self.assertEqual(self.invoke(limit, value).returncode, 2)
                report = self.report()
                self.assertEqual(report['status'], 'rejected')
                self.assertIn(error, report['error'])
                self.assertIsNone(report['accepted_step'])
                self.assertFalse(list(self.output.glob('*.step')))
        self.assertEqual(self.source.read_bytes(), self.source_bytes)


if __name__ == '__main__':
    unittest.main()

