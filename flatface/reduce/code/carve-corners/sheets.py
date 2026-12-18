"""A patch of STL triangles as one carving tool: a sheet of planar faces, its border snapped onto the walls.

For a round that no simple surface holds (Hebelhalter's patch 1), the carve cuts with the round's own triangles: its
cells then split exactly on the STL's surface there, and the votes decide them exactly.

    facet_sheet(vertices, triangles, patch, design, tol=0.005)
        -> {'shape': TopoDS_Shell, or a TopoDS_Compound of shells (one per connected piece of the patch),
            'triangles': the triangle ids used, 'skipped': ids of triangles too small to make a face,
            'snapped': border vertices moved by more than 1 nm, 'max_move': mm, 'free_edges': free edges left,
            'outline_edges': the patch's own outline edges, 'loosened': outline edges along a curved wall given
            twice their sagitta as tolerance, 'widest_chord_gap': mm, 'valid': bool} or None (no usable triangle)

- Faces share their vertices and edges, built once per mesh vertex and edge, so the shell needs no sewing. Its free
  edges are its outline; `free_edges` equals `outline_edges` for a sound sheet.
- Every vertex on the patch's outline that lies within `tol` of a design surface goes onto it. Where it lies within
  `tol` of two, it goes onto the line where they meet (corners.edge_foot); where more, onto the two nearest. A round
  meets its walls tangentially, and an unsnapped border leaves micron slivers along the walls' extensions.
- `design`: the route's design entries (with 'surface') or geom surface dicts.
"""
from __future__ import annotations

import os
import sys
from collections import defaultdict

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import corners  # noqa: E402

MIN_AREA = 1e-12              # mm2: a triangle smaller than this makes no face


def _surfaces(design):
    return [d['surface'] if 'surface' in d else d for d in design]


def _onto(surface, p, iterations=8):
    """p moved onto one surface along its gradient (a few Newton steps)."""
    q = np.asarray(p, float).copy()
    for _ in range(iterations):
        d = float(corners.natural_sd(surface, q)[0])
        if abs(d) < 1e-12:
            break
        q = q - d * corners.natural_gradient(surface, q)[0]
    return q


def snap_border(vertices, ids, surfaces, tol, on=None):
    """New positions for the vertices `ids` (outline vertices): onto the surface, or the line of two, within tol.
    With a dict `on`, also records per vertex the surface indices it now lies on."""
    moved = {}
    for v in ids:
        p = vertices[v]
        near = []
        for k, s in enumerate(surfaces):
            d = abs(float(corners.natural_sd(s, p)[0]))
            if d <= tol:
                near.append((d, k))
        if not near:
            continue
        near.sort()
        if len(near) >= 2:
            foot = corners._edge_foot([surfaces[near[0][1]], surfaces[near[1][1]]], p)
            if foot is not None and float(np.linalg.norm(foot - p)) <= 2 * tol:
                moved[v] = foot
                if on is not None:
                    on[v] = {near[0][1], near[1][1]}
                continue
        moved[v] = _onto(surfaces[near[0][1]], p)
        if on is not None:
            on[v] = {near[0][1]}
    return moved


def chord_gap(surface, a, b, samples=7):
    """How far the straight edge from a to b strays from a surface its two ends lie on, at most (its sagitta on a
    curved surface; zero for a plane)."""
    shares = np.linspace(0.0, 1.0, samples + 2)[1:-1]
    points = np.outer(1 - shares, a) + np.outer(shares, b)
    return float(np.abs(corners.natural_sd(surface, points)).max())


