"""Inspect the letter-wall regions of a 0.6.1 STEP: their border loops, the faces those loops lie on, levels.

Usage: python -I letters_inspect.py <0.6.1 step> [--axis 0,1,0]
A letter-wall region = facets (planar faces with 3 edges or under 4 mm2) joined across shared edges, all with normals
square to AXIS within 2 deg, 2+ facets. Reads only.
"""
import math
import os
import sys
from collections import Counter, defaultdict

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'vendor'))
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402

FACET_MM2 = 4.0
SQUARE_DEG = 2.0


def wall_regions(ix, axis):
    facet = [ix.kind[f] == 'plane' and (len(ix.face_edges[f]) == 3 or ix.area[f] < FACET_MM2) for f in range(ix.nf)]
    seen = [False] * ix.nf
    regions = []
    for f in range(ix.nf):
        if not facet[f] or seen[f]:
            continue
        stack, mem = [f], []
        seen[f] = True
        while stack:
            a = stack.pop()
            mem.append(a)
            for b in ix.face_neighbours(a):
                if facet[b] and not seen[b]:
                    seen[b] = True
                    stack.append(b)
        N = ix.normal[mem]
        if len(mem) >= 2 and np.max(np.abs(N @ axis)) <= math.sin(math.radians(SQUARE_DEG)):
            regions.append(sorted(mem))
    return regions, facet


def border_loops(ix, region):
    rs = set(region)
    border = []          # (edge index, outside face)
    for f in region:
        for e in ix.face_edges[f]:
            o = ix.other_face(e, f)
            if o is None or o not in rs:
                border.append((e, o))
    # chain edges into loops through shared vertices
    by_v = defaultdict(list)
    for k, (e, _) in enumerate(border):
        a, b = ix.edge_ends[e]
        by_v[a].append(k)
        by_v[b].append(k)
    used = [False] * len(border)
    loops = []
    for k0 in range(len(border)):
        if used[k0]:
            continue
        used[k0] = True
        e0 = border[k0][0]
        start, cur = ix.edge_ends[e0]
        seq = [k0]
        while cur != start:
            nxt = [k for k in by_v[cur] if not used[k]]
            if not nxt:
                break
            k = nxt[0]
            used[k] = True
            seq.append(k)
            a, b = ix.edge_ends[border[k][0]]
            cur = b if a == cur else a
        loops.append({'edges': [border[k][0] for k in seq], 'faces': Counter(border[k][1] for k in seq),
                      'closed': cur == start})
    return loops


def main():
    step = sys.argv[1]
    axis = np.array([float(x) for x in sys.argv[sys.argv.index('--axis') + 1].split(',')]) if '--axis' in sys.argv \
        else np.array([0.0, 1.0, 0.0])
    ix = BrepIndex(only_solid(read_step(step)))
    regions, facet = wall_regions(ix, axis)
    print(f'{os.path.basename(os.path.dirname(step))}: faces {ix.nf}, wall regions {len(regions)}, '
          f'facets in them {sum(len(r) for r in regions)}')
    kinds = Counter()
    for r in regions:
        loops = border_loops(ix, r)
        desc = []
        for lp in loops:
            parts = []
            for fo, n in lp['faces'].most_common():
                if fo is None:
                    parts.append(f'free x{n}')
                    continue
                k = ix.kind[fo]
                lvl = ''
                if k == 'plane':
                    nrm = ix.normal[fo]
                    lvl = f' n={np.round(nrm, 3).tolist()} y={ix.centre[fo] @ axis:.3f} A={ix.area[fo]:.1f}'
                parts.append(f'{k}{" facet" if facet[fo] else ""} #{fo}{lvl} x{n}')
            desc.append(('closed ' if lp['closed'] else 'OPEN ') + '; '.join(parts))
        sig = tuple(sorted(len(lp['faces']) for lp in loops))
        kinds[(len(loops), sig)] += 1
        ys = np.unique(np.round(ix.point[sorted({v for f in r for v in ix.face_vertices[f]})] @ axis, 4))
        print(f'  region {len(r)} facets, levels {ys.tolist()[:6]}, loops {len(loops)}')
        for d in desc:
            print('     ', d[:230])
    print('loop patterns (number of loops, faces per loop):', dict(kinds))


if __name__ == '__main__':
    main()
