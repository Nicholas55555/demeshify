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
(opt-in) features.json "retry_failed": true: the seeds that failed are tried again, one at a time, after the last
feature (OpenCascade's edge-by-edge order: a seed that fails beside one blend may build once the others are there).
(opt-in) features.json "retry_failed": {"keep": "two-sided", "new_misses": "net", "stl_max": "part"} with --stl=<stl>:
a seed built on the retry stays only as the corner-solver's two-sided check allows (corner_joints.sides / two_sided
over the faces the build changed, grown by two radii, at least 1 mm; 018 under the plain retry: surface misses
4,505 -> 4,936).
(opt-in) features.json "order_rule": true, with --stl=<stl>: features whose failed seeds build alone on the plain sharp
solid go first as well, and the order that leaves fewer STL vertices over 5 um is kept (the route's order on a tie).
(opt-in) features.json "corner_joints": true, with --stl=<stl>: where all at once and edge by edge leave seeds unbuilt,
the corner-solver's corner_joints module (release/carve-corners, or FEATURE_CORNERS) builds the whole feature from the
solid before it, kept only as one valid solid closer to the STL near the feature than OpenCascade's partial result.
(opt-in) features.json "sign_guard": true: a feature marked "convex" true (false) whose build adds (removes) material
is refused as an invalid build (013's R1 in 1a: r 2 on convex edges, +838.5 mm3, a valid solid).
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
CJ = None       # (opt-in, features.json "corner_joints" with --stl) {'mod': corner_joints, 'v': STL vertices, 'dist': f}
RK = None       # (opt-in, features.json "retry_failed" {"keep": "two-sided"} with --stl) {'mod', 'v', 't', options}


def wrong_way(feature, before, after):
    """(sign_guard) the volume change past 0.01 mm3 + 1e-7 x the volume against the feature's convexity, or None"""
    convex = feature.get('convex')
    if convex is None:
        return None
    dv = float(after) - float(before)
    tol = 0.01 + 1e-7 * abs(float(before))
    if (convex and dv > tol) or (not convex and dv < -tol):
        return dv
    return None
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


def apply(shape, surfs, feature, failed_seeds=None):
    """the feature on all its edges at once; if the kernel refuses, edge by edge (each with its own tangent chain),
    keeping every edge that builds. `failed_seeds` (a list, optional) receives the seeds that failed."""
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
            if failed_seeds is not None:
                failed_seeds.append(seed)
            continue
        current = r
        done_chain += ch
    if CJ is not None and (failed or not done_chain):
        joined = corner_joints_fallback(shape, surfs, feature, edges, current if done_chain else None,
                                        'ok edge by edge (%d of %d seeds failed; all at once: %s)' % (
                                            failed, len(edges), outcome) if done_chain else
                                        outcome + '; edge by edge: none built')
        if joined is not None:
            if failed_seeds is not None:
                del failed_seeds[:]         # the module built the feature: no seed is left failed
            return joined
    if not done_chain:
        return None, edges, outcome + '; edge by edge: none built'
    return current, done_chain, 'ok edge by edge (%d of %d seeds failed; all at once: %s)' % (failed, len(edges), outcome)


def corner_joints_module():
    """release/carve-corners/corner_joints.py (the corner-solver's), or the folder FEATURE_CORNERS names"""
    import importlib
    import os
    d = os.environ.get('FEATURE_CORNERS') or os.path.normpath(os.path.join(HERE, '..', '..', '..', 'carve-corners'))
    if not os.path.exists(os.path.join(d, 'corner_joints.py')):
        raise RuntimeError('"corner_joints" needs corner_joints.py in %s (or FEATURE_CORNERS)' % d)
    if d not in sys.path:
        sys.path.append(d)
    return importlib.import_module('corner_joints')


def corner_joints_fallback(shape, surfs, feature, edges, partial, occ_outcome):
    """(opt-in) the corner-solver's corner_joints on the whole feature, from the solid before it, where OpenCascade
    left seeds unbuilt: (shape, built edges, outcome) when it is one valid solid that lies closer to the STL near the
    feature than OpenCascade's partial result `partial` (or than no blend: None), else None"""
    cj = CJ['mod']
    try:
        # (2026-12-12) the two-sided keep rule: checkpart's two counts inside the chain's cutter reach, the joints
        # (or a smaller set of them, up to 3 rounds) kept only when neither side gets worse by the chosen options
        mod, built, out, facts = cj.apply_kept(shape, feature, [dict(e) for e in edges], surfs, partial, CJ['v'],
                                               CJ['t'], stl_distance=CJ['dist'], new_misses=CJ['new_misses'],
                                               stl_max=CJ['stl_max'])
    except Exception as error:          # noqa: BLE001 - the module is a fallback: OpenCascade's result stands
        fl.log('  corner joints on %s raised %r' % (feature['id'], error))
        return None
    for k_, r_ in enumerate(facts.get('rounds', [])):
        fl.log('    round %d: left out %s, blamed %s, new surface %s, fixed %s, STL over %s -> %s' % (
            k_, r_.get('left out'), r_.get('blamed'), r_.get('new surface misses'), r_.get('surface misses fixed'),
            r_.get('STL over a'), r_.get('STL over b')))
    if mod is None:
        fl.log('  corner joints on %s: %s' % (feature['id'], out))
        return None
    c = fl.check(mod)
    if not c['valid'] or c['solids'] != N_SOLIDS:
        fl.log('  corner joints on %s: not %d valid solid(s)' % (feature['id'], N_SOLIDS))
        return None
    return mod, built, 'corner joints kept (%s): %s' % (occ_outcome, out)


def retry_keep(before, after, feature):
    """(opt-in, retry_failed {"keep": "two-sided"}) whether a seed built on the retry stays: the corner-solver's
    two-sided check (corner_joints.sides / two_sided with its new_misses and stl_max options) over the faces the
    build changed (faces of `after` not in `before`), their box grown by two radii (at least 1 mm): (keep, facts).
    No verdict (an error, no changed face) keeps nothing."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    cj = RK['mod']
    old = fl.mapped(before, TopAbs_FACE)
    box = Bnd_Box()
    n = 0
    for f in fl.items(after, TopAbs_FACE):
        if not old.Contains(f):
            BRepBndLib.Add_s(f, box)
            n += 1
    if not n:
        return False, {'changed faces': 0}
    size = float(feature.get('radius') or max(feature.get('distances') or [0.0]))
    grow = max(1.0, 2.0 * size)
    x0, y0, z0, x1, y1, z1 = box.Get()
    zone = (np.array([x0, y0, z0]) - grow, np.array([x1, y1, z1]) + grow)
    try:
        side_a = cj.sides(before, zone, RK['v'], RK['t'], outside=RK['stl_max'] == 'part')
        side_b = cj.sides(after, zone, RK['v'], RK['t'])
        keep, facts, _, _ = cj.two_sided(side_a, side_b, new_misses=RK['new_misses'], stl_max=RK['stl_max'])
    except Exception as error:      # noqa: BLE001 - the check decides: no verdict, no seed
        return False, {'changed faces': n, 'raised': repr(error)}
    facts['changed faces'] = n
    return bool(keep), facts


def run_features(shape, surfs, spec, features, collect=False):
    """the features in this order, then (features.json "retry_failed") their failed seeds once more after the last
    one: (shape, log rows, {feature id: its failed seeds}). `collect` (the order rule) keeps each feature's failed
    seeds without changing what is built."""
    retry_on = bool(spec.get('retry_failed'))
    sign_on = bool(spec.get('sign_guard'))
    volume = fl.check(shape)['volume'] if sign_on else None
    log, retry, failed_by = [], [], {}
    for feature in features:
        if feature.get('skip'):
            continue
        t = time.perf_counter()
        failed_seeds = [] if (retry_on or collect) else None
        result, edges, outcome = apply(shape, surfs, feature, failed_seeds)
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
            elif sign_on and wrong_way(feature, volume, facts['volume']) is not None:
                row['outcome'] = 'built but the volume moved the wrong way for its %s edges: %+.3f mm3' % (
                    'convex' if feature['convex'] else 'concave', facts['volume'] - volume)
                result = None
        if result is not None:
            shape = result
            if sign_on:
                volume = row['volume']
        if retry_on or collect:
            # a feature that built nowhere: all its edges; else the seeds that failed
            seeds_ = [e for e in edges if e.get('pair')] if result is None else failed_seeds
            if retry_on:
                retry.extend((feature, row, e) for e in seeds_)
            if collect and seeds_:
                failed_by[feature['id']] = list(seeds_)
        fl.log('%-4s %-7s %-12s %2d edges: %s %s' % (
            feature['id'], feature['type'], feature.get('radius') or feature.get('distances'), len(edges),
            row['outcome'], '' if result is None else 'faces %d volume %.4f' % (row['faces'], row['volume'])))
        log.append(row)
    if retry:
        t_ = time.perf_counter()
        built = 0
        for feature, row, seed in retry:
            row['retried'] = row.get('retried', 0) + 1
            cand, fsurf2 = find_edges(shape, surfs, [seed['pair']], [seed['points'][1]], 0.02)
            if not cand:
                continue                  # taken by a chain built since
            r, ch, out = build(shape, feature, cand[:1], fsurf2)
            if r is None:
                continue
            if sign_on:
                v_ = fl.check(r)['volume']
                if wrong_way(feature, volume, v_) is not None:
                    continue
            if RK is not None:
                keep_, f_ = retry_keep(shape, r, feature)
                row.setdefault('retry_checks', []).append(dict(f_, pair=seed['pair'], kept=keep_))
                fl.log('  retry %s seed %s: two-sided %s (%s)' % (
                    feature['id'], seed['pair'], 'kept' if keep_ else 'not kept',
                    ', '.join('%s %s' % kv for kv in f_.items() if kv[0] not in ('rule', 'stl_max'))))
                if not keep_:
                    continue
            if sign_on:
                volume = v_
            shape = r
            built += 1
            row['retry_built'] = row.get('retry_built', 0) + 1
            row['edges'] = list(row['edges']) + [
                {'pair': e['pair'], 'points': e['points'], 'length': e['length'], 'contour': e.get('contour'),
                 'seed': e.get('seed', True), 'first_on': e.get('first_on'), 'retried': True} for e in ch]
        for row in log:
            if row.get('retry_built'):
                row['outcome'] = '%s; %d of its %d failed seeds built after the last feature' % (
                    row['outcome'], row['retry_built'], row['retried'])
        fl.log('failed seeds tried again after the last feature: %d of %d built (%.1f s)' % (
            built, len(retry), time.perf_counter() - t_))
    return shape, log, failed_by


def builds_alone(shape0, surfs, feature, seeds):
    """(order rule) whether one of the feature's failed seeds builds on the plain sharp solid, as one valid solid"""
    for seed in seeds:
        if not seed.get('pair') or not seed.get('points'):
            continue
        cand, fsurf = find_edges(shape0, surfs, [seed['pair']], [seed['points'][1]], 0.02)
        if not cand:
            continue
        r, _, _ = build(shape0, feature, cand[:1], fsurf)
        if r is not None:
            c = fl.check(r)
            if c['valid'] and c['solids'] == N_SOLIDS:
                return True
    return False


def stl_misses(shape, vertices, tol=0.005):
    """(order rule) STL vertices farther than tol from the shape: a fine tessellation first, exact distances for the
    candidates"""
    p, t, _ = fl.tessellate(shape, 0.0005, 0.05)
    d0, _ = fl.points_to_mesh(vertices, p, t)
    cand = np.where(d0 > tol - 0.001)[0]
    if not len(cand):
        return 0
    de, _ = fl.points_to_faces_exact(vertices[cand], shape)
    return int((de > tol).sum())


def surface_over(shape, vertices, triangles):
    """(corner joints, part-level guard) checkpart's surface count: points of the result beyond 5 um plus chord sag
    from the STL's triangles"""
    _, _, ex = fl.surface_misses(shape, vertices, triangles)
    return int((ex > 0).sum())


def main():
    global PARAMS
    stl = None
    args = [a for a in sys.argv[1:] if not a.startswith('--params=') and not a.startswith('--stl=')]
    for a in sys.argv[1:]:
        if a.startswith('--params='):
            PARAMS = [float(x) for x in a.split('=', 1)[1].split(',')]
        elif a.startswith('--stl='):
            stl = a.split('=', 1)[1]
    sharp_step, surf_json, feat_json, prefix = args[0:4]
    surfs = load_surfaces(surf_json)
    spec = json.load(open(feat_json))
    shape = fl.read_step(sharp_step)
    solids = fl.items(shape, fl.TopAbs_SOLID)
    shape = solids[0] if len(solids) == 1 else shape
    global N_SOLIDS, CJ, RK
    N_SOLIDS = max(1, len(solids))
    t0 = time.perf_counter()
    if spec.get('corner_joints') and stl is not None:
        v_, t_ = fl.read_stl(stl)
        loc_ = fl.MeshLocator(v_, t_)
        opts_ = spec['corner_joints'] if isinstance(spec['corner_joints'], dict) else {}
        CJ = {'mod': corner_joints_module(), 'v': v_, 't': t_, 'dist': lambda q: loc_.query(q)[0],
              'new_misses': opts_.get('new_misses', 'net'), 'stl_max': opts_.get('stl_max', 'part')}
    rf_ = spec.get('retry_failed')
    if isinstance(rf_, dict) and rf_.get('keep') == 'two-sided' and stl is not None:
        v2_, t2_ = (CJ['v'], CJ['t']) if CJ is not None else fl.read_stl(stl)
        RK = {'mod': corner_joints_module(), 'v': np.asarray(v2_, float), 't': t2_,
              'new_misses': rf_.get('new_misses', 'net'), 'stl_max': rf_.get('stl_max', 'part')}
    # (opt-in) the order rule: features.json "order_rule" with --stl. A feature whose failed seeds build alone on
    # the plain sharp solid was blocked by what an earlier feature did there (013's R7 r 0.4 after its larger
    # rounds): those features go first, smallest first, the rest keep their order, and the order whose result leaves
    # fewer STL vertices over 5 um is kept (the route's own order on a tie)
    order_on = bool(spec.get('order_rule')) and stl is not None
    result, log, failed_by = run_features(shape, surfs, spec, spec['features'], collect=order_on)
    order_kept = spec['features']
    note = None
    if order_on and failed_by:
        size = {f['id']: float(f.get('radius') or max(f.get('distances') or [0.0])) for f in spec['features']}
        moved = [f for f in spec['features'] if f['id'] in failed_by and not f.get('skip')
                 and builds_alone(shape, surfs, f, failed_by[f['id']])]
        if moved:
            moved.sort(key=lambda f: size[f['id']])
            ids = {f['id'] for f in moved}
            fl.log('order rule: failed seeds of %s build alone on the sharp solid: those first' % [f['id'] for f in moved])
            other, log_b, _ = run_features(shape, surfs, spec, moved + [f for f in spec['features'] if f['id'] not in ids])
            vertices, _ = fl.read_stl(stl)
            ma, mb = stl_misses(result, vertices), stl_misses(other, vertices)
            note = {'moved': [f['id'] for f in moved], 'stl_misses': {'route order': ma, 'moved first': mb},
                    'kept': 'moved first' if mb < ma else 'route order'}
            fl.log('order rule: STL vertices over 5 um: route order %d, moved first %d -> %s' % (ma, mb, note['kept']))
            if mb < ma:
                result, log = other, log_b
                order_kept = moved + [f for f in spec['features'] if f['id'] not in ids]
        else:
            note = {'moved': [], 'kept': 'route order'}
    guard = None
    if CJ is not None and any('corner joints kept' in str(r.get('outcome', '')) for r in log):
        # (corner joints, part-level guard) later features react to the changed solid and move misses the zone
        # check cannot see (018 under the strict rule: R3's zone 1,278 -> 1,275, the part 3 up): the same order
        # again without the joints, and the joints stay only if neither whole-solid count rises and one falls
        cj_ = CJ
        CJ = None
        plain, log_p, _ = run_features(shape, surfs, spec, order_kept)
        CJ = cj_
        sa, sb = stl_misses(plain, CJ['v']), stl_misses(result, CJ['v'])
        fa, fb = surface_over(plain, CJ['v'], CJ['t']), surface_over(result, CJ['v'], CJ['t'])
        kept = sb <= sa and fb <= fa and (sb < sa or fb < fa)
        guard = {'without': {'stl_over_5um': sa, 'surface_over': fa}, 'with': {'stl_over_5um': sb, 'surface_over': fb},
                 'kept': 'with corner joints' if kept else 'without corner joints'}
        fl.log('corner joints, part-level guard: STL vertices over 5 um %d -> %d, surface misses %d -> %d: %s' % (
            sa, sb, fa, fb, guard['kept']))
        if not kept:
            result, log = plain, log_p
    facts = fl.check(result)
    fl.log('final: %s (%.1f s)' % (facts, time.perf_counter() - t0))
    fl.write_step(result, prefix + '-occ.step', spec.get('name', 'part'))
    out = {'features': log, 'final': facts}
    if note is not None:
        out['order_rule'] = note
    if guard is not None:
        out['corner_joints_guard'] = guard
    json.dump(fl.jsonable(out), open(prefix + '-steps.json', 'w'), indent=1)


if __name__ == '__main__':
    main()
