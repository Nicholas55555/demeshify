"""Write a STEP's blend faces as Fusion writes its own: plain (non-rational) C2 bicubic B-splines.

usage: python -I bicubic_step.py <in.step> <out.step> [--tolerance mm] [--report out.json]
library: refit_shape(shape, tolerance) -> (shape, report); refit_step(in_path, out_path, tolerance) -> report

Why: Fusion deletes and edits a fillet only when it recognises it. Its own fillets, round-tripped through STEP, are
plain C2 bicubic B-splines that are up to 4 um off the true rolling ball, with edges up to 4 um tolerant, and they
delete. OpenCascade writes the same fillets as rational B-splines of degree 2 x 12 or so, just as accurate, and
Fusion did not recognise them. Refitted as plain bicubics (same shape within 1.4 um), the same corner deleted like
Fusion's own (release/face-reduction/experiments/a-refillet, step 4 in RESULTS.md and fusion/FUSION_CHECK.md).

What it does, face by face, for every B-spline face that is rational or of a degree above 3:
- samples the surface on a grid of its own parameters over the face (and a little beyond), fits a non-rational C2
  bicubic B-spline through the grid (GeomAPI_PointsToBSplineSurface, evenly spaced parameters), and scales its knots
  onto the same parameter range, making the grid finer until the new surface is within `tolerance` of the old one;
- swaps the surface into the face in place (BRep_Builder.UpdateFace), keeps the edges' 3D curves, and gives them
  their curves on the new surface: the old ones where the two surfaces agree parameter by parameter, else by
  projection; then sets each edge's tolerance to what it now needs (BRepLib.SameParameter);
- a face closed on itself (a seam) gets a surface over exactly that turn, made closed (its first and last rows of
  poles one); a degenerate edge (a side of the face shrunk to a point) gets that side's row of poles all on the
  point, and keeps its curve on the face;
- keeps the face as it was if anything looks wrong: no fit within tolerance, an invalid face, a normal that turned
  over, an edge tolerance above the larger of 2 x `tolerance` and what it had, a seam or a degenerate edge that is
  not along a side of the face.
Then the whole shape must be valid and its volume within the faces' area x tolerance of the old; else the original
shape is returned. Every face's outcome is in the report.
"""
import json
import math
import os
import sys
import time

import numpy as np
from OCP.Approx import Approx_IsoParametric
from OCP.BRep import BRep_Builder, BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepLib import BRepLib
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_BSplineSurface, GeomAbs_C2
from OCP.GeomAPI import GeomAPI_PointsToBSplineSurface, GeomAPI_ProjectPointOnSurf
from OCP.GeomLProp import GeomLProp_SLProps
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.ShapeFix import ShapeFix_Edge
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TColgp import TColgp_Array2OfPnt
from OCP.TColStd import TColStd_Array1OfReal
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape

TOLERANCE = 1e-3            # mm: the new surface stays this close to the old one
MARGIN = 0.01               # share of the face's parameter range the new surface reaches beyond it on each side
GRIDS = (9, 13, 17, 25, 33, 49, 65)
KEEP_PCURVES = 0.1          # where the surfaces agree parameter by parameter within this share of the tolerance,
                            # the edges keep their curves on the face (else they are projected)


def read_step(path):
    reader = STEPControl_Reader()
    if reader.ReadFile(path) != IFSelect_RetDone:
        raise ValueError('could not read %s' % path)
    reader.TransferRoots()
    return reader.OneShape()


def write_step(shape, path):
    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    if writer.Write(path) != IFSelect_RetDone:
        raise ValueError('could not write %s' % path)


def _mapped(shape, kind):
    found = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, found)
    return found


def _edges(face):
    found = _mapped(face, TopAbs_EDGE)
    return [TopoDS.Edge_s(found.FindKey(index)) for index in range(1, found.Extent() + 1)]


def _volume(shape):
    """The volume by adaptive integration to a relative 1e-9: the default rule is off by about 4 mm3 in 6,300 on a
    rational torus, more than a refit changes it."""
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, 1e-9, False, False)
    return props.Mass()


