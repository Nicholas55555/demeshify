"""The feature route's blend-zone pass (sharp.zone_reclassify, as bounded.main calls it with zone_rule "corners" and
zone_points) with guards against the ways it added material or split the solid on the phase 0 parts.

zone_reclassify(cells, keep, design, vertices, triangles, first=None, guards=None, records=None, inside=None,
zone_triangles=None) -> (keep, notes) is sharp.zone_reclassify step for step when every guard is off
(guards=NONE). The guards, one switch each (GUARDS: all on):

signs "stl"      a design surface's sign (+1: its natural normal points out of the material) from the first face found
                 on the first-pass solid is corrected where the surface's own STL triangles say otherwise
                 (blend_cells.support_signs, area weighted: the signs the route's corner_feet and sheet_regions already
                 use). Beside a round that solid has faces of cells the votes got wrong (002: the corner squares the
                 R 3 rounds leave two thirds air), facing the other way. S16, S25 and S30 of 002 came out reversed,
                 8 surfaces of 024, and every reading on them with them: 002's concave R 1.5 cavity rounds read as
                 convex rounds, which cut 2 x 98 mm3 out of the walls. A surface with no face on the first-pass solid
                 stays unsigned, as before: giving it a sign opens readings the pass never made (007's dropped engine
                 cylinders, read as blends, would then claim a 299 mm3 cell that is 71% air).
direction        a point's corner-rule verdict (round reader or patch rule) counts where it agrees with the STL, or
                 where it disagrees the way its own reading allows: a convex edge's round only took material away
                 (the design has material the STL lacks), a concave edge's round only added some. Any other
                 disagreement means a wrong pair or convexity: the point takes the STL's verdict. Corners of mixed
                 convexity are not checked. (006/013: a concave corner reading made 1.1 and 3.2 mm3 of air into
                 material, 006's as a separate solid.)
evidence         a cell read point by point flips only when the rule carries the flip: among its points whose rule
                 verdict differs from the STL's, more vote for the new class than against it. Otherwise every vote
                 that counted was the STL's (a rule agreeing with it, or overruled by the direction guard) and the
                 cell is decided as one no rule reads (the re-vote below). (012: cells 1901 and 3030 flipped on the
                 STL's verdicts at 6 overruled points; 3030 left a 0.3 mm step the unguarded pass did not.)
zone_only "direction"  a cell none of whose points a rule could read (none outside the blend reaches either) takes the
                 rule's verdict at its mean point, as unguarded (CornerRule without its reach), where that reading's
                 convexity allows the verdict at every one of the cell's points against the STL (as the direction
                 guard per point; mixed convexity is not checked). No reading, or one that does not fit, keeps the
                 first pass's vote; unguarded, wedge_side decided then (006 and 017: cells 67-100% in the STL cut to
                 air). (024: the floating 0.1 mm3 cell 0.66 mm off the STL. 012: the 2.4 mm3 cell 4195, 60% in the STL,
                 read as material by a mixed corner [4, 60, 61]; the earlier "reach" setting left it air, a 0.36 mm
                 step.) "reach": the rule within its reach only.
reliable "dense" a cell some of whose points lie outside every blend's reach (and some inside) is re-voted on a
                 dense sample of the cell (DENSE_N points, seeded per cell): its points outside the reaches, at least
                 DENSE_LEAST of them, decide by majority (ties as below). Unguarded, the 1 to 12 sample points outside
                 decided, a coin flip on half-material cells: 018's 8 um slivers (a 0.0016 mm3 second solid), twin
                 cells of 012 at the same STL share that went different ways, 027's cells across a slot the design
                 list lacks (+186 mm3). A cell with all its points outside keeps the first pass's vote (that was an
                 STL vote already). "dense-clear": only a clear majority flips (clear_majority: the share off one half
                 by more than two standard errors); too strict, it kept 012's twins 1700 and 2814 (26 of 44 and 21 of
                 32 material) as air, a 0.83 mm step. "partial": the sample points as unguarded, flipping only when
                 at least RELIABLE_LEAST agree unanimously (012: 2814 kept as air at 4 of 6, its twin flipped at 7 of
                 7).
ties "first"     a cell whose points split evenly keeps the first pass's vote; the pass made it material (013's
                 3.2 mm3 cell 2175 at 6 to 6).
detached         the pass may not add a piece of material or a void: flips in or bordering new pieces (by the cells'
                 shared faces) are undone until the counts are the first pass's; failing that, all flips are undone.

V2 is the first full set (zone_only "reach", reliable "partial", no evidence guard), kept for comparison.
branch "dense" (option; V4 = v3 with it and seed "cell"): where the rule reads none of a cell's 12 points, which
                 branch decides it comes from a dense sample (DENSE_N points, seeded by its own geometry), not from
                 whether any or all of the 12 lie outside every blend's reach. All dense points outside: the first
                 pass's vote (as v3 with all 12 outside); over half outside: the STL's majority over the dense points
                 outside (the dense re-vote); half or fewer: a zone-only cell. Where the rule reads any of the 12, it
                 decides point by point, as in v3: "outside the reach" (where the STL can be trusted) is not "out of
                 the rule's reach" (002's R 3 corner squares are 97% outside the deviation reach, yet the round
                 reader reads all 12 of their points; a first form that let the dense share decide before the rule
                 lost them). With "points"
                 (the route's), a thin cell across the edge of a reach went either way by the draw: 012's 2.4 mm3
                 cell 4195 had all 12 points inside the reaches in one draw (zone-only, material) and all 12 outside
                 in another (first pass, air); any change to the cell list moved it (facet_surfaces, design_arc_seen:
                 0.36 mm at x 55.1). With seed "cell" as well, a cell's decision depends on the cell alone.
seed "cell" (option, not in GUARDS; V3_CELL is v3 with it): each cell's 12 points (and its dense re-vote points)
                 come from a seed of its own geometry (volume and centre of mass, as the first pass seeds its votes,
                 salted), not from one stream in cell order. With the stream, a design list that adds cells anywhere
                 moves the samples of every later cell: 012's 2.4 mm3 cell 4195 at x 55.1 read right with v3 and
                 wrong with other samples (0.36 mm): with the stream after facet_surfaces renumbered the cells,
                 and with this seed too. "stream": as the route.
zone_only "votes" (option): the zone-only cell's rule is read at each of its points, not at their mean; a reading
                 counts where its convexity allows it at that point (as `allowed`), and a majority of at least
                 RELIABLE_LEAST such readings decides (a tie keeps the first pass). At the mean of 12 random points
                 the reading was a coin flip itself: 4195's mixed corner [4, 60, 61] read right at one mean and not
                 at others. V3_VOTES, V3_CELL_VOTES: v3 with it (and the cell seed).
                 Neither option settles 4195, though: which branch decides a cell is itself sample-dependent when the
                 cell straddles the edge of a blend's reach. With the stream's points, all 12 of 4195's lay inside
                 the reaches, unread: the zone-only branch, material (and with "votes", 12 of 12 material). With the
                 cell seed, all 12 lay outside: the first pass's air kept. Deciding which branch applies on a dense
                 sample of the cell, as the re-vote now does, would be the general fix; both options stay off.
classifier "mesh" (option, not in V4; V4_MESH is v4 with it): the points of the cell samples (the 12 and the dense
                 ones; with seed "stream" the dense ones only, since the 12 come from one stream in cell order and a
                 changed verdict would change the draws of every later cell) are classified by
                 cell_classifier.CellClassifier: a meshed copy of the cell
                 (winding number) where it is sure, OCC's classifier elsewhere (near the surface, unclear winding
                 numbers, copies that are not closed or miss the cell's volume), asked about the cell's bounding faces
                 (INTERNAL faces left out: with them OCC mistakes points behind such a face for outside). The same
                 candidates in the same order: the points differ from v4's only where OCC was wrong (a cell with
                 INTERNAL faces) or the copy and OCC disagree away from the surface. On 018 the samplers took 394 of
                 the v4 pass's ~600 s. "bounding" (V4_BOUNDING): OCC alone, on the bounding faces (the INTERNAL-face fix
                 without the copy, for comparison). "occ": as before.

The feature route's modules (sharp, frlib, blendfind, geom) come from the caller's import path; this module lives
beside corners.py and rounds.py, which sharp.corners_module() puts on the path.

Wiring (bounded.main, where it calls sharp.zone_reclassify):
    if config.get('zone_guards'):
        sharp.corners_module()
        import zone_fix
        g = config['zone_guards'] if isinstance(config['zone_guards'], dict) else None      # None: all guards
        keep, zone_notes = zone_fix.zone_reclassify(cells, keep, design, vertices, triangles, first, guards=g)
"""
from __future__ import annotations

