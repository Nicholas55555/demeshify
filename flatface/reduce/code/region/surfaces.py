"""Surfaces for a facet region (one piece): analytic fits, and smooth fitted B-splines that hold the border curves.

- analytic: plane, cylinder, cone, sphere, torus (grouping's fits.best_analytic), every STL vertex of the piece
  within 0.8 x TOL;
- fitted: patchfit's machinery (its one-to-one parametrisations, P-spline fit with parameter correction, knot
  refinement, checks), with the region's border curves (curves on the neighbours, built first) as heavy points the
  surface must pass within CURVE_TOL, tangency rows along tangent borders, and the domain grown by MARGIN past the
  border, so the face is trimmed by the curves inside its surface (Fusion extends a neighbour's surface past a shared
  edge when it offsets).

Each candidate: {'kind', 'geom': Geom_Surface, 'sense': +1 if S_u x S_v points out of the solid, 'fig': figures}.
"""
from __future__ import annotations

import math

import numpy as np

import patchfit as PF

TOL = 0.005               # mm: every STL vertex of the region within this of the new face
SURFACE_TOL = 0.030       # mm: the new surface within this of the STL's triangles (the feature route's acceptance)
CURVE_TOL = 0.004         # mm: border curve samples within this of a fitted surface (they become edge tolerances)
SAMPLE_STEP = 0.25        # mm between border curve samples
BORDER_WEIGHT = 4.0       # a border sample's weight against a vertex's 1
MARGIN = 0.5              # mm: the fitted surface's domain past the border
RUN_ON_MM = 1.0           # mm: then run on straight past that (grouping's margins.extended)
FIT_BUDGET_S = 240        # s: no further parametrisation is started for a region after this


def vertex_normals(vertices, triangles, ids):
    vid = np.unique(triangles[ids])
    local = {v: i for i, v in enumerate(vid)}
    lt = np.vectorize(local.get)(triangles[ids])
    p = vertices[triangles[ids]]
    cr = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    vn = np.zeros((len(vid), 3))
    for k in range(3):
        np.add.at(vn, lt[:, k], cr)
    return vid, PF.unit(vn), lt


# ------------------------------------------------------------------ analytic

def _ax3(origin, direction, xref=None):
    from OCP.gp import gp_Ax3, gp_Dir, gp_Pnt
    d = PF.unit(np.asarray(direction, float))
    if xref is None:
        helper = np.eye(3)[int(np.argmin(np.abs(d)))]
        xref = np.cross(d, helper)
    x = PF.unit(np.asarray(xref, float) - (np.asarray(xref, float) @ d) * d)
    return gp_Ax3(gp_Pnt(*map(float, origin)), gp_Dir(*map(float, d)), gp_Dir(*map(float, x)))


def geom_of_fit(f, points, out_normal):
    """OpenCascade surface of a fits.py result. The plane's normal is turned to the region's outward side."""
    from OCP.Geom import (Geom_ConicalSurface, Geom_CylindricalSurface, Geom_Plane, Geom_SphericalSurface,
                          Geom_ToroidalSurface)
    k = f['kind']
    if k == 'plane':
        n = np.asarray(f['normal'], float)
        if n @ out_normal < 0:
            n = -n
        return Geom_Plane(_ax3(f['origin'], n))
    if k == 'cylinder':
        a = np.asarray(f['axis'], float)
        o = np.asarray(f['origin'], float)
        o = o + ((points - o) @ a).mean() * a
        return Geom_CylindricalSurface(_ax3(o, a), float(f['radius']))
    if k == 'cone':
        a = np.asarray(f['axis'], float)
        apex = np.asarray(f['apex'], float)
        z0 = float(((points - apex) @ a).mean())
        return Geom_ConicalSurface(_ax3(apex + z0 * a, a), float(f['half']), float(abs(z0) * math.tan(f['half'])))
    if k == 'sphere':
        return Geom_SphericalSurface(_ax3(f['centre'], [0, 0, 1]), float(f['radius']))
    if k == 'torus':
        return Geom_ToroidalSurface(_ax3(f['origin'], f['axis']), float(f['major']), float(f['minor']))
    raise ValueError(k)


def sense_of(geom, points, normals):
    """+1 if the surface's own normal (S_u x S_v) agrees with the outward normals at most points, else -1, and the
    share that agrees."""
    from curves import Surf
    s = Surf(geom)
    agree, n = 0, 0
    guess = None
    for p, nn in zip(points, normals):
        r = s.project(p, guess)
        if r is None:
            continue
        guess = None
        sn = s.normal(r[0], r[1])
        if sn is None:
            continue
        n += 1
        agree += int(sn @ nn > 0)
    if n == 0:
        return 0, 0.0
    return (1 if agree * 2 >= n else -1), agree / n


