"""The routes' surface check on a region-loop result: frlib.surface_misses (points of a face farther from the STL
than 5 um plus the chord sag the nearest STL triangle can have on the face's curvature, 1.1 kappa L^2 / 8) on the
faces the result added or changed, and on the 0.6.1 faces those replaced (same kind, centre and area = unchanged).

Usage: python -I -B check_surface.py <stl> <0.6.1 step> <result step> <out.json>
"""
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'vendor'))

import frlib  # noqa: E402
import regionlib as RL  # noqa: E402
from OCP.BRep import BRep_Builder  # noqa: E402
from OCP.TopoDS import TopoDS_Compound  # noqa: E402


def keys(ix):
    return [(ix.kind[f], tuple(np.round(ix.centre[f], 4)), round(float(ix.area[f]), 4)) for f in range(ix.nf)]


def misses(ix, faces, V, T):
    if not faces:
        return {'faces': 0, 'points': 0, 'misses': 0, 'excess_max_mm': None, 'distance_max_mm': None}
    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    for f in faces:
        b.Add(comp, ix.face(f))
    pts, d, excess = frlib.surface_misses(comp, V, T)
    return {'faces': len(faces), 'points': int(len(pts)), 'misses': int((excess > 0).sum()),
            'excess_max_mm': float(excess.max()), 'distance_max_mm': float(d.max())}


def main():
    stl, inp, res, out = sys.argv[1:5]
    t0 = time.time()
    V, T = RL.read_stl(stl)
    a = RL.BrepIndex(RL.only_solid(frlib.read_step(inp)))
    b = RL.BrepIndex(RL.only_solid(frlib.read_step(res)))
    ka, kb = keys(a), keys(b)
    sa, sb = set(ka), set(kb)
    changed = [f for f in range(b.nf) if kb[f] not in sa]
    replaced = [f for f in range(a.nf) if ka[f] not in sb]
    row = {'result': misses(b, changed, V, T), 'input': misses(a, replaced, V, T), 'seconds': round(time.time() - t0, 1)}
    r, i = row['result'], row['input']
    row['never_worse'] = bool(r['misses'] == 0 or (i['misses'] > 0 and r['excess_max_mm'] <= i['excess_max_mm']))
    json.dump(row, open(out, 'w'), indent=1)
    print('%s: result %d changed faces, %d of %d points miss (excess max %s mm); input %d replaced faces, %d of %d '
          'miss; never worse %s; %.0f s' % (os.path.basename(os.path.dirname(res)), r['faces'], r['misses'], r['points'],
                                            None if r['excess_max_mm'] is None else round(r['excess_max_mm'], 4),
                                            i['faces'], i['misses'], i['points'], row['never_worse'], row['seconds']))


if __name__ == '__main__':
    main()
