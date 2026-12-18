"""Region by region on a finished 0.6.1 solid: each facet region replaced by a new face, kept only if never worse.

Usage: python -I -B rr_loop.py <0.6.1 step> <stl> <out dir> [--only i,j,...] [--kinds analytic,fitted] [--name NAME]

Per region (largest first): border segments with curves on the neighbours -> a surface (analytic, else fitted) ->
the new face, the neighbours re-trimmed along the new edges, the solid reassembled -> checks -> keep, or put every
loosened vertex back and keep 0.6.1's facets. Checks (all must hold):
- the new face and the re-trimmed neighbours valid; the solid valid and closed;
- volume change at most the region's area x VOLUME_MM;
- every STL vertex of the region, and of the STL near its border, within TOL of the new or re-trimmed faces, or no
  farther than it was from 0.6.1's faces;
- the new face within SURFACE_TOL of the STL's triangles (points of a fine tessellation);
- no new edge stating a gap over EDGE_TOL.
At the end: the kernel's self-check (BRepAlgoAPI_Check, as flatface.rebuild_kernel.self_check) on the result and on
the input, written to report.json with every region's figures; result.step beside it.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import traceback

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'vendor'))

import regionlib as RL  # noqa: E402
import borders as BD  # noqa: E402
import surfaces as SF  # noqa: E402
import faces as FC  # noqa: E402
import surgery as SG  # noqa: E402
import patchfit as PF  # noqa: E402
import pipes as PP  # noqa: E402
import multipiece as MP  # noqa: E402
import geocut as GC  # noqa: E402


def extrusion_kind():
    """The approaches session's straight-wall kind (extrusion/: a frozen copy, SHA256.txt), imported on first use."""
    if 'extrusion_kind' not in sys.modules:
        sys.path.append(os.path.join(HERE, 'extrusion'))
    import extrusion_kind as EK
    return EK

from OCP.BRep import BRep_Tool  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex  # noqa: E402
from OCP.BRepCheck import BRepCheck_Analyzer  # noqa: E402
from OCP.BRepExtrema import BRepExtrema_DistShapeShape  # noqa: E402
from OCP.TopLoc import TopLoc_Location  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402

KINDS = ('absorb', 'extrusion', 'analytic', 'fitted', 'pipe', 'multi')   # tried in this order, each only if the
                                                                         # ones before it gave nothing that passed
TOL = SF.TOL
SURFACE_TOL = SF.SURFACE_TOL
VOLUME_MM = 0.01          # mm: |volume change| at most the region's area x this
EDGE_TOL = 0.005          # mm: no new edge may state a larger gap
NEAR_MM = 0.5             # mm: STL vertices this close to the region's border vertices are checked too
SMALL_NO_TRIANGLES = 5    # items of up to this many facets with no STL triangle of their own may still be absorbed
FUSION_GUARD = True       # refuse new faces Fusion trips on (fusion_guard; its gate on v9)
MIN_STRETCH = 3           # a straight wall is split into its stretches only if each has at least this many facets
FLAT_UM = 0.001           # mm: a small facet group with no triangles is one plane if its vertices lie this close to it


def jsonable(v):
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    if isinstance(v, (np.floating,)):
        return float(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, np.bool_):
        return bool(v)
    if isinstance(v, np.ndarray):
        return jsonable(v.tolist())
    return v


def distances(points, faces, need=None):
    """Smallest exact distance from each point to the given faces (BRepExtrema, edges included). With `need`, a
    point stops once it is that close to a face."""
    out = np.full(len(points), np.inf)
    for i, p in enumerate(points):
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
        for f in faces:
            dd = BRepExtrema_DistShapeShape(v, f)
            if dd.IsDone():
                out[i] = min(out[i], dd.Value())
                if need is not None and out[i] <= need:
                    break
    return out


def tess_points(face, deflection=0.002):
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepTools import BRepTools
    BRepMesh_IncrementalMesh(face, deflection, False, 0.1, False)
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None:
        BRepTools.Clean_s(face)
        return np.zeros((0, 3))
    trsf = loc.Transformation()
    n = tri.NbNodes()
    p = np.array([[tri.Node(k).Transformed(trsf).X(), tri.Node(k).Transformed(trsf).Y(),
                   tri.Node(k).Transformed(trsf).Z()] for k in range(1, n + 1)])
    t = np.array([tri.Triangle(k).Get() for k in range(1, tri.NbTriangles() + 1)]) - 1
    BRepTools.Clean_s(face)
    return np.vstack([p, p[t].mean(axis=1)])


