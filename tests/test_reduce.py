"""Reduce faces further (experimental, opt-in; flatface/reduce): the option's plumbing, the bundled code's provenance,
the packaged app's stage entry, and the reduction phase on a stand-in pipeline. The pipeline itself is checked on real
parts against its measurement (release notes), not here: one part takes minutes to hours."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from flatface import ConversionError
from flatface.rebuild import (Reducing, _read_step, _reduce_note, _referee, _validate_options, execute_rebuild, parser,
                              reduce_seconds)
from flatface.reduce import driver as starter
from flatface.reduce import run as reduce
from flatface.reduce import stage
from flatface_rebuild_report import NORMAL_RESULT, format_rebuild_report, rebuild_summary_lines

ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / 'flatface' / 'reduce' / 'code'


class BundleTest(unittest.TestCase):
    def test_every_bundled_file_is_the_measured_one(self):
        listed = {}
        for line in (CODE / 'MANIFEST.sha256').read_text(encoding='utf-8').splitlines():
            if line and not line.startswith('#'):
                digest, name = line.split()[:2]
                listed[name.lstrip('*')] = digest
        present = {path.relative_to(CODE).as_posix() for path in CODE.rglob('*')
                   if path.is_file() and path.name != 'MANIFEST.sha256' and '__pycache__' not in path.parts}
        self.assertEqual(present, set(listed))
        for name, digest in listed.items():
            self.assertEqual(hashlib.sha256((CODE / name).read_bytes()).hexdigest(), digest, name)

    def test_the_layout_keeps_the_measured_relative_paths(self):
        # batch.py and bounded.py find the engine and the project four folders up, post.py finds bicubic beside them
        driver = reduce.DRIVER
        self.assertTrue(driver.is_file())
        self.assertEqual(driver.parents[4], ROOT)              # HERE/../../../.. from code/feature-rebuild
        self.assertTrue((driver.parent.parent / 'bicubic' / 'bicubic_step.py').is_file())
        for folder in ('carve-corners', 'patchfit', 'region', 'walls'):
            self.assertTrue((CODE / folder).is_dir(), folder)

    def test_nothing_is_written_into_the_code_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'reduce'
            folder.mkdir()
            self.assertEqual(reduce.environment(folder)['FEATURE_CHECK_CACHE'], str(folder / 'check-cache'))
            code = Path(temp) / 'code'
            (code / 'feature-rebuild').mkdir(parents=True)
            reduce._keep_memory_log(folder, code)                    # no notes: nothing to do
            (code / 'feature-rebuild' / 'memory-floor.log').write_text('12:00 waited 900 s\n', encoding='utf-8')
            reduce._keep_memory_log(folder, code)
            self.assertFalse((code / 'feature-rebuild' / 'memory-floor.log').exists())
            self.assertEqual((folder / 'memory-floor.log').read_text(encoding='utf-8'), '12:00 waited 900 s\n')

    def test_the_one_setting(self):
        setting = reduce.setting()
        self.assertTrue(setting['pipeline'])
        self.assertEqual(setting['pipeline_rule'], 'not_worse')
        self.assertEqual(setting['keep_tie_um'], 5)
        self.assertTrue(setting['local_splice'])
        self.assertNotIn('consumed_faces', setting)


class OptionTest(unittest.TestCase):
    def test_off_unless_asked(self):
        from flatface.rebuild import DEFAULT_OPTIONS

        self.assertNotIn('reduce_faces', DEFAULT_OPTIONS)
        cli = parser()
        self.assertNotIn('reduce_faces', vars(cli.parse_args(['x.stl', '--units', 'mm', '--output-dir', 'o'])))
        self.assertTrue(vars(cli.parse_args(['x.stl', '--units', 'mm', '--output-dir', 'o',
                                             '--reduce-faces']))['reduce_faces'])
        self.assertEqual(reduce_seconds({}), 0.0)

    def test_validation(self):
        base = {'units': 'mm', 'max_triangles': 10, 'memory_mib': 10, 'max_deviation_mm': 0.1, 'timeout_seconds': 5}
        _validate_options({**base, 'reduce_faces': True})
        with self.assertRaises(ConversionError):
            _validate_options({**base, 'reduce_faces': 'yes'})
        with self.assertRaises(ConversionError):
            _validate_options({**base, 'reduce_faces': True, 'merge_smooth_patches': True})

    def test_time_limits_agree(self):
        from flatface_rebuild_panel import REDUCE_SECONDS
        from flatface_rebuild_panel import reduce_seconds as panel_seconds

        self.assertEqual(REDUCE_SECONDS, reduce.PART_SECONDS + 600)
        self.assertEqual(reduce_seconds({'reduce_faces': True}), REDUCE_SECONDS)
        self.assertEqual(panel_seconds({'reduce_faces': True}), REDUCE_SECONDS)
        self.assertEqual(panel_seconds({'reduce_faces': False}), 0.0)

    def test_inputs_and_names(self):
        self.assertIsNone(reduce.unsupported(Path('a.STL'), 'mm'))
        self.assertTrue(reduce.unsupported(Path('a.stl'), 'in'))
        self.assertTrue(reduce.unsupported(Path('a.3mf'), 'mm'))
        self.assertEqual(reduce.part_name(Path('second.stl')), 'part-second')
        self.assertEqual(reduce.part_name(Path('HP OfficeJet 9020 (v1).stl')), 'part-HP_OfficeJet_9020_v1')
        self.assertEqual(reduce.part_name(Path('ü.stl')), 'part-mesh')

    def test_watchdog_relaxes_from_the_reduction_on(self):
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / 'report.json'
            relaxed = Reducing(report, every=0.0)
            self.assertFalse(relaxed())
            report.write_text(json.dumps({'last_stage': 'rebuild_write'}), encoding='utf-8')
            self.assertFalse(relaxed())
            report.write_text(json.dumps({'last_stage': 'reduce'}), encoding='utf-8')
            self.assertTrue(relaxed())
            report.write_text('{', encoding='utf-8')
            self.assertTrue(relaxed())                   # once reached, it stays relaxed


class MemoryTest(unittest.TestCase):
    """The app's idle processes leave the machine's memory to the reduction's stages."""

    def test_a_watching_process_loads_one_blas_thread_and_restores_the_environment(self):
        probe = textwrap.dedent('''
            import os, sys
            sys.path.insert(0, sys.argv[1])
            from flatface_volume_runtime import peak_working_set  # noqa: F401  (stdlib and ctypes only)
            import flatface_watching
            flatface_watching.import_engine()
            import ctypes, ctypes.wintypes as w
            class PMC(ctypes.Structure):
                _fields_ = [('cb', w.DWORD), ('PageFaultCount', w.DWORD)] + [
                    (name, ctypes.c_size_t) for name in ('a', 'b', 'c', 'd', 'e', 'f', 'PagefileUsage', 'g')]
            counters = PMC()
            counters.cb = ctypes.sizeof(PMC)
            psapi = ctypes.WinDLL('psapi')
            psapi.GetProcessMemoryInfo.argtypes = [w.HANDLE, ctypes.POINTER(PMC), w.DWORD]
            kernel = ctypes.WinDLL('kernel32')
            kernel.GetCurrentProcess.restype = w.HANDLE
            psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
            print('numpy' in sys.modules, os.environ.get('OPENBLAS_NUM_THREADS'), counters.PagefileUsage // 2**20)
        ''')
        environment = {key: value for key, value in os.environ.items() if key != 'OPENBLAS_NUM_THREADS'}
        for setting in (None, '3'):
            if setting:
                environment['OPENBLAS_NUM_THREADS'] = setting
            out = subprocess.run([sys.executable, '-B', '-c', probe, str(ROOT)], env=environment, capture_output=True,
                                 text=True, check=True).stdout.split()
            self.assertEqual(out[:2], ['True', str(setting)], setting)          # loaded, and the setting as it was
            if sys.platform == 'win32' and (os.cpu_count() or 1) >= 8:
                self.assertLess(int(out[2]), 600)                                # MB; about 1,100 with every core's buffers

    def test_the_warm_helper_ends_before_the_reduction(self):
        from flatface.rebuild import _end_warm_helper
        from flatface.rebuild_helper import SHUTDOWN

        _end_warm_helper(None)
        _end_warm_helper(str(ROOT / 'no such inbox'))
        with tempfile.TemporaryDirectory() as temp:
            _end_warm_helper(temp)
            self.assertTrue((Path(temp) / SHUTDOWN).exists())


