"""The rollout's final table: per part the best accepted output over the runs given (feature rebuild, then hybrid),
else v0.5.16's file. Writes <out>/final.json and <out>/final.md and copies each part's chosen STEP to
<out>/steps/<part>.step (and its blend list to <out>/blends/<part>-blends.json when the part has one).

usage: python -I final_table.py <out folder> <parts.json> <run folder> [<run folder> ...]
       (among the accepted results of the runs, the one with the fewest faces wins)
"""
import json
import os
import shutil
import sys


def load_rows(run, name):
    p = os.path.join(run, name, 'row.json')
    return json.load(open(p)) if os.path.exists(p) else None


def accepted(row):
    return row is not None and not row.get('route', '').startswith('v0.5.16')


def fmt_um(x):
    return '-' if x is None else ('%.1f' % (1000 * x) if x < 1 else '%.0f' % (1000 * x))


def main():
    out, parts_json = sys.argv[1:3]
    runs = sys.argv[3:]
    J = json.load(open(parts_json))
    parts = J['parts'] if isinstance(J, dict) else J
    os.makedirs(os.path.join(out, 'steps'), exist_ok=True)
    os.makedirs(os.path.join(out, 'blends'), exist_ok=True)
    table = []
    for part in sorted(parts, key=lambda p: p['name']):
        name = part['name']
        best, best_run, tried = None, None, []
        for run in runs:
            row = load_rows(run, name)
            if row is None:
                continue
            tried.append((run, row))
            faces = (row.get('result') or {}).get('faces') or 10 ** 9
            if accepted(row) and (best is None or faces < ((best.get('result') or {}).get('faces') or 10 ** 9)):
                best, best_run = row, run
        last_run, last = tried[-1] if tried else (None, None)
        ref = None
        for _, row in tried:
            ref = row.get('v0516') or ref
        if ref is None:
            # parts the route left before its check (lettering): v0.5.16's facts from its file
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import frlib as fl
            shape = fl.read_step(part['v516'])
            facts = fl.check(shape)
            ref = {'faces': facts['faces'], 'valid': facts['valid'], 'triangles': fl.triangle_faces_left(shape),
                   'gap_edges': fl.stated_gaps(shape)[0]}
        entry = {'part': name, 'v516_faces': (ref or {}).get('faces'), 'v516_triangles': (ref or {}).get('triangles'),
                 'v516_stl_max': (ref or {}).get('stl_max'), 'runs': [os.path.basename(r) for r, _ in tried]}
        if best is not None:
            res = best.get('result') or {}
            entry.update(route=best['route'], run=os.path.basename(best_run), faces=res.get('faces'),
                         triangles=res.get('triangles'), stl_max=res.get('stl_max'), stl_p95=res.get('stl_p95'),
                         valid=res.get('valid'), gap_edges=res.get('gap_edges'), seconds=best.get('seconds'))
            src = os.path.join(best_run, name, name + '.step')
            blends = os.path.join(best_run, name, 'blends.json')
            if os.path.exists(blends):
                shutil.copyfile(blends, os.path.join(out, 'blends', name + '-blends.json'))
        else:
            entry.update(route='v0.5.16 (fallback)', run=None, faces=entry['v516_faces'],
                         triangles=entry['v516_triangles'], stl_max=entry['v516_stl_max'],
                         stl_p95=(ref or {}).get('stl_p95'), valid=(ref or {}).get('valid'),
                         gap_edges=(ref or {}).get('gap_edges'), seconds=(last or {}).get('seconds'))
            why = []
            for r, row in tried:
                res = row.get('result') or {}
                if res:
                    why.append('%s: %s faces, STL max %s um, surface misses %s' % (
                        os.path.basename(r), res.get('faces'), fmt_um(res.get('stl_max')), res.get('surface_over')))
                else:
                    stages = row.get('stages', {})
                    bad = [k for k, v in stages.items() if v.get('exit') not in (0, '0')]
                    why.append('%s: stopped at %s' % (os.path.basename(r), ', '.join('%s (%s)' % (k, stages[k]['exit'])
                                                                                      for k in bad) or 'no result'))
            entry['why_fallback'] = why
            src = part['v516']
        shutil.copyfile(src, os.path.join(out, 'steps', name + '.step'))
        table.append(entry)
    json.dump(table, open(os.path.join(out, 'final.json'), 'w'), indent=1)
    lines = ['| part | route | faces (v0.5.16) | 3-edge planar left (v0.5.16) | STL max / p95 um | valid | gap edges | time s |',
             '|---|---|---|---|---|---|---|---|']
    for e in table:
        lines.append('| %s | %s | %s (%s) | %s (%s) | %s / %s | %s | %s | %s |' % (
            e['part'], e['route'], e.get('faces'), e.get('v516_faces'), e.get('triangles'), e.get('v516_triangles'),
            fmt_um(e.get('stl_max')), fmt_um(e.get('stl_p95')), e.get('valid'), e.get('gap_edges'),
            '-' if e.get('seconds') is None else '%.0f' % e['seconds']))
    tot = sum(e['faces'] or 0 for e in table)
    tot_ref = sum(e['v516_faces'] or 0 for e in table)
    lines.append('')
    lines.append('Faces over all parts: %d (v0.5.16: %d). Parts rebuilt: %d of %d.' % (
        tot, tot_ref, sum(1 for e in table if not e['route'].startswith('v0.5.16')), len(table)))
    open(os.path.join(out, 'final.md'), 'w').write('\n'.join(lines) + '\n')
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