def face_volume(face, about):
    """Signed cone volume of a face about a point (surgery.face_volume's sum of tetrahedra over a triangulation),
    from the finest of 0.2, 1 and 5 um deflection whose triangulation covers the face (its area within 2 % of the
    face's own): BRepMesh can break down on a thin sliver at the finest one (a 0.6 mm wide torus piece came out as 3
    triangles). nan if none covers it."""
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepTools import BRepTools
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_REVERSED
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props, 1e-9)
    target = props.Mass()
    ad = BRepAdaptor_Surface(face, True)
    if ad.GetType() == GeomAbs_Plane:
        # exact, no meshing: area x the plane's distance from the point / 3, the normal as the face faces
        pl = ad.Plane()
        n = np.array(pl.Axis().Direction().Coord())
        if not pl.Direct():
            n = -n                                   # a left-handed placement's normal is the cross of its axes
        if face.Orientation() == TopAbs_REVERSED:
            n = -n
        o = np.array(pl.Location().Coord())
        return float(target * ((o - np.asarray(about, float)) @ n) / 3.0)
    for defl in (2e-4, 1e-3, 5e-3):
        BRepTools.Clean_s(face)
        BRepMesh_IncrementalMesh(face, defl, False, 0.2, False)
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        n = tri.NbNodes()
        P = np.array([[tri.Node(k).Transformed(trsf).X(), tri.Node(k).Transformed(trsf).Y(),
                       tri.Node(k).Transformed(trsf).Z()] for k in range(1, n + 1)]) - np.asarray(about, float)
        T = np.array([tri.Triangle(k).Get() for k in range(1, tri.NbTriangles() + 1)]) - 1
        if face.Orientation() == TopAbs_REVERSED:
            T = T[:, [0, 2, 1]]
        a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
        area = 0.5 * float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum())
        if abs(area - target) <= 0.02 * target + 1e-9:
            BRepTools.Clean_s(face)
            return float(np.einsum('ij,ij->i', a, np.cross(b, c)).sum() / 6.0)
    BRepTools.Clean_s(face)
    return float('nan')


def solid_ok(shape):
    """(valid, closed, edges not in exactly two faces) without the volume (BRepGProp's fixed-order integration is
    off by 1e-5 relative on these solids once fitted faces come in)."""
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape
    valid = BRepCheck_Analyzer(shape).IsValid()
    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, e2f)
    bad = 0
    for i in range(1, e2f.Extent() + 1):
        e = TopoDS.Edge_s(e2f.FindKey(i))
        if BRep_Tool.Degenerated_s(e):
            continue
        fs = TopTools_IndexedMapOfShape()
        for f in e2f.FindFromIndex(i):
            fs.Add(f)
        if fs.Extent() != 2 and not (fs.Extent() == 1 and BRep_Tool.IsClosed_s(e, TopoDS.Face_s(fs.FindKey(1)))):
            bad += 1
    return bool(valid), bad == 0, bad


NEAR_LO, NEAR_HI = 0.03, 5.0   # deg: a border whose median angle lies between is neither tangent nor a crease
MIN_RADIUS = 0.1               # mm: a new B-spline face curving tighter than this is refused
SLIVER_MM2 = 0.01              # mm2: a facet this small along a new face, nearly tangent, refuses it
NEAR_TANGENT_WHY = 'neither tangent nor a crease'   # (fusion_guard's words for a near-tangent border)


def face_min_radius(face):
    """Smallest curvature radius of a face over its triangulation's nodes (mm; inf for a flat face)."""
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.GeomLProp import GeomLProp_SLProps
    BRepMesh_IncrementalMesh(face, 0.005, False, 0.2, False)
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    s = BRep_Tool.Surface_s(face)
    uvs = []
    if tri is not None and tri.HasUVNodes():
        uvs = [(tri.UVNode(k).X(), tri.UVNode(k).Y()) for k in range(1, tri.NbNodes() + 1)]
    kmax = 0.0
    for u, v in uvs:
        pr = GeomLProp_SLProps(s, u, v, 2, 1e-9)
        if pr.IsCurvatureDefined():
            kmax = max(kmax, abs(pr.MaxCurvature()), abs(pr.MinCurvature()))
    return 1.0 / kmax if kmax > 0 else float('inf')


