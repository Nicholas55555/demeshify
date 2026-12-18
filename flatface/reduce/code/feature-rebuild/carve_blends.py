"""Blends OpenCascade refused, carved instead (after a run of the route on a part).

For every fillet feature edge between two planes that is still sharp after refillet (the whole feature refused, or
the seeds that failed edge by edge), the fillet's cylinder: its axis along the edge, at the radius from both planes,
on the material side for a convex edge and on the air side for a concave one. For every such chamfer edge, the
chamfer plane. Where three carved fillets of one radius meet, the corner's sphere. Each surface is kept only when STL
vertices near the edge lie on it (within 5 um) and on neither plane.

The output goes into the part's config as "carved_blends". sharp.py then adds the surfaces to the design list, so the
carve cuts the round directly, and the zone pass leaves those triangles alone because they now lie on a design
surface. OCC is left the blends it built.

usage: python -I carve_blends.py <part run dir> <stl> <out json> [--prefix p] [--no-corners] [--no-edge missed.npy]

--no-edge (opt-in; second_pass.py passes the STL vertices its first pass missed): also every fillet pair the blend
list names that has NO edge in the sharp solid (refillet's p-steps.json), which the blend stage skips without a word
(015's r 1 round between the ball channel and the slot wall). The rolling ball of its radius is fitted to the missed
vertices near both surfaces (spine points); where MIN_SUPPORT of them lie on it within 5 um, off both surfaces, and
its spine is a line or a circle within 5 um, the cylinder or torus it sweeps is carved. Corner pieces are left.
"""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict

import numpy as np
from scipy.spatial import cKDTree

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import frlib as fl  # noqa: E402
import geom  # noqa: E402
from blendfind import load_surfaces  # noqa: E402

SUPPORT_TOL = 0.005      # an STL vertex this close to a carved surface lies on it (blendfind.ON_TOL)
OFF_TOL = 0.002          # ... and this far from both planes, so it is a blend vertex, not a face's
MIN_SUPPORT = 6          # vertices a carved surface needs
CONES = False            # chamfer cones round a rim: in run C2 every block a 45 degree cone crossed failed in the
                         # splitter (18 of 18 failed units on 017 and 023 had one); left to OCC until bounded


def outward(s, sign):
    """a plane as (unit normal out of the material, offset): material where n . x < offset"""
    n = np.asarray(s['normal'], float)
    nn = np.linalg.norm(n)
    return n * sign / nn, float(s['offset']) * sign / nn


def on_both(na, ha, nb, hb):
    """the point of the line {na . x = ha, nb . x = hb} nearest the origin"""
    g = float(na @ nb)
    det = 1.0 - g * g
    alpha = (ha - g * hb) / det
    beta = (hb - g * ha) / det
    return alpha * na + beta * nb


def fillet_cylinder(pa, pb, convex, r):
    """the rolling ball's axis between two planes given as (outward normal, offset)"""
    (na, da), (nb, db) = pa, pb
    u = np.cross(na, nb)
    if np.linalg.norm(u) < 1e-6:
        return None                             # parallel planes: no edge
    off = -r if convex else r                   # ball inside the material (convex) or in the air (concave)
    c = on_both(na, da + off, nb, db + off)
    axis = geom.canonical_axis(u)
    return {'kind': 'cylinder', 'axis': axis, 'point': geom.foot(c, axis), 'radius': float(r)}


def chamfer_plane(pa, pb, convex, d1, d2):
    """the plane through the rails at d1 on plane a and d2 on plane b from their common edge"""
    (na, da), (nb, db) = pa, pb
    u = np.cross(na, nb)
    if np.linalg.norm(u) < 1e-6:
        return None
    u = geom.unit(u)
    p0 = on_both(na, da, nb, db)
    want = -1.0 if convex else 1.0              # the side each face extends to, seen from the other face
    wa = geom.unit(np.cross(u, na))
    wa = wa if np.sign(wa @ nb) == want else -wa
    wb = geom.unit(np.cross(u, nb))
    wb = wb if np.sign(wb @ na) == want else -wb
    ra, rb = p0 + d1 * wa, p0 + d2 * wb
    n = geom.unit(np.cross(u, rb - ra))
    if n @ (na + nb) < 0:
        n = -n                                  # out of the material
    return {'kind': 'plane', 'normal': n, 'offset': float(n @ ra)}