class GuardTest(unittest.TestCase):
    def test_light_stages_start_with_less_free_memory(self):
        started = []

        class batch:                                   # what driver.py uses of code/feature-rebuild/batch.py
            MIN_FREE = int(4.5 * 2 ** 30)

            @staticmethod
            def run(cmd, log, timeout):
                started.append((starter.script_of(cmd), batch.MIN_FREE / 2 ** 30))
                return 0, 1.0, 0

        starter.guard_stages(batch, 3.5)
        for script in ('bounded.py', 'letters_extrude.py', 'region_stage.py', 'judge.py', 'blendfit_par.py'):
            self.assertEqual(batch.run(['python.exe', '-I', rf'C:\a b\code\{script}', 'x.step'], 'log', 5), (0, 1.0, 0))
        self.assertEqual(started, [('bounded.py', 4.5), ('letters_extrude.py', 3.5), ('region_stage.py', 4.5),
                                   ('judge.py', 3.5), ('blendfit_par.py', 4.5)])
        self.assertEqual(batch.MIN_FREE, int(4.5 * 2 ** 30))

    def test_the_light_guard_never_raises_the_other(self):
        class batch:
            MIN_FREE = 2 ** 30
            seen = None

            @staticmethod
            def run(cmd, log, timeout):
                batch.seen = batch.MIN_FREE

        starter.guard_stages(batch, 3.5)
        batch.run(['python.exe', '-I', 'judge.py'], 'log', 5)
        self.assertEqual(batch.seen, 2 ** 30)

    def test_the_pipeline_calls_run_through_the_module(self):
        # driver.py replaces batch.run; that reaches every stage only while the measured code calls it this way
        batch = (CODE / 'feature-rebuild' / 'batch.py').read_text(encoding='utf-8')
        pipeline = (CODE / 'feature-rebuild' / 'pipeline.py').read_text(encoding='utf-8')
        self.assertIn('pipeline.run(sys.modules[__name__], ', batch)
        self.assertIn('b.run(cmd, log, timeout)', pipeline)
        for script in starter.LIGHT:
            self.assertIn(script, pipeline)

    def test_the_command_line(self):
        command = reduce.command(Path('parts.json'), Path('out'), 'part-x')
        self.assertEqual(command[1:3], ['-I', str(reduce.START)])
        self.assertEqual(command[command.index('--min-free-gb') + 1], '4.5')
        self.assertEqual(command[command.index('--light-free-gb') + 1], '3.5')
        self.assertEqual(stage.parse(command[1:])[:2], ('script', str(reduce.START)))


