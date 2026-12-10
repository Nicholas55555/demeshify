"""List a rebuilt STEP's design-size faces: every curved face, and planar faces of at least <min_area> mm2,
grouped by the surface they lie on (same kind and parameters within 1e-4 mm / 1e-5 rad).

usage: python -I census.py <step> [min_area=1.0] [out.json]
"""
import json
import sys

import numpy as np

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
from frlib import TopAbs_FACE, describe_face, items, jsonable, read_step, mapped, TopAbs_SOLID  # noqa: E402


def key_of(info):
    k = info['kind']
    if k == 'plane':
        n = info['normal']
        return (k, tuple(np.round(n, 4)), round(info['offset'], 3))
    if k == 'cylinder':
        a = info['axis'] * np.sign(info['axis'][np.argmax(np.abs(info['axis']))])
        p = info['point'] - (info['point'] @ a) * a
        return (k, tuple(np.round(a, 4)), tuple(np.round(p, 3)), round(info['radius'], 3))
    if k in ('cone', 'torus'):
        a = info['axis'] * np.sign(info['axis'][np.argmax(np.abs(info['axis']))])
        p = info['point'] - (info['point'] @ a) * a
        extra = (round(np.degrees(info['half_angle']), 3),) if k == 'cone' else (round(info['major'], 3), round(info['minor'], 3))
        return (k, tuple(np.round(a, 4)), tuple(np.round(p, 3))) + extra
    if k == 'sphere':
        return (k, tuple(np.round(info['centre'], 3)), round(info['radius'], 3))
    return (k, id(info))


def main():
    step = sys.argv[1]
    min_area = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
    out = sys.argv[3] if len(sys.argv) > 3 else None
    shape = read_step(step)
    faces = items(shape, TopAbs_FACE)
    print('faces', len(faces), 'solids', mapped(shape, TopAbs_SOLID).Extent())
    groups = {}
    small = 0
    rows = []
    for i, f in enumerate(faces):
        info = describe_face(f)
        info['index'] = i
        rows.append(info)
        if info['kind'] == 'plane' and info['area'] < min_area:
            small += 1
            continue
        groups.setdefault(key_of(info), []).append(info)
    print('small planar faces (< %.2f mm2): %d' % (min_area, small))
    order = sorted(groups.items(), key=lambda kv: -sum(i['area'] for i in kv[1]))
    for key, members in order:
        area = sum(m['area'] for m in members)
        m0 = members[0]
        if m0['kind'] == 'plane':
            desc = 'n=%s d=%.5f' % (np.round(m0['normal'], 5).tolist(), m0['offset'])
        elif m0['kind'] == 'cylinder':
            desc = 'axis=%s pt=%s R=%.6f %s' % (np.round(m0['axis'], 5).tolist(), np.round(m0['point'], 4).tolist(),
                                              m0['radius'], 'hole' if m0['hole'] else 'boss')
        elif m0['kind'] == 'cone':
            desc = 'axis=%s apex=%s half=%.4f deg' % (np.round(m0['axis'], 5).tolist(), np.round(m0['apex'], 4).tolist(),
                                                     np.degrees(m0['half_angle']))
        elif m0['kind'] == 'torus':
            desc = 'axis=%s pt=%s R=%.5f r=%.5f' % (np.round(m0['axis'], 5).tolist(), np.round(m0['point'], 4).tolist(),
                                                    m0['major'], m0['minor'])
        elif m0['kind'] == 'sphere':
            desc = 'c=%s R=%.5f' % (np.round(m0['centre'], 4).tolist(), m0['radius'])
        else:
            desc = ''
        print('%-9s %3d faces %9.3f mm2  %s  faces %s  centre %s' % (
            m0['kind'], len(members), area, desc, [m['index'] for m in members][:8],
            np.round(m0['centre'], 2).tolist()))
    if out:
        json.dump(jsonable(rows), open(out, 'w'), indent=0)


if __name__ == '__main__':
    main()
