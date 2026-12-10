"""Blend features from the rounds v0.5.16 already recognised: every blend face (cylinder or torus meeting two faces
tangentially) becomes a fillet of its radius on the sharp edge between the two design surfaces it touches.
Features are grouped by radius, larger first. Extra features (e.g. crossing fillets v0.5.16 left as facets) can be
appended from a JSON list.

usage: python -I features_from_v516.py <v0.5.16 step> <surfaces.json> <out features.json> [extra.json] [name]
"""
import json
import sys
from collections import defaultdict

import numpy as np

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
import frlib as fl  # noqa: E402
import surfaces as sf  # noqa: E402


def main():
    step, surf_json, out = sys.argv[1:4]
    extra = json.load(open(sys.argv[4])) if len(sys.argv) > 4 and sys.argv[4] != '-' else []
    name = sys.argv[5] if len(sys.argv) > 5 else 'part'
    rows = json.load(open(surf_json))
    face_to_s = {}
    for k, r in enumerate(rows):
        for f in r['faces']:
            face_to_s[int(f)] = k
    shape = fl.read_step(step)
    faces, infos, angles = sf.classify(shape)
    by_radius = defaultdict(list)
    report = []
    for i, info in enumerate(infos):
        if info['kind'] not in ('cylinder', 'torus') or i in face_to_s:
            continue
        r = info['radius'] if info['kind'] == 'cylinder' else info['minor']
        if r > 3.4:
            continue
        nb = sorted({face_to_s[j] for j in info['tangent_to'] if j in face_to_s})
        rs = round(round(r / 0.05) * 0.05, 3)
        report.append((i, info['kind'], round(r, 4), rs, nb))
        if len(nb) == 2 and abs(r - rs) < 0.003:
            if nb not in by_radius[rs]:
                by_radius[rs].append(nb)
    feats = []
    for k, (r, pairs) in enumerate(sorted(by_radius.items(), key=lambda kv: -kv[0])):
        feats.append({'id': 'R%d' % (k + 1), 'type': 'fillet', 'radius': r, 'pairs': pairs,
                      'note': 'rounds of r %g that v0.5.16 recognised' % r})
    feats = extra + feats
    json.dump({'name': name, 'features': feats}, open(out, 'w'), indent=1)
    for row in report:
        print('v0.5.16 face %4d %-8s r %.4f -> %.3f touches %s' % row)
    for f in feats:
        print(f['id'], f['type'], f.get('radius', f.get('distances')), len(f['pairs']), 'pairs')


if __name__ == '__main__':
    main()
