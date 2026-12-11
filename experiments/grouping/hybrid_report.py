"""hybrid_report.py <pass.json> <hybrid.step> <v0.5.16 step> <out.json>

After the grouping pass ran on the feature route's spliced file: which of the faces it refused patches against are the
feature route's own faces, and which are v0.5.16's spliced back. A hybrid face counts as v0.5.16's when a v0.5.16 face
has the same kind, area (1e-6 relative) and centre (1e-6 mm); every other face is the feature route's (or a v0.5.16
face it cut at a splice wall). Also: the hybrid's 3-edge planar faces by origin.
"""
import json
import os
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402


def main():
    pass_json, hybrid, v0516, out = sys.argv[1:5]
    p = json.load(open(pass_json, encoding='utf-8'))
    hy = BrepIndex(only_solid(read_step(hybrid)))
    old = BrepIndex(only_solid(read_step(v0516)))
    keys = {}
    for g in range(old.nf):
        keys.setdefault(old.kind[g], []).append(g)

    def origin(fi):
        for g in keys.get(hy.kind[fi], []):
            if abs(old.area[g] - hy.area[fi]) <= 1e-6 * max(1.0, old.area[g]) and \
                    np.linalg.norm(old.centre[g] - hy.centre[fi]) <= 1e-6:
                return 'v0516'
        return 'feature'
    origins = [origin(fi) for fi in range(hy.nf)]
    tri = [fi for fi in range(hy.nf) if hy.kind[fi] == 'plane' and len(hy.face_edges[fi]) == 3]
    refusals = {}
    tangent = []
    for pid, reason in p.get('refused', {}).items():
        key = re.sub(r'[0-9.]+', '#', reason.split(' (')[0])[:40]
        refusals[key] = refusals.get(key, 0) + 1
        m = re.match(r'tangent to kept face (\d+) \((\w+), ([\d.]+) mm2\)', reason)
        if m:
            f = int(m.group(1))
            tangent.append(dict(patch=int(pid), face=f, kind=m.group(2), area_mm2=float(m.group(3)),
                                origin=origins[f]))
    by = {}
    for t in tangent:
        k = '%s %s' % (t['origin'], t['kind'])
        by[k] = by.get(k, 0) + 1
    rec = dict(hybrid=hybrid, faces=hy.nf, feature_faces=origins.count('feature'), v0516_faces=origins.count('v0516'),
               triangles=len(tri), triangles_v0516=sum(origins[f] == 'v0516' for f in tri),
               patches=p.get('patches'), modes=p.get('modes'), refusals=refusals, tangent_by_origin=by,
               tangent_refusals=tangent)
    with open(out, 'w', encoding='utf-8') as fh:
        json.dump(rec, fh, indent=1)
    print('%s: %d faces (%d feature, %d v0.5.16), %d triangles (%d v0.5.16); patches %s, modes %s; tangent refusals '
          'by the face they meet: %s' % (os.path.basename(hybrid), hy.nf, rec['feature_faces'], rec['v0516_faces'],
                                         len(tri), rec['triangles_v0516'], p.get('patches'), p.get('modes'), by))


if __name__ == '__main__':
    main()
