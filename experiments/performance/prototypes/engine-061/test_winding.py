"""Is the winding number on threads (one point per task) bit for bit the engine's, and how much faster?

usage: python -I -B test_winding.py <engine folder> <stl> [--points 4000] [--per-call 8] [--threads 0]
The points are drawn inside the STL's bounding box (a fixed seed) and handed over in calls of --per-call points, as
the repair route hands over each cell's interior points. Prints the bit comparison and the times.
"""
import argparse
import sys
import time

import numpy as np


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('engine')
    ap.add_argument('stl')
    ap.add_argument('--points', type=int, default=4000)
    ap.add_argument('--per-call', type=int, default=8)
    ap.add_argument('--threads', type=int, default=0)
    a = ap.parse_args()
    sys.path.insert(0, a.engine)
    from flatface.rebuild_kernel import winding_number
    from flatface.rebuild_recognise import load_mesh
    sys.path.insert(0, __file__.rsplit('\\', 1)[0].rsplit('/', 1)[0])
    from winding import winding_number_threaded

    mesh, _ = load_mesh(a.stl, 1.0)
    triangles = mesh.vertices[mesh.faces]
    low, high = mesh.bounds
    rng = np.random.default_rng(0)
    points = low + rng.random((a.points, 3)) * (high - low)
    calls = [points[i:i + a.per_call] for i in range(0, len(points), a.per_call)]
    t0 = time.perf_counter()
    before = np.concatenate([winding_number(triangles, call) for call in calls])
    t1 = time.perf_counter()
    after = np.concatenate([winding_number_threaded(triangles, call, a.threads or None) for call in calls])
    t2 = time.perf_counter()
    same = before.tobytes() == after.tobytes()
    print('%d triangles, %d points in calls of %d: bit for bit the same: %s; votes the same: %s' % (
        len(triangles), len(points), a.per_call, same, bool(((before > 0.5) == (after > 0.5)).all())))
    print('engine %.2f s, threaded %.2f s (%.1fx)' % (t1 - t0, t2 - t1, (t1 - t0) / max(t2 - t1, 1e-9)))
    return 0 if same else 1


if __name__ == '__main__':
    sys.exit(main())