def analytic_candidates(stl, ids, tol=TOL, log=print):
    import fits
    vid, vn, _ = vertex_normals(stl.vertices, stl.triangles, ids)
    pts = stl.vertices[vid]
    out_normal = (stl.normals[ids] * stl.area2[ids, None]).sum(axis=0)
    f, tried = fits.best_analytic(pts, vn, 0.8 * tol)
    log('  analytic: %s' % ', '.join('%s %s' % (k, 'fail' if d is None else '%.4f' % d) for k, d, _ in tried))
    if f is None:
        return []
    g = geom_of_fit(f, pts, out_normal)
    # every point against the OpenCascade surface (the fit's own distances are exact formulas)
    from curves import Surf
    s = Surf(g)
    d = np.array([s.project(p)[2] for p in pts])
    sense, share = sense_of(g, pts[:: max(1, len(pts) // 50)], vn[:: max(1, len(pts) // 50)])
    fig = {'kind': f['kind'], 'max_mm': float(d.max()), 'fit_max_mm': float(f['dist'].max()), 'sense_share': share}
    for key in ('radius', 'major', 'minor', 'half'):
        if key in f:
            fig[key] = float(f[key])
    if d.max() > 0.8 * tol:
        return []
    return [{'kind': 'analytic-' + f['kind'], 'geom': g, 'sense': sense, 'fig': fig}]


# ------------------------------------------------------------------ fitted

def _uv_of_points(points, vertices, triangles, ids, vid, uv0, local_tris, period, tree=None):
    """Parameters of points near the piece: the nearest piece vertex's within 3 um, else barycentric on the nearest
    piece triangle (unwrapped about its first corner)."""
    from scipy.spatial import cKDTree
    if tree is None:
        tree = cKDTree(vertices[vid])
    d, k = tree.query(points)
    out = uv0[k].copy()
    far = np.flatnonzero(d > 0.003)
    if len(far):
        tri = vertices[triangles[ids]]
        ctree = cKDTree(tri.mean(axis=1))
        kk = min(8, len(ids))
        _, near = ctree.query(points[far], k=kk)
        near = np.atleast_2d(near).reshape(len(far), kk)
        for row, i in enumerate(far):
            best = None
            for t in near[row]:
                a, b, c = tri[t]
                q = PF.closest_on_triangles(points[i][None], a[None], b[None], c[None])[0]
                dd = float(np.linalg.norm(q - points[i]))
                if best is None or dd < best[0]:
                    best = (dd, t, q)
            _, t, q = best
            a, b, c = tri[t]
            m = np.c_[b - a, c - a]
            w, *_ = np.linalg.lstsq(m, q - a, rcond=None)
            bary = np.array([1 - w[0] - w[1], w[0], w[1]])
            tuv = PF.unwrapped(uv0[local_tris[t]][None], period)[0]
            uv = bary @ tuv
            if period:
                uv[0] = np.mod(uv[0], period)
            out[i] = uv
    return out


def border_samples(segs, vertices, triangles, ids, vid, uv0, local_tris, period, step=SAMPLE_STEP):
    """Points along every segment's curve (ends included) with starting parameters (interpolated along the segment's
    vertices), each sample's segment, and D's normal there. Also the outline polygon per loop in the parameters."""
    from scipy.spatial import cKDTree
    from curves import xyz
    tree = cKDTree(vertices[vid])
    xs, uvs, which, normals = [], [], [], []
    loops = {}
    for si, sg in enumerate(segs):
        if not sg.tangent:
            # a crease: its curve will be the crossing of the fitted surface with D; the surface passes through the
            # segment's vertices (0.6.1's border vertices, some of them made by the engine and in no STL triangle)
            pv = sg._pts[:-1] if si + 1 < len(segs) and segs[si + 1].loop_index == sg.loop_index else sg._pts
            uv_p = _uv_of_points(pv, vertices, triangles, ids, vid, uv0, local_tris, period, tree)
            for x, uv in zip(pv, uv_p):
                xs.append(x)
                uvs.append(uv)
                which.append(si)
                normals.append(np.zeros(3))
                loops.setdefault(sg.loop_index, []).append(len(xs) - 1)
            continue
        pts_v = sg._pts
        uv_v = _uv_of_points(pts_v, vertices, triangles, ids, vid, uv0, local_tris, period, tree)
        if period:
            for k in range(1, len(uv_v)):
                dd = uv_v[k, 0] - uv_v[k - 1, 0]
                uv_v[k, 0] -= period * np.round(dd / period)
        s_v = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(pts_v, axis=0), axis=1))]
        c = sg.curve
        length = c.t1 - c.t0
        n = max(2, int(math.ceil(length / step)))
        ts = np.linspace(c.t0, c.t1, n + 1)
        # a cut between two new pieces: free (no rows) until the earlier piece is fitted, then on that piece's surface
        # (rows from its normals, found by projection)
        internal = getattr(sg, 'internal', False)
        on_piece = getattr(sg, 'surf_d', None) if internal else None
        c2d = None if internal else c.pcurves[id(sg.surf_d)]
        for j, t in enumerate(ts):
            if j == len(ts) - 1 and si + 1 < len(segs) and segs[si + 1].loop_index == sg.loop_index:
                continue                     # the next segment starts here
            end = j == 0 or j == len(ts) - 1
            x = xyz(c.c3d.Value(float(t)))
            f = (t - c.t0) / max(length, 1e-15)
            pos = f * s_v[-1]
            uv = np.array([np.interp(pos, s_v, uv_v[:, 0]), np.interp(pos, s_v, uv_v[:, 1])])
            if period:
                uv[0] = np.mod(uv[0], period)
            if internal:
                nn = None
                if on_piece is not None:
                    r = on_piece.project(x)
                    nn = on_piece.normal(r[0], r[1]) if r is not None else None
            else:
                q = c2d.Value(float(t))
                nn = sg.surf_d.normal(q.X(), q.Y())
            xs.append(x)
            uvs.append(uv)
            which.append(si)
            # no tangency at a segment's ends: a corner of two walls, or a turn of the border, cannot be tangent to
            # one wall's normal alone
            normals.append(nn if nn is not None and not end else np.zeros(3))
            loops.setdefault(sg.loop_index, []).append(len(xs) - 1)
    return np.array(xs), np.array(uvs), np.array(which), np.array(normals), loops