def _area(face):
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    return props.Mass()


def _fit(surface, bounds, count, tolerance):
    """A C2 bicubic through a count x count grid of the surface at evenly spaced parameters, its knots scaled onto the
    same range (so that it has, as nearly as it can, the old surface's parameters)."""
    u0, u1, v0, v1 = bounds
    grid = TColgp_Array2OfPnt(1, count, 1, count)
    for i, u in enumerate(np.linspace(u0, u1, count), start=1):
        for j, v in enumerate(np.linspace(v0, v1, count), start=1):
            grid.SetValue(i, j, surface.Value(float(u), float(v)))
    fit = GeomAPI_PointsToBSplineSurface(grid, Approx_IsoParametric, 3, 3, GeomAbs_C2, tolerance / 4)
    if not fit.IsDone():
        return None
    new = fit.Surface()
    if new.UDegree() != 3 or new.VDegree() != 3 or new.IsURational() or new.IsVRational():
        return None
    for numbers, set_knots, low, high in ((
            (new.NbUKnots(), new.UKnot), new.SetUKnots, u0, u1), ((new.NbVKnots(), new.VKnot), new.SetVKnots, v0, v1)):
        number, knot = numbers
        first, last = knot(1), knot(number)
        knots = TColStd_Array1OfReal(1, number)
        for k in range(1, number + 1):
            knots.SetValue(k, low + (knot(k) - first) / (last - first) * (high - low))
        set_knots(knots)
    return new


def _samples(bounds, count):
    """Parameters between the grid's own (where a fit through it strays most) and along the outline."""
    u0, u1, v0, v1 = bounds
    inside = [(u, v) for u in np.linspace(u0, u1, 2 * count - 1)[1::2] for v in np.linspace(v0, v1, 2 * count - 1)[1::2]]
    rim = [(u, v) for u in (u0, u1) for v in np.linspace(v0, v1, 4 * count)]
    rim += [(u, v) for v in (v0, v1) for u in np.linspace(u0, u1, 4 * count)]
    return inside + rim


def _gaps(old, new, bounds, count):
    """(largest distance parameter by parameter, largest distance in space) of the old surface from the new one. The
    second is measured only when the first is above nothing: it is never larger."""
    spots = _samples(bounds, count)
    by_parameter = max(old.Value(float(u), float(v)).Distance(new.Value(float(u), float(v))) for u, v in spots)
    return by_parameter, spots


def _shape_gap(old, new, spots, limit):
    projector = GeomAPI_ProjectPointOnSurf()
    nu0, nu1, nv0, nv1 = new.Bounds()
    projector.Init(new, nu0, nu1, nv0, nv1)
    worst = 0.0
    for u, v in spots:
        projector.Perform(old.Value(float(u), float(v)))
        if not projector.IsDone() or projector.NbPoints() == 0:
            return math.inf
        worst = max(worst, projector.LowerDistance())
        if worst > limit:
            return worst
    return worst


def _constrain(new, closed, poles):
    """Make the fitted surface closed where the old one was, and collapse it to a point where the old one did.
    `closed`: 'u' and/or 'v', the ways the face is closed on itself; its first and last rows of poles that way
    become one (their mean), so its two sides are the same curve. `poles`: side ('u0', 'u1', 'v0', 'v1') -> the
    point a whole side shrinks to (a degenerate edge); that side's row of poles all go there."""
    from OCP.gp import gp_Pnt

    count_u, count_v = new.NbUPoles(), new.NbVPoles()

    def mean(a, b):
        return gp_Pnt((a.X() + b.X()) / 2, (a.Y() + b.Y()) / 2, (a.Z() + b.Z()) / 2)

    if 'u' in closed:
        for j in range(1, count_v + 1):
            middle = mean(new.Pole(1, j), new.Pole(count_u, j))
            new.SetPole(1, j, middle)
            new.SetPole(count_u, j, middle)
    if 'v' in closed:
        for i in range(1, count_u + 1):
            middle = mean(new.Pole(i, 1), new.Pole(i, count_v))
            new.SetPole(i, 1, middle)
            new.SetPole(i, count_v, middle)
    for side, point in poles.items():
        if side in ('u0', 'u1'):
            i = 1 if side == 'u0' else count_u
            for j in range(1, count_v + 1):
                new.SetPole(i, j, point)
        else:
            j = 1 if side == 'v0' else count_v
            for i in range(1, count_u + 1):
                new.SetPole(i, j, point)
    return new


