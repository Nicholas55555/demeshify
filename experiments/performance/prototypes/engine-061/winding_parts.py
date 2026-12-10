"""Which of winding_number's NumPy steps does a scalar recipe reproduce bit for bit? One step at a time.

usage: python -I -B winding_parts.py <engine> <stl>
"""
import math
import sys
from fractions import Fraction

import numpy as np


def fma(a, b, c):
    """a * b + c rounded once (what a fused multiply-add instruction gives)."""
    return float(Fraction(a) * Fraction(b) + Fraction(c))


def main():
    engine, stl = sys.argv[1:3]
    sys.path.insert(0, engine)
    from flatface.rebuild_recognise import load_mesh

    mesh, _ = load_mesh(stl, 1.0)
    triangles = mesh.vertices[mesh.faces]
    low, high = mesh.bounds
    point = low + np.random.default_rng(1).random(3) * (high - low)
    a, b, c = (triangles[:, k] - point for k in range(3))
    n = len(a)

    def report(name, numpy_values, scalar_values):
        same = int((np.asarray(scalar_values) == numpy_values).sum())
        print('%-48s %d/%d' % (name, same, n))

    # norms
    la = np.linalg.norm(a, axis=1)
    report('norm: (x*x + y*y) + z*z', la, [math.sqrt((x * x + y * y) + z * z) for x, y, z in a.tolist()])
    report('norm: x*x + (y*y + z*z)', la, [math.sqrt(x * x + (y * y + z * z)) for x, y, z in a.tolist()])
    # cross
    cr = np.cross(b, c)
    report('cross x: by*cz - bz*cy', cr[:, 0], [y1 * z2 - z1 * y2 for (x1, y1, z1), (x2, y2, z2) in zip(b.tolist(), c.tolist())])
    # einsum dot
    dot = np.einsum('ij,ij->i', a, cr)
    pairs = list(zip(a.tolist(), cr.tolist()))
    report('einsum: (a0b0 + a1b1) + a2b2', dot, [(p[0] * q[0] + p[1] * q[1]) + p[2] * q[2] for p, q in pairs])
    report('einsum: a0b0 + (a1b1 + a2b2)', dot, [p[0] * q[0] + (p[1] * q[1] + p[2] * q[2]) for p, q in pairs])
    report('einsum: fma(a2,b2, fma(a1,b1, a0b0))', dot, [fma(p[2], q[2], fma(p[1], q[1], p[0] * q[0])) for p, q in pairs])
    report('einsum: fma(a0,b0, fma(a1,b1, a2b2))', dot, [fma(p[0], q[0], fma(p[1], q[1], p[2] * q[2])) for p, q in pairs])
    report('einsum: fma(a2,b2, a0b0 + a1b1)', dot, [fma(p[2], q[2], p[0] * q[0] + p[1] * q[1]) for p, q in pairs])
    report('einsum: (a0b0 + a1b1) + a2b2 with 0 first', dot, [((0.0 + p[0] * q[0]) + p[1] * q[1]) + p[2] * q[2] for p, q in pairs])
    report('sum of products (a*b).sum(axis=1)', dot, (a * cr).sum(axis=1))
    # arctan2
    lb, lc = np.linalg.norm(b, axis=1), np.linalg.norm(c, axis=1)
    den = (la * lb * lc + np.einsum('ij,ij->i', a, b) * lc + np.einsum('ij,ij->i', b, c) * la
           + np.einsum('ij,ij->i', c, a) * lb)
    ang = np.arctan2(dot, den)
    report('arctan2: math.atan2', ang, [math.atan2(y, x) for y, x in zip(dot.tolist(), den.tolist())])
    # the final sum
    total = ang.sum()
    print('sum: numpy %r, math.fsum %r, python sum %r' % (total, math.fsum(ang.tolist()), sum(ang.tolist())))


if __name__ == '__main__':
    main()
