"""Report on a block-carve rollout (run A2, B): per part the carve's waves (units, walls, per-unit repairs, how the
units were joined), the blends OCC refused or built only in part, and the result against v0.5.16.

    python -I walls_report.py <run dir> [<run dir> ...]
"""
import json
import os
import sys


def blend_rows(steps):
    built, partly, refused = [], [], []
    for r in steps.get('features', []):
        size = r.get('radius') if r.get('radius') is not None else r.get('distances')
        tag = '%s %s %s' % (r['id'], r.get('type', ''), size)
        out = str(r.get('outcome', ''))
        if out.startswith('ok edge by edge'):
            partly.append('%s (%s)' % (tag, out[len('ok edge by edge ('):].split(';')[0].rstrip(')')))
        elif out.startswith('ok') or out.startswith('no edges'):
            built.append(tag)
        else:
            refused.append('%s: %s' % (tag, out[:110]))
    return built, partly, refused


def main():
    for run in sys.argv[1:]:
        summary = json.load(open(os.path.join(run, 'summary.json')))
        print('# %s' % run)
        for part in summary:
            d = os.path.join(run, part['name'])
            print('\n## %s: %s, %s s' % (part['name'], part['route'], part['seconds']))
            res, ref = part.get('result') or {}, part.get('v0516') or {}
            if res:
                print('- result: valid %s, %s faces (v0.5.16 %s), STL max %.4f / p95 %.4f mm, gap edges %s, volume %.1f '
                      '(v0.5.16 %.1f)' % (res.get('valid'), res.get('faces'), ref.get('faces'), res.get('stl_max', -1),
                                          res.get('stl_p95', -1), res.get('gap_edges'), res.get('volume', 0),
                                          ref.get('volume', 0)))
            print('- stages: %s' % ', '.join('%s %ss %.1f GB exit %s' % (k, v.get('seconds'), v.get('peak_gb') or 0,
                                                                        v.get('exit'))
                                             for k, v in part.get('stages', {}).items()))
            for prefix in ('p', 'pnz'):
                f = os.path.join(d, prefix + '-sharp.json')
                if not os.path.exists(f):
                    continue
                sj = json.load(open(f))
                blk = sj.get('blocks') or {}
                print('- carve %s (%s s, zone %s):' % (prefix, blk.get('carve_seconds'), blk.get('zone')))
                for w in blk.get('waves', []):
                    for r in w.get('rounds', []):
                        rep = {k: v for k, v in (r.get('repairs') or {}).items() if k != 'units'}
                        print('  - wave %s round %d: %d units built, %d failed, %d walls disagree, repairs %s' % (
                            w['wave'], r['round'], r['built'], len(r['failed']), r['mismatched_walls'], rep))
                        for u in (r.get('repairs') or {}).get('units', []):
                            print('    - unit %s (boxes %s): %s; fuzzy re-carve: %s' % (u[0], u[1], u[2], u[3]))
                        # a unit the worker gave up on (exit 3 after its retries) fails the wave: named here, so a
                        # missing region is never silent
                        for u in r.get('failed', []):
                            un = {}
                            f_ = os.path.join(d, '%s-units' % prefix, '%s%d-u%s.step.json' % (w['wave'], r['round'], u))
                            if os.path.exists(f_):
                                un = json.load(open(f_))
                            print('    - FAILED unit %s: outcome %s; tries %s; tools %s' % (
                                u, un.get('outcome'), un.get('carve_tries'), un.get('tools')))
                        for u, code in r.get('plain_retries', []):
                            print('    - unit %s carved again without carved blends: exit %s' % (u, code))
                    if w.get('outcome'):
                        print('  - wave %s outcome: %s' % (w['wave'], str(w['outcome'])[:200]))
                    print('  - wave %s joined: %s%s' % (w['wave'], w.get('fuse'),
                                                        '' if not w.get('unify') else '; ' + w['unify']))
                f = os.path.join(d, prefix + '-steps.json')
                if os.path.exists(f):
                    built, partly, refused = blend_rows(json.load(open(f)))
                    print('- blends (%s): %d built, %d in part, %d refused' % (prefix, len(built), len(partly),
                                                                              len(refused)))
                    for x in partly:
                        print('  - in part: %s' % x)
                    for x in refused:
                        print('  - refused: %s' % x)


if __name__ == '__main__':
    main()