def parametrisations(vertices, triangles, ids):
    """patchfit's one-to-one parametrisations; for a piece with more than one outline loop (a band, a hole, a
    border touching itself) patchfit offers only the ring map, since for its carve the others would cap the hole.
    Here the face is trimmed by its own loops, so the projections (plane, sphere, cylinder) are tried too, after the
    ring, whenever they are one to one."""
    found, tried = PF.parametrisations(vertices, triangles, ids)
    ids = np.asarray(ids, int)
    vid = np.unique(triangles[ids])
    local = {v: i for i, v in enumerate(vid)}
    local_tris = np.vectorize(local.get)(triangles[ids])
    if len(PF.outline_loops(local_tris)) == 1:
        return found, tried
    p = vertices[triangles[ids]]
    cross = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    for make in (PF.plane_parametrisation, PF.sphere_parametrisation, PF.cylinder_parametrisation):
        try:
            uv, how = make(vertices[vid], cross)
        except ValueError as exc:
            tried.append({'kind': '?', 'error': str(exc)})
            continue
        uv, flipped = PF.oriented(uv, local_tris, how.get('period'))
        how['flipped'] = flipped
        tried.append(how)
        if flipped == 0:
            found.append((vid, uv, how, local_tris))
    return found, tried


def fitted_candidates(stl, ids, segs, tol=TOL, surface_tol=SURFACE_TOL, curve_tol=CURVE_TOL, margin=MARGIN,
                      log=print):
    """The best passing fit over patchfit's parametrisations (strip only if nothing else passes)."""
    import time
    t_start = time.perf_counter()
    vertices, triangles = stl.vertices, stl.triangles
    cands, tried = parametrisations(vertices, triangles, ids)
    results = []

    def attempt(vid, uv0, how, local_tris):
        if time.perf_counter() - t_start > FIT_BUDGET_S:
            log('  %s: skipped (fit budget of %d s spent)' % (how['kind'], FIT_BUDGET_S))
            return
        try:
            res = fit_with_curves(vertices, triangles, ids, vid, uv0, how, local_tris, segs, tol, surface_tol,
                                  curve_tol, margin, log)
        except (ValueError, RuntimeError, np.linalg.LinAlgError) as exc:
            log('  %s: %s' % (how['kind'], exc))
            return
        results.append(res)
    for c in cands:
        attempt(*c)
        if results and results[-1]['fig']['ok']:
            break                       # the first passing parametrisation (plane, sphere, cylinder, embedding)
    if not any(r['fig']['ok'] for r in results):
        for c in PF.strip_candidates(vertices, triangles, ids, log):
            attempt(*c)
    if not cands:
        log('  no one-to-one parametrisation: %s' % [t.get('kind') for t in tried])
    good = [r for r in results if r['fig']['ok']]
    if not good:
        if results:
            best = min(results, key=lambda r: r['fig'].get('max_mm', 9))
            log('  fitted: none passes (best %s)' % {k: best['fig'].get(k) for k in (
                'parametrisation', 'max_mm', 'border_max_mm', 'surface_to_stl_max_mm', 'grid_turn_max_deg')})
        return []
    best = min(good, key=lambda r: (r['fig']['grid_turn_max_deg'], r['fig']['surface_to_stl_max_mm']))
    return [best]


