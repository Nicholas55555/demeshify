"""Check a rebuilt STEP against its STL (and optionally a reference STEP, e.g. v0.5.16's):

- every STL vertex's exact distance to the result's faces (max, p95, how many beyond 5 um, where);
- points sampled on the result's faces against the STL triangles (finds missing blends and extra material;
  measured against the triangles, so curved faces show their chord sag: report the worst places);
- validity, solids, faces, planar faces with three edges, edges stating a gap (> 1e-6 mm), volume, face kinds.

usage: python -I checkpart.py <stl> <result.step> [<reference.step>] [--json out.json] [--where N]
"""
from __future__ import annotations

import json
import os
import sys
import time

import numpy as np
from OCP.TopAbs import TopAbs_FACE

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
import frlib as fl  # noqa: E402


def facts(shape):
    out = fl.check(shape)
    gaps, worst = fl.stated_gaps(shape)
    out.update(triangles=fl.triangle_faces_left(shape), gap_edges=gaps, worst_gap=worst, kinds=fl.kind_counts(shape))
    return out


def vertex_check(vertices, shape):
    d, which = fl.points_to_faces_exact(vertices, shape)
    return d, which


def reverse_check(shape, vertices, triangles, spacing=0.25):
    """points on the result's faces (a fine tessellation's nodes and triangle centres) against the STL."""
    p, t, owner = fl.tessellate(shape, 0.002, 0.05)
    centres = p[t].mean(axis=1)
    pts = np.vstack([p, centres])
    d, _ = fl.points_to_mesh(pts, vertices, triangles)
    return pts, d



CODE = [__file__.replace('\\', '/'), __file__.replace('\\', '/').rsplit('/', 1)[0] + '/frlib.py']


SHOWN = ('worst_vertices', 'worst_result_points')     # the only parts of a row that depend on --where


def _cache_path(path, stl):
    """the cache file of a reference measured against an STL by this code (None: no cache)."""
    folder = os.environ.get('FEATURE_CHECK_CACHE')
    if folder == 'off':
        return None
    if not folder:
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'check-cache')
    import hashlib
    key = hashlib.sha256()
    for p in [path, stl] + CODE:
        key.update(open(p, 'rb').read())
    return os.path.join(folder, key.hexdigest() + '.json')


def _cached(label, path, stl, shown):
    """the reference's row as a measurement listing `shown` worst places gives it: the lists of a measurement that
    listed at least as many, cut to `shown` (they come from one sort, so the shorter list is the longer one's start)."""
    if label != 'reference':
        return None
    where = _cache_path(path, stl)
    if where is None or not os.path.exists(where):
        return None
    kept = json.load(open(where))
    if kept['shown'] < shown:
        return None
    row = kept['row']
    for key in SHOWN:
        row[key] = row[key][:shown]
    return row


def _keep(path, stl, row, shown):
    where = _cache_path(path, stl)
    if where is None:
        return
    if os.path.exists(where) and json.load(open(where))['shown'] >= shown:
        return
    os.makedirs(os.path.dirname(where), exist_ok=True)
    temporary = where + '.%d' % os.getpid()
    json.dump({'shown': shown, 'row': fl.jsonable(row)}, open(temporary, 'w'), indent=1)
    os.replace(temporary, where)


def main():
    args = [a for a in sys.argv[1:]]
    out_json = None
    where = 8
    if '--json' in args:
        k = args.index('--json')
        out_json = args[k + 1]
        del args[k:k + 2]
    if '--where' in args:
        k = args.index('--where')
        where = int(args[k + 1])
        del args[k:k + 2]
    stl, result = args[0], args[1]
    reference = args[2] if len(args) > 2 else None
    vertices, triangles = fl.read_stl(stl)
    report = {'stl': stl, 'stl_vertices': len(vertices), 'stl_triangles': len(triangles)}
    for label, path in (('result', result), ('reference', reference)):
        if path is None:
            continue
        cached = _cached(label, path, stl, where)
        if cached is not None:
            report[label] = cached
            fl.log('%s: %s (measured before: %s)' % (label, path, _cache_path(path, stl)))
            continue
        t0 = time.perf_counter()
        shape = fl.read_step(path)
        row = facts(shape)
        d, which = vertex_check(vertices, shape)
        row['stl_vertex_distance'] = fl.summary(d)
        far = np.argsort(-d)[:where]
        row['worst_vertices'] = [{'point': vertices[i].round(4).tolist(), 'distance': float(d[i]), 'face': int(which[i])}
                                 for i in far]
        pts, dr = reverse_check(shape, vertices, triangles)
        row['result_to_stl'] = fl.summary(dr)
        sp, sd, ex = fl.surface_misses(shape, vertices, triangles)
        row['surface_misses'] = {'points': int(len(sp)), 'over': int((ex > 0).sum()), 'max_excess': float(ex.max()),
                                 'worst': [{'point': sp[i].round(4).tolist(), 'distance': float(sd[i]), 'excess': float(ex[i])}
                                           for i in np.argsort(-ex)[:8]]}
        farr = np.argsort(-dr)[:where]
        row['worst_result_points'] = [{'point': pts[i].round(4).tolist(), 'distance': float(dr[i])} for i in farr]
        row['sha256'] = fl.sha256(path)
        row['seconds'] = time.perf_counter() - t0
        report[label] = row
        if label == 'reference':
            _keep(path, stl, row, where)
        fl.log('%s: %s' % (label, path))
        fl.log('  valid %s solids %d faces %d (3-edge planar %d) gap edges %d (worst %.2g) volume %.4f kinds %s' % (
            row['valid'], row['solids'], row['faces'], row['triangles'], row['gap_edges'], row['worst_gap'],
            row['volume'], row['kinds']))
        s = row['stl_vertex_distance']
        fl.log('  STL vertices -> faces: max %.4f p99 %.4f p95 %.4f median %.5f; over 2 um %d, over 5 um %d' % (
            s['max'], s['p99'], s['p95'], s['median'], s['over_2um'], s['over_5um']))
        for w in row['worst_vertices'][:where]:
            fl.log('     %.4f at %s (face %d)' % (w['distance'], w['point'], w['face']))
        s = row['result_to_stl']
        fl.log('  result -> STL triangles: max %.4f p99 %.4f p95 %.4f; beyond 5 um + chord sag: %d points (max excess %.4f)' % (
            s['max'], s['p99'], s['p95'], row['surface_misses']['over'], row['surface_misses']['max_excess']))
        for w in row['worst_result_points'][:where]:
            fl.log('     %.4f at %s' % (w['distance'], w['point']))
    if out_json:
        json.dump(fl.jsonable(report), open(out_json, 'w'), indent=1)


if __name__ == '__main__':
    main()
