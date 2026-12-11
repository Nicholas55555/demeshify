"""The cylinder seeds that fit a radius over a limit, with what their two regions say of themselves.

    python -I trace_big_seed.py ENGINE_ROOT LIMIT_MM FILE

Wraps rebuild_recognise._fit_cylinder during recognition. Per fit over the limit: the two regions' triangle counts,
areas, recorded noise (as an angle), the crease between their normals, the angle their centres make about the fitted
axis (what a true cylinder of that radius bends between them), and the centre of the pair.
"""
import math
import pathlib
import sys

sys.path.insert(0, sys.argv[1])

import numpy as np  # noqa: E402

from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402


def main():
    limit = float(sys.argv[2])
    path = sys.argv[3]
    mesh, _ = rr.load_mesh(path)
    if mesh.volume < 0:
        mesh.invert()
    original = rr._fit_cylinder
    seen = []

    def wrapped(mesh_, regions, ids, axis):
        cylinder = original(mesh_, regions, ids, axis)
        if cylinder.radius > limit and len(ids) == 2:
            one, two = (regions[k] for k in ids)
            crease = math.degrees(math.acos(float(np.clip(one['normal'] @ two['normal'], -1.0, 1.0))))
            bend = abs(math.degrees(math.atan2(np.linalg.norm(one['center'] - two['center']), cylinder.radius)))
            seen.append((tuple(ids), len(one['faces']), len(two['faces']), one['area'], two['area'],
                         math.degrees(math.atan(min(one['noise'], 1e9))), math.degrees(math.atan(min(two['noise'], 1e9))),
                         crease, bend, cylinder.radius, (one['center'] + two['center']) / 2))
        return cylinder

    rr._fit_cylinder = wrapped
    threads = find_threads(mesh) if len(mesh.faces) >= 500 else []
    found = rr.recognise(mesh, 0.1, threads)
    print(f'{pathlib.Path(path).name}: {len(found["cylinders"])} cylinders; {len(seen)} seed fits over {limit} mm')
    for ids, n1, n2, a1, a2, e1, e2, crease, bend, radius, centre in seen[:20]:
        print(f'  regions {ids}: {n1}+{n2} triangles, areas {a1:.4f}+{a2:.4f} mm2, noise {e1:.3f}+{e2:.3f} deg, '
              f'crease {crease:.3f} deg, bend about the fitted axis {bend:.6f} deg, R {radius:.6g}, '
              f'centre {np.round(centre, 3).tolist()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