def _cyl(s, sign):
    """(axis, point on the axis, radius, sign): sign +1 when the material is inside (a boss), -1 outside (a hole)"""
    a = geom.unit(np.asarray(s['axis'], float))
    return a, np.asarray(s['point'], float), float(s['radius']), sign


def _nearest(cands, pts):
    if not cands:
        return None
    return min(cands, key=lambda c: float(np.linalg.norm(pts - c, axis=1).min()))


def plane_cylinder_fillet(plane, cyl, convex, r, pts):
    """the fillet between a plane (outward normal, offset) and a cylinder: a torus when the cylinder's axis is square
    to the plane (a hole's or boss's rim), a cylinder when the axis lies in the plane's direction (a straight edge)"""
    n, d = plane
    a, p0, rc, sc = cyl
    cv = 1.0 if convex else -1.0
    h = d - cv * r                               # the ball centres' level on the plane's normal
    rho = rc - sc * cv * r                       # and their distance from the cylinder's axis
    if rho <= 1e-6:
        return None
    na = float(n @ a)
    if abs(na) > 0.999:
        t = (h - n @ p0) / na
        return {'kind': 'torus', 'axis': geom.canonical_axis(a), 'point': p0 + t * a, 'major': float(rho),
                'minor': float(r)}
    if abs(na) < 1e-3:
        # in the section square to the axis: the line n . x = h meets the circle of radius rho about the axis
        q0 = p0 - (p0 @ a) * a
        n2 = n - (n @ a) * a
        n2 /= np.linalg.norm(n2)
        delta = h - n2 @ q0
        if abs(delta) > rho:
            return None
        s = np.sqrt(max(rho * rho - delta * delta, 0.0))
        t2 = np.cross(a, n2)
        cands = [q0 + delta * n2 + sg * s * t2 for sg in (1.0, -1.0)]
        c = _nearest(cands, pts - np.outer(pts @ a, a))
        return {'kind': 'cylinder', 'axis': geom.canonical_axis(a), 'point': geom.foot(c, geom.canonical_axis(a)),
                'radius': float(r)}
    return None


def cylinder_cylinder_fillet(c1, c2, convex, r, pts):
    """the fillet between two cylinders with parallel axes: a cylinder whose axis is at the rolling distances from
    both axes (the circles' crossing nearest the edge)"""
    a1, p1, r1, s1 = c1
    a2, p2, r2, s2 = c2
    if abs(abs(a1 @ a2) - 1) > 1e-6:
        return None
    a = a1
    cv = 1.0 if convex else -1.0
    rho1, rho2 = r1 - s1 * cv * r, r2 - s2 * cv * r
    q1, q2 = p1 - (p1 @ a) * a, p2 - (p2 @ a) * a
    dv = q2 - q1
    dist = float(np.linalg.norm(dv))
    if dist < 1e-9 or dist > rho1 + rho2 or dist < abs(rho1 - rho2) or rho1 <= 0 or rho2 <= 0:
        return None
    e = dv / dist
    x = (rho1 * rho1 - rho2 * rho2 + dist * dist) / (2 * dist)
    y = np.sqrt(max(rho1 * rho1 - x * x, 0.0))
    f = np.cross(a, e)
    cands = [q1 + x * e + sg * y * f for sg in (1.0, -1.0)]
    c = _nearest(cands, pts - np.outer(pts @ a, a))
    return {'kind': 'cylinder', 'axis': geom.canonical_axis(a), 'point': geom.foot(c, geom.canonical_axis(a)),
            'radius': float(r)}


def plane_cylinder_chamfer(plane, cyl, convex, d_plane, d_cyl):
    """the chamfer cone around a hole's or boss's rim: through the circle d_plane from the edge on the plane and the
    circle d_cyl from it on the cylinder"""
    n, d = plane
    a, p0, rc, sc = cyl
    na = float(n @ a)
    if abs(na) < 0.999:
        return None
    cv = 1.0 if convex else -1.0
    rho1 = rc - sc * cv * d_plane                # the rail on the plane
    h1, h2 = d, d - cv * d_cyl                   # levels (on n) of the plane rail and the cylinder rail
    if abs(rho1 - rc) < 1e-9 or rho1 <= 0:
        return None
    slope = (rho1 - rc) / (h1 - h2)              # radius change per unit of n
    h_apex = h2 - rc / slope
    up = n if slope > 0 else -n                  # towards the wide end
    t = (h_apex - n @ p0) / na
    return {'kind': 'cone', 'axis': geom.unit(up), 'apex': p0 + t * a, 'half_angle': float(np.arctan(abs(slope)))}


