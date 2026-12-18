"""Whole-part carving in blocks with consistent walls (successor of blocks.carve_whole).

blocks.py carves blocks independently; where a wall crosses a blend, a cell under the blend's footprint is
classified separately on each side, the two sides can disagree, and the block solids then fail to fuse (7 of 19
parts on 2026-12-09). Here:
1. walls go where the fewest blend triangles (STL triangles on no design surface) cross them: each grid wall and
   each split within about a third of a block of its regular place;
2. units, a block or several merged, are carved in parallel worker processes (blocks.carve_block for one box, a
   fused stock for several);
3. every wall between two units is checked: the material on it seen from each side must be the same area. Where
   it is not, the two units merge (their boxes fused into one stock, no wall between them) and are carved again
   together, up to three rounds;
4. the unit solids are fused; sewn when the fuse fails.
Two waves as in blocks.py: without the blend-zone pass, then with it against the fused first wave.

Used by sharp.py when the config has "block_size" and "block_walls": "consistent".
Worker entry: python -I blocks2.py --worker <state.pkl> <unit> <out.step>
"""
from __future__ import annotations

import json
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import frlib as fl  # noqa: E402
import geom  # noqa: E402
import blocks  # noqa: E402
from blocks import WALL_SHIFT, MAX_TOOLS, MIN_SIZE, passes_through, turned_seam  # noqa: E402

AREA_TOL = 1e-4          # mm2: the two sides of a wall agree within this
ROUNDS = 3               # merge rounds per wave


# ---------------------------------------------------------------- where the walls go

def blend_index(vertices, triangles, design):
    """per blend triangle (on no design surface): its box and area."""
    from blendfind import classify_triangles
    owner, _ = classify_triangles(vertices, triangles, [d['surface'] for d in design])
    b = np.flatnonzero(owner < 0)
    if not len(b):
        return np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0)
    p = vertices[triangles[b]]
    area = 0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
    return p.min(axis=1), p.max(axis=1), area


def crossing(c, ax, blo, bhi, blend):
    """blend area whose triangles straddle the plane x[ax] = c inside the box (blo, bhi)."""
    tlo, thi, area = blend
    if not len(area):
        return 0.0
    other = [i for i in range(3) if i != ax]
    inside = np.all((thi[:, other] >= blo[other]) & (tlo[:, other] <= bhi[other]), axis=1)
    return float(area[(tlo[:, ax] <= c) & (thi[:, ax] >= c) & inside].sum())


def best_cut(ax, a_, b_, blo, bhi, blend, n=41):
    """the position in [a_, b_] whose wall crosses the least blend area (ties: the middle), off round values."""
    cs = np.linspace(a_, b_, n)
    mid = (a_ + b_) / 2
    cost = [crossing(c, ax, blo, bhi, blend) + 1e-6 * abs(c - mid) for c in cs]
    return float(cs[int(np.argmin(cost))]) + WALL_SHIFT


def grid_away_from_blends(lo, hi, size, blend):
    n = np.maximum(1, np.ceil((hi - lo) / size).astype(int))
    edges = []
    for ax in range(3):
        step = (hi[ax] - lo[ax]) / n[ax]
        e = [lo[ax]]
        for k in range(1, n[ax]):
            ideal = lo[ax] + k * step
            e.append(best_cut(ax, ideal - 0.35 * step, ideal + 0.35 * step, lo, hi, blend))
        e.append(hi[ax])
        edges.append(e)
    return [(np.array([edges[0][i], edges[1][j], edges[2][k]]),
             np.array([edges[0][i + 1], edges[1][j + 1], edges[2][k + 1]]))
            for i in range(n[0]) for j in range(n[1]) for k in range(n[2])]


# ---------------------------------------------------------------- carving a unit

def box_solid(lo, hi):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    return BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo)), gp_Pnt(*map(float, hi))).Solid()


