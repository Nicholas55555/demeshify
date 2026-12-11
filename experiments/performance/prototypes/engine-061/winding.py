"""The generalised winding number with its points on threads: each point's number is worked out exactly as
rebuild_kernel.winding_number works it out (the same NumPy calls in the same order), so the bits are the same. NumPy
lets go of the interpreter lock inside its array loops, so the points' work runs side by side."""
import math
from concurrent.futures import ThreadPoolExecutor

import numpy as np

_POOL = {}


def _pool(threads):
    pool = _POOL.get(threads)
    if pool is None:
        pool = _POOL[threads] = ThreadPoolExecutor(max_workers=threads, thread_name_prefix='winding')
    return pool


def _one(triangles, point):
    a, b, c = (triangles[:, k] - point for k in range(3))
    la, lb, lc = (np.linalg.norm(v, axis=1) for v in (a, b, c))
    numerator = np.einsum('ij,ij->i', a, np.cross(b, c))
    denominator = (la * lb * lc + np.einsum('ij,ij->i', a, b) * lc
                   + np.einsum('ij,ij->i', b, c) * la + np.einsum('ij,ij->i', c, a) * lb)
    return np.arctan2(numerator, denominator).sum() / (2 * math.pi)


def winding_number_threaded(triangles, points, threads=None):
    """As rebuild_kernel.winding_number, with up to `threads` points at a time (default: OpenCascade's thread pool
    size, which the run's thread setting sets)."""
    points = np.asarray(points)
    out = np.empty(len(points))
    if threads is None:
        from OCP.OSD import OSD_ThreadPool
        threads = OSD_ThreadPool.DefaultPool_s().NbThreads()
    threads = max(1, min(int(threads), len(points)))
    if threads == 1:
        for index, point in enumerate(points):
            out[index] = _one(triangles, point)
        return out
    for index, value in enumerate(_pool(threads).map(lambda point: _one(triangles, point), points)):
        out[index] = value
    return out