def fusion_guard(ix, shape, faces, kind, retrimmed=None):
    """Why Fusion would trip on these new faces (None if it should not), from its gate on v9:
    - a border with a non-facet face whose median angle lies between NEAR_LO and NEAR_HI (neither tangent nor a
      crease: Fusion cannot extend the edge when a face next to it moves) - for every kind but the fitted one,
      whose tangency rows hold it tangent;
    - a fitted face tangent to non-facet faces all round (a corner blend: Fusion's delete collapses the body);
    - a micro-sliver facet (under SLIVER_MM2) along the new face, nearly tangent (a heal must extend it);
    - a B-spline face curving tighter than MIN_RADIUS (Fusion cannot offset it)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_BSplineSurface
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from brep_index import surface_normal
    facet = RL.facet_mask(ix)
    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, e2f)
    fitted = kind.startswith('fitted') or kind.startswith('multi')
    for nf in faces:
        smooth_all, borders = True, 0
        ex = TopExp_Explorer(nf, TopAbs_EDGE)
        while ex.More():
            e = TopoDS.Edge_s(ex.Current())
            ex.Next()
            k = e2f.FindIndex(e)
            if k == 0:
                continue
            others = [g for g in e2f.FindFromIndex(k) if not g.IsSame(nf)]
            if not others:
                continue
            g = TopoDS.Face_s(others[0])
            gi = ix.faces.FindIndex(g) - 1
            if gi < 0 and retrimmed:
                # a neighbour this item re-trimmed: its old index
                gi = next((d for d, rf in retrimmed.items() if rf.IsSame(g)), -1)
            is_facet = gi >= 0 and facet[gi]
            if is_facet and ix.area[gi] >= SLIVER_MM2:
                smooth_all = False                       # facets meet it at chord angles: creases in effect
                continue
            c = BRepAdaptor_Curve(e)
            angs = []
            for t in np.linspace(c.FirstParameter(), c.LastParameter(), 7)[1:-1]:
                q = c.Value(float(t))
                p = (q.X(), q.Y(), q.Z())
                n1, _ = surface_normal(nf, p)
                n2, _ = surface_normal(g, p)
                if n1 is not None and n2 is not None:
                    angs.append(float(np.degrees(np.arccos(np.clip(n1 @ n2, -1.0, 1.0)))))
            if not angs:
                continue
            med = float(np.median(angs))
            if is_facet:
                # a micro-sliver facet along it, nearly tangent: a heal or an offset next to it must extend the sliver
                if med < NEAR_HI:
                    return ('has a %.4f mm2 sliver facet along it at %.2f deg (Fusion would have to extend the '
                            'sliver)' % (ix.area[gi], med))
                smooth_all = False
                continue
            borders += 1
            if max(angs) >= NEAR_HI:
                smooth_all = False
            if not fitted and NEAR_LO < med < NEAR_HI:
                return ('a border %.2f-%.2f deg from a %s face: neither tangent nor a crease (Fusion cannot extend '
                        'it)' % (min(angs), max(angs), BRepAdaptor_Surface(g, False).GetType().name.replace(
                            'GeomAbs_', '').lower()))
        if fitted and borders and smooth_all:
            return 'tangent to its neighbours all round (a corner blend: Fusion\'s delete collapses the body)'
    for nf in faces:
        if BRepAdaptor_Surface(nf, False).GetType() == GeomAbs_BSplineSurface:
            r = face_min_radius(nf)
            if r < MIN_RADIUS:
                return 'curves with radius %.3f mm (Fusion cannot offset it by 0.05)' % r
    return None


def solid_structure(shape):
    """(solids, shells, shells whose faces are not one edge-connected set): an item must leave all three as the
    input has them (the approaches session's solid-count check; a shell falling apart would still be 'closed')."""
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape
    solids = 0
    ex = TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        solids += 1
        ex.Next()
    shells = split = 0
    ex = TopExp_Explorer(shape, TopAbs_SHELL)
    while ex.More():
        sh = ex.Current()
        shells += 1
        fmap = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(sh, TopAbs_FACE, fmap)
        e2f = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(sh, TopAbs_EDGE, TopAbs_FACE, e2f)
        parent = list(range(fmap.Extent()))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        for i in range(1, e2f.Extent() + 1):
            fs = [fmap.FindIndex(f) - 1 for f in e2f.FindFromIndex(i)]
            for j in fs[1:]:
                a, b = find(fs[0]), find(j)
                if a != b:
                    parent[a] = b
        if len({find(i) for i in range(len(parent))}) > 1:
            split += 1
        ex.Next()
    return solids, shells, split


def precise_volume(shape):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, 1e-9)
    return props.Mass()


def self_check(shape):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Check
    ch = BRepAlgoAPI_Check()
    ch.SetData(shape, True, True)
    ch.SetRunParallel(True)
    ch.Perform()
    return bool(ch.IsValid())


