"""The engine's own recognition of an STL (imported read-only from the project's flatface package): the cylinders and
surfaces of revolution it finds before the planner gives any up, with their triangle counts and the STL vertices
on them. Writes them as extra design surfaces (sharp.py config "surfaces") when asked.

usage: python -I recog.py <project root> <stl> [<out.json>]
"""
import json
import sys

import numpy as np

sys.path.insert(0, sys.argv[1])
sys.path.insert(1, __file__.replace('\\', '/').rsplit('/', 1)[0])
from flatface.rebuild_recognise import load_mesh, recognise  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402
import geom  # noqa: E402


def main():
    root, stl = sys.argv[1], sys.argv[2]
    out = sys.argv[3] if len(sys.argv) > 3 else None
    mesh, _ = load_mesh(stl, 1.0)
    if mesh.volume < 0:
        mesh.invert()
    found = recognise(mesh, 0.1, find_threads(mesh) if len(mesh.faces) >= 500 else [])
    labels = found['label']
    rows = []
    for number, c in enumerate(found['cylinders']):
        tris = [i for i, l in enumerate(labels) if l == ('cylinder', number)]
        pts = np.asarray(mesh.vertices)[np.unique(np.asarray(mesh.faces)[tris].ravel())] if tris else np.zeros((0, 3))
        s = {'kind': 'cylinder', 'axis': geom.canonical_axis(np.asarray(c.axis, float)), 'point': np.asarray(c.point, float),
             'radius': float(c.radius)}
        dev = float(geom.distance(s, pts).max()) if len(pts) else 0.0
        rows.append({'kind': 'cylinder', 'number': number, 'triangles': len(tris), 'axis': s['axis'].tolist(),
                     'point': geom.foot(s['point'], s['axis']).tolist(), 'radius': s['radius'], 'max_dev': dev,
                     'centre': pts.mean(axis=0).tolist() if len(pts) else None,
                     'extent': [pts.min(axis=0).tolist(), pts.max(axis=0).tolist()] if len(pts) else None})
    for number, r in enumerate(found['revolved']):
        tris = [i for i, l in enumerate(labels) if l[0] in ('cone', 'torus', 'sphere') and l[1] == number]
        rows.append({'kind': getattr(r, 'kind', 'revolved'), 'number': number, 'triangles': len(tris),
                     'params': {k: (np.asarray(v, float).round(6).tolist() if (hasattr(v, '__len__') and not isinstance(v, str)) else v)
                                for k, v in vars(r).items() if k not in ('faces', 'thread', 'numbers')}})
    for r in rows:
        if r['kind'] == 'cylinder':
            print('cylinder %3d: %4d tris R %.5f axis %s at %s dev %.4f extent %s' % (
                r['number'], r['triangles'], r['radius'], np.round(r['axis'], 5).tolist(), np.round(r['point'], 4).tolist(),
                r['max_dev'], None if r['extent'] is None else [np.round(r['extent'][0], 1).tolist(), np.round(r['extent'][1], 1).tolist()]))
        else:
            print('%s %3d: %4d tris %s' % (r['kind'], r['number'], r['triangles'], r['params']))
    if out:
        json.dump(rows, open(out, 'w'), indent=1)


if __name__ == '__main__':
    main()
