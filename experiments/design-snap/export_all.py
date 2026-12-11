"""Write the design files of the 19 STL-surface parts (the v0.5.16 record's parts built on the STL surface), two at a
time, each in its own process with a time limit.

usage: python -I export_all.py <engine folder> <v0.5.16 run record folder> <out folder> [--jobs 2] [--only NNN,...]
"""
import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PARTS = ('004', '005', '006', '007', '008', '010', '011', '012', '014', '015', '016', '017', '019', '022', '023',
         '024', '025', '026', '027')

parser = argparse.ArgumentParser()
parser.add_argument('engine')
parser.add_argument('record')
parser.add_argument('out')
parser.add_argument('--jobs', type=int, default=2)
parser.add_argument('--only')
parser.add_argument('--timeout', type=float, default=1200)
args = parser.parse_args()
here = Path(__file__).resolve().parent
record, out = Path(args.record), Path(args.out)
out.mkdir(parents=True, exist_ok=True)
wanted = set(args.only.split(',')) if args.only else set(PARTS)
jobs = []
for folder in sorted(record.iterdir()):
    key = folder.name[:3]
    if key not in wanted or not (folder / 'report.json').exists():
        continue
    report = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
    route = (report.get('stages', {}).get('result') or {}).get('route')
    jobs.append((folder.name, report['source']['path'], route))


def run(job):
    name, stl, route = job
    started = time.time()
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', PYTHONDONTWRITEBYTECODE='1', FLATFACE_DESIGN_TANGENT_FIT='0',
               FLATFACE_DESIGN_AXES='1')
    try:
        done = subprocess.run([sys.executable, '-I', str(here / 'export_design.py'), args.engine, stl,
                               str(out / f'{name}-design.json'), '--part', name],
                              capture_output=True, text=True, errors='replace', env=env, timeout=args.timeout)
        tail = (done.stdout.strip().splitlines() or [''])[-1] if done.returncode == 0 else done.stderr.strip()[-400:]
        status = 'ok' if done.returncode == 0 else f'failed ({done.returncode})'
    except subprocess.TimeoutExpired:
        status, tail = 'timed out', ''
    line = f'{name} [{route}] {status} {time.time() - started:.0f} s: {tail}'
    print(line, flush=True)
    return line


with ThreadPoolExecutor(args.jobs) as pool:
    lines = list(pool.map(run, jobs))
(out / 'export.log').write_text('\n'.join(lines) + '\n', encoding='utf-8')
