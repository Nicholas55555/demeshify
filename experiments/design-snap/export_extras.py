"""What the feature-rebuild route asked for, per part, from the full design file (export_design.py):

1. <part>-planes.json: the flat faces of at least 5 mm2 that v0.5.16 left as triangles (no planar face of its STEP
   behind most of their area), with their snapped values. Each is flagged `facet_of_curved` when it shares an edge
   (2+ vertices) with another flat face at under 25 degrees, and names the strip cylinder it belongs to, if any.
2. Strip cylinders: coarse cylinders drawn as flat strips. Flat faces that meet along an edge at a small angle (under
   STRIP_STEP_DEG, so a hexagon's 60 degrees never chains) about one axis, three or more, whose vertices all lie on one
   circle about that axis (within STRIP_FIT_MM).
3. <part>-design-lite.json: the curved surfaces recognition found that are reliable, have at least 10 vertices and
   5 mm2, plus the strip cylinders (source 'flat strips').

usage: python -I export_extras.py <engine folder> <stl> <design.json> <v0.5.16 step> <scripts dir> <out folder>
"""
import json
import math
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

os.environ.setdefault('FLATFACE_DESIGN_AXES', '1')
engine, stl, design_path, v0516, scripts, out = sys.argv[1:7]
sys.path.insert(0, engine)
sys.path.insert(0, scripts)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import pack_diag  # noqa: E402
from gather import prepare  # noqa: E402
from OCP.Bnd import Bnd_Box  # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Surface  # noqa: E402
from OCP.BRepBndLib import BRepBndLib  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex  # noqa: E402
from OCP.BRepExtrema import BRepExtrema_DistShapeShape  # noqa: E402
from OCP.GeomAbs import GeomAbs_Plane  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402
from OCP.TopAbs import TopAbs_EDGE  # noqa: E402
from OCP.TopExp import TopExp  # noqa: E402
from OCP.TopTools import TopTools_IndexedMapOfShape  # noqa: E402

MIN_AREA = 5.0                 # mm2: smaller flat faces and curved surfaces are left out
MIN_VERTICES = 10              # curved surfaces with fewer vertices are left out
FACET_DEG = 25.0               # a flat face meeting another along an edge at under this is a facet of a curved surface
COVERED = 0.5                  # a flat face with this share of its area on a v0.5.16 planar face is not listed
STRIP_STEP_DEG = 12.0          # strips of a coarse cylinder meet at under this (and over STRIP_MIN_DEG)
STRIP_MIN_DEG = 0.2
STRIP_AXIS_DEG = 0.5           # the edges of one strip cylinder are parallel within this
STRIP_FIT_MM = 0.002           # every vertex of the strips lies this close to the cylinder
STRIP_MIN_FACES = 3
ROUND_MM = 0.005               # radius grid, used when every vertex stays within STRIP_FIT_MM
SAMPLES = 40                   # triangles sampled per flat face for the coverage test

started = time.perf_counter()
design = json.loads(Path(design_path).read_text(encoding='utf-8'))
part_name = design['part']
data = prepare(engine, stl)
mesh, groups = data['mesh'], data['groups']
points = np.asarray(mesh.vertices, dtype=float)
faces = np.asarray(mesh.faces)
areas = np.asarray(mesh.area_faces, dtype=float)

planes = [s for s in design['surfaces'] if s['kind'] == 'plane']
triangles = {}
corners = {}
for s in planes:
    ids = np.unique(np.concatenate([np.asarray(groups[i].face_ids, dtype=int) for i in s['flat_groups']]))
    triangles[s['name']] = ids
    corners[s['name']] = set(np.unique(faces[ids]).tolist())
normal_of = {s['name']: np.asarray(s['snapped']['normal'], dtype=float) for s in planes}

# flat faces meeting along an edge, and at what angle
users = defaultdict(list)
for s in planes:
    for v in corners[s['name']]:
        users[v].append(s['name'])
