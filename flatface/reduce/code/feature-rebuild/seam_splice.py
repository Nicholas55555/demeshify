"""Option A: local acceptance by a splice whose seams run only where the rebuild and 0.6.1 agree.

The rebuild is kept everywhere except in boxes around its misses, where 0.6.1's solid is taken:

    result = (rebuild - boxes) + (0.6.1 common boxes)

The difference from splice.py (2026-12-09, accepted no part) is where the box walls may lie. A wall is a seam: on it
the two solids meet. A wall is accepted only if, along its whole cross-section with the part, the rebuild's surface
and 0.6.1's surface are within --seam-tol (3 um) of each other: on faces both share (the same design plane or
cylinder), never through a blend one has and the other doesn't, nor through facets where 0.6.1's chords leave the
true surface. A dirty wall is moved outward by --step until it is clean (at most --max-grow mm); overlapping boxes
merge. The cross-sections are cut from fine tessellations (0.5 um), so a wall costs milliseconds.

Misses (what the boxes must hold) are the route's own: STL vertices over 5 um from the rebuild, and points of the
rebuild beyond 5 um + chord sag from the STL's triangles (frlib.surface_misses: the check's "surface misses").

Judged by the route's checkpart.py (subprocess, against 0.6.1) and batch.py's acceptance rule, plus the app's 10 %
face rule. Never worse by construction for a caller: if the splice fails its check, the part keeps what it had.

usage: python -I seam_splice.py <rebuilt step> <0.6.1 step> <stl> <out dir> [--fr <feature-rebuild dir>]
       [--seam-tol 0.003] [--fuzzy 0.005] [--pad 0.3] [--step 0.4] [--max-grow 12] [--cell 1.0] [--name tag]
writes <out dir>/<name>-splice.step, <name>-splice.json (boxes, walls, timings), <name>-check.json (checkpart)
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import json
import os
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FR_DEFAULT = os.path.normpath(os.path.join(HERE, '..', 'feature-rebuild'))


def arg(flag, default, cast=str):
    if flag in sys.argv:
        k = sys.argv.index(flag)
        v = sys.argv[k + 1]
        del sys.argv[k:k + 2]
        return cast(v)
    return default


FR = os.path.abspath(arg('--fr', FR_DEFAULT))
SEAM_TOL = arg('--seam-tol', 0.003, float)
FUZZY = arg('--fuzzy', 0.005, float)
PAD = arg('--pad', 0.3, float)
STEP = arg('--step', 0.4, float)
MAX_GROW = arg('--max-grow', 12.0, float)
CELL = arg('--cell', 1.0, float)
NAME = arg('--name', None)
# (feature session, 2026-12-12) seeds besides the misses: thin faces of the rebuild (width = 2 x area / perimeter
# below SLIVERS mm) and near-contacts (faces sharing no vertex closer than NEAR mm); 0 turns either off
SLIVERS = arg('--slivers', 0.0, float)
NEAR = arg('--near', 0.0, float)
NEAR_MIN = arg('--near-min', 0.002, float)
# (feature session, 2026-12-12) a box cutting a round face of the rebuild whose bounding box diagonal is at most
# WHOLE_ROUNDS mm takes the whole face (no seam splits a hole or a boss); 0 turns it off
WHOLE_ROUNDS = arg('--whole-rounds', 0.0, float)
MERGE = arg('--merge', 'no') == 'yes'     # yes: overlapping boxes become their bounding box (the first version)
# (--whole-unify yes) UnifySameDomain on the whole spliced solid, edges and B-splines included. Off by default: on 013
# it joined 19 consecutive edges of the top plane's border (85 -> 66), and Fusion's offset of that plane then failed
# (ASM_LOP_TWK_NO_VERT) where v1 and 0.6.1 pass. splice_stage.py's seam_merge.py merges only seam-split faces.
WHOLE_UNIFY = arg('--whole-unify', 'no') == 'yes'
OFFSET = 0.0137            # walls off round values (no wall lying in a design plane by accident)
WORK = None
sys.path.insert(0, FR)

import numpy as np                                                         # noqa: E402
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse   # noqa: E402
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox                             # noqa: E402
from OCP.ShapeFix import ShapeFix_Shape                                     # noqa: E402
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain                   # noqa: E402
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID                            # noqa: E402
from OCP.gp import gp_Pnt                                                   # noqa: E402

import frlib as fl                                                          # noqa: E402

PY = sys.executable


# ----------------------------------------------------------------------------------------------- misses and boxes

def misses(shape, V, T):
    p, t, owner = fl.tessellate(shape, 0.0005, 0.05)
    d0, _ = fl.points_to_mesh(V, p, t)
    cand = np.where(d0 > 0.004)[0]
    d = np.zeros(len(V))
    if len(cand):
        d[cand], _ = fl.points_to_faces_exact(V[cand], shape)
    pv = V[d > 0.005]
    pts, dr, ex = fl.surface_misses(shape, V, T)
    ps = pts[ex > 0]
    return pv, ps


def _faces_of(shape):
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    from OCP.TopoDS import TopoDS
    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    return [TopoDS.Face_s(fmap.FindKey(i)) for i in range(1, fmap.Extent() + 1)]


def _vertex_points(shape):
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    from OCP.TopoDS import TopoDS
    vmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_VERTEX, vmap)
    out = []
    for i in range(1, vmap.Extent() + 1):
        q = BRep_Tool.Pnt_s(TopoDS.Vertex_s(vmap.FindKey(i)))
        out.append((q.X(), q.Y(), q.Z()))
    return out


def thin_faces(shape, width):
    """(--slivers) seed points on the rebuild's thin faces: width 2 x area / perimeter below `width` mm. Their
    vertices and centre of area; the seam rule grows each box over what the thin face belongs to"""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    out, found = [], []
    for f in _faces_of(shape):
        g = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, g)
        a = g.Mass()
        gl = GProp_GProps()
        BRepGProp.LinearProperties_s(f, gl)
        per = gl.Mass()
        if per <= 0 or 2.0 * a / per >= width:
            continue
        c = g.CentreOfMass()
        out.extend(_vertex_points(f) + [(c.X(), c.Y(), c.Z())])
        found.append((round(a, 6), round(2.0 * a / per, 6), [round(c.X(), 3), round(c.Y(), 3), round(c.Z(), 3)]))
    return np.array(out, float).reshape(-1, 3), found


def near_contacts(shape, reach):
    """(--near) seed points where two faces sharing no vertex come within `reach` mm of each other (the two
    closest points)"""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    faces = _faces_of(shape)
    verts = [set(_vertex_points(f)) for f in faces]
    boxes_ = []
    for f in faces:
        b = Bnd_Box()
        BRepBndLib.Add_s(f, b)
        boxes_.append(np.array(b.Get()))
    out, found = [], []
    for i in range(len(faces)):
        for j in range(i + 1, len(faces)):
            bi, bj = boxes_[i], boxes_[j]
            if (bi[:3] > bj[3:] + reach).any() or (bj[:3] > bi[3:] + reach).any():
                continue
            if verts[i] & verts[j]:
                continue
            d = BRepExtrema_DistShapeShape(faces[i], faces[j])
            if not d.IsDone() or d.Value() >= reach or d.Value() < NEAR_MIN:
                continue                # below NEAR_MIN: a tolerance gap between faces meant to meet (027: 0.37 um)
            p1, p2 = d.PointOnShape1(1), d.PointOnShape2(1)
            out.extend([(p1.X(), p1.Y(), p1.Z()), (p2.X(), p2.Y(), p2.Z())])
            found.append((i, j, round(d.Value(), 6), [round(p1.X(), 3), round(p1.Y(), 3), round(p1.Z(), 3)]))
    return np.array(out, float).reshape(-1, 3), found


def round_face_boxes(shape, limit):
    """(--whole-rounds) the bounding boxes [lo, hi] of the rebuild's round faces (cylinder, cone, sphere, torus)
    whose diagonal is at most `limit` mm"""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBndLib import BRepBndLib
    from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Sphere, GeomAbs_Torus
    out = []
    for f in _faces_of(shape):
        if BRepAdaptor_Surface(f).GetType() not in (GeomAbs_Cylinder, GeomAbs_Cone, GeomAbs_Sphere, GeomAbs_Torus):
            continue
        b = Bnd_Box()
        BRepBndLib.AddOptimal_s(f, b, False, False)
        c = np.array(b.Get())
        lo, hi = c[:3], c[3:]
        if np.linalg.norm(hi - lo) <= limit:
            out.append((lo, hi))
    return out


def absorb_round_faces(boxes, rounds, pad=0.1, rounds_max=10):
    """(--whole-rounds) grow every box that cuts one of `rounds` (overlaps it without holding it) to hold it, until
    no box cuts one"""
    boxes = [(np.array(b[0], float), np.array(b[1], float)) for b in boxes]
    grown = 0
    for _ in range(rounds_max):
        changed = False
        for k, (blo, bhi) in enumerate(boxes):
            for lo, hi in rounds:
                overlaps = (blo <= hi).all() and (lo <= bhi).all()
                holds = (blo <= lo - 1e-9).all() and (hi + 1e-9 <= bhi).all()
                if overlaps and not holds:
                    blo, bhi = np.minimum(blo, lo - pad), np.maximum(bhi, hi + pad)
                    changed = True
                    grown += 1
            boxes[k] = (blo, bhi)
        if not changed:
            break
    return boxes, grown


def clusters_to_boxes(P, cell, pad):
    if not len(P):
        return []
    keys = np.floor(P / cell).astype(np.int64)
    uniq, inv = np.unique(keys, axis=0, return_inverse=True)
    index = {tuple(k): i for i, k in enumerate(uniq)}
    parent = list(range(len(uniq)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i, k in enumerate(uniq):
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    j = index.get((k[0] + dx, k[1] + dy, k[2] + dz))
                    if j is not None:
                        a, b = find(i), find(j)
                        if a != b:
                            parent[a] = b
    groups = {}
    for i in range(len(P)):
        groups.setdefault(find(inv.reshape(-1)[i]), []).append(i)
    return merge([[P[g].min(0) - pad - OFFSET, P[g].max(0) + pad + OFFSET] for g in groups.values()])


def drop_contained(boxes):
    """overlapping boxes stay separate (the box-by-box splice handles overlap); a box inside another is dropped"""
    boxes = [[np.asarray(a, float), np.asarray(b, float)] for a, b in boxes]
    keep = []
    for i, bx in enumerate(boxes):
        inside = any(j != i and np.all(o[0] <= bx[0] + 1e-9) and np.all(o[1] >= bx[1] - 1e-9) and
                     (j < i or not (np.allclose(o[0], bx[0]) and np.allclose(o[1], bx[1])))
                     for j, o in enumerate(boxes))
        if not inside:
            keep.append(bx)
    return keep


def merge(boxes):
    if not MERGE:
        return drop_contained(boxes)
    boxes = [[np.asarray(a, float), np.asarray(b, float)] for a, b in boxes]
    again = True
    while again:
        again = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if np.all(a[0] <= b[1]) and np.all(b[0] <= a[1]):
                    boxes[i] = [np.minimum(a[0], b[0]), np.maximum(a[1], b[1])]
                    del boxes[j]
                    again = True
                    break
            if again:
                break
    return boxes


# ----------------------------------------------------------------------------------------------- seams

class Mesh:
    def __init__(self, shape, deflection=0.0005):
        self.p, self.t, self.owner = fl.tessellate(shape, deflection, 0.05)
        self.tri = self.p[self.t]                     # (m, 3, 3)
        self.lo = self.tri.min(axis=1)
        self.hi = self.tri.max(axis=1)
        self.loc = fl.MeshLocator(self.p, self.t)

    def distance(self, pts):
        if not len(pts):
            return np.zeros(0)
        d, _, _ = self.loc.query(pts)
        return d

    def section(self, axis, value, lo, hi, spacing=0.05):
        """points along the mesh's cross-section with the plane x[axis] = value, inside the rectangle lo..hi of the
        two other axes (spacing mm)"""
        others = [a for a in range(3) if a != axis]
        sel = ((self.lo[:, axis] <= value) & (self.hi[:, axis] >= value)
               & (self.hi[:, others[0]] >= lo[others[0]]) & (self.lo[:, others[0]] <= hi[others[0]])
               & (self.hi[:, others[1]] >= lo[others[1]]) & (self.lo[:, others[1]] <= hi[others[1]]))
        tri = self.tri[sel]
        if not len(tri):
            return np.zeros((0, 3))
        s = tri[:, :, axis] - value                    # signed distances of the 3 corners
        segs = []
        for a, b in ((0, 1), (1, 2), (2, 0)):
            cross = (s[:, a] * s[:, b] < 0) | ((s[:, a] == 0) & (s[:, b] != 0))
            ta = np.where(cross, s[:, a] / np.where(s[:, a] - s[:, b] == 0, 1, s[:, a] - s[:, b]), np.nan)
            q = tri[:, a] + ta[:, None] * (tri[:, b] - tri[:, a])
            segs.append(q)
        Q = np.stack(segs, axis=1)                     # (m, 3 edges, 3) with nan where an edge does not cross
        out = []
        for k in range(len(Q)):
            pts = Q[k][~np.isnan(Q[k][:, 0])]
            if len(pts) < 2:
                continue
            a, b = pts[0], pts[1]
            n = max(2, int(np.linalg.norm(b - a) / spacing) + 2)
            out.append(a + (b - a) * np.linspace(0, 1, n)[:, None])
        if not out:
            return np.zeros((0, 3))
        P = np.vstack(out)
        inside = np.all((P[:, others] >= lo[others] - 1e-9) & (P[:, others] <= hi[others] + 1e-9), axis=1)
        return P[inside]


def outside_others(P, others, margin=1e-6):
    if not len(P) or not others:
        return P
    keep = np.ones(len(P), bool)
    for o in others:
        keep &= ~np.all((P > o[0] + margin) & (P < o[1] - margin), axis=1)
    return P[keep]


def wall_gap(mr, mo, box, axis, side, others=()):
    """largest distance between the two solids' cross-sections on one wall; section points inside another box do
    not count (the splice puts 0.6.1 on both sides there)"""
    lo, hi = box
    value = lo[axis] if side == 0 else hi[axis]
    pr = outside_others(mr.section(axis, value, lo, hi), others)
    po = outside_others(mo.section(axis, value, lo, hi), others)
    g1 = mo.distance(pr).max() if len(pr) else 0.0
    g2 = mr.distance(po).max() if len(po) else 0.0
    return max(g1, g2), len(pr) + len(po)


def grow_boxes(mr, mo, boxes, log):
    """move every dirty wall outward until clean; boxes that come to overlap merge. Returns (boxes, ok)."""
    boxes = merge(boxes)
    # each wall may move at most MAX_GROW past the extent of the initial boxes it came from: a merged box may span
    # several initial boxes, so the limit is checked against the union of the initial boxes it contains
    initial = [(b[0].copy(), b[1].copy()) for b in boxes]
    clean_cache = set()
    for rnd in range(int(MAX_GROW / STEP) + 2):
        dirty = 0
        for bi, b in enumerate(boxes):
            others = [o for oi, o in enumerate(boxes) if oi != bi]
            for axis in range(3):
                for side in (0, 1):
                    key = (tuple(np.round(b[0], 9)), tuple(np.round(b[1], 9)), axis, side)
                    if key in clean_cache:
                        continue          # a clean wall stays clean while its box is unchanged (others only grow)
                    gap, n = wall_gap(mr, mo, b, axis, side, others)
                    if gap <= SEAM_TOL:
                        clean_cache.add(key)
                    if gap > SEAM_TOL:
                        dirty += 1
                        if side == 0:
                            b[0][axis] -= STEP
                        else:
                            b[1][axis] += STEP
        n_before = len(boxes)
        boxes = merge(boxes)
        log.append({'round': rnd, 'boxes': len(boxes), 'dirty_walls': dirty, 'merged': n_before - len(boxes)})
        if dirty == 0:
            return boxes, True
        for bx in boxes:
            inside = [ib for ib in initial if np.all(ib[0] >= bx[0] - 1e-9) and np.all(ib[1] <= bx[1] + 1e-9)]
            if inside:
                lo = np.min([ib[0] for ib in inside], axis=0)
                hi = np.max([ib[1] for ib in inside], axis=0)
                if np.any(lo - bx[0] > MAX_GROW + 1e-9) or np.any(bx[1] - hi > MAX_GROW + 1e-9):
                    return boxes, False
    # a last test after the final move
    dirty = sum(1 for bi, bx in enumerate(boxes) for axis in range(3) for side in (0, 1)
                if wall_gap(mr, mo, bx, axis, side, [o for oi, o in enumerate(boxes) if oi != bi])[0] > SEAM_TOL)
    return boxes, dirty == 0


# ----------------------------------------------------------------------------------------------- the splice

def boolean(cls, a, b, fuzzy):
    op = cls()
    op.SetArguments(fl.shape_list([a]))
    op.SetTools(fl.shape_list([b]))
    op.SetFuzzyValue(fuzzy)
    op.SetNonDestructive(True)
    op.Build()
    return op.Shape() if op.IsDone() else None


def box_solid(b):
    return BRepPrimAPI_MakeBox(gp_Pnt(*map(float, b[0])), gp_Pnt(*map(float, b[1]))).Shape()


def compound(shapes):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    c = TopoDS_Compound()
    bb = BRep_Builder()
    bb.MakeCompound(c)
    for s in shapes:
        bb.Add(c, s)
    return c


def _unify_once(shape, tol):
    try:
        u = ShapeUpgrade_UnifySameDomain(shape, True, True, True)
        if tol:
            u.SetLinearTolerance(tol)
            u.SetAngularTolerance(1e-4)
        u.Build()
        return u.Shape()
    except Exception:          # noqa: BLE001
        return None


def unify(shape, tol, work=None):
    """same-surface faces merged: the default tolerance and the seam tolerance, in memory and after a STEP round
    trip (unify can fail in memory and work after one, as bounded.py found); the valid one-solid result with the
    fewest faces whose mesh volume stays within 0.05 mm3 is kept, else the shape as it was"""
    v0 = mesh_volume(shape)
    n0 = len(fl.items(shape, TopAbs_FACE))
    cands = []
    sources = [('memory', shape)]
    if work:
        try:
            tmp = os.path.join(work, '_unify_roundtrip.step')
            fl.write_step(shape, tmp)
            rt = fl.read_step(tmp)
            sol = fl.items(rt, TopAbs_SOLID)
            sources.append(('round trip', sol[0] if len(sol) == 1 else rt))
            os.remove(tmp)
        except Exception:      # noqa: BLE001
            pass
    for label, src in sources:
        for t in (None, tol):
            s2 = _unify_once(src, t)
            if s2 is None:
                continue
            f = fl.check(s2)
            if not f['valid'] or f['solids'] != 1:
                continue
            if abs(mesh_volume(s2) - v0) > 0.05 + 1e-7 * abs(v0):
                continue
            cands.append((f['faces'], label, t, s2))
    if not cands:
        return shape, 'not unified (%d faces)' % n0
    cands.sort(key=lambda c: c[0])
    faces, label, t, s2 = cands[0]
    return s2, 'unified %s, tol %s: %d -> %d faces' % (label, t, n0, faces)


def o_material_in(O, b, n=400):
    """whether 0.6.1 has material in the box (point sample)"""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN
    rng = np.random.default_rng(7)
    P = b[0] + rng.random((n, 3)) * (b[1] - b[0])
    return any(BRepClass3d_SolidClassifier(O, gp_Pnt(*map(float, p)), 1e-7).State() == TopAbs_IN for p in P)


def mesh_volume(shape, deflection=0.001):
    """signed volume of a fine tessellation: OpenCascade's GProp volume of a fused solid can be off by tenths of a
    mm3 on merged B-spline faces (013, box 0: +0.64 mm3 that point sampling and the mesh show is not there)"""
    if len(fl.items(shape, TopAbs_FACE)) == 0:
        return 0.0
    try:
        p, t, _ = fl.tessellate(shape, deflection, 0.05)
    except ValueError:                       # no triangles at all
        return 0.0
    a_, b_, c_ = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    return float(np.einsum('ij,ij->i', a_, np.cross(b_, c_)).sum() / 6.0)


def material_matches(O, C, b, mo, n=300):
    """whether every sampled point of box b inside 0.6.1 is inside the common C too (points within 10 um of 0.6.1's
    surface are skipped)"""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN
    rng = np.random.default_rng(11)
    P = b[0] + rng.random((n, 3)) * (b[1] - b[0])
    P = P[mo.distance(P) > 0.01]
    csol = fl.items(C, TopAbs_SOLID)
    for p in P:
        q = gp_Pnt(*map(float, p))
        if BRepClass3d_SolidClassifier(O, q, 1e-7).State() != TopAbs_IN:
            continue
        if not any(BRepClass3d_SolidClassifier(c, q, 1e-7).State() == TopAbs_IN for c in csol):
            return False
    return True


def seam_outline(A, boxes):
    """the seams' size: the outline length of the rebuild piece's planar faces lying on box walls"""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.GeomAbs import GeomAbs_Plane
    walls = {0: [], 1: [], 2: []}
    for lo, hi in boxes:
        for ax in range(3):
            walls[ax] += [float(lo[ax]), float(hi[ax])]
    total = 0.0
    for f in fl.items(A, TopAbs_FACE):
        s = BRepAdaptor_Surface(f)
        if s.GetType() != GeomAbs_Plane:
            continue
        pl = s.Plane()
        dn = pl.Axis().Direction()
        nn = np.array([dn.X(), dn.Y(), dn.Z()])
        ax = int(np.argmax(np.abs(nn)))
        if abs(abs(nn[ax]) - 1.0) > 1e-9:
            continue
        c = [pl.Location().X(), pl.Location().Y(), pl.Location().Z()][ax]
        if any(abs(c - w) <= 1e-6 for w in walls[ax]):
            g = GProp_GProps()
            BRepGProp.LinearProperties_s(f, g)
            total += g.Mass()
    return total


def material_confirmed(O, C, b):
    """(a failed material sample) whether the common holds 0.6.1's material in box b all the same: the mesh volumes
    of 0.6.1 and of the common inside the box agree within the fuse check's tolerance (OpenCascade's point
    classifier called a point 0.16 mm inside a valid common solid OUT at every tolerance on 016, box 48, where both
    hold 0.78939 mm3): (agree, 0.6.1's volume, the common's)"""
    bs = box_solid(b)
    co = boolean(BRepAlgoAPI_Common, O, bs, 0.0)
    cc = boolean(BRepAlgoAPI_Common, C, bs, 0.0)
    if co is None or cc is None:
        return False, None, None
    vo, vc = mesh_volume(co), mesh_volume(cc)
    return abs(vo - vc) <= 0.05 + 1e-7 * abs(vo), vo, vc


def splice(R, O, boxes, fuzzy, mo):
    """result = (rebuild - union of boxes) + (0.6.1 common union of boxes). The union, cut and common are exact (a
    fuzzy common with 0.6.1's facet-heavy solid came back empty with IsDone true on 013); every box's 0.6.1 material
    must survive into the common (sampled); only the fuse glues the seams (fuzzy, then exact, then twice the fuzzy
    value), and it must hold exactly the two pieces' volumes (mesh volume; OCC's GProp volume was 0.64 mm3 off on a
    fused B-spline solid), as one valid solid."""
    steps = []
    B = box_solid(boxes[0])
    for b in boxes[1:]:
        B = boolean(BRepAlgoAPI_Fuse, B, box_solid(b), 0.0)
        if B is None:
            return None, 'box union failed', steps
    A = boolean(BRepAlgoAPI_Cut, R, B, 0.0)
    C = boolean(BRepAlgoAPI_Common, O, B, 0.0)
    if A is None or C is None:
        return None, 'cut/common failed', steps
    for k, b in enumerate(boxes):
        if not material_matches(O, C, b, mo):
            ok_, vo_, vc_ = material_confirmed(O, C, b)
            steps.append({'box': k, 'sampled point missing': True, 'volume 0.6.1': vo_, 'volume common': vc_,
                          'confirmed': ok_})
            if not ok_:
                return None, 'box %d: 0.6.1 material missing from the common' % k, steps
            print('box %d: a sampled point read outside the common; the volumes agree (%.5f / %.5f mm3): kept' % (
                k, vo_, vc_), flush=True)
    has_c = len(fl.items(C, TopAbs_FACE)) > 0
    vA = mesh_volume(A)
    vC = mesh_volume(C) if has_c else 0.0
    done = None
    tried = []
    for fz in (fuzzy, 0.0, 2 * fuzzy):
        S2 = boolean(BRepAlgoAPI_Fuse, A, C, fz) if has_c else A
        if S2 is None:
            continue
        got = mesh_volume(S2)
        n_sol = len(fl.items(S2, TopAbs_SOLID))
        tried.append((fz, S2, got, n_sol))
        # 0.05 mm3: the tessellation's own noise where box walls split curved faces (~0.02 mm3 on 013); a dropped
        # or doubled piece is far larger (the 18 mm3 a fuzzy common lost on 013)
        ok = abs(got - (vA + vC)) <= 0.05 + 1e-7 * abs(vA + vC) and n_sol == 1 and fl.check(S2)['valid']
        steps.append({'fuzzy': fz, 'volume_want': vA + vC, 'volume_got': got, 'solids': n_sol, 'ok': ok})
        if ok:
            done = S2
            break
    if done is None and tried:
        # (2026-12-12, second chance) the fuse may glue a band of up to the seam tolerance on each side along every
        # seam outline: only where no attempt passed the fixed 0.05 mm3, the same attempts are judged once more
        # against 0.05 mm3 plus SEAM_TOL^2 per mm of seam outline (016: fuzzy 3 and 6 um both +0.0683 mm3, one valid
        # solid, 1,857 mm of outline; the exact fuse holds the volume but is invalid). checkpart still decides.
        outline = seam_outline(A, boxes)
        vtol = 0.05 + 1e-7 * abs(vA + vC) + SEAM_TOL ** 2 * outline
        for fz, S2, got, n_sol in tried:
            ok = abs(got - (vA + vC)) <= vtol and n_sol == 1 and fl.check(S2)['valid']
            steps.append({'fuzzy': fz, 'volume_want': vA + vC, 'volume_got': got, 'solids': n_sol, 'ok': ok,
                          'second chance': True, 'tolerance': vtol, 'seam_outline_mm': outline})
            if ok:
                done = S2
                print('the fuse at fuzzy %g holds the volume within the seam tolerance (%+.4f mm3 of %.4f, %.0f mm of '
                      'seam outline): kept' % (fz, got - (vA + vC), vtol, outline), flush=True)
                break
    if done is None:
        return None, 'the fuse lost or added material, or split the solid (%s)' % (steps[-1] if steps else 'no build'), steps
    solids = fl.items(done, TopAbs_SOLID)
    S = solids[0] if len(solids) == 1 else done
    if not WHOLE_UNIFY:
        return S, 'no whole-solid unify (seam_merge.py merges the seam-split faces)', steps
    S2, how = unify(S, SEAM_TOL, WORK)
    solids = fl.items(S2, TopAbs_SOLID)
    if len(solids) == 1:
        S2 = solids[0]
    return S2, how, steps


def checkpart(stl, step, ref, out_json, cache):
    env = dict(os.environ, OPENBLAS_NUM_THREADS='1', FEATURE_CHECK_CACHE=cache)
    subprocess.run([PY, '-I', '-B', os.path.join(FR, 'checkpart.py'), stl, step, ref, '--json', out_json,
                    '--where', '12'], env=env, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not os.path.exists(out_json):
        return None
    c = json.load(open(out_json))
    r = c['result']
    sv, sm = r['stl_vertex_distance'], r.get('surface_misses', {})
    ref_faces = c['reference']['faces']
    accepted = bool(r['valid'] and r['solids'] == c['reference']['solids'] and sv['max'] <= 0.005
                    and sm.get('over', 1) == 0)
    return {'faces': r['faces'], 'ref_faces': ref_faces, 'valid': r['valid'], 'solids': r['solids'],
            'missed': sv['over_5um'], 'stl_max_um': round(1000 * sv['max'], 1), 'surface_over': sm.get('over'),
            'max_excess_um': round(1000 * sm.get('max_excess', 0), 1), 'accepted': accepted,
            'deliverable': bool(accepted and r['faces'] <= 0.9 * ref_faces), 'triangles': r['triangles'],
            'gap_edges': r['gap_edges'], 'worst_gap': r['worst_gap'], 'volume': r['volume'],
            'ref_volume': c['reference']['volume']}


def main():
    rebuilt, ref, stl, out = sys.argv[1:5]
    name = NAME or os.path.basename(os.path.dirname(os.path.abspath(rebuilt)))
    os.makedirs(out, exist_ok=True)
    global WORK
    WORK = out
    t0 = time.perf_counter()
    rep = {'rebuilt': rebuilt, 'reference': ref, 'stl': stl, 'seam_tol': SEAM_TOL, 'fuzzy': FUZZY, 'pad': PAD,
           'step': STEP, 'max_grow': MAX_GROW, 'cell': CELL, 'slivers': SLIVERS, 'near': NEAR}
    R = fl.read_step(rebuilt)
    O = fl.read_step(ref)
    sR = fl.items(R, TopAbs_SOLID)
    sO = fl.items(O, TopAbs_SOLID)
    R = sR[0] if len(sR) == 1 else R
    O = sO[0] if len(sO) == 1 else O
    V, T = fl.read_stl(stl)
    pv, ps = misses(R, V, T)
    rep['misses'] = {'stl_vertices': int(len(pv)), 'surface_points': int(len(ps))}
    print('misses: %d STL vertices, %d surface points (%.0f s)' % (len(pv), len(ps), time.perf_counter() - t0),
          flush=True)
    seeds = [pv, ps]
    if SLIVERS > 0:
        pt, found = thin_faces(R, SLIVERS)
        rep['thin_faces'] = found
        print('thin faces (width below %.3f mm): %d %s' % (SLIVERS, len(found), found[:8]), flush=True)
        seeds.append(pt)
    if NEAR > 0:
        pn, found = near_contacts(R, NEAR)
        rep['near_contacts'] = found
        print('near-contacts (below %.3f mm): %d %s' % (NEAR, len(found), found[:8]), flush=True)
        seeds.append(pn)
    seeds = [s_ for s_ in seeds if len(s_)]
    P = np.vstack(seeds) if seeds else pv
    boxes = clusters_to_boxes(P, CELL, PAD)
    rep['boxes_initial'] = len(boxes)
    if WHOLE_ROUNDS > 0:
        rounds_ = round_face_boxes(R, WHOLE_ROUNDS)
        boxes, grown_ = absorb_round_faces(boxes, rounds_)
        rep['whole_rounds'] = {'round_faces': len(rounds_), 'boxes_grown': grown_}
        print('whole rounds (diagonal up to %.1f mm): %d round faces, boxes grown %d times' % (
            WHOLE_ROUNDS, len(rounds_), grown_), flush=True)
    t1 = time.perf_counter()
    mr, mo = Mesh(R), Mesh(O)
    print('meshes: rebuild %d, 0.6.1 %d triangles (%.0f s)' % (len(mr.t), len(mo.t), time.perf_counter() - t1),
          flush=True)
    log = []
    boxes, ok = grow_boxes(mr, mo, boxes, log)
    rep['grow_log'] = log
    rep['boxes'] = [[b[0].round(4).tolist(), b[1].round(4).tolist()] for b in boxes]
    rep['seams_clean'] = ok
    print('boxes: %d initial -> %d, seams clean: %s (%d rounds)' % (rep['boxes_initial'], len(boxes), ok, len(log)),
          flush=True)
    for b in boxes:
        print('   box', b[0].round(2).tolist(), 'size', (b[1] - b[0]).round(2).tolist(), flush=True)
    if not ok:
        rep['outcome'] = 'no clean seams within %.1f mm' % MAX_GROW
        json.dump(fl.jsonable(rep), open(os.path.join(out, name + '-splice.json'), 'w'), indent=1)
        print(rep['outcome'])
        return
    S, how, steps = splice(R, O, boxes, FUZZY, mo)
    rep['splice_steps'] = steps
    if S is None:
        rep['outcome'] = how
        json.dump(fl.jsonable(rep), open(os.path.join(out, name + '-splice.json'), 'w'), indent=1)
        print(how)
        return
    rep['splice'] = dict(fl.check(S), unify=how)
    print('splice:', rep['splice'], flush=True)
    step = os.path.join(out, name + '-splice.step')
    fl.write_step(S, step, name)
    t2 = time.perf_counter()
    rep['check'] = checkpart(stl, step, ref, os.path.join(out, name + '-check.json'), os.path.join(out, 'check-cache'))
    rep['seconds'] = round(time.perf_counter() - t0, 1)
    rep['outcome'] = ('accepted' if rep['check'] and rep['check']['accepted'] else 'not accepted') + \
        (', deliverable' if rep['check'] and rep['check']['deliverable'] else '')
    print('check (%.0f s):' % (time.perf_counter() - t2), rep['check'], flush=True)
    print('outcome:', rep['outcome'], '%.0f s' % rep['seconds'], flush=True)
    json.dump(fl.jsonable(rep), open(os.path.join(out, name + '-splice.json'), 'w'), indent=1)


if __name__ == '__main__':
    main()
