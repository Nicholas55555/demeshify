"""export_extras.py on every part that has a full design file, two at a time.

usage: python -I export_extras_all.py <engine folder> <v0.5.16 run record folder> <v0.5.16 STEP folder>
                                      <folder with *-design.json> <out folder> [--only NNN,...]
"""
import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('engine')
parser.add_argument('record')
parser.add_argument('steps')
parser.add_argument('designs')
parser.add_argument('out')
parser.add_argument('--only')
args = parser.parse_args()
here = Path(__file__).resolve().parent
scripts = Path(os.environ.get('FLATFACE_PACK_SCRIPTS')                # fusion-test-pack/scripts (pack_diag, edge_diff)
               or here.parent.parent.parent / 'fusion-test-pack' / 'scripts')
record, steps, designs, out = (Path(p).resolve() for p in (args.record, args.steps, args.designs, args.out))
out.mkdir(parents=True, exist_ok=True)
wanted = args.only.split(',') if args.only else None
jobs = []
for design in sorted(designs.glob('*-design.json')):
    name = design.name[:-len('-design.json')]
    if wanted and name[:3] not in wanted:
        continue
    folder = record / name
    stl = json.loads((folder / 'report.json').read_text(encoding='utf-8'))['source']['path']
    jobs.append((name, stl, design, steps / f'{name}.step'))
jobs.sort(key=lambda job: -os.path.getsize(job[1]))


def run(job):
    name, stl, design, step = job
    started = time.time()
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', PYTHONDONTWRITEBYTECODE='1')
    done = subprocess.run([sys.executable, '-I', str(here / 'export_extras.py'), args.engine, stl, str(design), str(step),
                           str(scripts), str(out)], capture_output=True, text=True, errors='replace', env=env,
                          timeout=1800)
    lines = [line for line in done.stdout.splitlines() if line.startswith(name)]
    tail = lines[-1] if lines and done.returncode == 0 else done.stderr.strip()[-600:]
    return f'{name}: exit {done.returncode} {time.time() - started:.0f} s: {tail}'


with ThreadPoolExecutor(2) as pool:
    results = list(pool.map(run, jobs))
(out / 'export.log').write_text('\n'.join(results) + '\n', encoding='utf-8')
print('\n'.join(results))
