"""Rewrite OpenCascade's B-spline blend faces as the analytic surfaces they are.

For every B-spline face: for each pair of design surfaces among its neighbours, each blend radius used and each
side, compute the rolling ball's centre (spine point) for points sampled on the face. When the face is that
rolling ball (| |p - c| - r | small) and the spine points lie on a line (cylinder) or a circle (torus), the face's
surface is replaced by the exact cylinder or torus built from the spine; the face keeps its edges (their pcurves
are recomputed on the new surface).

usage: python -I toanalytic.py <in.step> <surfaces.json> <blendfit.json (signs)> <radii comma list> <out.step>
"""
from __future__ import annotations

import json
import math
import sys

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepLib import BRepLib
from OCP.BRepTools import BRepTools, BRepTools_ReShape
from OCP.Geom import Geom_CylindricalSurface, Geom_ToroidalSurface
from OCP.GeomAbs import GeomAbs_BSplineSurface
from OCP.gp import gp_Ax3, gp_Dir, gp_Pnt
from OCP.ShapeFix import ShapeFix_Edge, ShapeFix_Face, ShapeFix_Shape
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_WIRE
from OCP.TopoDS import TopoDS

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
import frlib as fl  # noqa: E402
import geom  # noqa: E402
from analytic import face_points  # noqa: E402
from blendfind import load_surfaces  # noqa: E402
from blendfit import face_surface_index, uv_normal  # noqa: E402
import fastspine  # noqa: E402

FAST_SPINE = __import__('os').environ.get('FEATURE_FAST_FIT', '1') != '0'   # a face's samples' spine points at once

ROLL_TOL = 2e-4          # the B-spline face must be this close to the rolling ball to be recognised
SPINE_TOL = 1e-7         # spine points this close to a line / circle


def neighbours(shape, face_index):
    fmap = fl.mapped(shape, TopAbs_FACE)
    anc = fl.edge_face_map(shape)
    out = set()
    face = fmap.FindKey(face_index + 1)
    for e in fl.items(face, TopAbs_EDGE):
        k = anc.FindIndex(e)
        if k == 0:
            continue
        for f in fl.list_items(anc.FindFromIndex(k)):
            j = fmap.FindIndex(f) - 1
            if j != face_index:
                out.add(j)
    return sorted(out)


def fit_line(c):
    m = c.mean(axis=0)
    u, s, vt = np.linalg.svd(c - m)
    d = vt[0]
    off = (c - m) - np.outer((c - m) @ d, d)
    return m, d, float(np.linalg.norm(off, axis=1).max())


def fit_circle3(c):
    m = c.mean(axis=0)
    u, s, vt = np.linalg.svd(c - m)
    n = vt[2]
    planar = float(np.abs((c - m) @ n).max())
    a, b = vt[0], vt[1]
    xy = np.column_stack([(c - m) @ a, (c - m) @ b])
    cen, r = geom.fit_circle_2d(xy)
    centre = m + cen[0] * a + cen[1] * b
    dev = float(np.abs(np.linalg.norm(c - centre - np.outer((c - centre) @ n, n), axis=1) - r).max())
    return centre, n, r, max(planar, dev)


def recognise(pts, surfs, signs, pairs, radii):
    best = None
    for a, b in pairs:
        sa, sb = surfs[a], surfs[b]
        for r in radii:
            for convex in (True, False):
                sg = -1.0 if convex else 1.0
                ta, tb = sg * r * signs.get(a, 1), sg * r * signs.get(b, 1)
                if FAST_SPINE and len(pts):
                    cs, dead = fastspine.spine_points(pts, sa, sb, ta, tb, return_dead=True)
                    if dead.any():
                        continue            # a sample without a spine point: as the loop below breaks off there
                    res = np.linalg.norm(pts - cs, axis=1) - r
                else:
                    cs, res = [], []
                    for p in pts:
                        c = geom.spine_point(p, sa, sb, ta, tb)
                        if c is None:
                            break
                        cs.append(c)
                        res.append(np.linalg.norm(p - c) - r)
                    if len(cs) < len(pts):
                        continue
                dev = float(np.abs(res).max())
                if best is None or dev < best['roll']:
                    best = {'pair': (a, b), 'radius': r, 'convex': convex, 'roll': dev, 'spine': np.array(cs)}
    return best