shared = defaultdict(list)
for v, names in users.items():
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            shared[(names[i], names[j])].append(v)
bends = defaultdict(list)                       # name -> [(other, angle_deg, shared vertices)]
for (a, b), vs in shared.items():
    if len(vs) < 2:
        continue
    angle = math.degrees(math.acos(min(1.0, abs(float(normal_of[a] @ normal_of[b])))))
    bends[a].append((b, angle, vs))
    bends[b].append((a, angle, vs))

# strip cylinders: coarse cylinders drawn as flat strips. For each candidate axis (the world axes and the axes of the
# recognised cylinders), the triangles whose normals are square to it are joined across bends under STRIP_STEP_DEG.
# Two neighbouring triangles that bend give a circle about the axis; every connected triangle whose three vertices lie on
# it joins. A strip cylinder needs STRIP_MIN_FACES triangles and its vertices within STRIP_FIT_MM of one circle.
# Triangles a recognised surface holds are its own; a hexagon's faces (60 degrees apart) never join.
normals = np.asarray(mesh.face_normals, dtype=float)
across = np.asarray(data['across'])
held = np.zeros(len(faces), dtype=bool)
recognised = [s for s in design['surfaces'] if s['kind'] != 'plane' and s.get('source') == 'recognition']
for s in design['surfaces']:                    # every curved surface of the file keeps its triangles, blends too
    if s['kind'] != 'plane':
        held[np.asarray(s.get('triangles', []), dtype=int)] = True
plane_at = np.full(len(faces), -1)
plane_names = [s['name'] for s in planes]
for index, s in enumerate(planes):
    plane_at[triangles[s['name']]] = index
recognised_cylinders = [s for s in recognised if s['kind'] == 'cylinder']
candidates_axes = [np.eye(3)[k] for k in range(3)]
for c in recognised_cylinders:
    a = np.asarray(c['snapped']['axis'], dtype=float)
    a = a / np.linalg.norm(a)
    if all(abs(float(a @ b)) < math.cos(math.radians(0.05)) for b in candidates_axes):
        candidates_axes.append(a)
one = np.repeat(np.arange(len(faces)), 3)
two = across.ravel()
keep = (two >= 0) & (one < two)
one, two = one[keep], two[keep]
bend_all = np.degrees(np.arccos(np.clip(np.abs(np.einsum('ij,ij->i', normals[one], normals[two])), 0.0, 1.0)))
used = held.copy()
found_cylinders = []                            # (axis, triangle ids)


def frame_of(axis):
    first = np.cross(axis, [1.0, 0, 0] if abs(axis[0]) < 0.9 else [0, 1.0, 0])
    first /= np.linalg.norm(first)
    return first, np.cross(axis, first)


def circle_of(xy):
    A = np.column_stack((2 * xy, np.ones(len(xy))))
    sol, *_ = np.linalg.lstsq(A, (xy ** 2).sum(axis=1), rcond=None)
    centre = sol[:2]
    radius = float(math.sqrt(max(sol[2] + centre @ centre, 0.0)))
    for _ in range(4):                          # Gauss-Newton on the geometric distances
        d = xy - centre
        r = np.linalg.norm(d, axis=1)
        if np.any(r < 1e-12):
            break
        J = np.column_stack((-d / r[:, None], -np.ones(len(r))))
        delta, *_ = np.linalg.lstsq(J, -(r - radius), rcond=None)
        centre, radius = centre + delta[:2], radius + float(delta[2])
    return centre, radius


