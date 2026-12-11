"""Blend features for a part, automatically: the per-part extras first, then fillets from the rounds v0.5.16
recognised and from clean rolling-ball fits (blendfit.py: rms under 1 um), grouped by radius, larger first; then
chamfers from clean setbacks on both faces (equal within 2 um along the edge), grouped by size.

usage: python -I features_auto.py <v0.5.16 step> <surfaces.json> <blendfit.json or -> <out features.json> [extra.json] [name]
"""
import json
import sys
from collections import defaultdict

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


def main():
    step, surf_json, fit_json, out = sys.argv[1:5]
    extra = json.load(open(sys.argv[5])) if len(sys.argv) > 5 and sys.argv[5] != '-' else []
    name = sys.argv[6] if len(sys.argv) > 6 else 'part'
    config = json.load(open(sys.argv[7])) if len(sys.argv) > 7 else {}
    use_snapped = bool(config.get('features_snapped_fits'))
    rows = json.load(open(surf_json))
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
    json.dump({'name': name, 'features': feats}, open(out, 'w'), indent=1)
    print('features: %d (fits used %d, chamfers %d)' % (len(feats), n_fit, n_ch))
    for f in feats:
        print(f['id'], f['type'], f.get('radius', f.get('distances')), len(f['pairs']), 'pairs')


if __name__ == '__main__':
    main()