import importlib
from collections import Counter

import numpy as np
from OCP.BRep import BRep_Builder
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.gp import gp_Pnt
from OCP.TopAbs import TopAbs_FACE, TopAbs_IN, TopAbs_INTERNAL, TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS_Compound
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape, TopTools_IndexedMapOfShape

import corners

GUARDS = {'signs': 'stl', 'direction': True, 'evidence': True, 'zone_only': 'direction', 'reliable': 'dense',
          'ties': 'first', 'detached': True, 'seed': 'stream', 'branch': 'points', 'classifier': 'occ'}
V2 = {'signs': 'stl', 'direction': True, 'evidence': False, 'zone_only': 'reach', 'reliable': 'partial',
      'ties': 'first', 'detached': True, 'seed': 'stream', 'branch': 'points', 'classifier': 'occ'}
NONE = {'signs': 'first', 'direction': False, 'evidence': False, 'zone_only': 'unbounded', 'reliable': 'any',
        'ties': 'material', 'detached': False, 'seed': 'stream', 'branch': 'points', 'classifier': 'occ'}
V3_CELL = dict(GUARDS, seed='cell')     # v3 with each cell's samples seeded by its own geometry
V3_VOTES = dict(GUARDS, zone_only='votes')
V3_CELL_VOTES = dict(GUARDS, seed='cell', zone_only='votes')
V4 = dict(GUARDS, seed='cell', branch='dense')     # v3 with the branch decided on a dense, per-cell sample
V4_MESH = dict(V4, classifier='mesh')               # v4 with the cell samples' points classified by a meshed copy
V4_BOUNDING = dict(V4, classifier='bounding')       # v4 with OCC's classifier on the cells' bounding faces only
V3_MESH = dict(GUARDS, classifier='mesh')           # v3 with it: the dense re-votes' points only (the 12: the stream)
RELIABLE_LEAST = 3          # "partial": points outside every reach that must agree before the re-vote flips a cell
DENSE_N = 64                # "dense": sample points per re-voted cell
DENSE_LEAST = 8             # "dense": points outside every reach needed for a re-vote


def decide(share, first, ties='material'):
    """a cell's class from the share of its points voting material: material from half up (the route's rule), or
    with ties "first" the first pass's class on an even split"""
    if ties == 'first' and abs(float(share) - 0.5) < 1e-12:
        return bool(first)
    return bool(share >= 0.5)


def corrected_signs(first_signs, stl):
    """the first-pass signs with those the STL contradicts replaced; surfaces the first pass has no sign for stay
    unsigned. Returns (signs, {surface: (old, new)})"""
    fixed = {k: s for k, s in stl.items() if k in first_signs and first_signs[k] != s}
    out = dict(first_signs)
    out.update(fixed)
    return out, {k: (first_signs[k], s) for k, s in fixed.items()}


def stl_signs(design, vertices, triangles, owner):
    """({surface: sign}, {surface: share of its triangles' area agreeing}) from the STL triangles each design surface
    owns (owner: per triangle, the surface it lies on, -1 for none); surfaces with no triangles are left out"""
    P = np.asarray(vertices, float)[np.asarray(triangles)]
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    area = 0.5 * np.linalg.norm(n, axis=1)
    owner = np.asarray(owner)
    signs, shares = {}, {}
    for k, d in enumerate(design):
        idx = np.flatnonzero(owner == k)
        if not len(idx):
            continue
        try:
            g = corners.natural_gradient(d['surface'], P[idx].mean(axis=1))
        except Exception:           # noqa: BLE001 - a kind with no natural normal here: the first-pass sign stands
            continue
        dots = np.einsum('ij,ij->i', n[idx], g)
        plus = float(area[idx][dots > 0].sum())
        minus = float(area[idx][dots < 0].sum())
        if plus + minus <= 0:
            continue
        signs[k] = 1 if plus >= minus else -1
        shares[k] = max(plus, minus) / (plus + minus)
    return signs, shares


