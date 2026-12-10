"""Build one STL in-process and print the stacks that hold a cylinder of about the given radius: members, kinds, the
lead, whether each member carries the pass's values, and the radii and centre the stack ended with.

usage: python -I debug_stack.py <engine folder> <stl> <radius>
"""
import sys

import numpy as np

sys.path.insert(0, sys.argv[1])
from flatface import rebuild_patches as rp  # noqa: E402
from flatface.rebuild_recognise import load_mesh, recognise  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402

target = float(sys.argv[3])
original_fit_stack = rp._fit_stack
seen = set()


def fit_stack(stack, outlines, candidates, *args, **kwargs):
    result = original_fit_stack(stack, outlines, candidates, *args, **kwargs)
    members = [n for n in stack if candidates[n][0] == "cylinder"] if isinstance(result, tuple) and any(abs(float(b.radius or 0) - target) < 0.01 for b in result[0]) else []
    if members and isinstance(result, tuple):
        key = tuple(sorted(stack))
        if key not in seen:
            seen.add(key)
            for band in result[0]:
                surface = candidates[band.number][1]
                print(f'stack {sorted(stack)} member {band.number} {candidates[band.number][0]} '
                      f'triangles {len(candidates[band.number][2])} design {getattr(surface, "design", None) is not None} '
                      f'surface axis {np.round(surface.axis, 9).tolist()} band axis {np.round(band.axis, 12).tolist()} '
                      f'radius {band.radius} origin {np.round(band.origin, 7).tolist()}')
    return result


rp._fit_stack = fit_stack
mesh, _ = load_mesh(sys.argv[2], 1.0)
if mesh.volume < 0:
    mesh.invert()
found = recognise(mesh, 0.1, find_threads(mesh) if len(mesh.faces) >= 500 else [])
shape, facts = rp.build_on_mesh(mesh, found, 0.1, {})
print('tier', facts['tier'])
