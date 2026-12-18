"""Region stage for the merged pipeline (the feature session's batch runner): one part per call, in one process,
with no waiting inside (the runner gates memory and time).

Usage: python -I -B region_stage.py <0.6.1 step> <stl> <out dir> --name NAME [--kinds K,K,...] [--budget S]
       [--config config.json]
Default kinds: absorb,extrusion,analytic,fitted,pipe (multi-piece items stay off). The config (optional; command-line
flags win) may give {"kinds": "...", "budget_s": S, "passes": N}. With a budget no new item starts after S seconds:
the items kept so far stay, then the final checks run (about 1-3 minutes on the largest parts), so give the
pipeline's own cut-off a few minutes more than S.

Writes into <out dir>:
- <NAME>.step: the result (only when exit code 0);
- report.json: the loop's report (faces_before/after, rows, valid, self_check, ...);
- check.json: {'independent': check_result's report (every STL vertex against both solids: none farther than before
  beyond 5 um, valid, closed, self-check, solids), 'surface': check_surface's report (frlib.surface_misses on the
  faces the result added or changed, and on the 0.6.1 faces they replaced), 'passed': bool, 'why': ...}.
Exit codes: 0 result written and both checks passed; 2 nothing converted (no <NAME>.step); 3 error or a failed
check (no <NAME>.step).
"""
import json
import os
import shutil
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'vendor'))

DEFAULT_KINDS = 'absorb,extrusion,analytic,fitted,pipe'


def run(argv):
    step, stl, out = argv[0:3]
    name = argv[argv.index('--name') + 1] if '--name' in argv else os.path.splitext(os.path.basename(step))[0]
    cfg = json.load(open(argv[argv.index('--config') + 1])) if '--config' in argv else {}
    kinds = argv[argv.index('--kinds') + 1] if '--kinds' in argv else cfg.get('kinds', DEFAULT_KINDS)
    budget = argv[argv.index('--budget') + 1] if '--budget' in argv else cfg.get('budget_s')
    passes = cfg.get('passes')
    os.makedirs(out, exist_ok=True)
    final = os.path.join(out, name + '.step')
    if os.path.exists(final):
        os.remove(final)
    check_path = os.path.join(out, 'check.json')
    try:
        import rr_loop
        sys.argv = ['rr_loop.py', step, stl, out, '--name', name, '--kinds', kinds]
        if budget is not None:
            sys.argv += ['--budget', str(float(budget))]
        if passes is not None:
            sys.argv += ['--passes', str(int(passes))]
        rr_loop.main()
        rep = json.load(open(os.path.join(out, 'report.json')))
        res = os.path.join(out, 'result.step')
        if not rep.get('regions_converted'):
            if os.path.exists(res):
                os.remove(res)
            json.dump({'passed': False, 'why': 'nothing converted'}, open(check_path, 'w'), indent=1)
            return 2
        import check_result
        import check_surface
        c1 = os.path.join(out, 'check_independent.json')
        c2 = os.path.join(out, 'check_surface.json')
        sys.argv = ['check_result.py', stl, step, res, c1]
        check_result.main()
        sys.argv = ['check_surface.py', stl, step, res, c2]
        check_surface.main()
        r1, r2 = json.load(open(c1)), json.load(open(c2))
        why = []
        if not r1.get('never_worse'):
            why.append('independent check: worse')
        if r1['result_facts'].get('solids') != r1['input_facts'].get('solids'):
            why.append('solid count changed')
        if not r2.get('never_worse'):
            why.append('surface check: worse')
        if not rep.get('valid') or rep.get('self_check') is False and rep.get('self_check_input'):
            why.append('loop report: invalid or self-check lost')
        passed = not why
        json.dump({'independent': r1, 'surface': r2, 'passed': passed, 'why': '; '.join(why)},
                  open(check_path, 'w'), indent=1)
        if passed:
            shutil.move(res, final)
            return 0
        os.remove(res)
        return 3
    except Exception as exc:                                    # noqa: BLE001
        json.dump({'passed': False, 'why': 'error: %r' % exc, 'trace': traceback.format_exc()[-3000:]},
                  open(check_path, 'w'), indent=1)
        res = os.path.join(out, 'result.step')
        if os.path.exists(res):
            os.remove(res)
        return 3


if __name__ == '__main__':
    sys.exit(run(sys.argv[1:]))
