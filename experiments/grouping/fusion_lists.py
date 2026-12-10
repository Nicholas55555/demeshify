"""fusion_lists.py <fusion dir> <out.json>

Two lists per part for the Fusion checks, from each <part>-grouped.step and its face list:
- splits: the new B-spline faces Fusion is expected to split on import. Each crease inside the face is a C0 knot
  line kinked more than CREASE_REPORT_DEG (grouping_pass._worst_crease, the measure calibrated on the part-1
  import), and Fusion cuts the face along it, into (u lines + 1) x (v lines + 1) pieces. Measured on the face's own
  domain [0, 1] x [0, 1], so the files may be the extended ones (extend_faces.py keeps that domain unchanged).
- delete_risks: new faces that are walls between two parallel, not coplanar planes among their neighbours.
  Deleting one leaves a gap that Fusion cannot close by extending the neighbours (they never meet); Hebelhalter's
  recess walls, deleted together, split the body. A heuristic, not a test.
"""
import glob
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import grouping_pass as GP  # noqa: E402
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402

PARALLEL_COS = np.cos(np.radians(1.0))
LOW_DEG = 1.0      # Fusion also split faceted faces whose knot lines bend less than 4 degrees


def on_face(face, point, limit=1e-5):
    proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, point)), BRep_Tool.Surface_s(face))
    return proj.NbPoints() > 0 and proj.LowerDistance() <= limit


def main():
    folder, out = sys.argv[1], sys.argv[2]
    result = {}
    for fj in sorted(glob.glob(os.path.join(folder, '*-grouped.faces.json'))):
        part = os.path.basename(fj)[:-len('-grouped.faces.json')]
        listed = json.load(open(fj, encoding='utf-8'))
        idx = BrepIndex(only_solid(read_step(fj[:-len('.faces.json')] + '.step')))
        splits, risks = [], []
        for f in listed['new_faces']:
            if f.get('made', 'new') != 'new':
                continue
            if f['kind'] == 'bspline' and on_face(idx.face(f['index']), f['point_mm']):
                worst, lines = _own_domain_crease(BRep_Tool.Surface_s(idx.face(f['index'])))
                def pieces(limit):
                    nu = sum(1 for a, k, ang in lines if a and 0 < k < 1 and ang > limit)
                    nv = sum(1 for a, k, ang in lines if not a and 0 < k < 1 and ang > limit)
                    return (nu + 1) * (nv + 1)
                hi, lo = pieces(GP.CREASE_REPORT_DEG), pieces(LOW_DEG)
                if lo > 1:
                    splits.append(dict(index=f['index'], point_mm=f['point_mm'], area_mm2=f['area_mm2'],
                                       pieces=hi, pieces_if_1deg=lo, worst_crease_deg=round(worst[0], 1)))
            planes = [n for n in f['neighbours'] if n['kind'] == 'plane' and n['normal'] and n['point_mm']]
            pair = None
            for i in range(len(planes)):
                for j in range(i + 1, len(planes)):
                    a, b = np.array(planes[i]['normal']), np.array(planes[j]['normal'])
                    if abs(a @ b) >= PARALLEL_COS:
                        gap = abs(a @ (np.array(planes[j]['point_mm']) - np.array(planes[i]['point_mm'])))
                        if gap > 1e-3:
                            pair = (planes[i]['index'], planes[j]['index'], round(float(gap), 3))
                            break
                if pair:
                    break
            if pair:
                risks.append(dict(index=f['index'], point_mm=f['point_mm'], area_mm2=f['area_mm2'],
                                  between_planes=pair[:2], gap_mm=pair[2]))
        result[part] = dict(step=listed['step'], sha256=listed['sha256'], splits=splits,
                            extra_faces_expected=sum(s['pieces'] - 1 for s in splits),
                            extra_faces_if_1deg=sum(s['pieces_if_1deg'] - 1 for s in splits), delete_risks=risks)
        print('%-28s Fusion should add %4d to %4d faces (creases over 4 / over 1 deg); %3d walls between parallel planes' % (
            part, result[part]['extra_faces_expected'], result[part]['extra_faces_if_1deg'], len(risks)))
    with open(out, 'w', encoding='utf-8') as fh:
        json.dump(result, fh, indent=1)


def _own_domain_crease(s):
    """_worst_crease on the face's own domain [0, 1] x [0, 1] of an extended surface: the extension's joints at 0
    and 1 are C1 by construction and are left out by the callers (0 < k < 1)."""
    from OCP.GeomLProp import GeomLProp_SLProps

    def normal(u, v):
        pr = GeomLProp_SLProps(s, u, v, 1, 1e-12)
        if not pr.IsNormalDefined():
            return None
        d = pr.Normal()
        return np.array([d.X(), d.Y(), d.Z()])
    worst = (0.0, True, None)
    lines = []
    for along_u in (True, False):
        n, deg = (s.NbUKnots(), s.UDegree()) if along_u else (s.NbVKnots(), s.VDegree())
        for i in range(2, n):
            k, m = (s.UKnot(i), s.UMultiplicity(i)) if along_u else (s.VKnot(i), s.VMultiplicity(i))
            if m < deg or not 0 < k < 1:
                continue
            line = 0.0
            for t in np.linspace(0.1, 0.9, 21):
                a, b = (normal(k - 1e-7, t), normal(k + 1e-7, t)) if along_u else (normal(t, k - 1e-7), normal(t, k + 1e-7))
                if a is not None and b is not None:
                    ang = float(np.degrees(np.arccos(np.clip(a @ b, -1.0, 1.0))))
                    line = max(line, ang)
                    if ang > worst[0]:
                        worst = (ang, along_u, float(k))
            lines.append((along_u, float(k), line))
    return worst, lines


if __name__ == '__main__':
    main()