class StageEntryTest(unittest.TestCase):
    def test_only_bundled_scripts(self):
        script = str(reduce.DRIVER)
        self.assertEqual(stage.parse(['-I', script, 'a', 'b']), ('script', script, ['a', 'b']))
        self.assertEqual(stage.parse(['-I', '-B', script]), ('script', script, []))
        for argv in (['-I', __file__], ['-I', str(CODE / 'MANIFEST.sha256')], ['-I', str(CODE / 'nothing.py')],
                     [script], ['-I'], ['-I', '-c', 'print(1)'], ['-I', '-B', '-c']):
            with self.assertRaises(stage.Refused, msg=argv):
                stage.parse(argv)

    def test_zone_fix_worker_launch(self):
        template = ('import sys; sys.path[:0] = %r; import zone_fix; zone_fix.sample_worker(sys.argv[1], sys.argv[2], '
                    'sys.argv[3], sys.argv[4], sys.argv[5] == "1", sys.argv[6])')
        launch = template % ([str(CODE / 'carve-corners'), str(CODE / 'feature-rebuild')],)
        kind, text, arguments = stage.parse(['-I', '-B', '-c', launch, 'cells', 'part', '3', 'mesh', '1', 'out'])
        self.assertEqual((kind, text, arguments), ('code', launch, ['cells', 'part', '3', 'mesh', '1', 'out']))
        for refused in (template % ([str(ROOT), str(CODE / 'feature-rebuild')],), template % ([],),
                        template % ([str(CODE)],), launch + '; import os', launch.replace('zone_fix.sample', 'os.sample')):
            with self.assertRaises(stage.Refused, msg=refused):
                stage.parse(['-I', '-B', '-c', refused, 'x'])

    def test_the_launch_template_is_zone_fix_s(self):
        text = (CODE / 'carve-corners' / 'zone_fix.py').read_text(encoding='utf-8')
        self.assertIn("launch = ('import sys; sys.path[:0] = %r; import zone_fix; zone_fix.sample_worker(sys.argv[1], "
                      "sys.argv[2], '\n              'sys.argv[3], sys.argv[4], sys.argv[5] == \"1\", sys.argv[6])')",
                      text)

    def test_progress_names(self):
        self.assertEqual(reduce._label(r'C:\py.exe -I C:\x y\code\feature-rebuild\bounded.py a.step b c d'),
                         'carving the sharp solid')
        self.assertEqual(reduce._label(r'py -I C:\c\walls\letters_extrude.py a b c'), 'lettering walls')
        self.assertEqual(reduce._label(r'py -I C:\fr\judge.py s.stl C:\r\p\region\p.step ref --json C:\r\p\region\judge.json'),
                         'checking the region loop')
        self.assertEqual(reduce._label(r'py -I C:\fr\judge.py s.stl C:\r\p\walls\p-walls.step ref --json C:\r\p\walls\judge.json'),
                         'checking the lettering walls')
        self.assertEqual(reduce._label(r'py -I C:\fr\judge.py s.stl C:\r\p\features.step r --json C:\r\p\judge.json'),
                         'checking the feature rebuild')
        with tempfile.TemporaryDirectory() as temp:
            part = Path(temp)
            progress = reduce._Progress(part)
            self.assertEqual(progress.now(), 'starting')
            (part / 'log.txt').write_text('\n$ py -I a/bounded.py x\n[exit 0 after 1 s]\n\n$ py -I a/blendfit_par.py x\n'
                                          '[waiting for 6.0 GB free commit (2.0 GB now)]\n', encoding='utf-8')
            self.assertEqual(progress.now(), 'fitting the blends (waiting for free memory)')
            (part / 'second').mkdir()
            (part / 'second' / 'log.txt').write_text('\n$ py -I a/refillet.py x\n', encoding='utf-8')
            self.assertEqual(progress.now(), 'rebuilding the blends')


