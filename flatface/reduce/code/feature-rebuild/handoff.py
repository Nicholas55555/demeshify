"""Files for the Fusion check: the face list of a STEP (kind, area, a point on the face, surface parameters, which
blend feature made it) and the blend list (features in order, each edge as points on it on the solid as it is
when the feature is applied, type, radius or distances, measurements from the STL).

usage: python -I handoff.py faces <step> <out.json> [<steps.json> <sharp.step>]
       python -I handoff.py blends <features.json> <steps.json> <blendfit.json> <surfaces.json> <sharp.step> <out.json>
"""
from __future__ import annotations

import json
import sys

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepTools import BRepTools
from OCP.gp import gp_Pnt2d
from OCP.TopAbs import TopAbs_FACE, TopAbs_IN

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
import frlib as fl  # noqa: E402
import geom  # noqa: E402


def point_on_face(face):
    s = BRepAdaptor_Surface(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    best = None
    for fu in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8, 0.1, 0.9, 0.05, 0.95):
        for fv in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8, 0.1, 0.9, 0.05, 0.95):
            u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
            if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                return fl.xyz(s.Value(u, v))
    return None


def face_rows(shape):
    rows = []
    for i, f in enumerate(fl.items(shape, TopAbs_FACE)):
        info = fl.surface_info(f)
        area, centre = fl.face_area(f)
        p = point_on_face(f)
        row = {'index': i, 'kind': info['kind'], 'area_mm2': round(area, 6),
               'point_mm': None if p is None else [round(float(x), 6) for x in p]}
        for k in ('radius', 'major', 'minor'):
            if k in info:
                row[k] = round(float(info[k]), 6)
        if info['kind'] == 'plane':
            row['normal'] = [round(float(x), 6) for x in info['normal']]
            row['offset'] = round(float(info['offset']), 6)
        if 'axis' in info:
            row['axis'] = [round(float(x), 6) for x in info['axis']]
        if info['kind'] == 'cone':
            row['half_angle_deg'] = round(float(np.degrees(info['half_angle'])), 6)
            row['apex'] = [round(float(x), 6) for x in info['apex']]
        rows.append(row)
    return rows


def main():
    mode = sys.argv[1]
    if mode == 'faces':
        step, out = sys.argv[2], sys.argv[3]
        shape = fl.read_step(step)
        rows = face_rows(shape)
        if len(sys.argv) > 5:          # mark faces that are not on any face of the sharp solid: the blends
            sharp = fl.read_step(sys.argv[5])
            sharp_rows = face_rows(sharp)
            from blendfind import load_surfaces  # noqa
            sharp_faces = fl.items(sharp, TopAbs_FACE)
            from OCP.BRepExtrema import BRepExtrema_DistShapeShape
            from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
            from OCP.gp import gp_Pnt
            solid = fl.items(sharp, fl.TopAbs_SHELL)[0]
            for r in rows:
                if r['point_mm'] is None:
                    continue
                v = BRepBuilderAPI_MakeVertex(gp_Pnt(*r['point_mm'])).Vertex()
                r['on_sharp_solid'] = bool(BRepExtrema_DistShapeShape(v, solid).Value() < 1e-6)
        json.dump({'step': step, 'sha256': fl.sha256(step), 'faces': rows}, open(out, 'w'), indent=1)
        print('faces', len(rows), '->', out)
        return
    if mode == 'blends':
        feat_json, steps_json, fit_json, surf_json, sharp_step, out = sys.argv[2:8]
        spec = json.load(open(feat_json))
        steps = {s['id']: s for s in json.load(open(steps_json))['features']}
        fit = json.load(open(fit_json))
        surfs = json.load(open(surf_json))
        names = [s['described'] for s in surfs]
        blends = []
        order = 0
        for f in spec['features']:
            st = steps.get(f['id'])
            if st is None:
                continue
            order += 1
            pairs = {tuple(sorted(p)) for p in f['pairs']}
            measured = []
            for e in fit.get('edges', []):
                if 'radius_fit' in e and tuple(sorted(e.get('pair', e['surfaces']))) in pairs | {tuple(sorted(e['surfaces']))} \
                        and tuple(sorted(e['surfaces'])) in pairs:
                    measured.append({'radius_fit': round(e['radius_fit'], 5), 'rms_um': round(1000 * e['fit_rms'], 3),
                                     'max_um': round(1000 * e['fit_max'], 3), 'stl_vertices': e.get('fit_n'),
                                     'edge_length': round(e['length'], 3)})
            row = {'order': order, 'id': f['id'], 'type': f['type'], 'note': f.get('note', ''),
                   'outcome_in_opencascade': st['outcome'],
                   'tangent_chain': False,
                   'edges': [{'points_mm': [[round(x, 6) for x in p] for p in e['points']],
                              'length_mm': round(e['length'], 4),
                              'chain': e.get('contour'),
                              **({'first_distance_on': names[e['first_on']]} if e.get('first_on') is not None
                                 and e['first_on'] >= 0 else {}),
                              'between': [names[e['pair'][0]] if e['pair'][0] >= 0 else 'a blend face',
                                          names[e['pair'][1]] if e['pair'][1] >= 0 else 'a blend face']}
                             for e in st['edges']],
                   'measured_from_stl': measured}
            if f['type'] == 'fillet':
                row['radius_mm'] = f['radius']
            else:
                row['distances_mm'] = f['distances']
                row['first_distance_on'] = 'per edge (first_distance_on)' if f.get('face_of') is None else names[f['face_of']]
                row['chamfer_kind'] = 'equal distance' if f['distances'][0] == f['distances'][1] else 'two distances'
            blends.append(row)
        doc = {'part': spec.get('name'), 'units': 'mm', 'sharp_step': sharp_step, 'sharp_sha256': fl.sha256(sharp_step),
               'how_to_use': 'Import the sharp STEP, then add the blends in "order": for each, pick EVERY edge listed '
                             '(3 points along each edge, on the solid as it is just before that blend; pick by the '
                             'middle point) and make a fillet of radius_mm or a chamfer of distances_mm (first '
                             'distance on first_distance_on), with tangent chain as given by "tangent_chain". The '
                             'lists are complete: they hold every edge OpenCascade blended, its tangent chains '
                             'included ("chain" numbers the contours), so tangent chain should stay off.',
               'blends': blends}
        json.dump(doc, open(out, 'w'), indent=1)
        print('blends', len(blends), '->', out)


if __name__ == '__main__':
    main()
