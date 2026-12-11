"""Lettering on an STL: text engraved into or embossed on a flat host face, as a mask for the feature route.

A relief component is a connected set of triangles beside one flat host face: walls square to the host (within
WALL_DEG) and caps parallel to it (floors of engraved text, tops of embossed text, islands in letters), all within
BAND_MM of the host plane, and bordered by host triangles only (the host encloses it). Components on one host at one
depth, close together, make a region. A region whose outlines are mostly not convex is lettering when it has at least
MIN_COMPONENTS components, or islands standing in it (a second cap level, as letters' counters are).

For each region: the host plane, the footprint (the loops where the relief meets the host), the cap levels and their
outlines (for a constant-depth cut or emboss: the union of each cap's outline extruded from its level to the host),
a padded box (for a splice) and the STL triangle ids, numbered as feature-rebuild/frlib.read_stl numbers them (exact
vertex merge, degenerate triangles dropped).

usage: python -I detect.py <stl> <out.json> [--name NNN-part] [--v516 <step>] [--surfaces <p-surfaces.json>]
With --v516, also the v0.5.16 faces inside the lettering ('drop_faces', in TopExp.MapShapes order, as
feature-rebuild/surfaces.classify numbers them). With --surfaces, how many of the route's design surfaces would go.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import defaultdict

import numpy as np

HOST_MIN_AREA = 20.0                    # mm2: flat regions this large can host lettering
BAND_MM = 3.0                           # relief lies within this distance of the host plane
WALL_DEG = 10.0                         # a wall is within this of square to the host (draft allowed)
CAP_DEG = 0.5                           # a cap is within this of parallel to the host, facing the same way
COPLANAR_MM = 2e-4                      # neighbouring triangles on one plane: the far corner within this of it
LEVEL_MIN_MM = 0.02                     # caps nearer the host plane than this belong to the host
LEVEL_ROUND_MM = 2e-3                   # cap levels within this are one level
GAP_MM = 6.0                            # components nearer than this (box to box, on the host) make one region
MIN_COMPONENTS = 3
MAX_COMPONENT_MM = 30.0                 # no letter is larger than this
MAX_SOLIDITY = 0.9                      # lettering: the median outline fills at most this share of its convex hull
PAD_MM = 0.5                            # splice box: the region's box grown by this


def read_stl(path):
    """As feature-rebuild/frlib.read_stl: (vertices from the file's float32 numbers, faces) with shared vertices merged
    exactly and degenerate triangles dropped; the triangle ids of the mask are rows of these faces."""
    import struct
    data = open(path, 'rb').read()
    triangles = None
    if len(data) >= 84:
        count = struct.unpack('<I', data[80:84])[0]
        if 84 + 50 * count == len(data):
            record = np.dtype([('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')])
            triangles = np.frombuffer(data, record, count, 84)['v'].astype(np.float64)
    if triangles is None:
        numbers = []
        for line in data.decode('latin-1').splitlines():
            parts = line.split()
            if parts and parts[0] == 'vertex':
                numbers.append([float(np.float32(p)) for p in parts[1:4]])
        triangles = np.array(numbers, float).reshape(-1, 3, 3)
    flat = triangles.reshape(-1, 3)
    vertices, inverse = np.unique(flat, axis=0, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    keep = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    return vertices, faces[keep], hashlib.sha256(data).hexdigest()


class Mesh:
    def __init__(self, vertices, faces):
        self.v, self.f = vertices, faces
        t = vertices[faces]
        cross = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        self.area = 0.5 * np.linalg.norm(cross, axis=1)
        self.n = cross / np.maximum(2 * self.area, 1e-300)[:, None]
        self.c = t.mean(axis=1)
        # edges: (a, b) as the triangle runs; neighbours across each undirected edge
        directed = np.stack([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]], axis=1).reshape(-1, 2)
        self.directed = directed
        key = np.sort(directed, axis=1)
        order = np.lexsort((key[:, 1], key[:, 0]))
        key = key[order]
        tri = order // 3
        same = np.all(key[1:] == key[:-1], axis=1)
        starts = np.flatnonzero(np.r_[True, ~same])
        ends = np.r_[starts[1:], len(key)]
        self.pairs = []                     # (triangle, triangle, a, b) for each pair across a shared edge
        self.open_triangles = set()
        for s, e in zip(starts, ends):
            members = tri[s:e]
            if len(members) == 1:
                self.open_triangles.add(int(members[0]))
                continue
            for i in range(len(members)):
                for j in range(i + 1, len(members)):
                    self.pairs.append((int(members[i]), int(members[j]), int(key[s][0]), int(key[s][1])))
        self.pairs = np.array(self.pairs, dtype=np.int64).reshape(-1, 4)
        self.neighbours = defaultdict(list)
        for a, b, _, _ in self.pairs.tolist():
            self.neighbours[a].append(b)
            self.neighbours[b].append(a)


def union_find(count, links):
    parent = np.arange(count)

    def find(x):
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root
    for a, b in links:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    return np.array([find(x) for x in range(count)])


def flat_regions(mesh):
    """Edge-connected triangles on one plane: per region (triangle ids, unit normal, offset, area)."""
    a, b = mesh.pairs[:, 0], mesh.pairs[:, 1]
    facing = np.einsum('ij,ij->i', mesh.n[a], mesh.n[b]) > 0.999
    # the corner of b not on the shared edge, against a's plane (and the other way round)
    fb, fa = mesh.f[b], mesh.f[a]
    far_b = np.where((fb != mesh.pairs[:, 2:3]) & (fb != mesh.pairs[:, 3:4]), fb, -1).max(axis=1)
    far_a = np.where((fa != mesh.pairs[:, 2:3]) & (fa != mesh.pairs[:, 3:4]), fa, -1).max(axis=1)
    off_b = np.abs(np.einsum('ij,ij->i', mesh.v[far_b] - mesh.v[mesh.pairs[:, 2]], mesh.n[a]))
    off_a = np.abs(np.einsum('ij,ij->i', mesh.v[far_a] - mesh.v[mesh.pairs[:, 2]], mesh.n[b]))
    join = facing & (off_b < COPLANAR_MM) & (off_a < COPLANAR_MM)
    roots = union_find(len(mesh.f), mesh.pairs[join, :2].tolist())
    groups = defaultdict(list)
    for t, r in enumerate(roots.tolist()):
        groups[r].append(t)
    out = []
    for members in groups.values():
        members = np.array(members)
        w = mesh.area[members]
        normal = (mesh.n[members] * w[:, None]).sum(axis=0)
        normal /= np.linalg.norm(normal)
        offset = float(np.median(mesh.v[np.unique(mesh.f[members])] @ normal))
        out.append((members, normal, offset, float(w.sum())))
    return out


def frame_of(normal):
    """(u, v) square to the normal; world axes where the normal is a world axis."""
    k = int(np.argmax(np.abs(normal)))
    if abs(abs(normal[k]) - 1.0) < 1e-9:
        u, v = np.eye(3)[(k + 1) % 3], np.eye(3)[(k + 2) % 3]
        if np.cross(u, v) @ normal < 0:
            u, v = v, u
        return u, v
    helper = np.eye(3)[int(np.argmin(np.abs(normal)))]
    u = np.cross(normal, helper)
    u /= np.linalg.norm(u)
    return u, np.cross(normal, u)


def loops_of(edges):
    """Chain directed edges (a, b) into closed loops of vertex ids; edges left over (open chains) are returned too."""
    nxt = defaultdict(list)
    for a, b in edges:
        nxt[a].append(b)
    used = set()
    loops, open_chains = [], []
    for a, b in edges:
        if (a, b) in used:
            continue
        loop = [a]
        cur, prev = b, a
        used.add((a, b))
        while cur != loop[0]:
            loop.append(cur)
            options = [x for x in nxt[cur] if (cur, x) not in used]
            if not options:
                break
            used.add((cur, options[0]))
            prev, cur = cur, options[0]
        if cur == loop[0]:
            loops.append(loop)
        else:
            open_chains.append(loop)
    return loops, open_chains


def polygon_area(points):
    x, y = points[:, 0], points[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def hull_area(points):
    from scipy.spatial import ConvexHull
    if len(points) < 3:
        return 0.0
    try:
        return float(ConvexHull(points).volume)
    except Exception:
        return 0.0


CUT_PLANE_MM = 2e-3                     # a triangle lies on a cut plane when its three corners are this near it


def components_on(mesh, host, cut_planes):
    """The relief components the host encloses, or the host and one cut face: a large flat face across the host that
    the relief runs into (text the part's end or a joint cuts through). `cut_planes`: (normals, offsets) of the large
    flat regions; a triangle belongs to one when its corners lie on its plane (slivers of the same face included,
    whose own normals are too rough to join them to it)."""
    members, normal, offset, _ = host
    normals, offsets = cut_planes
    across = np.abs(normals @ normal) < 0.99
    cache = {}

    def cut_plane_of(t):
        if t not in cache:
            d = np.abs(mesh.v[mesh.f[t]] @ normals.T - offsets[None, :]).max(axis=0)
            hit = np.flatnonzero((d < CUT_PLANE_MM) & across)
            cache[t] = int(hit[np.argmin(d[hit])]) if len(hit) else None
        return cache[t]
    in_host = np.zeros(len(mesh.f), bool)
    in_host[members] = True
    h = mesh.v @ normal - offset
    th = h[mesh.f]
    in_band = np.all(np.abs(th) <= BAND_MM, axis=1)
    cos = mesh.n @ normal
    wall = np.abs(cos) < math.sin(math.radians(WALL_DEG))
    level = th.mean(axis=1)
    cap = (cos > math.cos(math.radians(CAP_DEG))) & (np.abs(level) > LEVEL_MIN_MM) & (np.ptp(th, axis=1) < 1e-3)
    candidate = in_band & (wall | cap) & ~in_host
    seeds = set()
    for a, b, _, _ in mesh.pairs.tolist():
        if in_host[a] and candidate[b]:
            seeds.add(b)
        elif in_host[b] and candidate[a]:
            seeds.add(a)
    seen = np.zeros(len(mesh.f), bool)
    found = []
    for seed in sorted(seeds):
        if seen[seed]:
            continue
        stack, comp = [seed], []
        seen[seed] = True
        while stack:
            t = stack.pop()
            comp.append(t)
            for o in mesh.neighbours[t]:
                if candidate[o] and not seen[o]:
                    seen[o] = True
                    stack.append(o)
        comp = np.array(sorted(comp))
        inside = np.zeros(len(mesh.f), bool)
        inside[comp] = True
        enclosed = not any(t in mesh.open_triangles for t in comp.tolist())
        rim, cut_by = [], set()
        for t in comp.tolist():
            if not enclosed:
                break
            for o in mesh.neighbours[t]:
                if inside[o]:
                    continue
                if in_host[o]:
                    p, q = sorted(set(mesh.f[t].tolist()) & set(mesh.f[o].tolist()))
                    rim.append((t, p, q))
                    continue
                plane = cut_plane_of(o)
                if plane is not None:
                    cut_by.add(plane)               # a large flat face across the host: the relief runs into it
                    continue
                enclosed = False
                break
        if not enclosed or len(cut_by) > 1 or not cap[comp].any():
            continue                                # a relief has a floor or top; walls alone are a step
        found.append((comp, rim, level, wall, cap, cos, h, sorted(cut_by)))
    return found


def describe(mesh, host, comp, rim, level, wall, cap, cos, h, cut_by=()):
    members, normal, offset, _ = host
    u, v = frame_of(normal)
    # rim edges directed as the component's triangle runs them: loops round the opening
    edges = []
    for t, p, q in rim:
        tri = mesh.f[t].tolist()
        for i in range(3):
            if {tri[i], tri[(i + 1) % 3]} == {p, q}:
                edges.append((tri[i], tri[(i + 1) % 3]))
                break
    loops, open_chains = loops_of(edges)
    if cut_by:                                  # the outline runs into the cut face: each chain closes along it
        loops, open_chains = loops + open_chains, []
    loops_uv = [np.c_[mesh.v[loop] @ u, mesh.v[loop] @ v] for loop in loops]
    signed = [polygon_area(p) for p in loops_uv]
    area = abs(sum(signed))
    pts = np.vstack(loops_uv) if loops_uv else np.zeros((0, 2))
    caps = comp[cap[comp]]
    levels = sorted({round(float(level[t]) / LEVEL_ROUND_MM) * LEVEL_ROUND_MM for t in caps.tolist()})
    walls = comp[wall[comp]]
    tilt = float(np.degrees(np.arcsin(np.clip(np.abs(cos[walls]), 0, 1))).max()) if len(walls) else 0.0
    lo, hi = (pts.min(axis=0), pts.max(axis=0)) if len(pts) else (np.zeros(2), np.zeros(2))
    return {'triangles': comp, 'loops': loops, 'open_chains': len(open_chains), 'loops_uv': loops_uv,
            'cut_by': list(cut_by),
            'area': area, 'solidity': area / hull_area(pts) if len(pts) >= 3 and hull_area(pts) > 0 else 1.0,
            'levels': levels, 'walls': int(len(walls)), 'caps': int(len(caps)), 'max_wall_tilt_deg': tilt,
            'lo': lo, 'hi': hi, 'u': u, 'v': v}


def cap_outlines(mesh, comp, cap, level):
    """Each cap level's flat pieces as loops of vertex ids (outer and inner loops together: their union, extruded
    from the level to the host, is the relief)."""
    out = defaultdict(list)
    caps = comp[cap[comp]]
    by_level = defaultdict(list)
    for t in caps.tolist():
        by_level[round(float(level[t]) / LEVEL_ROUND_MM) * LEVEL_ROUND_MM].append(t)
    for lev, tris in by_level.items():
        mine = set(tris)
        edges = []
        for t in tris:
            tri = mesh.f[t].tolist()
            for i in range(3):
                a, b = tri[i], tri[(i + 1) % 3]
                # an edge of the cap's outline: the triangle across it is not one of this level's caps
                across = [o for o in mesh.neighbours[t] if set(mesh.f[o].tolist()) >= {a, b}]
                if not any(o in mine for o in across):
                    edges.append((a, b))
        loops, _ = loops_of(edges)
        out[lev] = loops
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stl')
    parser.add_argument('out')
    parser.add_argument('--name')
    parser.add_argument('--v516')
    parser.add_argument('--surfaces')
    args = parser.parse_args()
    vertices, faces, digest = read_stl(args.stl)
    mesh = Mesh(vertices, faces)
    regions_flat = flat_regions(mesh)
    # one host per plane: coplanar regions (the same plane in pieces) together
    planes = {}
    for members, normal, offset, area in regions_flat:
        key = (tuple(np.round(normal, 5).tolist()), round(offset, 3))
        if key in planes:
            m, n0, o0, a0 = planes[key]
            planes[key] = (np.r_[m, members], n0, o0, a0 + area)
        else:
            planes[key] = (members, normal, offset, area)
    hosts = [p for p in planes.values() if p[3] >= HOST_MIN_AREA]
    cut_planes = [{'normal': h[1].round(9).tolist(), 'offset': round(h[2], 6), 'area_mm2': round(h[3], 3)}
                  for h in hosts]                    # large flat faces a relief may run into (the part's end, a joint)
    plane_arrays = (np.array([h[1] for h in hosts]).reshape(-1, 3), np.array([h[2] for h in hosts], float))
    report = {'version': 1, 'part': args.name, 'stl': {'path': args.stl, 'sha256': digest, 'triangles': int(len(faces)),
              'vertices': int(len(vertices)), 'numbering': 'feature-rebuild/frlib.read_stl (exact vertex merge, '
                                                          'degenerate triangles dropped)'},
              'regions': [], 'relief_not_lettering': []}
    taken = np.zeros(len(faces), bool)
    for host in sorted(hosts, key=lambda p: -p[3]):
        found = components_on(mesh, host, plane_arrays)
        if not found:
            continue
        members, normal, offset, host_area = host
        parts = []
        for comp, rim, level, wall, cap, cos, h, cut_by in found:
            if taken[comp].any():
                continue
            d = describe(mesh, host, comp, rim, level, wall, cap, cos, h, cut_by)
            d['cap_loops'] = cap_outlines(mesh, comp, cap, level)
            parts.append(d)
        # regions: one depth, near each other on the host
        groups = []
        for d in parts:
            sign = 'engraved' if all(x < 0 for x in d['levels']) else 'embossed' if all(x > 0 for x in d['levels']) else 'mixed'
            deep = min(d['levels']) if sign == 'engraved' else max(d['levels']) if d['levels'] else 0.0
            d['relief'], d['deep'] = sign, deep
            groups.append([d])
        merged = True
        while merged:
            merged = False
            for i in range(len(groups)):
                for j in range(i + 1, len(groups)):
                    a, b = groups[i], groups[j]
                    if a[0]['relief'] != b[0]['relief'] or abs(a[0]['deep'] - b[0]['deep']) > 0.02:
                        continue
                    lo_a, hi_a = np.min([x['lo'] for x in a], axis=0), np.max([x['hi'] for x in a], axis=0)
                    lo_b, hi_b = np.min([x['lo'] for x in b], axis=0), np.max([x['hi'] for x in b], axis=0)
                    gap = np.maximum(0, np.maximum(lo_a - hi_b, lo_b - hi_a)).max()
                    if gap <= GAP_MM:
                        groups[i] = a + b
                        del groups[j]
                        merged = True
                        break
                if merged:
                    break
        u, v = frame_of(normal)
        decided = []
        for group in groups:
            size = max(float(np.max(d['hi'] - d['lo'])) for d in group)
            solidity = float(np.median([d['solidity'] for d in group]))
            levels = sorted({x for d in group for x in d['levels']})
            # a few letters, or a lone glyph with islands in it (a second cap level: counters left standing)
            ok = (size <= MAX_COMPONENT_MM and solidity <= MAX_SOLIDITY and group[0]['relief'] != 'mixed'
                  and (len(group) >= MIN_COMPONENTS or len(levels) >= 2))
            decided.append([group, ok, None])
        # the rest of letters a joint cuts through, too far from the text they belong to: only cut letters, at the
        # depth of lettering found on the same host
        found_depths = [(g[0]['relief'], g[0]['deep']) for g, ok, _ in decided if ok]
        for item in decided:
            g, ok, _ = item
            if not ok and all(d['cut_by'] for d in g) and any(
                    g[0]['relief'] == relief and abs(g[0]['deep'] - deep) <= 0.02 for relief, deep in found_depths):
                item[1], item[2] = True, 'only letters a face cuts through, at the depth of lettering on this host'
        for group, lettering, why in decided:
            tris = np.unique(np.concatenate([d['triangles'] for d in group]))
            size = max(float(np.max(d['hi'] - d['lo'])) for d in group)
            solidity = float(np.median([d['solidity'] for d in group]))
            lo = np.min([d['lo'] for d in group], axis=0)
            hi = np.max([d['hi'] for d in group], axis=0)
            levels = sorted({x for d in group for x in d['levels']})
            pts3 = vertices[np.unique(faces[tris])]
            box = [(pts3.min(axis=0) - PAD_MM).round(4).tolist(), (pts3.max(axis=0) + PAD_MM).round(4).tolist()]
            summary = {'host': {'normal': normal.round(9).tolist(), 'offset': round(offset, 6),
                                'area_mm2': round(host_area, 3), 'triangles': int(len(members))},
                       'relief': group[0]['relief'], 'depth_mm': round(abs(group[0]['deep']), 4),
                       'levels_mm': [round(x, 4) for x in levels], 'components': len(group),
                       'footprint_area_mm2': round(sum(d['area'] for d in group), 3),
                       'median_solidity': round(solidity, 3), 'largest_component_mm': round(size, 3),
                       'wall_triangles': int(sum(d['walls'] for d in group)),
                       'cap_triangles': int(sum(d['caps'] for d in group)),
                       'max_wall_tilt_deg': round(max(d['max_wall_tilt_deg'] for d in group), 5),
                       'box_uv': [lo.round(4).tolist(), hi.round(4).tolist()], 'box': box,
                       'triangle_count': int(len(tris)),
                       'components_cut': int(sum(1 for d in group if d['cut_by'])),
                       'cut_by_faces': [cut_planes[k] for k in sorted({k for d in group for k in d['cut_by']})]}
            if why:
                summary['why'] = why
            if not lettering:
                report['relief_not_lettering'].append(summary)
                continue
            taken[tris] = True
            name = f'L{len(report["regions"]) + 1}'
            footprint = [vertices[loop].round(6).tolist() for d in group for loop in d['loops']]
            footprint_uv = [p.round(6).tolist() for d in group for p in d['loops_uv']]
            along_cut = [bool(d['cut_by']) for d in group for _ in d['loops']]
            caps, cut = [], []
            for d in group:
                if d['cut_by']:                     # its prism would not follow the cut face: left to a splice
                    own = vertices[np.unique(faces[d['triangles']])]
                    cut.append({'triangles': d['triangles'].tolist(), 'cut_by_face': cut_planes[d['cut_by'][0]],
                                'box': [(own.min(axis=0) - PAD_MM).round(4).tolist(),
                                        (own.max(axis=0) + PAD_MM).round(4).tolist()]})
                    continue
                for lev, loops in d['cap_loops'].items():
                    caps.append({'level_mm': round(lev, 4), 'loops': [vertices[loop].round(6).tolist() for loop in loops]})
            report['regions'].append({'name': name, 'kind': 'lettering', **summary,
                                      'frame': {'u': u.round(9).tolist(), 'v': v.round(9).tolist(),
                                                'normal': normal.round(9).tolist()},
                                      'footprint_loops': footprint, 'footprint_loops_uv': footprint_uv,
                                      'footprint_loops_of_cut_components': along_cut,
                                      'open_rim_chains': int(sum(d['open_chains'] for d in group)),
                                      'caps': caps, 'cut_components': cut, 'triangles': tris.tolist()})
    report['triangles_all'] = np.flatnonzero(taken).tolist()
    if args.v516 and report['regions']:
        report['drop_faces'], report['drop_faces_note'] = v516_faces_inside(args.v516, report['regions'])
    if args.surfaces and report.get('drop_faces') is not None:
        report['route_surfaces'] = route_surfaces_left(args.surfaces, set(report['drop_faces']), report['regions'])
    with open(args.out, 'w', encoding='utf-8') as handle:
        json.dump(report, handle)
    for r in report['regions']:
        print(f"{r['name']}: {r['relief']} {r['depth_mm']} mm (levels {r['levels_mm']}), {r['components']} components, "
              f"footprint {r['footprint_area_mm2']} mm2, {r['triangle_count']} triangles, host n={r['host']['normal']} "
              f"d={r['host']['offset']}, solidity {r['median_solidity']}, wall tilt {r['max_wall_tilt_deg']} deg, "
              f"open rim chains {r['open_rim_chains']}, components cut by a face {r['components_cut']} "
              f"{[(c['normal'], c['offset']) for c in r['cut_by_faces']]}")
    for r in report['relief_not_lettering']:
        print(f"  not lettering: {r['relief']} {r['depth_mm']} mm, {r['components']} components, largest "
              f"{r['largest_component_mm']} mm, solidity {r['median_solidity']}, host n={r['host']['normal']} "
              f"d={r['host']['offset']}")
    if 'drop_faces' in report:
        print(f"v0.5.16 faces inside the lettering: {len(report['drop_faces'])}")
    if 'route_surfaces' in report:
        print('route design surfaces:', report['route_surfaces'])
    print(f"{len(report['regions'])} lettering regions, {len(report['triangles_all'])} triangles; wrote {args.out}")


def v516_faces_inside(step, regions):
    """v0.5.16 faces whose edges all lie inside a lettering region (its box on the host, its depth) and that are not
    on the host plane itself; numbered as TopExp.MapShapes numbers them (feature-rebuild/surfaces.classify)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape
    reader = STEPControl_Reader()
    if reader.ReadFile(step) != IFSelect_RetDone:
        raise RuntimeError(f'cannot read {step}')
    reader.TransferRoots()
    shape = reader.OneShape()
    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    inside = []
    for index in range(1, faces.Extent() + 1):
        face = TopoDS.Face_s(faces.FindKey(index))
        edges = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(face, TopAbs_EDGE, edges)
        points = []
        for e in range(1, edges.Extent() + 1):
            curve = BRepAdaptor_Curve(TopoDS.Edge_s(edges.FindKey(e)))
            a, b = curve.FirstParameter(), curve.LastParameter()
            for s in np.linspace(a, b, 5):
                p = curve.Value(float(s))
                points.append((p.X(), p.Y(), p.Z()))
        points = np.array(points)
        surface = BRepAdaptor_Surface(face)
        for r in regions:
            normal = np.array(r['frame']['normal'])
            h = points @ normal - r['host']['offset']
            lo, hi = np.array(r['box'][0]), np.array(r['box'][1])
            if not (np.all(points >= lo - 1e-6) and np.all(points <= hi + 1e-6)):
                continue
            if surface.GetType() == GeomAbs_Plane and np.abs(h).max() < 1e-4:
                continue                     # on the host plane: the host itself, not lettering
            deepest = min(r['levels_mm']) if r['relief'] == 'engraved' else 0.0
            highest = max(r['levels_mm']) if r['relief'] == 'embossed' else 0.0
            if h.min() >= deepest - 1e-3 and h.max() <= highest + 1e-3:
                inside.append(index - 1)
                break
    return inside, ('v0.5.16 faces with every edge inside a lettering region (its padded box and its depth), not on the '
                    'host plane; 0-based, TopExp.MapShapes order (feature-rebuild surfaces.classify)')


def route_surfaces_left(path, drop, regions):
    """How many of the route's design surfaces (a sharp.py <prefix>-surfaces.json) come only from dropped faces, and
    how many others are planes parallel to a host at one of its lettering levels."""
    design = json.load(open(path, encoding='utf-8'))
    gone = [k for k, d in enumerate(design) if d['faces'] and all(f in drop for f in d['faces'])]
    at_levels = []
    for k, d in enumerate(design):
        s = d['surface']
        if d['faces'] or s['kind'] != 'plane':
            continue
        for r in regions:
            normal = np.array(r['frame']['normal'])
            if abs(abs(np.dot(s['normal'], normal)) - 1) < 1e-9:
                level = float(np.dot(s['normal'], normal)) * s['offset'] - r['host']['offset']
                if any(abs(level - x) < 1e-3 for x in r['levels_mm']):
                    at_levels.append(k)
                    break
    return {'design_surfaces': len(design), 'only_from_lettering_faces': len(gone),
            'added_planes_at_lettering_levels': len(at_levels),
            'left': len(design) - len(gone) - len(at_levels)}


if __name__ == '__main__':
    main()
