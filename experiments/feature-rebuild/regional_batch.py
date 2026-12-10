"""The universal prototype over a list of parts: per part regional.py (region-only rebuild on top of v0.5.16), then
post.py (analytic rewrite, bicubic refit, blend list, face list, STL check). The part's output is the result when the
whole-part check passes (it should: rejected regions keep v0.5.16's faces), else v0.5.16's file.

usage: python -I regional_batch.py <parts.json> <out folder> [--jobs 1] [--only name,name] [--mem-gb 8]
       [--region-jobs 4] [--grid 0] [--worker-gb 4]
(--jobs parts at once; --region-jobs regions at once within a part, each a worker process)
Writes <out>/<name>/ (regions.json, features.step, blends.json, faces.json, check.json, <name>.step, row.json,
log.txt) and <out>/summary.json + summary.md.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import batch  # noqa: E402
from batch import PY, run, table  # noqa: E402


REGION_OPTS = []


def one(part, out_root):
    name = part['name']
    d = os.path.join(out_root, name)
    os.makedirs(d, exist_ok=True)
    log = os.path.join(d, 'log.txt')
    open(log, 'w').close()
    row = {'name': name, 'stl': part['stl'], 'v516': part['v516'], 'stages': {}, 'route_kind': 'regional'}
    t0 = time.perf_counter()
    cfg = os.path.join(d, 'config.json')
    json.dump(part.get('config', {}), open(cfg, 'w'))
    cfg_full = dict(part.get('config', {}))
    lite = os.path.join(HERE, 'design-snap-input', 'lite', name)
    if os.path.exists(lite + '-planes.json') or os.path.exists(lite + '-design-lite.json'):
        cfg_full['design_lite'] = lite           # the design-snap worker's lite files: planes, strip walls
    elif part.get('design_file'):
        cfg_full['design_file'] = part['design_file']
    json.dump(cfg_full, open(cfg, 'w'))
    extra = os.path.join(d, 'extra-features.json')
    json.dump(part.get('extra_features', []), open(extra, 'w'))
    code, secs, peak = run([PY, '-I', os.path.join(HERE, 'regional.py'), part['v516'], part['stl'], d, cfg,
                            '--extras', extra, '--name', name] + REGION_OPTS, log, 3600)
    row['stages']['regional'] = {'exit': code, 'seconds': round(secs, 1), 'peak_gb': round(peak / 2 ** 30, 2)}
    ok = code == 0 and os.path.exists(os.path.join(d, 'p-occ.step'))
    if ok:
        code, secs, peak = run([PY, '-I', os.path.join(HERE, 'post.py'), d, part['stl'], part['v516'], name], log, 1800)
        row['stages']['post'] = {'exit': code, 'seconds': round(secs, 1), 'peak_gb': round(peak / 2 ** 30, 2)}
        ok = code == 0
    rj = os.path.join(d, 'regions.json')
    if os.path.exists(rj):
        regs = json.load(open(rj))['regions']
        row['regions'] = {'total': len(regs), 'accepted': sum(str(r.get('outcome')).startswith('accepted') for r in regs),
                          'outcomes': {}}
        for r in regs:
            o = str(r.get('outcome'))
            o = o if not o.startswith('too many') else 'too many surfaces in the region'
            row['regions']['outcomes'][o] = row['regions']['outcomes'].get(o, 0) + 1
    check = os.path.join(d, 'check.json')
    final = os.path.join(d, name + '.step')
    accepted = False
    if ok and os.path.exists(check):
        c = json.load(open(check))
        r = c['result']
        row['result'] = {k: r[k] for k in ('valid', 'solids', 'faces', 'triangles', 'gap_edges', 'worst_gap', 'volume')}
        row['result']['stl_max'] = r['stl_vertex_distance']['max']
        row['result']['stl_p95'] = r['stl_vertex_distance']['p95']
        row['result']['to_stl_max'] = r['result_to_stl']['max']
        row['result']['surface_over'] = r.get('surface_misses', {}).get('over')
        if 'reference' in c:
            ref = c['reference']
            row['v0516'] = {k: ref[k] for k in ('valid', 'faces', 'triangles', 'gap_edges', 'volume')}
            row['v0516']['stl_max'] = ref['stl_vertex_distance']['max']
            row['v0516']['stl_p95'] = ref['stl_vertex_distance']['p95']
        solids_wanted = c['reference']['solids'] if 'reference' in c else 1
        accepted = (r['valid'] and r['solids'] == solids_wanted
                    and r['stl_vertex_distance']['max'] <= batch.ACCEPT_STL_TO_RESULT
                    and r.get('surface_misses', {}).get('over', 1) == 0
                    and r['faces'] < (row.get('v0516') or {}).get('faces', 10 ** 9))
    if accepted:
        shutil.copyfile(os.path.join(d, 'features.step'), final)
        row['route'] = 'regional rebuild (%d of %d regions)' % (row['regions']['accepted'], row['regions']['total'])
    else:
        shutil.copyfile(part['v516'], final)
        row['route'] = 'v0.5.16 (fallback)'
    row['seconds'] = round(time.perf_counter() - t0, 1)
    json.dump(row, open(os.path.join(d, 'row.json'), 'w'), indent=1)
    return row


def main():
    args = sys.argv[1:]
    jobs, only = 1, None
    if '--jobs' in args:
        k = args.index('--jobs')
        jobs = int(args[k + 1])
        del args[k:k + 2]
    if '--only' in args:
        k = args.index('--only')
        only = set(args[k + 1].split(','))
        del args[k:k + 2]
    if '--mem-gb' in args:
        k = args.index('--mem-gb')
        batch.MEM_LIMIT = int(float(args[k + 1]) * 2 ** 30)
        del args[k:k + 2]
    for key in ('--region-jobs', '--grid', '--worker-gb'):
        if key in args:
            k = args.index(key)
            REGION_OPTS.extend([{'--region-jobs': '--jobs'}.get(key, key), args[k + 1]])
            del args[k:k + 2]
    J = json.load(open(args[0]))
    parts = J['parts'] if isinstance(J, dict) else J
    out = args[1]
    os.makedirs(out, exist_ok=True)
    if only:
        parts = [p for p in parts if p['name'] in only]
    rows = []
    with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
        futures = {ex.submit(one, p, out): p['name'] for p in parts}
        for f in cf.as_completed(futures):
            try:
                row = f.result()
            except Exception as error:      # noqa: BLE001
                row = {'name': futures[f], 'route': 'error: %s' % error, 'stages': {}, 'seconds': 0}
            rows.append(row)
            print('%s: %s (%s s)' % (row['name'], row['route'], row.get('seconds')), flush=True)
            json.dump(sorted(rows, key=lambda r: r['name']), open(os.path.join(out, 'summary.json'), 'w'), indent=1)
            open(os.path.join(out, 'summary.md'), 'w').write(table(sorted(rows, key=lambda r: r['name'])) + '\n')
    print(table(sorted(rows, key=lambda r: r['name'])))


if __name__ == '__main__':
    main()
