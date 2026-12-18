"""(the merged pipeline's candidate check) checkpart.py's measurement of a candidate and of 0.6.1, the comparison of the
two at every STL vertex and at every surface-miss point, and three verdicts.

usage: python -I judge.py <stl> <candidate.step> <0.6.1 step> --json out.json [--where N]

out.json holds checkpart.py's rows ("result" = the candidate, "reference" = 0.6.1; batch.check_facts reads it as a
check.json) and
  "versus":   "worse_vertices": STL vertices farther from the candidate than max(5 um, their distance to 0.6.1)
              (+ 1e-7 mm), "worst_excess_um", "worst" (five), "surface_over": [candidate, 0.6.1], "new_misses": the
              candidate's surface-miss points that 0.6.1 does not have (below), "worst_new" (five);
  "verdicts": "absolute"         batch.py's acceptance rule: valid, 0.6.1's solid count, every STL vertex within 5 um,
                                 no surface misses;
              "not_worse"        valid, 0.6.1's solid count, no STL vertex worse than max(5 um, its 0.6.1 distance),
                                 and no new surface misses (the coordinator's rule B, 2026-12-17);
              "not_worse_count"  the same, but surface misses judged by count only (no more than 0.6.1's);
  "why":      the checks each verdict fails.
Where 0.6.1 is within 5 um everywhere and has no surface misses, the three verdicts are the same.

A surface-miss point (frlib.surface_misses: the nodes and triangle centres of a 0.002 mm / 0.05 rad tessellation,
farther from the STL than 5 um plus the chord sag) is NOT new when either
  - identity: 0.6.1's own sampling has a point at the same place (within 1e-9 mm) at the same distance from the STL
    (within 1e-9 mm): the face is 0.6.1's, unchanged there, whatever the chord-sag allowance next to it became; or
  - location: a 0.6.1 miss point lies within the local sampling spacing of either point (the longest edge of the
    tessellation triangle the point comes from; for a node, of the triangles that use it).
0.6.1's measurement is kept in checkpart's cache folder (FEATURE_CHECK_CACHE, "off" for none).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import checkpart as cp  # noqa: E402
import frlib as fl  # noqa: E402

TOL = 0.005             # mm: batch.ACCEPT_STL_TO_RESULT
SLACK = 1e-7            # mm: numeric slack in the per-vertex comparison
SAME = 1e-9             # mm: identity of a sample point (place and distance)
CODE = [os.path.join(HERE, 'judge.py'), os.path.join(HERE, 'checkpart.py'), os.path.join(HERE, 'frlib.py')]


def misses(shape, vertices, triangles):
    """frlib.surface_misses' points, distances and excess (the same numbers), with each point's sampling spacing"""
    pts, d, excess = fl.surface_misses(shape, vertices, triangles)
    p, t, _ = fl.tessellate(shape, 0.002, 0.05)
    tri = p[t]
    longest = np.max(np.stack([np.linalg.norm(tri[:, 0] - tri[:, 1], axis=1), np.linalg.norm(tri[:, 1] - tri[:, 2], axis=1),
                               np.linalg.norm(tri[:, 2] - tri[:, 0], axis=1)]), axis=0)
    node = np.zeros(len(p))
    np.maximum.at(node, t.ravel(), np.repeat(longest, 3))
    spacing = np.concatenate([node, longest])
    if len(spacing) != len(pts):
        raise RuntimeError('sampling mismatch: %d points, %d spacings' % (len(pts), len(spacing)))
    return pts, d, excess, spacing


def measure(path, vertices, triangles, where):
    """checkpart.py's row for one file, the per-vertex distances and the surface sampling"""
    t0 = time.perf_counter()
    shape = fl.read_step(path)
    row = cp.facts(shape)
    d, which = cp.vertex_check(vertices, shape)
    row['stl_vertex_distance'] = fl.summary(d)
    far = np.argsort(-d)[:where]
    row['worst_vertices'] = [{'point': vertices[i].round(4).tolist(), 'distance': float(d[i]), 'face': int(which[i])}
                             for i in far]
    pts, dr = cp.reverse_check(shape, vertices, triangles)
    row['result_to_stl'] = fl.summary(dr)
    sp, sd, ex, spacing = misses(shape, vertices, triangles)
    row['surface_misses'] = {'points': int(len(sp)), 'over': int((ex > 0).sum()),
                             'max_excess': float(ex.max()) if len(ex) else 0.0,
                             'worst': [{'point': sp[i].round(4).tolist(), 'distance': float(sd[i]), 'excess': float(ex[i])}
                                       for i in np.argsort(-ex)[:8]]}
    farr = np.argsort(-dr)[:where]
    row['worst_result_points'] = [{'point': pts[i].round(4).tolist(), 'distance': float(dr[i])} for i in farr]
    row['sha256'] = fl.sha256(path)
    row['seconds'] = time.perf_counter() - t0
    return row, {'d': d, 'sp': sp, 'sd': sd, 'ex': ex, 'spacing': spacing}


def _cache(path, stl):
    folder = os.environ.get('FEATURE_CHECK_CACHE')
    if folder == 'off':
        return None
    folder = folder or os.path.join(HERE, 'check-cache')
    key = hashlib.sha256()
    for p in [path, stl] + CODE:
        key.update(open(p, 'rb').read())
    return os.path.join(folder, 'judge-' + key.hexdigest())