for axis in candidates_axes:
    first, second = frame_of(axis)
    flat = np.column_stack((points @ first, points @ second))
    side = ~used & (np.abs(normals @ axis) < math.sin(math.radians(0.5)))
    pairs = side[one] & side[two] & (bend_all < STRIP_STEP_DEG)
    neighbours = defaultdict(list)
    for a, b in zip(one[pairs].tolist(), two[pairs].tolist()):
        neighbours[a].append(b)
        neighbours[b].append(a)
    seeds = [(a, b) for a, b, bend in zip(one[pairs].tolist(), two[pairs].tolist(), bend_all[pairs].tolist())
             if bend > 0.05]
    seeds.sort(key=lambda pair: -float(areas[pair[0]] + areas[pair[1]]))
    for a, b in seeds:
        if used[a] or used[b]:
            continue
        xy = np.unique(np.round(flat[np.unique(faces[[a, b]])], 9), axis=0)
        if len(xy) < 3:
            continue
        centre, radius = circle_of(xy)
        if not 0.05 < radius < 2000 or np.abs(np.linalg.norm(xy - centre, axis=1) - radius).max() > STRIP_FIT_MM:
            continue
        region, queue, seen = [], [a, b], {a, b}
        while queue:
            t = queue.pop()
            off = np.abs(np.linalg.norm(flat[faces[t]] - centre, axis=1) - radius)
            if off.max() > STRIP_FIT_MM:
                continue
            region.append(t)
            for n in neighbours[t]:
                if n not in seen and not used[n]:
                    seen.add(n)
                    queue.append(n)
        if len(region) < STRIP_MIN_FACES:
            continue
        ids = np.array(sorted(region))
        vs = np.unique(faces[ids])
        centre, radius = circle_of(flat[vs])
        off = np.abs(np.linalg.norm(flat[vs] - centre, axis=1) - radius)
        if off.max() > STRIP_FIT_MM:
            continue
        around = np.sort(np.mod(np.degrees(np.arctan2(*(flat[vs] - centre).T[::-1])), 360.0))
        span = float(360.0 - np.diff(np.concatenate([around, [around[0] + 360.0]])).max())
        if span < 1.0:
            continue                            # the vertices hardly turn about the axis: a flat face, not a cylinder
        used[ids] = True
        found_cylinders.append((axis, ids, (first, second), centre, radius, off, span))

strips, rejected = [], []
for axis, ids, (first, second), centre, radius, off, span in found_cylinders:
    vs = np.unique(faces[ids])
    xy = np.column_stack((points[vs] @ first, points[vs] @ second))
    rounded = round(radius / ROUND_MM) * ROUND_MM
    off_round = np.abs(np.linalg.norm(xy - centre, axis=1) - rounded)
    radius_snapped = rounded if off_round.max() <= STRIP_FIT_MM else radius
    point = centre[0] * first + centre[1] * second
    coaxial = []
    for c in recognised_cylinders:
        ca = np.asarray(c['snapped']['axis'], dtype=float)
        if math.degrees(math.acos(min(1.0, abs(float(ca @ axis))))) > 0.05:
            continue
        offset = np.asarray(c['snapped']['point_on_axis'], dtype=float) - point
        if float(np.linalg.norm(offset - (offset @ axis) * axis)) <= 0.003:
            coaxial.append({'name': c['name'], 'radius': c['snapped']['radius']})
    if any(abs(c['radius'] - radius) <= STRIP_FIT_MM for c in coaxial):
        rejected.append({'triangles': int(len(ids)), 'why': 'a recognised cylinder is the same surface',
                         'radius': radius, 'coaxial_with': coaxial})
        continue
    bends_in = sorted(round(float(x), 3) for x in bend_all[np.isin(one, ids) & np.isin(two, ids)] if x > 0.05)
    arc_points = int(len(np.unique(np.round(xy, 6), axis=0)))
    inside = set(ids.tolist())
    tangent = set()                             # flat faces the strips run into at a small bend: a round's ends
    for t_ in ids.tolist():
        for n_ in across[t_].tolist():
            if n_ not in inside and plane_at[n_] >= 0:
                if math.degrees(math.acos(min(1.0, abs(float(normals[t_] @ normals[n_]))))) < STRIP_STEP_DEG:
                    tangent.add(plane_names[plane_at[n_]])
    p = points[vs]
    strips.append({'name': f'strip{len(strips)}', 'kind': 'cylinder', 'source': 'flat strips',
                   'snapped': {'kind': 'cylinder', 'axis': axis.tolist(), 'point_on_axis': point.tolist(),
                               'radius': radius_snapped},
                   'radius_fitted': radius, 'angle_span_deg': round(span, 3), 'largest_bend_deg': max(bends_in, default=0.0),
                   'arc_points': arc_points, 'tangent_planes': sorted(tangent),
                   'looks_like': 'round' if len(tangent) >= 2 else 'tangent on one side' if tangent else 'wall',
                   'triangles': int(len(ids)), 'vertices': int(len(vs)), 'area_mm2': round(float(areas[ids].sum()), 4),
                   'centroid': [round(float(x), 4) for x in p.mean(axis=0)],
                   'bbox': [p.min(axis=0).round(4).tolist(), p.max(axis=0).round(4).tolist()],
                   'largest_vertex_distance_mm': {'fitted': float(off.max()), 'snapped': float(
                       off_round.max() if radius_snapped == rounded else off.max())},
                   'coaxial_with': coaxial, 'reliable': True, '_ids': ids})
