"""c0_lines.py <step> [<step> ...]

For every B-spline face of each STEP: the interior knot lines where the surface is only C0 (multiplicity >= degree)
and the largest kink across them (angle between the normals on either side). Fusion's kernel splits a face along a
line where it is not G1, so the sum of (pieces - 1) over the faces predicts how many faces it adds on import.
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.GeomLProp import GeomLProp_SLProps  # noqa: E402

THRESHOLDS = (0.5, 1, 2, 3, 5, 8, 12, 20)


def knots(s, u):
    n = s.NbUKnots() if u else s.NbVKnots()
    get = (lambda i: (s.UKnot(i), s.UMultiplicity(i))) if u else (lambda i: (s.VKnot(i), s.VMultiplicity(i)))
    return [get(i) for i in range(1, n + 1)]


def normal(s, u, v):
    p = GeomLProp_SLProps(s, u, v, 1, 1e-9)
    if not p.IsNormalDefined():
        return None
    d = p.Normal()
    return np.array([d.X(), d.Y(), d.Z()])


def kink(s, along_u, k, other_range, eps=1e-6):
    worst = 0.0
    for t in other_range[0] + (other_range[1] - other_range[0]) * np.linspace(0.02, 0.98, 21):
        if along_u:
            a, b = normal(s, k - eps, t), normal(s, k + eps, t)
        else:
            a, b = normal(s, t, k - eps), normal(s, t, k + eps)
        if a is not None and b is not None:
            worst = max(worst, float(np.degrees(np.arccos(np.clip(a @ b, -1, 1)))))
    return worst


def main():
    for path in sys.argv[1:]:
        idx = BrepIndex(only_solid(read_step(path)))
        faces = pieces_extra = kinked_extra = 0
        detail = []
        by_t = {t: 0 for t in THRESHOLDS}
        for fi in range(idx.nf):
            if idx.kind[fi] != 'bspline':
                continue
            s = BRep_Tool.Surface_s(idx.face(fi))
            faces += 1
            du, dv = s.UDegree(), s.VDegree()
            u0, u1, v0, v1 = s.Bounds()
            cu = [k for k, m in knots(s, True)[1:-1] if m >= du]
            cv = [k for k, m in knots(s, False)[1:-1] if m >= dv]
            ku = [kink(s, True, k, (v0, v1)) for k in cu]
            kv = [kink(s, False, k, (u0, u1)) for k in cv]
            extra = (len(cu) + 1) * (len(cv) + 1) - 1
            real = (sum(a > 0.05 for a in ku) + 1) * (sum(a > 0.05 for a in kv) + 1) - 1
            pieces_extra += extra
            kinked_extra += real
            for t in THRESHOLDS:
                by_t[t] += (sum(a > t for a in ku) + 1) * (sum(a > t for a in kv) + 1) - 1
            if extra:
                detail.append((fi, du, dv, len(cu), len(cv), max(ku + kv), float(idx.area[fi])))
        print('%s: %d B-spline faces; C0 knot lines would add %d faces, kinked ones (> 0.05 deg) %d; by kink threshold %s' % (
            os.path.basename(path), faces, pieces_extra, kinked_extra, ' '.join('>%g:%d' % (t, by_t[t]) for t in THRESHOLDS)))
        for fi, du, dv, nu, nv, k, a in sorted(detail, key=lambda d: -d[5])[:4]:
            print('   face %d degree %dx%d, C0 lines %d x %d, worst kink %.2f deg, area %.2f mm2' % (fi, du, dv, nu, nv, k, a))


if __name__ == '__main__':
    main()