def refit_surface(surface, bounds, tolerance=TOLERANCE, closed=(), poles=None, need_parameters=False):
    """(new surface, distance in space, distance by parameter) for the first grid that fits within tolerance, or
    (None, best distance, None). `closed` and `poles` as for _constrain. With `need_parameters`, the fit must also
    agree with the old surface parameter by parameter within tolerance (the face keeps its edges' curves on it)."""
    best = math.inf
    for count in GRIDS:
        new = _fit(surface, bounds, count, tolerance)
        if new is None:
            continue
        if closed or poles:
            new = _constrain(new, closed, poles or {})
        by_parameter, spots = _gaps(surface, new, bounds, count)
        if by_parameter <= tolerance:
            return new, by_parameter, by_parameter
        if need_parameters:
            best = min(best, by_parameter)
            continue
        in_space = _shape_gap(surface, new, spots, tolerance)
        best = min(best, in_space)
        if in_space <= tolerance:
            return new, in_space, by_parameter
    return None, best, None


def _normal_at(surface, u, v):
    props = GeomLProp_SLProps(surface, float(u), float(v), 1, 1e-9)
    if not props.IsNormalDefined():
        return None
    normal = props.Normal()
    return np.array([normal.X(), normal.Y(), normal.Z()])


def _save(face):
    """What swapping the surface changes on a face, to put back. A seam's two curves are read through the face
    turned forward: BRep_Tool.CurveOnSurface turns the edge round for a reversed face, BRep_Builder.UpdateEdge does
    not, so reading them through a reversed face and writing them back would swap them."""
    saved = []
    forward = TopoDS.Face_s(face.Oriented(TopAbs_FORWARD))
    for edge in _edges(face):
        if BRep_Tool.IsClosed_s(edge, face):
            curves = (BRep_Tool.CurveOnSurface_s(TopoDS.Edge_s(edge.Oriented(TopAbs_FORWARD)), forward, 0.0, 0.0),
                      BRep_Tool.CurveOnSurface_s(TopoDS.Edge_s(edge.Oriented(TopAbs_REVERSED)), forward, 0.0, 0.0))
        else:
            curves = (BRep_Tool.CurveOnSurface_s(edge, face, 0.0, 0.0), None)
        saved.append((edge, curves, BRep_Tool.Tolerance_s(edge)))
    return BRep_Tool.Surface_s(face), BRep_Tool.Tolerance_s(face), saved


def _swap(face, surface, saved, keep):
    """Put the surface into the face. With `keep`, every edge keeps its curves on the face (the two surfaces have
    the same parameters); else they are projected anew, a seam's two at once. A degenerate edge (a side of the face
    shrunk to a point) has no 3D curve to project: it always keeps its curve on the face, which runs along the side
    of the parameter rectangle that the new surface collapses there too."""
    builder = BRep_Builder()
    fixer = ShapeFix_Edge()
    for edge, _, _ in saved[2]:
        fixer.FixRemovePCurve(edge, face)
    builder.UpdateFace(face, surface, face.Location(), BRep_Tool.Tolerance_s(face))
    for edge, (one, two), tolerance in saved[2]:
        if keep or BRep_Tool.Degenerated_s(edge):
            if two is None:
                builder.UpdateEdge(edge, one, face, tolerance)
            else:                                      # the first curve goes with the edge's forward orientation
                builder.UpdateEdge(TopoDS.Edge_s(edge.Oriented(TopAbs_FORWARD)), one, two, face, tolerance)
        else:
            fixer.FixAddPCurve(edge, face, two is not None, 1e-7)
    for edge, _, _ in saved[2]:
        if not BRep_Tool.Degenerated_s(edge):
            fixer.FixSameParameter(edge)
    BRepLib.SameParameter_s(face, 1e-7)


