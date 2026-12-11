"""extend_faces.py <in.step> <faces.json> <out.step> [--mm 1.0] [--report out.json]

Gives every B-spline face the pass made (faces.json from faces_for_fusion.py, `made` new) a surface that runs on past
its edges. The free-form faces' surfaces end exactly at their edges (their sides are the boundary rows of poles).
To offset a face next to one, Fusion has to extend the neighbour, and where it extrapolates a small face it failed
(NO_VERT): a +0.2 mm offset of big planes on Right magazine rear and Right magazine, with new faces of 0.08-3.9 mm2
along their edges, where v0.5.16 had facets.

The extension, at each of the four sides: the end knot drops to multiplicity = degree (the side stays a row of poles,
so the face's edges stay on the surface exactly) and one straight span follows, its poles continuing the last two rows
in a line, spaced so the derivative across the side is the same on both sides (C1). B-spline local support keeps the
surface on the old domain unchanged, parameter by parameter, so every edge keeps its curve on the face. The face is
trimmed by its edges as before; only the surface beyond them is new (about `mm` long, straight, so stable even for a
tiny face).

Checks: the surface on the old domain unchanged (sampled, 1e-9 mm) and the face valid on it, else that face is put
back; the shape valid as before, with the same volume (adaptive integration, 1e-5 relative) and the same faces; else
the input is written unchanged. The written file is read back and checked.
"""
import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from brep_index import read_step  # noqa: E402
from OCP.BRep import BRep_Builder, BRep_Tool  # noqa: E402
from OCP.BRepAdaptor import BRepAdaptor_Surface  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy  # noqa: E402
from OCP.BRepCheck import BRepCheck_Analyzer  # noqa: E402
from OCP.BRepGProp import BRepGProp  # noqa: E402
from OCP.Geom import Geom_BSplineSurface  # noqa: E402
from OCP.GeomAbs import GeomAbs_BSplineSurface  # noqa: E402
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf  # noqa: E402
from OCP.GProp import GProp_GProps  # noqa: E402
from OCP.IFSelect import IFSelect_RetDone  # noqa: E402
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer  # noqa: E402
from OCP.TColgp import TColgp_Array2OfPnt  # noqa: E402
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal  # noqa: E402
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID  # noqa: E402
from OCP.TopExp import TopExp, TopExp_Explorer  # noqa: E402
from OCP.TopTools import TopTools_IndexedMapOfShape  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402

EXTEND_MM = 1.0


def _mapped(shape, kind):
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, m)
    return m


def _volume(shape):
    """Volume by adaptive integration (relative precision 1e-9), so that new knot spans in a surface, which move the
    fixed-order quadrature by up to a few 1e-7 relative, do not read as a change."""
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g, 1e-9)
    return g.Mass()


def surface_data(s):
    """Poles (nu, nv, 3), flat u and v knots, degrees of a non-rational B-spline surface."""
    P = np.array([[s.Pole(i, j).Coord() for j in range(1, s.NbVPoles() + 1)] for i in range(1, s.NbUPoles() + 1)])

    def flat(n, knot, mult):
        out = []
        for i in range(1, n + 1):
            out += [knot(i)] * mult(i)
        return np.array(out)
    U = flat(s.NbUKnots(), s.UKnot, s.UMultiplicity)
    V = flat(s.NbVKnots(), s.VKnot, s.VMultiplicity)
    return P, U, V, s.UDegree(), s.VDegree()


def make_surface(P, U, V, du, dv):
    def km(flat):
        ks, ms = [], []
        for k in flat:
            if ks and abs(k - ks[-1]) < 1e-14:
                ms[-1] += 1
            else:
                ks.append(float(k))
                ms.append(1)
        a, b = TColStd_Array1OfReal(1, len(ks)), TColStd_Array1OfInteger(1, len(ks))
        for i, (k, m) in enumerate(zip(ks, ms)):
            a.SetValue(i + 1, k)
            b.SetValue(i + 1, m)
        return a, b
    poles = TColgp_Array2OfPnt(1, P.shape[0], 1, P.shape[1])
    for i in range(P.shape[0]):
        for j in range(P.shape[1]):
            poles.SetValue(i + 1, j + 1, gp_Pnt(*map(float, P[i, j])))
    ku, mu = km(U)
    kv, mv = km(V)
    return Geom_BSplineSurface(poles, ku, kv, mu, mv, du, dv)


