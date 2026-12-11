"""Put the blends back on a sharp solid with OpenCascade, feature by feature in the given order, and record each
feature's edges (points on them, on the solid as it is when the feature is applied) for the blend list.

usage: python -I refillet.py <sharp.step> <surfaces.json> <features.json> <out prefix>

features.json: {"features": [{"id": "F1", "type": "fillet", "radius": 2.0, "pairs": [[4, 5], [4, 24]],
                 "near": [[x, y, z], ...] (optional: keep edges within "reach" mm of one of these points),
                 "reach": 3.0, "note": "..."},
                {"id": "F5", "type": "chamfer", "distances": [0.4, 0.4], "pairs": [[9, 18]], "face_of": 9}, ...]}
A pair names two design surfaces (indices in surfaces.json); every edge of the current solid between faces on
those surfaces is taken. Faces made by earlier blends lie on no design surface.
Writes <prefix>-occ.step, <prefix>-steps.json (per feature: edges as points, outcome, faces, volume).
"""
from __future__ import annotations

import json
import sys
import time

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE

HERE = __file__.replace('\\', '/').rsplit('/', 1)[0]
sys.path.insert(0, HERE)
import frlib as fl  # noqa: E402
import geom  # noqa: E402
from blendfind import load_surfaces  # noqa: E402
from blendfit import face_surface_index  # noqa: E402


N_SOLIDS = 1
PARAMS = None        # BRepFilletAPI_MakeFillet.SetParams(Tang, Tesp, T2d, TApp3d, TolApp2d, Fleche)


def edge_points(edge, n=3):
    c = BRepAdaptor_Curve(edge)
    a, b = c.FirstParameter(), c.LastParameter()
    return [fl.xyz(c.Value(a + (b - a) * t)).tolist() for t in np.linspace(0.0, 1.0, n + 2)[1:-1]]


def edge_length(edge):
    from OCP.GCPnts import GCPnts_AbscissaPoint
    return GCPnts_AbscissaPoint.Length_s(BRepAdaptor_Curve(edge))


def find_edges(shape, surfs, pairs, near=None, reach=3.0):
    faces = fl.items(shape, TopAbs_FACE)
    fsurf = [face_surface_index(f, surfs)[0] for f in faces]
    fmap = fl.mapped(shape, TopAbs_FACE)
    anc = fl.edge_face_map(shape)
    wanted = {tuple(sorted(p)) for p in pairs}
    found = []
    for i in range(1, anc.Extent() + 1):
        fs = fl.list_items(anc.FindFromIndex(i))
        if len(fs) != 2:
            continue
        e = fl.TopoDS.Edge_s(anc.FindKey(i))
        if BRep_Tool.Degenerated_s(e):
            continue
        ia, ib = fmap.FindIndex(fs[0]) - 1, fmap.FindIndex(fs[1]) - 1
        if ia == ib:
            continue
        key = tuple(sorted((fsurf[ia], fsurf[ib])))
        if key not in wanted:
            continue
        pts = edge_points(e, 5)
        if near is not None:
            d = min(np.linalg.norm(np.asarray(pts) - np.asarray(q), axis=1).min() for q in near)
            if d > reach:
                continue
        found.append({'edge': e, 'pair': list(key), 'faces': [ia, ib], 'points': edge_points(e, 3),
                      'length': edge_length(e), 'face_shapes': [fl.TopoDS.Face_s(fs[0]), fl.TopoDS.Face_s(fs[1])]})
    return found, fsurf


