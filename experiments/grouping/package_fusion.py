"""Package a run's results for the Fusion checks.

usage: python -I package_fusion.py <run dir> <out dir> [part ...]

For every part of the run that has a result STEP (or the parts named): copy it as <part>-grouped.step, write its
bicubic variant (<part>-grouped-bicubic.step: the new B-spline faces refitted as plain C2 bicubics within 1 um by
../bicubic/bicubic_step.py, which is how Fusion writes its own fillets), and for both list the new faces with a
point on each (mm), area (mm2), outward normal and neighbours (faces_for_fusion.py). Writes index.json with paths
and SHA-256.
"""
import glob
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', '..', '..', '..'))
PY = os.path.join(ROOT, '.build-venv', 'Scripts', 'python.exe')
V0516 = os.path.join(ROOT, 'release', 'cad-check', 'v0.5.16-preview', 'real-parts')
BICUBIC = os.path.join(HERE, 'bicubic_new.py')      # refits only the pass's own faces (not v0.5.16's pipes)


def run(args):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', OPENBLAS_NUM_THREADS='1')
    r = subprocess.run([PY, '-I'] + args, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        print(r.stdout[-2000:], r.stderr[-2000:])
    return r.returncode


def main():
    run_dir, out = sys.argv[1], sys.argv[2]
    parts = sys.argv[3:] or sorted(os.path.basename(p)[:-5] for p in glob.glob(os.path.join(run_dir, '*.step')))
    os.makedirs(out, exist_ok=True)
    index = []
    for part in parts:
        src = os.path.join(run_dir, part + '.step')
        if not os.path.exists(src):
            continue
        old = os.path.join(V0516, part + '.step')
        exact = os.path.join(out, part + '-grouped.step')
        shutil.copyfile(src, exact)
        run([os.path.join(HERE, 'faces_for_fusion.py'), exact, old, exact[:-5] + '.faces.json'])
        bic = os.path.join(out, part + '-grouped-bicubic.step')
        rc = run([BICUBIC, exact, exact[:-5] + '.faces.json', bic, '--tolerance', '1e-3', '--report',
                  bic[:-5] + '.bicubic-report.json'])
        entry = dict(part=part, exact=json.load(open(exact[:-5] + '.faces.json', encoding='utf-8')))
        if rc == 0 and os.path.exists(bic):
            run([os.path.join(HERE, 'faces_for_fusion.py'), bic, old, bic[:-5] + '.faces.json'])
            entry['bicubic'] = json.load(open(bic[:-5] + '.faces.json', encoding='utf-8'))
        summary = dict(part=part)
        for k in ('exact', 'bicubic'):
            if k in entry:
                e = entry[k]
                summary[k] = dict(step=e['step'], sha256=e['sha256'], faces=e['faces'], v0516_faces=e['v0516_faces'],
                                  new_faces=len(e['new_faces']), faces_json=e['step'][:-5] + '.faces.json')
        index.append(summary)
        print(json.dumps(summary))
    with open(os.path.join(out, 'index.json'), 'w', encoding='utf-8') as fh:
        json.dump(index, fh, indent=1)


if __name__ == '__main__':
    main()
