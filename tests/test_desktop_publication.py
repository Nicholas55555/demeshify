"""Regression cases for committing a checked desktop result."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from flatface_files import output_snapshot, publish_step
from flatface_volume_runtime import (finalize_desktop_volume, publish_desktop_volume,
                                     write_volume_json, write_volume_summary)


class DesktopPublicationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.diagnostics = self.directory / 'diagnostics'
        self.diagnostics.mkdir()
        self.source = self.directory / 'part.stl'
        self.source.write_bytes(b'source STL')
        self.staged = self.directory / 'staged.step'
        self.staged.write_bytes(b'validated STEP')
        self.target = self.directory / 'part.step'
        self.target.write_bytes(b'prior STEP')
        self.sidecar = self.target.with_suffix('.report.json')
        self.sidecar.write_bytes(b'prior report')
        self.worker_report = {
            'method': 'exact',
            'status': 'accepted',
            'source': {'sha256': hashlib.sha256(self.source.read_bytes()).hexdigest()},
            'artifacts': {
                'result': {'path': 'result.step', 'sha256': hashlib.sha256(self.staged.read_bytes()).hexdigest()}
            },
            'accepted_step': 'result.step',
        }

    def read_report(self):
        return json.loads((self.diagnostics / 'report.json').read_text(encoding='utf-8'))

    def pending_report(self):
        return finalize_desktop_volume(self.diagnostics, self.source, {'method': 'exact'},
                                       worker_report=self.worker_report,
                                       publication_destination=self.target)

    def publish(self, report, snapshot):
        return publish_desktop_volume(self.diagnostics, self.source, self.staged, self.target, report,
                                      expected_outputs=snapshot)

    def test_worker_envelope_drives_publication_over_editable_report(self):
        write_volume_json(self.diagnostics / 'report.json', {'status': 'rejected', 'error': 'edited'})
        report = self.pending_report()
        self.assertEqual(report['status'], 'accepted')
        self.assertEqual(self.read_report()['publication']['status'], 'pending')
        published = self.publish(report, output_snapshot(self.target))
        self.assertEqual(self.target.read_bytes(), b'validated STEP')
        self.assertEqual(published['publication']['status'], 'published')
        self.assertEqual(self.read_report(), published)
        sidecar = json.loads(self.sidecar.read_text(encoding='utf-8'))
        self.assertEqual(sidecar['publication'], published['publication'])
        self.assertEqual(sidecar['output_file'], str(self.target))

    def test_staged_and_source_content_are_rechecked_before_publication(self):
        for path, label in ((self.staged, 'staged STEP'), (self.source, 'source STL')):
            with self.subTest(label=label):
                original = path.read_bytes()
                path.write_bytes(b'changed after the worker finished')
                try:
                    with self.assertRaisesRegex(ValueError, f'{label} changed after validation'):
                        self.publish(self.pending_report(), output_snapshot(self.target))
                finally:
                    path.write_bytes(original)
                failed = self.read_report()
                self.assertEqual(failed['accepted_step'], 'result.step')
                self.assertEqual(failed['publication']['status'], 'failed')
                self.assertIn(label, failed['publication']['error'])
                self.assertEqual(self.target.read_bytes(), b'prior STEP')
                self.assertEqual(self.sidecar.read_bytes(), b'prior report')

    def test_changed_destination_has_an_explicit_failed_save_outcome(self):
        snapshot = output_snapshot(self.target)
        self.target.write_bytes(b'external edited STEP')
        with self.assertRaisesRegex(FileExistsError, 'Output changed'):
            self.publish(self.pending_report(), snapshot)
        report = self.read_report()
        self.assertEqual(report['status'], 'accepted')
        self.assertEqual(report['publication']['status'], 'failed')
        self.assertEqual(self.target.read_bytes(), b'external edited STEP')
        self.assertEqual(self.sidecar.read_bytes(), b'prior report')

    def test_successful_save_can_be_proven_if_diagnostic_update_fails(self):
        pending = self.pending_report()
        with patch('flatface_volume_runtime._write_desktop_report', side_effect=OSError('diagnostics in use')):
            published = self.publish(pending, output_snapshot(self.target))
        self.assertIn('Diagnostic report update failed', published['publication_warning'])
        self.assertEqual(self.target.read_bytes(), b'validated STEP')
        self.assertEqual(self.read_report()['publication']['status'], 'pending')
        result = json.loads(self.sidecar.read_text(encoding='utf-8'))
        self.assertEqual(result['publication']['status'], 'published')

    def test_failed_rollback_keeps_a_recovery_copy_of_the_prior_report(self):
        real_replace = os.replace

        def fail_step_and_rollback(staged, target):
            if target == self.target or staged.name == 'previous-report.json':
                raise PermissionError('simulated file lock')
            real_replace(staged, target)

        with patch('flatface_files.os.replace', side_effect=fail_step_and_rollback):
            with self.assertRaisesRegex(OSError, 'Previous report saved at') as failure:
                publish_step(self.source, self.staged, self.target, {})
        backup, = self.directory.glob('.fff-*/previous-report.json')
        self.assertIn(str(backup), str(failure.exception))
        self.assertEqual(backup.read_bytes(), b'prior report')
        self.assertEqual(self.target.read_bytes(), b'prior STEP')

    def test_report_temporary_paths_do_not_truncate_preexisting_hardlinks(self):
        for filename in ('report.json.incomplete', 'validation.txt.incomplete'):
            os.link(self.source, self.diagnostics / filename)
        write_volume_json(self.diagnostics / 'report.json', self.worker_report)
        write_volume_summary(self.diagnostics, self.worker_report)
        self.assertEqual(self.source.read_bytes(), b'source STL')
        self.assertEqual(self.read_report(), self.worker_report)
        self.assertIn('Outcome  accepted', (self.diagnostics / 'validation.txt').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