strip_of = {}
for s in strips:
    mine = set(s.pop('_ids').tolist())
    for plane in planes:
        if mine & set(triangles[plane['name']].tolist()):
            strip_of[plane['name']] = s['name']

# which flat faces v0.5.16 drew as flat faces (not as lone triangles)
v0516_part = pack_diag.Part(v0516)
count = v0516_part.faces.Size()
boxes = []
for i in range(1, count + 1):
    box = Bnd_Box()
    BRepBndLib.Add_s(v0516_part.face(i), box, False)
    boxes.append(box.Get() if not box.IsVoid() else (np.inf,) * 3 + (-np.inf,) * 3)
boxes = np.asarray(boxes, dtype=float)
low, high = boxes[:, :3] - 1e-3, boxes[:, 3:] + 1e-3
plane_normal, edge_count = {}, {}


def face_info(i):
    if i not in plane_normal:
        surface = BRepAdaptor_Surface(v0516_part.face(i))
        if surface.GetType() == GeomAbs_Plane:
            direction = surface.Plane().Axis().Direction()
            plane_normal[i] = np.array([direction.X(), direction.Y(), direction.Z()])
        else:
            plane_normal[i] = None
        edges = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(v0516_part.face(i), TopAbs_EDGE, edges)
        edge_count[i] = edges.Size()
    return plane_normal[i], edge_count[i]


def v0516_face_at(point):
    inside = np.nonzero(np.all((low <= point) & (point <= high), axis=1))[0]
    vertex = BRepBuilderAPI_MakeVertex(gp_Pnt(*point.tolist())).Vertex()
    best = (np.inf, None)
    for index in inside:
        d = BRepExtrema_DistShapeShape(vertex, v0516_part.face(int(index) + 1)).Value()
        if d < best[0]:
            best = (d, int(index) + 1)
    return best


listed = []
for s in planes:
    if s['area_mm2'] < MIN_AREA:
        continue
    ids = triangles[s['name']]
    pick = ids[np.linspace(0, len(ids) - 1, min(SAMPLES, len(ids))).astype(int)]
    covered = total = 0.0
    for t in pick:
        centre = points[faces[t]].mean(axis=0)
        d, j = v0516_face_at(centre)
        total += areas[t]
        if j is None or d > 1e-3:
            continue
        normal, edges = face_info(j)
        if normal is None or abs(float(normal @ normal_of[s['name']])) < math.cos(math.radians(1.0)):
            continue
        if edges <= 3 and v0516_part.area(j) < 1.5 * areas[t]:
            continue                            # a lone triangle: a facet
        covered += areas[t]
    share = covered / total if total else 0.0
    if share >= COVERED:
        continue
    bent = sorted({(b, round(angle, 3)) for b, angle, _ in bends.get(s['name'], []) if 0.05 < angle < FACET_DEG},
                  key=lambda x: x[1])
    listed.append({'name': s['name'], 'snapped': s['snapped'], 'recognised': s['recognised'],
                   'area_mm2': s['area_mm2'], 'vertices': s['vertices'], 'centroid': s['centroid'], 'bbox': s['bbox'],
                   'direction': s['direction'], 'covered_by_v0516_planar_faces': round(share, 3),
                   'facet_of_curved': bool(bent), 'bent_neighbours': [{'name': b, 'angle_deg': a} for b, a in bent],
                   'strip_cylinder': strip_of.get(s['name'])})

