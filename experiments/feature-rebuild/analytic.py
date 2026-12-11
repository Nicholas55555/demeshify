"""How far each B-spline face of a STEP lies from the nearest torus, cylinder or sphere whose axis is one of the
design axes (or from a plane): samples points inside the face, fits each candidate with the axis fixed, reports the
best fit's largest deviation. A blend face within ~1e-6 mm of an analytic surface should be written as one.

usage: python -I analytic.py <step> <surfaces.json> [out.json]
"""
from __future__ import annotations

import json
import math
import sys

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_BSplineSurface
from OCP.gp import gp_Pnt2d
from OCP.TopAbs import TopAbs_FACE, TopAbs_IN
from scipy.optimize import least_squares

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
import frlib as fl  # noqa: E402
import geom  # noqa: E402
from blendfind import load_surfaces  # noqa: E402


def face_points(face, n=24):
    s = BRepAdaptor_Surface(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    pts = []
    for u in np.linspace(u0, u1, n):
        for v in np.linspace(v0, v1, n):
            c = BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9)
            if c.State() == TopAbs_IN:
                pts.append(fl.xyz(s.Value(u, v)))
    return np.array(pts)


def axes_of(surfs):
    out = []
    for s in surfs:
        if s['kind'] in ('cylinder', 'cone', 'torus'):
            out.append((geom.unit(s['axis']), np.asarray(s.get('point', s.get('apex')), float)))
        if s['kind'] == 'plane':
            out.append((geom.unit(s['normal']), None))
    uniq = []
    for a, p in out:
        if not any(abs(abs(a @ b) - 1) < 1e-9 and ((p is None and q is None) or (p is not None and q is not None and
                   np.linalg.norm(np.cross(p - q, a)) < 1e-6)) for b, q in uniq):
            uniq.append((a, p))
    return uniq


def fit_torus(pts, axis, point_hint):
    """axis direction fixed; unknowns: axis position (2, in the plane square to the axis), height, R, r."""
    u, v = geom.frame(axis)
    c0 = pts.mean(axis=0) if point_hint is None else point_hint

    q = pts - c0
    rho0 = np.linalg.norm(q - np.outer(q @ axis, axis), axis=1).mean()

    def res(x):
        centre = c0 + x[0] * u + x[1] * v + x[2] * axis
        q = pts - centre
        h = q @ axis
        rho = np.linalg.norm(q - np.outer(h, axis), axis=1)
        return np.hypot(rho - x[3], h) - x[4]
    best = None
    for hz in np.linspace(-15, 15, 7):
        x0 = np.array([0.0, 0.0, hz + float(np.mean((pts - c0) @ axis)), rho0, 1.0])
        try:
            sol = least_squares(res, x0, xtol=1e-15, ftol=1e-15, gtol=1e-15, max_nfev=400)
        except Exception:      # noqa: BLE001
            continue
        if best is None or np.abs(sol.fun).max() < np.abs(best.fun).max():
            best = sol
    x = best.x
    centre = c0 + x[0] * u + x[1] * v + x[2] * axis
    return {'kind': 'torus', 'axis': axis, 'point': centre, 'major': float(x[3]), 'minor': abs(float(x[4]))}, \
        float(np.abs(best.fun).max())


def fit_cylinder(pts, axis):
    s = geom.fit_cylinder_fixed_axis(pts, axis)
    return s, float(geom.distance(s, pts).max())


def main():
    step, surf_json = sys.argv[1], sys.argv[2]
    out = sys.argv[3] if len(sys.argv) > 3 else None
    surfs = load_surfaces(surf_json)
    axes = axes_of(surfs)
    shape = fl.read_step(step)
    rows = []
    for i, f in enumerate(fl.items(shape, TopAbs_FACE)):
        if BRepAdaptor_Surface(f).GetType() != GeomAbs_BSplineSurface:
            continue
        pts = face_points(f)
        area, centre = fl.face_area(f)
        best = (None, 1e9, None)
        for a, p in axes:
            for fitter in ('cylinder', 'torus'):
                try:
                    s, dev = fit_cylinder(pts, a) if fitter == 'cylinder' else fit_torus(pts, a, p)
                except Exception:      # noqa: BLE001
                    continue
                if dev < best[1]:
                    best = (s, dev, fitter)
        s, dev, kind = best
        rows.append({'face': i, 'area': area, 'centre': centre, 'samples': len(pts), 'best': kind, 'deviation': dev,
                     'surface': s})
        fl.log('face %3d area %8.4f centre %s: best %s %s, max deviation %.2e mm' % (
            i, area, centre.round(3).tolist(), kind, geom.describe(s) if s else '', dev))
    if out:
        json.dump(fl.jsonable(rows), open(out, 'w'), indent=1)


if __name__ == '__main__':
    main()
