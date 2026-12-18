"""After refillet.py in a batch folder: analytic rewrite of near-cylinder/torus B-spline blend faces, bicubic refit of
the remaining B-spline blend faces (the trigger worker's ../bicubic/bicubic_step.py), blend list, face list, STL check
against the result and v0.5.16.

usage: python -I post.py <part folder> <stl> <v0.5.16 step> <name>
expects <folder>/p-sharp.step, p-surfaces.json, p-features.json, p-steps.json, p-occ.step
writes  <folder>/features.step, sharp.step, blends.json, faces.json, check.json, bicubic.json

(opt-in, the part's config.json "post_volume_guard") the analytic rewrite is dropped, and the B-spline faces kept, when
it changes the solid's validity, its solid count or its volume past 0.01 mm3 + 2 um x the rewritten faces' area
(014 arm: 12 faces rewritten as tori, -4,974 mm3). The decision goes to <folder>/p-ana-guard.json.
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(1, os.path.join(HERE, '..', 'bicubic'))
import frlib as fl  # noqa: E402
from blendfind import load_surfaces  # noqa: E402
from blendfit import face_surface_index  # noqa: E402


def _start(cmd):
    """subprocess.Popen of a step (under harness/jobrun.py when PERF_JOBRUN names it, as _run does)."""
    jobrun = os.environ.get('PERF_JOBRUN')
    if jobrun:
        script = os.path.basename(cmd[2])
        here = os.environ.get('PERF_POST_DIR', '.')
        k = 0
        while os.path.exists(os.path.join(here, 'post.job-%s-%d.json' % (script, k))):
            k += 1
        open(os.path.join(here, 'post.job-%s-%d.json' % (script, k)), 'w').close()   # taken
        cmd = [cmd[0], '-I', jobrun, '--out', os.path.join(here, 'post.job-%s-%d.json' % (script, k)), '--tag', script,
               '--'] + list(cmd)
    return subprocess.Popen(cmd)


def analytic_guard(p):
    """(drop, facts): whether toanalytic.py's rewrite <p>-ana.step changed <p>-occ.step's validity, solid count or volume
    past 0.01 mm3 + 2 um x the rewritten faces' area + 1e-6 x the part's volume (ShapeFix and the STEP round trip move
    it that much with nothing rewritten: 013, -0.014 mm3 of 110,149)"""
    a = fl.check(fl.read_step(p + '-occ.step'))
    b = fl.check(fl.read_step(p + '-ana.step'))
    rep = json.load(open(p + '-ana.step.json')) if os.path.exists(p + '-ana.step.json') else {}
    area = sum(float(x.get('area') or 0.0) for x in rep.get('faces', [])
               if str(x.get('outcome', '')).startswith('rewritten'))
    allowance = 0.01 + 0.002 * area + 1e-6 * abs(float(a['volume']))
    change = float(b['volume']) - float(a['volume'])
    drop = bool((a['valid'] and not b['valid']) or a['solids'] != b['solids'] or abs(change) > allowance)
    return drop, {'occ': a, 'ana': b, 'rewritten_area': area, 'allowance': allowance, 'volume_change': change,
                  'dropped': drop}


def main():
    d, stl, v516, name = sys.argv[1:5]
    p = os.path.join(d, 'p')
    surfs = load_surfaces(p + '-surfaces.json')
    sharp = fl.read_step(p + '-sharp.step')
    signs = {}
    for f in fl.items(sharp, fl.TopAbs_FACE):
        k, sg = face_surface_index(f, surfs)
        if k >= 0 and sg:
            signs.setdefault(k, sg)
    json.dump({'signs': signs}, open(p + '-signs.json', 'w'))
    feats = json.load(open(p + '-features.json'))['features']
    radii = sorted({float(f['radius']) for f in feats if f['type'] == 'fillet'})
    py = sys.executable
    if radii:
        subprocess.run([py, '-I', os.path.join(HERE, 'toanalytic.py'), p + '-occ.step', p + '-surfaces.json',
                        p + '-signs.json', ','.join('%g' % r for r in radii), p + '-ana.step'], check=False)
    cfg_path = os.path.join(d, 'config.json')
    if os.path.exists(p + '-ana.step') and os.path.exists(cfg_path) and json.load(open(cfg_path)).get('post_volume_guard'):
        drop, facts = analytic_guard(p)
        json.dump(fl.jsonable(facts), open(p + '-ana-guard.json', 'w'), indent=1)
        if drop:
            os.replace(p + '-ana.step', p + '-ana-dropped.step')
            print('analytic rewrite dropped: volume %+.4f mm3 (allowance %.4f), valid %s -> %s, solids %s -> %s' % (
                facts['volume_change'], facts['allowance'], facts['occ']['valid'], facts['ana']['valid'],
                facts['occ']['solids'], facts['ana']['solids']), flush=True)
    ana = p + '-ana.step' if os.path.exists(p + '-ana.step') else p + '-occ.step'
    try:
        from bicubic_step import refit_step
        report = refit_step(ana, os.path.join(d, 'features.step'), 1e-3)
        json.dump(fl.jsonable(report), open(os.path.join(d, 'bicubic.json'), 'w'), indent=1)
    except Exception as error:      # noqa: BLE001
        print('bicubic refit failed: %s; keeping the analytic file' % error)
        shutil.copyfile(ana, os.path.join(d, 'features.step'))
    shutil.copyfile(p + '-sharp.step', os.path.join(d, 'sharp.step'))
    together = os.environ.get('FEATURE_POST_PARALLEL', '1') != '0'   # the last three steps at once
    started = []
    _run_or_start = (lambda cmd, check=False: started.append(_start(cmd))) if together else subprocess.run
    _run_or_start([py, '-I', os.path.join(HERE, 'handoff.py'), 'blends', p + '-features.json', p + '-steps.json',
                    p + '-signs.json', p + '-surfaces.json', os.path.join(d, 'sharp.step'), os.path.join(d, 'blends.json')],
                   check=False)
    _run_or_start([py, '-I', os.path.join(HERE, 'handoff.py'), 'faces', os.path.join(d, 'features.step'),
                    os.path.join(d, 'faces.json'), 'x', os.path.join(d, 'sharp.step')], check=False)
    _run_or_start([py, '-I', os.path.join(HERE, 'checkpart.py'), stl, os.path.join(d, 'features.step'), v516,
                    '--json', os.path.join(d, 'check.json'), '--where', '12'], check=False)

    for process in started:
        process.wait()


if __name__ == '__main__':
    main()
