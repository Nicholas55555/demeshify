"""Merge smooth facet patches: the grouping pass, run on the STL-surface route's accepted solid (opt-in).

Where the STL-surface route leaves a smooth patch of facets (a blend it could not recognise, a free-form wall), the
pass makes the patch one face:
- a neighbouring plane, cylinder, cone, sphere or torus grown over it, when the patch lies on it within 5 um; or
- one B-spline whose four sides are curves lying on the neighbouring faces, so its edges are exact.

A patch that fails any check is left as facets, so the merged solid is never worse than the solid it started from:
- every STL vertex the face holds within 5 um, and the face within 1.5 x the part's chord error (at least 10 um) of
  the STL's triangles; its normals agree with the STL's; it adds no area (a fold would);
- border curves on their neighbours' surfaces;
- the assembled solid valid and closed, with as many solids as before.

Rules from checking the results in Fusion (the opt-in setting stays experimental because of them):
- no new face tangent to a kept design face (plane, cylinder, cone, sphere or torus of 10 mm2 or more): Fusion can no
  longer offset a face that an unrecognised B-spline meets tangentially;
- each new face's surface is continued 1 mm past its edges (margins.py), so Fusion can offset the faces next to it;
- no face that folds back more than 150 degrees along a knot line; smaller creases are counted, since Fusion splits
  a face along them on import;
- sides at least cubic; no re-trim that leaves a neighbour a new sliver.
In Fusion the new faces are fixed geometry: offsetting them fails, deleting some works, and deleting a wall face
between two parallel planes can leave a wrong body without an error. Those wall faces are listed in the report.
"""
import time
from collections import Counter

import numpy as np
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
from OCP.TopoDS import TopoDS

from . import grouping_pass as GP
from . import surgery as SG
from .brep_index import BrepIndex, mapped, only_solid
from .margins import EXTEND_MM, extend_face
from .patchdata import StlPoints

PARALLEL_COS = float(np.cos(np.radians(1.0)))
RISK_LIST_MAX = 50


class GroupingTimeUp(BaseException):
    """The time limit came during the pass. A BaseException, so that the pass's per-patch error handling (which
    leaves a failing patch as facets) does not take it for a patch's failure; the caller keeps its solid."""


class _Pass(GP.PartPass):
    deadline = None

    def _check_time(self):
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise GroupingTimeUp()

    def run(self):
        self._check_time()
        return super().run()

    def _freeform_face(self, p):
        self._check_time()
        return super()._freeform_face(p)


def _stl_points(vertices, triangles):
    """StlPoints from arrays (the engine's mesh, already in mm), as patchdata.StlPoints builds them from a file."""
    from scipy.spatial import cKDTree
    stl = StlPoints.__new__(StlPoints)
    v = np.asarray(vertices, dtype=float)
    f = np.asarray(triangles, dtype=np.int64)
    uniq, inverse = np.unique(np.round(v, 7), axis=0, return_inverse=True)
    stl.points, stl.triangles = uniq, inverse.reshape(-1)[f]
    stl.tree = cKDTree(stl.points)
    tri = stl.points[stl.triangles]
    stl.centroids = tri.mean(1)
    stl.radius = np.linalg.norm(tri - stl.centroids[:, None, :], axis=2).max(1)
    stl.ctree = cKDTree(stl.centroids)
    stl.rmax = float(stl.radius.max())
    return stl


def _reason_kind(reason):
    for key in ('area changes', 'fit misses a vertex', 'face strays', 'face normal disagrees', 'face creases',
                'border curve strays', 'border curve lies', 'border curve', 'pinched boundary', 'tangent to kept face',
                'leaves face', 'faulty face', 'edge off its faces', 'corners', 'error'):
        if reason.startswith(key):
            return key
    return 'other'