FAKE_DRIVER = textwrap.dedent('''
    """Stands in for code/feature-rebuild/batch.py: one part, a row as batch.one writes it."""
    import json, os, shutil, sys
    args = sys.argv[1:]
    parts, out, name = json.load(open(args[0])), args[1], args[args.index('--only') + 1]
    part = [p for p in parts if p['name'] == name][0]
    d = os.path.join(out, name)
    os.makedirs(d)
    mode = os.environ['REDUCE_TEST_MODE']
    with open(os.path.join(d, 'log.txt'), 'w') as log:
        log.write('\\n$ py -I x/bounded.py\\n[exit 0 after 1.0 s, peak 0.1 GB]\\n')
    if mode == 'nothing':
        sys.exit(1)
    if mode == 'sleep':
        import time
        time.sleep(60)
    win = mode == 'win'
    row = {'name': name, 'stages': {'sharp': {'exit': 0}, 'region': {'exit': 'machine memory (no 6.0 GB free '
           'commit for 900 s)'}}, 'route': 'feature rebuild' if win else 'v0.5.16 (fallback)',
           'pipeline': {'rule': 'not_worse', 'ref_faces': 7, 'threshold': 0.9, 'winner': 'feature rebuild' if win
                        else '0.6.1', 'faces': 6 if win else 7, 'candidates': [{'route': 'feature rebuild', 'faces': 6,
                        'verdicts': {'not_worse': win}, 'why': {'not_worse': [] if win else ['STL 9 um']}}],
                        'delivered': {'faces': 6, 'stl_max': 0.001, 'to_stl_max': 0.002, 'surface_over': 0,
                                      'solids': 1, 'volume': 1.0} if win else None,
                        'seconds': {'feature rebuild': 1.0}}}
    shutil.copyfile(part['v516'], os.path.join(d, name + '.step'))
    json.dump(row, open(os.path.join(d, 'row.json'), 'w'))
    for key in ('FEATURE_CORNERS', 'FEATURE_REGION', 'FEATURE_WALLS', 'FEATURE_PATCHFIT', 'FEATURE_PY'):
        assert os.environ.get(key), key
''')


