"""The sharp base solid of a part: its design surfaces (no blends), extended through a padded box, cut into cells,
cells kept where the STL's winding number says material, cells' outer faces made into one solid.

usage: python -I sharp.py <v0.5.16 step> <stl> <out prefix> [config.json]

config: {"design": [face ids forced to design], "blend": [face ids forced to blend], "drop": [design face ids to
ignore], "min_design_radius": 3.5, "surfaces": [extra surface dicts]}
Writes <prefix>-surfaces.json (design surfaces, fit before/after snapping), <prefix>-sharp.step, <prefix>-sharp.json.
"""
from __future__ import annotations

import json
import os
import math
import sys
import time
from collections import Counter

import numpy as np
from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
from OCP.BRepBndLib import BRepBndLib
from OCP.Bnd import Bnd_Box
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepLib import BRepLib
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Pnt
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopAbs import TopAbs_FACE, TopAbs_IN, TopAbs_SOLID
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Shell, TopoDS_Solid
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.TopExp import TopExp

HERE = __file__.replace('\\', '/').rsplit('/', 1)[0]
sys.path.insert(0, HERE)
import frlib as fl  # noqa: E402
import geom  # noqa: E402
import surfaces as sf  # noqa: E402

FIT_TOL = 0.006
TINY_CELL = 2e-3             # mm3: cells this small take their neighbours' class
HOLE_NEAR = 1.5            # a hole's STL vertices this close to a cell mean the cut reaches it
ZONE_REACH = 'triangle'      # 'triangle' or 'patch' (config zone_reach)
ZONE_RULE = 'wedge'          # 'wedge' or 'corners' (config zone_rule): how a cell no sample can decide is decided
SHEET_TRIANGLES = None       # (bounded.py, config "sheets") STL triangles a facet-sheet tool cuts along: not blends
ZONE_POINTS = False          # (config "zone_points", with zone_rule "corners") points under a blend: the corner rule


def corners_module():
    """release/carve-corners/corners.py (the corner-solver's edge and corner rules), or the folder FEATURE_CORNERS
    names"""
    import importlib
    d = os.environ.get('FEATURE_CORNERS') or os.path.normpath(os.path.join(HERE, '..', '..', '..', 'carve-corners'))
    if not os.path.exists(os.path.join(d, 'corners.py')):
        raise RuntimeError('zone_rule "corners" needs corners.py in %s (or FEATURE_CORNERS)' % d)
    if d not in sys.path:
        sys.path.append(d)
    return importlib.import_module('corners')


def blend_cells_pass(cells, keep, design, vertices, triangles, notes, rounds=None):
    """(opt-in: config "blend_cells") after the zone pass, the corner-solver's decide_blend_cells
    (release/carve-corners/blend_cells.py): each sample point of a cell near a blend takes the corner rule of the
    patch whose triangle is nearest it when it lies within the patch's reach of its sharp edge, the STL otherwise.
    Its report goes under notes['blend_cells']: patches (surfaces, convexity, reach, or why undecided), flipped cells,
    mixed cells with the surfaces to extend across them."""
    import importlib
    corners_module()                    # its folder on sys.path
    bc = importlib.import_module('blend_cells')
    t0 = time.perf_counter()
    if rounds:
        # the round reader (release/carve-corners/rounds.py): points nearest a round take its pair read there
        keep, rep = bc.decide_blend_cells(cells, keep, design, vertices, triangles, notes=notes, rounds=rounds)
    else:
        keep, rep = bc.decide_blend_cells(cells, keep, design, vertices, triangles, notes=notes)
    for q in rep['patches']:                # a corner's convexities are keyed by (i, j): JSON wants strings
        if isinstance(q.get('convex'), dict):
            q['convex'] = {('%d-%d' % k if isinstance(k, tuple) else str(k)): v for k, v in q['convex'].items()}
    undecided = [q for q in rep['patches'] if 'undecided' in q]
    fl.log('blend cells (carve-corners): %d cells near blends, %d flipped, %d mixed; %d of %d patches undecided '
           '(%d of them single triangles) (%.1f s)' % (
               rep['cells_near_blends'], len(rep['flipped']), len(rep['mixed']), len(undecided), len(rep['patches']),
               sum(1 for q in undecided if q['triangles'] == 1), time.perf_counter() - t0))
    for f in rep['flipped'][:20]:
        fl.log('   cell %d -> %s (share %.2f, %d points by the corner rule, %.4f mm3)' % (
            f['cell'], f['to'], f['material_share'], f['by_corner'], f['volume']))
    return keep


