"""A patch's points, normals and triangles, with every point tied to the STL's own vertex.

The STL is untrusted input: it is only read as numbers here (trimesh, no processing).
"""
import json
import os

import numpy as np
from scipy.spatial import cKDTree


def stl_path_for(step_path, reports_root):
    """The STL behind a v0.5.16 STEP: report.json of the run folder named like the STEP (NNN-part)."""
    name = os.path.splitext(os.path.basename(step_path))[0]
    with open(os.path.join(reports_root, name, 'report.json'), encoding='utf-8') as fh:
        return json.load(fh)['source']['path']


def load_stl_vertices(path):
    import trimesh
    mesh = trimesh.load(path, force='mesh', process=False)
    v = np.asarray(mesh.vertices, dtype=float)
    f = np.asarray(mesh.faces, dtype=np.int64)
    uniq, inverse = np.unique(np.round(v, 7), axis=0, return_inverse=True)
    return uniq, inverse.reshape(-1)[f]


class StlPoints:
    def __init__(self, path):
        self.points, self.triangles = load_stl_vertices(path)
        self.tree = cKDTree(self.points)
        tri = self.points[self.triangles]
        self.centroids = tri.mean(1)
        self.radius = np.linalg.norm(tri - self.centroids[:, None, :], axis=2).max(1)
        self.ctree = cKDTree(self.centroids)
        self.rmax = float(self.radius.max())

    def nearest(self, q):
        d, i = self.tree.query(q)
        return d, i

    def to_mesh(self, q):
        """Exact distance of each point to the STL's triangles (VTK static cell locator)."""
        import vtk
        if not hasattr(self, '_locator'):
            pts = vtk.vtkPoints()
            for p in self.points:
                pts.InsertNextPoint(float(p[0]), float(p[1]), float(p[2]))
            cells = vtk.vtkCellArray()
            for a, b, c in self.triangles:
                cells.InsertNextCell(3)
                cells.InsertCellPoint(int(a))
                cells.InsertCellPoint(int(b))
                cells.InsertCellPoint(int(c))
            poly = vtk.vtkPolyData()
            poly.SetPoints(pts)
            poly.SetPolys(cells)
            loc = vtk.vtkStaticCellLocator()
            loc.SetDataSet(poly)
            loc.BuildLocator()
            self._poly, self._locator = poly, loc
        import vtk as _v
        q = np.atleast_2d(np.asarray(q, float))
        out = np.empty(len(q))
        closest = [0.0, 0.0, 0.0]
        cell = _v.reference(0)
        sub = _v.reference(0)
        d2 = _v.reference(0.0)
        for n, p in enumerate(q):
            self._locator.FindClosestPoint([float(p[0]), float(p[1]), float(p[2])], closest, cell, sub, d2)
            out[n] = float(d2) ** 0.5
        return out


def point_triangle_distance(p, A, B, C):
    """Exact distance from one point to each of several triangles (Ericson's closest-point regions)."""
    ab, ac, ap = B - A, C - A, p - A
    d1, d2 = (ab * ap).sum(1), (ac * ap).sum(1)
    bp = p - B
    d3, d4 = (ab * bp).sum(1), (ac * bp).sum(1)
    cp = p - C
    d5, d6 = (ab * cp).sum(1), (ac * cp).sum(1)
    vc = d1 * d4 - d3 * d2
    vb = d5 * d2 - d1 * d6
    va = d3 * d6 - d5 * d4
    denom = va + vb + vc
    denom = np.where(np.abs(denom) < 1e-30, 1e-30, denom)
    v = vb / denom
    w = vc / denom
    closest = A + ab * v[:, None] + ac * w[:, None]
    # vertex and edge regions
    m = (d1 <= 0) & (d2 <= 0)
    closest[m] = A[m]
    m = (d3 >= 0) & (d4 <= d3)
    closest[m] = B[m]
    m = (d6 >= 0) & (d5 <= d6)
    closest[m] = C[m]
    m = (vc <= 0) & (d1 >= 0) & (d3 <= 0)
    t = np.where(m, d1 / np.where(d1 - d3 == 0, 1e-30, d1 - d3), 0)
    closest[m] = (A + ab * t[:, None])[m]
    m = (vb <= 0) & (d2 >= 0) & (d6 <= 0)
    t = np.where(m, d2 / np.where(d2 - d6 == 0, 1e-30, d2 - d6), 0)
    closest[m] = (A + ac * t[:, None])[m]
    m = (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0)
    t = np.where(m, (d4 - d3) / np.where((d4 - d3) + (d5 - d6) == 0, 1e-30, (d4 - d3) + (d5 - d6)), 0)
    closest[m] = (B + (C - B) * t[:, None])[m]
    return np.linalg.norm(closest - p, axis=1)