def analytic_surface(best):
    c = best['spine']
    r = best['radius']
    m, d, dl = fit_line(c)
    if dl < SPINE_TOL:
        return 'cylinder', Geom_CylindricalSurface(gp_Ax3(gp_Pnt(*map(float, m)), gp_Dir(*map(float, d))), float(r)), dl, \
            {'axis': d, 'point': m, 'radius': r}
    centre, n, R, dc = fit_circle3(c)
    if dc < SPINE_TOL:
        return 'torus', Geom_ToroidalSurface(gp_Ax3(gp_Pnt(*map(float, centre)), gp_Dir(*map(float, n))), float(R), float(r)), dc, \
            {'axis': n, 'point': centre, 'major': R, 'minor': r}
    return None, None, min(dl, dc), None


def rebuild_face(face, surface):
    """the same face (wires, orientation) on another surface."""
    wires = fl.items(face, TopAbs_WIRE)
    outer = BRepTools.OuterWire_s(face)
    maker = BRepBuilderAPI_MakeFace(surface, outer, True)
    for w in wires:
        if not w.IsSame(outer):
            maker.Add(w)
    new = maker.Face()
    fix = ShapeFix_Face(new)
    fix.SetPrecision(1e-7)
    fix.Perform()
    new = fix.Face()
    for e in fl.items(new, TopAbs_EDGE):
        ShapeFix_Edge().FixAddPCurve(e, new, False, 1e-7)
        ShapeFix_Edge().FixSameParameter(e, 1e-7)
    return new


def main():
    src, surf_json, fit_json, radii, out = sys.argv[1:6]
    radii = [float(r) for r in radii.split(',')]
    surfs = load_surfaces(surf_json)
    signs = {int(k): v for k, v in json.load(open(fit_json))['signs'].items()}
    shape = fl.read_step(src)
    solids = fl.items(shape, fl.TopAbs_SOLID)
    shape = solids[0] if len(solids) == 1 else shape       # several bodies: keep them all
    faces = fl.items(shape, TopAbs_FACE)
    fsurf = [face_surface_index(f, surfs)[0] for f in faces]
    reshape = BRepTools_ReShape()
    report = []
    for i, f in enumerate(faces):
        if BRepAdaptor_Surface(f).GetType() != GeomAbs_BSplineSurface:
            continue
        pts = face_points(f, 16)
        nb = [fsurf[j] for j in neighbours(shape, i) if fsurf[j] >= 0]
        nb = sorted(set(nb))
        pairs = [(a, b) for k, a in enumerate(nb) for b in nb[k + 1:]]
        best = recognise(pts, surfs, signs, pairs, radii) if pairs else None
        area, centre = fl.face_area(f)
        row = {'face': i, 'area': area, 'centre': centre, 'neighbour_surfaces': nb}
        if best is None or best['roll'] > ROLL_TOL:
            row['outcome'] = 'not a rolling ball of two design surfaces (best %.2e)' % (best['roll'] if best else -1)
        else:
            kind, surface, dev, params = analytic_surface(best)
            row.update(pair=best['pair'], radius=best['radius'], convex=best['convex'], roll=best['roll'],
                       spine_dev=dev)
            if kind is None:
                row['outcome'] = 'rolling ball r %.3f of S%d/S%d, spine neither line nor circle (%.1e)' % (
                    best['radius'], best['pair'][0], best['pair'][1], dev)
            else:
                new = rebuild_face(f, surface)
                # keep the old face's outward side
                _, n_old = uv_normal(f, centre)
                _, n_new = uv_normal(new, centre)
                if n_old is not None and n_new is not None and n_old @ n_new < 0:
                    new.Reverse()
                reshape.Replace(f, new)
                row.update(outcome='rewritten as %s' % kind, surface=params)
        report.append(row)
        fl.log('face %3d %8.4f mm2 at %s: %s' % (i, area, np.round(centre, 3).tolist(), row['outcome']))
    result = reshape.Apply(shape)
    fix = ShapeFix_Shape(result)
    fix.SetPrecision(1e-7)
    fix.SetMaxTolerance(1e-5)
    fix.Perform()
    result = fix.Shape()
    facts = fl.check(result)
    gaps = fl.stated_gaps(result)
    fl.log('result: %s gap edges %s kinds %s' % (facts, gaps, fl.kind_counts(result)))
    fl.write_step(result, out, 'part')
    json.dump(fl.jsonable({'faces': report, 'result': facts}), open(out + '.json', 'w'), indent=1)


if __name__ == '__main__':
    main()
