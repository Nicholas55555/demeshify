"""The grouping pass on a whole part: every smooth patch of leftover facets becomes one face with exact borders.

Per patch (a smooth group of facets, small flat faces and strips, split at creases):
- 'absorb': its STL vertices lie on a neighbour's analytic surface; the neighbour's face grows over it.
- 'freeform': one B-spline face whose four sides are the border curves (boundary rows of poles), fitted through
  the patch's STL vertices with a tangency penalty along smooth borders.
Borders are built once and shared by the two faces on either side:
- against a kept face: a curve lying on its surface (free-form patch), or the crossing of the two surfaces
  (absorbed patch);
- between two patches: a curve on the absorbing surface, or a 3D curve both free-form faces take as a side.
Junction vertices (where a border ends) move onto every kept or absorbing surface that meets there when they can;
otherwise they stay and the curves are pinned to them (the gap the neighbours already had shows as edge tolerance).
A patch that cannot be built is refused and the plan is made again without it; nothing changes the input until a
plan has been built completely, and vertex moves are rolled back if the assembled solid fails its check.
"""
import math
import time
from collections import defaultdict

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED
from OCP.TopoDS import TopoDS_Edge
from OCP.gp import gp_Pnt

from . import regions as R
from . import surgery as SG
from .curves import (CURVE_TOL, CurveOnSurface, Surf, adaptive_lsq, arc_params, bspline3d, curve_data,
                    curve_on_surface, curve_on_two, on_both, on_three, pcurve_of, xyz)
from .freeform import SideSurface, join_side, mean_value_embedding, piece_bspline
from .patchdata import PatchData
from .process import choose_corners, oriented_loop

ABSORB_TOL = 0.005        # mm: a patch whose STL vertices all lie this close to a neighbour's surface is absorbed
ANALYTIC = ('plane', 'cylinder', 'cone', 'sphere', 'torus')
MOVE_TOL = 0.005          # mm: the most a junction may move onto the surfaces that meet there
TANGENT_DEG = 6.0
CREASE_DEG = 20.0          # a border whose facets meet the neighbour above this (median) is a crease
OUTSIDE_MM = 0.003
MIN_FACES = 2
SMOOTH = 1e-5
BORDER_MAX = 0.005         # mm: the most a border curve may lie off a side's surface (pinned ends included)
BORDER_STRAY = 0.05        # mm: the most a border curve may pass from the run's points
AREA_SHARE = 0.02          # the area a patch's faces may gain or lose, as a share of the patch
SLIVER_MM = 0.03           # measure.py's sliver: 2 x area / perimeter under this; a re-trim may not make one
FOLD_REASONS = ('face normal disagrees', 'area changes', 'fit misses', 'face strays', 'face creases')
KINK_DEG = 150.0           # refuse a face whose surface turns back more than this across a knot line inside: a fold
CREASE_REPORT_DEG = 4.0    # knot lines kinked more than this are counted as faces Fusion will split off (calibrated)
DESIGN_KINDS = ('plane', 'cylinder', 'cone', 'sphere', 'torus')   # kept faces a new face may not be tangent to,
DESIGN_MIN_MM2 = 10.0      # ... from this area up (smaller ones are fragments nobody offsets)
STRIP_LAYOUT = False       # corners at the four switches between rails (tangent to kept faces) and the rest (tried: no gain)
STRIP_MIN_SIDE = 0.03      # ... when every side is at least this share of the loop
SPLIT_TO_CORNER = False    # the fold fallback cuts towards another real corner (turn over 45 deg) first (tried: worse)
RELAX_BLENDS = False       # let a new face be tangent to a kept blend (a curved face mostly tangent to its neighbours)
BLEND_TANGENT_SHARE = 0.4  # ... a curved face meeting its neighbours tangentially along this share of its boundary
BLEND_MAX_RADIUS = 5.0     # ... and of at most this radius (cylinder, sphere; torus: its tube): walls and big arcs stay protected
SNAP_CORNERS = False       # move each chosen corner to the sharpest local turn within two vertices (v3: off)
ONE_SPLIT_PER_TURN = False # a sharp turn starts one run, at its sharpest vertex, not one at each vertex the
                           # windowed turning marks around it (v3: off)
MAX_SPLIT_DEPTH = 3         # a folding or creasing patch is cut in two at most three times down
SPLIT_KINK_DEG = 30.0
PLANE_SNAP_MM = 1e-6       # a fitted face whose poles lie this close to one plane is written as that plane
SAMPLE_WEIGHT = 0.1       # weight of the points on the replaced triangles against a vertex's 1
MESH_TOL_MIN = 0.01       # mm: a new face may stray from the STL's triangles by 1.5 x the chord error, at least this
FIT_TOL = 0.005           # mm: a free-form face must pass this close to every STL vertex on it
SAME_SURFACE_TOL = 1e-6


class Refused(Exception):
    def __init__(self, pid, reason):
        super().__init__('patch %s: %s' % (pid, reason))
        self.pid, self.reason = pid, reason


class BatchRefused(Exception):
    """Several patches failed in one planning round: {pid: reason}."""

    def __init__(self, failures):
        super().__init__('%d patches' % len(failures))
        self.failures = failures


class Patch:
    def __init__(self, pid, region):
        self.pid, self.region = pid, region
        self.mode = None
        self.host = None
        self.reason = ''


DENSE_MM = 0.15          # spacing of the points taken along a run's old edges for fitting its border curve
TURN_DEG = 35.0          # a run is split where the patch's boundary turns more sharply than this


class Border:
    """A border curve between two sides, in its own direction (that of the run that created it)."""

    def __init__(self, bid, vids, pts, sides, dense=None, vpos=None):
        self.bid, self.vids, self.pts, self.sides = bid, vids, pts, sides
        self.dense = pts if dense is None else dense
        self.vpos = list(range(len(pts))) if vpos is None else vpos
        self.curve = None
        self.t = None
        self.splits = set()          # t values where a free-form corner cuts it
        self.pieces = []             # (t_a, t_b, edge) ascending