def _inner_point(face):
    """A point inside the face near the middle of its parameter box."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_IN
    from OCP.gp import gp_Pnt2d
    s = BRep_Tool.Surface_s(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    for n in (1, 5, 11):
        best = None
        for a in np.linspace(0, 1, n + 2)[1:-1]:
            for b in np.linspace(0, 1, n + 2)[1:-1]:
                u, v = u0 + a * (u1 - u0), v0 + b * (v1 - v0)
                if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                    d = (a - 0.5) ** 2 + (b - 0.5) ** 2
                    if best is None or d < best[0]:
                        best = (d, u, v)
        if best is not None:
            p = s.Value(best[1], best[2])
            return [round(p.X(), 4), round(p.Y(), 4), round(p.Z(), 4)]
    return None


def _area(face):
    g = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, g)
    return g.Mass()


def _wall_risks(pp, idx):
    """New faces that are walls between two parallel, not coplanar planes among the faces they border: deleting one
    leaves a gap that no extension of the neighbours closes, and Fusion can then leave a wrong body without an error.
    A heuristic: it does not catch every such delete."""
    out = []
    for p in pp.active.values():
        if p.mode != 'freeform' or getattr(p, 'face', None) is None:
            continue
        planes = sorted({r['owner'][1] for r in p.runs if r['owner'][0] == 'face' and idx.kind[r['owner'][1]] == 'plane'})
        found = None
        for i, a in enumerate(planes):
            for b in planes[i + 1:]:
                na, nb = idx.normal[a], idx.normal[b]
                if abs(float(na @ nb)) >= PARALLEL_COS and abs(float(na @ (idx.centre[b] - idx.centre[a]))) > 1e-3:
                    found = (a, b)
                    break
            if found:
                break
        if found:
            out.append({'point_mm': _inner_point(p.face), 'area_mm2': round(_area(p.face), 4)})
    return out


def _refuse(pp, pids, reason):
    for pid in pids:
        p = pp.patches[pid]
        if p.mode == 'absorb' and pid not in pp.force_freeform:
            pp.force_freeform.add(pid)
        else:
            pp.refused[pid] = reason


def merge_smooth_patches(shape, vertices, triangles, deadline=None):
    """Merge the smooth facet patches of `shape` (the STL-surface route's solid, as read back from its STEP) into
    single faces, against the STL's `vertices` (n x 3, mm) and `triangles` (m x 3 indices).

    Returns (merged shape, stage) when patches were merged and the result is valid and closed with as many solids as
    before; else (None, stage). `stage` is plain data for the report. Raises GroupingTimeUp past `deadline` (a
    time.monotonic() value)."""
    started = time.perf_counter()
    idx = BrepIndex(only_solid(shape))
    pp = _Pass(idx, _stl_points(vertices, triangles), log=lambda *args, **kwargs: None)
    pp.deadline = deadline
    stage = {'patches': len(pp.patches), 'faces_before': idx.nf}
    solids_before = mapped(shape, TopAbs_SOLID).Extent()
    solid = None
    if pp.patches:
        for _ in range(30):
            result = pp.run()
            if result is None:
                break
            removed, replaced, new_faces = result
            pp.apply_moves()
            pp.finalise_edges()
            # an edge whose 3D curve and curves on its faces part by more than 5 um: refuse its patches
            off = set()
            for b in pp.borders:
                for pc in b.pieces:
                    if pc['dev'] > 0.005:
                        off |= {key for (kind, key), _ in b.sides if kind == 'patch'}
            if off:
                pp.rollback()
                _refuse(pp, off, 'edge off its faces')
                continue
            pp._check_time()
            solid = SG.assemble(idx, removed, replaced, new_faces, pp.new_face_shell)
            valid, closed, _, _ = SG.check(solid)
            if valid and closed:
                break
            faulty = set()                     # the patches behind the faulty faces: refuse them and plan again
            for f, nf in replaced.items():
                if not SG.BRepCheck_Analyzer(nf).IsValid():
                    faulty |= pp.retrim_patches[f]
            for nf in new_faces:
                if not SG.BRepCheck_Analyzer(nf).IsValid():
                    faulty.add(pp.new_face_patch[id(nf)])
            pp.rollback()
            if not faulty:
                faulty = {max(pp.active.values(), key=lambda p: len(p.region.faces)).pid}
            _refuse(pp, faulty, 'faulty face after assembly')
            solid = None
    stage['refused'] = dict(Counter(_reason_kind(r) for r in pp.refused.values()))
    stage['cut_in_two'] = len(getattr(pp, 'split_parents', {}))
    if solid is None:
        stage.update(merged=0, seconds=round(time.perf_counter() - started, 2))
        return None, stage
    pp._check_time()
    # surface margins on the new B-spline faces (planes run on of themselves); a face that would not stay valid on
    # its extended surface keeps its own
    margins = Counter()
    faces = mapped(solid, TopAbs_FACE)
    for p in pp.active.values():
        if p.mode != 'freeform' or getattr(p, 'is_plane', False) or getattr(p, 'face', None) is None:
            continue
        for i in range(1, faces.Extent() + 1):
            face = TopoDS.Face_s(faces.FindKey(i))
            if face.IsSame(p.face):
                margins[extend_face(face, EXTEND_MM)['outcome']] += 1
                break
    valid, closed, _, _ = SG.check(solid)
    solids_after = mapped(solid, TopAbs_SOLID).Extent()
    if not (valid and closed) or solids_after != solids_before:
        stage.update(merged=0, set_aside='the merged solid was not valid and closed with as many solids as before',
                     seconds=round(time.perf_counter() - started, 2))
        return None, stage
    modes = Counter(p.mode for p in pp.active.values())
    devs = np.array(pp.edge_devs) if pp.edge_devs else np.zeros(0)
    mesh_devs = [p.mesh_dev for p in pp.active.values() if p.mode == 'freeform' and getattr(p, 'mesh_dev', None) is not None]
    creased = [p for p in pp.active.values() if p.mode == 'freeform' and getattr(p, 'crease', 0.0) > GP.CREASE_REPORT_DEG]
    risks = _wall_risks(pp, idx)
    stage.update(
        merged=sum(modes.values()), new_faces=modes.get('freeform', 0), grown_faces=modes.get('absorb', 0),
        faces_after=mapped(solid, TopAbs_FACE).Extent(),
        surface_margins_mm=EXTEND_MM, surface_margins=dict(margins),
        face_to_stl_max_mm=round(max(mesh_devs), 5) if mesh_devs else None,
        chord_error_mm=round(float(pp.chord), 5) if pp.chord is not None else None,
        new_edges=int(len(devs)), new_edges_stating_gap=int((devs > 1e-6).sum()),
        largest_new_edge_gap_mm=round(float(devs.max()), 6) if len(devs) else None,
        junctions_pinned=len(pp.pinned),
        creased_faces=len(creased),
        fusion_split_estimate=int(sum(getattr(p, 'fusion_splits', 0) for p in pp.active.values() if p.mode == 'freeform')),
        wall_faces_at_delete_risk=len(risks), wall_faces=risks[:RISK_LIST_MAX],
        seconds=round(time.perf_counter() - started, 2))
    return solid, stage