class PhaseTest(unittest.TestCase):
    """reduce.run with a stand-in driver: what it keeps and records."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.driver = self.root / 'fake_batch.py'
        self.driver.write_text(FAKE_DRIVER, encoding='utf-8')
        patch = mock.patch.object(reduce, 'START', self.driver)
        patch.start()
        self.addCleanup(patch.stop)

    def phase(self, mode, **keywords):
        directory = self.root / mode
        directory.mkdir()
        (directory / 'result.step').write_bytes(b'ISO-10303-21;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n')
        notes = []
        with mock.patch.dict(os.environ, {'REDUCE_TEST_MODE': mode}):
            record, payload = reduce.run(directory, self.root / 'part one.stl', directory / 'result.step', notes.append,
                                         **keywords)
        return record, payload, notes

    def test_a_winner_is_delivered(self):
        record, payload, notes = self.phase('win')
        self.assertEqual((record['kept'], record['winner'], record['faces'], record['engine_faces']),
                         ('reduced', 'feature rebuild', 6, 7))
        self.assertTrue(payload.startswith(b'ISO-10303-21'))
        self.assertEqual(record['stopped_for_time_or_memory'], {'region': 'machine memory (no 6.0 GB free commit for '
                                                                          '900 s)'})
        self.assertIn('Stopped for time or memory', _reduce_note(record))

    def test_no_winner_keeps_the_engine_result(self):
        record, payload, _ = self.phase('lose')
        self.assertIsNone(payload)
        self.assertEqual(record['kept'], 'engine')
        self.assertEqual(record['why'], 'no candidate passed the checks')
        self.assertIn("kept the engine's result", _reduce_note(record))

    def test_a_failed_pipeline_keeps_the_engine_result(self):
        record, payload, _ = self.phase('nothing')
        self.assertIsNone(payload)
        self.assertEqual(record['kept'], 'engine')
        self.assertIn('ended without a result (exit 1)', record['why'])

    def test_the_phase_limit_stops_everything(self):
        record, payload, _ = self.phase('sleep', part_seconds=3)
        self.assertIsNone(payload)
        self.assertIn('the 3 s limit for the whole phase', record['why'])
        self.assertLess(record['seconds'], 30)


class RebuildHookTest(unittest.TestCase):
    """execute_rebuild with the option on, on a plate with a hole, the pipeline replaced by a stand-in."""

    def test_reduced_result_replaces_the_engine_result(self):
        import trimesh

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'plate.stl'
            plate = trimesh.creation.box(extents=(20.0, 10.0, 4.0))
            plate.export(source)
            driver = root / 'fake_batch.py'
            driver.write_text(FAKE_DRIVER, encoding='utf-8')
            reports = {}
            for mode in ('lose', 'win'):
                directory = root / mode
                directory.mkdir()
                with mock.patch.object(reduce, 'START', driver), mock.patch.dict(os.environ, {'REDUCE_TEST_MODE': mode}):
                    reports[mode] = execute_rebuild(directory, {'stl': str(source), 'units': 'mm', 'workers': 1,
                                                                'reduce_faces': True})
            lose, win = reports['lose'], reports['win']
            self.assertEqual((lose['status'], win['status']), ('accepted', 'accepted'))
            self.assertEqual(lose['stages']['reduce']['kept'], 'engine')
            self.assertNotIn('engine-result', lose['artifacts'])
            self.assertEqual(win['stages']['reduce']['kept'], 'reduced')
            self.assertEqual(win['stages']['result']['route'], 'reduced: feature rebuild')
            self.assertEqual(win['stages']['reduce']['engine_result']['route'], lose['stages']['result']['route'])
            result, engine = (root / 'win' / 'result.step').read_bytes(), (root / 'win' / NORMAL_RESULT).read_bytes()
            self.assertEqual(hashlib.sha256(result).hexdigest(), win['artifacts']['result']['sha256'])
            self.assertEqual(hashlib.sha256(engine).hexdigest(), win['artifacts']['engine-result']['sha256'])
            self.assertIn(b"PRODUCT('plate'", result)               # named after the part, as the engine names it
            self.assertEqual(win['last_stage'], 'reduce')
            self.assertNotIn('stage_note', win)
            # measured as the engine measures its own result, not with the pipeline's figures (0.001 and 0.002 here)
            self.assertLess(win['stages']['result']['max_deviation_mm'], 0.0005)
            self.assertEqual(win['stages']['result']['deviation_limit_mm'], 0.1)
            self.assertEqual(win['stages']['result']['kernel_self_check'], 'passed')
            lines = list(format_rebuild_report(win))
            self.assertTrue(any(line.startswith('Rebuilt solid (reduced: feature rebuild)') for line in lines))
            self.assertTrue(any(line.startswith('Engine result before the reduction') for line in lines))
            self.assertIn('Reduce faces further  on (experimental)', rebuild_summary_lines(win))

    def test_a_file_over_the_users_limit_is_refused(self):
        import trimesh

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, other = root / 'plate.stl', root / 'thicker.stl'
            trimesh.creation.box(extents=(20.0, 10.0, 4.0)).export(source)
            trimesh.creation.box(extents=(20.0, 10.0, 4.1)).export(other)       # 0.05 mm off on two faces
            files = {}
            for name, stl in (('plate', source), ('thicker', other)):
                directory = root / name
                directory.mkdir()
                self.assertEqual(execute_rebuild(directory, {'stl': str(stl), 'units': 'mm', 'workers': 1})['status'], 'accepted')
                files[name] = (directory / 'result.step').read_bytes()
            record = {'kept': 'reduced', 'winner': 'feature rebuild', 'faces': 6, 'engine_faces': 7,
                      'delivered': {'stl_max': 0.001, 'to_stl_max': 0.002, 'surface_over': 0}}
            for limit, kept in ((0.1, 'reduced'), (0.02, 'engine')):
                directory = root / f'limit {limit}'
                directory.mkdir()
                with mock.patch.object(reduce, 'run', lambda *_, **__: (dict(record), files['thicker'])):
                    report = execute_rebuild(directory, {'stl': str(source), 'units': 'mm', 'workers': 1,
                                                         'max_deviation_mm': limit, 'reduce_faces': True})
                self.assertEqual((report['status'], report['stages']['reduce']['kept']), ('accepted', kept))
                self.assertEqual((directory / NORMAL_RESULT).exists(), kept == 'reduced')
                self.assertEqual('engine-result' in report['artifacts'], kept == 'reduced')
                if kept == 'reduced':
                    self.assertAlmostEqual(report['stages']['result']['max_deviation_mm'], 0.05, places=3)
                else:
                    self.assertIn('over the 0.02 mm limit', report['stages']['reduce']['why'])
                    self.assertEqual((directory / 'result.step').read_bytes().split(b'DATA;')[1],
                                     files['plate'].split(b'DATA;')[1])
                    self.assertTrue(any('over the 0.02 mm limit' in line for line in format_rebuild_report(report)))

    def test_self_check_faults_are_recorded_not_refused(self):
        import trimesh

        class Fault:
            @staticmethod
            def GetCheckStatus():
                return 'BOPAlgo_CheckStatus.BOPAlgo_TooSmallEdge'

        class Check:
            IsValid = staticmethod(lambda: False)
            Result = staticmethod(lambda: [Fault, Fault])

        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'plate.stl'
            trimesh.creation.box(extents=(20.0, 10.0, 4.0)).export(source)
            solid_folder = Path(temp) / 'engine'
            solid_folder.mkdir()
            execute_rebuild(solid_folder, {'stl': str(source), 'units': 'mm', 'workers': 1})
            solid = _read_step((solid_folder / 'result.step').read_bytes())
            with mock.patch('flatface.rebuild_kernel.self_check', lambda shape: Check):
                measured, refused = _referee(source, {'units': 'mm', 'max_deviation_mm': 0.1}, solid,
                                             {'threaded': None, 'cylinders': []})
            self.assertIsNone(refused)
            self.assertEqual(measured['kernel_self_check'], {'TooSmallEdge': 2})

    def test_other_inputs_are_left_alone(self):
        import trimesh

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'plate.stl'
            trimesh.creation.box(extents=(20.0, 10.0, 4.0)).export(source)
            directory = root / 'inches'
            directory.mkdir()
            report = execute_rebuild(directory, {'stl': str(source), 'units': 'in', 'workers': 1, 'reduce_faces': True})
            self.assertEqual(report['status'], 'accepted')
            self.assertEqual(report['stages']['reduce'], {'kept': 'engine', 'why': reduce.unsupported(source, 'in')})
            self.assertFalse((directory / 'reduce').exists())


if __name__ == '__main__':
    unittest.main()