def direction_of(conv):
    """'convex', 'concave' or 'mixed' for a reading's convexity (a bool for an edge, {(i, j): bool} for a corner)"""
    if isinstance(conv, dict):
        vals = set(bool(v) for v in conv.values())
        return 'convex' if vals == {True} else 'concave' if vals == {False} else 'mixed'
    if conv is None:
        return 'mixed'
    return 'convex' if conv else 'concave'


def allowed(verdict, stl, direction):
    """a corner-rule verdict (True: material) against the STL's at the same point: agreeing, or disagreeing as the
    reading allows (convex: material the STL lacks; concave: air where the STL has material)"""
    if bool(verdict) == bool(stl) or direction == 'mixed':
        return True
    return (direction == 'convex' and bool(verdict)) or (direction == 'concave' and not bool(verdict))


def supported(new, mat, stl, by_rule):
    """whether a flip to class `new` rests on the rule: among the points whose rule verdict (by_rule: the points with
    one) differs from the STL's, more vote `new` than against it. mat: every point's vote; stl: the STL's verdicts"""
    mat, stl, by_rule = (np.asarray(a, bool) for a in (mat, stl, by_rule))
    model = by_rule & (mat != stl)
    toward = int(np.sum(mat[model] == bool(new)))
    return toward > int(model.sum()) - toward


def clear_majority(material, n):
    """whether `material` of n sample points is a clear majority either way: the share differs from one half by
    more than two standard errors of a half-and-half cell (1 / sqrt(n))"""
    return n > 0 and abs(material / n - 0.5) > 1.0 / np.sqrt(n)


def fits(verdict, stl, direction):
    """whether one verdict for a whole cell suits its reading's convexity at every point (stl: the STL's verdicts
    there); mixed convexity is not checked (as `allowed`), an unknown one (None) does not fit"""
    if direction not in ('convex', 'concave', 'mixed'):
        return False
    return all(allowed(verdict, s, direction) for s in np.atleast_1d(np.asarray(stl, bool)))


def cell_key(cell):
    """a cell's signature as the route's first pass forms it (bounded.cell_key): volume and centre of mass, rounded"""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(cell, props)
    g = props.CentreOfMass()
    return '%.7f|%.6f|%.6f|%.6f' % (props.Mass(), g.X(), g.Y(), g.Z())


def cell_seed(key, salt):
    """a stable sampling seed from a cell's signature and a salt (the first pass's seed is the unsalted hash)"""
    import hashlib
    return int(hashlib.sha1((key + '|' + salt).encode()).hexdigest()[:12], 16)


def cell_key_volume(cell):
    """(cell_key(cell), the cell's volume unrounded): one volume integration for both"""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(cell, props)
    g = props.CentreOfMass()
    return '%.7f|%.6f|%.6f|%.6f' % (props.Mass(), g.X(), g.Y(), g.Z()), props.Mass()


def cell_samples(cell, rng, classifier, wanted=12, tries=300):
    """sharp.cell_samples with its candidates put to `classifier` (a cell_classifier.CellClassifier): the centre of
    mass, then up to `tries` candidates in the cell's box, in the same order and with the same values (drawn all at
    once here, not one at a time: the same values from the cell's own rng, seed "cell", which nothing else uses)"""
    import frlib as fl
    import sharp
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(cell, props)
    pts = []
    c = fl.xyz(props.CentreOfMass())
    if classifier.inside_one(c):
        pts.append(c)
    lo, hi = sharp.bbox(cell)
    if len(pts) < wanted:
        pts.extend(classifier.accept(lo + rng.random((tries, 3)) * (hi - lo), wanted - len(pts)))
    return pts


def dense_samples(cell, k, n=DENSE_N, rounds=40, seed=None, classifier=None):
    """up to n points uniformly inside a cell, from its own seed (the cell's index k, or `seed`): the same points
    whatever else the pass sampled. classifier: a cell_classifier.CellClassifier for the candidates (the same
    candidates, round by round; its points are kept, so a second call with the same seed costs nothing), else OCC's"""
    import sharp
    lo, hi = sharp.bbox(cell)
    rng = np.random.default_rng([7, int(k)] if seed is None else seed)
    if classifier is not None:
        memo = ('dense', repr(seed), int(k) if seed is None else None, n, rounds)
        if memo not in classifier.memo:
            pts = []
            for _ in range(rounds):
                pts.extend(classifier.accept(lo + rng.random((n, 3)) * (hi - lo), n - len(pts)))
                if len(pts) >= n:
                    break
            classifier.memo[memo] = np.array(pts, float).reshape(-1, 3)
        return classifier.memo[memo].copy()
    sc = BRepClass3d_SolidClassifier(cell)
    pts = []
    for _ in range(rounds):
        for q in lo + rng.random((n, 3)) * (hi - lo):
            sc.Perform(gp_Pnt(*map(float, q)), 1e-7)
            if sc.State() == TopAbs_IN:
                pts.append(q)
                if len(pts) >= n:
                    return np.array(pts)
    return np.array(pts, float).reshape(-1, 3)


def dense_branch(outside):
    """branch "dense": which branch decides a cell the rule reads at none of its 12 points, from the share of its
    dense sample outside every blend's reach: 'first' (all outside: the first pass's vote stands), 'revote' (over half:
    the STL's majority over the dense points outside), 'zone' (half or fewer: a zone-only cell); None where the cell
    gave too few dense points (the 12 points' any/all rule decides, as in v3)."""
    if outside is None:
        return None
    if outside >= 1.0:
        return 'first'
    if outside > 0.5:
        return 'revote'
    return 'zone'


def cell_graph(cells):
    """(neighbours of each cell by shared faces, per cell whether it has a face of its own that is not INTERNAL,
    i.e. one on the stock's boundary)"""
    comp = TopoDS_Compound()
    bb = BRep_Builder()
    bb.MakeCompound(comp)
    for c in cells:
        bb.Add(comp, c)
    anc = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(comp, TopAbs_FACE, TopAbs_SOLID, anc)
    cmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(comp, TopAbs_SOLID, cmap)
    adj = [set() for _ in cells]
    outer = [False] * len(cells)
    for i in range(1, anc.Extent() + 1):
        face = anc.FindKey(i)
        owners = sorted({cmap.FindIndex(s) - 1 for s in _listed(anc.FindFromIndex(i))})
        owners = [k for k in owners if k >= 0]
        if len(owners) == 2:
            adj[owners[0]].add(owners[1])
            adj[owners[1]].add(owners[0])
        elif len(owners) == 1 and face.Orientation() != TopAbs_INTERNAL:
            outer[owners[0]] = True
    return adj, outer


