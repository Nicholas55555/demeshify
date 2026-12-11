"""Weld STL vertices that lie a few micrometres apart: collapse every edge shorter than `eps` (an experiment).

CAD exports leave pairs of vertices 0.07-2 um apart (two patches' discretisations of one curve meeting). The edge
between them is far shorter than the gaps the STL-surface route states at its vertices, and the kernel calls such an
edge too short: the census's crowded vertices (161 of 164 rejected assemblies on 0.6.0) sit at them.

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


def collapse_slivers(mesh, eps=0.002, passes=4, end_share=0.05):
    """Remove sliver triangles whose apex lies within eps (mm) of its opposite edge, away from that edge's ends.

    The apex moves onto the opposite edge (at the foot of its height), the sliver goes, and the triangle across that
    edge splits in two at the apex: the triangle count stays the same. Skipped when the foot lies within `end_share` of
    the edge's length from an end (the weld's case), the edge has no triangle across it, the apex is already joined
    to that triangle's third corner, or any triangle at the apex, or either half, would turn over or vanish.
    Returns (new mesh, report)."""
    import trimesh

    vertices = np.array(mesh.vertices, dtype=float)
    faces = [list(map(int, f)) for f in np.asarray(mesh.faces)]
    alive = [True] * len(faces)
    report = {'collapsed': 0, 'skipped': 0, 'largest_move_mm': 0.0}

    def normal(tri):
        p = vertices[tri]
        return np.cross(p[1] - p[0], p[2] - p[0])

    for _ in range(passes):
        incident = defaultdict(set)
        edge_tris = defaultdict(list)
        for t, f in enumerate(faces):
            if not alive[t]:
                continue
            for v in f:
                incident[v].add(t)
            for k in range(3):
                u, v = f[k], f[(k + 1) % 3]
                edge_tris[(min(u, v), max(u, v))].append(t)
        thin = []
        for t, f in enumerate(faces):
            if not alive[t]:
                continue
            for k in range(3):
                a, b, c = f[k], f[(k + 1) % 3], f[(k + 2) % 3]
                base = vertices[c] - vertices[b]
                length = float(np.linalg.norm(base))
                if length < 1e-15:
                    continue
                share = float((vertices[a] - vertices[b]) @ base) / (length * length)
                if not end_share < share < 1 - end_share:
                    continue
                foot = vertices[b] + share * base
                height = float(np.linalg.norm(vertices[a] - foot))
                if height < eps:
                    thin.append((height, t, a, b, c, foot))
        thin.sort(key=lambda item: item[0])
        touched, done = set(), 0
        for height, t, a, b, c, foot in thin:
            if not alive[t] or touched & {a, b, c}:
                continue
            across = [s for s in edge_tris[(min(b, c), max(b, c))] if s != t and alive[s]]
            if len(across) != 1:
                report['skipped'] += 1
                continue
            s = across[0]
            d = next(v for v in faces[s] if v not in (b, c))
            if d in {v for tri in incident[a] for v in faces[tri]} or d in touched:
                report['skipped'] += 1
                continue
            # the triangle across, (b, c, d) in its own order, splits at the apex into (b, a, d) and (a, c, d)
            f = faces[s]
            k = f.index(b)
            if f[(k + 1) % 3] == c:          # order b, c, d
                halves = [[b, a, d], [a, c, d]]
            else:                            # order c, b, d (the triangle runs the edge the other way)
                halves = [[c, a, d], [a, b, d]]
                halves = [[halves[0][0], halves[0][1], halves[0][2]], [halves[1][0], halves[1][1], halves[1][2]]]
            old_position = vertices[a].copy()
            before = {tri: normal(faces[tri]) for tri in incident[a] if tri != t}
            whole = normal(f)
            vertices[a] = foot
            ok = all(float(before[tri] @ normal(faces[tri])) > 0 for tri in before) and \
                all(float(whole @ normal(h)) > 0 and float(np.linalg.norm(normal(h))) > 1e-18 for h in halves)
            if not ok:
                vertices[a] = old_position
                report['skipped'] += 1
                continue
            alive[t] = False
            faces[s] = halves[0]
            faces.append(halves[1])
            alive.append(True)
            touched.update({a, b, c, d})
            report['largest_move_mm'] = max(report['largest_move_mm'], height)
            done += 1
        report['collapsed'] += done
        if not done:
            break
    kept = np.array([f for f, live in zip(faces, alive) if live], dtype=np.int64)
    used = np.unique(kept)
    remap = np.full(len(vertices), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    return trimesh.Trimesh(vertices=vertices[used], faces=remap[kept], process=False), report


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
