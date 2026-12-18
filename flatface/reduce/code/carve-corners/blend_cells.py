"""Cells under blends decided at the design corner: decide_blend_cells, for the feature route's carve.

    keep, report = decide_blend_cells(cells, keep, design, vertices, triangles, notes)

Called after the votes, in place of sharp.zone_reclassify (the route switches between them). Under a round the STL has
the round, but the sharp solid needs the corner the round replaced. So each sample point of a cell near a blend is
decided one of two ways:
- by the corner rule (corners.corner_side), when the STL triangle nearest it lies on a blend patch and the point is
  within that patch's reach of its sharp edge: between the round and the corner;
- by the STL (inside the closed mesh), otherwise.
The corner rule uses the surfaces the patch borders (corners.blend_neighbours): two for an edge, three where a third
borders it for at least a quarter as long as the second. It also uses each edge's convexity, read from the patch's own
vertices (corners.edge_convexity). A patch whose convexity cannot be read is left to the STL and reported.

A cell is material when at least half its points are. Every point uses its own rule, so a cell whose points disagree
straddles a surface that should cut it. Such cells are reported, with the patch's surfaces, so the route can extend
those surfaces across the cell and split it again (as bounded.straddling_tools does for mixed votes).

Inputs, as the route has them: cells, a list of TopoDS_Solid; keep, one bool per cell; design, sharp.design_surfaces'
dicts ('surface', '_support', 'faces'); vertices (n, 3) and triangles (m, 3) of the STL; notes, a dict or None (the
report is also put under notes['blend_cells']). Options:
- signs: {surface index: +1/-1}; by default read off each surface's own STL triangles (their outward normals against
  the surface's natural normal). Surfaces with none take sharp.surface_signs of the first-pass solid.
- inside: the route's fl.Inside(vertices, triangles), if it has one.
- samples: points per cell (12, as zone_reclassify); margin: added to each patch's reach (0.02 mm).
- rounds: None (default, as before); True to build a rounds.RoundReader here; or the caller's RoundReader. A point
  whose nearest STL triangle belongs to one of its straight rounds (islands included) takes that round's pair read at
  the point: the corner rule within that pair's reach, the STL beyond it. Only where the reader finds no pair there
  does the patch reading apply. A whole-patch reading gives a round one pair along all its length; Hebelhalter's r 2
  round runs S5 -> S7 in its outer slabs and S5 -> S17 in the middle one (point_verdicts).
"""
from __future__ import annotations

import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROUTE = os.path.normpath(os.path.join(HERE, '..', 'face-reduction', 'experiments', 'feature-rebuild'))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import corners  # noqa: E402

THIRD_SHARE = 0.25          # a third bordering surface counts when its shared edge is this share of the second's


def _route():
    """The feature route's modules (sharp, blendfind, frlib), imported from its folder if not already."""
    if ROUTE not in sys.path:
        sys.path.append(ROUTE)
    import blendfind
    import frlib
    import sharp
    return sharp, blendfind, frlib