def _extend_axis0(P, flat, deg, length, at_end):
    """Continue the pole rows along axis 0 by one straight C1 span of about `length` mm."""
    if at_end:
        last, prev = P[-1], P[-2]
        width = flat[-1] - flat[-(deg + 2)]
    else:
        last, prev = P[0], P[1]
        width = flat[deg + 1] - flat[0]
    d = last - prev
    mean = float(np.linalg.norm(d, axis=-1).mean())
    if mean < 1e-12 or width <= 0:
        return P, flat
    lam = length / (deg * mean)              # pole steps of lam * d; the span is deg steps long
    span = lam * width                       # parameter length giving the same derivative magnitude (C1)
    rows = np.array([last + (j * lam) * d for j in range(1, deg + 1)])
    if at_end:
        return np.concatenate([P, rows]), np.r_[flat[:-1], [flat[-1] + span] * (deg + 1)]
    return np.concatenate([rows[::-1], P]), np.r_[[flat[0] - span] * (deg + 1), flat[1:]]


def extended(s, length=EXTEND_MM):
    """The surface s continued straight (C1) by about `length` mm past each of its four sides, unchanged on its
    domain. None if s is rational or its ends are not clamped (multiplicity degree + 1)."""
    if s.IsURational() or s.IsVRational():
        return None
    P, U, V, du, dv = surface_data(s)
    for flat, deg in ((U, du), (V, dv)):
        if not (np.allclose(flat[:deg + 1], flat[0], atol=0) and np.allclose(flat[-deg - 1:], flat[-1], atol=0)):
            return None
    P, U = _extend_axis0(P, U, du, length, True)
    P, U = _extend_axis0(P, U, du, length, False)
    Q = np.transpose(P, (1, 0, 2))
    Q, V = _extend_axis0(Q, V, dv, length, True)
    Q, V = _extend_axis0(Q, V, dv, length, False)
    return make_surface(np.transpose(Q, (1, 0, 2)), U, V, du, dv)


def on_face(face, point, limit=1e-5):
    proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, point)), BRep_Tool.Surface_s(face))
    return proj.NbPoints() > 0 and proj.LowerDistance() <= limit


def extend_face(face, length):
    """Swap the extended surface into the face in place, the edges keeping their curves on it. A report dict."""
    old = BRep_Tool.Surface_s(face)
    u0, u1, v0, v1 = old.Bounds()
    new = extended(old, length)
    if new is None:
        return {'outcome': 'kept: rational or not clamped'}
    U = np.linspace(u0, u1, 9)
    V = np.linspace(v0, v1, 9)
    dev = max(new.Value(float(u), float(v)).Distance(old.Value(float(u), float(v))) for u in U for v in V)
    if dev > 1e-9:
        return {'outcome': 'kept: the extension moved the surface by %.1e mm' % dev}
    loc = face.Location()
    pcurves = []
    explorer = TopExp_Explorer(face, TopAbs_EDGE)
    while explorer.More():
        edge = TopoDS.Edge_s(explorer.Current())
        if BRep_Tool.IsClosed_s(edge, face):
            return {'outcome': 'kept: a seam on the face'}
        c, first, last = BRep_Tool.CurveOnSurface_s(edge, face, 0.0, 0.0), None, None
        if c is None:
            return {'outcome': 'kept: an edge without a curve on the face'}
        pcurves.append((edge, c, BRep_Tool.Tolerance_s(edge)))
        explorer.Next()
    builder = BRep_Builder()
    builder.UpdateFace(face, new, loc, BRep_Tool.Tolerance_s(face))
    for edge, c, tol in pcurves:
        builder.UpdateEdge(edge, c, face, tol)
    if not BRepCheck_Analyzer(face).IsValid():          # put the face back as it was
        builder.UpdateFace(face, old, loc, BRep_Tool.Tolerance_s(face))
        for edge, c, tol in pcurves:
            builder.UpdateEdge(edge, c, face, tol)
        return {'outcome': 'kept: the face was not valid on the extended surface'}
    nb = new.Bounds()
    return {'outcome': 'extended', 'bounds_before': [round(x, 6) for x in (u0, u1, v0, v1)],
            'bounds_after': [round(x, 6) for x in nb]}


