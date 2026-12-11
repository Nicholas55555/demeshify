"""new_slivers.py <grouped step> <v0.5.16 step> [out.json]

Where the slivers of a grouped STEP come from (measure.py's definition: 2 x area / perimeter under 0.03 mm).
A sliver is
- kept: the same face as in v0.5.16 (kind, area and centre to 1e-6);
- re-trimmed: a changed face with an origin, the v0.5.16 face it was cut from. For a plane, that is an old face on
  exactly its plane (the pass keeps a kept face's surface; same STEP placement to 1e-9 mm): the one holding its inner
  point, else the nearest. For a B-spline, the old B-spline face holding its inner point within 2 um. Split into
  origin a sliver too / origin not a sliver (a new sliver);
- made: no origin, so a face the pass built.
Prints counts and every sliver that is not kept, with its width before and after.
"""
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from faces_for_fusion import point_on  # noqa: E402
from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.BRepClass import BRepClass_FaceClassifier  # noqa: E402
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf  # noqa: E402
from OCP.GeomAdaptor import GeomAdaptor_Surface  # noqa: E402
from OCP.TopAbs import TopAbs_IN  # noqa: E402
from OCP.gp import gp_Pnt, gp_Pnt2d  # noqa: E402

SLIVER = 0.03
ON_MM = 2e-3


def widths(idx):
    per = np.array([sum(idx.edge_length[e] for e in idx.face_edges[fi]) for fi in range(idx.nf)])
    return np.where(per > 0, 2 * np.asarray(idx.area) / np.maximum(per, 1e-300), np.inf)


def main():
    new_path, old_path = sys.argv[1], sys.argv[2]
    new = BrepIndex(only_solid(read_step(new_path)))
    old = BrepIndex(only_solid(read_step(old_path)))
    wn, wo = widths(new), widths(old)
    keys = {}
    for g in range(old.nf):
        keys.setdefault(old.kind[g], []).append(g)

    def known(fi):
        return any(abs(old.area[g] - new.area[fi]) <= 1e-6 * max(1.0, old.area[g])
                   and np.linalg.norm(old.centre[g] - new.centre[fi]) <= 1e-6 for g in keys.get(new.kind[fi], []))

    def plane_of(face):
        pl = GeomAdaptor_Surface(BRep_Tool.Surface_s(face)).Plane()
        d, o = pl.Axis().Direction(), pl.Location()
        return np.array([d.X(), d.Y(), d.Z()]), np.array([o.X(), o.Y(), o.Z()])

    def origin(fi):
        q, _ = point_on(new.face(fi))
        q = np.array(q) if q is not None else np.asarray(new.centre[fi], float)
        same = [g for g in keys.get(new.kind[fi], [])]
        if not same:
            return None
        cand = [int(g) for g in np.array(same)[np.argsort(np.linalg.norm(old.centre[same] - q, axis=1))[:40]]]
        if new.kind[fi] == 'plane':
            na, pa = plane_of(new.face(fi))
            exact = []
            for g in cand:
                nb, pb = plane_of(old.face(g))
                if abs(na @ nb) >= 1 - 1e-12 and abs(na @ (pb - pa)) <= 1e-9:
                    exact.append(g)
            for g in exact:
                f = old.face(g)
                proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, q)), BRep_Tool.Surface_s(f))
                if proj.NbPoints() == 0:
                    continue
                u, v = proj.LowerDistanceParameters()
                if BRepClass_FaceClassifier(f, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                    return g
            return exact[0] if exact else None
        for g in cand:
            f = old.face(int(g))
            proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, q)), BRep_Tool.Surface_s(f))
            if proj.NbPoints() == 0 or proj.LowerDistance() > ON_MM:
                continue
            u, v = proj.LowerDistanceParameters()
            if BRepClass_FaceClassifier(f, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                return int(g)
        return None
    rows = []
    counts = dict(slivers=0, kept=0, retrimmed_from_sliver=0, retrimmed_new_sliver=0, made=0)
    for fi in range(new.nf):
        if wn[fi] >= SLIVER:
            continue
        counts['slivers'] += 1
        if known(fi):
            counts['kept'] += 1
            continue
        g = origin(fi)
        q, _ = point_on(new.face(fi))
        row = dict(face=fi, kind=new.kind[fi], area_mm2=float(new.area[fi]), width_mm=float(wn[fi]), point_mm=q,
                   edges=len(new.face_edges[fi]))
        if g is None:
            counts['made'] += 1
            row['origin'] = None
        else:
            row.update(origin=g, origin_area_mm2=float(old.area[g]), origin_width_mm=float(wo[g]))
            counts['retrimmed_from_sliver' if wo[g] < SLIVER else 'retrimmed_new_sliver'] += 1
        rows.append(row)
    counts['v0516_slivers'] = int((wo < SLIVER).sum())
    print(os.path.basename(new_path), json.dumps(counts))
    for r in sorted(rows, key=lambda r: r['width_mm']):
        print('  face %d %s %d edges, width %.2e mm, area %.2e mm2, at %s; origin %s' % (
            r['face'], r['kind'], r['edges'], r['width_mm'], r['area_mm2'], r['point_mm'],
            'none (made by the pass)' if r['origin'] is None else
            'face %d, width %.2e mm, area %.2e mm2' % (r['origin'], r['origin_width_mm'], r['origin_area_mm2'])))
    if len(sys.argv) > 3:
        with open(sys.argv[3], 'w', encoding='utf-8') as fh:
            json.dump(dict(step=new_path, counts=counts, slivers=rows), fh, indent=1)


if __name__ == '__main__':
    main()