class CornerRule:
    """zone_rule "corners": a cell within a blend's reach everywhere is decided at the design edge or corner the blend
    replaced, by corners.py:
    - the blend patch nearest the cell, cut down to its triangles within 3 mm (then 6, 12, all), names the design
      surfaces it borders, longest shared edge first (corners.blend_neighbours; wedge_side took the two surfaces
      nearest to the blend vertices);
    - the edge's convexity from the patch's own vertices (corners.edge_convexity): a convex edge keeps points on the
      material side of both surfaces, a concave one on either (wedge_side kept both always, so a cell in the wall above
      a floor fillet went to air);
    - a patch bordering a third surface about as much (>= 1/4 of the second's shared length), with all three edges'
      convexities read, is a corner (corners.corner_side with three surfaces);
    - an edge with no blend along it (a mitre corner's wall-wall edge) has no blend vertices to read: its convexity is
      read off the STL instead (corners.sharp_edge_convexity: the inside test in the four sectors at the edge), and so
      is a two-surface edge whose blend vertices do not tell.
    Anything it cannot read (fewer than two surfaces with signs, no convexity) returns None: wedge_side decides."""

    def __init__(self, vertices, triangles, blend, owner, design, signs, inside=None):
        from blendfind import components
        from collections import defaultdict
        from scipy.spatial import cKDTree
        self.c = corners_module()
        self.vertices, self.triangles, self.owner = vertices, triangles, owner
        self.blend = np.asarray(blend)
        self.surfs = [d['surface'] for d in design]
        self.signs = signs
        self.comp_of = {}
        self.members = []
        for i, comp in enumerate(components(triangles, self.blend)):
            for t in comp:
                self.comp_of[int(t)] = i
            self.members.append(sorted(int(t) for t in comp))
        self.v2t = defaultdict(list)
        for t in range(len(triangles)):
            for v in triangles[t]:
                self.v2t[int(v)].append(t)
        self.tree = cKDTree(vertices[triangles[self.blend]].mean(axis=1))
        self.inside = inside
        self.counts = Counter()
        self.cache = {}

    def params(self, t):
        """(surfaces, convexity, reach) of the corner rule at blend triangle t: the patch read around t's centre as
        __call__ reads it, and how far its vertices lie from the design edge (or corner) they replaced; None when it
        cannot be read. Cached per triangle."""
        t = int(t)
        if t in self.cache:
            return self.cache[t]
        c = self.vertices[self.triangles[t]].mean(axis=0)
        m, how = self(c)
        res = None
        if m is not None and how is not None:
            import importlib
            bc = importlib.import_module('blend_cells')
            comp = self.comp_of.get(t)
            idx = [i for i in self.tree.query_ball_point(c, 3.0) if self.comp_of.get(int(self.blend[i])) == comp]
            pts = self.vertices[np.unique(self.triangles[self.blend[idx]].ravel())] if idx else \
                self.vertices[self.triangles[t]]
            surfs = [self.surfs[i] for i in how['surfaces']]
            reach = 0.0
            for p in pts[::max(1, len(pts) // 200)]:
                foot = bc.edge_foot(surfs, p) if len(surfs) == 2 else self.c.corner_point(surfs, p)
                if foot is not None:
                    reach = max(reach, float(np.linalg.norm(foot - p)))
            # a round's design edge lies within a few mm of it (an r 1 round in Hebelhalter's 148 degree corner: 4 mm,
            # an r 2 round at 140 degrees would be 5.5); a reading whose edge lies farther picked the wrong pair
            # (Hebelhalter's bottom round read as S7 with the y = -7.7 side face: 15 mm)
            if reach > 6.0:
                reach = 0.0
            if reach > 0:
                conv = how['convex']
                if isinstance(conv, dict):          # back to the index pairs corner_side takes
                    pos = {s: i for i, s in enumerate(how['surfaces'])}
                    conv = {tuple(sorted((pos[int(a)], pos[int(b)]))): v
                            for key, v in conv.items() for a, b in [key.split('-')]}
                res = (list(how['surfaces']), conv, reach + 0.02)
        self.cache[t] = res
        return res

    def point(self, p, d_blend, t=None):
        """material or air by the local corner rule for a point `d_blend` mm from its nearest blend triangle `t`, when
        it lies within that patch's reach of the design edge (between the round and the edge it replaced); else None"""
        if t is None:
            _, i0 = self.tree.query(p)
            t = int(self.blend[i0])
        prm = self.params(t)
        if prm is None or d_blend > prm[2]:
            return None
        surfs, conv, reach = prm
        # the point must lie within the reach of that edge (or corner) itself, not only of the round
        s_ = [self.surfs[i] for i in surfs]
        if len(s_) == 2:
            import importlib
            foot = importlib.import_module('blend_cells').edge_foot(s_, np.asarray(p, float))
        else:
            foot = self.c.corner_point(s_, np.asarray(p, float))
        if foot is None or float(np.linalg.norm(foot - np.asarray(p, float))) > reach:
            return None
        return bool(self.c.corner_side(np.atleast_2d(p), [self.surfs[i] for i in surfs],
                                       [self.signs[i] for i in surfs], conv)[0])

    def convexity(self, pts, pair, point):
        """an edge's convexity from the blend's vertices, else from the STL at the sharp edge"""
        sa = [self.surfs[i] for i in pair]
        sg = [self.signs[i] for i in pair]
        cv = self.c.edge_convexity(pts, sa, sg)
        if cv is None and self.inside is not None and hasattr(self.c, 'sharp_edge_convexity'):
            cv = self.c.sharp_edge_convexity(sa, sg, point, self.inside)
            if cv is not None:
                self.counts['edge read off the STL'] += 1
        return cv

    def neighbours(self, sub):
        """corners.blend_neighbours on the patch's triangles and those around them (the same answer as on the whole
        mesh, which it would scan for every call)"""
        sub = sorted(set(sub))
        near = set(sub)
        for t in sub:
            for v in self.triangles[t]:
                near.update(self.v2t[int(v)])
        local = sorted(near)
        index = {t: i for i, t in enumerate(local)}
        return self.c.blend_neighbours([index[t] for t in sub], self.triangles[local], self.owner[local],
                                       self.vertices)

    def __call__(self, point):
        _, i0 = self.tree.query(point)
        comp = self.comp_of[int(self.blend[i0])]
        nb = []
        for radius in (3.0, 6.0, 12.0, None):
            if radius is None:
                sub = self.members[comp]
            else:
                sub = [int(self.blend[i]) for i in self.tree.query_ball_point(point, radius)
                       if self.comp_of[int(self.blend[i])] == comp]
            if not sub:
                continue
            nb = [(s, length) for s, length in self.neighbours(sub) if s in self.signs]
            if len(nb) >= 2:
                break
        if len(nb) < 2:
            self.counts['no two surfaces'] += 1
            return None, None
        pts = self.vertices[np.unique(self.triangles[sub].ravel())]
        p = np.atleast_2d(point)
        if len(nb) >= 3 and nb[2][1] >= 0.25 * nb[1][1]:
            trio = [nb[0][0], nb[1][0], nb[2][0]]
            conv = {}
            for a, b in ((0, 1), (0, 2), (1, 2)):
                cv = self.convexity(pts, [trio[a], trio[b]], p[0])
                if cv is None:
                    break
                conv[(a, b)] = bool(cv)
            if len(conv) == 3:
                m = self.c.corner_side(p, [self.surfs[i] for i in trio], [self.signs[i] for i in trio], conv)[0]
                self.counts['corner'] += 1
                return bool(m), {'rule': 'corner', 'surfaces': trio,
                                 'convex': {'%d-%d' % (trio[a], trio[b]): v for (a, b), v in conv.items()}}
        pair = [nb[0][0], nb[1][0]]
        cv = self.convexity(pts, pair, p[0])
        if cv is None:
            self.counts['no convexity'] += 1
            return None, {'rule': 'no convexity', 'surfaces': pair}
        m = self.c.corner_side(p, [self.surfs[i] for i in pair], [self.signs[i] for i in pair], bool(cv))[0]
        self.counts['convex edge' if cv else 'concave edge'] += 1
        return bool(m), {'rule': 'edge', 'surfaces': pair, 'convex': bool(cv)}


def bbox(shape):
    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b)
    x0, y0, z0, x1, y1, z1 = b.Get()
    return np.array([x0, y0, z0]), np.array([x1, y1, z1])


def surface_of(info):
    k = info['kind']
    if k == 'plane':
        return {'kind': 'plane', 'normal': geom.unit(info['normal']), 'offset': float(info['offset'])}
    if k == 'cylinder':
        a = geom.canonical_axis(info['axis'])
        return {'kind': 'cylinder', 'axis': a, 'point': geom.foot(info['point'], a), 'radius': float(info['radius'])}
    if k == 'cone':
        return {'kind': 'cone', 'axis': geom.unit(info['axis']), 'apex': np.asarray(info['apex']),
                'half_angle': float(info['half_angle'])}
    if k == 'sphere':
        return {'kind': 'sphere', 'centre': np.asarray(info['centre']), 'radius': float(info['radius'])}
    if k == 'torus':
        return {'kind': 'torus', 'axis': geom.unit(info['axis']), 'point': np.asarray(info['point']),
                'major': float(info['major']), 'minor': float(info['minor'])}
    return None


def same_surface(a, b, pa, pb, tol=0.004):
    if a['kind'] != b['kind']:
        return False
    if a['kind'] == 'plane' and abs(a['normal'] @ b['normal']) < 1 - 1e-6:
        return False
    if a['kind'] == 'plane' and a['normal'] @ b['normal'] < 0:
        return False        # opposite sides: a slab, two surfaces
    if a['kind'] in ('cylinder', 'cone', 'torus') and abs(a['axis'] @ b['axis']) < 1 - 1e-6:
        return False
    if a['kind'] == 'cylinder' and abs(a['radius'] - b['radius']) > tol:
        return False
    # each surface's points lie on the other
    if len(pb) and geom.distance(a, pb).max() > tol:
        return False
    if len(pa) and geom.distance(b, pa).max() > tol:
        return False
    return True


def supporting_points(vertices, face, s, pad=0.3):
    lo, hi = bbox(face)
    inside = np.all((vertices >= lo - pad) & (vertices <= hi + pad), axis=1)
    cand = vertices[inside]
    return cand[geom.distance(s, cand) <= FIT_TOL]


def refit(s, points):
    if len(points) < 4:
        return s
    if s['kind'] == 'plane':
        n0 = s['normal']
        t = geom.fit_plane(points, n0)
        return t
    if s['kind'] == 'cylinder':
        a, snapped = geom.snap_direction(s['axis'])
        return geom.fit_cylinder_fixed_axis(points, a if snapped else s['axis'])
    return s


def seam_direction(s, points):
    """a direction square to the axis that points where the surface has no STL vertices."""
    u, v = geom.frame(s['axis'])
    if len(points) < 3:
        return u
    q = points - s['point'] if 'point' in s else points - s['apex']
    ang = np.sort(np.arctan2(q @ v, q @ u))
    gaps = np.diff(np.concatenate([ang, [ang[0] + 2 * math.pi]]))
    k = int(np.argmax(gaps))
    mid = ang[k] + gaps[k] / 2
    return math.cos(mid) * u + math.sin(mid) * v


def design_surfaces(shape, vertices, triangles, config):
    faces, infos, angles = sf.classify(shape)
    geom.SNAP_AXES = list(config.get('snap_axes', [True, True, True]))
    forced_design = set(config.get('design', []))
    forced_blend = set(config.get('blend', []))
    drop = set(config.get('drop', []))
    if config.get('lettering'):
        # the lettering's v0.5.16 faces (design-snap worker's mask): no design surfaces from them; the splice puts
        # the lettering back from v0.5.16 in the mask's boxes
        drop |= set(int(f) for f in json.load(open(config['lettering']))['drop_faces'])
    min_r = config.get('min_design_radius', 3.5)
    owner, odist = fl.assign_triangles(shape, vertices, triangles)
    support = {}
    for tri, f in enumerate(owner):
        if f >= 0:
            support.setdefault(int(f), []).append(tri)
    groups = []                     # [surface, points, face ids]
    for i, (f, info) in enumerate(zip(faces, infos)):
        role = info['role']
        if info['kind'] == 'cylinder' and role == 'blend' and info['radius'] >= min_r:
            role = 'design'
        if i in forced_design:
            role = 'design'
        if i in forced_blend:
            role = 'blend'
        if config.get('chamfer45_blend') and role == 'design' and (
                (info['kind'] == 'cone' and abs(math.degrees(info['half_angle']) - 45.0) < 0.2) or
                (info['kind'] == 'plane' and abs(abs(info['normal'][2]) - math.sqrt(0.5)) < 2e-3)):
            role = 'blend'
        if config.get('extruded_along') is not None and role == 'design':
            ax = np.asarray(config['extruded_along'], float)
            if info['kind'] == 'plane' and 1e-3 < abs(info['normal'] @ ax) < 1 - 1e-3:
                role = 'blend'          # tilted planes on an extruded part: chamfers or facet rows of a round
            if info['kind'] in ('cylinder', 'cone') and abs(abs(info['axis'] @ ax) - 1) > 1e-3:
                role = 'blend'          # curved surfaces whose axis is not the extrusion's
        if i in drop:
            role = 'dropped'
        info['role'] = role
        if role != 'design':
            continue
        s = surface_of(info)
        if s is None:
            continue
        tris = support.get(i, [])
        pts = vertices[np.unique(triangles[tris].ravel())] if tris else np.zeros((0, 3))
        # keep the vertices that lie on the face's surface (a triangle's corner may sit on a neighbour's edge)
        if len(pts):
            pts = pts[geom.distance(s, pts) <= FIT_TOL]
        snapped, notes, before, after = geom.snap_surface(s, pts)
        for g in groups:
            if same_surface(g[0], snapped, g[1], pts):
                g[1] = np.vstack([g[1], pts])
                g[2].append(i)
                break
        else:
            groups.append([snapped, pts, [i], s, notes, before, info.get('hole')])
    out = []
    for snapped, pts, ids, original, notes, before, hole in groups:
        pts = np.unique(pts, axis=0) if len(pts) else pts
        if len(ids) > 1:            # snap again with every face's points
            snapped2, notes2, before2, after2 = geom.snap_surface(original, pts)
            snapped, notes = snapped2, notes2
        after = float(geom.distance(snapped, pts).max()) if len(pts) else 0.0
        fit = float(geom.distance(original, pts).max()) if len(pts) else 0.0
        seam = seam_direction(snapped, pts) if snapped['kind'] in ('cylinder', 'cone') else None
        out.append({'surface': snapped, 'fitted': original, 'faces': ids, 'points': len(pts),
                    'fit_max': fit, 'snapped_max': after, 'snaps': notes, 'seam': seam,
                    'described': geom.describe(snapped), '_hole': hole, '_support': pts})
    if config.get('merge_plane_slivers', True):
        merge_plane_slivers(out)
    if config.get('facet_planes', True):
        out += facet_planes(vertices, triangles, [d['surface'] for d in out], config)
    for s in config.get('surfaces', []):
        s = {k: (np.asarray(v, float) if isinstance(v, list) and k != 'from_faces' else v) for k, v in s.items()}
        pts = np.zeros((0, 3))
        if s.get('support_box') is not None:
            # exactly as given, its support the STL vertices on it inside the box (slide block's mirrored side wall)
            box = np.asarray(s['support_box'], float)
            s = {k: v for k, v in s.items() if k != 'support_box'}
            inb = np.flatnonzero(((vertices >= box[0::2]) & (vertices <= box[1::2])).all(axis=1))
            pts = vertices[inb[geom.distance(s, vertices[inb]) <= 0.005]]
            dev = float(geom.distance(s, pts).max()) if len(pts) else 0.0
            out.append({'surface': s, 'fitted': s, 'faces': [], 'points': len(pts), 'fit_max': dev, 'snapped_max': dev,
                        'snaps': ['given, support in a box'], 'seam': seam_direction(s, pts) if len(pts) else None,
                        'described': geom.describe(s), '_pts': pts, '_support': pts})
            fl.log('  given %s: %d STL vertices on it in its box' % (geom.describe(s), len(pts)))
            continue
        if s.get('from_faces'):
            tris = [k for f_ in s['from_faces'] for k in support.get(int(f_), [])]
            pts = vertices[np.unique(triangles[tris].ravel())] if tris else pts
            if s['kind'] == 'cylinder' and len(pts) >= 4:
                s = geom.fit_cylinder_fixed_axis(pts, np.asarray(s['axis'], float))
        s = {k: v for k, v in s.items() if k != 'from_faces'}
        snapped, notes, before, after = geom.snap_surface(s, pts) if len(pts) else (s, ['given'], 0.0, 0.0)
        out.append({'surface': snapped, 'fitted': s, 'faces': [], 'points': len(pts), 'fit_max': before,
                    'snapped_max': after, 'snaps': notes + ['given'], 'seam': seam_direction(snapped, pts) if len(pts) else None,
                    'described': geom.describe(snapped), '_pts': pts})
    if config.get('carved_blends'):
        out += carved_blend_surfaces(config['carved_blends'])
    for d in out:
        if '_pts' not in d:
            d['_pts'] = None
    if config.get('strips', True):
        merge_strips(out, faces, infos, angles, vertices, triangles, support)
    if config.get('facet_cylinders', True):
        facet_cylinders(out, infos, angles, vertices, triangles, support, min_r=min_r,
                        min_span=float(config.get('facet_cylinder_min_span', 150.0)))
    if config.get('design_file'):
        from_design_file(config['design_file'], out, vertices, config.get('design_min_plane_area', 5.0),
                         curved=bool(config.get('design_curved', False)))
    if config.get('design_lite'):
        from_lite(config['design_lite'], out, vertices, curved=bool(config.get('lite_curved', False)))
    if config.get('coaxial', True):
        coaxial_merge(out, vertices, triangles, support)
    if config.get('tangency', True):
        tangency_snap(out, vertices, triangles, support)
    if config.get('join_facets'):
        join_curved_facets(out, float(config.get('join_facets_tol', 0.005)))
    if config.get('drop_facet_fans'):
        drop_facet_fans(out, infos, angles, keep_unjoined=not config.get('sheets'))
    for d in out:
        d.pop('_pts', None)
    return out, faces, infos, owner


def _support_width(d):
    """the smallest extent of a plane's STL support within the plane (mm)"""
    sup = np.asarray(d['_support'], float)
    u, v = geom.frame(geom.unit(np.asarray(d['surface']['normal'], float)))
    xy = np.column_stack([sup @ u, sup @ v])
    a = np.linspace(0, math.pi, 90, endpoint=False)
    pr = xy @ np.vstack([np.cos(a), np.sin(a)])
    return float((pr.max(axis=0) - pr.min(axis=0)).min())


def drop_facet_fans(design, infos, angles, small=6, smooth=30.0, narrow=1.0, fan_tol=0.15, keep_unjoined=True):
    """(opt-in: config "drop_facet_fans") small planes that are single facets of a free-form patch, not design faces,
    leave the design list; their triangles become part of the blend patch around them.
    - A facet: a plane with `small` STL vertices or fewer, less than `narrow` mm wide, whose normal did not snap to a
      nice direction (left magazine's 4-vertex corner faces with normals (1, 2, -1)/sqrt 6 and the like are design).
    - A fan: facets whose v0.5.16 faces meet each other smoothly (normals 0.5-`smooth` degrees apart), or one facet
      meeting two or more faces that are not design faces (facet rows of a round) smoothly.
    Hebelhalter: 25 of its 53 design surfaces were 4-vertex facets of the free-form round at x -101..-97, z 22..32
    (0.36-0.47 mm wide, normals tilted every way). Each was a tool (11,065 cells in the full-extent carve), and every
    single blend triangle between two of them was a "blend" bordered by two of them, whose convexity no rule can read.
    Its 4-vertex sloped top (8 mm wide) and the z = 35 sliver (snapped) stay."""
    from collections import defaultdict
    plane_of_face = {}
    for k, d in enumerate(design):
        sup = d.get('_support')
        if d['surface']['kind'] != 'plane' or sup is None or not (0 < len(sup) <= small) or not d['faces']:
            continue
        if any(str(s).startswith('normal') for s in d.get('snaps', [])) or _support_width(d) >= narrow:
            continue
        for f in d['faces']:
            plane_of_face[int(f)] = k
    links, blendish = defaultdict(set), defaultdict(int)
    for ia, ib, ang in angles.values():
        if not (0.5 < ang < smooth):
            continue
        for a, b in ((int(ia), int(ib)), (int(ib), int(ia))):
            if a not in plane_of_face:
                continue
            if b in plane_of_face:
                if plane_of_face[b] != plane_of_face[a]:
                    links[plane_of_face[a]].add(plane_of_face[b])
            elif infos[b].get('role') != 'design':
                blendish[plane_of_face[a]] += 1
    drop, seen = set(), set()
    for k in sorted(set(plane_of_face.values())):
        if k in seen:
            continue
        comp, stack = set(), [k]
        while stack:
            x = stack.pop()
            if x in comp:
                continue
            comp.add(x)
            stack.extend(links[x] - comp)
        seen |= comp
        if len(comp) >= 2 or blendish[k] >= 2:
            drop |= comp
    # a fan that facets a curved design surface joins it; one that facets nothing (a free-form round) stays: its
    # planes are the only cuts there until the round is recognised (Hebelhalter: with its fan left out, the bounded
    # carve made 106 cells and a sharp solid 276 mm3 over the STL)
    from blendfind import surface_normal
    curved = [j for j, d in enumerate(design) if d['surface']['kind'] in ('cylinder', 'cone', 'torus', 'sphere')]
    cosmin = math.cos(math.radians(10.0))
    joined = {}
    for k in sorted(drop):
        sup = np.asarray(design[k]['_support'], float)
        n = geom.unit(np.asarray(design[k]['surface']['normal'], float))
        best = None
        for j in curved:
            dist = geom.distance(design[j]['surface'], sup)
            if dist.max() > fan_tol:
                continue
            if (np.abs(surface_normal(design[j]['surface'], sup) @ n) < cosmin).any():
                continue
            if best is None or dist.max() < best[1]:
                best = (j, float(dist.max()))
        if best is not None:
            joined[k] = best
    for k in sorted(drop):
        d = design[k]
        if k not in joined:
            fl.log('  facet fan: %s (%d vertices, faces %s) %s: no curved design surface under it' % (
                d['described'], len(d['_support']), d['faces'][:4],
                'kept' if keep_unjoined else 'left out (a facet sheet cuts there)'))
            continue
        j, dev = joined[k]
        C = design[j]
        fl.log('  facet fan: %s (%d vertices, faces %s) joins %s (%.4f mm off it)' % (
            d['described'], len(d['_support']), d['faces'][:4], C['described'], dev))
        C['faces'] = sorted(set(C['faces']) | set(d['faces']))
        C['_support'] = np.unique(np.vstack([C['_support'], d['_support']]), axis=0) \
            if C.get('_support') is not None and len(C['_support']) else np.asarray(d['_support'], float)
        C['snaps'] = list(C['snaps']) + ['joined facet %s' % d['described']]
    gone = set(joined) if keep_unjoined else set(drop)
    if gone:
        design[:] = [d for k, d in enumerate(design) if k not in gone]
    return len(gone)


def join_curved_facets(design, tol=0.005, angle=10.0):
    """(opt-in: config "join_facets") a plane whose STL vertices all lie on a curved design surface (within `tol`),
    the plane facing along that surface's normal at each of them, is a chord facet of the curved wall, not a design
    face: it joins the curved surface (its vertices join the surface's support, its v0.5.16 faces the surface's faces).
    As its own tool it nearly touches the curved one along its length (sliver cells).
    - The vertices must lie ON the surface: a narrow design flat tangent to a cylinder has its vertices off it by
      (w/2)^2 / 2R. 0.15 mm took slide block's tab top and bottom (z = 6 and 18, 1.3 mm wide between their R 1.25
      rounds, tangent to the R 6 rod, 35 um off it) for facets.
    - An end cap whose rim lies on the cylinder faces along the axis and stays.
    At 5 um: slide block's facets of its R 6.13, R 1 and R 54.7 walls (6 of them); Hebelhalter's one facet of an R 2
    round; nothing on pikatinirail, pikatinirail_lang or washer."""
    from blendfind import surface_normal
    cosmin = math.cos(math.radians(angle))
    curved = [k for k, d in enumerate(design) if d['surface']['kind'] in ('cylinder', 'cone', 'torus', 'sphere')]
    gone = set()
    for k, d in enumerate(design):
        sup = d.get('_support')
        if d['surface']['kind'] != 'plane' or sup is None or not len(sup):
            continue
        n = geom.unit(np.asarray(d['surface']['normal'], float))
        best = None
        for j in curved:
            if j in gone:
                continue
            dist = geom.distance(design[j]['surface'], sup)
            if dist.max() > tol:
                continue
            cn = surface_normal(design[j]['surface'], sup)
            if (np.abs(cn @ n) < cosmin).any():
                continue
            if best is None or dist.max() < best[1]:
                best = (j, float(dist.max()))
        if best is None:
            continue
        j = best[0]
        C = design[j]
        fl.log('  facet %s (%d vertices, faces %s) joins %s (%.4f mm off it)' % (
            d['described'], len(sup), d['faces'][:4], C['described'], best[1]))
        C['faces'] = sorted(set(C['faces']) | set(d['faces']))
        if C.get('_support') is not None and len(C['_support']):
            C['_support'] = np.unique(np.vstack([C['_support'], sup]), axis=0)
        else:
            C['_support'] = np.asarray(sup, float)
        C['snaps'] = list(C['snaps']) + ['joined facet %s' % d['described']]
        gone.add(k)
    if gone:
        design[:] = [d for k, d in enumerate(design) if k not in gone]
    return len(gone)



def _points_of(d, vertices, triangles, support):
    if d.get('_pts') is not None and len(d['_pts']):
        return d['_pts']
    tris = [x for f_ in d['faces'] for x in support.get(f_, [])]
    p = vertices[np.unique(triangles[tris].ravel())] if tris else np.zeros((0, 3))
    return p[geom.distance(d['surface'], p) <= FIT_TOL] if len(p) else p


def tangency_snap(design, vertices, triangles, support, within=0.005):
    """make near-tangent pairs exactly tangent: parallel cylinders (outside or inside each other) and cylinders
    with planes parallel to their axis. The surface with the worse fit moves (its axis, square to the axis), and
    only when its STL vertices still fit within max(5 um, own fit + 1 um)."""
    cyl = [k for k, d in enumerate(design) if d['surface']['kind'] == 'cylinder']
    planes = [k for k, d in enumerate(design) if d['surface']['kind'] == 'plane']
    cons = {k: [] for k in cyl}
    for i, a in enumerate(cyl):
        A = design[a]['surface']
        for b in cyl[i + 1:]:
            B = design[b]['surface']
            if abs(A['axis'] @ B['axis']) < 1 - 1e-9:
                continue
            dist = np.linalg.norm(np.cross(B['point'] - A['point'], A['axis']))
            if dist < 1e-6:
                continue                                      # coaxial
            for target in (A['radius'] + B['radius'], abs(A['radius'] - B['radius'])):
                if 1e-9 < abs(dist - target) <= within:
                    cons[a].append(('cyl', b, target))
                    cons[b].append(('cyl', a, target))
        for pl in planes:
            P = design[pl]['surface']
            if abs(P['normal'] @ A['axis']) > 1e-9:
                continue
            off = float(P['normal'] @ A['point'] - P['offset'])
            if 1e-9 < abs(abs(off) - A['radius']) <= within:
                cons[a].append(('plane', pl, A['radius']))
    moved = set()
    locked = {k for k in cyl if any(s.startswith('coaxial') for s in design[k]['snaps'])}
    for a in sorted(cyl, key=lambda k: -design[k]['snapped_max']):
        if not cons[a] or a in moved or a in locked:
            continue
        ok_ = _tangent_move(design, a, cons[a], vertices, triangles, support)
        if not ok_:
            only_cyl = [c for c in cons[a] if c[0] == 'cyl']
            if only_cyl and len(only_cyl) < len(cons[a]):
                ok_ = _tangent_move(design, a, only_cyl, vertices, triangles, support)
        if ok_:
            moved.add(a)
    # planes touch the cylinders they nearly touch
    for a in cyl:
        A = design[a]['surface']
        for kind, pl, target in cons[a]:
            if kind != 'plane':
                continue
            P = design[pl]['surface']
            off = float(P['normal'] @ A['point'] - P['offset'])
            if abs(abs(off) - A['radius']) <= 1e-9:
                continue
            trial = dict(P, offset=float(P['normal'] @ A['point'] - np.sign(off) * A['radius']))
            pts = _points_of(design[pl], vertices, triangles, support)
            new = float(geom.distance(trial, pts).max()) if len(pts) else 0.0
            if new <= max(0.005, design[pl]['snapped_max'] + 0.001):
                fl.log('  tangency: plane S%d moved %.2e mm to touch S%d' % (pl, abs(trial['offset'] - P['offset']), a))
                design[pl]['surface'] = trial
                design[pl]['snapped_max'] = new
                design[pl]['snaps'] = design[pl]['snaps'] + ['tangent to S%d' % a]
                design[pl]['described'] = geom.describe(trial)
    return


def _tangent_move(design, a, constraints, vertices, triangles, support):
    if True:
        cons_a = constraints
        A = design[a]['surface']
        axis = A['axis']
        u, v = geom.frame(axis)
        c0 = A['point'].copy()

        def res(x):
            c = c0 + x[0] * u + x[1] * v
            out = []
            for kind, other, target in cons_a:
                O = design[other]['surface']
                if kind == 'cyl':
                    out.append(np.linalg.norm(np.cross(O['point'] - c, axis)) - target)
                else:
                    off = float(O['normal'] @ c - O['offset'])
                    out.append(abs(off) - target)
            return np.array(out)
        from scipy.optimize import least_squares
        sol = least_squares(res, np.zeros(2), xtol=1e-15, ftol=1e-15, gtol=1e-15)
        if np.abs(sol.fun).max() > 1e-9:
            fl.log('  tangency for S%d: constraints disagree (%.2e), left' % (a, np.abs(sol.fun).max()))
            return False
        trial = dict(A, point=c0 + sol.x[0] * u + sol.x[1] * v)
        pts = _points_of(design[a], vertices, triangles, support)
        new = float(geom.distance(trial, pts).max()) if len(pts) else 0.0
        if new > max(0.005, design[a]['snapped_max'] + 0.001):
            fl.log('  tangency for S%d would leave the STL (%.4f), left' % (a, new))
            return False
        design[a]['surface'] = trial
        design[a]['snapped_max'] = new
        design[a]['snaps'] = design[a]['snaps'] + ['tangent to %s' % [o for _, o, _ in cons_a]]
        design[a]['described'] = geom.describe(trial)
        fl.log('  tangency: S%d moved %.2e mm to touch %s' % (a, float(np.hypot(*sol.x)), [o for _, o, _ in cons_a]))
        return True


def merge_strips(design, faces, infos, angles, vertices, triangles, support, max_step=20.0):
    """planar design surfaces that are strips of one cylinder (neighbouring planes whose normals turn by up to
    `max_step` degrees about one direction, each touching its neighbour along a line in that direction): one cylinder
    fitted to all their STL vertices, used instead when every vertex lies within 5 um of it."""
    from collections import defaultdict
    plane_of_face = {}
    for k, d in enumerate(design):
        if d['surface']['kind'] == 'plane':
            for f in d['faces']:
                plane_of_face[int(f)] = k
    links = defaultdict(set)
    for ia, ib, ang in angles.values():
        if ia in plane_of_face and ib in plane_of_face and 0.5 < ang < max_step:
            a, b = plane_of_face[ia], plane_of_face[ib]
            if a != b:
                links[a].add(b)
                links[b].add(a)
    def pts_of(k):
        tris = [x for f_ in design[k]['faces'] for x in support.get(int(f_), [])]
        return vertices[np.unique(triangles[tris].ravel())] if tris else np.zeros((0, 3))

    def fit(members, axis):
        pts = np.unique(np.vstack([pts_of(k) for k in members]), axis=0)
        if len(pts) < 5:
            return None, 1e9, pts
        cyl = geom.fit_cylinder_fixed_axis(pts, axis)
        return cyl, float(geom.distance(cyl, pts).max()), pts

    merged, out = set(), []
    for a_ in sorted(links):
        for b_ in sorted(links[a_]):
            if a_ in merged or b_ in merged or b_ < a_:
                continue
            na, nb = design[a_]['surface']['normal'], design[b_]['surface']['normal']
            axis = np.cross(na, nb)
            if np.linalg.norm(axis) < 1e-6:
                continue
            axis = geom.unit(axis)
            a_snap, ok = geom.snap_direction(axis, 1e-4)
            axis = a_snap if ok else axis
            members = [a_, b_]
            cyl, dev, pts = fit(members, axis)
            if cyl is None or dev > 0.005:
                continue
            grown = True
            while grown:
                grown = False
                for m in list(members):
                    for w in links[m]:
                        if w in members or w in merged or abs(design[w]['surface']['normal'] @ axis) > 2e-3:
                            continue
                        c2, d2, p2 = fit(members + [w], axis)
                        if c2 is not None and d2 <= 0.005:
                            members.append(w)
                            cyl, dev, pts = c2, d2, p2
                            grown = True
            if len(members) < 3 or cyl['radius'] > 500:
                continue
            snapped, notes, before, after = geom.snap_surface(cyl, pts)
            faces_ = sorted(f for k in members for f in design[k]['faces'])
            fl.log('  strips %s -> %s (max %.4f)' % (members, geom.describe(snapped), after))
            merged.update(members)
            out.append({'surface': snapped, 'fitted': cyl, 'faces': faces_, 'points': len(pts), 'fit_max': dev,
                        'snapped_max': after, 'snaps': notes + ['from %d strips' % len(members)],
                        'seam': seam_direction(snapped, pts), 'described': geom.describe(snapped), '_pts': pts,
                        '_hole': None, '_support': pts})
    if merged:
        design[:] = [d for k, d in enumerate(design) if k not in merged] + out


def carved_blend_surfaces(path):
    """the surfaces carve_blends.py made for blends OCC refused (fillet cylinders, chamfer planes, corner spheres),
    as design surfaces with their STL support: the carve cuts the blend directly, and its triangles now lie on a
    design surface, so the zone pass leaves them alone"""
    out = []
    for rec in json.load(open(path))['surfaces']:
        s = {k: (np.asarray(v, float) if isinstance(v, list) else v) for k, v in rec['surface'].items()}
        pts = np.asarray(rec.get('support', []), float).reshape(-1, 3)
        dev = float(geom.distance(s, pts).max()) if len(pts) else 0.0
        out.append({'surface': s, 'fitted': s, 'faces': [], 'points': len(pts), 'fit_max': dev, 'snapped_max': dev,
                    'snaps': ['carved blend %s %s %s' % (rec.get('feature'), rec.get('type'), rec.get('size'))],
                    'seam': seam_direction(s, pts) if s['kind'] in ('cylinder', 'cone') else None,
                    'described': geom.describe(s), '_pts': pts, '_support': pts, '_hole': None, '_carved': True})
        fl.log('  carved blend %s %s %s: %s (%d STL vertices on it)' % (rec.get('feature'), rec.get('type'),
                                                                       rec.get('size'), geom.describe(s), len(pts)))
    return out


def merge_plane_slivers(design, tol=0.001):
    """a plane whose STL vertices all lie within `tol` of a plane with more support, facing the same way, joins it. A
    sliver of a flat has a plane of its own whose tilt is noise (the magazines' 34 um x 265 mm sliver of z = 20.2), and
    snapping alone may turn it to a nice direction up to 3 degrees off a flat whose own direction is not nice (the
    200 mm body's joint at 49 degrees): either way a full-extent cut that is not a design surface."""
    planes = [k for k, d in enumerate(design) if d['surface']['kind'] == 'plane'
              and d.get('_support') is not None and len(d['_support'])]
    size = {k: len(design[k]['_support']) for k in planes}
    gone = set()
    for k in sorted(planes, key=lambda k: size[k]):
        s = design[k]
        best = None
        for j in planes:
            if j == k or j in gone or size[j] <= size[k]:
                continue
            L = design[j]
            if float(np.dot(L['surface']['normal'], s['surface']['normal'])) < 0.9:
                continue
            if geom.distance(L['surface'], s['_support']).max() <= tol and (best is None or size[j] > size[best]):
                best = j
        if best is None:
            continue
        L = design[best]
        fl.log('  plane sliver %s (%d vertices, faces %s) joins %s' % (s['described'], size[k], s['faces'][:4],
                                                                     L['described']))
        L['faces'] = sorted(set(L['faces']) | set(s['faces']))
        L['_support'] = np.unique(np.vstack([L['_support'], s['_support']]), axis=0)
        L['points'] = len(L['_support'])
        L['snaps'] = list(L['snaps']) + ['joined sliver %s' % s['described']]
        size[best] = len(L['_support'])
        gone.add(k)
    if gone:
        design[:] = [d for k, d in enumerate(design) if k not in gone]
    return len(gone)


def facet_cylinders(design, infos, angles, vertices, triangles, support, min_r=3.5, min_span=150.0, max_step=20.0,
                    dev_max=0.005):
    """cylinders the rebuilt STEP left as rows of facets (role 'facet'; Right magazine's slot end is 18 strips over
    180 degrees, design-snap took it for two tori): neighbouring facets whose normals turn about one direction (a nice
    one, or one the part already has), one cylinder fitted to their STL vertices (all within 5 um). Used as a design
    surface when the facets cover `min_span` degrees or more (a slot end or a full round, which no fillet makes), or
    the radius is at least `min_r` over 60 degrees (as for blend cylinders), or the arc meets a face at an angle at
    either end over 30 degrees (a hole, boss or wall portion). A round, tangent to faces at both ends, comes back as a
    fillet."""
    from collections import defaultdict
    facet = {i for i, inf in enumerate(infos) if inf.get('role') == 'facet' and inf.get('kind') == 'plane'
             and inf.get('normal') is not None}
    links = defaultdict(set)
    for ia, ib, ang in angles.values():
        if ia in facet and ib in facet and ang < max_step:     # no lower limit: a fan of single triangles
            links[ia].add(ib)                                   # alternates with bends of 0.3-0.5 degrees
            links[ib].add(ia)
    normal = {i: geom.unit(np.asarray(infos[i]['normal'], float)) for i in facet}

    def pts_of(members):
        tris = [x for f_ in members for x in support.get(int(f_), [])]
        return np.unique(vertices[np.unique(triangles[tris].ravel())], axis=0) if tris else np.zeros((0, 3))

    def fit(members, axis):
        pts = pts_of(members)
        if len(pts) < 4:                        # a facet may be a single STL triangle (slot end: 18 of them)
            return None, 1e9, pts
        cyl = geom.fit_cylinder_fixed_axis(pts, axis)
        return cyl, float(geom.distance(cyl, pts).max()), pts

    # directions the part already has (planes' normals, axes): a hole or round square to a 15 degree wall has an
    # axis no nice direction gives (Right magazine's 1.77 mm patch)
    part_dirs = []
    for d in design:
        s = d['surface']
        v_ = s.get('normal') if s['kind'] == 'plane' else s.get('axis') if s['kind'] in ('cylinder', 'cone') else None
        if v_ is None:
            continue
        v_ = geom.canonical_axis(np.asarray(v_, float))
        if not any(abs(v_ @ w) > 1 - 1e-9 for w in part_dirs):
            part_dirs.append(v_)
    neighbours = defaultdict(list)               # every face's neighbours with the bend between them (degrees)
    for ia, ib, ang in angles.values():
        neighbours[ia].append((ib, ang))
        neighbours[ib].append((ia, ang))

    def axis_of(members, loose=0.0):
        """the direction square to all members' normals, snapped to a nice direction or to one the part already has
        within 2 mrad, or with `loose` to either within that angle (two facets a few degrees apart give a poor
        direction: the fit checks it); (axis, snapped)"""
        _, _, vt = np.linalg.svd(np.array([normal[m] for m in members]))
        a = vt[-1]
        ax, ok = geom.snap_direction(a, 2e-3)
        if not ok and part_dirs:
            best = max(part_dirs, key=lambda w: abs(w @ a))
            if abs(best @ a) >= np.cos(max(2e-3, loose)):
                ax, ok = best, True
        if not ok and loose:
            k = int(np.argmax(np.abs(a)))
            if abs(a[k]) >= np.cos(loose):
                ax, ok = np.eye(3)[k], True
        return geom.canonical_axis(ax), ok

    def same_as_existing(cyl):
        for d in design:
            s = d['surface']
            if s['kind'] == 'cylinder' and abs(abs(np.dot(s['axis'], cyl['axis'])) - 1) < 1e-6 \
                    and abs(s['radius'] - cyl['radius']) < 0.005 \
                    and np.linalg.norm(np.cross(np.asarray(cyl['point']) - np.asarray(s['point']), s['axis'])) < 0.005:
                return True
        return False

    used, added = set(), []
    for a_ in sorted(links):
        for b_ in sorted(links[a_]):
            if a_ in used or b_ in used or b_ < a_:
                continue
            ax = np.cross(normal[a_], normal[b_])
            if np.linalg.norm(ax) < 0.035:      # under 2 degrees apart: the axis is not defined well enough
                continue
            axis, _ = axis_of([a_, b_], loose=0.05)
            members = [a_, b_]
            cyl, dev, pts = fit(members, axis)
            if cyl is None or dev > dev_max:
                continue
            grown = True
            while grown:
                grown = False
                for m in list(members):
                    for w in sorted(links[m]):
                        if w in members or w in used or abs(normal[w] @ axis) > 5e-3:
                            continue
                        c2, d2, p2 = fit(members + [w], axis)
                        if c2 is not None and d2 <= dev_max:
                            members.append(w)
                            cyl, dev, pts = c2, d2, p2
                            grown = True
                if grown and len(members) >= 4:
                    ax2, ok2 = axis_of(members, loose=0.05)
                    c2, d2, p2 = fit(members, ax2)
                    if ok2 and c2 is not None and d2 <= max(dev, dev_max):
                        axis, cyl, dev, pts = ax2, c2, d2, p2     # only a snapped axis: a free one overfits few facets
            if len(members) < 4 or cyl['radius'] > 500:
                continue
            u, v = geom.frame(axis)
            rel = pts - np.asarray(cyl['point'])
            ang = np.sort(np.degrees(np.arctan2(rel @ v, rel @ u)) % 360)
            gaps = np.diff(np.concatenate([ang, [ang[0] + 360]]))
            span = 360.0 - float(gaps.max())
            arc_points = len(np.unique(np.round(ang, 1)))
            snapped_axis = axis_of(members, loose=0.05)[1]
            if not snapped_axis or arc_points < 8:
                continue                        # too little evidence: an accidental fit of a few facets
            # the arc's two end facets: a round meets a face tangentially at both ends (it comes back as a fillet); a
            # hole, boss or wall portion meets at least one end at an angle
            start = ang[(int(np.argmax(gaps)) + 1) % len(ang)]

            def arc_pos(m):
                q = pts_of([m]) - np.asarray(cyl['point'])
                return float(np.mean((np.degrees(np.arctan2(q @ v, q @ u)) - start) % 360)) if len(q) else 0.0
            order = sorted(members, key=arc_pos)
            ends = [order[0], order[-1]] if span < 359.0 else []
            tangent_ends = sum(1 for m in ends if any(j not in members and b < 10.0 for j, b in neighbours.get(m, [])))
            round_like = span < 359.0 and tangent_ends == 2
            if not (span >= min_span or (cyl['radius'] >= min_r and span >= 60.0)
                    or (not round_like and span >= 30.0)):
                continue                        # a round (it comes back as a fillet), or too short an arc to trust
            used.update(members)
            snapped, notes, before, after = geom.snap_surface(cyl, pts)
            if abs(abs(np.dot(snapped['axis'], axis)) - 1) > 1e-9:
                snapped, notes, after = cyl, ['fixed axis'], dev     # keep the snapped axis the facets gave
            if same_as_existing(snapped):
                continue
            fl.log('  facet rows %s -> %s (span %.0f deg, tangent ends %d of %d, max %.4f)' % (
                sorted(members)[:8], geom.describe(snapped), span, tangent_ends, len(ends), after))
            added.append({'surface': snapped, 'fitted': cyl, 'faces': sorted(members), 'points': len(pts),
                          'fit_max': dev, 'snapped_max': after,
                          'snaps': notes + ['from %d facet rows over %.0f deg' % (len(members), span)],
                          'seam': seam_direction(snapped, pts), 'described': geom.describe(snapped), '_pts': pts,
                          '_hole': None, '_support': pts})
    design.extend(added)
    return len(added)


def from_design_file(path, design, vertices, min_plane_area=5.0, most=40, curved=False):
    """design surfaces the design-snap pass found (its per-part file) that this list lacks: planes of at least
    `min_plane_area` mm2 that are not facets of a faceted curved surface (a facet shares an edge, two or more
    vertices, with another of the file's planes at under 25 degrees: the strips of a coarse cylinder), and curved
    surfaces that have a direction or relations (the reliable ones). Their support points are the STL vertices within
    2 um of them inside their box. At most `most` planes come in, the largest first: every surface added is a full
    cutting tool in the carving, and cells grow fast with them."""
    d = json.load(open(path))
    added = []
    mine = [x['surface'] for x in design]

    def has(s, pts):
        for m in mine + [a['surface'] for a in added]:
            if m['kind'] != s['kind']:
                continue
            if len(pts) and geom.distance(m, pts).max() <= 0.003:
                return True
        return False

    def support(s, rec):
        lo, hi = np.asarray(rec['bbox'][0]) - 0.1, np.asarray(rec['bbox'][1]) + 0.1
        idx = np.nonzero(np.all((vertices >= lo) & (vertices <= hi), axis=1))[0]
        return idx[geom.distance(s, vertices[idx]) <= 0.002] if len(idx) else idx

    def tangent_partners(rec):
        return len({w for r in rec.get('relations', []) if r.get('relation') == 'tangent'
                    for w in (r.get('with') or [])})

    planes = []
    for rec in d['surfaces']:
        if rec['kind'] != 'plane':
            continue
        v = rec['snapped']
        s = {'kind': 'plane', 'normal': geom.unit(np.asarray(v['normal'], float)), 'offset': float(v['level'])}
        planes.append((rec, s, set(support(s, rec).tolist())))
    facets = set()
    cos25 = np.cos(np.radians(25.0))
    for i, (ri, si, vi) in enumerate(planes):
        for j in range(i + 1, len(planes)):
            rj, sj, vj = planes[j]
            c = abs(float(si['normal'] @ sj['normal']))
            if cos25 < c < 1 - 1e-6 and len(vi & vj) >= 2:
                facets.add(i)
                facets.add(j)
    order = sorted((i for i in range(len(planes)) if i not in facets
                    and planes[i][0].get('area_mm2', 0) >= min_plane_area),
                   key=lambda i: -planes[i][0].get('area_mm2', 0))
    n_planes = 0
    picks = [(planes[i][0], planes[i][1]) for i in order]
    for rec in d['surfaces']:
        v = rec['snapped']
        k = rec['kind']
        if k in ('cylinder', 'cone') and not curved:
            continue                     # planes only by default: added curved surfaces made Hebel's and left
            #                              magazine rear's sharp solids worse in round 2
        if k in ('cylinder', 'cone') and (rec.get('source') == 'blend search' or tangent_partners(rec) >= 2):
            continue                     # a blend: it comes back as a fillet after the carving
        if k == 'cylinder':
            if rec.get('direction') is None and not rec.get('relations'):
                continue
            a = geom.canonical_axis(np.asarray(v['axis'], float))
            picks.append((rec, {'kind': 'cylinder', 'axis': a, 'point': geom.foot(np.asarray(v['point_on_axis'], float), a),
                                'radius': float(v['radius'])}))
        elif k == 'cone':
            if rec.get('direction') is None and not rec.get('relations'):
                continue
            picks.append((rec, {'kind': 'cone', 'axis': geom.unit(np.asarray(v['axis_towards_wide_end'], float)),
                                'apex': np.asarray(v['apex'], float), 'half_angle': float(np.radians(v['half_angle_deg']))}))
    for rec, s in picks:
        k = s['kind']
        if k == 'plane' and n_planes >= most:
            continue
        idx = support(s, rec)
        pts = vertices[idx]
        if len(pts) < 3 or has(s, pts):
            continue
        n_planes += k == 'plane'
        added.append({'surface': s, 'fitted': s, 'faces': [], 'points': len(pts), 'fit_max': float(geom.distance(s, pts).max()),
                      'snapped_max': float(geom.distance(s, pts).max()), 'snaps': ['design-snap %s' % rec['name']],
                      'seam': seam_direction(s, pts) if k in ('cylinder', 'cone') else None,
                      'described': geom.describe(s), '_pts': pts, '_hole': None, '_support': pts})
        fl.log('  from design-snap %s: %s (%d vertices, area %.1f)' % (rec['name'], geom.describe(s), len(pts),
                                                                    rec.get('area_mm2', 0)))
    fl.log('  design-snap file: %d planes are facets of faceted curved surfaces, left out' % len(facets))
    design.extend(added)
    return len(added)

def from_lite(prefix, design, vertices, curved=False):
    """surfaces from the design-snap worker's lite files (<prefix>-planes.json, <prefix>-design-lite.json) that this
    list lacks: planes v0.5.16 left as triangles that are not facets of a faceted curved surface; strip cylinders that
    look like walls (rounds drawn as strips come back as fillets); with `curved`, the reliable recognised curved
    surfaces. Support points: STL vertices within 2 um of the surface inside the record's box (+0.1)."""
    added = []
    mine = [x['surface'] for x in design]

    def has(s, pts):
        for m in mine + [a_['surface'] for a_ in added]:
            if m['kind'] == s['kind'] and len(pts) and geom.distance(m, pts).max() <= 0.003:
                return True
        return False

    def support(s, rec):
        lo, hi = np.asarray(rec['bbox'][0]) - 0.1, np.asarray(rec['bbox'][1]) + 0.1
        idx = np.nonzero(np.all((vertices >= lo) & (vertices <= hi), axis=1))[0]
        return vertices[idx[geom.distance(s, vertices[idx]) <= 0.002]] if len(idx) else np.zeros((0, 3))
    picks = []
    if os.path.exists(prefix + '-planes.json'):
        for rec in json.load(open(prefix + '-planes.json'))['planes']:
            if rec.get('facet_of_curved') or rec.get('strip_cylinder'):
                continue
            v = rec['snapped']
            picks.append((rec, {'kind': 'plane', 'normal': geom.unit(np.asarray(v['normal'], float)),
                                'offset': float(v['level'])}))
    if os.path.exists(prefix + '-design-lite.json'):
        for rec in json.load(open(prefix + '-design-lite.json'))['surfaces']:
            v = rec['snapped']
            strip = rec.get('source') == 'flat strips'
            if strip and (rec.get('looks_like') not in ('wall', 'tangent on one side') or rec.get('arc_points', 0) < 6):
                continue                 # 'round' strips (tangent at both ends) come back as fillets
            if not strip and (not curved or not rec.get('reliable', True)):
                continue
            if v['kind'] == 'cylinder':
                ax = geom.canonical_axis(np.asarray(v['axis'], float))
                picks.append((rec, {'kind': 'cylinder', 'axis': ax,
                                    'point': geom.foot(np.asarray(v['point_on_axis'], float), ax),
                                    'radius': float(v['radius'])}))
            elif v['kind'] == 'cone' and curved:
                picks.append((rec, {'kind': 'cone', 'axis': geom.unit(np.asarray(v['axis_towards_wide_end'], float)),
                                    'apex': np.asarray(v['apex'], float),
                                    'half_angle': float(np.radians(v['half_angle_deg']))}))
    for rec, s in picks:
        pts = support(s, rec)
        if len(pts) < 3 or has(s, pts):
            continue
        k = s['kind']
        added.append({'surface': s, 'fitted': s, 'faces': [], 'points': len(pts),
                      'fit_max': float(geom.distance(s, pts).max()), 'snapped_max': float(geom.distance(s, pts).max()),
                      'snaps': ['design-snap lite %s' % rec['name']],
                      'seam': seam_direction(s, pts) if k in ('cylinder', 'cone') else None,
                      'described': geom.describe(s), '_pts': pts, '_hole': None, '_support': pts})
        fl.log('  from design-snap lite %s: %s (%d vertices, area %.1f)' % (rec['name'], geom.describe(s), len(pts),
                                                                         rec.get('area_mm2', 0)))
    design.extend(added)
    return len(added)


def coaxial_merge(design, vertices, triangles, support, reach=0.02):
    """cylinders whose axes are parallel and within `reach` of each other share one axis, fitted to all their
    STL vertices together, when every one still holds its vertices within its own fit + 1 um (or 5 um)."""
    from scipy.optimize import least_squares
    cyl = [k for k, d in enumerate(design) if d['surface']['kind'] == 'cylinder']
    pts = {}
    for k in cyl:
        d = design[k]
        if d.get('_pts') is not None and len(d['_pts']):
            pts[k] = d['_pts']
        else:
            tris = [x for f_ in d['faces'] for x in support.get(f_, [])]
            p = vertices[np.unique(triangles[tris].ravel())] if tris else np.zeros((0, 3))
            pts[k] = p[geom.distance(d['surface'], p) <= FIT_TOL] if len(p) else p
    groups = []
    for k in cyl:
        a = design[k]['surface']
        for g in groups:
            b = design[g[0]]['surface']
            if abs(a['axis'] @ b['axis']) > 1 - 1e-9 and np.linalg.norm(np.cross(a['point'] - b['point'], b['axis'])) < reach:
                g.append(k)
                break
        else:
            groups.append([k])
    for g in groups:
        if len(g) < 2:
            continue
        axis = design[g[0]]['surface']['axis']
        u, v = geom.frame(axis)
        p0 = design[g[0]]['surface']['point']

        def res(x):
            out = []
            c = p0 + x[0] * u + x[1] * v
            for j, k in enumerate(g):
                q = pts[k] - c
                r = np.linalg.norm(q - np.outer(q @ axis, axis), axis=1)
                out.append(r - x[2 + j])
            return np.concatenate(out)
        x0 = np.concatenate([[0.0, 0.0], [design[k]['surface']['radius'] for k in g]])
        sol = least_squares(res, x0, xtol=1e-15, ftol=1e-15, gtol=1e-15)
        c = p0 + sol.x[0] * u + sol.x[1] * v
        trial = [dict(design[k]['surface'], point=c.copy(), radius=float(sol.x[2 + j])) for j, k in enumerate(g)]
        ok = True
        for j, k in enumerate(g):
            own = design[k]['snapped_max']
            new = float(geom.distance(trial[j], pts[k]).max()) if len(pts[k]) else 0.0
            if new > max(0.005, own + 0.001):
                ok = False
        if not ok:
            fl.log('  coaxial group %s not merged' % g)
            continue
        for j, k in enumerate(g):
            snapped, notes, before, after = geom.snap_surface(trial[j], pts[k])
            # keep the common axis: only the radius may snap
            snapped = dict(trial[j], radius=snapped['radius'])
            design[k]['surface'] = snapped
            design[k]['snaps'] = design[k]['snaps'] + ['coaxial with %s' % [x for x in g if x != k]]
            design[k]['snapped_max'] = float(geom.distance(snapped, pts[k]).max()) if len(pts[k]) else 0.0
            design[k]['described'] = geom.describe(snapped)
        fl.log('  coaxial group %s: axis through %s' % (g, np.round(geom.foot(c, axis), 5).tolist()))


def facet_planes(vertices, triangles, surfaces, config):
    """design planes the rebuilt STEP left as STL facets: two or more edge-connected STL triangles on one
    axis-aligned plane, lying on no design surface found so far."""
    from blendfind import classify_triangles, components
    owner, on = classify_triangles(vertices, triangles, surfaces)
    free = np.flatnonzero(owner < 0)
    from blendfind import lettering_mask
    masked = lettering_mask(len(triangles))
    if masked is not None:
        free = free[~masked[free]]               # the lettering's triangles count as covered
    tri = vertices[triangles[free]]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = 0.5 * np.linalg.norm(n, axis=1)
    n /= np.maximum(2 * area, 1e-15)[:, None]
    axis = np.argmax(np.abs(n), axis=1)
    aligned = np.abs(n[np.arange(len(n)), axis]) > 1 - 1e-9
    groups = {}
    for k in np.flatnonzero(aligned & (area > 1e-6)):
        a = axis[k]
        sgn = 1.0 if n[k, a] > 0 else -1.0
        level = float(tri[k, :, a].mean())
        if np.ptp(tri[k, :, a]) > 1e-4:
            continue
        key = (int(a), sgn, round(level, 3))
        groups.setdefault(key, []).append(int(free[k]))
    out = []
    for (a, sgn, level), members in groups.items():
        for comp in components(triangles, members):
            if len(comp) < config.get('facet_plane_min_triangles', 2):
                continue
            pts = vertices[np.unique(triangles[comp].ravel())]
            normal = np.zeros(3)
            normal[a] = sgn
            s = {'kind': 'plane', 'normal': normal, 'offset': float(sgn * pts[:, a].mean())}
            snapped, notes, before, after = geom.snap_surface(s, pts)
            if any(geom.distance(o, pts).max() <= 0.002 for o in surfaces if o['kind'] == 'plane'
                   and abs(o['normal'] @ normal) > 1 - 1e-9):
                continue
            ar = 0.5 * np.linalg.norm(np.cross(vertices[triangles[comp]][:, 1] - vertices[triangles[comp]][:, 0],
                                               vertices[triangles[comp]][:, 2] - vertices[triangles[comp]][:, 0]),
                                      axis=1).sum()
            out.append({'surface': snapped, 'fitted': s, 'faces': [], 'points': len(pts), 'fit_max': before,
                        'snapped_max': after, 'snaps': notes + ['from %d STL facets, %.3f mm2' % (len(comp), ar)],
                        'seam': None, 'described': geom.describe(snapped)})
            surfaces = surfaces + [snapped]
    return out


def cell_samples(cell, rng, wanted=12, tries=300):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    classifier = BRepClass3d_SolidClassifier(cell)
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(cell, props)
    pts = []
    c = fl.xyz(props.CentreOfMass())
    classifier.Perform(gp_Pnt(*map(float, c)), 1e-7)
    if classifier.State() == TopAbs_IN:
        pts.append(c)
    lo, hi = bbox(cell)
    for _ in range(tries):
        if len(pts) >= wanted:
            break
        p = lo + rng.random(3) * (hi - lo)
        classifier.Perform(gp_Pnt(*map(float, p)), 1e-7)
        if classifier.State() == TopAbs_IN:
            pts.append(p)
    return pts



def surface_signs(solid, design):
    """+1 when a design surface's natural normal points out of the material, -1 when into it (from the faces of
    a solid built with it)."""
    from blendfit import face_surface_index
    surfs = [d['surface'] for d in design]
    table = geom.SurfaceTable(surfs)            # (performance) the same answers, without testing every surface
    out = {}
    for f in fl.items(solid, TopAbs_FACE):
        k, sg = face_surface_index(f, surfs, table)
        if k >= 0 and sg:
            out.setdefault(k, sg)
    return out


def wedge_side(c, vtree, bverts, vertices, design, signs, side, k=8):
    """material or air for a point no sample of which can be trusted (all within a blend's reach): the nearby
    blend vertices name the two design surfaces the blend rolls between (the two nearest, ignoring surfaces a vertex
    lies on); the point is material when it lies on the material side of both."""
    surfs = [d['surface'] for d in design]
    _, near = vtree.query(c, k=k)
    votes = {}
    for j in np.atleast_1d(near):
        p = vertices[bverts[j]]
        dist = np.array([geom.distance(s, p[None, :])[0] for s in surfs])
        order = [i for i in np.argsort(dist) if dist[i] > 0.002]
        if len(order) >= 2:
            pair = tuple(sorted(order[:2]))
            votes[pair] = votes.get(pair, 0) + 1
    if not votes:
        _, near = vtree.query(c, k=5)
        return bool(side[np.atleast_1d(near)].mean() >= 0.5)
    pair = max(votes, key=votes.get)
    inside = True
    for i in pair:
        if i not in signs:
            continue
        sd, _ = geom.natural_sd(surfs[i], c[None, :])
        if signs[i] * sd[0] > 1e-9:         # on the air side of this support
            inside = False
    return inside

def zone_reclassify(cells, keep, design, vertices, triangles, first=None, inside=None, zone_triangles=None):
    """Second pass: sample points within reach of a blend (STL triangles on no design surface, reach = how far
    their vertices lie from the first-pass solid) do not vote; a cell with no other point takes the side of the
    nearest blend vertex (inside the first-pass solid: the blend took material away, so the cell is material).
    For a block of a part (blocks.py): `first` is the whole part's first-pass solid (a block's own solid has wall
    faces that are not the part's), `inside` the inside test over the whole mesh, `zone_triangles` the triangles
    near the block, used only to find the blend triangles there."""
    from blendfind import classify_triangles
    full_triangles = triangles
    if zone_triangles is not None:
        triangles = zone_triangles
    owner, on = classify_triangles(vertices, triangles, [d['surface'] for d in design])
    if SHEET_TRIANGLES and zone_triangles is None:
        owner = owner.copy()
        owner[np.asarray(sorted(SHEET_TRIANGLES), dtype=int)] = -2     # cut along by a facet sheet: no blend
    blend = np.flatnonzero(owner == -1)
    from blendfind import lettering_mask
    masked = lettering_mask(len(triangles))
    if masked is not None:
        blend = blend[~masked[blend]]            # lettering is not a blend
    if not len(blend):
        return keep, {}
    if first is None:
        first, _ = boundary_solid_oriented(cells, keep)
    p, t, _ = fl.tessellate(first, 0.001, 0.05)
    bverts = np.unique(triangles[blend].ravel())
    dev, _ = fl.points_to_mesh(vertices[bverts], p, t)
    reach_of_vertex = dict(zip(bverts.tolist(), dev.tolist()))
    reach = np.array([max(reach_of_vertex[v] for v in triangles[k]) for k in blend]) + 0.02
    if ZONE_REACH == 'patch':
        # a point inside a round's corner can lie farther from the round's nearest triangle than that triangle's
        # own vertices lie from the sharp solid: use the largest deviation of the whole blend patch
        from blendfind import components
        index_of = {int(k): i for i, k in enumerate(blend)}
        for comp in components(triangles, blend):
            rows_ = [index_of[k] for k in comp]
            reach[rows_] = reach[rows_].max()
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier as SC
    sc = SC(first)
    side = []
    for v in bverts:
        sc.Perform(gp_Pnt(*map(float, vertices[v])), 1e-7)
        side.append(sc.State() == TopAbs_IN)
    side = np.array(side)
    from scipy.spatial import cKDTree
    vtree = cKDTree(vertices[bverts])
    signs = surface_signs(first, design)
    locator = fl.MeshLocator(vertices, triangles[blend])
    rng = np.random.default_rng(7)
    new_keep = list(keep)
    fast_inside = inside if inside is not None else fl.Inside(vertices, full_triangles)
    # hole cylinders (material outside) with their STL support points
    holes = []
    for d in design:
        s_ = d['surface']
        if s_['kind'] != 'cylinder' or d.get('_hole') is None:
            continue
        if d['_hole'] and d.get('_support') is not None and len(d['_support']):
            holes.append((s_, d['_support'], cKDTree(d['_support'])))
    notes = {'flipped': [], 'zone_only': 0}
    rule = CornerRule(vertices, triangles, blend, owner, design, signs, inside=fast_inside) \
        if ZONE_RULE == 'corners' else None
    if rule is not None:
        notes['corner_rule'] = {'disagree': [], 'by_points': 0}
        all_locator = fl.MeshLocator(vertices, triangles)
        is_blend = np.zeros(len(triangles), bool)
        is_blend[blend] = True              # lettering and facet-sheet triangles are no blend
        rr = None
        if ZONE_POINTS:
            # straight rounds read place by place by their rolling ball (release/carve-corners/rounds.py): Hebelhalter's
            # bottom r 2 round meets the R 41.825 arc in the outer slabs and the x = -101 wall in the middle one; the
            # arc grazes its ball and owns two of its triangles (islands), and its STL triangles are strips over all y,
            # so no reading of the patch named the wall
            try:
                import importlib
                rounds_mod = importlib.import_module('rounds')
                rr = rounds_mod.RoundReader(vertices, triangles, owner, [d['surface'] for d in design], signs,
                                            lambda q: all_locator.query(q)[2], blend=blend)
                notes['corner_rule']['rounds'] = len(rr.rounds)
            except Exception as error:      # noqa: BLE001 - no round reader: the patch readings alone
                fl.log('  round reader unavailable: %s' % error)
                rr = None
    sampled = set()
    rmax = float(reach.max())
    if rule is not None:
        rmax = max(rmax, 3.0)             # the corner rule's reach (to the design edge) can exceed the deviation's
    for k, cell in enumerate(cells):
        lo_, hi_ = bbox(cell)
        centre_ = (lo_ + hi_) / 2
        dc, _, _ = locator.query(centre_[None, :])
        if dc[0] > 0.5 * np.linalg.norm(hi_ - lo_) + rmax:
            continue                      # nowhere near a blend: the first pass stands
        pts = cell_samples(cell, rng)
        if not pts:
            continue
        sampled.add(k)
        pts = np.array(pts)
        d, tid, _ = locator.query(pts)
        reliable = d > reach[tid]
        by_corner = None
        if rule is not None and ZONE_POINTS:
            # each point whose nearest STL triangle is a blend's, lying within that patch's reach of the design edge
            # it replaced, takes the local corner rule; the others the STL. The deviation reach above trusts the STL
            # wherever the first-pass solid lies close to the round, and on Hebelhalter that solid followed a big
            # outer arc that passes 0.1-0.2 mm from an r 2 round: the corner it replaced came out air.
            da, ta, _ = all_locator.query(pts)
            dec = []
            for i in range(len(pts)):
                t_ = int(ta[i])
                m_ = rr.point(pts[i], t_) if (rr is not None and t_ in rr.round_of) else None
                if m_ is None and is_blend[t_]:
                    m_ = rule.point(pts[i], da[i], t_)
                dec.append(m_)
            by_corner = np.array([x is not None for x in dec])
        if by_corner is not None and by_corner.any():
            mat = np.zeros(len(pts), bool)
            mat[by_corner] = [dec[i] for i in np.flatnonzero(by_corner)]
            if (~by_corner).any():
                mat[~by_corner] = fast_inside(pts[~by_corner]) > 0.5
            material = bool(mat.mean() >= 0.5)
            notes['corner_rule']['by_points'] += 1
        elif reliable.any():
            w = fast_inside(pts[reliable])
            material = bool((w > 0.5).mean() >= 0.5)
        else:
            notes['zone_only'] += 1
            material = wedge_side(pts.mean(axis=0), vtree, bverts, vertices, design, signs, side)
            if rule is not None:
                m2, how = rule(pts.mean(axis=0))
                if m2 is not None:
                    if m2 != material:
                        notes['corner_rule']['disagree'].append({
                            'cell': k, 'centre': pts.mean(axis=0).round(3).tolist(), 'wedge': bool(material),
                            'corners': bool(m2), 'how': how, 'volume': round(float(fl.volume(cell)), 4)})
                    material = m2
        if material != bool(keep[k]):
            notes['flipped'].append({'cell': k, 'to': 'material' if material else 'air',
                                     'reliable_points': int(reliable.sum()), 'centre': pts.mean(axis=0).round(3).tolist()})
        new_keep[k] = material
    tiny = [k for k, c in enumerate(cells) if k not in sampled and fl.volume(c) < TINY_CELL]
    if tiny:
        from OCP.TopAbs import TopAbs_SOLID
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
                    notes['flipped'].append({'cell': k, 'to': 'material' if cls else 'air', 'reliable_points': -1,
                                             'centre': fl.face_area(fl.items(cells[k], TopAbs_FACE)[0])[1].round(3).tolist(),
                                             'tiny': True})
                new_keep[k] = cls
    if rule is not None:
        notes['corner_rule']['counts'] = dict(rule.counts)
        fl.log('  corner rule: %s; %d cells decided point by point; %d cells decided otherwise than wedge_side would' % (
            dict(rule.counts), notes['corner_rule']['by_points'], len(notes['corner_rule']['disagree'])))
    return new_keep, notes



def cell_points(cell, rng, wanted=3, tries=200):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    classifier = BRepClass3d_SolidClassifier(cell)
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(cell, props)
    pts = []
    c = fl.xyz(props.CentreOfMass())
    classifier.Perform(gp_Pnt(*map(float, c)), 1e-7)
    if classifier.State() == TopAbs_IN:
        pts.append(c)
        wanted = 1
    lo, hi = bbox(cell)
    for _ in range(tries):
        if len(pts) >= wanted:
            break
        p = lo + rng.random(3) * (hi - lo)
        classifier.Perform(gp_Pnt(*map(float, p)), 1e-7)
        if classifier.State() == TopAbs_IN:
            pts.append(p)
    return pts, props.Mass()


def carve(design, vertices, triangles, lo, hi, margin):
    centre = (lo + hi) / 2
    reach = 4 * float(np.linalg.norm(hi - lo) + margin)
    stock = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo - margin)), gp_Pnt(*map(float, hi + margin))).Solid()
    tools = [geom.tool_face(d['surface'], centre, reach, d['seam']) for d in design]
    t0 = time.perf_counter()
    splitter = BRepAlgoAPI_Splitter()
    splitter.SetArguments(fl.shape_list([stock]))
    splitter.SetTools(fl.shape_list(tools))
    splitter.SetNonDestructive(True)
    splitter.SetRunParallel(True)
    splitter.Build()
    if not splitter.IsDone():
        raise RuntimeError('splitter failed')
    split = splitter.Shape()
    cells = fl.items(split, TopAbs_SOLID)
    t1 = time.perf_counter()
    fl.log('split into %d cells in %.1f s' % (len(cells), t1 - t0))
    rng = np.random.default_rng(1)
    allpts, owner_cell, volumes = [], [], []
    for k, c in enumerate(cells):
        pts, vol = cell_points(c, rng)
        volumes.append(vol)
        for p in pts:
            allpts.append(p)
            owner_cell.append(k)
    t1b = time.perf_counter()
    fl.log('cell points %d in %.1f s' % (len(allpts), t1b - t1))
    inside = fl.Inside(vertices, triangles)
    fl.log('inside test: VTK signed distance, sign agreement %.3f' % inside.agreement)
    w = inside(np.array(allpts)) if allpts else np.zeros(0)
    inside_n = np.zeros(len(cells))
    count = np.zeros(len(cells))
    for k, wi in zip(owner_cell, w):
        inside_n[k] += wi > 0.5
        count[k] += 1
    votes = [float(inside_n[k] / count[k]) if count[k] else None for k in range(len(cells))]
    t2 = time.perf_counter()
    fl.log('classified in %.1f s' % (t2 - t1))
    return split, cells, votes


