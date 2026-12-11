"""Where does a free-form face fold? Plan one patch, then map its parameter square: the face's normal against the
normal of the nearest STL triangle, and the area element |Su x Sv|.

usage: python -I fold_map.py <step> <reports root> <patch id> [grid n]
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import grouping_pass as GP  # noqa: E402
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from curves import Surf  # noqa: E402
from patchdata import StlPoints, stl_path_for  # noqa: E402


def main():
    step, reports, pid = sys.argv[1], sys.argv[2], int(sys.argv[3])
    n = int(sys.argv[4]) if len(sys.argv) > 4 else 60
    idx = BrepIndex(only_solid(read_step(step)))
    stl = StlPoints(stl_path_for(step, reports))
    GP.AREA_SHARE = 10.0
    GP.FIT_TOL = 1.0
    pp = GP.PartPass(idx, stl, only={pid}, log=lambda *a: None)
    pp.mesh_tol = 1.0
    pp.run()
    p = pp.active[pid]
    S = Surf(p.surf.geom())
    tri_n = np.cross(stl.points[stl.triangles[:, 1]] - stl.points[stl.triangles[:, 0]],
                     stl.points[stl.triangles[:, 2]] - stl.points[stl.triangles[:, 0]])
    tri_n /= np.linalg.norm(tri_n, axis=1)[:, None] + 1e-30
    stl.to_mesh(np.zeros((1, 3)))          # builds the locator
    import vtk
    us = (np.arange(n) + 0.5) / n
    dot = np.zeros((n, n))
    jac = np.zeros((n, n))
    for a, u in enumerate(us):
        for b, v in enumerate(us):
            x, su, sv = S.d1(u, v)
            nn = np.cross(su, sv)
            jac[a, b] = np.linalg.norm(nn)
            closest = [0.0, 0.0, 0.0]
            cell, sub, d2 = vtk.reference(0), vtk.reference(0), vtk.reference(0.0)
            stl._locator.FindClosestPoint([float(x[0]), float(x[1]), float(x[2])], closest, cell, sub, d2)
            dot[a, b] = (nn / (jac[a, b] + 1e-30)) @ tri_n[int(cell)]
    # the STL's triangles are wound outward in this export if most dots are positive; report both signs
    sign = 1.0 if np.median(dot) > 0 else -1.0
    bad = (sign * dot) < 0
    print('patch %d: grid %d, normal against the nearest STL triangle: %.1f%% disagree; |Su x Sv| min %.3g max %.3g'
          % (pid, n, 100 * bad.mean(), jac.min(), jac.max()))
    print('corners at uv (0,0) (1,0) (1,1) (0,1) = loop positions %s' % p.corners)
    rows = []
    for a in range(0, n, max(1, n // 30)):
        rows.append(''.join('#' if bad[a, b] else ('.' if jac[a, b] > 0.02 * jac.max() else ':')
                            for b in range(0, n, max(1, n // 60))))
    print('u down, v across; # = normal flipped, : = area element under 2 % of the largest')
    print('\n'.join(rows))


if __name__ == '__main__':
    main()