class Part:
    def __init__(self, step, stl_path, log=print):
        self.log = log
        t0 = time.perf_counter()
        self.shape = RL.only_solid(RL.read_step(step))
        self.ix = RL.BrepIndex(self.shape)
        self.stl = RL.StlData(stl_path)
        self.volume = 0.0           # running sum of the kept regions' volume changes
        self.kinds = KINDS
        # the kernel's self-check of the input: if it passes, every kept item must keep it passing
        self.self_check0 = self_check(self.shape)
        self.structure0 = solid_structure(self.shape)
        facet = RL.facet_mask(self.ix)
        self.regions0 = len(RL.facet_regions(self.ix, facet))
        self.faces0 = self.ix.nf
        self.facets0 = int(facet.sum())
        self.load_seconds = time.perf_counter() - t0

    def work_items(self):
        """The current solid's facet regions as work items, largest first. A region that folds (patchfit's 45 deg
        rule over its STL triangles) gives one item per piece: the facets whose triangles are mostly that piece's
        (facets with no triangle of their own join a neighbouring facet's piece), largest piece first; the other
        pieces' facets are then just more neighbours."""
        from collections import Counter, defaultdict
        ix, stl = self.ix, self.stl
        items = []
        for r in RL.facet_regions(ix):
            if len(r) < 2:
                items.append({'faces': [ix.face(f) for f in r], 'region_facets': len(r), 'piece': None})
                continue
            tris, owner, _ = RL.region_triangles(ix, stl, r)
            if len(tris) < 3:
                items.append({'faces': [ix.face(f) for f in r], 'region_facets': len(r), 'piece': None})
                continue
            if 'extrusion' in self.kinds:
                EK = extrusion_kind()
                if EK.item_axis(stl, tris) is not None:
                    # a straight wall: one item per smooth stretch of its profile (the extrusion kind's split)
                    subsets = [sorted(int(f) for f in sub) for sub in EK.split(ix, stl, r, tris, owner) if sub]
                    # only when every stretch is worth a face of its own (a 4-facet strip cut into 1-facet stretches
                    # leaves nothing to merge)
                    if len(subsets) > 1 and min(len(sub) for sub in subsets) >= MIN_STRETCH:
                        for k, sub in enumerate(subsets):
                            items.append({'faces': [ix.face(f) for f in sub], 'region_facets': len(r),
                                          'piece': 'stretch %d of %d' % (k, len(subsets))})
                        continue
            pieces, _ = PF.pieces_of(stl.vertices, stl.triangles, tris)
            if len(pieces) == 1:
                items.append({'faces': [ix.face(f) for f in r], 'region_facets': len(r), 'piece': None})
                continue
            piece_of = {int(t): k for k, pc in enumerate(pieces) for t in pc}
            votes = defaultdict(Counter)
            for t, f in zip(tris, owner):
                votes[int(f)][piece_of[int(t)]] += 1
            group = {f: votes[f].most_common(1)[0][0] for f in r if votes[f]}
            rs = set(r)
            for _ in range(len(r)):
                left = [f for f in r if f not in group]
                if not left:
                    break
                for f in left:
                    nb = [group[g] for g in ix.face_neighbours(f) if g in rs and g in group]
                    if nb:
                        group[f] = Counter(nb).most_common(1)[0][0]
            biggest = max(range(len(pieces)), key=lambda k: len(pieces[k]))
            groups = defaultdict(list)
            for f in r:
                groups[group.get(f, biggest)].append(f)
            for k in sorted(groups, key=lambda k: -len(groups[k])):
                items.append({'faces': [ix.face(f) for f in groups[k]], 'region_facets': len(r),
                              'piece': '%d of %d' % (k, len(pieces))})
        for it in items:
            it['key'] = frozenset(tuple(np.round(ix.centre[ix.faces.FindIndex(f) - 1], 6)) for f in it['faces'])
        items.sort(key=lambda it: -len(it['faces']))
        return items

    # ------------------------------------------------------------------ one region

    def attempt(self, item, kinds=('analytic', 'fitted')):
        t0 = time.perf_counter()
        ix, stl, log = self.ix, self.stl, self.log
        reg = [ix.faces.FindIndex(f) - 1 for f in item['faces']]
        row = {'facets': len(reg), 'kept': False, 'piece': item.get('piece'), 'region_facets': item['region_facets']}
        if min(reg) < 0:
            row['why'] = 'stale: facets changed by an earlier region (next pass)'
            return row
        single = len(reg) < 2           # one facet: only absorbing it into a neighbour gains a face
        loops, pinched = RL.border_loops(ix, reg)
        row['loops'] = len(loops)
        if pinched or any(lp.vs[-1] != lp.vs[0] for lp in loops):
            row['why'] = 'border loop pinched or open'
            return row
        tris, owner, rep = RL.region_triangles(ix, stl, reg)
        row['triangles'] = int(len(tris))
        absorb_only = False
        if len(tris) < (1 if single else 3):
            if len(reg) > SMALL_NO_TRIANGLES or 'absorb' not in kinds:
                row['why'] = 'no STL triangles under the facets'
                return row
            # a few facets the engine cut out of STL triangles (none of their own): only absorbing them can gain,
            # judged on their own vertices
            absorb_only = True
        pieces, folds = PF.pieces_of(stl.vertices, stl.triangles, tris) if len(tris) >= 3 else ([list(tris)], [])
        row['pieces'] = [len(p) for p in pieces]
        segs = BD.segments_of(ix, loops)
        # run ids: consecutive segments of a loop against one face, as loop_runs gives them
        rid = 0
        prev = None
        for sg in segs:
            if prev is None or prev.loop_index != sg.loop_index or prev.outer != sg.outer or \
                    prev.vids[-1] != sg.vids[0]:
                rid += 1
            sg.run_id = rid
            prev = sg
        # a loop whose first and last segments are one run (the loop starts inside it): loop_runs avoids this
        for sg in segs:
            sg._pts = ix.point[sg.vids]
        BD.classify(ix, segs)
        row['segments'] = len(segs)
        row['tangent_segments'] = sum(1 for sg in segs if sg.tangent)
        row['neighbours'] = len({sg.outer for sg in segs})
        for d in {sg.outer for sg in segs}:
            loc = TopLoc_Location()
            BRep_Tool.Surface_s(ix.face(d), loc)
            if not loc.IsIdentity():
                row['why'] = 'a neighbour has a location'
                return row
        surfs = {d: RL.surface_of(ix, d) for d in {sg.outer for sg in segs}}
        try:
            segs = BD.build_curves(ix, segs, surfs, stl)
            for sg in segs:
                sg._pts = ix.point[sg.vids]
                FC.align_on_d(ix, sg)
                sg.curve0 = sg.curve            # each candidate starts from these (a crease takes its own crossing)
            row['segments_drawn'] = len(segs)
        except Exception as exc:                            # noqa: BLE001
            row['why'] = 'border curves: %s' % exc
            return row
        row['curve_dev_max'] = max(sg.curve.dev for sg in segs)
        tried = []
        if single or absorb_only:
            kinds = tuple(k for k in kinds if k == 'absorb')
        # candidates kind by kind, each kind made only once the ones before it are spent
        makers = {
            'absorb': lambda: self.absorb_candidates(tris, segs, surfs) + (
                self.flat_candidates(reg) if absorb_only and len(reg) > 1 else []),
            'extrusion': lambda: extrusion_kind().candidates(stl, tris, segs, log),
            'analytic': lambda: SF.analytic_candidates(stl, tris, log=log),
            'pipe': lambda: PP.pipe_candidates(ix, stl, tris, segs, surfs, log),
            'fitted': lambda: SF.fitted_candidates(stl, tris, segs, log=log) if len(pieces) == 1 else [],
        }
        attempts = []
        row['seconds_kind'] = {}
        for kind in kinds:
            if kind == 'multi':
                continue                                    # after every single-surface kind, below
            if kind in ('fitted', 'pipe') and FUSION_GUARD and any(
                    NEAR_TANGENT_WHY in (a.get('why') or '') for a in attempts):
                # an exact candidate found the region near-tangent to a neighbour (the STL is not tangent there): a
                # fitted face would force tangency at that border, as 006's f1399 did (a wall whose delete in Fusion
                # collapsed the body while 0.6.1 refuses it cleanly)
                tried.append({'kind': kind, 'why': 'skipped: an exact candidate is near-tangent to a neighbour'})
                continue
            t1 = time.perf_counter()
            try:
                cands = makers[kind]()
            except Exception as exc:                        # noqa: BLE001
                tried.append({'kind': kind, 'why': repr(exc)})
                cands = []
            for cand in cands:
                ok, res = self.try_candidate(reg, tris, segs, cand)
                attempts.append(res)
                if ok:
                    row.update(kept=True, kind=cand['kind'], faces_added=0 if 'host' in cand else 1,
                               fig=cand['fig'], checks=res)
                    break
            row['seconds_kind'][kind] = round(time.perf_counter() - t1, 2)
            if row['kept']:
                break
        if not row['kept'] and 'multi' in kinds and len(reg) >= MP.MIN_FACETS and len(pieces) == 1:
            # no single surface: cut by planes square to the longest axis (generic: halving where patchfit's own fit
            # misses) into pieces fitted and replaced together (geocut.attempt; a refused item leaves the solid as it
            # was)
            t1 = time.perf_counter()
            try:
                ok, res = GC.attempt(self, reg, tris, log)
            except Exception as exc:                        # noqa: BLE001
                ok, res = False, {'kind': 'multi', 'why': 'error: %r' % exc, 'trace': traceback.format_exc()[-1500:]}
                log('  error (multi): %r' % exc)
            attempts.append(res)
            if ok:
                row.update(kept=True, kind=res['kind'], faces_added=len(res['fig']['pieces']), fig=res['fig'],
                           checks=res)
            elif 'why' in res and res.get('kind') == 'multi':
                tried.append({'kind': 'multi', 'why': res['why']})
            row['seconds_kind']['multi'] = round(time.perf_counter() - t1, 2)
        if len(pieces) > 1 and not row['kept']:
            tried.append({'kind': 'fitted', 'why': 'region folds into %d pieces (%d fold edges)' % (
                len(pieces), len(folds))})
        row['attempts'] = attempts
        row['tried'] = tried
        if not row['kept']:
            reasons = [a.get('why') for a in attempts if a.get('why')] + [t['why'] for t in tried]
            row['why'] = '; '.join(reasons) if reasons else 'no surface fits'
        row['seconds'] = round(time.perf_counter() - t0, 2)
        return row

    def absorb_candidates(self, tris, segs, surfs):
        """Neighbours with an analytic surface that every STL vertex of the item lies on within 0.8 x TOL, the one
        along the most border first."""
        ix, stl = self.ix, self.stl
        pts = stl.vertices[np.unique(stl.triangles[tris])] if len(tris) else ix.point[np.unique(
            np.concatenate([sg.vids for sg in segs]))]
        length = {}
        for sg in segs:
            length[sg.outer] = length.get(sg.outer, 0.0) + float(np.linalg.norm(np.diff(sg._pts, axis=0), axis=1).sum())
        out = []
        for d in sorted(length, key=lambda d: -length[d]):
            if ix.kind[d] not in ('plane', 'cylinder', 'cone', 'sphere', 'torus'):
                continue
            s = surfs[d]
            dist = 0.0
            for p in pts:
                r = s.project(p)
                dist = max(dist, r[2] if r is not None else np.inf)
                if dist > 0.8 * TOL:
                    break
            if dist <= 0.8 * TOL:
                out.append({'kind': 'absorb-' + ix.kind[d], 'host': int(d), 'fig': {'host': int(d), 'max_mm': dist}})
        return out

    def flat_candidates(self, reg):
        """A few coplanar facets with no STL triangle of their own (engine-made pieces): one plane through their
        vertices, if they all lie within FLAT_UM of it and the facets face one way."""
        ix = self.ix
        vids = np.unique([v for f in reg for v in ix.face_vertices[f]])
        pts = ix.point[vids]
        o = pts.mean(axis=0)
        _, _, vt = np.linalg.svd(pts - o, full_matrices=False)
        n = vt[-1]
        if np.abs((pts - o) @ n).max() > FLAT_UM:
            return []
        out_n = sum(ix.normal[f] * ix.area[f] for f in reg)
        if n @ out_n < 0:
            n = -n
        if min(float(ix.normal[f] @ n) for f in reg) < 0.9999:
            return []
        g = SF.geom_of_fit({'kind': 'plane', 'origin': o, 'normal': n}, pts, out_n)
        return [{'kind': 'flat-plane', 'geom': g, 'sense': 1,
                 'fig': {'kind': 'plane', 'max_mm': float(np.abs((pts - o) @ n).max())}}]

    def try_candidate(self, reg, tris, segs, cand):
        ix, stl, log = self.ix, self.stl, self.log
        res = {'kind': cand['kind']}
        for sg in segs:
            sg.curve = sg.curve0
            sg.crossing = None
        guard = FC.VertexGuard(ix)
        face_d = {d: ix.face(d) for d in {sg.outer for sg in segs}}
        clock = [time.perf_counter()]
        res['t'] = {}

        def lap(name):
            now = time.perf_counter()
            res['t'][name] = round(now - clock[0], 2)
            clock[0] = now
        try:
            if 'build' in cand:
                # a multi-piece item: every face built at once by the candidate
                new_faces, retrimmed, built_segs, figs = cand['build'](guard)
                res.update(figs)
                res['edge_dev_max'] = max(sg.dev for sg in built_segs)
                if res['edge_dev_max'] > EDGE_TOL:
                    raise FC.Refused('a new edge states a gap of %.4f mm' % res['edge_dev_max'])
                face = new_faces[0]
            elif 'host' in cand:
                host_face, others, figs = FC.build_absorb(ix, segs, cand['host'], guard, face_d)
                res.update(figs)
                res['edge_dev_max'] = max([sg.dev for sg in others] + [0.0])
                if res['edge_dev_max'] > EDGE_TOL:
                    raise FC.Refused('a new edge states a gap of %.4f mm' % res['edge_dev_max'])
                retrimmed = FC.retrim_neighbours(ix, others)
                retrimmed[cand['host']] = host_face
                face, new_faces = host_face, []
            else:
                face, figs = FC.build_face(ix, segs, cand['geom'], cand['sense'], guard, face_d, log)
                res.update(figs)
                res['edge_dev_max'] = max(sg.dev for sg in segs)
                if res['edge_dev_max'] > EDGE_TOL:
                    raise FC.Refused('a new edge states a gap of %.4f mm' % res['edge_dev_max'])
                if not BRepCheck_Analyzer(face).IsValid():
                    raise FC.Refused('new face invalid')
                retrimmed = FC.retrim_neighbours(ix, segs)
                new_faces = [face]
            bad = [d for d, f in retrimmed.items() if not BRepCheck_Analyzer(f).IsValid()]
            if bad:
                raise FC.Refused('re-trimmed neighbours invalid: %s' % bad)
            lap('build')
            shell = int(ix.face_shell[reg[0]])
            new_shape = SG.assemble(ix, set(reg), retrimmed, new_faces, [shell] * len(new_faces))
            valid, closed, nbad = solid_ok(new_shape)
            structure = solid_structure(new_shape)
            if structure[:2] != self.structure0[:2] or structure[2] > self.structure0[2]:
                raise FC.Refused('the solid changes structure: %d solids, %d shells, %d split shells (input %s)'
                                 % (structure + (self.structure0,)))
            res.update(valid=valid, closed=closed)
            if not (valid and closed):
                raise FC.Refused('solid %s' % ('invalid' if not valid else 'open (%d edges)' % nbad))
            lap('assemble')
            if FUSION_GUARD:
                why = fusion_guard(ix, new_shape, new_faces if new_faces else [face], cand['kind'], retrimmed)
                lap('fusion_guard')
                if why:
                    raise FC.Refused('for Fusion: the new face ' + why)
            area = float(sum(ix.area[f] for f in reg))
            res['area'] = area
            # the volume change from the changed faces alone (cone volumes about one point: the unchanged faces
            # cancel, and each face is triangulated alike before and after)
            about = ix.point[segs[0].vids[0]]
            vols = {('new', k): face_volume(f, about) for k, f in enumerate(new_faces)}
            vols.update({('facet', f): face_volume(ix.face(f), about) for f in reg})
            for d, f in retrimmed.items():
                vols[('retrimmed', d)] = face_volume(f, about)
                vols[('was', d)] = face_volume(ix.face(d), about)
            bad = [k for k, v in vols.items() if not np.isfinite(v)]
            if bad:
                raise FC.Refused('changed faces cannot be meshed for their volume: %s' % bad[:6])
            dv = sum(v for (w, _), v in vols.items() if w in ('new', 'retrimmed')) - \
                sum(v for (w, _), v in vols.items() if w in ('facet', 'was'))
            res['volume_change'] = dv
            lap('volume')
            if abs(dv) > max(1e-4, area * VOLUME_MM):
                raise FC.Refused('volume changes by %.5f mm3 (region %.2f mm2)' % (dv, area))
            # STL vertices the change can move away from: the region's own, and those near its border that lie on
            # a re-trimmed neighbour (a vertex on any other face keeps that face, unchanged)
            own = np.unique(stl.triangles[tris]) if len(tris) else np.zeros(0, int)
            border_pts = np.unique(np.concatenate([sg.vids for sg in segs]))
            near = stl.tree.query_ball_point(ix.point[border_pts], NEAR_MM)
            near = np.setdiff1d(np.unique(np.concatenate([np.array(n, int) for n in near])), own)
            old_d = [ix.face(d) for d in retrimmed]
            d_near_old = distances(stl.vertices[near], old_d, need=0.5 * TOL) if len(near) else np.zeros(0)
            near = near[d_near_old <= TOL]
            vids = np.r_[own, near].astype(int)
            d_old = np.r_[np.zeros(len(own)), d_near_old[d_near_old <= TOL]]
            pts = stl.vertices[vids]
            local = new_faces + list(retrimmed.values())
            d_new = distances(pts, local, need=0.5 * TOL)
            res['vertices_checked'] = int(len(pts))
            res['vertex_max'] = float(d_new.max())
            over = np.flatnonzero(d_new > TOL)
            if len(over):
                # the region's own vertices against 0.6.1's facets (their distance there)
                fac = [ix.face(f) for f in reg]
                d_old[over] = np.minimum(np.where(over < len(own), np.inf, d_old[over]),
                                         distances(pts[over], fac + old_d))
                worse = over[d_new[over] > np.maximum(TOL, d_old[over] + 1e-6)]
                res['vertices_over_tol'] = int(len(over))
                res['vertices_worse'] = int(len(worse))
                if len(worse):
                    k = worse[int(np.argmax(d_new[worse]))]
                    raise FC.Refused('%d STL vertices off the new faces (max %.4f mm at %s, was %.4f)' % (
                        len(worse), float(d_new[k]), np.round(pts[k], 3).tolist(), float(d_old[k])))
            lap('vertices')
            sp = np.vstack([tess_points(f) for f in new_faces]) if len(new_faces) > 1 else tess_points(face)
            if not new_faces and len(sp):
                # an absorbing host: its points over the item (near the item's STL vertices, or its own vertices when
                # it has no triangle of its own)
                from scipy.spatial import cKDTree
                ref = stl.vertices[own] if len(own) else ix.point[np.unique([v for f in reg for v in ix.face_vertices[f]])]
                sp = sp[cKDTree(ref).query(sp)[0] <= NEAR_MM]
            to_stl = stl.to_mesh(sp) if len(sp) else np.zeros(1)
            res['surface_to_stl_max'] = float(to_stl.max())
            if to_stl.max() > SURFACE_TOL:
                raise FC.Refused('new face strays %.4f mm from the STL' % float(to_stl.max()))
            # the re-trimmed neighbours where their border moved (near the region's border)
            from scipy.spatial import cKDTree
            btree = cKDTree(ix.point[border_pts])
            worst = 0.0
            for d, f in retrimmed.items():
                q = tess_points(f)
                if not len(q):
                    continue
                q = q[btree.query(q)[0] <= NEAR_MM]
                if len(q):
                    worst = max(worst, float(stl.to_mesh(q).max()))
            res['neighbours_to_stl_max'] = worst
            lap('surface')
            if worst > SURFACE_TOL:
                raise FC.Refused('a re-trimmed neighbour strays %.4f mm from the STL by the border' % worst)
            if self.self_check0:
                ok_kernel = self_check(new_shape)
                lap('self_check')
                res['self_check'] = ok_kernel
                if not ok_kernel:
                    raise FC.Refused("the kernel's self-check fails on the solid with this item (it passes on 0.6.1)")
        except FC.Refused as exc:
            dump = getattr(self, 'dump_refused', None)
            if dump and locals().get('new_shape') is not None:
                import frlib
                frlib.write_step(new_shape, dump)            # (tests: the refused solid, for a look)
                for k, f in enumerate(locals().get('new_faces') or []):
                    frlib.write_step(f, dump.replace('.step', '-new%d.step' % k))
            guard.restore()
            res['why'] = str(exc)
            log('  refused (%s): %s' % (cand['kind'], exc))
            return False, res
        except Exception as exc:                            # noqa: BLE001
            guard.restore()
            res['why'] = 'error: %r' % exc
            res['trace'] = traceback.format_exc()[-1500:]
            log('  error (%s): %r' % (cand['kind'], exc))
            return False, res
        # keep
        self.shape = new_shape
        self.volume += res['volume_change']
        self.ix = RL.BrepIndex(new_shape)
        lap('reindex')
        log('  KEPT (%s): vertices max %.4f mm, surface %.4f mm, edges %.2e mm, volume %+.5f mm3' % (
            cand['kind'], res['vertex_max'], res['surface_to_stl_max'], res['edge_dev_max'], res['volume_change']))
        return True, res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('step')
    ap.add_argument('stl')
    ap.add_argument('out')
    ap.add_argument('--passes', type=int, default=3)
    ap.add_argument('--kinds', default=','.join(KINDS))
    ap.add_argument('--name', default=None)
    ap.add_argument('--no-self-check', action='store_true')
    ap.add_argument('--budget', type=float, default=None,
                    help='seconds: no new item starts after this (the items kept so far stay; then the final checks)')
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    logf = open(os.path.join(args.out, 'log.txt'), 'w', encoding='utf-8')

    def log(*a):
        s = ' '.join(str(x) for x in a)
        print(s, flush=True)
        logf.write(s + '\n')
        logf.flush()
    t0 = time.perf_counter()
    part = Part(args.step, args.stl, log)
    part.kinds = tuple(args.kinds.split(','))
    log('faces %d, facets %d, regions %d (load %.1f s)' % (part.faces0, part.facets0, part.regions0,
                                                          part.load_seconds))
    kinds = tuple(args.kinds.split(','))
    rows = []
    attempted = set()
    out_of_time = False
    for npass in range(1, args.passes + 1):
        if out_of_time:
            break
        items = [it for it in part.work_items() if it['key'] not in attempted]
        least = 1 if 'absorb' in kinds else 2
        todo = [it for it in items if len(it['faces']) >= least]
        log('pass %d: %d items (%d with 2+ facets)' % (npass, len(items), len(todo)))
        if not todo:
            break
        kept_before = sum(1 for r in rows if r['kept'])
        for it in items:
            if args.budget is not None and time.perf_counter() - t0 > args.budget:
                log('time budget of %.0f s spent: no further items (the kept ones stay)' % args.budget)
                out_of_time = True
                break
            attempted.add(it['key'])
            if len(it['faces']) < least:
                continue
            log('item: %d facets%s (region of %d)' % (len(it['faces']), ', piece %s' % it['piece'] if it['piece']
                                                       else '', it['region_facets']))
            try:
                row = part.attempt(it, kinds)
            except Exception as exc:                        # noqa: BLE001
                row = {'facets': len(it['faces']), 'kept': False, 'why': 'error: %r' % exc,
                       'trace': traceback.format_exc()[-2000:]}
                log('  ERROR %r' % exc)
            row['pass'] = npass
            if not row['kept']:
                log('  kept 0.6.1: %s' % row.get('why'))
                if row.get('why', '').startswith('stale'):
                    attempted.discard(it['key'])
            rows.append(row)
        if sum(1 for r in rows if r['kept']) == kept_before:
            break
    left = RL.facet_mask(part.ix)
    res = {'step': args.step, 'stl': args.stl, 'faces_before': part.faces0, 'facets_before': part.facets0,
           'faces_after': part.ix.nf, 'regions': part.regions0, 'facets_after': int(left.sum()),
           'regions_after': len(RL.facet_regions(part.ix, left)),
           'regions_converted': sum(1 for r in rows if r['kept']),
           'facets_converted': sum(r['facets'] for r in rows if r['kept']),
           'faces_added': sum(r.get('faces_added', 0) for r in rows if r['kept']),
           'budget_s': args.budget, 'out_of_time': out_of_time,
           'rows': rows}
    valid, closed, nbad = solid_ok(part.shape)
    vol = precise_volume(part.shape)
    vol0 = precise_volume(RL.only_solid(RL.read_step(args.step)))
    res.update(valid=valid, closed=closed, volume=vol, volume_input=vol0, volume_change=vol - vol0,
               volume_change_local_sum=sum(r['checks']['volume_change'] for r in rows if r['kept']))
    if not args.no_self_check:
        t1 = time.perf_counter()
        res['self_check'] = self_check(part.shape)
        res['self_check_input'] = self_check(RL.only_solid(RL.read_step(args.step)))
        res['self_check_seconds'] = round(time.perf_counter() - t1, 1)
    import frlib
    frlib.write_step(part.shape, os.path.join(args.out, 'result.step'), args.name)
    res['seconds'] = round(time.perf_counter() - t0, 1)
    json.dump(jsonable(res), open(os.path.join(args.out, 'report.json'), 'w'), indent=1)
    log('faces %d -> %d; facets %d -> %d; %d replacements kept (%d facets -> %d faces); valid %s closed %s; '
        'self-check %s (input %s); %.1f s' % (part.faces0, part.ix.nf, part.facets0, res['facets_after'],
                                               res['regions_converted'], res['facets_converted'], res['faces_added'],
                                               valid, closed, res.get('self_check'), res.get('self_check_input'),
                                               res['seconds']))


if __name__ == '__main__':
    main()