def boundary_solid_oriented(cells, keep, drop_slivers=True):
    """outer faces of the kept cells (faces of exactly one kept cell), as one solid per connected shell (a compound
    when the part has several bodies)."""
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_EDGE
    kept = [c for c, k in zip(cells, keep) if k]
    b = BRep_Builder()
    comp = TopoDS_Compound()
    b.MakeCompound(comp)
    for c in kept:
        b.Add(comp, c)
    anc = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(comp, TopAbs_FACE, TopAbs_SOLID, anc)
    faces = []
    for c in kept:
        exp = TopExp_Explorer(c, TopAbs_FACE)
        while exp.More():
            f = exp.Current()            # oriented as in the cell
            if anc.FindFromKey(f).Size() == 1:
                faces.append(f)
            exp.Next()
    # connected shells through shared edges
    fc = TopoDS_Compound()
    b.MakeCompound(fc)
    for f in faces:
        b.Add(fc, f)
    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(fc, TopAbs_EDGE, TopAbs_FACE, e2f)
    fmap = fl.mapped(fc, TopAbs_FACE)
    index_of = [fmap.FindIndex(f) - 1 for f in faces]
    parent = list(range(fmap.Extent()))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i in range(1, e2f.Extent() + 1):
        owners = [fmap.FindIndex(f) - 1 for f in fl.list_items(e2f.FindFromIndex(i))]
        if len(owners) == 2:              # a manifold edge joins two faces of one shell
            ra, rb = find(owners[0]), find(owners[1])
            if ra != rb:
                parent[ra] = rb
    groups = {}
    for f, i in zip(faces, index_of):
        groups.setdefault(find(i), []).append(f)
    solids = []
    for group in groups.values():
        shell = TopoDS_Shell()
        b.MakeShell(shell)
        for f in group:
            b.Add(shell, f)
        shell.Closed(True)
        solid = TopoDS_Solid()
        b.MakeSolid(solid)
        b.Add(solid, shell)
        BRepLib.OrientClosedSolid_s(solid)
        solids.append(solid)
    if len(solids) > 1 and drop_slivers:
        # stray slivers (a kept cell touching the body only along an edge or at a point) are dropped
        vols = [fl.volume(s) for s in solids]
        big = max(vols)
        solids = [s for s, v in zip(solids, vols) if v >= max(1e-3, 1e-7 * big)]
    if len(solids) == 1:
        return solids[0], len(faces)
    out = TopoDS_Compound()
    b.MakeCompound(out)
    for s in solids:
        b.Add(out, s)
    return out, len(faces)


