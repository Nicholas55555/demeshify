"""Blend features for a part, automatically: the per-part extras first, then fillets from the rounds v0.5.16
recognised and from clean rolling-ball fits (blendfit.py: rms under 1 um), grouped by radius, larger first; then
chamfers from clean setbacks on both faces (equal within 2 um along the edge), grouped by size.

usage: python -I features_auto.py <v0.5.16 step> <surfaces.json> <blendfit.json or -> <out features.json> [extra.json] [name]
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np

sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
import frlib as fl  # noqa: E402
import surfaces as sf  # noqa: E402

FIT_RMS = 0.001
FIT_MAX = 0.003
CHAMFER_SPREAD = 0.002
SIZES = (0.05, 0.025, 0.01)


def snap(x, grids=SIZES, tol=0.002):
    for g in grids:
        y = round(x / g) * g
        if abs(y - x) <= tol:
            return round(y, 4)
    return None


def snapped_fit_ok(e):
    """(opt-in, config "features_snapped_fits") a fit whose radius snapped to a round value holds its blend vertices
    within 3 um (rms 1.5 um), though the free fit, on a handful of vertices, wanders: Hebelhalter's r 2 round between
    its two outer arcs has 4 blend vertices; the free fit says r 1.865 (rms 14 um), r 2.0 holds them within 2.1 um"""
    return (e.get('radius') and e.get('snapped_max') is not None and e.get('snapped_rms') is not None
            and e['snapped_max'] < 0.003 and e['snapped_rms'] < 0.0015 and (e.get('fit_n') or 0) >= 3)


def carved_rounds(rows):
    """(config "features_skip_carved") [(index, surface)]: the carved cylinders and tori in the design list
    (carve_blends' "carved blend", carve_split_rounds' "read along")"""
    out = []
    for k, r in enumerate(rows):
        if any(s.startswith('carved blend') or 'read along' in s for s in r.get('snaps', [])):
            s = {q: (np.asarray(v, float) if isinstance(v, list) else v) for q, v in r['surface'].items()}
            if s['kind'] in ('cylinder', 'torus'):
                out.append((k, s))
    return out


def touches(c, s, tol=0.002):
    """whether carved round c (a cylinder or torus) is tangent to design surface s (a plane or cylinder)"""
    unit = lambda v: np.asarray(v, float) / np.linalg.norm(v)        # noqa: E731
    a = unit(c['axis'])
    if s['kind'] == 'plane':
        n = unit(s['normal'])
        d = float(s['offset']) / float(np.linalg.norm(s['normal']))
    if c['kind'] == 'cylinder':
        r, p0 = float(c['radius']), np.asarray(c['point'], float)
        if s['kind'] == 'plane':
            return abs(float(n @ a)) <= 1e-3 and abs(abs(float(n @ p0) - d) - r) <= tol
        if s['kind'] == 'cylinder':
            b = unit(s['axis'])
            if 1 - abs(float(a @ b)) > 1e-6:
                return False
            q = np.asarray(s['point'], float) - p0
            dist = float(np.linalg.norm(q - (q @ a) * a))
            R = float(s['radius'])
            return abs(dist - (R + r)) <= tol or abs(dist - abs(R - r)) <= tol
        return False
    R, r, c0 = float(c['major']), float(c['minor']), np.asarray(c['point'], float)
    if s['kind'] == 'plane':
        return 1 - abs(float(n @ a)) <= 1e-6 and abs(abs(d - float(n @ c0)) - r) <= tol
    if s['kind'] == 'cylinder':
        b = unit(s['axis'])
        q = np.asarray(s['point'], float) - c0
        if 1 - abs(float(a @ b)) > 1e-6 or float(np.linalg.norm(q - (q @ a) * a)) > tol:
            return False
        Rc = float(s['radius'])
        return abs(Rc - (R + r)) <= tol or abs(Rc - (R - r)) <= tol
    return False


def face_points(face):
    """3 x 3 points inside a face's parameter box"""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    s = BRepAdaptor_Surface(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    out = []
    for fu in (0.25, 0.5, 0.75):
        for fv in (0.25, 0.5, 0.75):
            q = s.Value(u0 + fu * (u1 - u0), v0 + fv * (v1 - v0))
            out.append((q.X(), q.Y(), q.Z()))
    return np.array(out)