def _restore(face, saved):
    surface, tolerance, curves = saved
    builder = BRep_Builder()
    fixer = ShapeFix_Edge()
    for edge in _edges(face):
        fixer.FixRemovePCurve(edge, face)
    builder.UpdateFace(face, surface, face.Location(), tolerance)
    for edge, (one, two), edge_tolerance in curves:
        if two is None:
            builder.UpdateEdge(edge, one, face, edge_tolerance)
        else:
            builder.UpdateEdge(TopoDS.Edge_s(edge.Oriented(TopAbs_FORWARD)), one, two, face, edge_tolerance)
        builder.UpdateEdge(edge, edge_tolerance)


def refit_face(face, tolerance=TOLERANCE):
    """Refit one face in place. Returns a report dict; 'outcome' is 'refitted' or why it was kept."""
    adaptor = BRepAdaptor_Surface(face)
    record = {'area_mm2': round(_area(face), 6)}
    if adaptor.GetType() != GeomAbs_BSplineSurface:
        return {**record, 'outcome': 'not a B-spline'}
    spline = adaptor.BSpline()
    record.update({'before': '%d x %d poles, degree %d x %d%s' % (
        spline.NbUPoles(), spline.NbVPoles(), spline.UDegree(), spline.VDegree(),
        ', rational' if spline.IsURational() or spline.IsVRational() else '')})
    if not (spline.IsURational() or spline.IsVRational() or spline.UDegree() > 3 or spline.VDegree() > 3):
        return {**record, 'outcome': 'already a plain bicubic or lower'}
    edges = _edges(face)
    old = BRep_Tool.Surface_s(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    U0, U1, V0, V1 = old.Bounds()
    # A face closed on itself: its seam's two curves on the face lie a whole turn apart, along u or along v. The new
    # surface spans exactly that turn and is made closed there.
    closed = set()
    for edge in edges:
        if not BRep_Tool.IsClosed_s(edge, face) or BRep_Tool.Degenerated_s(edge):
            continue
        first, last = BRep_Tool.Range_s(edge)
        one = BRep_Tool.CurveOnSurface_s(TopoDS.Edge_s(edge.Oriented(TopAbs_FORWARD)), face, 0.0, 0.0).Value((first + last) / 2)
        two = BRep_Tool.CurveOnSurface_s(TopoDS.Edge_s(edge.Oriented(TopAbs_REVERSED)), face, 0.0, 0.0).Value((first + last) / 2)
        way = 'u' if abs(one.X() - two.X()) > abs(one.Y() - two.Y()) else 'v'
        span = (u1 - u0) if way == 'u' else (v1 - v0)
        apart = abs(one.X() - two.X()) if way == 'u' else abs(one.Y() - two.Y())
        if abs(apart - span) > 1e-6 * max(1.0, span):
            return {**record, 'outcome': 'kept: its seam does not run along a side of the face'}
        closed.add(way)
    # A degenerate edge: a whole side of the face's parameter rectangle shrunk to one point. The new surface's row
    # of poles on that side all go to that point.
    poles = {}
    for edge in edges:
        if not BRep_Tool.Degenerated_s(edge):
            continue
        curve = BRep_Tool.CurveOnSurface_s(edge, face, 0.0, 0.0)
        first, last = BRep_Tool.Range_s(edge)
        spots = [curve.Value(first + share * (last - first)) for share in (0.0, 0.5, 1.0)]
        us, vs = [spot.X() for spot in spots], [spot.Y() for spot in spots]
        if max(us) - min(us) <= 1e-9 * max(1.0, u1 - u0) and min(abs(us[0] - u0), abs(us[0] - u1)) <= 1e-9 * max(1.0, u1 - u0):
            side = 'u0' if abs(us[0] - u0) <= abs(us[0] - u1) else 'u1'
        elif max(vs) - min(vs) <= 1e-9 * max(1.0, v1 - v0) and min(abs(vs[0] - v0), abs(vs[0] - v1)) <= 1e-9 * max(1.0, v1 - v0):
            side = 'v0' if abs(vs[0] - v0) <= abs(vs[0] - v1) else 'v1'
        else:
            return {**record, 'outcome': 'kept: a degenerate edge that is not a side of the face'}
        poles[side] = BRep_Tool.Pnt_s(TopExp.FirstVertex_s(edge))
    # the new surface reaches a little beyond the face, but not past a seam or a degenerate side
    du, dv = MARGIN * (u1 - u0), MARGIN * (v1 - v0)
    bounds = (u0 if 'u' in closed or 'u0' in poles else max(U0, u0 - du),
              u1 if 'u' in closed or 'u1' in poles else min(U1, u1 + du),
              v0 if 'v' in closed or 'v0' in poles else max(V0, v0 - dv),
              v1 if 'v' in closed or 'v1' in poles else min(V1, v1 + dv))
    constrained = bool(closed or poles)
    new, in_space, by_parameter = refit_surface(old, bounds, tolerance, closed, poles)
    if new is None:
        return {**record, 'outcome': 'kept: no bicubic within tolerance (best %.2e mm)' % in_space}
    if closed or poles:
        record['constrained'] = sorted('closed in ' + way for way in closed) + sorted('point at ' + side for side in poles)
    before = [(edge, BRep_Tool.Tolerance_s(edge)) for edge in edges]
    before_edges = max(tolerance_before for _, tolerance_before in before)
    middle = ((bounds[0] + bounds[1]) / 2, (bounds[2] + bounds[3]) / 2)
    normal_old, normal_new = _normal_at(old, *middle), _normal_at(new, *middle)
    saved = _save(face)
    # A face with a seam or a degenerate side always keeps its edges' curves: projecting onto a closed surface that is
    # not periodic can put a seam's curve on the wrong side of the turn. A rational surface's parameters are only C1
    # at its knots, so the bicubic follows them to a few um at most; what that costs the edges shows in their
    # tolerances, which are checked below like any other face's.
    keep = constrained or (by_parameter is not None and by_parameter <= KEEP_PCURVES * tolerance)
    _swap(face, new, saved, keep)
    after_edges = max(BRep_Tool.Tolerance_s(edge) for edge in _edges(face))
    # each edge may end up no looser than the larger of what it had and twice the tolerance, with the fit's own
    # tolerance to spare (an edge that was already loose stays as loose, give or take the refit)
    worse = [BRep_Tool.Tolerance_s(edge) for edge, had in before
             if BRep_Tool.Tolerance_s(edge) > max(had, 2 * tolerance) + tolerance]
    problem = None
    if normal_old is not None and normal_new is not None and float(normal_old @ normal_new) < 0.5:
        problem = 'its normal turned over'
    elif worse:
        problem = 'an edge would need a tolerance of %.1e mm' % max(worse)
    elif not BRepCheck_Analyzer(face).IsValid():
        problem = 'the face was not valid'
    if problem:
        _restore(face, saved)
        return {**record, 'outcome': 'kept: ' + problem}
    return {**record, 'outcome': 'refitted', 'after': '%d x %d poles, degree 3 x 3' % (new.NbUPoles(), new.NbVPoles()),
            'distance_mm': float('%.3g' % in_space), 'edges_kept_their_curves': keep,
            'edge_tolerance_before_mm': float('%.3g' % before_edges), 'edge_tolerance_after_mm': float('%.3g' % after_edges)}


def refit_shape(shape, tolerance=TOLERANCE):
    """A copy of the shape with its rational or higher-degree B-spline faces refitted (see the module). Returns
    (shape, report). The original shape comes back, unchanged, when the result is invalid or its volume is off."""
    started = time.perf_counter()
    copy = BRepBuilderAPI_Copy(shape).Shape()
    faces = _mapped(copy, TopAbs_FACE)
    report = {'tolerance_mm': tolerance, 'faces': faces.Extent(), 'candidates': []}
    changed_area = 0.0
    for index in range(1, faces.Extent() + 1):
        face = TopoDS.Face_s(faces.FindKey(index))
        if BRepAdaptor_Surface(face).GetType() != GeomAbs_BSplineSurface:
            continue
        record = refit_face(face, tolerance)
        if record['outcome'] == 'already a plain bicubic or lower':
            continue
        record['face'] = index - 1
        report['candidates'].append(record)
        if record['outcome'] == 'refitted':
            changed_area += record['area_mm2']
    refitted = sum(1 for record in report['candidates'] if record['outcome'] == 'refitted')
    report['refitted'] = refitted
    report['kept'] = len(report['candidates']) - refitted
    if refitted:
        valid_before, valid_after = BRepCheck_Analyzer(shape).IsValid(), BRepCheck_Analyzer(copy).IsValid()
        volume_before, volume_after = _volume(shape), _volume(copy)
        allowed = max(1e-6, 2 * changed_area * tolerance)
        report.update({'valid_before': valid_before, 'valid_after': valid_after,
                       'volume_before_mm3': round(volume_before, 6), 'volume_after_mm3': round(volume_after, 6),
                       'volume_change_allowed_mm3': float('%.3g' % allowed)})
        if (valid_before and not valid_after) or abs(volume_after - volume_before) > allowed:
            report['result'] = 'original kept: the refitted shape was %s' % (
                'not valid' if valid_before and not valid_after else 'off in volume')
            report['seconds'] = round(time.perf_counter() - started, 2)
            return shape, report
    report['result'] = 'refitted %d face(s)' % refitted if refitted else 'nothing to refit'
    report['seconds'] = round(time.perf_counter() - started, 2)
    return copy, report


def refit_step(in_path, out_path, tolerance=TOLERANCE):
    """Read, refit and write; the written file is read back and checked. Returns the report."""
    shape = read_step(in_path)
    result, report = refit_shape(shape, tolerance)
    write_step(result, out_path)
    again = read_step(out_path)
    report.update({'input': os.path.basename(in_path), 'output': os.path.basename(out_path),
                   'reread_valid': BRepCheck_Analyzer(again).IsValid(),
                   'reread_solids': _mapped(again, TopAbs_SOLID).Extent(),
                   'reread_faces': _mapped(again, TopAbs_FACE).Extent()})
    return report


def main():
    args = sys.argv[1:]
    tolerance, report_path = TOLERANCE, None
    if '--tolerance' in args:
        k = args.index('--tolerance')
        tolerance = float(args[k + 1])
        del args[k:k + 2]
    if '--report' in args:
        k = args.index('--report')
        report_path = args[k + 1]
        del args[k:k + 2]
    if len(args) != 2:
        raise SystemExit(__doc__.split('\n\n')[1])
    report = refit_step(args[0], args[1], tolerance)
    for record in report['candidates']:
        print('face %d (%.3f mm2, %s): %s%s%s' % (record['face'], record['area_mm2'], record.get('before', ''),
                                                record['outcome'], (' -> %s, within %.1e mm, edges %.1e -> %.1e mm' % (
                                                    record['after'], record['distance_mm'], record['edge_tolerance_before_mm'],
                                                    record['edge_tolerance_after_mm'])) if record['outcome'] == 'refitted' else '',
                                                (' [%s]' % ', '.join(record['constrained'])) if record.get('constrained') else ''))
    print('%s; %d faces; valid %s -> %s; volume %s -> %s mm3; reread: valid %s, %d solid(s), %d faces; %.1f s' % (
        report['result'], report['faces'], report.get('valid_before'), report.get('valid_after'),
        report.get('volume_before_mm3'), report.get('volume_after_mm3'), report['reread_valid'], report['reread_solids'],
        report['reread_faces'], report['seconds']))
    if report_path:
        with open(report_path, 'w', encoding='utf-8') as handle:
            json.dump(report, handle, indent=1)


if __name__ == '__main__':
    main()