def unify(shape):
    u = ShapeUpgrade_UnifySameDomain(shape, True, True, False)
    u.SetLinearTolerance(1e-6)
    u.SetAngularTolerance(1e-7)
    u.Build()
    return u.Shape()


def main():
    only = '--surfaces-only' in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    step, stl, prefix = args[0], args[1], args[2]
    config = json.load(open(args[3])) if len(args) > 3 else {}
    t0 = time.perf_counter()
    shape = fl.read_step(step)
    vertices, triangles = fl.read_stl(stl)
    fl.log('STL: %d vertices, %d triangles' % (len(vertices), len(triangles)))
    design, faces, infos, owner = design_surfaces(shape, vertices, triangles, config)
    fl.log('design surfaces: %d (from %d faces)' % (len(design), sum(len(d['faces']) for d in design)))
    for k, d in enumerate(design):
        fl.log('  S%-3d %-70s pts %4d fit %.4f snapped %.4f %s faces %s' % (
            k, d['described'], d['points'], d['fit_max'], d['snapped_max'], ','.join(d['snaps']), d['faces'][:6]))
    json.dump(fl.jsonable([{k: v for k, v in d.items() if not k.startswith('_')} for d in design]),
              open(prefix + '-surfaces.json', 'w'), indent=1)
    if only:
        return
    limit = int(config.get('max_surfaces', 260))
    if len(design) > limit:
        fl.log('too many design surfaces (%d > %d): left to v0.5.16' % (len(design), limit))
        sys.exit(3)
    lo, hi = vertices.min(axis=0), vertices.max(axis=0)
    margin = float(config.get("stock_margin", 1.0))
    if config.get('block_size'):
        # the whole part carved in blocks, in parallel (blocks.py); no blend-zone pass
        import blocks
        if config.get('block_walls') == 'consistent':
            import blocks2 as blocks        # walls away from blends; disagreeing walls merged (blocks2.py)
        solid, bnotes = blocks.carve_whole(design, faces, stl, lo, hi, margin, float(config['block_size']),
                                           int(config.get('block_jobs', 4)), prefix,
                                           float(config.get('block_worker_gb', 8.0)))
        if solid is None:
            fl.log('block carving failed: %s' % {k: v for k, v in bnotes.items() if k != 'blocks'})
            json.dump(fl.jsonable({'blocks': bnotes}), open(prefix + '-sharp.json', 'w'), indent=1)
            sys.exit(5)
        facts = fl.check(solid)
        fl.log('sharp solid from blocks: %s' % facts)
        fl.write_step(solid, prefix + '-sharp.step', 'sharp')
        fl.log('wrote %s-sharp.step (%.1f s)' % (prefix, time.perf_counter() - t0))
        json.dump(fl.jsonable({'raw': facts, 'unified': facts, 'cells': bnotes.get('cells'), 'kept': None,
                               'blocks': bnotes, 'seconds': time.perf_counter() - t0}),
                  open(prefix + '-sharp.json', 'w'), indent=1)
        return
    split, cells, votes = carve(design, vertices, triangles, lo, hi, margin)
    mixed = [(i, v) for i, v in enumerate(votes) if v is not None and 0 < v < 1]
    keep = [v is not None and v >= 0.5 for v in votes]
    fl.log('cells kept %d, mixed %d, unsampled %d' % (sum(keep), len(mixed), sum(v is None for v in votes)))
    zone_notes = {}
    global ZONE_REACH, ZONE_RULE, ZONE_POINTS
    ZONE_REACH = config.get('zone_reach', 'triangle')
    ZONE_RULE = config.get('zone_rule', 'wedge')
    ZONE_POINTS = bool(config.get('zone_points', False))
    if config.get('zone_pass', True):
        tz = time.perf_counter()
        keep, zone_notes = zone_reclassify(cells, keep, design, vertices, triangles)
        fl.log('zone pass: %d cells flipped, %d cells only near blends (%.1f s)' % (
            len(zone_notes.get('flipped', [])), zone_notes.get('zone_only', 0), time.perf_counter() - tz))
        for f in zone_notes.get('flipped', [])[:20]:
            fl.log('   cell %d -> %s (reliable points %d) near %s' % (f['cell'], f['to'], f['reliable_points'], f['centre']))
        if config.get('blend_cells'):
            keep = blend_cells_pass(cells, keep, design, vertices, triangles, zone_notes,
                                    rounds=True if config.get('blend_cells_rounds') else None)
    solid, nfaces = boundary_solid_oriented(cells, keep)
    fl.log('boundary faces %d' % nfaces)
    facts = fl.check(solid)
    fl.log('raw sharp solid: %s' % facts)
    if not facts['valid'] and facts['faces'] > 5000:
        # merging faces on a large invalid solid can take all the memory (it did on Magazine_body_200mm_2); the
        # batch carves again without the blend-zone pass
        fl.log('invalid and large: not unified')
        merged = solid
    else:
        merged = unify(solid)
    facts2 = fl.check(merged)
    fl.log('unified: %s' % facts2)
    fl.write_step(merged, prefix + '-sharp.step', 'sharp')
    fl.log('wrote %s-sharp.step (%.1f s)' % (prefix, time.perf_counter() - t0))
    json.dump(fl.jsonable({'raw': facts, 'unified': facts2, 'cells': len(cells), 'kept': sum(keep),
                           'mixed': mixed, 'zone': zone_notes, 'seconds': time.perf_counter() - t0}),
              open(prefix + '-sharp.json', 'w'),
              indent=1)


if __name__ == '__main__':
    main()