def reference(path, stl, vertices, triangles, where):
    """0.6.1's row and arrays, from the cache when this code measured them before"""
    base = _cache(path, stl)
    if base and os.path.exists(base + '.json') and os.path.exists(base + '.npz'):
        kept = json.load(open(base + '.json'))
        if kept.get('where', 0) >= where:
            z = np.load(base + '.npz')
            return kept['row'], {k: z[k] for k in z.files}
    row, arrays = measure(path, vertices, triangles, where)
    if base:
        os.makedirs(os.path.dirname(base), exist_ok=True)
        tmp = base + '.%d' % os.getpid()
        np.savez(tmp + '.npz', **arrays)
        os.replace(tmp + '.npz', base + '.npz')
        json.dump({'where': where, 'row': fl.jsonable(row)}, open(tmp + '.json', 'w'))
        os.replace(tmp + '.json', base + '.json')
    return row, arrays


def new_misses(c, r):
    """indices (into the candidate's sampling) of its surface-miss points that 0.6.1 does not have"""
    from scipy.spatial import cKDTree
    cand = np.nonzero(c['ex'] > 0)[0]
    if not len(cand):
        return cand
    keep = np.ones(len(cand), bool)
    # identity: the same sample point at the same distance in 0.6.1's sampling
    dist, j = cKDTree(r['sp']).query(c['sp'][cand], k=1)
    same = (dist <= SAME) & (np.abs(r['sd'][j] - c['sd'][cand]) <= SAME)
    keep &= ~same
    # location: a 0.6.1 miss point within the local sampling spacing of either point, |p - q| <= max(s_p, s_q):
    # each side's points searched with their own spacing
    ref_miss = np.nonzero(r['ex'] > 0)[0]
    rest = np.nonzero(keep)[0]
    if len(ref_miss) and len(rest):
        P, sP = c['sp'][cand[rest]], c['spacing'][cand[rest]]
        Q, sQ = r['sp'][ref_miss], r['spacing'][ref_miss]
        near = cKDTree(Q).query_ball_point(P, r=sP)
        matched = np.array([len(h) > 0 for h in near], bool)
        for hits in cKDTree(P).query_ball_point(Q, r=sQ):
            matched[hits] = True
        keep[rest[matched]] = False
    return cand[keep]


def main():
    args = sys.argv[1:]
    out_json, where = None, 8
    if '--json' in args:
        k = args.index('--json')
        out_json = args[k + 1]
        del args[k:k + 2]
    if '--where' in args:
        k = args.index('--where')
        where = int(args[k + 1])
        del args[k:k + 2]
    stl, cand, ref = args[:3]
    vertices, triangles = fl.read_stl(stl)
    report = {'stl': stl, 'stl_vertices': len(vertices), 'stl_triangles': len(triangles)}
    report['result'], c = measure(cand, vertices, triangles, where)
    report['reference'], r = reference(ref, stl, vertices, triangles, where)
    dc, dref = c['d'], r['d']
    worse = np.nonzero(dc > np.maximum(dref, TOL) + SLACK)[0]
    excess = dc - np.maximum(dref, TOL)
    order = worse[np.argsort(-excess[worse])][:5]
    fresh = new_misses(c, r)
    res, f = report['result'], report['reference']
    report['versus'] = {
        'worse_vertices': int(len(worse)),
        'worst_excess_um': float(1000 * excess[worse].max()) if len(worse) else 0.0,
        'worst': [{'point': vertices[i].round(4).tolist(), 'candidate_um': float(1000 * dc[i]),
                   'reference_um': float(1000 * dref[i])} for i in order],
        'surface_over': [res['surface_misses']['over'], f['surface_misses']['over']],
        'new_misses': int(len(fresh)),
        'worst_new': [{'point': c['sp'][i].round(4).tolist(), 'excess_um': float(1000 * c['ex'][i])}
                      for i in fresh[np.argsort(-c['ex'][fresh])][:5]]}
    common = []
    if not res['valid']:
        common.append('invalid solid')
    if res['solids'] != f['solids']:
        common.append('%d solids, 0.6.1 has %d' % (res['solids'], f['solids']))
    absolute = list(common)
    if res['stl_vertex_distance']['max'] > TOL:
        absolute.append('STL vertices up to %.1f um off' % (1000 * res['stl_vertex_distance']['max']))
    if res['surface_misses']['over'] != 0:
        absolute.append('%d surface misses' % res['surface_misses']['over'])
    vert = [] if not len(worse) else ['%d STL vertices worse than 0.6.1 (beyond 5 um), up to %.1f um more'
                                      % (len(worse), report['versus']['worst_excess_um'])]
    not_worse = common + vert + ([] if not len(fresh) else ['%d new surface-miss points (0.6.1 has none there)'
                                                             % len(fresh)])
    by_count = common + vert + ([] if res['surface_misses']['over'] <= f['surface_misses']['over'] else
                                ['%d surface misses, 0.6.1 has %d' % (res['surface_misses']['over'],
                                                                      f['surface_misses']['over'])])
    report['verdicts'] = {'absolute': not absolute, 'not_worse': not not_worse, 'not_worse_count': not by_count}
    report['why'] = {'absolute': absolute, 'not_worse': not_worse, 'not_worse_count': by_count}
    fl.log('candidate %s: faces %d (0.6.1 %d); verdicts %s; why %s' % (
        cand, res['faces'], f['faces'], report['verdicts'], report['why']))
    if out_json:
        json.dump(fl.jsonable(report), open(out_json, 'w'), indent=1)


if __name__ == '__main__':
    main()
