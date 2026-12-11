"""detect.py on every part of a feature-rebuild parts list, one at a time, at below-normal priority.

usage: python -I detect_all.py <parts.json> <out folder> [--route-runs <folder with <part>/p-surfaces.json>] [--only a,b]
Writes <out>/<part>-lettering.json for every part (an empty region list where there is none), <out>/detect.log and
<out>/index.json (one row per part).
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
parser = argparse.ArgumentParser()
parser.add_argument('parts')
parser.add_argument('out')
parser.add_argument('--route-runs')
parser.add_argument('--only')
args = parser.parse_args()
if os.name == 'nt':                                    # below normal, children included: other sessions measure times
    import ctypes
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
out = Path(args.out)
out.mkdir(parents=True, exist_ok=True)
parts = json.load(open(args.parts, encoding='utf-8'))
wanted = set(args.only.split(',')) if args.only else None
env = dict(os.environ, OPENBLAS_NUM_THREADS='1', PYTHONDONTWRITEBYTECODE='1')
index = []
with open(out / 'detect.log', 'w', encoding='utf-8') as log:
    for part in parts:
        name = part['name']
        if wanted and name not in wanted and name[:3] not in wanted:
            continue
        target = out / f'{name}-lettering.json'
        command = [sys.executable, '-I', str(here / 'detect.py'), part['stl'], str(target), '--name', name,
                   '--v516', part['v516']]
        if args.route_runs:
            surfaces = Path(args.route_runs) / name / 'p-surfaces.json'
            if surfaces.exists():
                command += ['--surfaces', str(surfaces)]
        done = subprocess.run(command, capture_output=True, text=True, errors='replace', env=env)
        log.write(f'== {name} (exit {done.returncode})\n{done.stdout}{done.stderr[-2000:]}\n')
        log.flush()
        row = {'part': name, 'exit': done.returncode}
        if done.returncode == 0:
            report = json.load(open(target, encoding='utf-8'))
            row.update(regions=len(report['regions']), triangles=len(report['triangles_all']),
                       stl_triangles=report['stl']['triangles'], drop_faces=len(report.get('drop_faces', [])),
                       route_surfaces=report.get('route_surfaces'),
                       not_lettering=len(report['relief_not_lettering']),
                       summary=[{k: r[k] for k in ('name', 'relief', 'depth_mm', 'levels_mm', 'components',
                                                   'footprint_area_mm2', 'triangle_count', 'median_solidity',
                                                   'max_wall_tilt_deg', 'open_rim_chains')} | {'host': r['host']}
                                for r in report['regions']])
        index.append(row)
        print(name, {k: v for k, v in row.items() if k != 'summary'}, flush=True)
json.dump(index, open(out / 'index.json', 'w', encoding='utf-8'), indent=1)