Path(out).mkdir(parents=True, exist_ok=True)
Path(out, f'{part_name}-planes.json').write_text(json.dumps({
    'format': 'design-snap planes for the feature-rebuild route, version 1', 'part': part_name,
    'units': design['units'], 'from': Path(design_path).name, 'v0516_step': Path(v0516).name,
    'rules': {'min_area_mm2': MIN_AREA, 'listed_when_v0516_planar_share_below': COVERED,
              'facet_of_curved_below_deg': FACET_DEG},
    'planes': listed}, indent=1), encoding='utf-8')

big = [s for s in strips if s['area_mm2'] >= MIN_AREA and s['vertices'] >= MIN_VERTICES]
curved = [s for s in design['surfaces'] if s['kind'] != 'plane' and s.get('source') == 'recognition']
names = {s['name'] for s in curved}
keep = ('name', 'kind', 'snapped', 'recognised', 'changed', 'direction', 'vertices', 'area_mm2', 'centroid', 'bbox',
        'largest_vertex_distance_mm', 'spread_mm', 'moved_mm')
lite = []
dropped = {'unreliable': 0, 'small': 0}
for s in curved:
    if not (s['direction'] or s['relations']):
        dropped['unreliable'] += 1
        continue
    if s['vertices'] < MIN_VERTICES or s['area_mm2'] < MIN_AREA:
        dropped['small'] += 1
        continue
    record = {key: s[key] for key in keep if key in s}
    record['relations'] = [r for r in s['relations'] if all(n in names for n in r['with'])]
    record['source'] = 'recognition'
    lite.append(record)
kept = {r['name'] for r in lite}
for record in lite:
    record['relations'] = [r for r in record['relations'] if all(n in kept for n in r['with'])]
Path(out, f'{part_name}-design-lite.json').write_text(json.dumps({
    'format': 'design-snap lite part file, version 2', 'part': part_name, 'units': design['units'],
    'pass': design['pass'], 'from': Path(design_path).name,
    'rules': {'recognised_curved': 'reliable only (a direction snap or a relation), at least %d vertices and %g mm2'
                                   % (MIN_VERTICES, MIN_AREA),
              'strip_cylinders': 'triangles square to a world axis or a recognised cylinder axis, joined across bends '
                                 'under %g degrees, %d or more, every vertex within %g mm of one circle; at least %d '
                                 'vertices and %g mm2' % (STRIP_STEP_DEG, STRIP_MIN_FACES, STRIP_FIT_MM, MIN_VERTICES,
                                                          MIN_AREA)},
    'left_out': {**dropped, 'flat_faces': len(planes),
                 'blend_search_surfaces': sum(1 for s in design['surfaces']
                                              if s['kind'] != 'plane' and s.get('source') == 'blend search')},
    'surfaces': lite + big, 'strip_cylinders_left_out_small': len(strips) - len(big),
    'strips_rejected': rejected}, indent=1), encoding='utf-8')
print(f'{part_name}: {len(lite)} curved + {len(strips)} strip cylinders '
      f'({", ".join("R %.4f %.1f mm2 %.1f deg" % (s["snapped"]["radius"], s["area_mm2"], s["angle_span_deg"]) for s in big)}; '
      f'{len(strips) - len(big)} smaller), '
      f'{len(listed)} planes listed ({sum(1 for p in listed if p["facet_of_curved"])} facets of curved), '
      f'{len(rejected)} strip chains rejected, {time.perf_counter() - started:.0f} s')