class PartPass:
    def __init__(self, index, stl, log=print, only=None, exclude=()):
        self.idx, self.stl, self.log = index, stl, log
        self.cand = R.candidates(index)
        self.tangent_share_cache = {}
        self.relaxed_faces = {}       # kept blends a new face was let be tangent to -> their tangent share
        groups = R.group(index, self.cand)
        self.patches = []
        self.split_from = {}          # patch id -> index of the smooth group it was cut from
        for gi, g in enumerate(groups):
            if len(g) < MIN_FACES:
                continue
            reg = R.Region(index, g)
            pieces = [g]
            if len(reg.loops) > 1:
                from .split import split_to_discs
                cut = split_to_discs(index, g)
                if cut is not None:
                    pieces = cut
            for piece in pieces:
                p = Patch(len(self.patches), R.Region(index, piece) if len(pieces) > 1 else reg)
                self.split_from[p.pid] = gi
                self.patches.append(p)
        self.only = only
        self.refused = {}
        self.force_freeform = set()     # patches whose absorbing failed: built free-form instead
        self.split_parents = {}         # patches cut in two after their face folded
        self.smooth = SMOOTH
        self.curve_cache = {}           # border curves and free-form fits are kept between planning rounds
        self.fit_cache = {}
        self.chord = self._chord_error()
        self.mesh_tol = max(MESH_TOL_MIN, 1.5 * self.chord)
        for pid in exclude:
            self.refused[pid] = 'excluded'
        self.surfs = {}

    # ------------------------------------------------------------------ helpers

    def _chord_error(self, n=8):
        """How far the STL's triangles stray from the part's recognised curved surfaces (the exporter's chord
        error): the 99th percentile, over the larger cylinders, cones, tori and spheres, of sampled points of each
        face against the STL."""
        from OCP.BRepClass import BRepClass_FaceClassifier
        from OCP.BRepTools import BRepTools
        from OCP.TopAbs import TopAbs_IN
        from OCP.gp import gp_Pnt2d
        idx = self.idx
        curved = [f for f in range(idx.nf) if idx.kind[f] in ('cylinder', 'cone', 'torus', 'sphere') and idx.area[f] > 0.5]
        curved = sorted(curved, key=lambda f: -idx.area[f])[:40]
        ds = []
        for f in curved:
            face = idx.face(f)
            s = BRep_Tool.Surface_s(face)
            u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
            pts = []
            for a in np.linspace(0.05, 0.95, n):
                for b in np.linspace(0.05, 0.95, n):
                    u, v = u0 + a * (u1 - u0), v0 + b * (v1 - v0)
                    if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-9).State() == TopAbs_IN:
                        pts.append(xyz(s.Value(u, v)))
            if pts:
                ds.append(self.stl.to_mesh(np.array(pts)))
        if not ds:
            return 0.0
        return float(np.percentile(np.concatenate(ds), 99))

    def surf_of_face(self, f):
        if f not in self.surfs:
            face = self.idx.face(f)
            s, _ = SG.face_surface(face)
            self.surfs[f] = Surf(s, face.Orientation() == TopAbs_REVERSED)
        return self.surfs[f]

    def same_surface(self, f, g, pts):
        """Do faces f and g lie on one geometric surface (checked at the given points)?"""
        sf, sg = self.surf_of_face(f), self.surf_of_face(g)
        if self.idx.kind[f] != self.idx.kind[g]:
            return False
        for p in pts:
            a = sf.project(p)
            q = sf.value(a[0], a[1])
            b = sg.project(q)
            if b is None or b[2] > SAME_SURFACE_TOL:
                return False
        return True

    # ------------------------------------------------------------------ planning

    def run(self, max_rounds=None):
        t0 = time.perf_counter()
        if max_rounds is None:
            # every refusal, fallback or split costs one round: allow plenty for parts with hundreds of patches
            max_rounds = 20 + 6 * len(self.patches)
        for rnd in range(max_rounds):
            active = [p for p in self.patches if p.pid not in self.refused and p.pid not in self.split_parents
                      and (self.only is None or p.pid in self.only)]
            if not active:
                break
            try:
                self.current_pid = None
                try:
                    result = self.plan(active)
                except (Refused, BatchRefused):
                    raise
                except Exception as exc:          # a bug while building one patch refuses that patch
                    if self.current_pid is None:
                        raise
                    import traceback
                    self.log('  error on patch %d: %s' % (self.current_pid, traceback.format_exc().splitlines()[-1]))
                    raise Refused(self.current_pid, 'error: %s' % exc.__class__.__name__)
            except BatchRefused as batch:
                for pid, reason in sorted(batch.failures.items()):
                    self._handle_refusal(pid, reason)
                continue
            except Refused as exc:
                self._handle_refusal(exc.pid, exc.reason)
                continue
            self.seconds = time.perf_counter() - t0
            return result
        self.seconds = time.perf_counter() - t0
        return None

    def _handle_refusal(self, pid, reason):
        """An absorbed patch falls back to free-form; a folding free-form patch is cut in two; else refused."""
        exc = Refused(pid, reason)
        if True:
                p = self.patches[exc.pid]
                if p.mode == 'absorb' and exc.pid not in self.force_freeform:
                    self.force_freeform.add(exc.pid)
                    self.log('  patch %d: absorbing failed (%s), building it free-form' % (exc.pid, exc.reason))
                    return
                if p.mode == 'freeform' and exc.reason.startswith(FOLD_REASONS):
                    pieces = self._try_split(p)
                    if pieces:
                        self.split_parents[exc.pid] = exc.reason
                        kids = []
                        for piece in pieces:
                            q = Patch(len(self.patches), R.Region(self.idx, piece))
                            q.depth = getattr(p, 'depth', 0) + 1
                            self.split_from[q.pid] = self.split_from.get(p.pid)
                            self.patches.append(q)
                            kids.append(q.pid)
                            if self.only is not None:
                                self.only.add(q.pid)
                        self.log('  patch %d (%d faces): %s; cut in two at a kink -> patches %s' % (
                            exc.pid, len(p.region.faces), exc.reason, kids))
                        return
                self.refused[exc.pid] = exc.reason
                self.log('  refused patch %d (%d faces): %s' % (exc.pid, len(self.patches[exc.pid].region.faces),
                                                               exc.reason))

    def _try_split(self, p):
        """Two disc-shaped pieces of a patch whose face folds: cut from its sharpest boundary kink that is not one of
        its four corners (a jog of the STL's staircase that a side would have to follow) to the far side of its
        loop, along the patch's own interior edges."""
        from . import split as SP
        from .process import turning
        if getattr(p, 'depth', 0) >= MAX_SPLIT_DEPTH or not hasattr(p, 'loop') or not hasattr(p, 'pdata'):
            return None
        nl = len(p.loop)
        pts = np.array([p.pdata.pts[p.pdata.local[v]] for v in p.lv])
        nrm = np.array([p.pdata.normals[p.pdata.local[v]] for v in p.lv])
        local = np.array([abs(turning(pts, nrm, i)) for i in range(nl)])
        corners = set(getattr(p, 'corners', []))
        seg = np.linalg.norm(np.roll(pts, -1, axis=0) - pts, axis=1)
        cum = np.r_[0.0, np.cumsum(seg)]
        total = cum[-1]
        reg = p.region
        adj, bv = SP._graph(self.idx, reg)
        order = [int(i) for i in np.argsort(-local) if int(i) not in corners and local[i] > SPLIT_KINK_DEG]
        crease_at = getattr(p, 'crease_at', None)
        if crease_at is not None:          # a face that creases inside: cut first where its crease starts
            order = [crease_at] + [i for i in order if i != crease_at]
        natural = []
        if SPLIT_TO_CORNER:
            from .process import windowed_turning
            natural = [j for j, t in enumerate(windowed_turning(pts, nrm)) if abs(t) > 45.0]
        for i in order[:8]:
            targets, corner_targets = set(), set()
            for j in range(nl):
                d = abs(cum[j] - cum[i])
                if min(d, total - d) > 0.3 * total:
                    targets.add(p.lv[j])
                if j in natural and min(d, total - d) > 0.2 * total:
                    corner_targets.add(p.lv[j])
            # towards another real corner first, so that both pieces keep four corners; else the nearest far vertex
            for goal in (corner_targets, targets):
                if not goal:
                    continue
                r = SP._shortest(adj, bv, p.lv[i], goal)
                if r is None:
                    continue
                pieces = SP._components(self.idx, reg.faces, set(r[1]))
                if len(pieces) != 2 or min(len(x) for x in pieces) < MIN_FACES:
                    continue
                regs = [R.Region(self.idx, x) for x in pieces]
                if any(len(rg.loops) != 1 or rg.pinched for rg in regs):
                    continue
                return pieces
        return None

    def plan(self, active):
        idx = self.idx
        self.active = {p.pid: p for p in active}
        owner = {}
        for p in active:
            for f in p.region.faces:
                owner[f] = p.pid
        self.owner = owner

        def own(f):
            return ('patch', owner[f]) if f in owner else ('face', f)
        # --- per patch: loop, data, mode (failures of one round are gathered and handled together)
        failures = {}
        for p in active:
            self.current_pid = p.pid
            reg = p.region
            if reg.pinched:
                failures[p.pid] = 'pinched boundary'
                continue
            if len(reg.loops) != 1:
                failures[p.pid] = '%d boundary loops' % len(reg.loops)
                continue
            p.loop = oriented_loop(idx, reg, reg.loops[0])
            if p.loop[-1][2] != p.loop[0][1]:
                failures[p.pid] = 'open loop'
                continue
            p.pdata = PatchData(idx, reg, self.stl, snap=0.005)
            p.lv = [a for _, a, _ in p.loop]
            p.owners = [own(reg.outer_face(e)) for e, _, _ in p.loop]
            p.mode, p.host = 'freeform', None
            # absorb: the patch lies on one of its kept analytic neighbours
            best = None
            shared = defaultdict(float)
            for (e, _, _), o in zip(p.loop, p.owners):
                if o[0] == 'face':
                    shared[o[1]] += idx.edge_length[e]
            for f, length in sorted(shared.items(), key=lambda x: -x[1]):
                if idx.kind[f] not in ANALYTIC:
                    continue
                sf = self.surf_of_face(f)
                d = max(sf.project(q)[2] for q in p.pdata.pts)
                if d <= ABSORB_TOL:
                    best = (f, d)
                    break
            if best is not None and p.pid not in self.force_freeform:
                runs_on_host = self._runs_of(p, ('face', best[0]))
                if len(runs_on_host) == 1:
                    p.mode, p.host, p.absorb_dist = 'absorb', best[0], best[1]
        if failures:
            raise BatchRefused(failures)
        # --- runs and borders
        self.borders = []
        border_of = {}           # (patch, edge) -> (border, same direction?)
        for p in active:
            p.runs = []
            nl = len(p.loop)
            starts = self._run_starts(p)
            for k, i0 in enumerate(starts):
                i1 = starts[(k + 1) % len(starts)]
                if i1 <= i0:
                    i1 += nl
                p.runs.append(dict(i0=i0, i1=i1, owner=p.owners[i0], ids=[i % nl for i in range(i0, i1 + 1)]))
        for p in active:
            for r in p.runs:
                edges = [p.loop[i][0] for i in r['ids'][:-1]]
                if r['owner'][0] == 'patch' and (r['owner'][1], edges[0]) in border_of:
                    b, _ = border_of[(r['owner'][1], edges[0])]
                    if set(edges) != set(b.edges):
                        raise Refused(p.pid, 'a border with patch %d is split differently on the two sides' % r['owner'][1])
                    r['border'], r['same'] = b, False
                    for e in edges:
                        border_of[(p.pid, e)] = (b, False)
                    continue
                if p.mode == 'absorb' and r['owner'] == ('face', p.host):
                    r['border'] = None          # merged away
                    continue
                vids = [p.lv[i] for i in r['ids']]
                pts = np.array([p.pdata.pts[p.pdata.local[v]] for v in vids])
                dense, vpos = self._densify(pts, edges, vids)
                b = Border(len(self.borders), vids, pts, [(('patch', p.pid), True), (r['owner'], False)], dense, vpos)
                b.edges = list(edges)
                b.angle = float(np.median([p.region.border_angle(e) for e in edges]))
                self.borders.append(b)
                r['border'], r['same'] = b, True
                for e in edges:
                    border_of[(p.pid, e)] = (b, True)
        # --- junctions: every border end
        ends = set()
        for b in self.borders:
            ends.add(b.vids[0])
            ends.add(b.vids[-1])
        for p in active:
            if p.mode == 'absorb':
                for r in p.runs:
                    if r['border'] is None:
                        ends.add(p.lv[r['ids'][0]])
                        ends.add(p.lv[r['ids'][-1]])
        self.junction_pos, self.pinned, self.moves = {}, set(), []
        for v in ends:
            self._solve_junction(v)
        # --- border curves
        for b in self.borders:
            self.current_pid = b.sides[0][0][1]
            try:
                self._build_curve(b)
            except Refused as exc:
                failures.setdefault(exc.pid, exc.reason)
        self.current_pid = None
        if failures:
            raise BatchRefused(failures)
        self._align_pcurves(active)
        # --- free-form corners, splits, pieces, edges
        for p in active:
            if p.mode == 'freeform':
                self.current_pid = p.pid
                try:
                    self._corners(p)
                except Refused as exc:
                    failures.setdefault(exc.pid, exc.reason)
        self.current_pid = None
        if failures:
            raise BatchRefused(failures)
        self._pieces_and_edges()
        # --- faces
        new_faces, replaced = [], {}
        reps = defaultdict(dict)       # kept face -> {frozenset(old edges): callable}
        for p in active:
            if p.mode == 'freeform':
                self.current_pid = p.pid
                try:
                    new_faces.append(self._freeform_face(p))
                except Refused as exc:
                    failures.setdefault(exc.pid, exc.reason)
                except Exception as exc:          # a bug while building one patch refuses that patch
                    failures.setdefault(p.pid, 'error: %s' % exc.__class__.__name__)
        self.current_pid = None
        if failures:
            raise BatchRefused(failures)
        self.retrim_patches = defaultdict(set)
        for p in active:
            self._register_retrims(p, reps)
        # (re-trimmed faces are checked after the assembly, once the new edges carry their measured tolerances)
        for f, rep in reps.items():
            replaced[f] = SG.retrim_face(idx, f, rep)
        self.new_face_patch = {}
        self.new_face_shell = []
        for p in active:
            if p.mode == 'freeform':
                self.new_face_patch[id(p.face)] = p.pid
                self.new_face_shell.append(int(idx.face_shell[p.region.faces[0]]))
        # area balance: a smooth face over a patch covers about the area of the triangles it replaces (the border
        # slivers move between it and its neighbours); much more means it folds back over itself somewhere
        from OCP.BRepGProp import BRepGProp as _BG
        from OCP.GProp import GProp_GProps as _GP

        def _area(face):
            g = _GP()
            _BG.SurfaceProperties_s(face, g)
            return g.Mass()
        for p in active:
            old = float(idx.area[p.region.faces].sum())
            new = _area(p.face) if p.mode == 'freeform' else 0.0
            touched = {r['owner'][1] for r in p.runs if r['owner'][0] == 'face'}
            for f in touched:
                if f in replaced:
                    old += float(idx.area[f])
                    new += _area(replaced[f])
            base = float(idx.area[p.region.faces].sum())
            p.darea = new - old
            if p.darea > AREA_SHARE * base + 0.002:       # a fold always adds area
                failures[p.pid] = 'area changes by %+.4f mm2 over %.3f mm2: the face folds' % (p.darea, base)
        # a re-trim may not leave a neighbour a sliver: narrower than SLIVER_MM and less than half as wide as it was
        # (a new border curve cutting most of a small face away leaves a lens a fraction of a micrometre wide)
        from OCP.TopExp import TopExp as _TE
        from OCP.TopTools import TopTools_IndexedMapOfShape as _Map
        from OCP.TopAbs import TopAbs_EDGE as _EDGE

        def _perimeter(face):
            m = _Map()
            _TE.MapShapes_s(face, _EDGE, m)
            total = 0.0
            for i in range(1, m.Extent() + 1):
                g = _GP()
                _BG.LinearProperties_s(m.FindKey(i), g)
                total += g.Mass()
            return total
        for f, face in replaced.items():
            old_per = float(sum(idx.edge_length[e] for e in idx.face_edges[f]))
            old_w = 2 * float(idx.area[f]) / old_per if old_per > 0 else float('inf')
            per = _perimeter(face)
            new_w = 2 * _area(face) / per if per > 0 else float('inf')
            if new_w < SLIVER_MM and new_w < 0.5 * old_w:
                for pid in sorted(self.retrim_patches[f]):
                    failures.setdefault(pid, 'leaves face %d a sliver %.5f mm wide (was %.5f mm)' % (f, new_w, old_w))
        if failures:
            raise BatchRefused(failures)
        removed = set()
        for p in active:
            removed |= set(p.region.faces)
        return removed, replaced, new_faces

    def _runs_of(self, p, owner):
        return [i for i in self._run_starts(p) if p.owners[i] == owner]

    def _run_starts(self, p):
        """Loop positions where a run starts: the neighbour changes, or the boundary turns sharply."""
        from .process import windowed_turning
        nl = len(p.loop)
        if not hasattr(p, 'turns'):
            pts = np.array([p.pdata.pts[p.pdata.local[v]] for v in p.lv])
            normals = np.array([p.pdata.normals[p.pdata.local[v]] for v in p.lv])
            p.turns = windowed_turning(pts, normals)
        sharp = [i for i in range(nl) if abs(p.turns[i]) > TURN_DEG and p.owners[i][0] == 'face']
        if ONE_SPLIT_PER_TURN and sharp:
            # the windowed turning marks every vertex within its window of a sharp corner; a run started at each
            # leaves one-edge pieces either side of the corner, whose joints the face creases along. Keep the vertex
            # of each cluster with the sharpest local turn.
            from .process import turning
            pts = np.array([p.pdata.pts[p.pdata.local[v]] for v in p.lv])
            normals = np.array([p.pdata.normals[p.pdata.local[v]] for v in p.lv])
            marked, kept = set(sharp), []
            for i in sharp:
                if (i - 1) % nl in marked and len(marked) < nl:
                    continue                                  # not the first vertex of its cluster
                cluster, j = [i], (i + 1) % nl
                while j in marked and j != i:
                    cluster.append(j)
                    j = (j + 1) % nl
                kept.append(max(cluster, key=lambda k: abs(turning(pts, normals, k))))
            sharp = kept
        sharp = set(sharp)
        return [i for i in range(nl) if p.owners[i] != p.owners[i - 1] or i in sharp] or [0]

    def _densify(self, pts, edges, vids):
        """Points along the run's old edges every DENSE_MM, with the index of each vertex among them."""
        from OCP.BRepAdaptor import BRepAdaptor_Curve
        dense, vpos = [pts[0]], [0]
        for k, e in enumerate(edges):
            a, b = pts[k], pts[k + 1]
            n = int(math.ceil(np.linalg.norm(b - a) / DENSE_MM))
            if n > 1:
                c = BRepAdaptor_Curve(self.idx.edge(e))
                f, l = c.FirstParameter(), c.LastParameter()
                # run from vertex k to k+1 along the edge
                if self.idx.edge_ends[e][0] != vids[k]:
                    f, l = l, f
                for j in range(1, n):
                    dense.append(xyz(c.Value(f + (l - f) * j / n)))
            dense.append(b)
            vpos.append(len(dense) - 1)
        return np.array(dense), vpos

    # ------------------------------------------------------------------ junctions

    def _constraints_at(self, v):
        """Distinct surfaces that must pass through vertex v: kept faces there and absorbing hosts."""
        idx = self.idx
        faces = set()
        for e in idx.vertex_edges[v]:
            for f in idx.edge_faces[e]:
                faces.add(f)
        out = []
        for f in sorted(faces):
            if f in self.owner:
                p = self.active[self.owner[f]]
                if p.mode != 'absorb':
                    continue
                f = p.host
            if any(g == f for g, _ in out):
                continue
            out.append((f, self.surf_of_face(f)))
        # drop faces on the same geometric surface as one already listed
        p0 = idx.point[v]
        uniq = []
        for f, s in out:
            if any(self.idx.kind[g] == self.idx.kind[f] and self.same_surface(g, f, [p0]) for g, _ in uniq):
                continue
            uniq.append((f, s))
        return uniq

    def _solve_junction(self, v):
        p0 = self.idx.point[v]
        cons = self._constraints_at(v)
        self.junction_pos[v] = p0
        if not cons:
            return
        gap = max(s.project(p0)[2] for _, s in cons)
        if gap <= CURVE_TOL:
            return
        x = None
        if len(cons) == 1:
            r = cons[0][1].project(p0)
            x = cons[0][1].value(r[0], r[1])
        elif len(cons) == 2:
            r = on_both(cons[0][1], cons[1][1], p0)
            if r is not None and r[3] <= CURVE_TOL:
                x = r[0]
        else:
            r = on_three(cons[0][1], cons[1][1], cons[2][1], p0)
            if r is not None and r[1] <= 1e-10:
                x = r[0]
                if any(s.project(x)[2] > CURVE_TOL for _, s in cons[3:]):
                    x = None
        if x is None or np.linalg.norm(x - p0) > min(MOVE_TOL, 3 * gap + 1e-9):
            self.pinned.add(v)
            return
        self.junction_pos[v] = x
        self.moves.append((v, x))

    # ------------------------------------------------------------------ curves

    def _side_surface(self, side):
        """(kind, Surf, face) for one side of a border: ('face', f) -> the kept face's surface; an absorbed patch
        -> its host's surface; a free-form patch -> None."""
        kind, key = side
        if kind == 'face':
            return self.surf_of_face(key), key
        p = self.active[key]
        if p.mode == 'absorb':
            return self.surf_of_face(p.host), p.host
        return None, None

    def _side_key(self, side):
        kind, key = side
        if kind == 'face':
            return ('face', key)
        p = self.active[key]
        return ('host', p.host) if p.mode == 'absorb' else ('free',)

    def _build_curve(self, b):
        ckey = (tuple(b.vids), tuple(self._side_key(s) for s, _ in b.sides), b.vids[0] in self.pinned,
                b.vids[-1] in self.pinned, tuple(np.round(self.junction_pos[b.vids[0]], 12)),
                tuple(np.round(self.junction_pos[b.vids[-1]], 12)))
        hit = self.curve_cache.get(ckey)
        if hit is not None:
            if isinstance(hit, Refused):
                raise Refused(b.sides[0][0][1], hit.reason)
            b.curve, b.t = hit
            return
        try:
            self._build_curve_uncached(b)
        except Refused as exc:
            self.curve_cache[ckey] = exc
            raise
        self.curve_cache[ckey] = (b.curve, b.t)

    def _build_curve_uncached(self, b):
        pts = b.dense.copy()
        pts[0] = self.junction_pos[b.vids[0]]
        pts[-1] = self.junction_pos[b.vids[-1]]
        pin = (b.vids[0] in self.pinned, b.vids[-1] in self.pinned)
        (s1, f1), (s2, f2) = (self._side_surface(s) for s, _ in b.sides)
        pid = b.sides[0][0][1]
        free_free = s1 is None and s2 is None
        crease = getattr(b, 'angle', 0.0) > CREASE_DEG
        if free_free or crease:
            # vertices only: on a crease they lie on both surfaces (the chords between them cut inside the curve);
            # with no surface to project onto, the chords' points lie inside a curved surface
            # no surface to project onto: the chords' points lie inside a curved surface, so use the vertices only
            pts = b.pts.copy()
            pts[0] = self.junction_pos[b.vids[0]]
            pts[-1] = self.junction_pos[b.vids[-1]]
        try:
            if free_free:
                b.curve = curve_3d(pts)
            elif s1 is None or s2 is None:
                s, f = (s2, f2) if s1 is None else (s1, f1)
                b.curve, _ = curve_on_surface(s, pts, pin=pin, interpolate=crease)
                b.curve.pcurves = {f: b.curve.pcurves[id(s)]}
            else:
                if self.same_surface(f1, f2, pts[::max(1, len(pts) // 5)]):
                    b.curve, _ = curve_on_surface(s1, pts, pin=pin)
                    pc1 = b.curve.pcurves[id(s1)]
                    pc2, _, _ = pcurve_of(s2, b.curve.c3d, b.curve.t0, b.curve.t1)
                    b.curve.pcurves = {f1: pc1, f2: pc2}
                else:
                    c = curve_on_two(s1, s2, pts)
                    c.pcurves = {f1: c.pcurves[id(s1)], f2: c.pcurves[id(s2)]}
                    b.curve = c
        except Exception as exc:
            raise Refused(pid, 'border curve: %s' % exc)
        c3d = b.curve.c3d
        for k, q in ((1, pts[0]), (c3d.NbPoles(), pts[-1])):
            if np.linalg.norm(xyz(c3d.Pole(k)) - q) > 0:
                c3d.SetPole(k, gp_Pnt(*map(float, q)))
        # the curve must lie on each side's surface (pinned ends aside, which carry the neighbours' own gap) and
        # follow its points: a crossing that wanders off (nearly tangent surfaces) or two "same" surfaces that
        # part are refused here
        ts = np.linspace(b.curve.t0, b.curve.t1, 60)
        cur = np.array([xyz(c3d.Value(float(t))) for t in ts])
        for s, f in ((s1, f1), (s2, f2)):
            if s is None:
                continue
            dev = max(s.project(q)[2] for q in cur)
            if dev > BORDER_MAX:
                raise Refused(pid, 'border curve lies %.4f mm off face %d' % (dev, f))
        from scipy.spatial import cKDTree
        stray = cKDTree(cur).query(pts)[0].max() if len(pts) > 2 else 0.0
        dense_cur = np.array([xyz(c3d.Value(float(t))) for t in np.linspace(b.curve.t0, b.curve.t1, 400)])
        stray = float(cKDTree(dense_cur).query(pts)[0].max())
        if stray > BORDER_STRAY:
            raise Refused(pid, 'border curve strays %.4f mm from its points' % stray)
        vidx = list(range(len(pts))) if (free_free or crease) else b.vpos
        b.t = arc_params(pts)[vidx]
        # t of each vertex along the curve: the curves are parametrised by the arc length of their points
        if abs(b.t[-1] - b.curve.t1) > 1e-9 * max(1.0, b.t[-1]):
            # curve_on_two re-parametrises by its exact points; map vertices by projection
            b.t = np.array([_closest_t(b.curve, pts[k]) for k in vidx])
            b.t[0], b.t[-1] = b.curve.t0, b.curve.t1

    # ------------------------------------------------------------------ periodic pcurves

    def _shift_to(self, c2d, surf, t, ref):
        """Translate a pcurve by whole periods so that its point at t matches ref (u, v)."""
        from OCP.gp import gp_Vec2d
        q = c2d.Value(float(t))
        du = dv = 0.0
        if surf.uperiod:
            du = surf.uperiod * round((ref[0] - q.X()) / surf.uperiod)
        if surf.vperiod:
            dv = surf.vperiod * round((ref[1] - q.Y()) / surf.vperiod)
        if du or dv:
            c2d.Translate(gp_Vec2d(du, dv))

    def _align_pcurves(self, active):
        """Pcurves on periodic surfaces of existing faces: put them in the face's own sheet, matching the face's
        parameters at a vertex it already has; then walk each absorbed patch's chain so that the new curves on the
        host follow on from one another."""
        from OCP.BRep import BRep_Tool as BT
        idx = self.idx
        done = set()
        for b in self.borders:
            for f, pc in b.curve.pcurves.items():
                s = self.surf_of_face(f)
                if not (s.uperiod or s.vperiod):
                    done.add((b.bid, f))
                    continue
                face = idx.face(f)
                for end, t in ((0, b.curve.t0), (-1, b.curve.t1)):
                    v = b.vids[end]
                    if v in idx.face_vertices[f]:
                        q = BT.Parameters_s(idx.vertex(v), face)
                        self._shift_to(pc, s, t, (q.X(), q.Y()))
                        done.add((b.bid, f))
                        break
        for p in active:
            if p.mode != 'absorb':
                continue
            k = next(j for j, r in enumerate(p.runs) if r['border'] is None)
            chain = p.runs[k + 1:] + p.runs[:k]
            s = self.surf_of_face(p.host)
            if not (s.uperiod or s.vperiod):
                continue
            prev_end = None
            for r in chain:
                b = r['border']
                pc = b.curve.pcurves[p.host]
                t_start, t_end = (b.curve.t0, b.curve.t1) if r['same'] else (b.curve.t1, b.curve.t0)
                if prev_end is not None and (b.bid, p.host) not in done:
                    self._shift_to(pc, s, t_start, prev_end)
                    done.add((b.bid, p.host))
                q = pc.Value(float(t_end))
                prev_end = (q.X(), q.Y())

    # ------------------------------------------------------------------ free-form

    def _corners(self, p):
        nl = len(p.loop)
        pts = np.array([self.junction_pos.get(v, p.pdata.pts[p.pdata.local[v]]) for v in p.lv])
        normals = np.array([p.pdata.normals[p.pdata.local[v]] for v in p.lv])
        junction = [p.owners[i] != p.owners[i - 1] for i in range(nl)]
        lengths = np.linalg.norm(np.roll(pts, -1, axis=0) - pts, axis=1)
        # a corner is likeliest where a crease border meets a tangent one (the ends of a fillet strip)
        bonus = np.zeros(nl)
        kind_at = [None] * nl
        for r in p.runs:
            b = r['border']
            if b is None:
                continue
            a = getattr(b, 'angle', 0.0)
            k = 'crease' if a > CREASE_DEG else ('tangent' if a < TANGENT_DEG else 'kink')
            for i in r['ids'][:-1]:
                kind_at[i] = k
        for i in range(nl):
            if kind_at[i] and kind_at[i - 1] and {kind_at[i], kind_at[i - 1]} == {'crease', 'tangent'}:
                bonus[i] = 40.0
        strip = self._strip_corners(p, lengths) if STRIP_LAYOUT else None
        try:
            p.corners = strip if strip else choose_corners(pts, normals, junction, lengths, turns=p.turns, bonus=bonus)
        except Exception as exc:
            raise Refused(p.pid, 'corners: %s' % exc)
        p.layout = 'strip' if strip else 'turning'
        if SNAP_CORNERS and not strip:
            p.corners = self._snap_corners(p, pts, normals)
        for i in p.corners:
            for r in p.runs:
                if i in r['ids'][1:-1]:
                    k = r['ids'].index(i)
                    b = r['border']
                    kb = k if r['same'] else len(b.vids) - 1 - k
                    b.splits.add(float(b.t[kb]))

    def tangent_share(self, f):
        """Share of face f's boundary length along which it meets the face across tangentially: outward normals
        within TANGENT_DEG at the middle of each edge. A fillet or round meets the faces it joins tangentially along
        its long sides; a hole, a wall or a flat meets its neighbours at creases."""
        hit = self.tangent_share_cache.get(f)
        if hit is not None:
            return hit
        from OCP.BRepAdaptor import BRepAdaptor_Curve
        from .brep_index import surface_normal
        idx = self.idx

        def normal(g, point):
            if idx.kind[g] == 'plane':
                return idx.normal[g]
            n, _ = surface_normal(idx.face(g), point)
            return n
        total = tangent = 0.0
        for e in idx.face_edges[f]:
            length = float(idx.edge_length[e])
            others = [g for g in idx.edge_faces[e] if g != f]
            if not others or length <= 0:
                continue
            total += length
            c = BRepAdaptor_Curve(idx.edge(e))
            q = c.Value(0.5 * (c.FirstParameter() + c.LastParameter()))
            point = np.array([q.X(), q.Y(), q.Z()])
            a, b = normal(f, point), normal(others[0], point)
            if a is None or b is None:
                continue
            if math.degrees(math.acos(float(np.clip(a @ b, -1.0, 1.0)))) < TANGENT_DEG:
                tangent += length
        share = tangent / total if total > 0 else 0.0
        self.tangent_share_cache[f] = share
        return share

    def _relaxed_blend(self, f):
        """With RELAX_BLENDS: True when kept face f is a blend (curved, tangent to its neighbours along at least
        BLEND_TANGENT_SHARE of its boundary), so a new face may be tangent to it. Users rarely offset blends, and they
        do not offset cleanly anyway; planes and walls stay protected."""
        if not RELAX_BLENDS or self.idx.kind[f] == 'plane':
            return False
        radius = self._blend_radius(f)
        if radius is None or radius > BLEND_MAX_RADIUS:     # a wall whose own edges are rounded is tangent too
            return False
        share = self.tangent_share(f)
        if share >= BLEND_TANGENT_SHARE:
            self.relaxed_faces[int(f)] = round(share, 3)
            return True
        return False

    def _blend_radius(self, f):
        """The radius a blend would have: a cylinder's or sphere's radius, a torus's tube radius; None otherwise."""
        from OCP.BRep import BRep_Tool
        from OCP.GeomAdaptor import GeomAdaptor_Surface
        kind = self.idx.kind[f]
        s = GeomAdaptor_Surface(BRep_Tool.Surface_s(self.idx.face(f)))
        try:
            if kind == 'cylinder':
                return s.Cylinder().Radius()
            if kind == 'torus':
                return s.Torus().MinorRadius()
            if kind == 'sphere':
                return s.Sphere().Radius()
        except Exception:                           # noqa: BLE001
            return None
        return None

    def _snap_corners(self, p, pts, normals):
        """Each corner moved to the sharpest local turn within two vertices of it. The windowed turning that picks the
        corners spreads a sharp corner over its neighbours, so a corner can land one vertex off it; the true corner is
        then just inside a side, where the side has a joint and the face creases (a box corner: 26-33 degrees)."""
        from .process import turning
        nl = len(p.loop)
        local = np.array([abs(turning(pts, normals, i)) for i in range(nl)])
        moved = []
        for c in p.corners:
            best = max(((c + d) % nl for d in (-2, -1, 0, 1, 2)), key=lambda j: local[j])
            moved.append(best if local[best] > max(20.0, 1.5 * local[c]) else c)
        rank = sorted(range(4), key=lambda k: p.corners[k])
        order = [moved[k] for k in rank]
        if len(set(moved)) != 4 or order != sorted(order):    # a move that would reorder or merge corners: keep them
            return p.corners
        return moved

    def _strip_corners(self, p, lengths):
        """A sweep-like layout for a blend strip: its rails are the runs tangent to kept faces (a round's two sides,
        tangent to the faces it joins), the rest its ends (creases, kinks, or borders with other patches). When rails
        and ends alternate in exactly four stretches, the four switches are the corners, so u runs along the rails
        however sharply they bend (a round wrapping a tip) and v across. Corners chosen by turning instead put a
        sharp bend of a rail in a corner and a true end of the strip inside a side, where the face folds."""
        nl = len(p.loop)
        rail = [False] * nl
        for r in p.runs:
            b = r['border']
            if b is None or r['owner'][0] != 'face' or getattr(b, 'angle', 90.0) >= TANGENT_DEG:
                continue
            for i in r['ids'][:-1]:
                rail[i] = True
        switches = [i for i in range(nl) if rail[i] != rail[i - 1]]
        if len(switches) != 4:
            return None
        total = float(np.sum(lengths))
        cum = np.r_[0.0, np.cumsum(lengths)]
        for a, b in zip(switches, switches[1:] + switches[:1]):
            side = (cum[b] - cum[a]) if b > a else (total - cum[a] + cum[b])
            if side < STRIP_MIN_SIDE * total:
                return None
        return sorted(switches)

    def _pieces_and_edges(self):
        for b in self.borders:
            ts = sorted({float(b.t[0]), float(b.t[-1])} | b.splits)
            c = b.curve
            verts = {}
            for t in ts:
                if abs(t - b.t[0]) < 1e-12:
                    verts[t] = self.idx.vertex(b.vids[0])
                elif abs(t - b.t[-1]) < 1e-12:
                    verts[t] = self.idx.vertex(b.vids[-1])
                else:
                    verts[t] = SG.make_vertex(c.value(t))
            b.pieces = []
            for ta, tb in zip(ts[:-1], ts[1:]):
                e = TopoDS_Edge()
                SG.B.MakeEdge(e, c.c3d, SG.MIN_TOL)
                SG.B.Add(e, verts[ta].Oriented(TopAbs_FORWARD))
                SG.B.Add(e, verts[tb].Oriented(TopAbs_REVERSED))
                SG.B.Range(e, ta, tb)
                surfaces = []
                for f, pc in c.pcurves.items():
                    SG.add_pcurve(e, self.idx.face(f), pc)
                    surfaces.append(SG.face_surface(self.idx.face(f)))
                b.pieces.append(dict(ta=ta, tb=tb, edge=e, faces=list(c.pcurves), surfaces=surfaces))

    def _run_pieces(self, p, r):
        """The pieces of run r in the patch's direction: list of (piece, forward) with forward = the patch runs
        along the piece's own (ascending t) direction."""
        b = r['border']
        if r['same']:
            return [(pc, True) for pc in b.pieces]
        return [(pc, False) for pc in reversed(b.pieces)]

    def _freeform_face(self, p):
        nl = len(p.loop)
        pos_in_loop = {}
        seq = []                      # (piece, forward, loop position where it starts, where it ends)
        for r in p.runs:
            b = r['border']
            # loop positions of the piece ends: map t back to the run's vertex positions
            tvals = b.t if r['same'] else b.t[::-1]
            for pc, fwd in self._run_pieces(p, r):
                t_start, t_end = (pc['ta'], pc['tb']) if fwd else (pc['tb'], pc['ta'])
                k0 = int(np.argmin(np.abs(tvals - t_start)))
                k1 = int(np.argmin(np.abs(tvals - t_end)))
                seq.append((pc, fwd, r['ids'][k0], r['ids'][k1], r))
        # rotate so that the sequence starts at the first corner
        c0 = p.corners[0]
        k = next(j for j, s in enumerate(seq) if s[2] == c0)
        seq = seq[k:] + seq[:k]
        sides = [[] for _ in range(4)]
        side = 0
        for s in seq:
            if side < 3 and s[2] == p.corners[side + 1]:
                side += 1
            sides[side].append(s)
        if any(not x for x in sides):
            raise Refused(p.pid, 'a side without pieces')
        side_curves, side_bounds = [], []
        for pieces in sides:
            bs, lens = [], []
            for pc, fwd, _, _, r in pieces:
                c3d = r['border'].curve.c3d
                ta, tb = (pc['ta'], pc['tb']) if fwd else (pc['tb'], pc['ta'])
                bs.append(piece_bspline(c3d, ta, tb))
                lens.append(abs(pc['tb'] - pc['ta']))
            sc, bounds = join_side(bs, lens)
            side_curves.append(sc)
            side_bounds.append(bounds)
        surf = SideSurface(side_curves[0], side_curves[1], side_curves[2].Reversed(), side_curves[3].Reversed())
        if surf.corner_gap > 1e-9:
            raise Refused(p.pid, 'sides do not meet (%.1e)' % surf.corner_gap)
        p.surf = surf
        pd = p.pdata
        # parameters: boundary vertices from their place along the sides
        bnd_uv = {}
        for si, pieces in enumerate(sides):
            for (pc, fwd, i0, i1, r), (ua, ub) in zip(pieces, side_bounds[si]):
                b = r['border']
                tvals = b.t if r['same'] else b.t[::-1]
                ids = r['ids']
                k = ids.index(i0)          # walk the run's vertices from i0 to i1
                ta, tb = (pc['ta'], pc['tb']) if fwd else (pc['tb'], pc['ta'])
                while True:
                    tv = tvals[k]
                    frac = (tv - ta) / (tb - ta) if tb != ta else 0.0
                    x = ua + min(max(frac, 0.0), 1.0) * (ub - ua)
                    bnd_uv[pd.local[p.lv[ids[k]]]] = [(x, 0.0), (1.0, x), (1.0 - x, 1.0), (0.0, 1.0 - x)][si]
                    if ids[k] == i1 or k == len(ids) - 1:
                        break
                    k += 1
        uv = mean_value_embedding(pd.pts, pd.tris, bnd_uv)
        # STL vertices inside the patch's merged flat faces: parameters from the triangle they lie in
        n_vert = len(pd.pts)
        if len(pd.extra):
            uv_extra = np.einsum('kj,kjc->kc', pd.extra_bary, uv[pd.tris[pd.extra_tri]])
            uv = np.vstack([uv, uv_extra])
        # weak points on the replaced triangles (centroids, inner edge midpoints): they keep the face on the
        # triangles where no vertex holds it
        samples, s_uv = [], []
        edge_use = defaultdict(int)
        for t in pd.tris:
            for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
                edge_use[(min(a, b), max(a, b))] += 1
        for t in pd.tris:
            samples.append(pd.pts[t].mean(0))
            s_uv.append(uv[t].mean(0))
        for (a, b), c in edge_use.items():
            if c == 2:
                samples.append((pd.pts[a] + pd.pts[b]) / 2)
                s_uv.append((uv[a] + uv[b]) / 2)
        samples = np.array(samples).reshape(-1, 3)
        uv = np.vstack([uv, np.array(s_uv).reshape(-1, 2)])
        # tangency samples along tangent pieces against kept faces or absorbed hosts
        tangent = []
        for si, pieces in enumerate(sides):
            name = ['bottom', 'right', 'top', 'left'][si]
            for (pc, fwd, i0, i1, r), (ua, ub) in zip(pieces, side_bounds[si]):
                other = r['border'].sides[1][0] if r['same'] else r['border'].sides[0][0]
                s_other, f_other = self._side_surface(other)
                if s_other is None:
                    continue
                angs = [p.region.border_angle(p.loop[i][0]) for i in r['ids'][:-1]]
                if not angs or np.median(angs) >= TANGENT_DEG:
                    continue
                # Fusion cannot offset a design face that an unrecognised B-spline meets tangentially (no vertex where
                # the offset face would meet it): such a blend stays as v0.5.16 had it, for the re-fillet routes
                if (self.idx.kind[f_other] in DESIGN_KINDS and not self.cand[f_other]
                        and self.idx.area[f_other] >= DESIGN_MIN_MM2 and not self._relaxed_blend(f_other)):
                    raise Refused(p.pid, 'tangent to kept face %d (%s, %.1f mm2), which Fusion could then not offset'
                                  % (f_other, self.idx.kind[f_other], self.idx.area[f_other]))
                xs = np.linspace(ua, ub, 12)[1:-1]
                ns = []
                c3d = r['border'].curve.c3d
                ta, tb = (pc['ta'], pc['tb']) if fwd else (pc['tb'], pc['ta'])
                for x in xs:
                    t = ta + (x - ua) / (ub - ua) * (tb - ta)
                    q = xyz(c3d.Value(float(t)))
                    rr = s_other.project(q)
                    ns.append(s_other.normal(rr[0], rr[1]))
                tangent.append((name, xs if si in (0, 1) else 1.0 - xs, np.array(ns)))
        pts = np.vstack([pd.pts, pd.extra, samples])
        n_real = n_vert + len(pd.extra)
        weight = np.r_[np.ones(n_real), np.full(len(samples), SAMPLE_WEIGHT)]
        # better start parameters: each point's foot on the Coons surface of the sides, where Newton finds one
        # inside the domain (the embedding alone skews thin fans of long triangles)
        S0 = Surf(surf.geom())
        for k in range(len(pts)):
            if k < n_vert and k in bnd_uv:
                continue
            rr = S0._newton(pts[k], tuple(np.clip(uv[k], 1e-6, 1 - 1e-6)))
            if rr is not None and 0 <= rr[0] <= 1 and 0 <= rr[1] <= 1:
                uv[k] = rr[:2]
        fkey = (p.pid, tuple(p.corners), tuple(len(s) for s in sides),
                tuple(np.round(curve_data(c)[0], 10).tobytes() for c in side_curves),
                tuple((name, np.round(xs, 10).tobytes(), np.round(ns, 10).tobytes()) for name, xs, ns in tangent))
        hit = self.fit_cache.get(fkey)
        if hit is not None:
            surf.P, uv, use = hit[0].copy(), hit[1].copy(), hit[2].copy()
        else:
            start_xyz = surf.evaluate(uv)
            use = np.array([k not in bnd_uv for k in range(len(pts))]) | (np.linalg.norm(start_xyz - pts, axis=1) < OUTSIDE_MM)
            for it in range(5):
                surf.fit(pts[use], uv[use], tangent=tangent, smooth=self.smooth, weights=weight[use])
                S = Surf(surf.geom())
                use_next = np.zeros(len(pts), bool)
                for k in range(len(pts)):
                    rr = S._newton(pts[k], tuple(np.clip(uv[k], 1e-9, 1 - 1e-9)))
                    if rr is None:
                        continue
                    if -1e-9 <= rr[0] <= 1 + 1e-9 and -1e-9 <= rr[1] <= 1 + 1e-9:
                        uv[k] = (min(max(rr[0], 0.0), 1.0), min(max(rr[1], 0.0), 1.0))
                        use_next[k] = True
                use = use_next
            self.fit_cache[fkey] = (surf.P.copy(), uv.copy(), use.copy())
        g = surf.geom()
        (crease, along_u, knot), lines = _worst_crease(g, with_lines=True)
        p.crease = crease
        nu = sum(1 for a, _, ang in lines if a and ang > CREASE_REPORT_DEG)
        nv = sum(1 for a, _, ang in lines if not a and ang > CREASE_REPORT_DEG)
        p.fusion_splits = (nu + 1) * (nv + 1) - 1
        if crease > KINK_DEG:
            # the side joint the creasing knot line starts from: where the fallback cuts the patch first
            p.crease_at = None
            for si in ((0, 2) if along_u else (1, 3)):
                x = knot if si in (0, 1) else 1.0 - knot
                for (pc, fwd, i0, i1, r), (ua, ub) in zip(sides[si], side_bounds[si]):
                    if abs(ub - x) < 1e-6 and ub < 1.0 - 1e-6:
                        p.crease_at = i1
                    elif abs(ua - x) < 1e-6 and ua > 1e-6:
                        p.crease_at = i0
            raise Refused(p.pid, 'face creases %.1f deg inside, along a knot line from a side joint' % crease)
        S = Surf(g)
        pts, uv, use = pts[:n_real], uv[:n_real], use[:n_real]
        dist = np.array([S.project(pts[k], tuple(uv[k]))[2] if use[k] else np.nan for k in range(len(pts))])
        p.fit_dist = dist
        p.on_face = use
        if np.nanmax(dist) > FIT_TOL:
            raise Refused(p.pid, 'fit misses a vertex by %.4f mm' % np.nanmax(dist))
        # the face's own normal (Su x Sv, the side the face will face) must agree with the STL's outward normals
        agree = []
        corners_uv = np.array([(0, 0), (1, 0), (1, 1), (0, 1)], float)
        for k in np.flatnonzero(use[:n_vert]):
            if k in bnd_uv or np.min(np.linalg.norm(corners_uv - uv[k], axis=1)) < 0.08:
                continue           # on the border or by a corner, where the parameters pinch, the normal says little
            nn = S.normal(*uv[k])
            if nn is not None:
                agree.append(float(nn @ pd.normals[k]))
        agree = np.array(agree)
        if len(agree) and (agree > 0).mean() < 0.98:
            raise Refused(p.pid, 'face normal disagrees with the STL at %.0f%% of its points' % (100 * (agree <= 0).mean()))
        # the other way round: the face must stay near the STL's triangles between the vertices too
        grid = np.linspace(0.02, 0.98, 14)
        gu, gv = np.meshgrid(grid, grid)
        fs = surf.evaluate(np.c_[gu.ravel(), gv.ravel()])
        to_mesh = self.stl.to_mesh(fs)
        p.mesh_dev = float(to_mesh.max())
        if p.mesh_dev > self.mesh_tol:
            raise Refused(p.pid, 'face strays %.4f mm from the STL triangles (limit %.4f)' % (p.mesh_dev, self.mesh_tol))
        around = {}
        for r in p.runs:
            other = r['border'].sides[1][0] if r['same'] else r['border'].sides[0][0]
            s_other, f_other = self._side_surface(other)
            if s_other is not None:
                around[f_other] = s_other
        for k in np.flatnonzero(~use):
            d_new = S.project(pts[k])
            best = d_new[2] if d_new is not None else np.inf
            for s_other in around.values():
                best = min(best, s_other.project(pts[k])[2])
            dist[k] = best
            if best > FIT_TOL:
                raise Refused(p.pid, 'a vertex off the face lies %.4f mm from every surface around it' % best)
        interior = np.array([k not in bnd_uv for k in range(len(pts))])
        if interior.sum() and use[interior].sum() < 0.5 * interior.sum():
            raise Refused(p.pid, 'only %d of %d inner vertices on the face' % (use[interior].sum(), interior.sum()))
        p.geom = g
        loc = _identity()
        # a fitted face whose poles are coplanar is a plane: write it as one (its sides, being its boundary rows,
        # lie in that plane too), with each edge's pcurve the plane's own projection of its 3D curve
        plane = None
        P = surf.P.reshape(-1, 3)
        c0 = P.mean(0)
        _, _, vt = np.linalg.svd(P - c0, full_matrices=False)
        nrm = vt[-1]
        if np.abs((P - c0) @ nrm).max() <= PLANE_SNAP_MM:
            from OCP.Geom import Geom_Plane
            from OCP.gp import gp_Ax3, gp_Dir
            if nrm @ pd.normals.sum(0) < 0:
                nrm = -nrm
            plane = Geom_Plane(gp_Ax3(gp_Pnt(*map(float, c0)), gp_Dir(*map(float, nrm))))
            p.is_plane = True
        target = plane if plane is not None else g
        wire_edges = []
        for si, pieces in enumerate(sides):
            for (pc, fwd, i0, i1, r), (ua, ub) in zip(pieces, side_bounds[si]):
                def uv_at(x, si=si):
                    return [(x, 0.0), (1.0, x), (1.0 - x, 1.0), (0.0, 1.0 - x)][si]
                ta, tb = (pc['ta'], pc['tb']) if fwd else (pc['tb'], pc['ta'])
                if plane is not None:
                    line = _plane_pcurve(plane, BRep_Tool.Curve_s(pc['edge'], 0.0, 0.0))
                else:
                    a_uv, b_uv = uv_at(ua), uv_at(ub)
                    if ta < tb:
                        line = SG.line2d(a_uv, b_uv, ta, tb)
                    else:
                        line = SG.line2d(b_uv, a_uv, tb, ta)
                SG.add_pcurve(pc['edge'], (target, loc), line)
                pc['surfaces'].append((target, loc))
                wire_edges.append(pc['edge'].Oriented(TopAbs_FORWARD if fwd else TopAbs_REVERSED))
        face = SG.face_on(target, loc, [SG.wire_of(wire_edges)], TopAbs_FORWARD)
        p.face = face
        return face

    # ------------------------------------------------------------------ re-trims

    def _register_retrims(self, p, reps):
        nl = len(p.loop)
        pos_of_edge = {p.loop[i][0]: i for i in range(nl)}
        for r in p.runs:
            kind, key = r['owner']
            if kind != 'face':
                continue
            old = [p.loop[i][0] for i in r['ids'][:-1]]
            if r['border'] is None:
                # absorbed into this host: the host's run is replaced by the patch's other runs, in its direction
                k = p.runs.index(r)
                chain = []
                for r2 in p.runs[k + 1:] + p.runs[:k]:
                    chain += self._run_pieces(p, r2)

                def make(first_edge, v_from, chain=chain, pos_of_edge=pos_of_edge, p=p):
                    i = pos_of_edge[first_edge]
                    along = v_from == p.lv[i]
                    seq = chain if not along else list(reversed(chain))
                    return [pc['edge'].Oriented(TopAbs_FORWARD if (fwd != along) else TopAbs_REVERSED)
                            for pc, fwd in seq]
            else:
                pieces = self._run_pieces(p, r)

                def make(first_edge, v_from, pieces=pieces, pos_of_edge=pos_of_edge, p=p):
                    i = pos_of_edge[first_edge]
                    along = v_from == p.lv[i]
                    seq = pieces if along else list(reversed(pieces))
                    return [pc['edge'].Oriented(TopAbs_FORWARD if (fwd == along) else TopAbs_REVERSED)
                            for pc, fwd in seq]
            reps[key][frozenset(old)] = make
            self.retrim_patches[key].add(p.pid)

    def finalise_edges(self):
        """Measured tolerance of every new edge: the largest distance between its 3D curve and each pcurve image."""
        self.edge_devs = []
        for b in self.borders:
            for pc in b.pieces:
                e = pc['edge']
                dev = SG.measure_edge(e, pc['surfaces'])
                pc['dev'] = dev
                tol = max(SG.MIN_TOL, dev * 1.01)
                SG.B.UpdateEdge(e, tol)
                SG.B.SameParameter(e, True)
                SG.B.SameRange(e, True)
                from OCP.TopExp import TopExp
                for vx in (TopExp.FirstVertex_s(e), TopExp.LastVertex_s(e)):
                    if BRep_Tool.Tolerance_s(vx) < tol:
                        SG.B.UpdateVertex(vx, tol)
                self.edge_devs.append(dev)

    # ------------------------------------------------------------------ apply

    def apply_moves(self):
        """Move the junction vertices, after recording the state of every border-end vertex for a rollback."""
        self.saved = []
        for v in self.junction_pos:
            vx = self.idx.vertex(v)
            old_p = BRep_Tool.Pnt_s(vx)
            self.saved.append((vx.TShape(), gp_Pnt(old_p.X(), old_p.Y(), old_p.Z()), BRep_Tool.Tolerance_s(vx)))
        for v, x in self.moves:
            vx = self.idx.vertex(v)
            old_t = BRep_Tool.Tolerance_s(vx)
            moved = float(np.linalg.norm(x - self.idx.point[v]))
            SG.B.UpdateVertex(vx, gp_Pnt(*map(float, x)), max(old_t, moved * 1.01 + CURVE_TOL))

    def rollback(self):
        for ts, p, t in self.saved:
            ts.Pnt(p)
            ts.Tolerance(t)


def curve_3d(pts):
    """A 3D curve through the points (cubic interpolation, or a line/parabola for 2-3 points), parameter = arc
    length; the two free-form faces on either side both take it as a side."""
    from scipy.interpolate import make_interp_spline
    pts = np.asarray(pts, float)
    t = arc_params(pts)
    k = min(3, len(pts) - 1)
    spl = make_interp_spline(t, pts, k=k)
    c3d = bspline3d(spl.c, spl.t, spl.k)
    return CurveOnSurface(c3d, float(t[0]), float(t[-1]), {}, 0.0)


def _closest_t(curve, q):
    from OCP.GeomAPI import GeomAPI_ProjectPointOnCurve
    pr = GeomAPI_ProjectPointOnCurve(gp_Pnt(*map(float, q)), curve.c3d)
    return pr.LowerDistanceParameter() if pr.NbPoints() else curve.t0


def _worst_crease(g, samples=21, with_lines=False):
    """(angle, along_u, knot): the largest kink (degrees between the normals on either side) across an interior knot
    line of the B-spline surface g where it is only C0 (multiplicity >= degree), sampled from 2 % to 98 % along it.
    Fusion's kernel splits a face along such a line."""
    from OCP.GeomLProp import GeomLProp_SLProps

    def normal(u, v):
        pr = GeomLProp_SLProps(g, u, v, 1, 1e-12)
        if not pr.IsNormalDefined():
            return None
        d = pr.Normal()
        return np.array([d.X(), d.Y(), d.Z()])
    u0, u1, v0, v1 = g.Bounds()
    worst = (0.0, True, None)
    lines = []
    for along_u in (True, False):
        n, deg = (g.NbUKnots(), g.UDegree()) if along_u else (g.NbVKnots(), g.VDegree())
        lo, hi = (v0, v1) if along_u else (u0, u1)
        eps = 1e-7 * ((u1 - u0) if along_u else (v1 - v0))
        for i in range(2, n):
            k, m = (g.UKnot(i), g.UMultiplicity(i)) if along_u else (g.VKnot(i), g.VMultiplicity(i))
            if m < deg:
                continue
            line = 0.0
            for t in lo + (hi - lo) * np.linspace(0.1, 0.9, samples):
                a, b = (normal(k - eps, t), normal(k + eps, t)) if along_u else (normal(t, k - eps), normal(t, k + eps))
                if a is not None and b is not None:
                    ang = float(np.degrees(np.arccos(np.clip(a @ b, -1.0, 1.0))))
                    line = max(line, ang)
                    if ang > worst[0]:
                        worst = (ang, along_u, float(k))
            lines.append((along_u, float(k), line))
    if with_lines:
        return worst, lines
    return worst


def _plane_pcurve(plane, c3d):
    """The pcurve on a plane of a 3D B-spline lying in it: its poles in the plane's own coordinates (an affine map,
    so the image is the curve's projection onto the plane, with the same parameter)."""
    poles, flat, deg = curve_data(c3d)
    pos = plane.Position()
    o = xyz(pos.Location())
    xd, yd = xyz(pos.XDirection()), xyz(pos.YDirection())
    p2 = np.c_[(poles - o) @ xd, (poles - o) @ yd]
    from .curves import bspline2d
    return bspline2d(p2, flat, deg)


def _identity():
    from OCP.TopLoc import TopLoc_Location
    return TopLoc_Location()
