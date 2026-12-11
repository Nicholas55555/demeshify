"""What else a mask's splice boxes hold: STL triangles that overlap a region's box (or a cut letter's box) and are
neither lettering nor on the host plane, and how far the box could reach on each side before it meets one.

A splice box's walls should cross only the host face and the material under it: a wall across a blend or another
design face makes a seam where the rebuilt surface and v0.5.16's facets do not meet.

usage: python -I box_check.py <mask.json> <stl> [--json out.json]
"""
import argparse
import json
import sys

import numpy as np

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
from detect import read_stl  # noqa: E402

SIDES = ('x-', 'x+', 'y-', 'y+', 'z-', 'z+')


def overlaps(tri, lo, hi):
    """triangle / axis-aligned box overlap (separating axes: the box's 3, the triangle's normal, 9 edge crosses)"""
    centre, half = (lo + hi) / 2, (hi - lo) / 2
    v = tri - centre[None, None, :]
    out = np.ones(len(tri), bool)
    for k in range(3):                                   # box faces
        out &= (v[:, :, k].min(axis=1) <= half[k]) & (v[:, :, k].max(axis=1) >= -half[k])
    e = [v[:, 1] - v[:, 0], v[:, 2] - v[:, 1], v[:, 0] - v[:, 2]]
    n = np.cross(e[0], e[1])                             # triangle plane
    r = np.abs(n) @ half
    s = np.einsum('ij,ij->i', n, v[:, 0])
    out &= np.abs(s) <= r + 1e-12
    for edge in e:                                       # edge x box axis
        for k in range(3):
            axis = np.cross(edge, np.eye(3)[k])
            p = np.einsum('ijk,ik->ij', v, axis)
            r = np.abs(axis) @ half
            out &= (p.min(axis=1) <= r + 1e-12) & (p.max(axis=1) >= -r - 1e-12)
    return out


def reach(tri, others, lo, hi, side, limit=0.5):
    """how far the box (lo, hi) can grow on one side, the others held, before it overlaps one of `others` (<= limit)"""
    if not len(others):
        return limit
    a, b = 0.0, limit
    k, plus = 'xyz'.index(side[0]), side[1] == '+'

    def grown(m):
        g_lo, g_hi = lo.copy(), hi.copy()
        if plus:
            g_hi[k] += m
        else:
            g_lo[k] -= m
        return g_lo, g_hi
    if not overlaps(tri[others], *grown(limit)).any():
        return limit
    if overlaps(tri[others], *grown(0.0)).any():
        return 0.0
    for _ in range(30):
        m = (a + b) / 2
        if overlaps(tri[others], *grown(m)).any():
            b = m
        else:
            a = m
    return a


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mask')
    parser.add_argument('stl')
    parser.add_argument('--json')
    args = parser.parse_args()
    mask = json.load(open(args.mask, encoding='utf-8'))
    vertices, faces, digest = read_stl(args.stl)
    if digest != mask['stl']['sha256']:
        raise SystemExit('the STL is not the one the mask was made from')
    tri = vertices[faces]
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = 0.5 * np.linalg.norm(normals, axis=1)
    normals /= np.maximum(2 * area, 1e-300)[:, None]
    lettering = np.zeros(len(faces), bool)
    lettering[mask['triangles_all']] = True
    rows = []
    for region in mask['regions']:
        normal = np.array(region['frame']['normal'], float)
        h = tri @ normal - float(region['host']['offset'])
        on_host = np.all(np.abs(h) < 1e-4, axis=1)
        boxes = [('region', region['box'], region['triangles'])]
        boxes += [(f'cut letter {k + 1}', c['box'], c['triangles']) for k, c in enumerate(region['cut_components'])]
        for label, box, own in boxes:
            lo, hi = np.array(box[0], float), np.array(box[1], float)
            pts = vertices[np.unique(faces[np.array(own)])]
            core_lo, core_hi = pts.min(axis=0), pts.max(axis=0)          # the lettering itself, no margin
            inside = overlaps(tri, lo, hi)
            other = np.flatnonzero(inside & ~lettering & ~on_host)
            kinds = {}
            for t in other.tolist():
                n = normals[t]
                key = (tuple(np.round(n, 3).tolist()), round(float(tri[t].mean(axis=0) @ n), 3))
                kinds.setdefault(key, []).append(t)
            groups = []
            for (n, d), members in sorted(kinds.items(), key=lambda item: -len(item[1])):
                m = np.array(members)
                groups.append({'normal': list(n), 'offset': d, 'triangles': len(m),
                               'area_mm2': round(float(area[m].sum()), 4),
                               'from': tri[m].reshape(-1, 3).min(axis=0).round(4).tolist(),
                               'to': tri[m].reshape(-1, 3).max(axis=0).round(4).tolist(),
                               'host_level_mm': [round(float(h[m].min()), 4), round(float(h[m].max()), 4)]})
            # the margin each side may have, the other sides at none, before the box meets one of them
            all_other = np.flatnonzero(~lettering & ~on_host)
            near = all_other[overlaps(tri[all_other], core_lo - 0.5, core_hi + 0.5)]
            margins = {side: round(reach(tri, near, core_lo, core_hi, side), 4) for side in SIDES}
            rows.append({'region': region['name'], 'box': label, 'overlapping_triangles': int(inside.sum()),
                         'lettering': int((inside & lettering).sum()), 'host_plane': int((inside & on_host).sum()),
                         'other': int(len(other)), 'other_groups': groups, 'safe_margin_mm_per_side': margins,
                         'lettering_box': [core_lo.round(4).tolist(), core_hi.round(4).tolist()]})
    for r in rows:
        print(f"{mask['part']} {r['region']} {r['box']}: {r['overlapping_triangles']} triangles in the box: lettering "
              f"{r['lettering']}, host plane {r['host_plane']}, other {r['other']}; margins that keep others out "
              f"{r['safe_margin_mm_per_side']}")
        for g in r['other_groups'][:8]:
            print(f"    {g['triangles']:4d} triangles n={g['normal']} n.x={g['offset']} area {g['area_mm2']} mm2, "
                  f"heights {g['host_level_mm']} mm, {g['from']} .. {g['to']}")
    if args.json:
        json.dump({'part': mask['part'], 'boxes': rows}, open(args.json, 'w', encoding='utf-8'), indent=1)


if __name__ == '__main__':
    main()