def fit_with_curves(vertices, triangles, ids, vid, uv0, how, local_tris, segs, tol, surface_tol, curve_tol, margin,
                    log):
    period = how.get('period')
    x_v = vertices[vid]
    n_v = len(x_v)
    x_s, bary_s, rows_s = PF.grid_samples(vertices, triangles, ids, local_tris)
    n_s = len(x_s)
    x_c, uv_c, which, normals, loops = border_samples(segs, vertices, triangles, ids, vid, uv0, local_tris, period)
    x_c, uv_c = x_c.reshape(-1, 3), uv_c.reshape(-1, 2)
    normals = normals.reshape(-1, 3)
    n_c = len(x_c)
    tangent_rows = np.array([k for k in range(n_c) if segs[which[k]].tangent and np.linalg.norm(normals[k]) > 0], int)
    held = (n_v + n_s + tangent_rows, normals[tangent_rows]) if len(tangent_rows) else None
    # parameter scale (parameter units per mm) along the outline
    ends = np.array(PF.outline_of(triangles, ids), int)
    loc = {v: i for i, v in enumerate(vid)}
    a_ = np.vectorize(loc.get)(ends[:, 0])
    b_ = np.vectorize(loc.get)(ends[:, 1])
    du = uv0[a_] - uv0[b_]
    if period:
        du[:, 0] -= period * np.round(du[:, 0] / period)
    scale = float(np.median(np.linalg.norm(du, axis=1) / np.maximum(np.linalg.norm(x_v[a_] - x_v[b_], axis=1), 1e-12)))
    if period:
        allv = np.r_[uv0[:, 1], uv_c[:, 1]]
        lo = np.array([0.0, allv.min() - margin * scale])
        hi = np.array([period, allv.max() + margin * scale])
        outline = np.array([[0.0, lo[1]], [period, lo[1]], [period, hi[1]], [0.0, hi[1]]])
    else:
        allp = np.vstack([uv0, uv_c])
        lo = allp.min(axis=0) - margin * scale
        hi = allp.max(axis=0) + margin * scale
        # the outer loop's polygon (largest area) for the grid checks, through every border vertex
        best = None
        for li in sorted({sg.loop_index for sg in segs}):
            ring = [sg for sg in segs if sg.loop_index == li]
            vpts = np.vstack([sg._pts[:-1] for sg in ring])
            poly = _uv_of_points(vpts, vertices, triangles, ids, vid, uv0, local_tris, period)
            area = 0.5 * float(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) - np.roll(poly[:, 0], -1) * poly[:, 1]))
            if best is None or abs(area) > abs(best[0]):
                best = (area, poly)
        outline = best[1] if best[0] > 0 else best[1][::-1]
    x = np.vstack([x_v, x_s, x_c])
    weights = np.r_[np.ones(n_v), np.full(n_s, PF.SAMPLE_WEIGHT), np.full(n_c, BORDER_WEIGHT)]
    uv_s = PF.sample_params(uv0, local_tris, bary_s, rows_s, period)
    spans = np.maximum(4, np.ceil((hi - lo) / PF.START_SPAN).astype(int))
    best = None
    while True:
        passed = None
        # the roughest smoothing first: if even it misses the vertices or the border, no smoother one meets them at
        # these knots (the same fit is chosen as by trying every smoothing; this only skips the ones that miss)
        uv_all = np.vstack([uv0, uv_s, uv_c])
        surf, uv_fit, dist = PF.fit_points(x, uv_all, lo, hi, spans, PF.LAMBDAS[-1], weights=weights, period=period,
                                           tangent=held)
        dv = dist[:n_v]
        dc = dist[n_v + n_s:] if n_c else np.zeros(1)
        rough = (surf, uv_fit, dist)
        lambdas = PF.LAMBDAS
        if dv.max() > 0.8 * tol or dc.max() > curve_tol:
            log('    %s spans %s: vertices %.4f, border %.4f mm at best' % (
                how['kind'], [int(s) for s in spans], dv.max(), dc.max()))
            if best is None or ('surf' not in best and dv.max() < best['fig'].get('max_mm', 9)):
                best = {'fig': {'ok': False, 'max_mm': float(dv.max()), 'border_max_mm': float(dc.max()),
                                'parametrisation': how['kind'], 'spans': [int(s) for s in spans]}}
            lambdas = ()
        for lam in lambdas:
            uv_all = np.vstack([uv0, uv_s, uv_c])
            if lam == PF.LAMBDAS[-1]:
                surf, uv_fit, dist = rough
            else:
                surf, uv_fit, dist = PF.fit_points(x, uv_all, lo, hi, spans, lam, weights=weights, period=period,
                                                   tangent=held)
            dv = dist[:n_v]
            dc = dist[n_v + n_s:] if n_c else np.zeros(1)
            if dv.max() > 0.8 * tol or dc.max() > curve_tol:
                if lam == PF.LAMBDAS[-1]:
                    log('    %s spans %s: vertices %.4f, border %.4f mm at best' % (
                        how['kind'], [int(s) for s in spans], dv.max(), dc.max()))
                    if best is None or dv.max() < best['fig'].get('max_mm', 9):
                        best = {'fig': {'ok': False, 'max_mm': float(dv.max()), 'border_max_mm': float(dc.max()),
                                        'parametrisation': how['kind'], 'spans': [int(s) for s in spans]}}
                continue
            fig = PF.assess(surf, uv_fit[:n_v], vertices, triangles, ids, vid, local_tris, outline, period)
            fig['surface_to_stl_max_mm'] = float(dist[n_v:n_v + n_s].max())
            fig.update(max_mm=float(dv.max()), rms_mm=float(np.sqrt((dv ** 2).mean())),
                       border_max_mm=float(dc.max()), smoothing=lam, spans=[int(s) for s in spans],
                       poles=list(surf.c.shape[:2]), parametrisation=how['kind'], tangent_rows=int(len(tangent_rows)),
                       border_samples=int(n_c))
            fig['ok'] = bool(fig['surface_to_stl_max_mm'] <= 0.8 * surface_tol and fig['flipped'] == 0
                             and fig['normal_deviation_max_deg'] <= PF.NORMAL_DEV
                             and fig['jacobian_min_over_median'] > 1e-2 and fig['grid_turn_max_deg'] <= PF.GRID_TURN)
            log('    %s spans %s smoothing %g: vertices %.4f, border %.4f, between %.4f mm, normals %.1f deg, '
                'flipped %d, area element %.3f, grid turn %.1f: %s' % (
                    how['kind'], fig['spans'], lam, fig['max_mm'], fig['border_max_mm'], fig['surface_to_stl_max_mm'],
                    fig['normal_deviation_max_deg'], fig['flipped'], fig['jacobian_min_over_median'],
                    fig['grid_turn_max_deg'], 'ok' if fig['ok'] else 'refused'))
            passed = (surf, fig)
            break
        if passed is not None:
            surf, fig = passed
            if fig['ok'] or best is None or not best['fig']['ok']:
                best = {'surf': surf, 'fig': fig}
            if fig['ok']:
                break
        nxt = np.ceil(spans * 1.5).astype(int)
        if ((hi - lo) / nxt).min() < PF.MIN_SPAN or (nxt[0] + 3) * (nxt[1] + 3) > PF.MAX_COEFFS:
            break
        spans = nxt
    if best is None or 'surf' not in best:
        raise ValueError('no fit within %.4f mm of the vertices and %.4f of the border (%s)' % (
            0.8 * tol, curve_tol, how['kind']))
    g = best['surf'].to_occ()
    if RUN_ON_MM > 0:
        # run on straight (C1) past the domain, the surface unchanged on it: Fusion extends a face next to a new
        # one only as far as the new surface goes (grouping v3, lettering v3)
        from margins import extended
        longer = extended(g, RUN_ON_MM)
        if longer is not None:
            g = longer
    return {'kind': 'fitted-' + how['kind'], 'geom': g, 'sense': 1, 'fig': best['fig'], 'surface': best['surf']}
