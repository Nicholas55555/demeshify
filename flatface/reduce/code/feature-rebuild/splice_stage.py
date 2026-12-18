"""Opt-in post-stage for the feature rebuild: local acceptance by a seam-safe splice (Option A).

For a part the route did not accept, it tries seam_splice.py on the kept pass's features.step against 0.6.1:
  - separate boxes (overlap allowed) and merged boxes (overlapping boxes become their bounding box), each in its own
    process, each judged by the route's checkpart.py and batch.py's acceptance rule;
  - after each mode, faces split by the seams on one plane or cylinder are merged back (seam_merge.py: a Fusion offset
    of such a plane otherwise leaves a step, 013 v1) and the merged file is checked again; the merged file is used
    when it is accepted;
  - keeps the accepted result with the fewest faces.
Never worse: if no mode is accepted, nothing changes; the part keeps what the route gave it.

usage (the route's stage convention):
  python -I splice_stage.py <part folder> <stl> <v0.5.16 step> <name> [--modes separate,merged] [--seam-tol 0.005]
                            [--fuzzy 0.006] [--max-grow 60]
  <part folder> holds the pass the route kept: features.step and check.json (a kept second pass: <part>/second).
writes <part folder>/splice/<mode>/ (the splice STEP, its report and its check.json) and
       <part folder>/splice/splice.json = {"chosen": mode or null, "result": <step>, "check": {...}, "modes": {...}}
exit 0: a splice was accepted (result in splice.json; the caller copies it as the part's output),
     2: no mode was accepted, 3: error.

Wiring into batch.py (a sketch for the feature session; not applied by the review):
    if not accepted and part.get('config', {}).get('local_splice'):
        kept = os.path.join(d, 'second') if row.get('kept') == 'second' else d
        code, secs, peak = run([PY, '-I', SPLICE_STAGE, kept, part['stl'], part['v516'], name], log, STEP_TIMEOUT)
        if code == 0:
            sj = json.load(open(os.path.join(kept, 'splice', 'splice.json')))
            chosen, accepted = sj['result'], True
            row['route_note'] = 'local splice (%s boxes)' % sj['chosen']
Then the route's 10 % face rule (deliverable) applies as for any accepted rebuild.
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import json
import os
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
FR = os.path.normpath(os.path.join(HERE, '..', 'feature-rebuild'))


def checkpart(stl, step, ref, out_json, cache):
    """the route's checkpart.py on a file, judged by batch.py's rule and the app's 10 % face rule"""
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', FEATURE_CHECK_CACHE=cache)
    subprocess.run([PY, '-I', '-B', os.path.join(FR, 'checkpart.py'), stl, step, ref, '--json', out_json, '--where',
                    '12'], env=env, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not os.path.exists(out_json):
        return None
    c = json.load(open(out_json))
    r = c['result']
    sv, sm = r['stl_vertex_distance'], r.get('surface_misses', {})
    ref_faces = c['reference']['faces']
    accepted = bool(r['valid'] and r['solids'] == c['reference']['solids'] and sv['max'] <= 0.005
                    and sm.get('over', 1) == 0)
    return {'faces': r['faces'], 'ref_faces': ref_faces, 'valid': r['valid'], 'solids': r['solids'],
            'missed': sv['over_5um'], 'stl_max_um': round(1000 * sv['max'], 1), 'surface_over': sm.get('over'),
            'accepted': accepted, 'deliverable': bool(accepted and r['faces'] <= 0.9 * ref_faces),
            'gap_edges': r['gap_edges'], 'worst_gap': r['worst_gap'], 'volume': r['volume'],
            'ref_volume': c['reference']['volume']}


def main():
    args = sys.argv[1:]

    def take(flag, default):
        if flag in args:
            k = args.index(flag)
            v = args[k + 1]
            del args[k:k + 2]
            return v
        return default

    modes = take('--modes', 'separate,merged').split(',')
    seam_tol = take('--seam-tol', '0.005')
    fuzzy = take('--fuzzy', '0.006')
    max_grow = take('--max-grow', '60')
    # (feature session, 2026-12-12; 027's R4 hole passed Fusion with them) seeds besides the misses: thin faces of
    # the rebuild (width below --slivers mm); a box cutting a round face under --whole-rounds mm across takes the
    # whole face; near-contacts (--near mm, off)
    slivers = take('--slivers', '0.02')
    whole_rounds = take('--whole-rounds', '20')
    near = take('--near', '0')
    folder, stl, v516, name = args[:4]
    # absolute paths, so splice.json's "result" does not depend on the caller's working folder (the feature
    # session's hook passes an absolute folder; this makes a relative one safe too)
    folder, stl, v516 = os.path.abspath(folder), os.path.abspath(stl), os.path.abspath(v516)
    rebuilt = os.path.join(folder, 'features.step')
    out = os.path.join(folder, 'splice')
    os.makedirs(out, exist_ok=True)
    summary = {'rebuilt': rebuilt, 'reference': v516, 'modes': {}, 'chosen': None, 'result': None, 'check': None,
               'slivers': float(slivers), 'whole_rounds': float(whole_rounds), 'near': float(near)}
    if not os.path.exists(rebuilt):
        summary['error'] = 'no features.step'
        json.dump(summary, open(os.path.join(out, 'splice.json'), 'w'), indent=1)
        return 3
    best = None
    for mode in modes:
        t = time.perf_counter()
        d = os.path.join(out, mode)
        cmd = [PY, '-I', '-B', os.path.join(HERE, 'seam_splice.py'), rebuilt, v516, stl, d, '--name', name,
               '--seam-tol', seam_tol, '--fuzzy', fuzzy, '--max-grow', max_grow,
               '--merge', 'yes' if mode == 'merged' else 'no', '--slivers', slivers, '--whole-rounds', whole_rounds,
               '--near', near, '--fr', FR]
        with open(os.path.join(out, mode + '.log'), 'w', encoding='utf-8') as g:
            code = subprocess.run(cmd, stdout=g, stderr=subprocess.STDOUT, env=dict(os.environ,
                                  OPENBLAS_NUM_THREADS='1')).returncode
        rep_path = os.path.join(d, name + '-splice.json')
        rep = json.load(open(rep_path)) if os.path.exists(rep_path) else {'outcome': 'no report (exit %s)' % code}
        chk = rep.get('check')
        step = os.path.join(d, name + '-splice.step')
        row = {'outcome': rep.get('outcome'), 'check': chk, 'boxes': len(rep.get('boxes') or [])}
        if os.path.exists(step):
            merged = os.path.join(d, name + '-splice-merged.step')
            with open(os.path.join(out, mode + '-merge.log'), 'w', encoding='utf-8') as g:
                subprocess.run([PY, '-I', '-B', os.path.join(HERE, 'seam_merge.py'), step, merged, '--fr', FR], stdout=g,
                               stderr=subprocess.STDOUT, env=dict(os.environ, OPENBLAS_NUM_THREADS='1'))
            if os.path.exists(merged):
                mchk = checkpart(stl, merged, v516, os.path.join(d, name + '-merged-check.json'),
                                 os.path.join(out, 'check-cache'))
                row['merged_check'] = mchk
                if mchk and mchk.get('accepted'):
                    chk, step = mchk, merged
        row['seconds'] = round(time.perf_counter() - t, 1)
        summary['modes'][mode] = row
        if chk and chk.get('accepted') and (best is None or chk['faces'] < best[1]['faces']):
            best = (mode, chk, step)
    if best:
        summary['chosen'], summary['check'], summary['result'] = best[0], best[1], best[2]
    json.dump(summary, open(os.path.join(out, 'splice.json'), 'w'), indent=1)
    print(json.dumps({k: summary[k] for k in ('chosen', 'result', 'check')}))
    return 0 if best else 2


if __name__ == '__main__':
    sys.exit(main())
