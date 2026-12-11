"""The compiled winding number against the NumPy one, bit for bit, on real meshes.

usage: python -I -B test_winding_kernel.py <engine with the kernel> <stl> [<stl> ...] [--points 400]
Per mesh: points in its bounding box, points just off its surface (a vertex moved by 1e-9 to 1e-2 mm), its
vertices themselves, its triangles' centres, and points in a triangle's plane outside it (exact zeros). Prints how many numbers differ (must be 0) and the two times.
"""
import argparse
import sys
import time

import numpy as np


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('engine')
    ap.add_argument('stls', nargs='+')
    ap.add_argument('--points', type=int, default=400)
    a = ap.parse_args()
    sys.path.insert(0, a.engine)
    from flatface import native
    from flatface.rebuild_kernel import winding_number
    from flatface.rebuild_recognise import load_mesh

    assert native.kernels is not None and hasattr(native.kernels, 'winding_numbers'), 'no winding kernel'
    rng = np.random.default_rng(7)
    total_bad = 0
    for stl in a.stls:
        mesh, _ = load_mesh(stl, 1.0)
        triangles = mesh.vertices[mesh.faces]
        vertices = np.asarray(mesh.vertices, dtype=float)
        low, high = mesh.bounds
        n = a.points
        inside_box = low + rng.random((n, 3)) * (high - low)
        picked = vertices[rng.integers(0, len(vertices), n)]
        offsets = rng.normal(size=(n, 3))
        offsets *= (10.0 ** rng.uniform(-9, -2, n) / np.linalg.norm(offsets, axis=1))[:, None]
        near = picked + offsets
        exact = vertices[rng.integers(0, len(vertices), max(1, n // 10))]
        centres = triangles[rng.integers(0, len(triangles), max(1, n // 10))].mean(axis=1)
        chosen = triangles[rng.integers(0, len(triangles), n)]          # in a triangle's plane, outside it
        reach = rng.uniform(1.5, 4.0, n)[:, None]
        in_plane = np.concatenate([chosen[:, 0] + reach * (chosen[:, 1] - chosen[:, 0]),
                                   chosen[:, 0] - reach * (chosen[:, 2] - chosen[:, 0])])
        points = np.concatenate([inside_box, near, exact, centres, in_plane])
        native.use_kernels(False)
        t0 = time.perf_counter()
        expected = winding_number(triangles, points)
        t1 = time.perf_counter()
        native.use_kernels(True)
        got = winding_number(triangles, points)
        t2 = time.perf_counter()
        bad = int(np.sum(expected.view(np.int64) != got.view(np.int64)))
        total_bad += bad
        worst = float(np.nanmax(np.abs(expected - got))) if bad else 0.0
        print('%-40s %6d triangles %5d points: %d differ (largest %.3g); NumPy %.2f s, kernel %.3f s' % (
            stl.replace('\\', '/').rsplit('/', 1)[-1][:40], len(triangles), len(points), bad, worst, t1 - t0, t2 - t1))
    print('all meshes: %d numbers differ' % total_bad)
    return 1 if total_bad else 0


if __name__ == '__main__':
    sys.exit(main())
