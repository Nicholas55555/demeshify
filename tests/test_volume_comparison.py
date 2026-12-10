"""Verify separate comparison measurements and Windows process-tree cancellation."""
import csv
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import trimesh

from flatface_app import launch_worker, write_json


class ComparisonProcessTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / 'input é.stl'
        trimesh.creation.box(extents=(4, 4, 4)).export(self.source)
        self.source_bytes = self.source.read_bytes()
        self.output = self.root / 'comparison'
        self.output.mkdir()
        self.request = self.root / 'job.json'
        write_json(self.request, {
            'source': str(self.source),
            'analyze': False,
            'volume_directory': str(self.output),
            'volume': {'method': 'compare', 'surface': 'none', 'units': 'mm', 'pitch_mm': 0.5,
                       'angle_deg': 0.06, 'distance_mm': 0.002},
        })

    def launch(self):
        with (self.root / 'worker.log').open('wb') as log:
            process = launch_worker(self.request, log)

        def stop_worker():
            if process.poll() is None:
                process.kill()
            process.wait(15)

        self.addCleanup(stop_worker)
        return process

    def report(self, path='report.json'):
        return json.loads((self.output / path).read_text(encoding='utf-8'))

    def csv_rows(self):
        with (self.output / 'comparison.csv').open(encoding='utf-8-sig', newline='') as stream:
            return list(csv.DictReader(stream))

    def test_comparison_reports_six_independent_processes(self):
        process = self.launch()
        self.assertEqual(process.wait(timeout=110), 0, (self.root / 'worker.log').read_bytes())
        report = self.report()
        self.assertEqual(report['status'], 'diagnostics_only')
        self.assertIsNone(report['accepted_step'])
        rows = report['comparison_cases']
        self.assertEqual(len(rows), 6)
        process_ids = {row['worker_process_id'] for row in rows}
        self.assertEqual(len(process_ids), 6)
        self.assertNotIn(process.pid, process_ids)
        if os.name == 'nt':
            self.assertGreater(report['comparison_observed_peak_working_set_bytes'], 0)
        for row, csv_row in zip(rows, self.csv_rows(), strict=True):
            case = self.report(row['report'])
            self.assertEqual(case['source']['sha256'], report['source']['sha256'])
            self.assertEqual(case['worker_process_id'], row['worker_process_id'])
            self.assertEqual(case['process_elapsed_seconds'], row['elapsed_seconds'])
            self.assertGreater(row['elapsed_seconds'], 0)
            self.assertGreater(row['worker_peak_working_set_bytes'], 0)
            self.assertEqual(int(csv_row['worker_process_id']), row['worker_process_id'])
        self.assertEqual(self.source.read_bytes(), self.source_bytes)

    @unittest.skipUnless(os.name == 'nt', 'Windows Job Object cancellation')
    def test_killed_comparison_stops_active_case_and_keeps_completed_rows(self):
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        open_process = kernel.OpenProcess
        open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        open_process.restype = wintypes.HANDLE
        wait = kernel.WaitForSingleObject
        wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        wait.restype = wintypes.DWORD
        close = kernel.CloseHandle
        close.argtypes = (wintypes.HANDLE,)
        close.restype = wintypes.BOOL

        process = self.launch()
        deadline = time.monotonic() + 40
        child = None
        while time.monotonic() < deadline and process.poll() is None:
            try:
                report = self.report()
            except (FileNotFoundError, PermissionError):
                report = {}
            active = report.get('active_case')
            if active and report['comparison_cases']:
                child = open_process(0x100000, False, active['worker_process_id'])  # SYNCHRONIZE.
                if child and wait(child, 0) == 258:  # WAIT_TIMEOUT means it is still running.
                    break
                if child:
                    close(child)
                child = None
            time.sleep(0.02)
        self.assertTrue(child, 'Expected a live case after the first case completed.')
        try:
            process.kill()
            self.assertNotEqual(process.wait(15), 0)
            self.assertEqual(wait(child, 5000), 0, 'The active worker survived coordinator cancellation.')
        finally:
            close(child)
        self.assertEqual(self.csv_rows()[0]['status'], 'accepted')
        self.assertTrue((self.output / 'direct' / 'report.json').is_file())
        self.assertFalse((self.root / 'result.step').exists())
        self.assertEqual(self.source.read_bytes(), self.source_bytes)


if __name__ == '__main__':
    unittest.main()

