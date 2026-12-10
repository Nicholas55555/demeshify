"""Which cylinder seeds claim given triangles in find_cylinders, and which cylinders the bent-tube rule releases.

    python -I trace_claims.py ENGINE_ROOT FILE TRIANGLE [TRIANGLE ...]

Wraps rebuild_recognise.faces_on_cylinder to log every membership pass that takes one of the triangles, and
reports the cylinders find_cylinders returns.
"""
import sys

sys.path.insert(0, sys.argv[1])

import numpy as np  # noqa: E402

from flatface import rebuild_recognise as rr  # noqa: E402


def main():
    path = sys.argv[2]
    watched = {int(t) for t in sys.argv[3:]}
    mesh, _ = rr.load_mesh(path)
    if mesh.volume < 0:
        mesh.invert()
    original = rr.faces_on_cylinder
    calls = []

    def logged(mesh_, probe, cylinder, vertex_tol, max_deviation, free):
        members = original(mesh_, probe, cylinder, vertex_tol, max_deviation, free)
        hit = watched & {int(m) for m in members}
        calls.append((round(cylinder.radius, 5), [round(float(x), 4) for x in cylinder.axis], len(members), sorted(hit)))
        return members

    rr.faces_on_cylinder = logged
    diagonal = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
    vertex_tol = max(2e-4, 2e-6 * diagonal)
    regions, creases = rr.planar_regions(mesh)
    cylinders, owner = rr.find_cylinders(mesh, regions, creases, vertex_tol, 0.1)
    for radius, axis, count, hit in calls:
        if hit:
            print(f'membership pass R {radius} axis {axis}: {count} members, takes {hit}')
    print('cylinders kept that hold watched triangles:')
    for number, cylinder in enumerate(cylinders):
        held = watched & {int(f) for f in cylinder.faces}
        if held:
            print(f'  {number}: R {cylinder.radius:.5f} axis {np.round(cylinder.axis, 4).tolist()} holds {sorted(held)}')
    print('owner of watched:', {t: int(owner[t]) for t in sorted(watched)})
    return 0


if __name__ == '__main__':
    sys.exit(main())
