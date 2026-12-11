"""Smooth patches of leftover facets in a solid: which faces, their boundary loops, and the runs along each neighbour.

A candidate face is a planar face that is an STL triangle (3 edges) or a narrow strip (4 edges, long and thin).
Candidates sharing an edge are joined when their normals differ by less than THETA degrees; anything sharper is a
crease and stays a border.
"""
import math
from collections import defaultdict

import numpy as np

from .brep_index import surface_normal

THETA = 15.0            # degrees between facet normals still joined into one patch
STRIP_WIDTH = 0.6       # mm: a 4-edge planar face narrower than this ...
STRIP_ASPECT = 3.0      # ... and this many times longer than wide is a strip of a curved wall


SMALL_AREA = 1.0        # mm2: a planar face this small with few edges may be a piece of a curved surface
SMALL_EDGES = 16
SMALL_LONGEST = 3.0     # mm


SLIVER_MM = 0.004       # a planar face narrower than this (2 area / perimeter) is a sliver: it joins any patch it touches


def candidates(index):
    """0 = not a candidate, 3 = facet, 4 = strip, 5 = small flat face, 6 = sliver."""
    out = np.zeros(index.nf, int)
    for fi in range(index.nf):
        if index.kind[fi] != 'plane' or np.isnan(index.normal[fi, 0]):
            continue
        ne = len(index.face_edges[fi])
        longest = max(index.edge_length[e] for e in index.face_edges[fi])
        perimeter = sum(index.edge_length[e] for e in index.face_edges[fi])
        if ne != 3 and perimeter > 0 and 2 * index.area[fi] / perimeter < SLIVER_MM:
            out[fi] = 6
        elif ne == 3:
            out[fi] = 3
        elif ne == 4 and longest > 0 and index.area[fi] / longest < STRIP_WIDTH \
                and longest > STRIP_ASPECT * index.area[fi] / longest:
            out[fi] = 4
        elif ne <= SMALL_EDGES and index.area[fi] <= SMALL_AREA and longest <= SMALL_LONGEST:
            out[fi] = 5
    return out


def group(index, cand, theta=THETA):
    parent = list(range(index.nf))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    cos_t = math.cos(math.radians(theta))
    for ei in range(index.ne):
        fs = index.edge_faces[ei]
        if len(fs) != 2:
            continue
        a, b = fs
        if not (cand[a] and cand[b]):
            continue
        if cand[a] == 6 or cand[b] == 6 or float(index.normal[a] @ index.normal[b]) > cos_t:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb
    groups = defaultdict(list)
    for fi in range(index.nf):
        if cand[fi]:
            groups[find(fi)].append(fi)
    return sorted(groups.values(), key=len, reverse=True)


class Region:
    def __init__(self, index, faces):
        self.index = index
        self.faces = sorted(faces)
        self.face_set = set(self.faces)
        edge_count = defaultdict(int)
        for fi in self.faces:
            for ei in index.face_edges[fi]:
                edge_count[ei] += 1
        self.edges = sorted(edge_count)
        self.boundary = [ei for ei in self.edges
                         if sum(1 for f in index.edge_faces[ei] if f in self.face_set) == 1]
        self.vertices = sorted({v for ei in self.edges for v in index.edge_ends[ei]})
        self.euler = len(self.vertices) - len(self.edges) + len(self.faces)
        self.loops, self.pinched = self._loops()

    def inner_face(self, ei):
        for f in self.index.edge_faces[ei]:
            if f in self.face_set:
                return f
        return None

    def outer_face(self, ei):
        for f in self.index.edge_faces[ei]:
            if f not in self.face_set:
                return f
        return None

    def _loops(self):
        """Boundary edges chained into closed loops. Returns (loops, pinched): each loop a list of (edge, start vertex,
        end vertex) in order; pinched is True when a boundary vertex has more than two boundary edges."""
        idx = self.index
        at = defaultdict(list)
        for ei in self.boundary:
            a, b = idx.edge_ends[ei]
            at[a].append(ei)
            at[b].append(ei)
        pinched = any(len(v) != 2 for v in at.values())
        unused = set(self.boundary)
        loops = []
        while unused:
            start = min(unused)
            unused.discard(start)
            a, b = idx.edge_ends[start]
            loop = [(start, a, b)]
            current = b
            while current != a:
                nxt = [e for e in at[current] if e in unused]
                if not nxt:
                    break
                e = nxt[0]
                unused.discard(e)
                p, q = idx.edge_ends[e]
                other = q if p == current else p
                loop.append((e, current, other))
                current = other
            loops.append(loop)
        return loops, pinched

    def runs(self, loop):
        """Consecutive boundary edges of a loop with the same outer face: list of (outer face, [(edge, v0, v1)])."""
        out = []
        for item in loop:
            nb = self.outer_face(item[0])
            if out and out[-1][0] == nb:
                out[-1][1].append(item)
            else:
                out.append((nb, [item]))
        if len(out) > 1 and out[0][0] == out[-1][0]:
            out[0] = (out[0][0], out[-1][1] + out[0][1])
            out.pop()
        return out

    def border_angle(self, ei):
        """Angle in degrees between the inner facet's normal and the outer face's normal at the edge's midpoint."""
        idx = self.index
        fi, nb = self.inner_face(ei), self.outer_face(ei)
        a, b = idx.edge_ends[ei]
        mid = (idx.point[a] + idx.point[b]) / 2
        if idx.kind[nb] == 'plane':
            n2 = idx.normal[nb]
        else:
            n2, _ = surface_normal(idx.face(nb), mid)
            if n2 is None:
                return float('nan')
        c = float(np.clip(idx.normal[fi] @ n2, -1, 1))
        return math.degrees(math.acos(c))
