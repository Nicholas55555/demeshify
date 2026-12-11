"""Survey the smooth facet patches of a v0.5.16 STEP: shape, borders, neighbours, junctions.

usage: python -I survey.py <step> [min_faces] [theta]
"""
import os
import sys
import time
from collections import Counter

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import regions as R  # noqa: E402
from brep_index import BrepIndex, only_solid, read_step


def main():
    step = sys.argv[1]
    min_faces = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    theta = float(sys.argv[3]) if len(sys.argv) > 3 else R.THETA
    t0 = time.perf_counter()
    idx = BrepIndex(only_solid(read_step(step)))
    cand = R.candidates(idx)
    groups = R.group(idx, cand, theta)
    print('%s: %d faces, %d facets, %d strips, %d patches (%d with >= %d faces), index %.1f s' % (
        step.split('/')[-1].split('\\')[-1], idx.nf, (cand == 3).sum(), (cand == 4).sum(), len(groups),
        sum(1 for g in groups if len(g) >= min_faces), min_faces, time.perf_counter() - t0))
    tol_hist = Counter()
    for t in idx.edge_tol:
        tol_hist['<=1e-7' if t <= 1e-7 else '<=1e-6' if t <= 1e-6 else '<=1e-5' if t <= 1e-5 else '<=1e-4' if t <= 1e-4
                 else '>1e-4'] += 1
    print('  edge tolerances:', dict(tol_hist))
    for gi, faces in enumerate(groups):
        if len(faces) < min_faces:
            continue
        reg = R.Region(idx, faces)
        area = idx.area[faces].sum()
        pts = idx.point[reg.vertices]
        normals = idx.normal[faces]
        mean_n = (normals * idx.area[faces][:, None]).sum(0)
        mean_n /= np.linalg.norm(mean_n)
        spread = np.degrees(np.arccos(np.clip(normals @ mean_n, -1, 1))).max()
        kinds = Counter(cand[f] for f in faces)
        print('patch %d: %d faces (%d facets, %d strips), %.3f mm2, %d vertices, euler %d, loops %d%s, normal spread %.0f deg,'
              ' box %s..%s' % (gi, len(faces), kinds[3], kinds[4], area, len(reg.vertices), reg.euler, len(reg.loops),
                               ' PINCHED' if reg.pinched else '', spread, pts.min(0).round(2), pts.max(0).round(2)))
        for li, loop in enumerate(reg.loops):
            runs = reg.runs(loop)
            closed = loop[-1][2] == loop[0][1]
            print('  loop %d: %d edges%s, %d runs' % (li, len(loop), '' if closed else ' OPEN', len(runs)))
            for nb, items in runs:
                angles = np.array([reg.border_angle(e) for e, _, _ in items])
                tols = np.array([idx.edge_tol[e] for e, _, _ in items])
                length = sum(idx.edge_length[e] for e, _, _ in items)
                start_v = items[0][1]
                # edges at the run's start vertex that are not region edges: their tolerance (exact junction or not)
                junction = [e for e in idx.vertex_edges[start_v] if e not in reg.edges]
                jt = max((idx.edge_tol[e] for e in junction), default=0.0)
                nb_kind = idx.kind[nb] + ('/' + str(R.candidates(idx)[nb]) if False else '')
                cand_tag = ' cand' if cand[nb] else ''
                print('    face %5d %-10s%s %3d edges %6.2f mm, angle med %5.1f max %5.1f, edge tol max %.1e;'
                      ' junction at v%d: %d outside edges, tol max %.1e' % (
                          nb, nb_kind, cand_tag, len(items), length, np.nanmedian(angles), np.nanmax(angles),
                          tols.max(), start_v, len(junction), jt))


if __name__ == '__main__':
    main()
