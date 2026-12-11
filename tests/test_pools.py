"""Warm workers (flatface/worker_pool.py) and the STEP product name that makes their results the same bytes.

A warm worker does one desktop part after another in one process. It must give what a worker started for each
part gives, byte for byte; a part that is stopped must leave its slot a fresh worker, and so must a worker that
holds too much memory after a part; each part reports its own peak memory.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from flatface.converter import name_step_product, step_string
from flatface.process_tree import ProcessTree
from flatface.worker_pool import WorkerPool
from flatface_volume_runtime import PartPeak, part_peak, peak_working_set

ROOT = Path(__file__).resolve().parents[1]
PLATE = ROOT / 'examples' / 'example_plate_with_hole.stl'
TWISTED = ROOT / 'examples' / 'example_twisted_boss.stl'


def request(folder, source, analyze=False, **options):
    """A desktop rebuild request as the app writes it, with its staging folder and its details folder."""
    stage, details = folder / 'stage', folder / 'details'
    stage.mkdir(parents=True)
    details.mkdir()
    path = stage / 'job.json'
    path.write_text(json.dumps({'source': str(source), 'analyze': analyze, 'volume_directory': str(details),
                                'rebuild': {'units': 'mm', 'workers': 1, **options}}), encoding='utf-8')
    return path, details


def wait(job, limit=300):
    until = time.monotonic() + limit
    while job.poll() is None:
        if time.monotonic() > until:
            raise AssertionError('the warm worker did not finish the part')
        time.sleep(0.05)
    return job.poll()


def data_section(path):
    text = path.read_bytes().replace(b'\r\n', b'\n')
    return text[text.index(b'DATA;'):]


class WarmWorkerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_a_warm_worker_does_part_after_part_as_a_worker_started_for_each_would(self):
        cold_request, cold_details = request(self.root / 'cold', TWISTED)
        with ProcessTree() as tree:
            command = [sys.executable, str(ROOT / 'flatface_app.py'), '--_worker', str(cold_request)]
            process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                       **ProcessTree.popen_options())
            tree.add(process)
            self.assertEqual(process.wait(timeout=300), 0)
        pool = WorkerPool(1, root=self.root)
        try:
            pids, steps = [], []
            for index, source in enumerate((PLATE, TWISTED)):
                path, details = request(self.root / f'warm {index}', source)
                job = pool.submit(path, details / 'worker.log')
                self.assertEqual(wait(job), 0)
                pool.finished(job)
                report = json.loads((details / 'report.json').read_text(encoding='utf-8'))
                self.assertEqual(report['status'], 'accepted')
                pids.append(report['worker_process_id'])
                steps.append(details / 'result.step')
            self.assertEqual(pids[0], pids[1])                       # one warm worker did both
            self.assertEqual(data_section(steps[1]), data_section(cold_details / 'result.step'))
            self.assertEqual(pool.starts(), 1)
        finally:
            pool.close()

    def test_a_stopped_part_leaves_its_slot_a_fresh_worker(self):
        pool = WorkerPool(1, root=self.root)
        try:
            path, details = request(self.root / 'stopped', TWISTED)
            job = pool.submit(path, details / 'worker.log')
            time.sleep(1.0)
            job.tree.terminate()
            self.assertNotEqual(wait(job), 0)
            pool.finished(job, fresh=True)
            self.assertEqual(pool.starts(), 2)
            path, details = request(self.root / 'after', PLATE)
            job = pool.submit(path, details / 'worker.log')
            self.assertEqual(wait(job), 0)
            pool.finished(job)
            self.assertEqual(json.loads((details / 'report.json').read_text(encoding='utf-8'))['status'], 'accepted')
        finally:
            pool.close()
        self.assertFalse(pool.root.exists())

    def test_a_pool_kept_between_runs_grows_and_brings_back_a_slot_left_without_a_worker(self):
        # The desktop keeps its pool from run to run: a run that does more parts at once adds slots, and a cancelled
        # run, which leaves its slots without a worker, has them started again before the next one.
        pool = WorkerPool(1, root=self.root)
        try:
            pool.grow(2)
            self.assertEqual(pool.starts(), 2)
            jobs = []
            for index in range(2):
                path, details = request(self.root / f'part {index}', PLATE)
                jobs.append(pool.submit(path, details / 'worker.log'))
            self.assertNotIn(None, jobs)                        # both slots took a part at once
            for job in jobs:
                self.assertEqual(wait(job), 0)
                pool.finished(job)
            path, details = request(self.root / 'cancelled', TWISTED)
            job = pool.submit(path, details / 'worker.log')
            time.sleep(1.0)
            job.tree.terminate()
            wait(job)
            pool.finished(job, fresh=True, restart=False)       # cancelled: no new worker yet
            self.assertEqual(pool.starts(), 2)
            pool.grow(2)
            self.assertEqual(pool.starts(), 3)
            path, details = request(self.root / 'after', PLATE)
            job = pool.submit(path, details / 'worker.log')
            self.assertEqual(wait(job), 0)
            pool.finished(job)
        finally:
            pool.close()

    def test_a_helper_pool_grows_too(self):
        from flatface.helper_pool import HelperPool

        with HelperPool(1, root=self.root) as pool:
            pool.grow(3)
            self.assertEqual(pool.starts(), 3)
            inboxes = [pool.acquire() for _ in range(3)]
            self.assertEqual(len(set(inboxes)), 3)
            self.assertIsNone(pool.acquire())
            for inbox in inboxes:
                pool.release(inbox)
            pool.grow(2)                                        # never fewer: nothing more is started
            self.assertEqual(pool.starts(), 3)

    def test_a_worker_holding_too_much_memory_after_a_part_makes_way_for_a_fresh_one(self):
        # A limit of 1 MiB lets a worker keep 128 KiB beyond what it held when it started: every part leaves more.
        # It says so with the part's result, so the next part goes to a fresh worker and is not lost.
        pool = WorkerPool(1, root=self.root)
        try:
            pids = []
            for index in range(2):
                path, details = request(self.root / f'part {index}', PLATE, memory_mib=1)
                job = pool.submit(path, details / 'worker.log')
                self.assertEqual(wait(job), 0)
                self.assertTrue(job.ending)
                pool.finished(job)
                report = json.loads((details / 'report.json').read_text(encoding='utf-8'))
                self.assertEqual(report['status'], 'accepted')
                pids.append(report['worker_process_id'])
            self.assertNotEqual(pids[0], pids[1])
            self.assertEqual(pool.starts(), 3)
        finally:
            pool.close()


class PartPeakTest(unittest.TestCase):
    def test_a_part_reports_its_own_peak_after_a_larger_one(self):
        import numpy as np

        if peak_working_set() is None:
            self.skipTest('no working set to measure here')
        earlier = np.ones(300 * 1024**2 // 8)              # an earlier, larger part
        del earlier
        lifetime = peak_working_set()
        start = peak_working_set(os.getpid(), peak=False)
        with part_peak():
            part = np.ones(40 * 1024**2 // 8)
            peak = peak_working_set()
            del part
        self.assertLess(peak, lifetime - 150 * 1024**2)
        self.assertGreater(peak, start + 30 * 1024**2)
        self.assertEqual(peak_working_set(), lifetime)    # outside a part, the process's own peak

    def test_a_part_that_raises_the_process_peak_reports_it_exactly(self):
        figures = {True: 1000, False: 200}                  # what the process holds: peak so far, now
        part = PartPeak(lambda peak: figures[peak])
        try:
            figures.update({True: 1500, False: 900})        # the part goes past every earlier part
            self.assertEqual(part.peak(), 1500)
            figures.update({True: 1500, False: 400})
            self.assertEqual(part.peak(), 1500)
        finally:
            part.close()
        part = PartPeak(lambda peak: figures[peak])
        try:
            figures.update({False: 700})                     # below the earlier peak: what was seen
            self.assertEqual(part.peak(), 700)
            figures.update({False: 500})
            self.assertEqual(part.peak(), 700)
        finally:
            part.close()


class StepNameTest(unittest.TestCase):
    def test_the_product_is_named_after_the_part_in_any_process(self):
        self.assertEqual(step_string("run é's \\ part"), "run \\X2\\00E9\\X0\\''s \\\\ part")
        self.assertEqual(step_string('\U0001F600'), '\\X4\\0001F600\\X0\\')
        payload = (b"#7=PRODUCT('Open CASCADE STEP translator 7.9 2',\n  'Open CASCADE STEP translator 7.9 2',"
                   b"'',(#8));")
        self.assertEqual(name_step_product(payload, 'plate a'), b"#7=PRODUCT('plate a',\n  'plate a','',(#8));")
        self.assertEqual(name_step_product(payload.replace(b'7.9 2', b'7.9 9'), 'plate a'),
                         b"#7=PRODUCT('plate a',\n  'plate a','',(#8));")
        # several solids: an assembly, with a product for each solid numbered after the file's
        solids = (payload + b"\n#33=PRODUCT('Open CASCADE STEP translator 7.9 18.1',\n  'Open CASCADE STEP translator "
                  b"7.9 18.1','',(#34));\n#382=PRODUCT('Open CASCADE STEP translator 7.9 18.2','Open CASCADE STEP "
                  b"translator 7.9 18.2','',(#383));")
        self.assertEqual(name_step_product(solids, 'two bodies'),
                         b"#7=PRODUCT('two bodies',\n  'two bodies','',(#8));\n#33=PRODUCT('two bodies 1',\n  "
                         b"'two bodies 1','',(#34));\n#382=PRODUCT('two bodies 2','two bodies 2','',(#383));")
        # ... and its links to the solids, numbered by another counter of the process, from 1 in each file
        links = (b"#376 = NEXT_ASSEMBLY_USAGE_OCCURRENCE('13','','',#5,#31,$);\n"
                 b"#725 = NEXT_ASSEMBLY_USAGE_OCCURRENCE('14','','',#5,#380,$);")
        self.assertEqual(name_step_product(links, 'two bodies'),
                         b"#376 = NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','','',#5,#31,$);\n"
                         b"#725 = NEXT_ASSEMBLY_USAGE_OCCURRENCE('2','','',#5,#380,$);")


if __name__ == '__main__':
    unittest.main()