def facet_sheet(vertices, triangles, patch, design, tol=0.005):
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS_Compound, TopoDS_Shell, TopoDS_Vertex, TopoDS_Wire
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

    vertices = np.asarray(vertices, float)
    triangles = np.asarray(triangles, dtype=np.int64)
    patch = sorted(int(t) for t in patch)
    edge_count = defaultdict(int)
    for t in patch:
        a, b, c = (int(x) for x in triangles[t])
        for u, v in ((a, b), (b, c), (c, a)):
            edge_count[(min(u, v), max(u, v))] += 1
    outline = [e for e, n in edge_count.items() if n == 1]
    border = sorted({v for e in outline for v in e})
    surfaces = _surfaces(design)
    lies_on = {}
    moved = snap_border(vertices, border, surfaces, tol, on=lies_on)
    position = {v: moved.get(v, vertices[v]) for v in {int(x) for t in patch for x in triangles[t]}}
    shifts = [float(np.linalg.norm(moved[v] - vertices[v])) for v in moved]

    builder = BRep_Builder()
    made_vertices, made_edges = {}, {}

    def vertex(v):
        if v not in made_vertices:
            item = TopoDS_Vertex()
            builder.MakeVertex(item, gp_Pnt(*(float(x) for x in position[v])), 1e-7)
            made_vertices[v] = item
        return made_vertices[v]

    def edge(u, v):
        key = (min(u, v), max(u, v))
        if key not in made_edges:
            made = BRepBuilderAPI_MakeEdge(vertex(key[0]), vertex(key[1]))
            made_edges[key] = made.Edge() if made.IsDone() else None
        item = made_edges[key]
        if item is None:
            return None
        return item.Oriented(TopAbs_FORWARD if u < v else TopAbs_REVERSED)

    used, skipped, faces_of = [], [], {}
    for t in patch:
        a, b, c = (int(x) for x in triangles[t])
        pa, pb, pc = position[a], position[b], position[c]
        normal = np.cross(pb - pa, pc - pa)
        if 0.5 * float(np.linalg.norm(normal)) < MIN_AREA:
            skipped.append(t)
            continue
        pieces = [edge(a, b), edge(b, c), edge(c, a)]
        if any(piece is None for piece in pieces):
            skipped.append(t)
            continue
        wire = TopoDS_Wire()
        builder.MakeWire(wire)
        for piece in pieces:
            builder.Add(wire, piece)
        unit = normal / np.linalg.norm(normal)
        plane = gp_Pln(gp_Pnt(*(float(x) for x in pa)), gp_Dir(*(float(x) for x in unit)))
        made = BRepBuilderAPI_MakeFace(plane, wire, True)
        if not made.IsDone():
            skipped.append(t)
            continue
        faces_of[t] = made.Face()
        used.append(t)
    if not used:
        return None

    # one shell per connected piece (triangles sharing an edge)
    parent = {t: t for t in used}

    def root(t):
        while parent[t] != t:
            parent[t] = parent[parent[t]]
            t = parent[t]
        return t

    by_edge = defaultdict(list)
    for t in used:
        a, b, c = (int(x) for x in triangles[t])
        for u, v in ((a, b), (b, c), (c, a)):
            by_edge[(min(u, v), max(u, v))].append(t)
    for tris in by_edge.values():
        for other in tris[1:]:
            parent[root(other)] = root(tris[0])
    groups = defaultdict(list)
    for t in used:
        groups[root(t)].append(t)
    shells = []
    for members in groups.values():
        shell = TopoDS_Shell()
        builder.MakeShell(shell)
        for t in members:
            builder.Add(shell, faces_of[t])
        shells.append(shell)
    if len(shells) == 1:
        shape = shells[0]
    else:
        shape = TopoDS_Compound()
        builder.MakeCompound(shape)
        for shell in shells:
            builder.Add(shape, shell)
    # An outline edge along a curved wall is a chord: its ends lie on the wall, its middle up to the sagitta inside
    # it, and the splitter sees a gap there and lets the sheet divide nothing on that side (Hebelhalter, the r 6
    # cylinder: 1.8 um). Such an edge, and its two vertices, carry twice that gap as tolerance. A plane's chord lies
    # in it and needs nothing.
    loosened, widest = 0, 0.0
    walls = [k for k, s in enumerate(surfaces) if s['kind'] != 'plane']
    for u, v in outline:
        item = made_edges.get((u, v))
        # every curved wall both ends lie on, within tol (not only the one or two each was snapped onto)
        curved = [k for k in walls if abs(float(corners.natural_sd(surfaces[k], position[u])[0])) <= tol
                  and abs(float(corners.natural_sd(surfaces[k], position[v])[0])) <= tol]
        if item is None or not curved:
            continue
        gap = max(chord_gap(surfaces[k], position[u], position[v]) for k in curved)
        if gap <= 1e-9:
            continue
        builder.UpdateEdge(item, max(1e-7, 2.0 * gap))
        for key in (u, v):
            builder.UpdateVertex(made_vertices[key], max(1e-7, 2.0 * gap))
        loosened += 1
        widest = max(widest, gap)
    ancestors = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, ancestors)
    free = sum(1 for i in range(1, ancestors.Extent() + 1) if ancestors.FindFromIndex(i).Extent() == 1)
    return {'shape': shape, 'triangles': used, 'skipped': skipped, 'snapped': sum(1 for s in shifts if s > 1e-9),
            'max_move': max(shifts) if shifts else 0.0, 'free_edges': int(free), 'outline_edges': len(outline),
            'loosened': loosened, 'widest_chord_gap': widest,
            'pieces': len(shells), 'valid': bool(BRepCheck_Analyzer(shape).IsValid())}
