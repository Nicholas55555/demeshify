"""Facet regions of a finished 0.6.1 solid, their borders, and the STL triangles under them.

A facet is a planar face with 3 edges or under FACET_MM2 (the census rule of experiments/approaches). Facets joined
across shared edges make a region. A region's border is one or more closed loops of edges, each edge between one of
the region's facets and an outside face (a design face: every outside face is a non-facet, since regions are
maximal). A run is a stretch of a loop against one outside face.

Reads only; nothing here changes a shape.
"""
from __future__ import annotations

import math
import os
import sys
from collections import defaultdict

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, 'vendor'))

from brep_index import BrepIndex, only_solid, read_step, surface_normal  # noqa: E402

FACET_MM2 = 4.0
MATCH_MM = 0.003          # a facet vertex this close to an STL vertex is that vertex (0.6.1's weld moves up to 2 um)
CENTROID_MM = 0.005       # an STL triangle's centroid this close to a merged facet's plane, inside it, is under it


def read_stl(path):
    """(vertices (n,3) float64 from the file's float32 numbers, triangles (m,3) int), shared vertices merged exactly
    (frlib.read_stl)."""
    import frlib
    return frlib.read_stl(path)


def facet_mask(ix):
    return np.array([ix.kind[f] == 'plane' and (len(ix.face_edges[f]) == 3 or ix.area[f] < FACET_MM2)
                     for f in range(ix.nf)], bool)


def facet_regions(ix, facet=None):
    """Lists of face indices, largest first (ties by smallest face index)."""
    if facet is None:
        facet = facet_mask(ix)
    seen = np.zeros(ix.nf, bool)
    regions = []
    for f in range(ix.nf):
        if not facet[f] or seen[f]:
            continue
        stack, mem = [f], []
        seen[f] = True
        while stack:
            a = stack.pop()
            mem.append(a)
            for b in ix.face_neighbours(a):
                if facet[b] and not seen[b]:
                    seen[b] = True
                    stack.append(b)
        regions.append(sorted(mem))
    regions.sort(key=lambda r: (-len(r), r[0]))
    return regions


class Loop:
    """One closed border loop: edges in order, each walked from vertex vs[k] to vs[k+1] (vs[-1] == vs[0]), with the
    region's facet and the outside face along it, and whether the facet uses the edge in the walking direction."""

    def __init__(self, edges, vs, inner, outer):
        self.edges, self.vs, self.inner, self.outer = edges, vs, inner, outer

    def __len__(self):
        return len(self.edges)


def border_loops(ix, region):
    """The region's border as closed loops, each walked so that the region lies on the left seen from outside (the
    direction its facets, as they sit in the shell, use their border edges). Returns (loops, pinched)."""
    from OCP.TopAbs import TopAbs_FORWARD
    rs = set(region)
    border = {}
    for f in region:
        for e in ix.face_edges[f]:
            inside = [g for g in ix.edge_faces[e] if g in rs]
            outside = [g for g in ix.edge_faces[e] if g not in rs]
            if len(inside) == 1 and len(outside) == 1:
                border[e] = (inside[0], outside[0])
    # the direction each facet walks its border edges in the shell (exploring the face as it sits there composes its
    # orientation into the wires' and edges')
    walk = {}
    for f in region:
        for wire in ix.ordered_wires(f, forward=False):
            for e, ori in wire:
                if e in border:
                    a, b = ix.edge_ends[e]
                    walk[e] = (a, b) if int(ori) == int(TopAbs_FORWARD) else (b, a)
    out_of = defaultdict(list)
    for e, (s, t) in walk.items():
        out_of[s].append(e)
    pinched = any(len(v) != 1 for v in out_of.values())

    def next_edge(e_in, cur, cands):
        """At a vertex the border passes more than once (the region touches itself there): the outgoing edge first
        met turning clockwise (seen from outside) from the incoming edge's way back, so the region stays on the left
        and each loop stays simple."""
        if len(cands) == 1:
            return cands[0]
        n = ix.normal[border[e_in][0]]
        back = ix.point[walk[e_in][0]] - ix.point[cur]
        best = None
        for e in cands:
            d = ix.point[walk[e][1]] - ix.point[cur]
            ccw = math.atan2(float(np.cross(back, d) @ n), float(back @ d)) % (2 * math.pi)
            cw = (2 * math.pi - ccw) % (2 * math.pi)
            if best is None or cw < best[0]:
                best = (cw, e)
        return best[1]
    unused = set(walk)
    loops = []
    while unused:
        e0 = min(unused)
        unused.discard(e0)
        s0, cur = walk[e0]
        edges, vs = [e0], [s0, cur]
        while cur != s0:
            nxt = [e for e in out_of[cur] if e in unused]
            if not nxt:
                break
            e = next_edge(edges[-1], cur, nxt)
            unused.discard(e)
            edges.append(e)
            cur = walk[e][1]
            vs.append(cur)
        loops.append(Loop(edges, vs, [border[e][0] for e in edges], [border[e][1] for e in edges]))
    # a closed walk passing one vertex twice (the region touches itself there) is two simple loops sharing it
    out = []
    todo = list(loops)
    while todo:
        lp = todo.pop()
        seen = {}
        cut = None
        for k, v in enumerate(lp.vs[:-1]):
            if v in seen:
                cut = (seen[v], k)
                break
            seen[v] = k
        if cut is None or lp.vs[-1] != lp.vs[0]:
            out.append(lp)
            continue
        i, j = cut
        a = Loop(lp.edges[i:j], lp.vs[i:j + 1], lp.inner[i:j], lp.outer[i:j])
        rest = list(range(j, len(lp.edges))) + list(range(0, i))
        b = Loop([lp.edges[k] for k in rest], [lp.vs[k] for k in rest] + [lp.vs[i]], [lp.inner[k] for k in rest],
                 [lp.outer[k] for k in rest])
        todo += [a, b]
    loops = out
    simple = all(len(set(lp.vs[:-1])) == len(lp.vs) - 1 and lp.vs[-1] == lp.vs[0] for lp in loops)
    return loops, pinched and not simple


