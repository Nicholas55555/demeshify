"""Which order of operations reproduces rebuild_kernel.winding_number bit for bit, written out as scalar code?

The answer is the recipe a compiled kernel must follow. usage: python -I -B winding_order.py <engine> <stl> [points]
Prints, for each candidate order, on how many of the points it gives the same bits as the engine.
"""
import math
import sys

import numpy as np


def pairwise(values, start, n):
    """NumPy's pairwise sum of float64 (loops_utils.h.src: DOUBLE_pairwise_sum, PW_BLOCKSIZE 128)."""
    if n < 8:
        res = 0.0
        for i in range(n):
            res += values[start + i]
        return res
    if n <= 128:
        r = [values[start + j] for j in range(8)]
        i = 8
        while i < n - (n % 8):
            for j in range(8):
                r[j] += values[start + i + j]
            i += 8
        res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]))
        while i < n:
            res += values[start + i]
            i += 1
        return res
    n2 = n // 2
    n2 -= n2 % 8
    return pairwise(values, start, n2) + pairwise(values, start + n2, n - n2)


def angles(triangles, point, dot_order):
    out = []
    px, py, pz = point
    for t in triangles:
        ax, ay, az = t[0][0] - px, t[0][1] - py, t[0][2] - pz
        bx, by, bz = t[1][0] - px, t[1][1] - py, t[1][2] - pz
        cx, cy, cz = t[2][0] - px, t[2][1] - py, t[2][2] - pz
        la = math.sqrt((ax * ax + ay * ay) + az * az)
        lb = math.sqrt((bx * bx + by * by) + bz * bz)
        lc = math.sqrt((cx * cx + cy * cy) + cz * cz)
        x, y, z = by * cz - bz * cy, bz * cx - bx * cz, bx * cy - by * cx
        dot = dot_order
        numerator = dot(ax, ay, az, x, y, z)
        denominator = (((la * lb) * lc + dot(ax, ay, az, bx, by, bz) * lc) + dot(bx, by, bz, cx, cy, cz) * la
                       + dot(cx, cy, cz, ax, ay, az) * lb)
        out.append(math.atan2(numerator, denominator))
    return out


ORDERS = {
    'dot as einsum: (p0+p2)+p1': lambda a0, a1, a2, b0, b1, b2: (a0 * b0 + a2 * b2) + a1 * b1,
    'dot left to right': lambda a0, a1, a2, b0, b1, b2: (a0 * b0 + a1 * b1) + a2 * b2,
    'dot first then pair': lambda a0, a1, a2, b0, b1, b2: a0 * b0 + (a1 * b1 + a2 * b2),
}
SUMS = {
    'sum: first + pairwise(rest)': lambda v: v[0] + pairwise(v, 1, len(v) - 1),
    'sum: pairwise(all)': lambda v: pairwise(v, 0, len(v)),
}


def main():
    engine, stl = sys.argv[1:3]
    count = int(sys.argv[3]) if len(sys.argv) > 3 else 20
    sys.path.insert(0, engine)
    from flatface.rebuild_kernel import winding_number
    from flatface.rebuild_recognise import load_mesh

    mesh, _ = load_mesh(stl, 1.0)
    triangles = mesh.vertices[mesh.faces]
    low, high = mesh.bounds
    points = low + np.random.default_rng(1).random((count, 3)) * (high - low)
    expected = winding_number(triangles, points)
    rows = triangles.tolist()
    for order_name, order in ORDERS.items():
        per_point = [angles(rows, p.tolist(), order) for p in points]
        # are the angles themselves the engine's? compare with NumPy's arctan2 array for the first point
        a, b, c = (triangles[:, k] - points[0] for k in range(3))
        la, lb, lc = (np.linalg.norm(v, axis=1) for v in (a, b, c))
        numpy_angles = np.arctan2(np.einsum('ij,ij->i', a, np.cross(b, c)),
                                  la * lb * lc + np.einsum('ij,ij->i', a, b) * lc
                                  + np.einsum('ij,ij->i', b, c) * la + np.einsum('ij,ij->i', c, a) * lb)
        same_angles = int((np.asarray(per_point[0]) == numpy_angles).sum())
        for sum_name, total in SUMS.items():
            got = np.asarray([total(v) / (2 * math.pi) for v in per_point])
            print('%-22s %-28s angles same %d/%d (point 0); numbers same %d/%d' % (
                order_name, sum_name, same_angles, len(numpy_angles), int((got == expected).sum()), count))


if __name__ == '__main__':
    main()
