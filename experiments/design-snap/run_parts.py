"""Run the engine copy's whole pipeline (Benchmark-Rebuild) on STL-surface parts of the v0.5.16 release record, two
at a time, then measure each result against its STL and diff its edges against v0.5.16's STEP.

usage: python -I run_parts.py <engine folder> <v0.5.16 run record folder> <v0.5.16 STEP folder> <out folder>
                              [--only NNN,...] [--jobs 2] [--timeout S] [--off] [--resume]
Per part: <out>/<NNN>/ (report.json, result.step), <out>/<NNN>.log, <out>/snap-<NNN>.json (the pass's report),
<out>/measure-<NNN>.json, <out>/edges-<NNN>.txt; one line per part in <out>/done.txt. The edges are diffed with
fast_edge_diff.py (edge_diff.py's output, fast at thousands of faces). With --resume a part already built is not built
again, and one already measured is not measured again.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

OTHERS = ('004', '005', '006', '007', '008', '010', '011', '017', '019', '022', '023', '024', '025', '026', '027')

parser = argparse.ArgumentParser()
parser.add_argument('engine')
parser.add_argument('record')
parser.add_argument('steps')
parser.add_argument('out')
parser.add_argument('--only')
parser.add_argument('--jobs', type=int, default=2)
parser.add_argument('--timeout', type=float, default=2400)
parser.add_argument('--off', action='store_true', help='the pass off (v0.5.16 output)')
parser.add_argument('--resume', action='store_true', help='keep builds and measurements already made')
args = parser.parse_args()
here = Path(__file__).resolve().parent
engine, record, steps, out = (Path(p).resolve() for p in (args.engine, args.record, args.steps, args.out))
scripts = Path(os.environ.get('FLATFACE_PACK_SCRIPTS')                # fusion-test-pack/scripts (pack_diag, edge_diff)
               or here.parent.parent.parent / 'fusion-test-pack' / 'scripts')
out.mkdir(parents=True, exist_ok=True)
wanted = args.only.split(',') if args.only else list(OTHERS)
jobs = []
for folder in sorted(record.iterdir()):
    if folder.name[:3] in wanted and (folder / 'report.json').exists():
        report = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
        jobs.append((folder.name[:3], folder.name, report['source']['path']))
# the heaviest first, so that two long ones do not end up last together
jobs.sort(key=lambda job: -os.path.getsize(job[2]))


def run(job):
    key, name, stl = job
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', PYTHONDONTWRITEBYTECODE='1',
               FLATFACE_DESIGN_SNAP='0' if args.off else '1')
    if not args.off:
        env['FLATFACE_DESIGN_SNAP_REPORT'] = str(out / f'snap-{key}.json')
    started = time.time()
    status = 'ok'
    built_before = args.resume and any((out / key).glob('*/result.step')) and any((out / key).glob('*/report.json'))
    try:
        if built_before:
            status = 'ok (built before)'
            raise StopIteration
        with open(out / f'{key}.log', 'w', encoding='utf-8') as log:
            done = subprocess.run([sys.executable, '-I', 'scripts/Benchmark-Rebuild.py', stl, '--output', str(out / key),
                                   '--jobs', '1'], cwd=engine, env=env, stdout=log, stderr=subprocess.STDOUT,
                                  timeout=args.timeout)
        if done.returncode:
            status = f'build exit {done.returncode}'
    except subprocess.TimeoutExpired:
        status = 'build timed out'
    except StopIteration:
        pass
    built = time.time() - started
    results = sorted((out / key).glob('*/result.step'))
    notes = []
    if results:
        step = str(results[0])
        if args.resume and (out / f'measure-{key}.json').exists():
            notes.append('measured before')
        else:
            measured = subprocess.run([sys.executable, '-I', str(here / 'measure.py'), stl, step, '--json',
                                       str(out / f'measure-{key}.json')], capture_output=True, text=True,
                                      errors='replace', env=env, timeout=args.timeout)
            notes.append('measured' if measured.returncode == 0 else f'measure exit {measured.returncode}')
        reference = steps / f'{name}.step'
        if reference.exists():
            diffed = subprocess.run([sys.executable, '-I', str(here / 'fast_edge_diff.py'), str(scripts),
                                     str(reference), step], capture_output=True, text=True, errors='replace', env=env,
                                    timeout=args.timeout)
            lines = [line for line in diffed.stdout.splitlines()
                     if line.strip() and not line.startswith(('**', ' **')) and 'Statistics' not in line
                     and 'Transfer' not in line and 'WorkSession' not in line and 'Step File' not in line]
            (out / f'edges-{key}.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
            notes.append(lines[-1] if lines else f'edge diff exit {diffed.returncode}')
    else:
        notes.append('no result.step')
    line = f'{key} {name}: {status}, build {built:.0f} s; ' + '; '.join(notes)
    with open(out / 'done.txt', 'a', encoding='utf-8') as handle:
        handle.write(line + '\n')
    print(line, flush=True)
    return line


with ThreadPoolExecutor(args.jobs) as pool:
    list(pool.map(run, jobs))
with open(out / 'done.txt', 'a', encoding='utf-8') as handle:
    handle.write('finished\n')