def build(shape, feature, edges, fsurf):
    """one OpenCascade fillet or chamfer on the given edges: (shape or None, chain of blended edges, outcome)."""
    try:
        if feature['type'] == 'fillet':
            maker = BRepFilletAPI_MakeFillet(shape)
            if PARAMS:
                maker.SetParams(*PARAMS)
            for e in edges:
                maker.Add(float(feature['radius']), e['edge'])
        elif feature['type'] == 'chamfer':
            maker = BRepFilletAPI_MakeChamfer(shape)
            d1, d2 = feature['distances']
            first_of = {tuple(sorted(p)): p[0] for p in feature['pairs']}
            for e in edges:
                want = feature.get('face_of')
                if want is None:
                    want = first_of.get(tuple(sorted(e['pair'])), e['pair'][0])
                k = 0 if fsurf[e['faces'][0]] == want else 1
                e['first_on'] = int(fsurf[e['faces'][k]])
                maker.Add(float(d1), float(d2), e['edge'], e['face_shapes'][k])
        else:
            return None, None, 'unknown type'
        maker.Build()
        ok = maker.IsDone()
    except Exception as error:     # noqa: BLE001
        return None, None, 'raised %s: %s' % (type(error).__name__, error)
    if not ok:
        info = ''
        try:
            if feature['type'] == 'fillet':
                info = 'contours %d, faulty contours %d, faulty vertices %d' % (
                    maker.NbContours(), maker.NbFaultyContours(), maker.NbFaultyVertices())
                pts = [fl.xyz(BRep_Tool.Pnt_s(maker.FaultyVertex(k))).round(4).tolist()
                       for k in range(1, maker.NbFaultyVertices() + 1)]
                if pts:
                    info += ' at %s' % pts
        except Exception:      # noqa: BLE001
            pass
        return None, None, 'failed ' + info
    result = maker.Shape()
    facts = fl.check(result)
    if not facts['valid'] or facts['solids'] != N_SOLIDS:
        return None, None, 'built but invalid/not %d solid(s)' % N_SOLIDS
    fmap = fl.mapped(shape, TopAbs_FACE)
    anc = fl.edge_face_map(shape)
    chain = []
    for ci in range(1, maker.NbContours() + 1):
        for ej in range(1, maker.NbEdges(ci) + 1):
            ce = maker.Edge(ci, ej)
            k = anc.FindIndex(ce)
            fs = fl.list_items(anc.FindFromIndex(k)) if k else []
            pair = sorted(fsurf[fmap.FindIndex(f) - 1] for f in fs) if len(fs) == 2 else []
            first_on = next((s.get('first_on') for s in edges if ce.IsSame(s['edge'])), None)
            chain.append({'edge': ce, 'pair': pair, 'contour': ci, 'points': edge_points(ce, 3),
                          'length': edge_length(ce), 'seed': any(ce.IsSame(s['edge']) for s in edges),
                          'first_on': first_on})
    return result, chain, 'ok'


def apply(shape, surfs, feature):
    """the feature on all its edges at once; if the kernel refuses, edge by edge (each with its own tangent chain),
    keeping every edge that builds."""
    edges, fsurf = find_edges(shape, surfs, feature['pairs'], feature.get('near'), feature.get('reach', 3.0))
    if not edges:
        return None, edges, 'no edges found'
    result, chain, outcome = build(shape, feature, edges, fsurf)
    if result is not None:
        return result, chain, outcome
    current, done_chain, failed = shape, [], 0
    for seed in edges:
        cand, fsurf2 = find_edges(current, surfs, [seed['pair']], [seed['points'][1]], 0.02)
        if not cand:
            continue                      # taken by an earlier edge's tangent chain
        r, ch, out = build(current, feature, cand[:1], fsurf2)
        if r is None:
            failed += 1
            continue
        current = r
        done_chain += ch
    if not done_chain:
        return None, edges, outcome + '; edge by edge: none built'
    return current, done_chain, 'ok edge by edge (%d of %d seeds failed; all at once: %s)' % (failed, len(edges), outcome)


def main():
    global PARAMS
    args = [a for a in sys.argv[1:] if not a.startswith('--params=')]
    for a in sys.argv[1:]:
        if a.startswith('--params='):
            PARAMS = [float(x) for x in a.split('=', 1)[1].split(',')]
    sharp_step, surf_json, feat_json, prefix = args[0:4]
    surfs = load_surfaces(surf_json)
    spec = json.load(open(feat_json))
    shape = fl.read_step(sharp_step)
    solids = fl.items(shape, fl.TopAbs_SOLID)
    shape = solids[0] if len(solids) == 1 else shape
    global N_SOLIDS
    N_SOLIDS = max(1, len(solids))
    log = []
    t0 = time.perf_counter()
    for feature in spec['features']:
        if feature.get('skip'):
            continue
        t = time.perf_counter()
        result, edges, outcome = apply(shape, surfs, feature)
        row = {'id': feature['id'], 'type': feature['type'], 'radius': feature.get('radius'),
               'distances': feature.get('distances'), 'pairs': feature['pairs'], 'outcome': outcome,
               'edges': [{'pair': e['pair'], 'points': e['points'], 'length': e['length'],
                          'contour': e.get('contour'), 'seed': e.get('seed', True), 'first_on': e.get('first_on')}
                         for e in edges],
               'seconds': time.perf_counter() - t}
        if result is not None:
            facts = fl.check(result)
            row.update(facts)
            if not facts['valid'] or facts['solids'] != N_SOLIDS:
                row['outcome'] = 'built but invalid/not one solid: %s' % facts
                result = None
        if result is not None:
            shape = result
        fl.log('%-4s %-7s %-12s %2d edges: %s %s' % (
            feature['id'], feature['type'], feature.get('radius') or feature.get('distances'), len(edges),
            row['outcome'], '' if result is None else 'faces %d volume %.4f' % (row['faces'], row['volume'])))
        log.append(row)
    facts = fl.check(shape)
    fl.log('final: %s (%.1f s)' % (facts, time.perf_counter() - t0))
    fl.write_step(shape, prefix + '-occ.step', spec.get('name', 'part'))
    json.dump(fl.jsonable({'features': log, 'final': facts}), open(prefix + '-steps.json', 'w'), indent=1)


if __name__ == '__main__':
    main()
