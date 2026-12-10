"""Debug: plan the pass (skipping given patches), then report every border piece whose edge deviates.

usage: python -I debug_borders.py <step> <reports root> <exclude ids comma-separated or -> [min dev]
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import surgery as SG  # noqa: E402
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from grouping_pass import PartPass  # noqa: E402
from patchdata import StlPoints, stl_path_for  # noqa: E402


def main():
    step, reports = sys.argv[1], sys.argv[2]
    exclude = [] if sys.argv[3] == '-' else [int(x) for x in sys.argv[3].split(',')]
    min_dev = float(sys.argv[4]) if len(sys.argv) > 4 else 1e-6
    idx = BrepIndex(only_solid(read_step(step)))
    stl = StlPoints(stl_path_for(step, reports))
    pp = PartPass(idx, stl, exclude=exclude, log=print)
    removed, replaced, new_faces = pp.run()
    pp.apply_moves()
    pp.finalise_edges()
    for b in pp.borders:
        for pc in b.pieces:
            if pc['dev'] <= min_dev:
                continue
            per = []
            for s, loc in pc['surfaces']:
                per.append('%s:%.1e' % (type(s).__name__.replace('Geom_', ''), SG.measure_edge(pc['edge'], [(s, loc)])))
            sides = []
            for (kind, key), _ in b.sides:
                if kind == 'face':
                    sides.append('face %d %s' % (key, idx.kind[key]))
                else:
                    p = pp.active[key]
                    sides.append('patch %d %s%s' % (key, p.mode, '' if p.mode != 'absorb' else ' host %d %s' % (p.host, idx.kind[p.host])))
            print('border %3d piece t %.4f..%.4f dev %.2e | %s | ends pinned %s %s | per surface %s' % (
                b.bid, pc['ta'], pc['tb'], pc['dev'], ' / '.join(sides), b.vids[0] in pp.pinned, b.vids[-1] in pp.pinned,
                ', '.join(per)))
    pp.rollback()


if __name__ == '__main__':
    main()