def polygon_triangles(index, fi):
    """Triangles of a planar face as vertex-index triples: its outer wire's vertices fanned."""
    wires = index.ordered_wires(fi)
    loop = []
    for ei, ori in wires[0]:
        a, b = index.edge_ends[ei]
        # orientation 0 = FORWARD in OCP's TopAbs enum
        first = a if int(ori) == 0 else b
        loop.append(first)
    if len(loop) < 3:
        return []
    return [(loop[0], loop[k], loop[k + 1]) for k in range(1, len(loop) - 1)]


class PatchData:
    """Points of a region: `vid` the region's vertex indices in the solid's index, `pts` their STL coordinates
    (or the STEP's where no STL vertex is within `snap`), `normals` area-weighted outward normals, `tris` local
    triangles (indices into vid)."""

    def __init__(self, index, region, stl=None, snap=0.01, extra_tol=0.002):
        self.vid = np.array(region.vertices)
        local = {v: k for k, v in enumerate(self.vid)}
        step_pts = index.point[self.vid]
        if stl is not None:
            d, i = stl.nearest(step_pts)
            self.stl_move = d
            self.pts = np.where((d < snap)[:, None], stl.points[i], step_pts)
        else:
            self.stl_move = np.zeros(len(step_pts))
            self.pts = step_pts.copy()
        self.normals = np.zeros_like(self.pts)
        tris = []
        for fi in region.faces:
            for t in polygon_triangles(index, fi):
                tt = tuple(local[v] for v in t)
                tris.append(tt)
                a, b, c = (self.pts[x] for x in tt)
                n = np.cross(b - a, c - a)
                # orient like the face's outward normal
                if n @ index.normal[fi] < 0:
                    n = -n
                    tris[-1] = (tt[0], tt[2], tt[1])
                for x in tt:
                    self.normals[x] += n
        self.tris = np.array(tris, dtype=int)
        nn = np.linalg.norm(self.normals, axis=1)
        self.normals /= np.where(nn > 0, nn, 1)[:, None]
        self.local = local
        # STL vertices lying on the patch's faces that are not vertices of them (inside merged flat faces)
        self.extra = np.zeros((0, 3))
        self.extra_tri = np.zeros(0, int)
        self.extra_bary = np.zeros((0, 3))
        if stl is not None and len(self.tris):
            lo, hi = self.pts.min(0) - 0.01, self.pts.max(0) + 0.01
            near = np.flatnonzero(np.all((stl.points >= lo) & (stl.points <= hi), axis=1))
            if len(near):
                q = stl.points[near]
                d0, _ = cKDTree(self.pts).query(q)
                q = q[d0 > 1e-6]
                if len(q):
                    dist, tri, bary = closest_on_triangles(q, self.pts, self.tris)
                    keep = dist < extra_tol
                    self.extra = q[keep]
                    self.extra_tri = tri[keep]
                    self.extra_bary = bary[keep]


def closest_on_triangles(q, pts, tris):
    """For each point: distance to the nearest triangle, its index and the barycentric coordinates of the nearest
    point on it."""
    A, Bv, C = pts[tris[:, 0]], pts[tris[:, 1]], pts[tris[:, 2]]
    best_d = np.full(len(q), np.inf)
    best_t = np.zeros(len(q), int)
    best_b = np.zeros((len(q), 3))
    for k in range(len(tris)):
        a, b, c = A[k], Bv[k], C[k]
        ab, ac = b - a, c - a
        n = np.cross(ab, ac)
        nn = n @ n
        if nn < 1e-24:
            continue
        ap = q - a
        # projection onto the plane, barycentric coordinates
        d = ap @ n / nn
        proj = q - np.outer(d, n)
        v0, v1, v2 = ab, ac, proj - a
        d00, d01, d11 = v0 @ v0, v0 @ v1, v1 @ v1
        d20, d21 = v2 @ v0, v2 @ v1
        den = d00 * d11 - d01 * d01
        w1 = (d11 * d20 - d01 * d21) / den
        w2 = (d00 * d21 - d01 * d20) / den
        w0 = 1 - w1 - w2
        inside = (w0 >= -1e-9) & (w1 >= -1e-9) & (w2 >= -1e-9)
        dist = np.where(inside, np.abs(d) * np.sqrt(nn), np.inf)
        better = dist < best_d
        best_d[better] = dist[better]
        best_t[better] = k
        best_b[better] = np.c_[w0, w1, w2][better]
    return best_d, best_t, best_b
