"""fast_edge_diff.py again on finished runs, two at a time: <run folder>/edges-NNN.txt against v0.5.16's STEP.

usage: python -I rediff.py <v0.5.16 STEP folder> <run folder>[:NNN,NNN...] [<run folder>[:...] ...]
"""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

here = Path(__file__).resolve().parent
scripts = Path(os.environ.get('FLATFACE_PACK_SCRIPTS')                # fusion-test-pack/scripts (pack_diag, edge_diff)
               or here.parent.parent.parent / 'fusion-test-pack' / 'scripts')
steps = Path(sys.argv[1]).resolve()
names = {path.name[:3]: path for path in steps.glob('*.step')}
jobs = []
for item in sys.argv[2:]:
    folder, _, keys = item.partition(':')
    folder = Path(folder).resolve()
    for sub in sorted(p for p in folder.iterdir() if p.is_dir() and p.name[:3] in names):
        if keys and sub.name[:3] not in keys.split(','):
            continue
        results = sorted(sub.glob('*/result.step'))
        if results:
            jobs.append((folder, sub.name[:3], results[0]))


def run(job):
    folder, key, step = job
    done = subprocess.run([sys.executable, '-I', str(here / 'fast_edge_diff.py'), str(scripts), str(names[key]),
                           str(step)], capture_output=True, text=True, errors='replace')
    lines = [line for line in done.stdout.splitlines()
             if line.strip() and not line.startswith(('**', ' **')) and 'Statistics' not in line
             and 'Transfer' not in line and 'WorkSession' not in line and 'Step File' not in line]
    (folder / f'edges-{key}.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return f'{folder.name} {key}: {lines[-1] if lines else "exit " + str(done.returncode)}'


with ThreadPoolExecutor(2) as pool:
    for line in pool.map(run, jobs):
        print(line, flush=True)
print('finished', flush=True)
