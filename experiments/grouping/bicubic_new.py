"""bicubic_new.py <exact.step> <faces.json> <out.step> [--tolerance mm] [--report out.json]

The bicubic variant of a grouped STEP: only the faces the pass made (faces.json from faces_for_fusion.py, `made` new,
B-spline) are refitted as plain C2 bicubics, by ../bicubic/bicubic_step.refit_face. Every other face, v0.5.16's own
B-spline faces (its pipes) included, stays exactly as the engine wrote it. The Fusion check found that refitting the
engine's pipe faces near the left magazine rear's slot-end post broke a must-pass edit there.

The whole shape is checked as bicubic_step.refit_shape does it: valid as before, and its volume within the refitted
faces' area x 2 x tolerance; otherwise the exact shape is written unchanged. The written file is read back and checked.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'bicubic'))
import bicubic_step as B  # noqa: E402
from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy  # noqa: E402
from OCP.BRepCheck import BRepCheck_Analyzer  # noqa: E402
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf  # noqa: E402
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID  # noqa: E402
from OCP.TopoDS import TopoDS  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402


def on_face(face, point, limit=1e-5):
    proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, point)), BRep_Tool.Surface_s(face))
    return proj.NbPoints() > 0 and proj.LowerDistance() <= limit


def main():
    args = sys.argv[1:]
    tolerance, report_path = B.TOLERANCE, None
    if '--tolerance' in args:
        k = args.index('--tolerance')
        tolerance = float(args[k + 1])
        del args[k:k + 2]
    if '--report' in args:
        k = args.index('--report')
        report_path = args[k + 1]
        del args[k:k + 2]
    if len(args) != 3:
        raise SystemExit(__doc__.split('\n\n')[0])
    exact_path, faces_path, out_path = args
    started = time.perf_counter()
    listed = json.load(open(faces_path, encoding='utf-8'))
    shape = B.read_step(exact_path)
    copy = BRepBuilderAPI_Copy(shape).Shape()
    faces = B._mapped(copy, TopAbs_FACE)
    report = {'tolerance_mm': tolerance, 'faces': faces.Extent(), 'candidates': [], 'not_found': []}
    changed_area = 0.0
    for entry in listed['new_faces']:
        if entry.get('made', 'new') != 'new' or entry['kind'] != 'bspline':
            continue
        index = entry['index'] + 1
        face = TopoDS.Face_s(faces.FindKey(index)) if index <= faces.Extent() else None
        if face is None or not on_face(face, entry['point_mm']):       # the list's index is the face map's order;
            face = None                                                # if not, find the face by its point
            for j in range(1, faces.Extent() + 1):
                f = TopoDS.Face_s(faces.FindKey(j))
                if B.BRepAdaptor_Surface(f).GetType() == B.GeomAbs_BSplineSurface and on_face(f, entry['point_mm']):
                    face, index = f, j
                    break
        if face is None:
            report['not_found'].append(entry['index'])
            continue
        record = B.refit_face(face, tolerance)
        record['face'] = index - 1
        report['candidates'].append(record)
        if record['outcome'] == 'refitted':
            changed_area += record['area_mm2']
    refitted = sum(1 for r in report['candidates'] if r['outcome'] == 'refitted')
    report['refitted'] = refitted
    report['kept'] = len(report['candidates']) - refitted
    result = copy
    if refitted:
        valid_before, valid_after = BRepCheck_Analyzer(shape).IsValid(), BRepCheck_Analyzer(copy).IsValid()
        volume_before, volume_after = B._volume(shape), B._volume(copy)
        allowed = max(1e-6, 2 * changed_area * tolerance)
        report.update({'valid_before': valid_before, 'valid_after': valid_after,
                       'volume_before_mm3': round(volume_before, 6), 'volume_after_mm3': round(volume_after, 6),
                       'volume_change_allowed_mm3': float('%.3g' % allowed)})
        if (valid_before and not valid_after) or abs(volume_after - volume_before) > allowed:
            report['result'] = 'exact shape kept: the refitted one was %s' % (
                'not valid' if valid_before and not valid_after else 'off in volume')
            result = shape
        else:
            report['result'] = 'refitted %d of the pass\'s faces' % refitted
    else:
        report['result'] = 'nothing refitted'
        result = shape
    B.write_step(result, out_path)
    again = B.read_step(out_path)
    report.update({'input': os.path.basename(exact_path), 'output': os.path.basename(out_path),
                   'reread_valid': BRepCheck_Analyzer(again).IsValid(),
                   'reread_solids': B._mapped(again, TopAbs_SOLID).Extent(),
                   'reread_faces': B._mapped(again, TopAbs_FACE).Extent(),
                   'seconds': round(time.perf_counter() - started, 2)})
    print('%s: %s; %d candidates, %d kept as they were, %d not found; reread valid %s, %d solid(s), %d faces; %.1f s' % (
        os.path.basename(out_path), report['result'], len(report['candidates']), report['kept'],
        len(report['not_found']), report['reread_valid'], report['reread_solids'], report['reread_faces'],
        report['seconds']))
    if report_path:
        with open(report_path, 'w', encoding='utf-8') as fh:
            json.dump(report, fh, indent=1)


if __name__ == '__main__':
    main()