def carve_stock(boxes, design, tool_ids, inside, first, vertices, triangles):
    """a unit of several boxes: one stock (the boxes fused), split by the tools, cells kept as in carve_block."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    import sharp
    shape, how = blocks.fuse_all([box_solid(lo, hi) for lo, hi in boxes])
    if shape is None:
        return None, {'outcome': 'stock did not fuse'}
    stock = sharp.unify(shape)
    lo = np.min([b[0] for b in boxes], axis=0)
    hi = np.max([b[1] for b in boxes], axis=0)
    centre, reach = (lo + hi) / 2, 4 * float(np.linalg.norm(hi - lo)) + 1.0
    notes = {'tools': len(tool_ids), 'boxes': len(boxes)}
    cells = None
    for angle in (0.0, 0.7):
        tools = [geom.tool_face(design[k]['surface'], centre, reach,
                                turned_seam(design[k]['surface'], design[k]['seam'], angle) if angle else design[k]['seam'])
                 for k in tool_ids]
        sp = BRepAlgoAPI_Splitter()
        sp.SetArguments(fl.shape_list([stock]))
        sp.SetTools(fl.shape_list(tools))
        sp.SetNonDestructive(True)
        if blocks.SPLIT_FUZZY:
            sp.SetFuzzyValue(blocks.SPLIT_FUZZY)
        sp.Build()
        if not sp.IsDone():
            continue
        cells = fl.items(sp.Shape(), fl.TopAbs_SOLID)
        if len(cells) > 1 or len(tool_ids) < 2:
            break
    if not cells:
        return None, dict(notes, outcome='splitter failed')
    rng = np.random.default_rng(1)
    pts, own = [], []
    for k, c in enumerate(cells):
        ps, _ = sharp.cell_points(c, rng)
        pts += list(ps)
        own += [k] * len(ps)
    w = inside(np.array(pts)) if pts else np.zeros(0)
    n_in, n = np.zeros(len(cells)), np.zeros(len(cells))
    for k, wi in zip(own, w):
        n_in[k] += wi > 0.5
        n[k] += 1
    keep = [bool(n[k]) and n_in[k] / n[k] >= 0.5 for k in range(len(cells))]
    notes.update(cells=len(cells), kept=int(sum(keep)))
    if first is not None:
        near = np.all((vertices[triangles] >= lo - 3.0) & (vertices[triangles] <= hi + 3.0), axis=(1, 2))
        if near.any():
            keep, zn = sharp.zone_reclassify(cells, keep, design, vertices, triangles, first=first, inside=inside,
                                             zone_triangles=triangles[near])
            notes['zone_flipped'] = len(zn.get('flipped', []))
    if not any(keep):
        return None, dict(notes, outcome='no material')
    solid, _ = sharp.boundary_solid_oriented(cells, keep, drop_slivers=False)
    return blocks.clean_block(blocks.unify_checked(solid, notes), notes), dict(notes, outcome='ok')


def _sew(faces):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
    sew = BRepBuilderAPI_Sewing(1e-5)
    sew.SetNonManifoldMode(False)
    for f in faces:
        sew.Add(f)
    sew.Perform()
    return sew


def _face_points(face, n=4):
    """points inside a face (a UV grid kept where the face classifier says IN), for coincidence tests"""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools
    from OCP.BRepTopAdaptor import BRepTopAdaptor_FClass2d
    from OCP.gp import gp_Pnt2d
    from OCP.TopAbs import TopAbs_IN
    from OCP.TopoDS import TopoDS
    face = TopoDS.Face_s(face)          # faces from an edge-face map come back as TopoDS_Shape
    ad = BRepAdaptor_Surface(face)
    u0, u1, v0, v1 = BRepTools.UVBounds_s(face)
    cl = BRepTopAdaptor_FClass2d(face, 1e-7)
    pts = []
    for u in np.linspace(u0, u1, n + 2)[1:-1]:
        for v in np.linspace(v0, v1, n + 2)[1:-1]:
            if cl.Perform(gp_Pnt2d(u, v)) == TopAbs_IN:
                pts.append(fl.xyz(ad.Value(u, v)))
    return pts


def repair_unit(solid, notes, peel_rounds=60):
    """repair_unit_ with OpenCascade's exceptions caught (run C: ShapeFix_Shell raised 'Bnd_Box is void' on a unit
    with carved tori, and the worker died): the unit stays as carved"""
    try:
        return repair_unit_(solid, notes, peel_rounds)
    except Exception as e:      # noqa: BLE001 - any OCC failure: keep the unit as carved
        notes['repair'] = 'failed: %s: %s' % (type(e).__name__, str(e)[:120])
        return solid


def repair_unit_(solid, notes, peel_rounds=60):
    """a unit solid with open or loose shells. Two faults are seen at tight intersections:
    - a closed boundary split into two shells along a four-face edge (slide block): sewing all faces joins them;
    - a duplicate open sheet lying on faces of the closed boundary (Right magazine, a hole wall with tangent planes,
      69 small faces): faces touching a free edge are peeled round by round until the rest is closed, and every
      peeled face must lie on the kept faces (within 0.1 um), so a real hole is never eaten.
    Each closed shell is made a solid and ShapeFix'ed. Without peeling the volume must not change."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from OCP.ShapeFix import ShapeFix_Solid, ShapeFix_Shell
    from OCP.BRepLib import BRepLib
    from OCP.TopoDS import TopoDS, TopoDS_Compound
    from OCP.BRep import BRep_Builder
    c = fl.check(solid)
    if c['solids'] >= 1 and c['shells'] <= c['solids'] and c['valid']:
        return solid
    faces = fl.items(solid, fl.TopAbs_FACE)
    peeled = []
    sew = _sew(faces)
    for _ in range(peel_rounds):
        free = sew.NbFreeEdges()
        if free == 0:
            break
        sewn = sew.SewedShape()
        m = fl.edge_face_map(sewn)
        bad = []
        for i in range(1, free + 1):
            e = sew.FreeEdge(i)
            if m.Contains(e):
                for f in m.FindFromKey(e):
                    if not any(f.IsSame(b) for b in bad):
                        bad.append(f)
        if not bad:
            break
        peeled += bad
        faces = [f for f in fl.items(sewn, fl.TopAbs_FACE) if not any(f.IsSame(b) for b in bad)]
        if not faces:
            break
        sew = _sew(faces)
    free = sew.NbFreeEdges()
    if free or not faces:
        notes['repair'] = 'failed: %d free edges after peeling %d faces' % (free, len(peeled))
        return solid
    out = []
    for sh in fl.items(sew.SewedShape(), fl.TopAbs_SHELL):
        fix = ShapeFix_Shell(TopoDS.Shell_s(sh))
        fix.Perform()
        mk = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(fix.Shell()))
        if mk.IsDone():
            so = mk.Solid()
            BRepLib.OrientClosedSolid_s(so)
            sf = ShapeFix_Solid(so)
            sf.Perform()
            out.append(sf.Solid())
    if not out:
        notes['repair'] = 'failed: no solid from the sewn shells'
        return solid
    if len(out) == 1:
        fixed = out[0]
    else:
        b = BRep_Builder()
        fixed = TopoDS_Compound()
        b.MakeCompound(fixed)
        for o in out:
            b.Add(fixed, o)
    f1 = fl.check(fixed)
    if not (f1['valid'] and f1['solids'] >= 1):
        notes['repair'] = 'failed: sewn but not valid: %s' % f1
        return solid
    if peeled:
        pts = [p for f in peeled for p in _face_points(f)]
        off = float(fl.points_to_faces_exact(np.asarray(pts), fixed)[0].max()) if pts else 0.0
        if off > 1e-4:
            notes['repair'] = 'failed: peeled %d faces but they are not duplicates (%.4f mm off the rest)' % (len(peeled),
                                                                                                         off)
            return solid
        notes['repair'] = 'sewn; %d duplicate faces peeled (all within %.1e mm of kept faces); %d solid(s), volume %.3f' % (
            len(peeled), off, f1['solids'], f1['volume'])
        return fixed
    if abs(f1['volume'] - c['volume']) < 1e-3 * max(1.0, abs(c['volume'])):
        notes['repair'] = 'sewn into %d closed solid(s)' % f1['solids']
        return fixed
    notes['repair'] = 'failed: sewn but the volume changed: %s against %.3f' % (f1, c['volume'])
    return solid


