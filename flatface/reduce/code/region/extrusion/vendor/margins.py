"""Surface margins: a new face's B-spline continued straight (C1) past each of its four sides.

The grouping pass's free-form faces end exactly at their edges (their sides are the surface's boundary rows of
poles). To offset a face next to one, Fusion has to extend the neighbour; where it had to extrapolate a small face it
failed (NO_VERT). Each side gets one straight span instead: the end knot drops to multiplicity = degree, so the side
stays a row of poles and the face's edges stay on the surface exactly; the span's poles continue the last two rows in
a line, spaced so the derivative across the side is the same on both sides. B-spline local support keeps the surface
on the old domain unchanged, parameter by parameter, so every edge keeps its curve on the face.
"""
import numpy as np
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.Geom import Geom_BSplineSurface
from OCP.TColgp import TColgp_Array2OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt

EXTEND_MM = 1.0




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
