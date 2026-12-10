"""The app's own folders, how runs are named, the performance profiles, and process trees."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import flatface_workspace as workspace
from flatface.process_tree import ProcessTree


class WorkspaceTest(unittest.TestCase):
    def test_output_logs_and_settings_live_under_one_data_root(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {'FLATFACE_DATA_ROOT': folder}):
            root = Path(folder)
            self.assertEqual((workspace.output_root(), workspace.logs_root(), workspace.settings_path()),
                             (root / 'Output', root / 'Logs', root / 'settings.json'))
            log = workspace.new_log()
            self.assertEqual(log.parent, root / 'Logs')
            workspace.save_settings({'profile': 'Light', 'units': 'in'})
            self.assertEqual(workspace.load_settings(), {'profile': 'Light', 'units': 'in', 'version': 1})

    def test_the_app_folder_is_used_when_writable_else_a_folder_per_user_and_version(self):
        with tempfile.TemporaryDirectory() as folder:
            environment = {key: value for key, value in os.environ.items() if key != 'FLATFACE_DATA_ROOT'}
            environment['LOCALAPPDATA'] = folder
            app = Path(folder) / 'Demeshify-v0.6.0'
            with mock.patch.dict(os.environ, environment, clear=True), \
                    mock.patch.object(workspace, 'app_root', return_value=app):
                self.assertEqual(workspace.data_root(), app)
                with mock.patch.object(workspace, '_writable', return_value=False):
                    self.assertEqual(workspace.data_root(),
                                     Path(folder) / 'Demeshify' / workspace.VERSION_FOLDER)

    def test_run_folders_are_named_by_date_time_and_part_and_never_reused(self):
        when = datetime(2026, 12, 8, 21, 4, 55)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            names = [workspace.run_folder(root, [Path('left magazine rear.stl')], when=when).name,
                     workspace.run_folder(root, [Path('left magazine rear.stl')], when=when).name,
                     workspace.run_folder(root, [Path('a.stl'), Path('b.stl')], when=when).name,
                     workspace.run_folder(root, [Path('a.stl')], analyze=True, when=when).name]
        self.assertEqual(names, ['2026-12-08 21-04-55 left magazine rear', '2026-12-08 21-04-55 left magazine rear (2)',
                                 '2026-12-08 21-04-55 batch of 2', '2026-12-08 21-04-55 analysis a'])

    def test_part_names_make_valid_windows_folder_names(self):
        self.assertEqual(workspace.part_name('C:/parts/Right magazine front .stl'), 'Right magazine front')
        self.assertEqual(workspace.safe_name('a:b*c?d'), 'a_b_c_d')
        self.assertEqual(workspace.safe_name('CON'), '_CON')
        self.assertEqual(workspace.safe_name('...'), 'part')
        self.assertEqual(len(workspace.safe_name('x' * 200)), 80)

    def test_profiles_fit_the_computer_they_run_on(self):
        small = {'logical': 4, 'physical': 2, 'memory_mib': 8192, 'free_mib': 4096}
        large = {'logical': 16, 'physical': 8, 'memory_mib': 32768, 'free_mib': 16384}
        for machine in (small, large):
            light, balanced, maximum = (workspace.profile(name, machine) for name in ('Light', 'Balanced', 'Maximum'))
            self.assertEqual((light['workers'], light['parts_at_once']), (1, 1))
            self.assertEqual((balanced['workers'], balanced['parts_at_once']), (2, 1))
            self.assertLessEqual(light['threads'], balanced['threads'])
            self.assertLessEqual(balanced['threads'], maximum['threads'])
            for values in (light, balanced, maximum):
                self.assertLessEqual(values['memory_mib'] * values['parts_at_once'], machine['memory_mib'])
                self.assertLessEqual(values['threads'], machine['logical'])
        self.assertEqual(workspace.profile('Maximum', small)['parts_at_once'], 1)
        self.assertEqual(workspace.profile('Maximum', large)['parts_at_once'], 2)
        custom = workspace.profile('Custom', large, {'parts_at_once': 3, 'workers': 5, 'threads': 99, 'memory_mib': 100})
        self.assertEqual(custom, {'parts_at_once': 3, 'workers': 2, 'threads': 16, 'memory_mib': 512})
        self.assertIn('8 cores, 16 threads', workspace.describe('Balanced', large))

    def test_the_computer_is_read(self):
        machine = workspace.hardware()
        self.assertGreaterEqual(machine['logical'], machine['physical'])
        self.assertGreaterEqual(machine['physical'], 1)
        self.assertGreater(machine['memory_mib'], 0)


class ProcessTreeTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'a job object is Windows only; elsewhere the tree is the worker')
    def test_a_worker_and_the_helper_it_starts_are_measured_and_stopped_together(self):
        script = ('import subprocess, sys, time\n'
                  'helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])\n'
                  'print(helper.pid, flush=True)\n'
                  'time.sleep(120)\n')
        with ProcessTree() as tree:
            process = subprocess.Popen([sys.executable, '-c', script], stdout=subprocess.PIPE, text=True,
                                       **ProcessTree.popen_options())
            tree.add(process)
            self.addCleanup(process.stdout.close)
            int(process.stdout.readline())
            deadline = time.monotonic() + 30
            while len(tree.pids()) < 2 and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertGreaterEqual(len(tree.pids()), 2)
            self.assertGreater(tree.memory_bytes(), 0)
            self.assertGreaterEqual(tree.peak_bytes, tree.memory_bytes() // 2)
            tree.terminate()
            process.wait(30)
            deadline = time.monotonic() + 30
            while tree.pids() and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertEqual(tree.pids(), [])


if __name__ == '__main__':
    unittest.main()