def corner_sphere(planes, convex, r):
    """the ball touching three planes at radius r"""
    A = np.array([p[0] for p in planes])
    if abs(np.linalg.det(A)) < 1e-6:
        return None
    off = -r if convex else r
    b = np.array([p[1] + off for p in planes])
    return {'kind': 'sphere', 'centre': np.linalg.solve(A, b), 'radius': float(r)}


STEP_MAX = 0.25         # (no-edge) x the radius: a carved round of the same radius this far off, or nearer than 5 um,
                        # where they meet: a step, the new round left out


def _line_circle(cyl, tor, n=7200):
    """(gap mm, point): the least distance between a cylinder's axis line and a torus's tube circle, and the circle's
    point there"""
    m, d = np.asarray(cyl['point'], float), geom.unit(np.asarray(cyl['axis'], float))
    c, a = np.asarray(tor['point'], float), geom.unit(np.asarray(tor['axis'], float))
    u = geom.unit(np.cross(a, [1.0, 0.0, 0.0] if abs(a[0]) < 0.9 else [0.0, 1.0, 0.0]))
    v = np.cross(a, u)
    th = np.linspace(0.0, 2 * np.pi, n, endpoint=False)
    P = c + float(tor['major']) * (np.cos(th)[:, None] * u + np.sin(th)[:, None] * v)
    w = P - m
    dist = np.linalg.norm(w - (w @ d)[:, None] * d, axis=1)
    k = int(np.argmin(dist))
    return float(dist[k]), P[k]


def round_step(s, S, others, r, all_=False):
    """(no-edge) (record index, step mm) of the first carved round of radius r this new round (surface s, STL support
    S) meets with a step, or None; with all_, the list of every such round"""
    S = np.asarray(S, float)
    found = []
    if not len(S):
        return found if all_ else None
    for i, o in enumerate(others):
        so = o.get('surface')
        Po = np.asarray(o.get('support') or [], float).reshape(-1, 3)
        if not so or not len(Po):
            continue
        so = {k: (np.asarray(v, float) if isinstance(v, list) else v) for k, v in so.items()}
        ro = float(so['radius']) if so['kind'] == 'cylinder' else float(so.get('minor', -1.0))
        if abs(ro - r) > 1e-3:
            continue
        if cKDTree(Po).query(S, distance_upper_bound=1.0)[0].min() > 1.0:
            continue                        # their supports never come within 1 mm: they do not meet
        kinds = (s['kind'], so['kind'])
        if kinds == ('cylinder', 'torus'):
            gap = _line_circle(s, so)[0]
        elif kinds == ('torus', 'cylinder'):
            gap = _line_circle(so, s)[0]
        elif kinds == ('cylinder', 'cylinder'):
            d1, d2 = geom.unit(np.asarray(s['axis'], float)), geom.unit(np.asarray(so['axis'], float))
            if 1 - abs(float(d1 @ d2)) > 1e-6:
                continue
            w = np.asarray(so['point'], float) - np.asarray(s['point'], float)
            gap = float(np.linalg.norm(w - (w @ d1) * d1))
        else:
            continue
        if 0.005 < gap < STEP_MAX * r:
            if not all_:
                return i, gap
            found.append((i, gap))
    return found if all_ else None


