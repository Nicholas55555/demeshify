"""measure.py on v0.5.16's STEP of each part, against its STL, two at a time: <out>/v0516-measure-NNN.json.

usage: python -I measure_v0516.py <v0.5.16 run record folder> <v0.5.16 STEP folder> <out folder> NNN[,NNN...]
"""
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

here = Path(__file__).resolve().parent
record, steps, out = (Path(p).resolve() for p in sys.argv[1:4])
keys = sys.argv[4].split(',')
jobs = []
for folder in sorted(record.iterdir()):
    if folder.name[:3] in keys and (folder / 'report.json').exists():
        stl = json.loads((folder / 'report.json').read_text(encoding='utf-8'))['source']['path']
        jobs.append((folder.name[:3], stl, steps / f'{folder.name}.step'))
jobs.sort(key=lambda job: -Path(job[1]).stat().st_size)


def run(job):
    key, stl, step = job
    target = out / f'v0516-measure-{key}.json'
    if target.exists():
        return f'{key} measured before'
    started = time.time()
    done = subprocess.run([sys.executable, '-I', str(here / 'measure.py'), stl, str(step), '--json', str(target)],
                          capture_output=True, text=True, errors='replace')
    return f'{key} exit {done.returncode} {time.time() - started:.0f} s'


with ThreadPoolExecutor(2) as pool:
    for line in pool.map(run, jobs):
        print(line, flush=True)
with open(out / 'v0516-measure.done', 'w', encoding='utf-8') as handle:
    handle.write('finished\n')
