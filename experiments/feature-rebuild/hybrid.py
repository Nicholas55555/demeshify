"""After batch.py: for every part whose feature rebuild failed the STL check, splice v0.5.16's solid back into boxes
around the misses (splice.py), check again, and make the part's output the hybrid when it passes. Writes
<part>/regions.json (the boxes where v0.5.16's faces were kept) and updates row.json, summary.json and summary.md.

usage: python -I hybrid.py <rollout folder> <parts.json> [--only name,name] [--source-dir dir --source-suffix s]
--source-dir: take the boxes from <dir>/<part><suffix> (e.g. the grouping pass's -grouped.step) when it exists, instead
of v0.5.16's file; then the hybrid must also have fewer faces than that file. Writes hybrid<tag>.step etc.
Every stage runs under batch.run's memory guard.
"""
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from batch import PY, run, table  # noqa: E402


def main():
    args = sys.argv[1:]
    only = None
    if '--only' in args:
        k = args.index('--only')
        only = set(args[k + 1].split(','))
        del args[k:k + 2]
    src_dir, src_suffix = None, '-grouped.step'
    if '--source-dir' in args:
        k = args.index('--source-dir')
        src_dir = args[k + 1]
        del args[k:k + 2]
    if '--source-suffix' in args:
        k = args.index('--source-suffix')
        src_suffix = args[k + 1]
        del args[k:k + 2]
    tag = '-grouped' if src_dir else ''
    out, parts_json = args[:2]
    J = json.load(open(parts_json))
    parts = {p['name']: p for p in (J['parts'] if isinstance(J, dict) else J)}
    rows = []
    for name in sorted(parts):
        d = os.path.join(out, name)
        row_path = os.path.join(d, 'row.json')
        if not os.path.exists(row_path):
            continue
        row = json.load(open(row_path))
        feat = os.path.join(d, 'features.step')
        check = os.path.join(d, 'check.json')
        if (row.get('route') == 'feature rebuild' or not os.path.exists(feat) or not os.path.exists(check)
                or (only is not None and name not in only)
                or (row.get('result') or {}).get('faces', 0) >= (row.get('v0516') or {}).get('faces', 10 ** 9)):
            rows.append(row)          # accepted already, nothing to splice, or no fewer faces to win
            continue
        cj = json.load(open(check))
        c = cj['result']
        bodies = cj['reference']['solids'] if 'reference' in cj else 1
        if not (c['valid'] and c['solids'] == bodies):   # the splice works body by body
            rows.append(row)
            continue
        part = parts[name]
        source = part['v516']
        if src_dir:
            cand = os.path.join(src_dir, name + src_suffix)
            if not os.path.exists(cand):
                rows.append(row)
                continue
            source = cand
        hy = os.path.join(d, 'hybrid%s.step' % tag)
        rep = os.path.join(d, 'regions%s.json' % tag)
        chk = os.path.join(d, 'check-hybrid%s.json' % tag)
        log = os.path.join(d, 'log.txt')
        for f in (hy, rep, chk):
            if os.path.exists(f):
                os.remove(f)
        cmd = [PY, '-I', os.path.join(HERE, 'splice.py'), feat, source, part['stl'], hy, '--report', rep]
        if (part.get('config') or {}).get('lettering'):
            # the lettering comes back from v0.5.16 in the mask's region boxes (and the cut letters' own)
            m = json.load(open(part['config']['lettering']))
            lb = [r['box'] for r in m['regions']] + [c['box'] for r in m['regions'] for c in r.get('cut_components', [])]
            bx = os.path.join(d, 'lettering-boxes.json')
            json.dump(lb, open(bx, 'w'))
            cmd += ['--boxes', bx]
        run(cmd, log, 1800)
        if os.path.exists(hy):
            run([PY, '-I', os.path.join(HERE, 'checkpart.py'), part['stl'], hy, source, '--json', chk, '--where', '8'],
                log, 1800)
        ch = chk
        if os.path.exists(hy) and os.path.exists(ch):
            cjh = json.load(open(ch))
            r = cjh['result']
            beat = min((row.get('v0516') or {}).get('faces', 10 ** 9),
                       (cjh.get('reference') or {}).get('faces', 10 ** 9) if src_dir else 10 ** 9)
            ref_gaps = (cjh.get('reference') or {}).get('gap_edges', 0) or 0
            ok = (r['valid'] and r['solids'] == bodies and r['stl_vertex_distance']['max'] <= 0.005
                  and r['surface_misses']['over'] == 0
                  and r['faces'] <= 0.9 * beat           # a real gain: at least 10 % fewer faces than v0.5.16
                  and r['gap_edges'] <= ref_gaps + 10)   # (and than the source file), with no more gapped edges
            row['hybrid' + tag] = {'source': source, 'faces': r['faces'], 'triangles': r['triangles'], 'stl_max': r['stl_vertex_distance']['max'],
                             'stl_p95': r['stl_vertex_distance']['p95'], 'surface_over': r['surface_misses']['over'],
                             'gap_edges': r['gap_edges'], 'valid': r['valid'], 'volume': r['volume'], 'accepted': ok,
                             'boxes': len(json.load(open(rep)).get('boxes', [])) if os.path.exists(rep) else None}
            if ok:
                shutil.copyfile(hy, os.path.join(d, name + '.step'))
                row['route'] = 'hybrid (features + %s in %d boxes)' % ('grouped' if src_dir else 'v0.5.16',
                                                                       row['hybrid' + tag]['boxes'])
                row.setdefault('result_features', row.get('result', {}))
                row['result'] = dict(row.get('result', {}), faces=r['faces'], triangles=r['triangles'],
                                     stl_max=r['stl_vertex_distance']['max'], stl_p95=r['stl_vertex_distance']['p95'],
                                     to_stl_max=r['result_to_stl']['max'], valid=r['valid'], gap_edges=r['gap_edges'],
                                     volume=r['volume'])
        json.dump(row, open(row_path, 'w'), indent=1)
        rows.append(row)
        print('%s: %s' % (name, row['route']), flush=True)
    json.dump(rows, open(os.path.join(out, 'summary.json'), 'w'), indent=1)
    open(os.path.join(out, 'summary.md'), 'w').write(table(rows) + '\n')
    print(table(rows))


if __name__ == '__main__':
    main()