def no_edge_rounds(missed_path, V, surfs, signs, feats, steps, carved, skipped):
    """carved records for fillet pairs with no edge in the sharp solid whose rolling ball the missed STL vertices
    lie on (see the module's --no-edge)"""
    import fastspine
    from toanalytic import fit_circle3, fit_line
    missed = np.asarray(np.load(missed_path), int).ravel()
    out = []
    if not len(missed):
        return out
    M = V[missed]
    done = {tuple(sorted(c['pair'])) for c in carved if 'pair' in c}
    for f in feats:
        if f['type'] != 'fillet':
            continue
        r = float(f['radius'])
        found = {tuple(sorted(e['pair'])) for e in (steps.get(f['id']) or {}).get('edges', [])}
        for pair in f['pairs']:
            key = tuple(sorted(pair))
            if key in found or key in done:
                continue
            a, b = pair
            sa, sb = surfs[a], surfs[b]
            da, db = geom.distance(sa, M), geom.distance(sb, M)
            cand = np.flatnonzero((da <= 1.5 * r) & (db <= 1.5 * r) & (da > OFF_TOL) & (db > OFF_TOL))
            rec = {'feature': f['id'], 'type': 'fillet', 'size': r, 'pair': [a, b], 'no_edge': True, 'edges': 0,
                   'edge_points': []}
            if len(cand) < MIN_SUPPORT:
                continue                        # no missed vertices there: nothing to carve
            P = M[cand]
            best = None
            for convex in (True, False):
                sg = -1.0 if convex else 1.0
                ta, tb = sg * r * signs.get(a, 1), sg * r * signs.get(b, 1)
                cs, dead = fastspine.spine_points(P, sa, sb, ta, tb, return_dead=True)
                res = np.full(len(P), np.inf)
                ok = ~dead
                res[ok] = np.abs(np.linalg.norm(P[ok] - cs[ok], axis=1) - r)
                on = res <= SUPPORT_TOL
                if best is None or on.sum() > best[0]:
                    best = (int(on.sum()), convex, cs[on], P[on])
            n, convex, C, S = best
            rec['convex'] = convex
            if n < MIN_SUPPORT:
                rec['why'] = 'no edge, and too few missed STL vertices on its rolling ball (%d)' % n
                skipped.append(rec)
                continue
            m, d, dl = fit_line(C)
            if dl <= SUPPORT_TOL:
                s = {'kind': 'cylinder', 'axis': geom.unit(d), 'point': m, 'radius': r}
            else:
                cen, nrm, R, dc = fit_circle3(C)
                if dc > SUPPORT_TOL:
                    rec['why'] = 'no edge; its spine is neither a line nor a circle (%.4f / %.4f mm): a corner' % (dl, dc)
                    skipped.append(rec)
                    continue
                s = {'kind': 'torus', 'axis': geom.unit(nrm), 'point': cen, 'major': float(R), 'minor': r}
            s = {k: (np.asarray(v, float) if isinstance(v, (list, np.ndarray)) else v) for k, v in s.items()}
            dev = geom.distance(s, S)
            S = S[dev <= SUPPORT_TOL]
            if len(S) < MIN_SUPPORT:
                rec['why'] = 'no edge; too few STL vertices on the swept surface (%d)' % len(S)
                skipped.append(rec)
                continue
            step = round_step(s, S, list(carved) + out, r)
            if step is not None:
                rec['why'] = ('no edge; it would meet the carved round %d of its radius with a %.1f um step (both on '
                              'the STL): left out' % (step[0], 1000 * step[1]))
                skipped.append(rec)
                continue
            rec.update(support_vertices=int(len(S)), support_max=float(geom.distance(s, S).max()),
                       surface=fl.jsonable(s), described=geom.describe(s), support=S.round(6).tolist())
            out.append(rec)
            done.add(key)
    return out


