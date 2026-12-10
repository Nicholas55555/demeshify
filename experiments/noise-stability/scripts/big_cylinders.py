"""Cylinders that recognition names with a radius over a limit: a near-flat region taken for a curved one.

    python -I big_cylinders.py ENGINE_ROOT LIMIT_MM FILE [FILE ...]

Per file and per such cylinder: its number, radius, axis, point, triangle count, and the spread of its triangles'
normals (degrees), with the triangles' centre.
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
    for path in sys.argv[3:]:
        mesh, _ = rr.load_mesh(path)
        if mesh.volume < 0:
            mesh.invert()
        threads = find_threads(mesh) if len(mesh.faces) >= 500 else []
        found = rr.recognise(mesh, 0.1, threads)
        big = [(number, cylinder) for number, cylinder in enumerate(found['cylinders']) if cylinder.radius > limit]
        print(f'{pathlib.Path(path).name}: {len(found["cylinders"])} cylinders, {len(big)} over {limit} mm', flush=True)
        for number, cylinder in big:
            ids = np.asarray(cylinder.faces, dtype=int)
            normals = mesh.face_normals[ids]
            mean = normals.mean(axis=0)
            mean /= np.linalg.norm(mean)
            spread = math.degrees(math.acos(min(1.0, float(np.min(normals @ mean)))))
            centre = mesh.triangles_center[ids].mean(axis=0)
            print(f'  #{number}: R {cylinder.radius:.6g}, axis {np.round(cylinder.axis, 6).tolist()}, '
                  f'point {np.round(cylinder.point, 4).tolist()}, {len(ids)} triangles, normals within {spread:.4f} deg, '
                  f'centre {np.round(centre, 3).tolist()}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
