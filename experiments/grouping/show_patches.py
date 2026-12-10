"""Picture of a STEP's facet patches (each its own colour), whole part or around one patch.

usage: python -I show_patches.py <step> <out.png> dx dy dz [patch_index reach_mm] [--edges]
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import regions as R  # noqa: E402
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from render import render  # noqa: E402


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    step, png = args[0], args[1]
    view = [float(x) for x in args[2:5]]
    idx = BrepIndex(only_solid(read_step(step)))
    groups = R.group(idx, R.candidates(idx))
    groups = [g for g in groups if len(g) >= 2]
    focus = reach = None
    if len(args) > 5:
        k = int(args[5])
        reach = float(args[6])
        reg = R.Region(idx, groups[k])
        focus = idx.point[reg.vertices].mean(0).tolist()
        if view == [0.0, 0.0, 0.0]:   # look along the patch's mean outward normal
            n = (idx.normal[groups[k]] * idx.area[groups[k]][:, None]).sum(0)
            view = (n / np.linalg.norm(n)).tolist()
    render(idx.shape, png, groups, view, focus=focus, reach=reach, kinds=idx.kind, edges='--edges' in sys.argv)
    print('wrote', png)


if __name__ == '__main__':
    main()