def main():
    args = sys.argv[1:]
    length, report_path = EXTEND_MM, None
    if '--mm' in args:
        k = args.index('--mm')
        length = float(args[k + 1])
        del args[k:k + 2]
    if '--report' in args:
        k = args.index('--report')
        report_path = args[k + 1]
        del args[k:k + 2]
    if len(args) != 3:
        raise SystemExit(__doc__.split('\n\n')[0])
    in_path, faces_path, out_path = args
    started = time.perf_counter()
    listed = json.load(open(faces_path, encoding='utf-8'))
    shape = read_step(in_path)
    copy = BRepBuilderAPI_Copy(shape).Shape()
    faces = _mapped(copy, TopAbs_FACE)
    report = {'mm': length, 'faces': faces.Extent(), 'records': []}
    for entry in listed['new_faces']:
        if entry.get('made', 'new') != 'new' or entry['kind'] != 'bspline':
            continue
        index = entry['index'] + 1
        face = TopoDS.Face_s(faces.FindKey(index)) if index <= faces.Extent() else None
        if face is None or not on_face(face, entry['point_mm']):
            face = None
            for j in range(1, faces.Extent() + 1):
                f = TopoDS.Face_s(faces.FindKey(j))
                if BRepAdaptor_Surface(f).GetType() == GeomAbs_BSplineSurface and on_face(f, entry['point_mm']):
                    face, index = f, j
                    break
        if face is None:
            report['records'].append({'face': entry['index'], 'outcome': 'not found'})
            continue
        record = extend_face(face, length)
        record['face'] = index - 1
        report['records'].append(record)
    done = sum(1 for r in report['records'] if r['outcome'] == 'extended')
    valid_before, valid_after = BRepCheck_Analyzer(shape).IsValid(), BRepCheck_Analyzer(copy).IsValid()
    vol_before, vol_after = _volume(shape), _volume(copy)
    report.update({'extended': done, 'valid_before': valid_before, 'valid_after': valid_after,
                   'volume_before_mm3': round(vol_before, 6), 'volume_after_mm3': round(vol_after, 6)})
    result = copy
    if (valid_before and not valid_after) or abs(vol_after - vol_before) > 1e-5 * max(1.0, abs(vol_before)):
        report['result'] = 'input kept: the extended shape was %s' % (
            'not valid' if valid_before and not valid_after else 'off in volume')
        result = shape
    else:
        report['result'] = 'extended %d faces' % done
    writer = STEPControl_Writer()
    writer.Transfer(result, STEPControl_AsIs)
    if writer.Write(out_path) != IFSelect_RetDone:
        raise SystemExit('cannot write ' + out_path)
    again = read_step(out_path)
    report.update({'reread_valid': BRepCheck_Analyzer(again).IsValid(),
                   'reread_solids': _mapped(again, TopAbs_SOLID).Extent(),
                   'reread_faces': _mapped(again, TopAbs_FACE).Extent(),
                   'reread_volume_mm3': round(_volume(again), 6), 'seconds': round(time.perf_counter() - started, 2)})
    kept = [r for r in report['records'] if r['outcome'] != 'extended']
    print('%s: %s; %d kept (%s); valid %s -> %s; volume %.4f -> %.4f mm3; reread valid %s, %d solid(s), %d faces; %.1f s' % (
        os.path.basename(out_path), report['result'], len(kept), sorted(set(r['outcome'] for r in kept)),
        valid_before, valid_after, vol_before, report['reread_volume_mm3'], report['reread_valid'],
        report['reread_solids'], report['reread_faces'], report['seconds']))
    if report_path:
        with open(report_path, 'w', encoding='utf-8') as fh:
            json.dump(report, fh, indent=1)


if __name__ == '__main__':
    main()
