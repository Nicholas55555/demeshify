"""List the new faces of a grouped STEP for the Fusion checks: a point on each (mm), its area (mm2), its kind, its
outward normal there, and the same for each neighbouring face. Also the file's SHA-256.

usage: python -I faces_for_fusion.py <grouped step> <v0.5.16 step> <out.json>

A face is changed when no v0.5.16 face has the same kind, area (to 1e-6 relative) and centre (to 1e-6 mm). A face
"covers" an old face when the old face's inner point lies on its surface (within ON_MM) and inside it. Changed B-spline
and plane faces are listed with `made`:
- plane: a face on exactly the plane of an old face it covers (same STEP placement to 1e-9 mm; the pass keeps a
  neighbour's surface when it absorbs a patch) is that old face: "grown" when it covers other old faces too or gained
  over 5 % of area, else re-trimmed (not listed). A plane face lying inside an old face on exactly its plane is a
  re-trimmed remnant (not listed). Any other plane face is "new" (a patch the pass wrote as a plane).
- B-spline: a face covering exactly one old B-spline face, with at most 1.5 times its area, or lying inside one, is
  re-trimmed (the bicubic variant refits those within 1 um, hence ON_MM); any other is "new".
Re-trimmed faces are listed under other_changed_faces, and as neighbours marked "changed".
"""
import hashlib
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from brep_index import BrepIndex, only_solid, read_step  # noqa: E402
from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.BRepClass import BRepClass_FaceClassifier  # noqa: E402
from OCP.BRepTools import BRepTools  # noqa: E402
from OCP.GeomLProp import GeomLProp_SLProps  # noqa: E402
from OCP.TopAbs import TopAbs_IN, TopAbs_REVERSED  # noqa: E402
from OCP.gp import gp_Pnt, gp_Pnt2d  # noqa: E402
from OCP.Bnd import Bnd_Box  # noqa: E402
from OCP.BRepBndLib import BRepBndLib  # noqa: E402
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf  # noqa: E402
from OCP.GeomAdaptor import GeomAdaptor_Surface  # noqa: E402