def repair_kind(unit_notes):
    """how a unit came out, from its notes: 'as carved', 'sewn', 'peeled', 'not closed', or 'fuzzy re-carve kept' /
    'fuzzy re-carve failed'"""
    if unit_notes.get('fuzzy_recarve'):
        return 'fuzzy re-carve ' + ('kept' if unit_notes['fuzzy_recarve'].startswith('kept') else 'failed')
    rep = unit_notes.get('repair')
    if rep is None:
        return 'as carved'
    if rep.startswith('sewn;'):
        return 'peeled'
    return 'sewn' if rep.startswith('sewn into') else 'not closed'      # failures start with 'failed:'


def worker(state_path, u, out_step, plain=False):
    """one unit carved and repaired; `plain`: without the carved blends' surfaces from the start (the wave's retry for
    a unit whose worker died: killed over memory or crashed, as 017's unit 29 in run C2 at 8.4 GB)"""
    import pickle
    st = pickle.load(open(state_path, 'rb'))
    unit = st['units'][u]
    boxes = [st['boxes'][b] for b in unit]
    tools = sorted({t for b in unit for t in st['tools'][b]})
    if plain:
        tools = [k for k in tools if not (st['design'][k] or {}).get('_carved')]
    vertices, triangles = fl.read_stl(st['stl'])
    inside = fl.Inside(vertices, triangles)
    first = None
    if st.get('first'):
        first = fl.read_step(st['first'])
        parts = fl.items(first, fl.TopAbs_SOLID)
        first = parts[0] if len(parts) == 1 else first
    t0 = time.perf_counter()

    def carve(tool_ids=None):
        tool_ids = tools if tool_ids is None else tool_ids
        if len(boxes) == 1:
            return blocks.carve_block(boxes[0][0], boxes[0][1], st['design'], tool_ids, inside, first=first,
                                      vertices=vertices, triangles=triangles)
        return carve_stock(boxes, st['design'], tool_ids, inside, first, vertices, triangles)

    def failed(n):
        return n.get('outcome') not in ('ok', 'no material')
    solid, notes = carve()
    if plain:
        notes['plain'] = True
    if solid is None and failed(notes):
        # no solid because the carve failed (splitter, halves' or stock's fuse), not because the unit is empty: run C2
        # read such units as empty and lost a third of Right magazine rear. Again with a fuzzy splitter, then without
        # the carved blends' surfaces; still failing, the worker fails, so the wave knows
        tries = [notes.get('outcome')]
        blocks.SPLIT_FUZZY = 1e-5
        try:
            solid, n2 = carve()
        except Exception as e:      # noqa: BLE001
            solid, n2 = None, {'outcome': 'raised %s' % type(e).__name__}
        finally:
            blocks.SPLIT_FUZZY = 0.0
        tries.append('fuzzy: %s' % n2.get('outcome'))
        if solid is None and failed(n2):
            plain = [k for k in tools if not (st['design'][k] or {}).get('_carved')]
            if len(plain) < len(tools):
                try:
                    solid, n3 = carve(plain)
                except Exception as e:      # noqa: BLE001
                    solid, n3 = None, {'outcome': 'raised %s' % type(e).__name__}
                tries.append('without %d carved blends: %s' % (len(tools) - len(plain), n3.get('outcome')))
                if solid is not None or not failed(n3):
                    notes = dict(n3, carved_blends_left_out=len(tools) - len(plain))
            elif solid is not None or not failed(n2):
                notes = n2
        elif solid is not None or not failed(n2):
            notes = n2
        notes['carve_tries'] = tries
        if solid is None and failed(notes):
            notes['seconds'] = round(time.perf_counter() - t0, 1)
            json.dump(fl.jsonable(notes), open(out_step + '.json', 'w'), indent=1)
            sys.exit(3)
    if solid is not None:
        solid = repair_unit(solid, notes)
        rep = notes.get('repair')
        if rep is not None and not rep.startswith('sewn'):
            # the repair could not close it: carve again with a fuzzy splitter (1e-5), keep that if it closes
            blocks.SPLIT_FUZZY = 1e-5
            try:
                s2, n2 = carve()
                if s2 is not None:
                    s2 = repair_unit(s2, n2)
                    c2 = fl.check(s2)
                    if (n2.get('repair') is None or n2['repair'].startswith('sewn')) and c2['valid'] \
                            and c2['solids'] >= 1 and c2['shells'] <= c2['solids']:
                        solid = s2
                        notes['fuzzy_recarve'] = 'kept (%s)' % (n2.get('repair') or 'closed as carved')
                    else:
                        notes['fuzzy_recarve'] = 'not kept: %s' % (n2.get('repair') or c2)
                else:
                    notes['fuzzy_recarve'] = 'not kept: %s' % n2.get('outcome')
            except Exception as e:      # the unrepaired unit stays; assembly decides
                notes['fuzzy_recarve'] = 'error: %r' % (e,)
            finally:
                blocks.SPLIT_FUZZY = 0.0
    notes['seconds'] = round(time.perf_counter() - t0, 1)
    if solid is not None:
        fl.write_step(solid, out_step, 'unit')
    json.dump(fl.jsonable(notes), open(out_step + '.json', 'w'), indent=1)