def _listed(listing):
    n = listing.Size()
    if n == 0:
        return []
    if n == 1:
        return [listing.First()]
    if n == 2:
        return [listing.First(), listing.Last()]
    return list(listing)


def pieces(keep, adj, outer):
    """(material pieces, voids): the connected sets of kept cells, and of air cells that reach no stock face"""
    n = len(keep)
    seen = [False] * n
    mat, voids = [], []
    for s in range(n):
        if seen[s]:
            continue
        side = bool(keep[s])
        stack, comp, reaches = [s], [], False
        seen[s] = True
        while stack:
            u = stack.pop()
            comp.append(u)
            reaches = reaches or outer[u]
            for w in adj[u]:
                if not seen[w] and bool(keep[w]) == side:
                    seen[w] = True
                    stack.append(w)
        if side:
            mat.append(comp)
        elif not reaches:
            voids.append(comp)
    return mat, voids


def guard_detached(keep0, keep1, adj, outer, volumes, notes=None):
    """keep1 with flips undone until it has no more material pieces and voids than keep0: the flips in or bordering
    every piece but the biggest (by volume) and every void that holds or borders a flip, round by round; keep0 if
    that does not get there. Undone cells go to notes['undone'] (notes['undone_all'] when all were)."""
    notes = {} if notes is None else notes
    m0, v0 = pieces(keep0, adj, outer)
    cur = list(keep1)
    for _ in range(4):
        m1, v1 = pieces(cur, adj, outer)
        if len(m1) <= len(m0) and len(v1) <= len(v0):
            return cur
        main = max(m1, key=lambda comp: sum(volumes[k] for k in comp)) if m1 else []
        undo = set()
        for comp in [c for c in m1 if c is not main] + list(v1):
            near = set()
            for k in comp:
                near.add(k)
                near.update(adj[k])
            flips = {j for j in near if bool(cur[j]) != bool(keep0[j])}
            undo.update(flips)
        if not undo:
            break
        for j in undo:
            cur[j] = keep0[j]
        notes.setdefault('undone', []).extend(sorted(undo))
    m1, v1 = pieces(cur, adj, outer)
    if len(m1) <= len(m0) and len(v1) <= len(v0):
        return cur
    notes['undone_all'] = True
    return list(keep0)


ZONE_PARALLEL_MIN = 200     # (performance) cells near a blend: fewer are drawn in the process itself
WORKER_SECONDS = 4 * 3600   # (performance) a sampling worker's time: on 022 under V4_MESH 3 workers need over an hour
ZONE_WORKERS_GB = 4.0       # (performance) memory the sampling workers may hold together (the stage stops at 8 GB)
ZONE_WORKER_GB = (0.15, 0.009)  # (performance) a worker's memory: GB, plus GB per MB of the split it reads whole


class _Drawn:
    """(performance) a worker's account of a cell's CellClassifier, for the notes and records: its INTERNAL faces,
    its calls and copy after the 12 points, and after the dense sample (once that is used: dense_drawn)"""

    def __init__(self, r):
        self.internal = r['internal']
        self._after = (r['state'], r.get('state_dense'))
        self._set(r['state'])

    def _set(self, s):
        import types
        self.calls = dict(s['calls'])
        self.mesh = None if s['mesh'] is None else types.SimpleNamespace(ok=s['mesh'][0], why=s['mesh'][1])

    def dense_drawn(self):
        if self._after[1] is not None:
            self._set(self._after[1])


def _state(clf):
    return {'calls': dict(clf.calls), 'mesh': None if clf.mesh is None else [bool(clf.mesh.ok), clf.mesh.why]}


def sample_worker(cells_from, index_file, n, classifier, dense, out):
    """(performance, seed "cell"; a worker of sampled_in_workers) for each cell whose global index index_file lists
    (the cells as read from `cells_from`, which must hold n), what zone_reclassify draws for it: its box, its
    cell_key, its 12 points (cell_samples with its own seed, through a CellClassifier unless classifier "occ"), the
    classifier's state after them, and with `dense` its dense sample (seed "dense") and the classifier's state after
    that. Written as JSON (floats round-trip exactly)."""
    import json
    import frlib as fl
    import sharp
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape
    shape = TopoDS_Shape()
    if not BRepTools.Read_s(shape, cells_from, BRep_Builder()):
        raise RuntimeError('could not read ' + cells_from)
    every = fl.items(shape, TopAbs_SOLID)
    if len(every) != int(n):
        raise RuntimeError('%s holds %d cells, %d expected' % (cells_from, len(every), int(n)))
    ks = json.load(open(index_file))
    cells = [every[k] for k in ks]
    if classifier != 'occ':
        import cell_classifier
    res = {}
    for k, cell in zip(ks, cells):
        lo, hi = sharp.bbox(cell)
        r = {'box': [[float(x) for x in lo], [float(x) for x in hi]]}
        clf = None
        if classifier != 'occ':
            key, vol = cell_key_volume(cell)
            clf = cell_classifier.CellClassifier(cell, volume=vol, mesh=classifier == 'mesh')
            pts = cell_samples(cell, np.random.default_rng(cell_seed(key, 'zone')), clf)
            r['internal'] = int(clf.internal)
            r['state'] = _state(clf)
        else:
            key = cell_key(cell)
            pts = sharp.cell_samples(cell, np.random.default_rng(cell_seed(key, 'zone')))
        r['key'] = key
        r['pts'] = [[float(x) for x in p] for p in pts]
        if pts and dense:
            if clf is not None:
                d = dense_samples(cell, k, seed=cell_seed(key, 'dense'), classifier=clf)
                r['state_dense'] = _state(clf)
            else:
                d = dense_samples(cell, k, seed=cell_seed(key, 'dense'))
            r['dense'] = [[float(x) for x in p] for p in d]
        res[str(int(k))] = r
    json.dump(res, open(out, 'w'))


