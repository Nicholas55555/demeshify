"""How far each B-spline face of a result strays from the STL's triangles (the other direction of the vertex check).

usage: python -I face_vs_mesh.py <stl> <step> [n per side]

Samples every B-spline face on an n x n grid of its parameter domain (inside the face) and reports, per face, the
largest and median distance of those samples to the STL triangles. A smooth surface lies within the STL's chord
error of its triangles; a bulge between vertices shows here and not in the vertex distances.
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from patchdata import load_stl_vertices, closest_on_triangles  # noqa: E402
from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.BRepTools import BRepTools  # noqa: E402
from OCP.BRepClass import BRepClass_FaceClassifier  # noqa: E402
from OCP.TopAbs import TopAbs_IN  # noqa: E402
from OCP.gp import gp_Pnt2d  # noqa: E402


def main():
    stl, step = sys.argv[1], sys.argv[2]
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 12
    pts, tris = load_stl_vertices(stl)
    idx = BrepIndex(only_solid(read_step(step)))
    rows = []
    for fi in range(idx.nf):
        if idx.kind[fi] != 'bspline':
            continue
        face = idx.face(fi)
        s = BRep_Tool.Surface_s(face)
        u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
        samples = []
        for a in np.linspace(0.02, 0.98, n):
            for b in np.linspace(0.02, 0.98, n):
                u, v = u0 + a * (u1 - u0), v0 + b * (v1 - v0)
                if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9).State() != TopAbs_IN:
                    continue
                p = s.Value(u, v)
                samples.append((p.X(), p.Y(), p.Z()))
        if not samples:
            continue
        q = np.array(samples)
        lo, hi = q.min(0) - 0.5, q.max(0) + 0.5
        keep = np.all((pts[tris[:, 0]] >= lo) & (pts[tris[:, 0]] <= hi), axis=1)
        d, _, _ = closest_on_triangles_all(q, pts, tris[keep])
        rows.append((fi, idx.area[fi], float(d.max()), float(np.median(d))))
        k = int(np.argmax(d))
        print('face %5d area %8.3f mm2: to STL triangles max %.4f median %.5f mm' % rows[-1],
              'worst at uv-grid sample', k, 'xyz', np.round(q[k], 4), 'n>5um', int((d > 0.005).sum()), 'of', len(d))


def closest_on_triangles_all(q, pts, tris):
    """Distance to the nearest triangle, counting the triangle's edges and corners too."""
    d, t, b = closest_on_triangles(q, pts, tris)
    # points whose foot point falls outside every triangle: distance to edges
    out = ~np.isfinite(d)
    if out.any():
        A, B, C = pts[tris[:, 0]], pts[tris[:, 1]], pts[tris[:, 2]]
        best = np.full(out.sum(), np.inf)
        qq = q[out]
        for P0, P1 in ((A, B), (B, C), (C, A)):
            for k in range(len(tris)):
                a, e = P0[k], P1[k] - P0[k]
                ee = e @ e
                if ee <= 0:
                    continue
                s = np.clip((qq - a) @ e / ee, 0, 1)
                dist = np.linalg.norm(qq - (a + np.outer(s, e)), axis=1)
                best = np.minimum(best, dist)
        d[out] = best
    return d, t, b


if __name__ == '__main__':
    main()
