"""Run the feature-rebuild route from a snapshot (snapshot_feature.py) with every process under jobrun.py, as the
worker's chain runs it: batch.py over the parts one at a time, then hybrid.py (the splice) on the parts that failed.

usage: python -I run_feature_profile.py --snapshot <snapshot folder> --parts <parts.json> --out <new folder>
                                        [--only name,name] [--mem-gb 20] [--no-splice]

Writes <out>/ as batch.py does (one folder per part, summary.json/md), plus every process's facts beside its log
(<log>.job-<script>-<n>.json; post.py's children as <part>/post.job-<script>-<n>.json), <out>/batch.job.json and
<out>/hybrid.job.json for the two drivers, and <out>/parts.json (the list as run).
"""
import argparse
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE = Path(os.environ.get('PERF_PACKAGE_ROOT') or HERE.parents[4])
PY = Path(os.environ.get('PERF_PYTHON') or PACKAGE / '.build-venv' / 'Scripts' / 'python.exe')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--snapshot', required=True)
    ap.add_argument('--parts', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--only')
    ap.add_argument('--mem-gb', default='20')
    ap.add_argument('--no-splice', action='store_true')
    a = ap.parse_args()
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    fr = Path(a.snapshot).resolve() / 'feature-rebuild'
    parts = out / 'parts.json'
    shutil.copyfile(a.parts, parts)
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', PYTHONDONTWRITEBYTECODE='1',
               PERF_JOBRUN=str(HERE / 'jobrun.py'), PERF_PACKAGE_ROOT=str(PACKAGE))
    only = ['--only', a.only] if a.only else []

    def step(name, cmd):
        t0 = time.time()
        with open(out / f'{name}.log', 'w', encoding='utf-8') as log:
            code = subprocess.call([str(PY), '-I', str(HERE / 'jobrun.py'), '--out', str(out / f'{name}.job.json'),
                                    '--tag', name, '--'] + cmd, stdout=log, stderr=subprocess.STDOUT,
                                   cwd=str(PACKAGE), env=env)
        with open(out / 'progress.log', 'a', encoding='utf-8') as f:
            f.write('%s %s exit %s %.1f s\n' % (time.strftime('%H:%M:%S'), name, code, time.time() - t0))
        return code
    step('batch', [str(PY), '-I', str(fr / 'batch.py'), str(parts), str(out), '--jobs', '1', '--mem-gb', a.mem_gb]
         + only)
    if not a.no_splice:
        step('hybrid', [str(PY), '-I', str(fr / 'hybrid.py'), str(out), str(parts)] + only)
    with open(out / 'progress.log', 'a', encoding='utf-8') as f:
        f.write('%s all done\n' % time.strftime('%H:%M:%S'))


if __name__ == '__main__':
    main()