def zone_jobs(jobs, cells_from):
    """(performance) sampling workers for a split: each reads the whole .brep, so as many as ZONE_WORKERS_GB holds at
    ZONE_WORKER_GB each (8 workers took about 1 GB each on a 111 MB split), at most `jobs`; 1 (in-process) when the
    file is missing or fewer than two fit"""
    import os
    if jobs <= 1 or not cells_from or not os.path.exists(cells_from):
        return 1
    each = ZONE_WORKER_GB[0] + ZONE_WORKER_GB[1] * os.path.getsize(cells_from) / 1e6
    n = min(int(jobs), int(ZONE_WORKERS_GB // each))
    return n if n >= 2 else 1


def sampled_in_workers(n, todo, g, jobs, workdir, boxes, cells_from):
    """(performance, seed "cell") {cell: {'key', 'pts', 'dense', 'clf'}} for the cells in `todo` (`boxes`: theirs, as
    the caller's sharp.bbox gave them), drawn by `jobs` worker processes, each taking every jobs-th cell of todo from
    its own read of `cells_from` (the caller's n cells were read from it: two reads of one file give the same cells,
    bit for bit). A cell's draws come from its own seeds and its own classifier, so they are those of one process. The
    cells of a worker that stops (memory, time, a refused start) and any cell whose box a worker sees differently (a
    check: it should not happen) are left out, so the caller draws them, as before."""
    import concurrent.futures as cf
    import json
    import os
    import batch
    import frlib as fl
    import sharp
    os.makedirs(workdir, exist_ok=True)
    dense = g['branch'] == 'dense' or g['reliable'] in ('dense', 'dense-clear')
    # a worker imports this module and the route's (frlib, sharp) from where this process has them
    launch = ('import sys; sys.path[:0] = %r; import zone_fix; zone_fix.sample_worker(sys.argv[1], sys.argv[2], '
              'sys.argv[3], sys.argv[4], sys.argv[5] == "1", sys.argv[6])') % (
        [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.abspath(sharp.__file__))],)
    parts = []
    for i in range(jobs):
        parts.append(os.path.join(workdir, 'zone-part%d.json' % i))
        json.dump([int(k) for k in todo[i::jobs]], open(parts[-1], 'w'))

    def run(i):
        out = parts[i] + '.out.json'
        if os.path.exists(out):
            os.remove(out)
        code, _, _ = batch.run([batch.PY, '-I', '-B', '-c', launch, cells_from, parts[i], str(int(n)), g['classifier'],
                                '1' if dense else '0', out], out + '.log', WORKER_SECONDS)
        return i, code, out
    with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
        results = list(ex.map(run, range(jobs)))
    box_of = dict(zip(todo, boxes))
    pre, odd = {}, []
    for i, code, out in results:
        if str(code) != '0' or not os.path.exists(out):
            fl.log('  zone pass: sampling worker %d stopped (%s): its %d cells drawn here' % (
                i, code, len(todo[i::jobs])))
            continue
        for k_, r in json.load(open(out)).items():
            k = int(k_)
            lo, hi = box_of[k]
            if not (np.array_equal(np.asarray(r['box'][0]), lo) and np.array_equal(np.asarray(r['box'][1]), hi)):
                odd.append(k)
                continue
            pre[k] = {'key': r['key'], 'pts': [np.array(p) for p in r['pts']],
                      'dense': np.array(r.get('dense', []), float).reshape(-1, 3),
                      'clf': _Drawn(r) if 'state' in r else None}
    for i in range(jobs):
        for f in (parts[i], parts[i] + '.out.json', parts[i] + '.out.json.log'):
            if os.path.exists(f):
                os.remove(f)
    try:
        os.rmdir(workdir)
    except OSError:
        pass
    if odd:
        fl.log('  zone pass: %d cells seen differently by the workers, drawn here: %s' % (len(odd), odd[:20]))
    return pre


def zone_reclassify(cells, keep, design, vertices, triangles, first=None, guards=None, records=None, inside=None,
                    zone_triangles=None, jobs=1, workdir=None, cells_from=None):
    """sharp.zone_reclassify with the guards (`guards`: {name: setting} over NONE; None: GUARDS, all on). `first`,
    `inside`, `zone_triangles` as there; `records`: a list that receives one record per cell the pass sampled.
    `jobs`, `workdir`, `cells_from` (performance): under seed "cell", with jobs > 1 and at least ZONE_PARALLEL_MIN
    cells near a blend, worker processes draw each such cell's samples from the cells as read from `cells_from` (the
    .brep these cells were read from, in this order: a write and read is not the identity, two reads of one file are);
    the decisions stay here, in cell order, and the result is the same as in one process."""
    import frlib as fl
    import sharp
    g = dict(NONE)
    g.update(GUARDS if guards is None else guards)
    if g['classifier'] not in ('occ', 'mesh', 'bounding'):
        raise ValueError('zone_fix: classifier %r (occ, mesh or bounding)' % (g['classifier'],))
    from blendfind import classify_triangles, lettering_mask
    from scipy.spatial import cKDTree
    full_triangles = triangles
    if zone_triangles is not None:
        triangles = zone_triangles
    owner, on = classify_triangles(vertices, triangles, [d['surface'] for d in design])
    owner_all = owner
    if sharp.SHEET_TRIANGLES and zone_triangles is None:
        owner = owner.copy()
        owner[np.asarray(sorted(sharp.SHEET_TRIANGLES), dtype=int)] = -2     # cut along by a facet sheet: no blend
    blend = np.flatnonzero(owner == -1)
    masked = lettering_mask(len(triangles))
    if masked is not None:
        blend = blend[~masked[blend]]                                       # lettering is not a blend
    if not len(blend):
        return keep, {}
    if first is None:
        first, _ = sharp.boundary_solid_oriented(cells, keep)
    p, t, _ = fl.tessellate(first, 0.001, 0.05)
    bverts = np.unique(triangles[blend].ravel())
    dev, _ = fl.points_to_mesh(vertices[bverts], p, t)
    reach_of_vertex = dict(zip(bverts.tolist(), dev.tolist()))
    reach = np.array([max(reach_of_vertex[v] for v in triangles[k]) for k in blend]) + 0.02
    if sharp.ZONE_REACH == 'patch':
        from blendfind import components
        index_of = {int(k): i for i, k in enumerate(blend)}
        for comp in components(triangles, blend):
            rows_ = [index_of[k] for k in comp]
            reach[rows_] = reach[rows_].max()
    side = None
    if g['zone_only'] not in ('direction', 'votes', 'reach'):
        # (performance) OCC's side of each blend vertex: read only by wedge_side, in the unguarded zone-only branch
        # (zone_only "unbounded"); 200 s on 022 for nothing under v3 and V4
        sc = BRepClass3d_SolidClassifier(first)
        side = []
        for v in bverts:
            sc.Perform(gp_Pnt(*map(float, vertices[v])), 1e-7)
            side.append(sc.State() == TopAbs_IN)
        side = np.array(side)
    vtree = cKDTree(vertices[bverts])
    signs = sharp.surface_signs(first, design)
    notes = {'flipped': [], 'zone_only': 0, 'guards': g, 'overruled_points': 0, 'kept_first': Counter()}
    if g['signs'] == 'stl':
        import blend_cells
        own = blend_cells.support_signs(vertices, triangles, owner_all, [d['surface'] for d in design])
        signs, fixed = corrected_signs(signs, own)
        if fixed:
            _, shares = stl_signs(design, vertices, triangles, owner_all)
            notes['signs_changed'] = {str(k): [a, b, round(shares.get(k, 0.0), 4)] for k, (a, b) in fixed.items()}
    locator = fl.MeshLocator(vertices, triangles[blend])
    rng = np.random.default_rng(7)
    new_keep = list(keep)
    fast_inside = inside if inside is not None else fl.Inside(vertices, full_triangles)
    rule = sharp.CornerRule(vertices, triangles, blend, owner, design, signs, inside=fast_inside) \
        if sharp.ZONE_RULE == 'corners' else None
    rr = None
    all_locator = fl.MeshLocator(vertices, triangles)
    is_blend = np.zeros(len(triangles), bool)
    is_blend[blend] = True              # lettering and facet-sheet triangles are no blend
    if rule is not None:
        notes['corner_rule'] = {'disagree': [], 'by_points': 0}
        if sharp.ZONE_POINTS:
            try:
                rounds_mod = importlib.import_module('rounds')
                rr = rounds_mod.RoundReader(vertices, triangles, owner, [d['surface'] for d in design], signs,
                                            lambda q: all_locator.query(q)[2], blend=blend)
                notes['corner_rule']['rounds'] = len(rr.rounds)
            except Exception as error:      # noqa: BLE001 - no round reader: the patch readings alone
                fl.log('  round reader unavailable: %s' % error)
                rr = None

    def read(q, dq, tq):
        """(verdict or None, direction, source) at point q (dq: its distance to STL triangle tq, its nearest): the
        round reader's where tq is a round's, else the patch rule's where tq is a blend's"""
        if rr is not None and tq in rr.round_of:
            m_ = rr.point(q, tq)
            if m_ is not None:
                _, info = rr.read(q, tq)
                return m_, direction_of(info.get('convex')), 'round %d' % rr.round_of[tq]
        if is_blend[tq]:
            m_ = rule.point(q, dq, tq)
            if m_ is not None:
                prm = rule.params(tq)
                return m_, direction_of(prm[1] if prm else None), 'rule %s' % (prm[0] if prm else None)
        return None, None, None

    def revote(k, cell, pts, reliable, clf=None, key=None):
        """(class, path) of a cell no rule decides, from the STL outside the blend reaches (clf, key: the cell's
        classifier and cell_key under classifier "mesh")"""
        if not reliable.any():
            notes['kept_first']['no points outside the reaches'] += 1
            return bool(keep[k]), 'no points outside the reaches: first pass kept'
        if g['reliable'] in ('partial', 'dense', 'dense-clear') and reliable.all():
            notes['kept_first']['all points outside the reaches'] += 1
            return bool(keep[k]), 'all points outside the reaches: first pass kept'
        if g['reliable'] in ('dense', 'dense-clear') and k in pre:
            q = drawn_dense(k)              # (performance) a worker's: the same points, the same classifier calls
        elif g['reliable'] in ('dense', 'dense-clear') and clf is not None:
            q = dense_samples(cell, k, seed=cell_seed(key if key is not None else cell_key(cell), 'dense')
                              if g['seed'] == 'cell' else None, classifier=clf)
        elif g['reliable'] in ('dense', 'dense-clear'):
            q = dense_samples(cell, k, seed=cell_seed(cell_key(cell), 'dense') if g['seed'] == 'cell' else None)
        if g['reliable'] in ('dense', 'dense-clear'):
            ok = np.zeros(0, bool)
            if len(q):
                dq_, tq_, _ = locator.query(q)
                ok = dq_ > reach[tq_]
            if int(ok.sum()) < DENSE_LEAST:
                notes['kept_first']['re-vote: too few points outside the reaches'] += 1
                return bool(keep[k]), 're-vote (dense): %d of %d points outside the reaches, first pass kept' % (
                    int(ok.sum()), len(q))
            w = fast_inside(q[ok]) > 0.5
            path = 're-vote (dense): %d of %d points outside the reaches material' % (int(w.sum()), len(w))
            if g['reliable'] == 'dense-clear' and not clear_majority(int(w.sum()), len(w)):
                notes['kept_first']['re-vote: no clear majority'] += 1
                return bool(keep[k]), path + ', no clear majority: first pass kept'
            if g['ties'] == 'first' and 2 * int(w.sum()) == len(w):
                notes['kept_first']['even split'] += 1
            return decide(w.mean(), keep[k], g['ties']), path
        w = fast_inside(pts[reliable]) > 0.5
        path = 're-vote: %d of %d points outside the reaches material' % (int(w.sum()), len(w))
        if g['reliable'] == 'partial' and (len(w) < RELIABLE_LEAST or 0 < w.sum() < len(w)):
            notes['kept_first']['re-vote split or too few points'] += 1
            return bool(keep[k]), path
        return decide(w.mean(), keep[k], g['ties']), path

    if g['classifier'] != 'occ':
        import cell_classifier
        notes['classifier'] = {'cells': 0, 'occ calls': 0, 'mesh calls': 0, 'meshed': 0, 'copies not ok': Counter(),
                               'cells with internal faces': 0}

    def tally(clf, rec=None):
        """classifier "mesh": a cell's classifier calls and its copy's state into the notes (and its record)"""
        if clf is None:
            return
        c_ = notes['classifier']
        c_['cells'] += 1
        c_['cells with internal faces'] += int(clf.internal > 0)
        c_['occ calls'] += clf.calls['occ']
        c_['mesh calls'] += clf.calls['mesh']
        if clf.mesh is not None:
            c_['meshed'] += 1
            if not clf.mesh.ok:
                c_['copies not ok'][str(clf.mesh.why).split(' (')[0].split(' ')[0]] += 1
        if rec is not None:
            rec['calls'] = dict(clf.calls)
            if clf.mesh is not None and not clf.mesh.ok:
                rec['copy'] = clf.mesh.why

    sampled = set()
    rmax = float(reach.max())
    if rule is not None:
        rmax = max(rmax, 3.0)             # the corner rule's reach (to the design edge) can exceed the deviation's

    def far_box(cell):
        """(nowhere near a blend, the cell's box)"""
        lo_, hi_ = sharp.bbox(cell)
        centre_ = (lo_ + hi_) / 2
        dc, _, _ = locator.query(centre_[None, :])
        return dc[0] > 0.5 * np.linalg.norm(hi_ - lo_) + rmax, (lo_, hi_)
    pre, far_ = {}, None                  # (performance) seed "cell": the draws of the cells near a blend, by workers
    jobs_ = zone_jobs(jobs, cells_from) if (g['seed'] == 'cell' and workdir and cells_from) else 1
    if jobs_ > 1:
        far_ = [far_box(c) for c in cells]
        near_ = [k for k in range(len(cells)) if not far_[k][0]]
        if len(near_) >= ZONE_PARALLEL_MIN:
            pre = sampled_in_workers(len(cells), near_, g, jobs_, workdir, [far_[k][1] for k in near_], cells_from)

    def drawn_dense(k):
        """(performance) the dense sample a worker drew for cell k (its classifier's calls from now on include it)"""
        if pre[k]['clf'] is not None:
            pre[k]['clf'].dense_drawn()
        return pre[k]['dense'].copy()
    for k, cell in enumerate(cells):
        if far_[k][0] if far_ is not None else far_box(cell)[0]:
            continue                      # nowhere near a blend: the first pass stands
        clf = key_ = None
        if k in pre:                      # (performance) a worker drew this cell's 12 points, as below
            clf, pts = pre[k]['clf'], pre[k]['pts']
            key_ = pre[k]['key'] if clf is not None else None
        elif g['classifier'] != 'occ':    # the cell's points classified on its bounding faces (by its meshed copy
            vol_ = None                                                         # where that is sure, "mesh")
            if g['seed'] == 'cell':
                key_, vol_ = cell_key_volume(cell)
            clf = cell_classifier.CellClassifier(cell, volume=vol_, mesh=g['classifier'] == 'mesh')
        if k in pre:
            pass
        elif clf is not None and g['seed'] == 'cell':
            pts = cell_samples(cell, np.random.default_rng(cell_seed(key_, 'zone')), clf)
        else:                             # the 12 points from the stream stay OCC's: the same draws for later cells
            pts = sharp.cell_samples(cell, rng if g['seed'] != 'cell' else
                                     np.random.default_rng(cell_seed(cell_key(cell), 'zone')))
        if not pts:
            tally(clf)
            continue
        sampled.add(k)
        pts = np.array(pts)
        d, tid, _ = locator.query(pts)
        reliable = d > reach[tid]
        by_corner = None
        rec = {'cell': k, 'n': len(pts), 'reliable': int(reliable.sum())}
        if rule is not None and sharp.ZONE_POINTS:
            da, ta, _ = all_locator.query(pts)
            stl = None
            dec, src = [], []
            for i in range(len(pts)):
                m_, dirn, how = read(pts[i], da[i], int(ta[i]))
                if m_ is not None and g['direction']:
                    if stl is None:
                        stl = fast_inside(pts) > 0.5
                    if not allowed(m_, stl[i], dirn):
                        notes['overruled_points'] += 1
                        how = '%s %s overruled' % (how, dirn)
                        m_ = None
                dec.append(m_)
                src.append(how or 'stl')
            by_corner = np.array([x is not None for x in dec])
        outside = None                    # branch "dense": the share of a dense sample outside every reach,
        if g['branch'] == 'dense' and not (by_corner is not None and by_corner.any()):   # where the rule reads none
            dense_pts = drawn_dense(k) if k in pre else dense_samples(
                cell, k, seed=cell_seed(key_ if clf is not None else cell_key(cell), 'dense'), classifier=clf)
            if len(dense_pts) >= DENSE_LEAST:                                             # here, it moves no other cell
                dd_, dt_, _ = locator.query(dense_pts)
                dense_out = dd_ > reach[dt_]
                outside = float(dense_out.mean())
                rec['outside'] = round(outside, 3)
        branch = dense_branch(outside)
        if by_corner is not None and by_corner.any():
            mat = np.zeros(len(pts), bool)
            mat[by_corner] = [dec[i] for i in np.flatnonzero(by_corner)]
            if (~by_corner).any():
                mat[~by_corner] = fast_inside(pts[~by_corner]) > 0.5
            material = decide(mat.mean(), keep[k], g['ties'])
            if g['ties'] == 'first' and 2 * int(mat.sum()) == len(mat):
                notes['kept_first']['even split'] += 1
            notes['corner_rule']['by_points'] += 1
            rec['path'] = 'points'
            rec['sources'] = dict(Counter(s + (' -> material' if m else ' -> air') for s, m in zip(src, mat)))
            if g['evidence'] and material != bool(keep[k]):
                if stl is None:
                    stl = fast_inside(pts) > 0.5
                if not supported(material, mat, stl, by_corner):
                    notes['kept_first']['flip not carried by the rule'] += 1
                    material, how_ = revote(k, cell, pts, reliable, clf, key_)
                    rec['path'] = 'points, flip not carried by the rule; ' + how_
        elif branch == 'first':
            material = bool(keep[k])          # the whole dense sample outside every reach: the first pass's vote
            notes['kept_first']['all points outside the reaches'] += 1
            rec['path'] = 'all dense points outside the reaches: first pass kept'
        elif branch == 'revote':
            # mostly outside the blend reaches and no reading: the STL's majority over the dense points outside
            w = fast_inside(dense_pts[dense_out]) > 0.5
            if g['ties'] == 'first' and 2 * int(w.sum()) == len(w):
                notes['kept_first']['even split'] += 1
            material = decide(w.mean(), keep[k], g['ties'])
            rec['path'] = 'mostly outside the reaches (%.2f): %d of %d dense points there material' % (
                outside, int(w.sum()), len(w))
        elif branch is None and reliable.any() and not (
                g['reliable'] in ('partial', 'dense', 'dense-clear') and reliable.all()):
            material, rec['path'] = revote(k, cell, pts, reliable, clf, key_)
        elif branch is None and reliable.any():
            material = bool(keep[k])                 # every point outside every reach: the first pass's STL vote
            notes['kept_first']['all points outside the reaches'] += 1
            rec['path'] = 'all points outside the reaches: first pass kept'
        else:
            notes['zone_only'] += 1
            if g['zone_only'] == 'direction':
                material = bool(keep[k])
                how_ = None
                if rule is not None:
                    m2, how2 = rule(pts.mean(axis=0))
                    dirn = direction_of(how2.get('convex')) if (m2 is not None and isinstance(how2, dict)) \
                        else None
                    if m2 is not None:
                        rec['reading'] = [bool(m2), dirn, how2.get('surfaces') if isinstance(how2, dict) else None]
                        if bool(m2) == bool(keep[k]) or fits(m2, fast_inside(pts) > 0.5, dirn):
                            material = bool(m2)
                            how_ = 'corner rule %s (%s)' % (bool(m2), dirn)
                if how_ is None:
                    notes['kept_first']['zone only, no reading that fits'] += 1
                rec['path'] = 'zone only: %s' % (how_ or 'first pass kept')
            elif g['zone_only'] == 'votes':
                material = bool(keep[k])
                how_ = None
                if rule is not None:
                    stl_ = fast_inside(pts) > 0.5
                    votes = []
                    for i in range(len(pts)):
                        m2, how2 = rule(pts[i])
                        dirn = direction_of(how2.get('convex')) if (m2 is not None and isinstance(how2, dict)) \
                            else None
                        if m2 is not None and dirn is not None and allowed(m2, stl_[i], dirn):
                            votes.append(bool(m2))
                    mv = sum(votes)
                    rec['reading'] = [mv, len(votes), len(pts)]
                    if len(votes) >= RELIABLE_LEAST and 2 * mv != len(votes):
                        material = 2 * mv > len(votes)
                        how_ = 'corner rule at its points: %d of %d material' % (mv, len(votes))
                if how_ is None:
                    notes['kept_first']['zone only, no reading that fits'] += 1
                rec['path'] = 'zone only: %s' % (how_ or 'first pass kept')
            elif g['zone_only'] == 'reach':
                c_ = pts.mean(axis=0)
                material = bool(keep[k])
                how_ = None
                if rule is not None:
                    dq, tq, _ = all_locator.query(c_[None, :])
                    m_, dirn, how = read(c_, float(dq[0]), int(tq[0]))
                    if m_ is not None and g['direction'] and not allowed(
                            m_, fast_inside(c_[None, :])[0] > 0.5, dirn):
                        m_ = None
                    if m_ is not None:
                        material = bool(m_)
                        how_ = how
                if how_ is None:
                    notes['kept_first']['zone only, no reading in reach'] += 1
                rec['path'] = 'zone only: %s' % (how_ or 'first pass kept')
            else:
                material = sharp.wedge_side(pts.mean(axis=0), vtree, bverts, vertices, design, signs, side)
                rec['path'] = 'zone only (wedge %s)' % material
                if rule is not None:
                    m2, how = rule(pts.mean(axis=0))
                    if m2 is not None:
                        if m2 != material:
                            notes['corner_rule']['disagree'].append({'cell': k, 'wedge': bool(material),
                                                                     'corners': bool(m2), 'how': how})
                        material = m2
                        rec['path'] += ', corner rule %s' % m2
        rec['old'] = bool(keep[k])
        rec['new'] = material
        if material != bool(keep[k]):
            notes['flipped'].append({'cell': k, 'to': 'material' if material else 'air'})
        new_keep[k] = material
        tally(clf, rec)
        if records is not None:
            records.append(rec)
    tiny = [k for k, c in enumerate(cells) if k not in sampled and fl.volume(c) < sharp.TINY_CELL]
    if tiny:
        comp = TopoDS_Compound()
        bb = BRep_Builder()
        bb.MakeCompound(comp)
        for c in cells:
            bb.Add(comp, c)
        anc = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(comp, TopAbs_FACE, TopAbs_SOLID, anc)
        cmap = fl.mapped(comp, TopAbs_SOLID)
        for k in tiny:
            share = {}
            for f in fl.items(cells[k], TopAbs_FACE):
                a_ = fl.face_area(f)[0]
                for o in fl.list_items(anc.FindFromKey(f)):
                    j = cmap.FindIndex(o) - 1
                    if j != k and j >= 0:
                        share[bool(new_keep[j])] = share.get(bool(new_keep[j]), 0.0) + a_
            if share:
                cls = max(share, key=share.get)
                if cls != bool(new_keep[k]):
                    notes['flipped'].append({'cell': k, 'to': 'material' if cls else 'air', 'tiny': True})
                new_keep[k] = cls
    if g['detached'] and any(bool(a) != bool(b) for a, b in zip(keep, new_keep)):
        adj, outer = cell_graph(cells)
        volumes = [float(fl.volume(c)) for c in cells]
        guarded = guard_detached(keep, new_keep, adj, outer, volumes, notes)
        undone = {k for k in range(len(cells)) if bool(guarded[k]) != bool(new_keep[k])}
        if undone:
            notes['flipped'] = [f for f in notes['flipped'] if f['cell'] not in undone]
            new_keep = guarded
    if rule is not None:
        notes['corner_rule']['counts'] = dict(rule.counts)
    notes['kept_first'] = dict(notes['kept_first'])
    if 'classifier' in notes:
        notes['classifier']['copies not ok'] = dict(notes['classifier']['copies not ok'])
    return new_keep, notes
