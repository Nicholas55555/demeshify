"""What the cylinder seed's bend test changes: recognition with the old test (the crease alone) and the new one.

    python -I bend_effect.py ENGINE_ROOT FILE [FILE ...]

Per file, recognition runs twice in this one process: once with Cylinder.turn_between returning infinity (so the
seed test takes the crease, as before) and once as it is. Prints SAME, or DIFF with the cylinders only one run has
(radius, triangles, centre) and how many triangles change label.
"""
import math
import pathlib
import sys
import time

sys.path.insert(0, sys.argv[1])

import numpy as np  # noqa: E402

from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402


def recognised(path):
    mesh, _ = rr.load_mesh(path)
    if mesh.volume < 0:
        mesh.invert()
    threads = find_threads(mesh) if len(mesh.faces) >= 500 else []
    found = rr.recognise(mesh, 0.1, threads)
    keys = [(round(c.radius, 6), len(c.faces), tuple(np.round(mesh.triangles_center[np.asarray(c.faces, dtype=int)]
                                                              .mean(axis=0), 3).tolist()))
            for c in found['cylinders']]
    # labels as a partition: each surface's kind and its set of triangles, so renumbering alone changes nothing
    members = {}
    for index, (kind, number) in enumerate(found['label']):
        members.setdefault((kind, int(number)), []).append(index)
    return set(keys), {(kind, frozenset(ids)) for (kind, _), ids in members.items()}


def main():
    real = rr.Cylinder.turn_between
    for path in sys.argv[2:]:
        started = time.perf_counter()
        rr.Cylinder.turn_between = lambda self, one, two: math.inf
        old_cylinders, old_labels = recognised(path)
        rr.Cylinder.turn_between = real
        new_cylinders, new_labels = recognised(path)
        changed = sum(len(ids) for _, ids in old_labels ^ new_labels)  # triangles in groups only one run has
        name = pathlib.Path(path).name
        seconds = time.perf_counter() - started
        if old_cylinders == new_cylinders and not changed:
            print(f'SAME {name} ({len(new_cylinders)} cylinders, {seconds:.0f} s)', flush=True)
            continue
        print(f'DIFF {name}: {changed} triangles in groups that differ; only before {sorted(old_cylinders - new_cylinders)}; '
              f'only after {sorted(new_cylinders - old_cylinders)} ({seconds:.0f} s)', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
