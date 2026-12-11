"""Run the prototype's blend fit on the inputs a rollout's blend fit had (its p-sharp.step, the STL, its
p-surfaces.json), part by part, and compare with what the rollout wrote: the blend-fit JSON field by field and the
feature list features_auto.py makes from it byte for byte (the feature list is all the later stages read of it).

usage: python -I verify_blendfit.py --proto <prototype folder> --rollout <rollout folder> --out <new folder>
                                    [--only name,name] [--jobs 12]
Per part: <out>/<part>/p-blendfit.json, features.json (from it), job.json (jobrun: wall, CPU, peak memory), the
comparison in <out>/<part>/compare.json; one line per part in <out>/summary.md.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE = Path(os.environ.get('PERF_PACKAGE_ROOT') or HERE.parents[5])
PY = Path(os.environ.get('PERF_PYTHON') or PACKAGE / '.build-venv' / 'Scripts' / 'python.exe')
JOBRUN = HERE.parents[1] / 'harness' / 'jobrun.py'


def blendfit_diff(a, b):
    """differences between two blend-fit JSONs; tangent_neighbours compared without empty lists (blendfit_par.py
    keeps worker 0's map, which holds an empty list for each face of the edges worker 0 happened to fit)."""
    out = []
    ra = {r['edge']: r for r in a['edges']}
    rb = {r['edge']: r for r in b['edges']}
    if set(ra) != set(rb):
        out.append('edges: %d vs %d' % (len(ra), len(rb)))
    for k in sorted(set(ra) & set(rb)):
        if ra[k] != rb[k]:
            keys = sorted(key for key in set(ra[k]) | set(rb[k]) if ra[k].get(key) != rb[k].get(key))
            out.append('edge %s: %s' % (k, keys))
    for key in ('signs', 'face_surfaces'):
        if a.get(key) != b.get(key):
            out.append(key)
    ta = {k: v for k, v in a.get('tangent_neighbours', {}).items() if v}
    tb = {k: v for k, v in b.get('tangent_neighbours', {}).items() if v}
    if ta != tb:
        out.append('tangent_neighbours')
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--proto', required=True)
    ap.add_argument('--rollout', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--only')
    ap.add_argument('--jobs', default='12')
    a = ap.parse_args()
    fr = Path(a.proto).resolve() / 'feature-rebuild'
    rollout, out = Path(a.rollout).resolve(), Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', PYTHONDONTWRITEBYTECODE='1', PERF_PACKAGE_ROOT=str(PACKAGE))
    only = set(a.only.split(',')) if a.only else None
    lines = ['| part | rollout blend fit s | prototype s (CPU s) | blend-fit JSON | features.json |', '|---|---|---|---|---|']
    for part in sorted(p for p in rollout.iterdir() if p.is_dir()):
        if only and part.name not in only:
            continue
        ref = part / 'p-blendfit.json'
        if not (ref.exists() and (part / 'p-sharp.step').exists() and (part / 'row.json').exists()):
            continue
        row = json.loads((part / 'row.json').read_text())
        d = out / part.name
        d.mkdir(exist_ok=True)
        mine = d / 'p-blendfit.json'
        cmd = [str(PY), '-I', str(JOBRUN), '--out', str(d / 'job.json'), '--tag', 'blendfit', '--',
               str(PY), '-I', str(fr / 'blendfit_par.py'), str(part / 'p-sharp.step'), row['stl'],
               str(part / 'p-surfaces.json'), str(mine), '--jobs', a.jobs]
        t0 = time.perf_counter()
        with open(d / 'log.txt', 'w', encoding='utf-8') as log:
            code = subprocess.call(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=str(PACKAGE), env=env)
        wall = time.perf_counter() - t0
        job = json.loads((d / 'job.json').read_text()) if (d / 'job.json').exists() else {}
        result = {'part': part.name, 'exit': code, 'wall_s': round(wall, 1), 'cpu_s': job.get('cpu_s'),
                  'rollout_s': row.get('stages', {}).get('blendfit', {}).get('seconds')}
        if code == 0 and mine.exists():
            A, B = json.loads(ref.read_text()), json.loads(mine.read_text())
            result['byte_identical'] = ref.read_bytes() == mine.read_bytes()
            result['blendfit_differences'] = blendfit_diff(A, B)
            feats = {}
            for tag, fit in (('rollout', ref), ('prototype', mine)):
                fo = d / ('features-%s.json' % tag)
                extra = part / 'extra-features.json'
                subprocess.call([str(PY), '-I', str(fr / 'features_auto.py'), row['v516'], str(part / 'p-surfaces.json'),
                                 str(fit), str(fo), str(extra) if extra.exists() else '-', part.name],
                                stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, cwd=str(PACKAGE), env=env)
                feats[tag] = fo.read_bytes() if fo.exists() else None
            result['features_identical'] = feats['rollout'] is not None and feats['rollout'] == feats['prototype']
            rollout_features = part / 'p-features.json'
            if rollout_features.exists():
                result['features_identical_to_rollout_file'] = rollout_features.read_bytes() == feats['prototype']
        (d / 'compare.json').write_text(json.dumps(result, indent=1))
        lines.append('| %s | %s | %.1f (%s) | %s | %s |' % (
            part.name, result['rollout_s'], wall, result.get('cpu_s'),
            'byte-identical' if result.get('byte_identical') else
            ('same (%s)' % 'tangent map empties only' if result.get('blendfit_differences') == [] else
             'DIFFERS %s' % result.get('blendfit_differences', 'no output')[:3]),
            'identical' if result.get('features_identical') else 'DIFFERS'))
        print(lines[-1], flush=True)
        (out / 'summary.md').write_text('\n'.join(lines) + '\n')


if __name__ == '__main__':
    main()
