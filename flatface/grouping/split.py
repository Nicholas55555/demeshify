"""Split a patch that has holes (several boundary loops) into disc-shaped pieces.

A hole loop is cut to another loop twice, along shortest paths over the patch's interior edges, starting from two
points half way round the hole from each other. The two cuts separate the patch into pieces; pieces that still
have holes are cut again. Each piece then becomes its own face; the cuts become borders shared by two pieces.
"""
import heapq
from collections import defaultdict

from . import regions as R


def _graph(index, reg):
    boundary_v = set()
    for loop in reg.loops:
        for _, a, b in loop:
            boundary_v.add(a)
            boundary_v.add(b)
    interior_edges = [e for e in reg.edges if e not in set(reg.boundary)]
    adj = defaultdict(list)
    for e in interior_edges:
        a, b = index.edge_ends[e]
        adj[a].append((b, index.edge_length[e], e))
        adj[b].append((a, index.edge_length[e], e))
    return adj, boundary_v


def _shortest(adj, boundary_v, source, targets, avoid=frozenset()):
    """Shortest path over interior edges from source to any target; boundary vertices other than the source can
    only end a path. Returns (vertex path, edge path) or None."""
    dist = {source: 0.0}
    prev = {}
    heap = [(0.0, source)]
    while heap:
        d, v = heapq.heappop(heap)
        if d > dist.get(v, float('inf')):
            continue
        if v in targets and v != source:
            path_v, path_e = [v], []
            while v != source:
                u, e = prev[v]
                path_v.append(u)
                path_e.append(e)
                v = u
            return path_v[::-1], path_e[::-1]
        if v != source and v in boundary_v:
            continue
        for w, length, e in adj[v]:
            if w in avoid:
                continue
            nd = d + length
            if nd < dist.get(w, float('inf')):
                dist[w] = nd
                prev[w] = (v, e)
                heapq.heappush(heap, (nd, w))
    return None


def _components(index, faces, cut):
    face_set = set(faces)
    parent = {f: f for f in faces}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for f in faces:
        for e in index.face_edges[f]:
            if e in cut:
                continue
            o = index.other_face(e, f)
            if o is not None and o in face_set:
                ra, rb = find(f), find(o)
                if ra != rb:
                    parent[ra] = rb
    groups = defaultdict(list)
    for f in faces:
        groups[find(f)].append(f)
    return list(groups.values())


def split_to_discs(index, faces, depth=0, max_depth=8):
    """List of face lists, each with one boundary loop; None if the patch cannot be cut that way."""
    reg = R.Region(index, faces)
    if reg.pinched:
        return None
    if len(reg.loops) == 1:
        return [list(faces)]
    if depth >= max_depth:
        return None
    # the hole to cut: the shortest loop; the outer loop is the longest
    lengths = [sum(index.edge_length[e] for e, _, _ in loop) for loop in reg.loops]
    order = sorted(range(len(reg.loops)), key=lambda k: lengths[k])
    hole = reg.loops[order[0]]
    others = set()
    for k in order[1:]:
        for _, a, b in reg.loops[k]:
            others.add(a)
            others.add(b)
    adj, boundary_v = _graph(index, reg)
    hole_v = [a for _, a, _ in hole]
    # first cut: the shortest path from any hole vertex to another loop
    best = None
    for v in hole_v:
        r = _shortest(adj, boundary_v, v, others)
        if r is not None and (best is None or sum(index.edge_length[e] for e in r[1]) < best[0]):
            best = (sum(index.edge_length[e] for e in r[1]), v, r)
    if best is None:
        return None
    _, v1, (path1, cut1) = best
    # second cut: from the hole vertex half way round from v1, to the same loop the first cut reached
    k1 = hole_v.index(v1)
    seg = [index.edge_length[e] for e, _, _ in hole]
    half = sum(seg) / 2
    acc, k2 = 0.0, k1
    while acc < half:
        acc += seg[k2 % len(hole_v)]
        k2 += 1
    v2 = hole_v[k2 % len(hole_v)]
    end_loop = next(loop for loop in reg.loops if any(a == path1[-1] for _, a, _ in loop))
    targets = {a for _, a, _ in end_loop} - {path1[-1]}
    r2 = _shortest(adj, boundary_v, v2, targets, avoid=frozenset(path1[1:-1]))
    if r2 is None:
        # any other loop will do; if the two cuts do not separate the patch the attempt is dropped below
        r2 = _shortest(adj, boundary_v, v2, others - {path1[-1]}, avoid=frozenset(path1[1:-1]))
    if r2 is None:
        return None
    path2, cut2 = r2
    pieces = _components(index, faces, set(cut1) | set(cut2))
    if len(pieces) < 2:
        return None
    out = []
    for piece in pieces:
        sub = split_to_discs(index, piece, depth + 1, max_depth)
        # a piece that cannot be cut further stays as it is (refused later, its faces left as they were)
        out += sub if sub is not None else [list(piece)]
    return out