def main():
    argv = sys.argv[1:]
    prefix = 'p'
    if '--prefix' in argv:
        k = argv.index('--prefix')
        prefix = argv[k + 1]
        del argv[k:k + 2]
    corners = '--no-corners' not in argv
    no_edge = None
    if '--no-edge' in argv:
        k = argv.index('--no-edge')
        no_edge = argv[k + 1]
        del argv[k:k + 2]
    run_dir, stl, out = [a for a in argv if not a.startswith('--')][:3]
    import refillet
    surf_path = os.path.join(run_dir, prefix + '-surfaces.json')
    surfs = load_surfaces(surf_path)
    rows = json.load(open(surf_path))
    fit = json.load(open(os.path.join(run_dir, prefix + '-blendfit.json')))
    signs = {int(k): int(v) for k, v in fit['signs'].items()}
    feats = json.load(open(os.path.join(run_dir, prefix + '-features.json')))['features']
    steps = {r['id']: r for r in json.load(open(os.path.join(run_dir, prefix + '-steps.json')))['features']}
    occ = fl.read_step(os.path.join(run_dir, prefix + '-occ.step'))
    V, T = fl.read_stl(stl)
    tree = cKDTree(V)
    # convexity per surface pair, from the sharp solid's edges
    convex_of = defaultdict(list)
    for e in fit['edges']:
        if e.get('convex') is not None:
            convex_of[tuple(sorted(e['surfaces']))].append(bool(e['convex']))
    carved, skipped = [], []
    fillet_edges = defaultdict(list)            # radius -> [(pair, convex, edge points)]
    for f in feats:
        outcome = str((steps.get(f['id']) or {}).get('outcome', ''))
        if not (outcome.startswith(('failed', 'built but', 'raised')) or 'edge by edge' in outcome):
            continue                            # built whole, or no edges: nothing left to carve
        remaining, _ = refillet.find_edges(occ, surfs, f['pairs'])
        by_pair = defaultdict(list)
        for e in remaining:
            by_pair[tuple(sorted(e['pair']))].append(e)
        for pair, edges in by_pair.items():
            a, b = pair
            kinds = (surfs[a]['kind'], surfs[b]['kind'])
            if any(k not in ('plane', 'cylinder') for k in kinds):
                skipped.append({'feature': f['id'], 'pair': [a, b], 'why': 'not planes or cylinders (%s, %s)' % kinds})
                continue
            if a not in signs or b not in signs:
                skipped.append({'feature': f['id'], 'pair': [a, b], 'why': 'no side known'})
                continue
            votes = convex_of.get(pair, [])
            if not votes:
                skipped.append({'feature': f['id'], 'pair': [a, b], 'why': 'convexity unknown'})
                continue
            convex = sum(votes) * 2 >= len(votes)
            pts = np.array([p for e in edges for p in e['points']])
            if f['type'] == 'fillet':
                r = float(f['radius'])
                reach = 2 * r + 0.5
                if kinds == ('plane', 'plane'):
                    s = fillet_cylinder(outward(surfs[a], signs[a]), outward(surfs[b], signs[b]), convex, r)
                elif kinds == ('cylinder', 'cylinder'):
                    s = cylinder_cylinder_fillet(_cyl(surfs[a], signs[a]), _cyl(surfs[b], signs[b]), convex, r, pts)
                else:
                    pl, cy = (a, b) if kinds[0] == 'plane' else (b, a)
                    s = plane_cylinder_fillet(outward(surfs[pl], signs[pl]), _cyl(surfs[cy], signs[cy]), convex, r, pts)
            else:
                d1, d2 = f['distances']
                first = {tuple(sorted(p)): p[0] for p in f['pairs']}.get(pair, a)
                if first != a:
                    d1, d2 = d2, d1                 # d1 belongs to the pair's first surface
                reach = max(d1, d2) * 2 + 0.5
                if kinds == ('plane', 'plane'):
                    s = chamfer_plane(outward(surfs[a], signs[a]), outward(surfs[b], signs[b]), convex,
                                      float(d1), float(d2))
                elif kinds == ('cylinder', 'cylinder'):
                    s = None
                elif not CONES:
                    skipped.append({'feature': f['id'], 'pair': [a, b], 'why': 'chamfer cone left to OCC: cones made '
                                    'the splitter fail in every block they crossed (run C2)'})
                    continue
                else:
                    if kinds[0] == 'plane':
                        s = plane_cylinder_chamfer(outward(surfs[a], signs[a]), _cyl(surfs[b], signs[b]), convex,
                                                   float(d1), float(d2))
                    else:
                        s = plane_cylinder_chamfer(outward(surfs[b], signs[b]), _cyl(surfs[a], signs[a]), convex,
                                                   float(d2), float(d1))
            if s is None:
                skipped.append({'feature': f['id'], 'pair': [a, b], 'why': 'no simple surface (%s, %s)' % kinds})
                continue
            near = sorted(set(i for p in pts for i in tree.query_ball_point(p, reach)))
            cand = V[near] if near else np.zeros((0, 3))
            if len(cand):
                on_a, on_b = geom.distance(surfs[a], cand) <= OFF_TOL, geom.distance(surfs[b], cand) <= OFF_TOL
                # a fillet's STL has vertices off both faces; a chamfer is one strip of triangles whose vertices all
                # lie on its rails (on one face each), so for it only the sharp edge's own vertices are left out
                off_faces = ~(on_a | on_b) if f['type'] == 'fillet' else ~(on_a & on_b)
                on = geom.distance(s, cand) <= SUPPORT_TOL
            else:
                off_faces = on = np.zeros(0, bool)
            support = cand[on & off_faces]
            rec = {'feature': f['id'], 'type': f['type'], 'size': f.get('radius', f.get('distances')),
                   'pair': [a, b], 'convex': convex, 'edges': len(edges),
                   'edge_points': pts.round(4).tolist(), 'support_vertices': int(len(support)),
                   'support_max': float(geom.distance(s, support).max()) if len(support) else None,
                   'surface': fl.jsonable(s), 'described': geom.describe(s)}
            if len(support) < MIN_SUPPORT:
                rec['why'] = 'too few STL vertices on it (%d)' % len(support)
                skipped.append(rec)
                continue
            rec['support'] = support.round(6).tolist()
            carved.append(rec)
            if f['type'] == 'fillet':
                fillet_edges[float(f['radius'])].append((pair, convex, pts))
    if no_edge is not None:
        carved.extend(no_edge_rounds(no_edge, V, surfs, signs, feats, steps, carved, skipped))
    # corners: three planes pairwise carved with one radius, their edges meeting near one point
    spheres = []
    if corners:
        for r, items in fillet_edges.items():
            items = [it for it in items if surfs[it[0][0]]['kind'] == 'plane' and surfs[it[0][1]]['kind'] == 'plane']
            pairs = {it[0]: it for it in items}
            planes_ = sorted({k for p in pairs for k in p})
            for i in range(len(planes_)):
                for j in range(i + 1, len(planes_)):
                    for k in range(j + 1, len(planes_)):
                        trio = (planes_[i], planes_[j], planes_[k])
                        sides = [tuple(sorted(x)) for x in ((trio[0], trio[1]), (trio[0], trio[2]), (trio[1], trio[2]))]
                        if not all(sd in pairs for sd in sides):
                            continue
                        conv = [pairs[sd][1] for sd in sides]
                        if len(set(conv)) != 1:
                            continue
                        pl = [outward(surfs[m], signs[m]) for m in trio]
                        s = corner_sphere(pl, conv[0], r)
                        if s is None:
                            continue
                        near = tree.query_ball_point(s['centre'], r + 0.01)
                        cand = V[near] if near else np.zeros((0, 3))
                        on = np.abs(np.linalg.norm(cand - s['centre'], axis=1) - r) <= SUPPORT_TOL
                        cyl = [c['surface'] for c in carved if c['type'] == 'fillet' and c['size'] == r]
                        off = np.ones(len(cand), bool)
                        for c in cyl + [surfs[m] for m in trio]:
                            cs = {kk: np.asarray(vv, float) if isinstance(vv, list) else vv for kk, vv in c.items()}
                            off &= geom.distance(cs, cand) > OFF_TOL
                        support = cand[on & off]
                        rec = {'feature': 'corner', 'type': 'sphere', 'size': r, 'planes': list(trio),
                               'support_vertices': int(len(support)), 'surface': fl.jsonable(s),
                               'described': geom.describe(s)}
                        if len(support) >= MIN_SUPPORT:
                            rec['support'] = support.round(6).tolist()
                            spheres.append(rec)
                        else:
                            rec['why'] = 'too few STL vertices on it (%d)' % len(support)
                            skipped.append(rec)
    out_rec = {'run': os.path.abspath(run_dir), 'prefix': prefix, 'surfaces': carved + spheres, 'skipped': skipped}
    json.dump(fl.jsonable(out_rec), open(out, 'w'), indent=1)
    print('%s: %d surfaces carved (%d spheres), %d skipped' % (os.path.basename(run_dir.rstrip('/\\')),
                                                                len(carved) + len(spheres), len(spheres), len(skipped)))
    for c in carved + spheres:
        print('  carve %-6s %-8s %-14s pair %s: %s, %d STL vertices on it' % (
            c['feature'], c['type'], c['size'], c.get('pair', c.get('planes')), c['described'][:70],
            c['support_vertices']))
    for s_ in skipped:
        print('  skip  %-6s %s: %s' % (s_.get('feature'), s_.get('pair', s_.get('planes')), s_.get('why')))


if __name__ == '__main__':
    main()
