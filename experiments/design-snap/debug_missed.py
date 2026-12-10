"""Build one STL in-process and log the corners that flat groups of interest miss (_place's `missed`), with the
pinned place, its distance from the group's plane and from the STL's vertex.

usage: python -I debug_missed.py <engine folder> <stl> <group> [<group> ...]
"""
import sys

import numpy as np

sys.path.insert(0, sys.argv[1])
from flatface import rebuild_patches as rp  # noqa: E402
from flatface.rebuild_recognise import load_mesh, recognise  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402

wanted = {int(x) for x in sys.argv[3:]}
seen = set()
original_place = rp._place
original_fit_stack = rp._fit_stack
holder = {}


def place(original, flats, users, size, frozen, pinned):
    points, missed = original_place(original, flats, users, size, frozen, pinned)
    for index, vertex in missed:
        flat = flats[index]
        if flat.group not in wanted:
            continue
        spot = pinned.get(vertex)
        key = (flat.group, vertex, None if spot is None else tuple(np.round(spot, 9)))
        if key in seen:
            continue
        seen.add(key)
        off_plane = None if spot is None else float(flat.normal @ (spot - flat.origin))
        moved = None if spot is None else float(np.linalg.norm(spot - original[vertex]))
        others = sorted(users.get(vertex, ()))
        print(f'group {flat.group} misses vertex {vertex} at {np.round(original[vertex], 4).tolist()}: pinned '
              f'{None if spot is None else np.round(spot, 7).tolist()} off its plane by '
              f'{None if off_plane is None else f"{off_plane * 1000:.5f} um"}, moved {None if moved is None else f"{moved * 1000:.4f} um"}; '
              f'flat users {[flats[i].group for i in others]}, pinned by {holder.get("by", {}).get(vertex)}')
    return points, missed


rp._place = place
original_pipe_band = rp._pipe_band


def fit_stack(stack, outlines, candidates, *args, **kwargs):
    result = original_fit_stack(stack, outlines, candidates, *args, **kwargs)
    if isinstance(result, tuple):
        for band in result[0]:
            for vertex in getattr(band, 'pinned', ()):
                holder.setdefault('by', {}).setdefault(vertex, set()).add(
                    (band.number, candidates[band.number][0], round(float(getattr(candidates[band.number][1], 'radius', 0) or 0), 7)))
    return result


def pipe_band(number, runs, candidates, *args, **kwargs):
    band = original_pipe_band(number, runs, candidates, *args, **kwargs)
    for vertex in getattr(band, 'pinned', ()):
        holder.setdefault('by', {}).setdefault(vertex, set()).add((number, 'pipe', round(float(candidates[number][1].radius), 7)))
    return band


rp._fit_stack = fit_stack
rp._pipe_band = pipe_band
mesh, _ = load_mesh(sys.argv[2], 1.0)
if mesh.volume < 0:
    mesh.invert()
found = recognise(mesh, 0.1, find_threads(mesh) if len(mesh.faces) >= 500 else [])
shape, facts = rp.build_on_mesh(mesh, found, 0.1, {})
print('snap', rp.DESIGN_SNAP, 'tier', facts['tier'])
