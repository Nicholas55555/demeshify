"""One warm helper builds several parts in a row, once with the engine copy before the per-part fix (engine-dev, round 5
as run) and once with it (engine), both at once. Each part's STEP is then compared with the one round 5 built for it in
a process of its own: the data section byte for byte (the header holds the time), and edge by edge (fast_edge_diff.py).

usage: python -I warm_check.py <out folder> <round-5 runs folder> NNN=<stl> [NNN=<stl> ...] [--engines old=engine-dev,new=engine]
The reference for NNN is <round-5 runs folder>/NNN/*/result.step. Writes <out>/<name>/ (Benchmark-Rebuild's folders),
<out>/<name>.log, <out>/edges-<name>-NNN.txt and <out>/summary.txt.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
scripts = Path(os.environ.get('FLATFACE_PACK_SCRIPTS')                # fusion-test-pack/scripts (pack_diag, edge_diff)
               or here.parent.parent.parent / 'fusion-test-pack' / 'scripts')
parser = argparse.ArgumentParser()
parser.add_argument('out')
parser.add_argument('reference')
parser.add_argument('parts', nargs='+')
parser.add_argument('--engines', default='old=engine-dev,new=engine')
args = parser.parse_args()
out, reference = Path(args.out).resolve(), Path(args.reference).resolve()
out.mkdir(parents=True, exist_ok=True)
parts = [part.split('=', 1) for part in args.parts]
engines = [item.split('=', 1) for item in args.engines.split(',')]
env = dict(os.environ, OPENBLAS_NUM_THREADS='1', PYTHONDONTWRITEBYTECODE='1', FLATFACE_DESIGN_SNAP='1')
env.pop('FLATFACE_DESIGN_SNAP_REPORT', None)

running = []
for name, folder in engines:                    # two builds at once, one warm helper each
    log = open(out / f'{name}.log', 'w', encoding='utf-8')
    command = [sys.executable, '-I', 'scripts/Benchmark-Rebuild.py', *[stl for _, stl in parts], '--output',
               str(out / name), '--jobs', '1', '--warm-helpers', '--warm-helper-min-triangles', '0']
    running.append((name, log, subprocess.Popen(command, cwd=here / folder, env=env, stdout=log,
                                                stderr=subprocess.STDOUT)))
lines = []
for name, log, process in running:
    process.wait()
    log.close()
    text = (out / f'{name}.log').read_text(encoding='utf-8', errors='replace')
    starts = [line for line in text.splitlines() if line.startswith('warm helpers started')]
    lines.append(f'{name}: benchmark exit {process.returncode}; {starts[-1] if starts else "no warm helper line"}')


def data_of(path):
    content = Path(path).read_bytes()
    at = content.find(b'DATA;')
    return content[at:] if at >= 0 else content


for name, _ in engines:
    for index, (key, _) in enumerate(parts, 1):
        built = sorted((out / name).glob(f'{index:03d}-*'))
        step = built[0] / 'result.step' if built else None
        if step is None or not step.exists():
            lines.append(f'{name} {key}: no result.step')
            continue
        report = json.loads((step.parent / 'report.json').read_text(encoding='utf-8'))
        helper = report.get('stage_performance', {}).get('rebuild_on_mesh', {}).get('helper', 'in the rebuild process')
        ref = sorted((reference / key).glob('*/result.step'))[0]
        same = data_of(ref) == data_of(step)
        diffed = subprocess.run([sys.executable, '-I', str(here / 'fast_edge_diff.py'), str(scripts), str(ref), str(step)],
                                capture_output=True, text=True, errors='replace', env=env)
        kept = [line for line in diffed.stdout.splitlines()
                if line.strip() and not line.startswith(('**', ' **')) and 'Statistics' not in line
                and 'Transfer' not in line and 'WorkSession' not in line and 'Step File' not in line]
        (out / f'edges-{name}-{key}.txt').write_text('\n'.join(kept) + '\n', encoding='utf-8')
        lines.append(f'{name} {key}: helper {helper}; data section {"identical" if same else "DIFFERS"} to round 5; '
                     f'{kept[-1] if kept else "edge diff exit %d" % diffed.returncode}')
(out / 'summary.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
print('\n'.join(lines))