def support_signs(vertices, triangles, owner, surfaces):
    """+1/-1 per surface index from its own STL triangles: +1 when their outward normals follow its natural normal."""
    tri = vertices[triangles]
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    areas = np.linalg.norm(normals, axis=1)
    normals = normals / np.maximum(areas, 1e-15)[:, None]
    centres = tri.mean(axis=1)
    signs = {}
    volume = float(np.einsum('ij,ij->i', tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum()) / 6.0
    outward = 1.0 if volume >= 0 else -1.0        # an inside-out mesh's normals point in
    for index, surface in enumerate(surfaces):
        mine = np.flatnonzero(owner == index)
        if not len(mine):
            continue
        agreement = float(np.sum(areas[mine] * np.einsum('ij,ij->i', normals[mine],
                                                         corners.natural_gradient(surface, centres[mine]))))
        if abs(agreement) > 1e-12:
            signs[index] = 1 if agreement * outward > 0 else -1
    return signs


def edge_foot(surfaces, point, iterations=40):
    """The nearest point to `point` on the edge where two surfaces meet (Newton, least-norm steps), or None."""
    c = np.asarray(point, float).copy()
    for _ in range(iterations):
        values = np.array([corners.natural_sd(s, c)[0] for s in surfaces])
        if float(np.abs(values).max()) < 1e-10:
            return c
        jacobian = np.vstack([corners.natural_gradient(s, c)[0] for s in surfaces])
        gram = jacobian @ jacobian.T
        if abs(float(np.linalg.det(gram))) < 1e-12:            # the surfaces run parallel here: no edge
            return None
        c = c - jacobian.T @ np.linalg.solve(gram, values)
    return c if float(np.abs([corners.natural_sd(s, c)[0] for s in surfaces]).max()) < 1e-8 else None


def describe_patches(vertices, triangles, owner, surfaces, signs, blend, components, margin):
    """Per blend patch: its surfaces, convexity (bool, a dict for three, or None), reach and why when undecided."""
    patches = []
    for number, patch in enumerate(components):
        patch = np.asarray(sorted(int(t) for t in patch))
        record = {'patch': number, 'triangles': int(len(patch))}
        neighbours = corners.blend_neighbours(patch, triangles, owner, vertices)
        record['neighbours'] = [(int(s), round(float(length), 4)) for s, length in neighbours[:4]]
        if len(neighbours) < 2:
            record['undecided'] = 'it borders fewer than two design surfaces'
            patches.append(record)
            continue
        chosen = [neighbours[0][0], neighbours[1][0]]
        if len(neighbours) >= 3 and neighbours[2][1] >= THIRD_SHARE * neighbours[1][1]:
            chosen.append(neighbours[2][0])
        if any(index not in signs for index in chosen):
            record['undecided'] = 'a surface it borders has no known material side'
            patches.append(record)
            continue
        points = vertices[np.unique(triangles[patch])]
        pairs = [(0, 1)] if len(chosen) == 2 else [(0, 1), (0, 2), (1, 2)]
        convexity = {}
        for i, j in pairs:
            convexity[(i, j)] = corners.edge_convexity(points, [surfaces[chosen[i]], surfaces[chosen[j]]],
                                                       [signs[chosen[i]], signs[chosen[j]]])
        if any(value is None for value in convexity.values()):
            if len(chosen) == 3 and convexity[(0, 1)] is not None:     # fall back to the edge of the two longest
                chosen, convexity = chosen[:2], {(0, 1): convexity[(0, 1)]}
            else:
                record['undecided'] = 'its convexity cannot be read from its vertices'
                record['surfaces'] = chosen
                patches.append(record)
                continue
        # how far the corner it replaced lies from its vertices: the farthest a point between the round and the
        # corner can lie from the round
        reach = 0.0
        step = max(1, len(points) // 400)            # at most about 400 of its vertices
        for p in points[::step]:
            if len(chosen) == 2:
                foot = edge_foot([surfaces[chosen[0]], surfaces[chosen[1]]], p)
            else:
                foot = corners.corner_point([surfaces[k] for k in chosen], p)
            if foot is not None:
                reach = max(reach, float(np.linalg.norm(foot - p)))
        if reach <= 0.0:
            record['undecided'] = 'no corner found near it'
            record['surfaces'] = chosen
            patches.append(record)
            continue
        record.update({'surfaces': [int(k) for k in chosen], 'reach': reach + margin,
                       'convex': convexity[(0, 1)] if len(chosen) == 2
                       else {f'{i}-{j}': bool(v) for (i, j), v in convexity.items()}})     # JSON keeps string keys
        patches.append(record)
    return patches


def point_verdicts(points, nearest, distance, owner, patch_of, usable, surfaces, signs, reader=None):
    """Each sample point's verdict: (material, by_corner, source), arrays of bools and a list.

    nearest, distance: each point's nearest STL triangle and its distance; owner, patch_of: per triangle; usable:
    {patch number: describe_patches record with 'reach'}; signs: {surface index: +1/-1}; reader: a
    rounds.RoundReader or None.
    - The nearest triangle belongs to one of the reader's rounds and the reader reads a pair at the point: the
      corner rule of that pair within its reach (source ('round', index)); beyond the reach, the STL.
    - Else its patch is usable and the point lies within the patch's reach: the patch's corner rule (('patch', n)).
    - Else the STL: by_corner False, source None; the caller asks the STL for those."""
    material = np.zeros(len(points), dtype=bool)
    by_corner = np.zeros(len(points), dtype=bool)
    source = [None] * len(points)
    for i in range(len(points)):
        t = int(nearest[i])
        if reader is not None and t in reader.round_of:
            pair, info = reader.read(points[i], t)
            if pair is not None:
                verdict = reader.point(points[i], t)
                if verdict is not None:
                    by_corner[i], material[i], source[i] = True, bool(verdict), ('round', int(info['round']))
                continue
        number = int(patch_of[t]) if owner[t] < 0 else -1
        p = usable.get(number)
        if p is not None and distance[i] <= p['reach']:
            by_corner[i] = True
            material[i] = bool(corners.corner_side(points[i:i + 1], [surfaces[s] for s in p['surfaces']],
                                                   [signs[s] for s in p['surfaces']], p['convex'])[0])
            source[i] = ('patch', number)
    return material, by_corner, source


def decide_blend_cells(cells, keep, design, vertices, triangles, notes=None, signs=None, inside=None, samples=12,
                       margin=0.02, seed=7, rounds=None):
    sharp, blendfind, fl = _route()
    vertices = np.asarray(vertices, float)
    triangles = np.asarray(triangles, dtype=np.int64)
    surfaces = [d['surface'] for d in design]
    owner, _ = blendfind.classify_triangles(vertices, triangles, surfaces)
    blend = np.flatnonzero(owner < 0)
    masked = blendfind.lettering_mask(len(triangles))
    if masked is not None:
        blend = blend[~masked[blend]]                  # lettering is no blend
    report = {'patches': [], 'flipped': [], 'mixed': [], 'cells_near_blends': 0}
    if not len(blend):
        if notes is not None:
            notes['blend_cells'] = report
        return list(keep), report
    known = dict(signs) if signs is not None else support_signs(vertices, triangles, owner, surfaces)
    if len(known) < len(surfaces):
        first, _ = sharp.boundary_solid_oriented(cells, keep)
        for index, sign in sharp.surface_signs(first, design).items():
            known.setdefault(index, sign)
    components = blendfind.components(triangles, blend)
    patches = describe_patches(vertices, triangles, owner, surfaces, known, blend, components, margin)
    report['patches'] = patches
    patch_of = np.full(len(triangles), -1)
    for number, patch in enumerate(components):
        patch_of[np.asarray(list(patch), dtype=int)] = number
    usable = {p['patch']: p for p in patches if 'reach' in p}
    nearest_any = fl.MeshLocator(vertices, triangles)
    reader = None
    if rounds is True:
        import rounds as rounds_module           # here, not at the top: rounds.py imports this module
        reader = rounds_module.RoundReader(vertices, triangles, owner, surfaces, known,
                                           lambda p: nearest_any.query(np.atleast_2d(p))[2], blend=blend)
    elif rounds is not None and rounds is not False:
        reader = rounds
    if reader is not None:
        report['rounds'] = [{'round': i, 'radius': round(r['ball']['radius'], 6),
                             'axis': [round(float(x), 6) for x in r['ball']['axis']],
                             'point': [round(float(x), 6) for x in r['ball']['point']],
                             'triangles': len(r['triangles']), 'islands': list(r['islands']),
                             'segments': reader.segments(i)} for i, r in enumerate(reader.rounds)]
    if not usable and not (reader is not None and reader.rounds):
        if notes is not None:
            notes['blend_cells'] = report
        return list(keep), report
    largest = max([p['reach'] for p in usable.values()] +
                  [3.0 * r['ball']['radius'] for r in (reader.rounds if reader is not None else [])])
    near_blend = fl.MeshLocator(vertices, triangles[blend])
    stl_inside = inside if inside is not None else fl.Inside(vertices, triangles)
    rng = np.random.default_rng(seed)
    new_keep = list(keep)
    for k, cell in enumerate(cells):
        lo, hi = sharp.bbox(cell)
        centre = (lo + hi) / 2
        d, _, _ = near_blend.query(centre[None, :])
        if d[0] > 0.5 * float(np.linalg.norm(hi - lo)) + largest:
            continue                                   # nowhere near a blend: its vote stands
        points = sharp.cell_samples(cell, rng, wanted=samples)
        if not points:
            continue
        points = np.asarray(points, float)
        distance, nearest, _ = nearest_any.query(points)
        material, by_corner, source = point_verdicts(points, nearest, distance, owner, patch_of, usable, surfaces,
                                                     known, reader)
        if not by_corner.any():
            continue
        report['cells_near_blends'] += 1
        rest = ~by_corner
        if rest.any():
            material[rest] = np.asarray(stl_inside(points[rest])) > 0.5
        share = float(material.mean())
        decided = share >= 0.5
        if 0.0 < share < 1.0:
            patches_here = sorted({s[1] for s in source if s and s[0] == 'patch'})
            rounds_here = sorted({s[1] for s in source if s and s[0] == 'round'})
            extend = {s for q in patches_here for s in usable[q]['surfaces']}
            for i, s in enumerate(source):
                if s and s[0] == 'round':
                    extend.update(reader.read(points[i], int(nearest[i]))[0])
            report['mixed'].append({'cell': k, 'material_share': round(share, 3), 'points': int(len(points)),
                                    'by_corner': int(by_corner.sum()), 'patches': patches_here, 'rounds': rounds_here,
                                    'extend': sorted(int(s) for s in extend)})
        if decided != bool(keep[k]):
            report['flipped'].append({'cell': k, 'to': 'material' if decided else 'air', 'material_share': round(share, 3),
                                      'by_corner': int(by_corner.sum()), 'volume': float(fl.volume(cell))})
        new_keep[k] = decided
    if notes is not None:
        notes['blend_cells'] = report
    return new_keep, report
