"""Write one part's design file for the feature-rebuild route: every surface the engine's first tier works with
(recognised, and named by the blend search), with its values as recognised and as snapped by the full design-snap
pass (tangencies included), its relations, and the relations refused with why.

usage: python -I export_design.py <engine folder> <stl> <out.json> [--part NAME]
Run with FLATFACE_DESIGN_TANGENT_FIT=0 and FLATFACE_DESIGN_AXES=1 for the full snap (this script sets both if
they are not set).
"""
import argparse
import json
import math
import os
import sys
import time

os.environ.setdefault('FLATFACE_DESIGN_TANGENT_FIT', '0')
os.environ.setdefault('FLATFACE_DESIGN_AXES', '1')        # flat-face families on exact world axes (keep mode's
                                                          # engine output leaves them off since round 4)

parser = argparse.ArgumentParser()
parser.add_argument('engine')
parser.add_argument('stl')
parser.add_argument('out')
parser.add_argument('--part')
args = parser.parse_args()
sys.path.insert(0, args.engine)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

from gather import prepare  # noqa: E402
from flatface import design_snap  # noqa: E402

FORMAT = 'design-snap part file, version 1'


def values(surface):
    """A surface's values in plain terms (mm, unit vectors, degrees)."""
    out = {'kind': surface.kind}
    if surface.kind == 'plane':
        out.update(normal=surface.axis.tolist(), level=surface.level)
    elif surface.kind == 'sphere':
        out.update(centre=surface.point.tolist(), radius=surface.radius)
    elif surface.kind == 'cylinder':
        point = surface.point - float(surface.point @ surface.axis) * surface.axis
        out.update(axis=surface.axis.tolist(), point_on_axis=point.tolist(), radius=surface.radius)
    elif surface.kind == 'cone':
        out.update(axis_towards_wide_end=surface.axis.tolist(), apex=surface.point.tolist(),
                   half_angle_deg=math.degrees(surface.angle))
    else:
        out.update(axis=surface.axis.tolist(), centre=surface.point.tolist(), major=surface.major, minor=surface.radius)
    return out


started = time.perf_counter()
data = prepare(args.engine, args.stl)
mesh, candidates = data['mesh'], data['candidates']
vertices = np.asarray(mesh.vertices, dtype=float)
faces = np.asarray(mesh.faces)
recognised = {id(s) for s in list(data['found']['cylinders']) + list(data['found']['revolved'])}
surfaces = design_snap.from_engine(mesh, data['groups'], data['planes'], candidates)
prepared = time.perf_counter() - started
was = {s.name: values(s) for s in surfaces}
before = {s.name: design_snap._stats(s, vertices[s.ids]) for s in surfaces}
_, report = design_snap.snap(surfaces, vertices)

# the triangles of each curved surface: every patch of its surface object
triangles = {}
for kind, obj, ids in candidates:
    if kind in ('cylinder', 'cone', 'torus', 'sphere'):
        triangles.setdefault(id(obj), []).append(np.asarray(ids, dtype=int))
partners = {}
for entry in report['relations']:
    if entry.get('kept') and entry['relation'] != 'direction':
        for name in entry['surfaces']:
            partners.setdefault(name, []).append({'relation': entry['relation'], 'what': entry['what'],
                                                  'with': [n for n in entry['surfaces'] if n != name]})
records = []
for s in surfaces:
    if s.kind == 'plane' and s.area < design_snap.MIN_PLANE_AREA and s.name not in partners:
        continue                                            # a facet-sized flat group with nothing to say
    after = design_snap._stats(s, vertices[s.ids])
    record = {'name': s.name, 'kind': s.kind, 'snapped': values(s), 'recognised': was[s.name],
              'changed': bool(s.turned or s.relations), 'direction': s.direction_snap,
              'relations': partners.get(s.name, []), 'vertices': int(len(s.ids)), 'area_mm2': round(s.area, 4),
              'centroid': [round(float(x), 4) for x in vertices[s.ids].mean(axis=0)],
              'bbox': [vertices[s.ids].min(axis=0).round(4).tolist(), vertices[s.ids].max(axis=0).round(4).tolist()],
              'largest_vertex_distance_mm': {'recognised': before[s.name][0], 'snapped': after[0]},
              'spread_mm': {'recognised': before[s.name][1], 'snapped': after[1]},
              'moved_mm': getattr(s, 'moved_mm', 0.0)}
    if s.kind == 'plane':
        record['flat_groups'] = [index for _, index in s.refs]
    else:
        obj = s.refs[0]
        record['source'] = 'recognition' if id(obj) in recognised else 'blend search'
        record['triangles'] = sorted(int(t) for t in np.unique(np.concatenate(triangles.get(id(obj), [np.empty(0, int)]))))
    records.append(record)
refused = [{'relation': e['relation'], 'what': e['what'], 'surfaces': e['surfaces'], 'why': e.get('why'),
            'moved_mm': e.get('moved_mm')} for e in report['relations'] if not e.get('kept')]
out = {'format': FORMAT, 'part': args.part or os.path.splitext(os.path.basename(args.stl))[0],
       'stl_vertices': int(len(vertices)), 'stl_triangles': int(len(faces)),
       'units': 'mm; directions are unit vectors; triangles are 0-based indices into the STL as trimesh loads it '
                '(load_mesh: merged vertices, winding made outward)',
       'pass': {'tangencies': 'snapped (FLATFACE_DESIGN_TANGENT_FIT=0)' if not design_snap.TANGENT_FIT else 'held',
                'limit_mm': design_snap.LIMIT_MM, 'relation_tolerance_mm': design_snap.RELATION_MM},
       'summary': report['summary'], 'seconds': {'recognition': round(prepared, 2), 'pass': report['summary']['seconds']},
       'surfaces': records, 'refused': refused}
os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
with open(args.out, 'w', encoding='utf-8') as handle:
    json.dump(out, handle, indent=1, default=float)
curved = sum(1 for r in records if r['kind'] != 'plane')
print(f"{out['part']}: {len(records)} surfaces ({curved} curved), kept {report['summary']['kept']}, "
      f"refused {len(refused)}, recognition {prepared:.1f} s, pass {report['summary']['seconds']} s")
