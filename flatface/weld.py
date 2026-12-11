"""Weld STL vertices that lie micrometres apart: collapse every edge shorter than `eps` mm.

CAD exports leave pairs of vertices 0.07-2 um apart, where two patches' discretisations of one curve meet. The edge
between them is far shorter than the gaps the STL-surface route states at its vertices, and the kernel calls such an
edge too short when the tolerances of its two ends cover it. rebuild_recognise.load_mesh welds them (WELD_MM) before
anything else sees the mesh.

    welded, report = weld_micro_edges(mesh, eps=0.002)

Collapses each edge shorter than eps (mm), shortest first. With keep=True (default) the vertex used by more
triangles stays exactly where it is and the other joins it, so a vertex on a recognised surface is not moved off it;
with keep=False both meet at their midpoint. A collapse is made when:
- the link condition holds (the vertices both ends share are exactly the edge's own triangles' third corners), so the
  mesh stays manifold;
- no other triangle at either end turns over or collapses (its normal keeps its sense, its area stays above zero).
The triangles holding the edge go. Returns a new trimesh.Trimesh (process=False) and a report: collapsed, skipped with
reasons, the largest move (mm).
"""
from __future__ import annotations

from collections import defaultdict

import numpy as np


def weld_micro_edges(mesh, eps=0.002, passes=4, keep=True):
    import trimesh

    vertices = np.array(mesh.vertices, dtype=float)
    faces = np.array(mesh.faces, dtype=np.int64)
    alive = np.ones(len(faces), dtype=bool)
    report = {'collapsed': 0, 'skipped_link': 0, 'skipped_flip': 0, 'largest_move_mm': 0.0, 'shortest_mm': None}
    for _ in range(passes):
        incident = defaultdict(set)
        for t in np.flatnonzero(alive):
            for v in faces[t]:
                incident[int(v)].add(int(t))
        edges = {}
        for t in np.flatnonzero(alive):
            a, b, c = (int(x) for x in faces[t])
            for u, v in ((a, b), (b, c), (c, a)):
                key = (min(u, v), max(u, v))
                if key not in edges:
                    edges[key] = float(np.linalg.norm(vertices[u] - vertices[v]))
        short = sorted((length, key) for key, length in edges.items() if length < eps)
        if not short:
            break
        if report['shortest_mm'] is None:
            report['shortest_mm'] = short[0][0]
        touched, done = set(), 0
        for length, (u, v) in short:
            if u in touched or v in touched:
                continue
            own = incident[u] & incident[v]                       # the edge's own triangles
            third = {int(x) for t in own for x in faces[t]} - {u, v}

            def neighbours(w):
                return {int(x) for t in incident[w] for x in faces[t]} - {w}
            if (neighbours(u) & neighbours(v)) != third:
                report['skipped_link'] += 1
                continue
            if keep and len(incident[v]) > len(incident[u]):
                u, v = v, u                                   # u stays, v joins it
            middle = vertices[u].copy() if keep else (vertices[u] + vertices[v]) / 2
            ok = True
            for t in (incident[u] | incident[v]) - own:
                tri = vertices[faces[t]].copy()
                before = np.cross(tri[1] - tri[0], tri[2] - tri[0])
                tri[[k for k in range(3) if faces[t][k] in (u, v)]] = middle
                after = np.cross(tri[1] - tri[0], tri[2] - tri[0])
                if float(before @ after) <= 0.0 or float(np.linalg.norm(after)) < 1e-18:
                    ok = False
                    break
            if not ok:
                report['skipped_flip'] += 1
                continue
            move = max(float(np.linalg.norm(vertices[u] - middle)), float(np.linalg.norm(vertices[v] - middle)))
            report['largest_move_mm'] = max(report['largest_move_mm'], move)
            vertices[u] = middle
            for t in own:
                alive[t] = False
            for t in incident[v] - own:
                faces[t][faces[t] == v] = u
            incident[u] = (incident[u] | incident[v]) - own
            incident[v] = set()
            touched.update({u, v} | third)
            done += 1
        report['collapsed'] += done
        if not done:
            break
    kept = faces[alive]
    used = np.unique(kept)
    remap = np.full(len(vertices), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    welded = trimesh.Trimesh(vertices=vertices[used], faces=remap[kept], process=False)
    return welded, report
