"""Whole-part carving in blocks: the same sharp solid as one carve of the whole part, at a fraction of the memory.

The stock box is cut into a grid of blocks (walls slightly off round values, so that no wall lies on a design
plane). Each block is split only by the design surfaces whose v0.5.16 faces or support points reach it (1 mm margin),
its cells are kept by the STL's winding number, and its material becomes a block solid. The blocks run in parallel
worker processes, each under the memory guard; the block solids are then fused into one solid and same-surface faces
merged. Carving cost grows fast with the number of cutting surfaces, so many small arrangements cost far less than
one large one.

Used by sharp.py when the config has "block_size" (mm); "block_jobs" sets the workers (default 4).
Worker entry: python -I blocks.py --worker <state.pkl> <k> <out.step>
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

WALL_SHIFT = 0.0137          # mm: block walls off round values
TOOLS = 'full'               # 'full': every surface through the block (exact partition of the whole carve);
#                              'local': only surfaces whose faces or STL points reach the block (fewer cells, but a
#                              surface the STL hides under a blend goes missing)


def face_box(f):
    from sharp import bbox
    lo, hi = bbox(f)
    return np.asarray(lo, float), np.asarray(hi, float)


def overlaps(a, b, pad=0.0):
    return bool(np.all(a[0] <= b[1] + pad) and np.all(b[0] <= a[1] + pad))


def passes_through(s, lo, hi, n=10):
    g = np.stack(np.meshgrid(*[np.linspace(lo[i], hi[i], n) for i in range(3)], indexing='ij'), -1).reshape(-1, 3)
    sd, _ = geom.natural_sd(s, g)
    step = float(np.max((hi - lo) / (n - 1)))
    return bool(sd.min() <= 0 <= sd.max() or np.abs(sd).min() <= step)


def tools_for(lo, hi, design, face_boxes, margin=1.0, on_boxes=None):
    """design surfaces that reach the block: a v0.5.16 face of theirs, a support point, or the box of all the STL
    vertices lying on the surface (v0.5.16 can draw part of a surface as facets or blends: the floor strip of the
    magazine slots) within `margin`; or a given surface with none of these (config) that passes through it."""
    out = []
    for k, d in enumerate(design):
        hit = any(overlaps(face_boxes[i], (lo, hi), margin) for i in d['faces'])
        if not hit and on_boxes is not None and on_boxes[k] is not None:
            hit = overlaps(on_boxes[k], (lo, hi), margin)
        if not hit:
            # a surface with no v0.5.16 face (facet plane, design-snap plane, config): the box its support points
            # span (they can sit only at its ends, as on a long chamfer strip)
            pts = d.get('_support')
            if pts is None:
                pts = d.get('_pts')
            if pts is not None and len(pts):
                hit = overlaps((pts.min(axis=0), pts.max(axis=0)), (lo, hi), margin)
        if not hit and not d['faces'] and not d['points']:
            hit = passes_through(d['surface'], lo - margin, hi + margin)
        if hit and passes_through(d['surface'], lo - margin, hi + margin):
            out.append(k)
    return out


def grid(lo, hi, size):
    n = np.maximum(1, np.ceil((hi - lo) / size).astype(int))
    edges = []
    for i in range(3):
        e = np.linspace(lo[i], hi[i], n[i] + 1)
        e[1:-1] += WALL_SHIFT
        edges.append(e)
    out = []
    for ix in range(n[0]):
        for iy in range(n[1]):
            for iz in range(n[2]):
                out.append((np.array([edges[0][ix], edges[1][iy], edges[2][iz]]),
                            np.array([edges[0][ix + 1], edges[1][iy + 1], edges[2][iz + 1]])))
    return out


def turned_seam(s, seam, angle):
    """the seam direction of a cylinder or cone turned about its axis (None: a perpendicular of the axis)."""
    if s['kind'] not in ('cylinder', 'cone'):
        return seam
    a = np.asarray(s['axis'], float)
    if seam is None:
        seam = np.cross(a, [1.0, 0, 0] if abs(a[0]) < 0.9 else [0, 1.0, 0])
    seam = np.asarray(seam, float)
    seam = seam - (seam @ a) * a
    seam /= np.linalg.norm(seam)
    return np.cos(angle) * seam + np.sin(angle) * np.cross(a, seam)


SPLIT_FUZZY = 0.0       # the splitter's fuzzy value; a unit the repair cannot close is carved again with 1e-5


def split_cells(lo, hi, design, tool_ids, angle=0.0):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    stock = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo)), gp_Pnt(*map(float, hi))).Solid()
    if not tool_ids:
        return [stock]
    centre = (lo + hi) / 2
    reach = 4 * float(np.linalg.norm(hi - lo)) + 1.0
    tools = [geom.tool_face(design[k]['surface'], centre, reach,
                            turned_seam(design[k]['surface'], design[k]['seam'], angle) if angle else design[k]['seam'])
             for k in tool_ids]
    sp = BRepAlgoAPI_Splitter()
    sp.SetArguments(fl.shape_list([stock]))
    sp.SetTools(fl.shape_list(tools))
    sp.SetNonDestructive(True)
    if SPLIT_FUZZY:
        sp.SetFuzzyValue(SPLIT_FUZZY)
    sp.Build()
    if not sp.IsDone():
        return None
    return fl.items(sp.Shape(), fl.TopAbs_SOLID)


def carve_block(lo, hi, design, tool_ids, inside, first=None, vertices=None, triangles=None, depth=0):
    """the material of one block as a solid (or compound), or None when the block holds none. With `first` (the
    whole part's first-pass solid), cells near blends are classified by the blend-zone pass (the sharp corner the
    blend rounds, not the STL's round).
    The splitter can fail silently (a cylinder tangent to a plane, depending on where the block's walls fall): the
    block comes back as one cell though surfaces cross it. Then the seams are turned, and failing that the block is
    carved as two halves."""
    import sharp
    notes = {'tools': len(tool_ids)}
    cells = split_cells(lo, hi, design, tool_ids)
    if cells is None:
        return None, dict(notes, outcome='splitter failed')
    if len(cells) == 1 and len(tool_ids) >= 2:
        retry = split_cells(lo, hi, design, tool_ids, angle=0.7)
        if retry is not None and len(retry) > 1:
            cells = retry
            notes['retry'] = 'seams turned'
        elif depth < 3:
            ax = int(np.argmax(hi - lo))
            mid = (lo[ax] + hi[ax]) / 2 + WALL_SHIFT * (depth + 2)
            h1, l2 = hi.copy(), lo.copy()
            h1[ax], l2[ax] = mid, mid
            halves = []
            for a_, b_ in ((lo, h1), (l2, hi)):
                tl = [k for k in tool_ids if passes_through(design[k]['surface'], a_ - 0.05, b_ + 0.05)]
                s_, n_ = carve_block(a_, b_, design, tl, inside, first, vertices, triangles, depth + 1)
                notes.setdefault('halves', []).append(n_)
                if s_ is not None:
                    halves.append(s_)
            notes['retry'] = 'carved as two halves'
            if not halves:
                return None, dict(notes, outcome='no material')
            shape, how = fuse_all(halves) if len(halves) > 1 else (halves[0], 'one half')
            if shape is None:
                return None, dict(notes, outcome='halves did not fuse')
            return sharp.unify(shape), dict(notes, outcome='ok', cells=sum(h.get('cells', 0) for h in notes['halves']))
    rng = np.random.default_rng(1)
    pts, own = [], []
    for k, c in enumerate(cells):
        ps, _ = sharp.cell_points(c, rng)
        for p in ps:
            pts.append(p)
            own.append(k)
    w = inside(np.array(pts)) if pts else np.zeros(0)
    n_in, n = np.zeros(len(cells)), np.zeros(len(cells))
    for k, wi in zip(own, w):
        n_in[k] += wi > 0.5
        n[k] += 1
    keep = [bool(n[k]) and n_in[k] / n[k] >= 0.5 for k in range(len(cells))]
    notes.update(cells=len(cells), kept=int(sum(keep)), unsampled=int(sum(n == 0)))
    if first is not None and vertices is not None:
        near = np.all((vertices[triangles] >= lo - 3.0) & (vertices[triangles] <= hi + 3.0), axis=(1, 2))
        if near.any():
            keep, zn = sharp.zone_reclassify(cells, keep, design, vertices, triangles, first=first, inside=inside,
                                             zone_triangles=triangles[near])
            notes['zone_flipped'] = len(zn.get('flipped', []))
    if not any(keep):
        return None, dict(notes, outcome='no material')
    solid, _ = sharp.boundary_solid_oriented(cells, keep, drop_slivers=False)
    solid = sharp.unify(solid)
    return clean_block(solid, notes), dict(notes, outcome='ok')


def clean_block(solid, notes):
    """drop void shells and solids under 0.001 mm3 (misclassified specks at tangencies); they stop the fuse."""
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound, TopoDS_Solid
    from OCP.BRepLib import BRepLib
    parts = fl.items(solid, fl.TopAbs_SOLID)
    keep, dropped = [], 0
    b = BRep_Builder()
    for s in parts:
        shells = fl.items(s, fl.TopAbs_SHELL)
        if len(shells) > 1:
            vols = []
            for sh in shells:
                one = TopoDS_Solid()
                b.MakeSolid(one)
                b.Add(one, sh)
                BRepLib.OrientClosedSolid_s(one)
                vols.append(abs(fl.volume(one)))
            big = max(vols)
            kept = [(sh, v) for sh, v in zip(shells, vols) if v == big or v >= 1e-3]
            kept_shells = [sh for sh, _ in kept]
            dropped += len(shells) - len(kept_shells)
            if len(kept_shells) < len(shells):
                # rebuilt with MakeSolid and oriented: a solid assembled shell by shell without that is written to
                # STEP as loose shells (slide block's merged unit read back with no solid)
                from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
                from OCP.TopoDS import TopoDS
                outer = max(kept, key=lambda p: p[1])[0]
                mk = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(outer))
                for sh in kept_shells:
                    if not sh.IsSame(outer):
                        mk.Add(TopoDS.Shell_s(sh))
                s2 = mk.Solid()
                BRepLib.OrientClosedSolid_s(s2)
                s = s2
        if fl.volume(s) >= 1e-3:
            keep.append(s)
        else:
            dropped += 1
    if dropped:
        notes['specks_dropped'] = dropped
    if len(keep) == 1:
        return keep[0]
    out = TopoDS_Compound()
    b.MakeCompound(out)
    for s in keep:
        b.Add(out, s)
    return out


def worker(state_path, k, out_step):
    import pickle
    st = pickle.load(open(state_path, 'rb'))
    lo, hi = st['blocks'][k]
    vertices, triangles = fl.read_stl(st['stl'])
    inside = fl.Inside(vertices, triangles)
    first = None
    if st.get('first'):
        first = fl.read_step(st['first'])
        parts = fl.items(first, fl.TopAbs_SOLID)
        first = parts[0] if len(parts) == 1 else first
    t0 = time.perf_counter()
    solid, notes = carve_block(lo, hi, st['design'], st['tools'][k], inside, first=first, vertices=vertices,
                               triangles=triangles)
    notes['seconds'] = round(time.perf_counter() - t0, 1)
    if solid is not None:
        fl.write_step(solid, out_step, 'block')
    json.dump(fl.jsonable(notes), open(out_step + '.json', 'w'), indent=1)


MAX_TOOLS = 45          # a block crossed by more surfaces is split in two along its longest side
MIN_SIZE = 4.0          # mm: not below this


def fuse_all(solids):
    """one shape from the block solids: a plain fuse, else fuzzy, else one at a time."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    # built once each (the two-shape constructor already builds) and non-destructive: OCC's default mode raises the
    # tolerances of its arguments, and the same solids go into the next attempt (performance session's splice finding)
    for fuzzy in (0.0, 1e-5, 1e-4):
        fuse = BRepAlgoAPI_Fuse()
        fuse.SetArguments(fl.shape_list(solids[:1]))
        fuse.SetTools(fl.shape_list(solids[1:]))
        if fuzzy:
            fuse.SetFuzzyValue(fuzzy)
        fuse.SetNonDestructive(True)
        fuse.SetRunParallel(True)
        fuse.Build()
        if fuse.IsDone():
            return fuse.Shape(), 'fused (fuzzy %g)' % fuzzy
    acc = solids[0]
    for s in solids[1:]:
        f = BRepAlgoAPI_Fuse()
        f.SetArguments(fl.shape_list([acc]))
        f.SetTools(fl.shape_list([s]))
        f.SetFuzzyValue(1e-5)
        f.SetNonDestructive(True)
        f.Build()
        if not f.IsDone():
            return None, 'fuse failed'
        acc = f.Shape()
    return acc, 'fused one at a time'


def unify_checked(shape, notes=None):
    """sharp.unify, unless it turns a valid shape invalid (slide block after sewing: 182 -> 173 faces, invalid);
    then the shape as it was"""
    import sharp
    from OCP.BRepCheck import BRepCheck_Analyzer
    u = sharp.unify(shape)
    if BRepCheck_Analyzer(u).IsValid() or not BRepCheck_Analyzer(shape).IsValid():
        return u
    if notes is not None:
        notes['unify'] = 'skipped: it made the shape invalid'
    return shape


def assemble(solids, bounds, outer, tol=1e-5, drop_all=False):
    """one solid from block solids without booleans: a face on a block's own wall (an inner wall) is dropped when the
    block on the other side has the matching face (same wall, same area and centre); everything else is sewn into
    shells. `bounds` are the blocks' boxes; `outer` the stock box (its walls are never inner)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound, TopoDS
    from OCP.BRepLib import BRepLib
    import sharp
    # a solid's bounds may be one box or a list of boxes (a unit of merged blocks: its walls lie on any of them)
    bounds = [b if isinstance(b, list) else [b] for b in bounds]
    walls = []          # (axis, coordinate) of inner walls
    for lo, hi in [bx for bs in bounds for bx in bs]:
        for ax in range(3):
            for c in (lo[ax], hi[ax]):
                if abs(c - outer[0][ax]) > 1e-6 and abs(c - outer[1][ax]) > 1e-6:
                    walls.append((ax, round(float(c), 6)))
    walls = set(walls)
    on_wall = {}        # (axis, coordinate) -> [(block, face, area, centre)]
    keep = []
    for k, (s, bxs) in enumerate(zip(solids, bounds)):
        for f in fl.items(s, fl.TopAbs_FACE):
            wall = None
            ad = BRepAdaptor_Surface(f)
            if ad.GetType() == GeomAbs_Plane:
                pln = ad.Plane()
                nd, loc = pln.Axis().Direction(), pln.Location()
                n_ = (nd.X(), nd.Y(), nd.Z())
                c_ = (loc.X(), loc.Y(), loc.Z())
                for ax in range(3):
                    if abs(abs(n_[ax]) - 1) < 1e-9:
                        key = (ax, round(float(c_[ax]), 6))
                        if key in walls and any(abs(c_[ax] - lo[ax]) < 1e-6 or abs(c_[ax] - hi[ax]) < 1e-6
                                                for lo, hi in bxs):
                            wall = key
            if wall is None:
                keep.append(f)
            elif not drop_all:
                a_, c_ = fl.face_area(f)
                on_wall.setdefault(wall, []).append((k, f, a_, np.asarray(c_)))
            # with drop_all (the walls checked to agree from both sides) an inner wall face is simply dropped
    dropped, unmatched = 0, 0
    for key, recs in on_wall.items():
        used = set()
        for i, (ki, fi, ai, ci) in enumerate(recs):
            if i in used:
                continue
            match = None
            for j in range(i + 1, len(recs)):
                kj, fj, aj, cj = recs[j]
                if j not in used and kj != ki and abs(ai - aj) <= 1e-6 + 1e-6 * ai and np.linalg.norm(ci - cj) < 1e-5:
                    match = j
                    break
            if match is None:
                keep.append(fi)
                unmatched += 1
            else:
                used.update((i, match))
                dropped += 2
        for i, (ki, fi, ai, ci) in enumerate(recs):
            pass
    sew = BRepBuilderAPI_Sewing(tol)
    for f in keep:
        sew.Add(f)
    sew.Perform()
    shells = fl.items(sew.SewedShape(), fl.TopAbs_SHELL)
    b = BRep_Builder()
    out = []
    for sh in shells:
        mk = BRepBuilderAPI_MakeSolid(TopoDS.Shell_s(sh))
        if not mk.IsDone():
            continue
        so = mk.Solid()
        BRepLib.OrientClosedSolid_s(so)
        out.append(so)
    notes = {'faces_dropped': dropped, 'wall_faces_unmatched': unmatched, 'shells': len(shells),
             'free_edges': int(sew.NbFreeEdges())}
    if not out:
        return None, notes
    if len(out) == 1:
        solid = out[0]
    else:
        solid = TopoDS_Compound()
        b.MakeCompound(solid)
        for so in out:
            b.Add(solid, so)
    return unify_checked(solid, notes), notes


def carve_whole(design, faces, stl, lo, hi, margin, size, jobs, prefix, worker_gb=8.0, zone=True):
    """the whole part's sharp solid from blocks carved in parallel; (solid, notes). With `zone`, a second wave
    reclassifies cells near blends against the first wave's fused solid."""
    import pickle
    import concurrent.futures as cf
    import batch
    import sharp
    t0 = time.perf_counter()
    batch.MEM_LIMIT = int(worker_gb * 2 ** 30)      # per block worker; the batch's own guard caps the whole stage
    blocks = grid(lo - margin, hi + margin, size)

    def tools_of(blo, bhi):
        return [k for k, d in enumerate(design) if passes_through(d['surface'], blo - 0.05, bhi + 0.05)]
    final, todo = [], [(blo, bhi, tools_of(blo, bhi)) for blo, bhi in blocks]
    while todo:
        blo, bhi, tl = todo.pop()
        ext = bhi - blo
        if len(tl) > MAX_TOOLS and ext.max() > 2 * MIN_SIZE:
            ax = int(np.argmax(ext))
            mid = (blo[ax] + bhi[ax]) / 2 + WALL_SHIFT
            h1, l2 = bhi.copy(), blo.copy()
            h1[ax], l2[ax] = mid, mid
            todo += [(blo, h1, tools_of(blo, h1)), (l2, bhi, tools_of(l2, bhi))]
        else:
            final.append((blo, bhi, tl))
    blocks = [(blo, bhi) for blo, bhi, _ in final]
    tools = [tl for _, _, tl in final]
    keys = ('surface', 'seam', 'faces', 'points', '_support', '_pts', '_hole')
    base = {'design': [{k: d.get(k) for k in keys} for d in design], 'blocks': blocks, 'tools': tools, 'stl': stl}
    fl.log('blocks: %d (from %.0f mm, split while more than %d surfaces cross one), surfaces per block max %d, '
           'median %d (of %d)' % (len(blocks), size, MAX_TOOLS, max(map(len, tools)),
                                  int(np.median(list(map(len, tools)))), len(design)))
    bdir = prefix + '-blocks'
    os.makedirs(bdir, exist_ok=True)
    notes = {'waves': []}
    replaced = set()          # blocks split in two after a failure: later waves run their halves instead

    def wave(tag, first_path=None):
        state = prefix + '-blocks-%s.pkl' % tag
        pickle.dump(dict(base, first=first_path), open(state, 'wb'))
        tw = time.perf_counter()

        def build(k):
            out = os.path.join(bdir, '%s%d.step' % (tag, k))
            for f in (out, out + '.json'):
                if os.path.exists(f):
                    os.remove(f)
            log = os.path.join(bdir, '%s%d-log.txt' % (tag, k))
            open(log, 'w').close()
            code, secs, peak = batch.run([batch.PY, '-I', os.path.abspath(__file__), '--worker', state, str(k), out],
                                         log, 3000)
            return k, code, secs, peak
        wn = {'wave': tag, 'blocks': []}
        solids = []
        pending = [k for k in range(len(blocks)) if k not in replaced]
        for rnd in range(3):
            failed = []
            with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
                for k, code, secs, peak in ex.map(build, pending):
                    out = os.path.join(bdir, '%s%d.step' % (tag, k))
                    bn = json.load(open(out + '.json')) if os.path.exists(out + '.json') else {}
                    bn.update(block=k, exit=code, wall_seconds=round(secs, 1), peak_gb=round(peak / 2 ** 30, 2),
                              round=rnd)
                    wn['blocks'].append(bn)
                    if str(code) != '0':
                        failed.append(k)
                    elif os.path.exists(out):
                        solids.append(fl.read_step(out))
            if not failed:
                break
            # a block that failed (memory, crash) is split in two along its longest side and run again
            pending = []
            for k in failed:
                replaced.add(k)
                blo, bhi = blocks[k]
                ax = int(np.argmax(bhi - blo))
                mid = (blo[ax] + bhi[ax]) / 2 + WALL_SHIFT * (rnd + 2)
                h1, l2 = bhi.copy(), blo.copy()
                h1[ax], l2[ax] = mid, mid
                for a_, b_ in ((blo, h1), (l2, bhi)):
                    blocks.append((a_, b_))
                    tools.append([j for j in tools[k] if passes_through(design[j]['surface'], a_ - 0.05, b_ + 0.05)])
                    pending.append(len(blocks) - 1)
            base['blocks'], base['tools'] = blocks, tools
            pickle.dump(dict(base, first=first_path), open(state, 'wb'))
            fl.log('%s wave: blocks %s failed; split into %d halves, round %d' % (tag, failed, len(pending), rnd + 2))
        else:
            wn['failed'] = failed
        wn['seconds'] = round(time.perf_counter() - tw, 1)
        wn['cells'] = int(sum(b.get('cells', 0) for b in wn['blocks']))
        wn['peak_gb'] = max([b['peak_gb'] for b in wn['blocks']] or [0])
        wn['zone_flipped'] = int(sum(b.get('zone_flipped', 0) for b in wn['blocks']))
        notes['waves'].append(wn)
        fl.log('%s wave: %d blocks in %.1f s, %d cells, largest block %d cells, peak %.2f GB per worker, %d cells '
               'flipped by the zone pass%s' % (
                   tag, len(blocks), wn['seconds'], wn['cells'], max([b.get('cells', 0) for b in wn['blocks']] or [0]),
                   wn['peak_gb'], wn['zone_flipped'], '' if not wn.get('failed') else '; FAILED blocks %s' % wn['failed']))
        if wn.get('failed') or not solids:
            return None
        t1 = time.perf_counter()
        shape, how = fuse_all(solids)
        if shape is None:
            wn['outcome'] = how
            return None
        solid = sharp.unify(shape)
        tiny = sum(fl.face_area(f)[0] < 1e-3 for f in fl.items(solid, fl.TopAbs_FACE))
        if tiny:
            from OCP.ShapeFix import ShapeFix_FixSmallFace
            x = ShapeFix_FixSmallFace()
            x.Init(solid)
            x.SetPrecision(1e-2)
            x.Perform()
            fixed = sharp.unify(x.FixShape())
            f0, f1 = fl.check(solid), fl.check(fixed)
            if f1['valid'] and f1['solids'] == f0['solids'] and abs(f1['volume'] - f0['volume']) < 1e-2:
                wn['specks_removed'] = int(tiny - sum(fl.face_area(f)[0] < 1e-3 for f in fl.items(fixed, fl.TopAbs_FACE)))
                solid = fixed
        parts = fl.items(solid, fl.TopAbs_SOLID)
        if len(parts) > 1:
            # stray slivers are dropped on the whole, not per block
            vols = [fl.volume(s) for s in parts]
            big = max(vols)
            parts = [s for s, v in zip(parts, vols) if v >= max(1e-3, 1e-7 * big)]
        if len(parts) == 1:
            solid = parts[0]
        elif parts:
            from OCP.BRep import BRep_Builder
            from OCP.TopoDS import TopoDS_Compound
            b_ = BRep_Builder()
            solid = TopoDS_Compound()
            b_.MakeCompound(solid)
            for s in parts:
                b_.Add(solid, s)
        wn['fuse'] = how
        wn['fuse_seconds'] = round(time.perf_counter() - t1, 1)
        fl.log('%s wave fused (%s) in %.1f s; specks removed %s: %s' % (tag, how, wn['fuse_seconds'],
                                                                         wn.get('specks_removed', 0), fl.check(solid)))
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
    notes['cells'] = notes['waves'][0].get('cells') if notes['waves'] else None
    notes['peak_gb'] = max([w.get('peak_gb', 0) for w in notes['waves']] or [0])
    return solid, notes


if __name__ == '__main__':
    if sys.argv[1] == '--worker':
        worker(sys.argv[2], int(sys.argv[3]), sys.argv[4])