# ---------------------------------------------------------------- walls between units

def shared_walls(boxes, unit_of):
    """(box a, box b, axis, coordinate, rectangle lo, rectangle hi) for boxes of different units that touch."""
    out = []
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if unit_of[i] == unit_of[j]:
                continue
            (alo, ahi), (blo, bhi) = boxes[i], boxes[j]
            for ax in range(3):
                for c, lower in ((ahi[ax], True), (alo[ax], False)):
                    if abs(c - (blo[ax] if lower else bhi[ax])) > 1e-9:
                        continue
                    other = [k for k in range(3) if k != ax]
                    rlo = np.maximum(alo, blo)
                    rhi = np.minimum(ahi, bhi)
                    if np.all(rhi[other] - rlo[other] > 1e-6):
                        rlo[ax] = rhi[ax] = c
                        out.append((i, j, ax, float(c), rlo, rhi))
    return out


def area_on_wall(solid, ax, c, rlo, rhi):
    """area of the solid's faces lying on the plane x[ax] = c inside the rectangle."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    total = 0.0
    slab_lo, slab_hi = rlo.copy(), rhi.copy()
    slab_lo[ax] -= 0.01
    slab_hi[ax] += 0.01
    slab = None
    for f in fl.items(solid, fl.TopAbs_FACE):
        ad = BRepAdaptor_Surface(f)
        if ad.GetType() != GeomAbs_Plane:
            continue
        pl = ad.Plane()
        nd, loc = pl.Axis().Direction(), pl.Location()
        n_ = (nd.X(), nd.Y(), nd.Z())
        c_ = (loc.X(), loc.Y(), loc.Z())
        if abs(abs(n_[ax]) - 1) > 1e-9 or abs(c_[ax] - c) > 1e-6:
            continue
        flo, fhi = blocks.face_box(f)
        other = [k for k in range(3) if k != ax]
        if np.all(flo[other] >= rlo[other] - 1e-7) and np.all(fhi[other] <= rhi[other] + 1e-7):
            total += fl.face_area(f)[0]
        elif np.all(fhi[other] >= rlo[other]) and np.all(flo[other] <= rhi[other]):
            slab = slab if slab is not None else box_solid(slab_lo, slab_hi)
            com = BRepAlgoAPI_Common()          # built once, non-destructive: the unit's own faces must not change
            com.SetArguments(fl.shape_list([f]))
            com.SetTools(fl.shape_list([slab]))
            com.SetNonDestructive(True)
            com.Build()
            if com.IsDone():
                total += sum(fl.face_area(g)[0] for g in fl.items(com.Shape(), fl.TopAbs_FACE))
    return total


def mismatched_walls(solids, boxes, units, unit_of):
    bad = []
    for i, j, ax, c, rlo, rhi in shared_walls(boxes, unit_of):
        ui, uj = unit_of[i], unit_of[j]
        si, sj = solids.get(ui), solids.get(uj)
        ai = area_on_wall(si, ax, c, rlo, rhi) if si is not None else 0.0
        aj = area_on_wall(sj, ax, c, rlo, rhi) if sj is not None else 0.0
        if abs(ai - aj) > AREA_TOL:
            bad.append((ui, uj, ax, c, ai, aj))
    return bad


# ---------------------------------------------------------------- the whole part

def carve_whole(design, faces, stl, lo, hi, margin, size, jobs, prefix, worker_gb=8.0, zone=True):
    import pickle
    import concurrent.futures as cf
    import batch
    import sharp
    t0 = time.perf_counter()
    batch.MEM_LIMIT = int(worker_gb * 2 ** 30)
    vertices, triangles = fl.read_stl(stl)
    blend = blend_index(vertices, triangles, design)
    boxes = grid_away_from_blends(lo - margin, hi + margin, size, blend)

    def tools_of(blo, bhi):
        return [k for k, d in enumerate(design) if passes_through(d['surface'], blo - 0.05, bhi + 0.05)]
    final_boxes, todo = [], [(blo, bhi, tools_of(blo, bhi)) for blo, bhi in boxes]
    while todo:
        blo, bhi, tl = todo.pop()
        ext = bhi - blo
        if len(tl) > MAX_TOOLS and ext.max() > 2 * MIN_SIZE:
            ax = int(np.argmax(ext))
            mid = best_cut(ax, blo[ax] + 0.3 * ext[ax], bhi[ax] - 0.3 * ext[ax], blo, bhi, blend)
            h1, l2 = bhi.copy(), blo.copy()
            h1[ax], l2[ax] = mid, mid
            todo += [(blo, h1, tools_of(blo, h1)), (l2, bhi, tools_of(l2, bhi))]
        else:
            final_boxes.append((blo, bhi, tl))
    boxes = [(blo, bhi) for blo, bhi, _ in final_boxes]
    tools = [tl for _, _, tl in final_boxes]
    crossings = [sum(crossing(b[1][ax], ax, *b, blend) for ax in range(3)) for b in boxes]
    fl.log('blocks: %d, walls away from blends (blend area on walls %.1f mm2 in all), surfaces per block max %d, '
           'median %d (of %d)' % (len(boxes), float(np.sum(crossings)), max(map(len, tools)),
                                  int(np.median(list(map(len, tools)))), len(design)))
    keys = ('surface', 'seam', 'faces', 'points', '_support', '_pts', '_hole', '_carved')
    base = {'design': [{k: d.get(k) for k in keys} for d in design], 'boxes': boxes, 'tools': tools, 'stl': stl}
    udir = prefix + '-units'
    os.makedirs(udir, exist_ok=True)
    notes = {'waves': []}
    units = [[k] for k in range(len(boxes))]

    def wave(tag, first_path=None):
        nonlocal units
        wn = {'wave': tag, 'rounds': []}
        solids, paths = {}, {}                  # unit -> solid, and the STEP file the worker wrote it to
        todo_units = list(range(len(units)))
        for rnd in range(ROUNDS + 1):
            state = prefix + '-units-%s%d.pkl' % (tag, rnd)
            pickle.dump(dict(base, units=units, first=first_path), open(state, 'wb'))
            tw = time.perf_counter()

            def build(u, plain=False):
                out = os.path.join(udir, '%s%d-u%d%s.step' % (tag, rnd, u, '-plain' if plain else ''))
                log = out + '-log.txt'
                open(log, 'w').close()
                cmd = [batch.PY, '-I', os.path.abspath(__file__), '--worker', state, str(u), out]
                code, secs, peak = batch.run(cmd + (['--plain'] if plain else []), log, 3000)
                return u, code, secs, peak, out
            failed = []
            repairs = {}                        # how each unit came out: as carved, sewn, peeled, fuzzy re-carve
            with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
                for u, code, secs, peak, out in ex.map(build, todo_units):
                    if str(code) != '0':
                        failed.append(u)
                        solids.pop(u, None)
                        paths.pop(u, None)
                    elif os.path.exists(out):
                        solids[u] = fl.read_step(out)
                        paths[u] = out
                    else:
                        solids.pop(u, None)     # no material in the unit
                        paths.pop(u, None)
                    try:
                        un = json.load(open(out + '.json'))
                        kind = repair_kind(un)
                        repairs[kind] = repairs.get(kind, 0) + 1
                        if kind != 'as carved':
                            repairs.setdefault('units', []).append([u, units[u], un.get('repair'),
                                                                    un.get('fuzzy_recarve')])
                    except (OSError, ValueError):
                        pass
            # a unit whose worker died (killed over memory, crashed, or gave up: exit 3) is carved once more without
            # the carved blends' surfaces, if it has any
            plain_retries = []
            carved_ids = {k for k, dd in enumerate(base['design']) if (dd or {}).get('_carved')}
            for u in list(failed):
                if not carved_ids & {t for b in units[u] for t in base['tools'][b]}:
                    continue
                u_, code, secs, peak, out = build(u, plain=True)
                plain_retries.append([u, str(code)])
                if str(code) == '0':
                    failed.remove(u)
                    if os.path.exists(out):
                        solids[u] = fl.read_step(out)
                        paths[u] = out
                    else:
                        solids.pop(u, None)
                        paths.pop(u, None)
            unit_of = {b: u for u, members in enumerate(units) for b in members}
            bad = mismatched_walls(solids, boxes, units, unit_of)
            rn = {'round': rnd, 'units': len(units), 'built': len(todo_units), 'failed': failed,
                  'mismatched_walls': len(bad), 'seconds': round(time.perf_counter() - tw, 1), 'repairs': repairs,
                  'plain_retries': plain_retries}
            wn['rounds'].append(rn)
            fl.log('%s wave, round %d: %d units built in %.1f s, %d failed, %d walls disagree%s; repairs %s' % (
                tag, rnd, len(todo_units), rn['seconds'], len(failed), len(bad),
                '' if not bad else ' (largest %.4f mm2)' % max(abs(b[4] - b[5]) for b in bad),
                {k: v for k, v in repairs.items() if k != 'units'}))
            if failed or not bad or rnd == ROUNDS:
                break
            # merge the units on both sides of every wall that disagrees
            parent = list(range(len(units)))

            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x
            for ui, uj, *_ in bad:
                a_, b_ = find(ui), find(uj)
                if a_ != b_:
                    parent[a_] = b_
            groups = {}
            for u in range(len(units)):
                groups.setdefault(find(u), []).append(u)
            new_units, new_solids, new_paths, todo_units = [], {}, {}, []
            for members in groups.values():
                if len(members) == 1:
                    u = members[0]
                    if u in solids:
                        new_solids[len(new_units)] = solids[u]
                        new_paths[len(new_units)] = paths[u]
                    new_units.append(units[u])
                else:
                    todo_units.append(len(new_units))
                    new_units.append(sorted(b for m in members for b in units[m]))
            units, solids, paths = new_units, new_solids, new_paths
        wn['units'] = len(units)
        notes['waves'].append(wn)
        if failed or not solids:
            wn['outcome'] = 'units failed: %s' % failed
            return None
        # the join runs in a process of its own: OpenCascade crashed natively once in it (slide block with carved
        # blends, not reproducible); a crash is retried once with the units in reverse order
        order = list(solids.keys())
        solid, how = None, None
        for attempt, seq in enumerate((order, order[::-1])):
            jstate = prefix + '-join-%s%d.pkl' % (tag, attempt)
            jout = prefix + '-join-%s%d.step' % (tag, attempt)
            pickle.dump({'files': [paths[u] for u in seq], 'unit_boxes': [[boxes[b] for b in units[u]] for u in seq],
                         'outer': (lo - margin, hi + margin)}, open(jstate, 'wb'))
            for f in (jout, jout + '.json'):
                if os.path.exists(f):
                    os.remove(f)
            code, secs, peak = batch.run([batch.PY, '-I', os.path.abspath(__file__), '--join', jstate, jout],
                                         jout + '-log.txt', 3000)
            jn = json.load(open(jout + '.json')) if os.path.exists(jout + '.json') else {}
            if str(code) == '0' and os.path.exists(jout):
                got = fl.read_step(jout)
                if got is not None and not got.IsNull() and fl.items(got, fl.TopAbs_SOLID):
                    solid = got
                    how = jn.get('how')
                    if jn.get('unify'):
                        wn['unify'] = jn['unify']
                    break
                jn = dict(jn, read_back='no solid in the joined file')   # slide block in run C: an empty join
            solid = None
            wn.setdefault('join_failures', []).append({'attempt': attempt, 'exit': str(code), 'notes': jn})
            fl.log('%s wave: join attempt %d failed (exit %s)' % (tag, attempt, code))
        if solid is None:
            wn['outcome'] = 'join failed: %s' % wn.get('join_failures')
            return None
        parts = order
        pieces = fl.items(solid, fl.TopAbs_SOLID)
        if len(pieces) > 1:
            vols = [fl.volume(s) for s in pieces]
            pieces = [s for s, v in zip(pieces, vols) if v >= max(1e-3, 1e-7 * max(vols))]
            if len(pieces) == 1:
                solid = pieces[0]
        elif len(pieces) == 1:
            solid = pieces[0]
        wn['fuse'] = how
        fl.log('%s wave: %d units fused (%s): %s' % (tag, len(parts), how, fl.check(solid)))
        return solid
    solid = wave('a')
    if solid is not None and zone:
        first_path = prefix + '-first.step'
        fl.write_step(solid, first_path, 'first')
        second = wave('z', first_path)
        if second is not None and fl.check(second)['valid']:
            solid = second
            notes['zone'] = True
        else:
            notes['zone'] = 'second wave failed: first wave kept'
    notes['carve_seconds'] = round(time.perf_counter() - t0, 1)
    return solid, notes


def join(state_path, out_step):
    """a wave's units joined into one solid, in a process of its own: sewn with every inner wall face dropped, the
    boolean fuse when sewing leaves free edges or an invalid shape, then the same-surface merge unless it breaks the
    shape. Writes <out_step> and <out_step>.json."""
    import pickle
    st = pickle.load(open(state_path, 'rb'))
    parts = [fl.read_step(f) for f in st['files']]
    lo, hi = st['outer']
    notes = {}
    shape, sn = assemble_units(parts, st['unit_boxes'], (lo, hi))
    how = 'sewn (%s)' % sn
    if shape is None or sn.get('free_edges') or not fl.check(shape)['valid']:
        fused, fhow = blocks.fuse_all(parts)
        if fused is not None and fl.check(fused)['valid']:
            shape, how = fused, fhow + '; sewing left %s free edges' % sn.get('free_edges')
        elif shape is None:
            json.dump({'how': 'fuse and sewing failed'}, open(out_step + '.json', 'w'))
            sys.exit(4)
    pieces = fl.items(shape, fl.TopAbs_SOLID)
    if len(pieces) > 1:
        # sewing closes every shell, but a sliver solid can sit inside another (slide block with carved blends: two
        # 0.022 mm3 pieces inside the body); fused, overlapping solids become one, separate bodies stay apart
        fused, fhow = blocks.fuse_all(pieces)
        n_fused = len(fl.items(fused, fl.TopAbs_SOLID)) if fused is not None else 0
        if fused is not None and 1 <= n_fused < len(pieces) and fl.check(fused)['valid']:
            how += '; %d solids fused into %d (%s)' % (len(pieces), n_fused, fhow)
            shape = fused
        else:
            how += '; %d solids, the fuse gave %d: kept as sewn' % (len(pieces), n_fused)
    solid = blocks.unify_checked(shape, notes)
    notes['how'] = how
    fl.write_step(solid, out_step, 'joined')
    json.dump(fl.jsonable(notes), open(out_step + '.json', 'w'), indent=1)


def assemble_units(solids, unit_boxes, outer, tols=(1e-5, 1e-4, 1e-3)):
    """blocks.assemble for units (a unit's walls lie on any of its boxes), every inner wall face dropped. Sewing
    tolerance raised while free edges remain: two units may split a shared edge differently, which 1e-5 leaves as a
    collinear slit (Right magazine, 3 free edges; closed at 1e-4). The smallest features are 0.05 mm and up."""
    shape, notes = None, {}
    for tol in tols:
        shape, notes = blocks.assemble(list(solids), [list(bxs) for bxs in unit_boxes], outer, tol, drop_all=True)
        notes['tolerance'] = tol
        if shape is not None and not notes.get('free_edges'):
            break
    return shape, notes


if __name__ == '__main__':
    if sys.argv[1] == '--worker':
        worker(sys.argv[2], int(sys.argv[3]), sys.argv[4], plain='--plain' in sys.argv[5:])
    elif sys.argv[1] == '--join':
        join(sys.argv[2], sys.argv[3])