ON_MM = 2e-3     # 2 um: the bicubic variant's refits stay within 1 um of the faces they replace


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def point_on(face):
    """A point inside the face near the middle of its parameter box, and the outward normal there."""
    s = BRep_Tool.Surface_s(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    best = None
    for n in (1, 5, 11, 21):
        for a in np.linspace(0, 1, n + 2)[1:-1]:
            for b in np.linspace(0, 1, n + 2)[1:-1]:
                u, v = u0 + a * (u1 - u0), v0 + b * (v1 - v0)
                if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                    d = (a - 0.5) ** 2 + (b - 0.5) ** 2
                    if best is None or d < best[0]:
                        best = (d, u, v)
        if best is not None:
            break
    if best is None:
        return None, None
    _, u, v = best
    p = s.Value(u, v)
    props = GeomLProp_SLProps(s, u, v, 1, 1e-9)
    n = None
    if props.IsNormalDefined():
        d = props.Normal()
        n = np.array([d.X(), d.Y(), d.Z()])
        if face.Orientation() == TopAbs_REVERSED:
            n = -n
        n = [round(float(x), 6) for x in n]
    return [round(p.X(), 6), round(p.Y(), 6), round(p.Z(), 6)], n


def main():
    new_path, old_path, out = sys.argv[1], sys.argv[2], sys.argv[3]
    new = BrepIndex(only_solid(read_step(new_path)))
    old = BrepIndex(only_solid(read_step(old_path)))
    keys = {}
    for fi in range(old.nf):
        keys.setdefault(old.kind[fi], []).append((old.area[fi], old.centre[fi]))

    def known(fi):
        for area, c in keys.get(new.kind[fi], []):
            if abs(area - new.area[fi]) <= 1e-6 * max(1.0, area) and np.linalg.norm(c - new.centre[fi]) <= 1e-6:
                return True
        return False
    fresh = [fi for fi in range(new.nf) if not known(fi)]
    old_point = {}

    def inner_point(g):
        if g not in old_point:
            q, _ = point_on(old.face(g))
            old_point[g] = None if q is None else np.array(q)
        return old_point[g]

    def covered(fi):
        """The v0.5.16 faces whose inner point lies on face fi: within ON_MM of its surface and inside its boundary."""
        f = new.face(fi)
        box = Bnd_Box()
        BRepBndLib.Add_s(f, box)
        x0, y0, z0, x1, y1, z1 = box.Get()
        lo, hi = np.array([x0, y0, z0]) - 1e-3, np.array([x1, y1, z1]) + 1e-3
        s = BRep_Tool.Surface_s(f)
        out = []
        for g in np.where(np.all((old.centre >= lo) & (old.centre <= hi), axis=1))[0]:
            q = inner_point(int(g))
            if q is None or np.any(q < lo) or np.any(q > hi):
                continue
            proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, q)), s)
            if proj.NbPoints() == 0 or proj.LowerDistance() > ON_MM:
                continue
            u, v = proj.LowerDistanceParameters()
            if BRepClass_FaceClassifier(f, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                out.append(int(g))
        return out

    def plane_of(face):
        pl = GeomAdaptor_Surface(BRep_Tool.Surface_s(face)).Plane()
        d, o = pl.Axis().Direction(), pl.Location()
        return np.array([d.X(), d.Y(), d.Z()]), np.array([o.X(), o.Y(), o.Z()])

    def same_plane(fi, g):
        (na, pa), (nb, pb) = plane_of(new.face(fi)), plane_of(old.face(g))
        return abs(na @ nb) >= 1 - 1e-12 and abs(na @ (pb - pa)) <= 1e-9

    def inner_or_centre(fi):
        q, _ = point_on(new.face(fi))
        return np.array(q) if q is not None else np.asarray(new.centre[fi], float)

    def inside_old(fi, exact_plane):
        """A v0.5.16 face of the same kind that face fi lies inside (its inner point on that face), or None."""
        q = inner_or_centre(fi)
        same = [g for g in range(old.nf) if old.kind[g] == new.kind[fi]]
        if not same:
            return None
        for g in np.array(same)[np.argsort(np.linalg.norm(old.centre[same] - q, axis=1))[:40]]:
            g = int(g)
            if exact_plane and not same_plane(fi, g):
                continue
            f = old.face(g)
            proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*map(float, q)), BRep_Tool.Surface_s(f))
            if proj.NbPoints() == 0 or proj.LowerDistance() > ON_MM:
                continue
            u, v = proj.LowerDistanceParameters()
            if BRepClass_FaceClassifier(f, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                return g
        return None

    def made_by_pass(fi):
        """'new', 'grown' or None (not made by the pass: re-trimmed, or not a B-spline or plane)."""
        kind = new.kind[fi]
        if kind not in ('bspline', 'plane'):
            return None
        cov = covered(fi)
        if kind == 'plane':
            own = [g for g in cov if old.kind[g] == 'plane' and same_plane(fi, g)]
            if own:
                g = max(own, key=lambda g: old.area[g])
                return 'grown' if len(cov) > 1 or new.area[fi] > 1.05 * old.area[g] else None
            return None if inside_old(fi, True) is not None else 'new'
        same = [g for g in cov if old.kind[g] == 'bspline']
        if same:
            g = max(same, key=lambda g: old.area[g])
            return None if len(same) == 1 and new.area[fi] <= 1.5 * old.area[g] else 'new'
        return None if inside_old(fi, False) is not None else 'new'
    faces = []
    for fi in fresh:
        made = made_by_pass(fi)
        if made is None:
            continue
        p, n = point_on(new.face(fi))
        nbs = []
        for o in sorted(new.face_neighbours(fi)):
            q, m = point_on(new.face(o))
            nbs.append(dict(index=o, kind=new.kind[o], area_mm2=round(float(new.area[o]), 6), point_mm=q, normal=m,
                            changed=o in fresh))
        faces.append(dict(index=fi, made=made, kind=new.kind[fi], area_mm2=round(float(new.area[fi]), 6), point_mm=p,
                          normal=n, edges=len(new.face_edges[fi]), neighbours=nbs))
    rec = dict(step=os.path.abspath(new_path).replace('\\', '/'), sha256=sha256(new_path), bytes=os.path.getsize(new_path),
               v0516_step=os.path.abspath(old_path).replace('\\', '/'), v0516_sha256=sha256(old_path),
               faces=new.nf, v0516_faces=old.nf, new_faces=faces,
               other_changed_faces=[dict(index=fi, kind=new.kind[fi], area_mm2=round(float(new.area[fi]), 6))
                                    for fi in fresh if fi not in {f['index'] for f in faces}])
    with open(out, 'w', encoding='utf-8') as fh:
        json.dump(rec, fh, indent=1)
    print('%s: %d faces (v0.5.16 %d), %d new and %d grown faces, %d other changed faces; sha256 %s' % (
        os.path.basename(new_path), new.nf, old.nf, sum(f['made'] == 'new' for f in faces),
        sum(f['made'] == 'grown' for f in faces), len(rec['other_changed_faces']), rec['sha256'][:16]))


if __name__ == '__main__':
    main()