def main():
    step, surf_json, fit_json, out = sys.argv[1:5]
    extra = json.load(open(sys.argv[5])) if len(sys.argv) > 5 and sys.argv[5] != '-' else []
    name = sys.argv[6] if len(sys.argv) > 6 else 'part'
    config = json.load(open(sys.argv[7])) if len(sys.argv) > 7 else {}
    use_snapped = bool(config.get('features_snapped_fits'))
    rows = json.load(open(surf_json))
    carved = carved_rounds(rows) if config.get('features_skip_carved') else []
    n_carved = 0
    if carved:
        import geom
    # (opt-in, second_pass.py) blends inside a sheet region the second pass cuts with STL triangles, and pairs whose
    # two surfaces both hold a point where the STL keeps the edge sharp, are not asked of OCC
    boxes = [np.asarray(b, float) for b in (config.get('features_skip_boxes') or [])]
    if boxes and config.get('sheet_boxes_fitted_only') and surf_json.endswith('-surfaces.json'):
        # (opt-in) the boxes the carve left out (a region of theirs the fit did not take: the blend patch stays) have
        # their blends asked of OCC again, as in the first pass
        sharp_json = surf_json[:-len('-surfaces.json')] + '-sharp.json'
        gone = []
        if os.path.exists(sharp_json):
            gone = [np.asarray(b, float) for b in
                    (json.load(open(sharp_json)).get('bounded') or {}).get('sheet_boxes_dropped') or []]
        if gone:
            boxes = [b for b in boxes if not any(np.allclose(b, g_) for g_ in gone)]
            print('boxes the carve left out, their blends asked of OCC again: %d' % len(gone))
    keep_sharp = np.asarray(config.get('features_keep_sharp') or [], float).reshape(-1, 3)
    sharp_on = None
    if len(keep_sharp):
        import geom
        sharp_on = np.array([geom.distance({q: (np.asarray(v, float) if isinstance(v, list) else v)
                                            for q, v in r['surface'].items()}, keep_sharp) <= 0.005 for r in rows])
    n_left = 0

    def in_box(points):
        P = np.asarray(points, float).reshape(-1, 3)
        return any(((P >= b[0::2]) & (P <= b[1::2])).all(axis=1).any() for b in boxes)

    def stays_sharp(a, b):
        return sharp_on is not None and bool((sharp_on[a] & sharp_on[b]).any())
    face_to_s = {}
    for k, r in enumerate(rows):
        for f in r['faces']:
            face_to_s[int(f)] = k
    fillets = defaultdict(list)
    chamfers = defaultdict(list)
    covered = {tuple(sorted(p)) for f in extra for p in f['pairs']}
    # rounds v0.5.16 recognised
    shape = fl.read_step(step)
    faces, infos, angles = sf.classify(shape)
    for i, info in enumerate(infos):
        if info['kind'] not in ('cylinder', 'torus') or i in face_to_s:
            continue
        r = info['radius'] if info['kind'] == 'cylinder' else info['minor']
        if r > 3.4:
            continue
        nb = sorted({face_to_s[j] for j in info['tangent_to'] if j in face_to_s})
        rs = snap(r, (0.05,), 0.003)
        if carved and len(nb) == 2 and rs:
            pts = face_points(faces[i])
            if any(c['kind'] == info['kind'] and abs(float(c['radius'] if c['kind'] == 'cylinder' else c['minor'])
                                                      - r) <= 0.01
                   and float(geom.distance(c, pts).max()) <= 0.01 for _, c in carved):
                n_carved += 1           # the carve cut this round already
                continue
        if len(nb) == 2 and rs and ((boxes and in_box(face_points(faces[i]))) or stays_sharp(*nb)):
            n_left += 1                 # a sheet region holds it, or the STL keeps the edge sharp
            continue
        if len(nb) == 2 and rs and tuple(nb) not in covered:
            fillets[rs].append(nb)
            covered.add(tuple(nb))
    # clean fits on the sharp solid's edges
    n_fit = n_ch = 0
    if fit_json != '-':
        fit = json.load(open(fit_json))
        for e in fit['edges']:
            clean = e.get('radius') and e.get('fit_rms') is not None and e['fit_rms'] < FIT_RMS and e['fit_max'] < FIT_MAX
            if clean or (use_snapped and snapped_fit_ok(e)):
                pair = tuple(sorted(e.get('pair', e['surfaces'])))
                own = tuple(sorted(e['surfaces']))
                if own in covered or pair in covered:
                    continue
                if carved and e.get('points') and any(
                        touches(c, rows[own[0]]['surface']) and touches(c, rows[own[1]]['surface'])
                        and float(geom.distance(c, np.asarray(e['points'], float)).max())
                        <= 0.5 * float(c['radius'] if c['kind'] == 'cylinder' else c['minor']) + 0.02
                        for _, c in carved):
                    n_carved += 1       # an edge a carved round already joins
                    continue
                if (boxes and e.get('points') and in_box(e['points'])) or stays_sharp(*own):
                    n_left += 1
                    continue
                fillets[round(e['radius'], 4)].append(list(own))
                covered.add(own)
                n_fit += 1
            elif e.get('setback') and None not in e['setback'] and e.get('setback_spread') \
                    and max(e['setback_spread']) < CHAMFER_SPREAD \
                    and (not e.get('blend_vertices') or (e.get('fit_rms') or 1.0) > 0.005):
                # equal setbacks all along the edge and no rolling ball: a chamfer (a single row of triangles, or a
                # chamfer cone on a round edge, whose STL has vertices inside it)
                a, b = (snap(x) for x in e['setback'])
                own = tuple(e['surfaces'])
                if (boxes and e.get('points') and in_box(e['points'])) or stays_sharp(*own):
                    n_left += 1
                    continue
                if a and b and tuple(sorted(own)) not in covered:
                    key = (a, b)
                    chamfers[key].append([own[0], own[1]])
                    covered.add(tuple(sorted(own)))
                    n_ch += 1
    feats = list(extra)
    k = 0
    for r, pairs in sorted(fillets.items(), key=lambda kv: -kv[0]):
        k += 1
        feats.append({'id': 'R%d' % k, 'type': 'fillet', 'radius': r, 'pairs': pairs, 'note': 'rounds of r %g' % r})
    k = 0
    for (a, b), pairs in sorted(chamfers.items(), key=lambda kv: -max(kv[0])):
        k += 1
        # one chamfer feature per distinct face order: distance a on the pair's first surface
        feats.append({'id': 'C%d' % k, 'type': 'chamfer', 'distances': [a, b], 'pairs': pairs, 'face_of': None,
                      'note': 'chamfer %g x %g (first distance on each pair\'s first surface)' % (a, b)})
    spec = {'name': name, 'features': feats}
    if config.get('blend_sign_guard') and fit_json != '-':
        # (opt-in) each feature's convexity from blendfit's edges, for refillet's check of its volume change
        votes = defaultdict(list)
        for e in json.load(open(fit_json))['edges']:
            if e.get('convex') is not None:
                votes[tuple(sorted(e['surfaces']))].append(bool(e['convex']))
        for f in feats:
            v = [x for p in f['pairs'] for x in votes.get(tuple(sorted(p)), [])]
            f['convex'] = True if v and all(v) else (False if v and not any(v) else None)
        spec['sign_guard'] = True
    if config.get('refillet_retry'):
        # (opt-in) refillet.py tries failed seeds again after the last feature; a dict ({"keep": "two-sided", ...})
        # keeps each seed built so only as the corner-solver's two-sided check allows
        spec['retry_failed'] = config['refillet_retry'] if isinstance(config['refillet_retry'], dict) else True
    if config.get('refillet_order_rule'):
        spec['order_rule'] = True           # (opt-in) refillet.py also builds first the features whose failed seeds build alone
    if config.get('refillet_corner_joints'):
        spec['corner_joints'] = True        # (opt-in) refillet.py falls back on the corner-solver's corner_joints
    json.dump(spec, open(out, 'w'), indent=1)
    print('features: %d (fits used %d, chamfers %d)' % (len(feats), n_fit, n_ch))
    if carved:
        print('fillets the carve already cut, left out: %d (%d carved rounds)' % (n_carved, len(carved)))
    if boxes or sharp_on is not None:
        print('blends left to sheet regions or kept sharp: %d (%d boxes, %d sharp points)' % (
            n_left, len(boxes), len(keep_sharp)))
    for f in feats:
        print(f['id'], f['type'], f.get('radius', f.get('distances')), len(f['pairs']), 'pairs')


if __name__ == '__main__':
    main()