def loop_runs(loop):
    """Stretches of a loop against one outside face: [(outside face, [positions in the loop])], the first run starting
    where the outside face changes (one run, starting at position 0, if the whole loop is against one face)."""
    n = len(loop)
    outer = loop.outer
    starts = [k for k in range(n) if outer[k] != outer[k - 1]]
    if not starts:
        return [(outer[0], list(range(n)))]
    runs = []
    for i, s in enumerate(starts):
        e = starts[(i + 1) % len(starts)]
        pos = []
        k = s
        while True:
            pos.append(k)
            k = (k + 1) % n
            if k == e:
                break
        runs.append((outer[s], pos))
    return runs


def turn_angles(points):
    """Turning angle (deg) at each inner point of a polyline."""
    d = np.diff(points, axis=0)
    d /= np.maximum(np.linalg.norm(d, axis=1, keepdims=True), 1e-15)
    c = np.clip((d[1:] * d[:-1]).sum(axis=1), -1.0, 1.0)
    return np.degrees(np.arccos(c))


class StlData:
    """The STL with a KD-tree on its vertices and per-triangle facts."""

    def __init__(self, path):
        from scipy.spatial import cKDTree
        self.path = path
        self.vertices, self.triangles = read_stl(path)
        self.tree = cKDTree(self.vertices)
        p = self.vertices[self.triangles]
        self.centroids = p.mean(axis=1)
        cr = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
        self.area2 = np.linalg.norm(cr, axis=1)
        self.normals = cr / np.maximum(self.area2[:, None], 1e-300)
        self.ctree = cKDTree(self.centroids)
        self.by_set = {}
        for t, (a, b, c) in enumerate(self.triangles.tolist()):
            self.by_set.setdefault(frozenset((a, b, c)), []).append(t)
        self._mesh = None

    def nearest_vertex(self, pts):
        d, i = self.tree.query(np.atleast_2d(pts))
        return d, i

    def to_mesh(self, pts):
        """Unsigned distance of points to the STL's triangles (VTK static cell locator)."""
        import frlib
        if self._mesh is None:
            self._mesh = frlib.MeshLocator(self.vertices, self.triangles)
        d, _, _ = self._mesh.query(np.asarray(pts, float))
        return d


def region_triangles(ix, stl, region):
    """STL triangles under the region's facets: (triangle ids, facet of each, report). A 3-edge facet is the STL
    triangle with the same three vertices; any other facet takes the STL triangles whose centroids lie on it."""
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRep import BRep_Tool
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON
    from OCP.gp import gp_Pnt
    tris, owner = [], []
    unmatched_vertices = 0
    other_facets = 0
    for f in region:
        vs = ix.face_vertices[f]
        d, sid = stl.nearest_vertex(ix.point[vs])
        if len(ix.face_edges[f]) == 3 and len(vs) == 3 and d.max() <= MATCH_MM:
            hit = stl.by_set.get(frozenset(sid.tolist()))
            if hit:
                tris.append(hit[0])
                owner.append(f)
                continue
        if d.max() > MATCH_MM:
            unmatched_vertices += int((d > MATCH_MM).sum())
        other_facets += 1
        # centroids on the facet
        face = ix.face(f)
        centre = ix.centre[f]
        radius = float(np.linalg.norm(ix.point[vs] - centre, axis=1).max()) + 1e-6
        cand = stl.ctree.query_ball_point(centre, radius)
        s = BRep_Tool.Surface_s(face)
        for t in cand:
            c = stl.centroids[t]
            if abs(float((c - centre) @ ix.normal[f])) > CENTROID_MM:
                continue
            pr = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, c)), s)
            if pr.NbPoints() == 0:
                continue
            u, v = pr.LowerDistanceParameters()
            from OCP.gp import gp_Pnt2d
            st = BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-7).State()
            if st in (TopAbs_IN, TopAbs_ON):
                tris.append(int(t))
                owner.append(f)
    tris = np.array(tris, int)
    owner = np.array(owner, int)
    uniq, first = np.unique(tris, return_index=True)
    return uniq, owner[first], {'facets': len(region), 'triangles': int(len(uniq)),
                                'unmatched_vertices': unmatched_vertices, 'other_facets': other_facets}


def surface_of(ix, f):
    """A Surf (vendor/curves) for face f with the face's orientation."""
    from curves import Surf
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_REVERSED
    face = ix.face(f)
    return Surf(BRep_Tool.Surface_s(face), face.Orientation() == TopAbs_REVERSED)


def border_angle(ix, inner, outer, a, b):
    """Angle (deg) between the facet's normal and the outside face's normal at the edge's midpoint."""
    mid = (ix.point[a] + ix.point[b]) / 2
    if ix.kind[outer] == 'plane':
        n2 = ix.normal[outer]
    else:
        n2, _ = surface_normal(ix.face(outer), mid)
        if n2 is None:
            return float('nan')
    return math.degrees(math.acos(float(np.clip(ix.normal[inner] @ n2, -1, 1))))
