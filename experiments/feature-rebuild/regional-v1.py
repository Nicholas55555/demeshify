"""Universal prototype: rebuild only the regions where v0.5.16 left facets or blends, one region at a time, on top of
v0.5.16's own solid.

Per part:
1. design surfaces as in sharp.py (v0.5.16's faces snapped, facet planes, strips, design-snap planes, config);
2. regions: connected groups of v0.5.16 faces that lie on no design surface (facets, blends, slivers), each in a
   padded box (overlapping boxes merged);
3. per region, in order of size:
   - carve the box with only the design surfaces whose faces or support points reach it; keep cells by the STL
     (winding number) and the blend-zone pass on the region's own triangles;
   - fit the region's blends (blendfit.py), pick features (features_auto.py, with the part's extras), add them with
     OpenCascade (refillet.py) on the region alone, where a failure costs only this region;
   - splice the region into the current solid: (solid - box) + region, fuzzy 1 um;
   - check inside the box: STL vertices within 5 um, the region's faces within chord sag of the STL, valid, as many
     bodies, fewer faces. A region that fails keeps v0.5.16's faces.
4. write the files post.py expects (p-sharp.step: v0.5.16 with the accepted regions sharp; p-occ.step: with their
   blends; p-surfaces.json, p-features.json, p-steps.json) and run post.py (analytic rewrite, bicubic refit, blend
   list, face list, STL check).

Memory stays small: a region is cut by the handful of surfaces that meet it, not by all of the part's.

usage: python -I regional.py <v0.5.16 step> <stl> <out folder> [config.json] [--extras extras.json] [--name part]
       [--pad 1.0] [--max-tools 60] [--only-region k]
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import frlib as fl  # noqa: E402
import geom  # noqa: E402
import sharp  # noqa: E402
from batch import PY, run  # noqa: E402
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse, BRepAlgoAPI_Splitter  # noqa: E402
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID  # noqa: E402

FUZZY = 1e-3
STL_TOL = 0.005


def face_box(f):
    lo, hi = sharp.bbox(f)
    return np.asarray(lo, float), np.asarray(hi, float)


def overlaps(a, b, pad=0.0):
    return bool(np.all(a[0] <= b[1] + pad) and np.all(b[0] <= a[1] + pad))


def merge_boxes(boxes):
    """boxes as [lo, hi, members]; overlapping boxes merge."""
    boxes = [[np.asarray(lo, float), np.asarray(hi, float), list(m)] for lo, hi, m in boxes]
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                if overlaps(boxes[i][:2], boxes[j][:2]):
                    boxes[i] = [np.minimum(boxes[i][0], boxes[j][0]), np.maximum(boxes[i][1], boxes[j][1]),
                                boxes[i][2] + boxes[j][2]]
                    del boxes[j]
                    merged = True
                    break
            if merged:
                break
    return boxes


def find_regions(shape, design, pad):
    """connected groups of faces on no design surface, as padded boxes (merged when they overlap)."""
    faces = fl.items(shape, TopAbs_FACE)
    fmap = fl.mapped(shape, TopAbs_FACE)
    assert all(fmap.FindKey(i + 1).IsSame(faces[i]) for i in range(len(faces))), 'face order'
    on_design = {i for d in design for i in d['faces']}
    free = set(range(len(faces))) - on_design
    parent = {i: i for i in free}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    e2f = fl.edge_face_map(shape)
    for k in range(1, e2f.Extent() + 1):
        fs = [fmap.FindIndex(f) - 1 for f in fl.list_items(e2f.FindFromIndex(k))]
        fs = [i for i in fs if i in free]
        for a, b in zip(fs, fs[1:]):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb
    groups = {}
    for i in free:
        groups.setdefault(find(i), []).append(i)
    boxes = []
    for g in groups.values():
        los, his = zip(*[face_box(faces[i]) for i in g])
        boxes.append([np.min(los, axis=0) - pad, np.max(his, axis=0) + pad, sorted(g)])
    return faces, merge_boxes(boxes)


def passes_through(s, lo, hi, n=10):
    """the surface comes within one grid step of the box's sample points, or has points on both sides of it."""
    g = np.stack(np.meshgrid(*[np.linspace(lo[i], hi[i], n) for i in range(3)], indexing='ij'), -1).reshape(-1, 3)
    sd, _ = geom.natural_sd(s, g)
    step = float(np.max((hi - lo) / (n - 1)))
    return bool(sd.min() <= 0 <= sd.max() or np.abs(sd).min() <= step)


def tools_for(lo, hi, design, faces):
    """the design surfaces that are in the box: one of their v0.5.16 faces reaches it, or one of their support points
    lies in it; a given surface with neither (config) when it passes through the box."""
    out = []
    for k, d in enumerate(design):
        hit = any(overlaps(face_box(faces[i]), (lo, hi), 0.05) for i in d['faces'])
        if not hit:
            pts = d.get('_support')
            if pts is None:
                pts = d.get('_pts')
            if pts is not None and len(pts):
                hit = bool(np.any(np.all((pts >= lo - 0.05) & (pts <= hi + 0.05), axis=1)))
        if not hit and not d['faces'] and not d['points']:
            hit = passes_through(d['surface'], lo, hi)
        if hit:
            out.append(k)
    return out


def carve_box(lo, hi, design, tool_ids, inside, vertices, triangles, zone=True):
    stock = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo)), gp_Pnt(*map(float, hi))).Solid()
    centre = (lo + hi) / 2
    reach = 4 * float(np.linalg.norm(hi - lo)) + 1.0
    sub = [design[k] for k in tool_ids]
    tools = [geom.tool_face(d['surface'], centre, reach, d['seam']) for d in sub]
    sp = BRepAlgoAPI_Splitter()
    sp.SetArguments(fl.shape_list([stock]))
    sp.SetTools(fl.shape_list(tools))
    sp.SetNonDestructive(True)
    sp.Build()
    if not sp.IsDone():
        return None, {'outcome': 'splitter failed'}
    cells = fl.items(sp.Shape(), TopAbs_SOLID)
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
    notes = {'cells': len(cells), 'kept': int(sum(keep))}
    if zone and any(keep):
        # the zone pass on the region's own triangles only
        near = np.all((vertices[triangles] >= lo - 0.5) & (vertices[triangles] <= hi + 0.5), axis=(1, 2))
        if near.any():
            keep, zn = sharp.zone_reclassify(cells, keep, sub, vertices, triangles[near])
            notes['zone_flipped'] = len(zn.get('flipped', []))
    if not any(keep):
        return None, dict(notes, outcome='no material kept')
    solid, _ = sharp.boundary_solid_oriented(cells, keep)
    merged = sharp.unify(solid)
    facts = fl.check(merged)
    notes['sharp'] = facts
    if not facts['valid']:
        return None, dict(notes, outcome='region sharp solid invalid')
    return merged, notes


def put_in(current, region, lo, hi):
    """(current - box) + region, fuzzy fused; repaired or left unmerged if the merge leaves it invalid."""
    box = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo)), gp_Pnt(*map(float, hi))).Solid()
    cut = BRepAlgoAPI_Cut(current, box)
    cut.SetFuzzyValue(FUZZY)
    cut.Build()
    if not cut.IsDone():
        return None
    fuse = BRepAlgoAPI_Fuse()
    fuse.SetArguments(fl.shape_list([cut.Shape()]))
    fuse.SetTools(fl.shape_list([region]))
    fuse.SetFuzzyValue(FUZZY)
    fuse.Build()
    if not fuse.IsDone():
        return None
    merged = sharp.unify(fuse.Shape())
    if not fl.check(merged)['valid']:
        from OCP.ShapeFix import ShapeFix_Shape
        sf = ShapeFix_Shape(merged)
        sf.Perform()
        if fl.check(sf.Shape())['valid']:
            merged = sf.Shape()
        elif fl.check(fuse.Shape())['valid']:
            merged = fuse.Shape()
    solids = fl.items(merged, TopAbs_SOLID)
    return solids[0] if len(solids) == 1 else merged


def near_faces(shape, lo, hi, pad=0.3):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    b = BRep_Builder()
    comp = TopoDS_Compound()
    b.MakeCompound(comp)
    n = 0
    for f in fl.items(shape, TopAbs_FACE):
        if overlaps(face_box(f), (lo, hi), pad):
            b.Add(comp, f)
            n += 1
    return comp, n


def check_region(new, lo, hi, vertices, triangles):
    """STL vertices inside the box against the new solid, and the new faces there against the STL."""
    inner = np.all((vertices >= lo + 1e-3) & (vertices <= hi - 1e-3), axis=1)
    comp, n = near_faces(new, lo, hi)
    if not n:
        return {'stl_max': None, 'surface_over': None}
    d = fl.points_to_faces_exact(vertices[inner], comp)[0] if inner.any() else np.zeros(0)
    p, _, exc = fl.surface_misses(comp, vertices, triangles, STL_TOL)
    p, exc = np.asarray(p), np.asarray(exc)
    # only points inside the box count (faces reaching out of it are v0.5.16's there); same rule as checkpart.py:
    # any point beyond 5 um plus the chord sag
    inside_box = np.all((p >= lo - 1e-3) & (p <= hi + 1e-3), axis=1) if len(p) else np.zeros(0, bool)
    over = int(np.sum(exc[inside_box] > 0)) if len(p) else 0
    return {'stl_max': float(d.max()) if len(d) else 0.0, 'stl_vertices': int(inner.sum()), 'surface_over': over,
            'surface_max_excess': float(exc[inside_box].max()) if len(p) and inside_box.any() else 0.0}


def main():
    args = sys.argv[1:]
    opts = {'--extras': None, '--name': 'part', '--pad': '1.0', '--max-tools': '60', '--only-region': None}
    for k in list(opts):
        if k in args:
            i = args.index(k)
            opts[k] = args[i + 1]
            del args[i:i + 2]
    step, stl, out = args[:3]
    config = json.load(open(args[3])) if len(args) > 3 else {}
    os.makedirs(out, exist_ok=True)
    rdir = os.path.join(out, 'regions')
    os.makedirs(rdir, exist_ok=True)
    t0 = time.perf_counter()
    shape = fl.read_step(step)
    v516_solids = len(fl.items(shape, TopAbs_SOLID))
    vertices, triangles = fl.read_stl(stl)
    design, _, _, _ = sharp.design_surfaces(shape, vertices, triangles, config)
    fl.log('design surfaces: %d' % len(design))
    surf_json = os.path.join(out, 'p-surfaces.json')
    json.dump(fl.jsonable([{k: v for k, v in d.items() if not k.startswith('_')} for d in design]),
              open(surf_json, 'w'), indent=1)
    faces, boxes = find_regions(shape, design, float(opts['--pad']))
    boxes.sort(key=lambda b: -len(b[2]))
    fl.log('regions: %d boxes over %d free faces of %d (%.1f s)' % (
        len(boxes), sum(len(b[2]) for b in boxes), len(faces), time.perf_counter() - t0))
    inside = fl.Inside(vertices, triangles)
    extras = opts['--extras'] or '-'
    current, sharp_whole = shape, shape
    report, all_feats, all_steps = [], [], []
    for k, (lo, hi, members) in enumerate(boxes):
        if opts['--only-region'] is not None and k != int(opts['--only-region']):
            continue
        tr = time.perf_counter()
        rec = {'region': k, 'box': [lo.round(4).tolist(), hi.round(4).tolist()], 'free_faces': len(members)}
        tool_ids = tools_for(lo, hi, design, faces)
        rec['tools'] = len(tool_ids)
        if len(tool_ids) > int(opts['--max-tools']):
            rec['outcome'] = 'too many surfaces in the region (%d)' % len(tool_ids)
            report.append(rec)
            fl.log('region %d: %s' % (k, rec['outcome']))
            continue
        region, notes = carve_box(lo, hi, design, tool_ids, inside, vertices, triangles)
        rec.update(notes)
        if region is None:
            report.append(rec)
            fl.log('region %d: %s' % (k, rec.get('outcome')))
            continue
        pre = os.path.join(rdir, 'r%d' % k)
        fl.write_step(region, pre + '-sharp.step', 'region')
        log = pre + '-log.txt'
        open(log, 'w').close()
        run([PY, '-I', os.path.join(HERE, 'blendfit.py'), pre + '-sharp.step', stl, surf_json, pre + '-blendfit.json'],
            log, 900)
        fit = pre + '-blendfit.json' if os.path.exists(pre + '-blendfit.json') else '-'
        run([PY, '-I', os.path.join(HERE, 'features_auto.py'), step, surf_json, fit, pre + '-features.json', extras,
             opts['--name']], log, 300)
        occ = region
        steps = []
        if os.path.exists(pre + '-features.json'):
            run([PY, '-I', os.path.join(HERE, 'refillet.py'), pre + '-sharp.step', surf_json, pre + '-features.json', pre],
                log, 600)
            if os.path.exists(pre + '-occ.step'):
                occ = fl.read_step(pre + '-occ.step')
                steps = json.load(open(pre + '-steps.json')).get('features', [])
        rec['blends'] = [{'id': s['id'], 'type': s['type'], 'size': s.get('radius') or s.get('distances'),
                          'edges': len(s.get('edges', [])), 'outcome': s['outcome'][:80]}
                         for s in steps if not str(s['outcome']).startswith('no edges')]
        new = put_in(current, occ, lo, hi)
        if new is None:
            rec['outcome'] = 'splice failed'
            report.append(rec)
            fl.log('region %d: splice failed' % k)
            continue
        facts = fl.check(new)
        chk = check_region(new, lo, hi, vertices, triangles)
        before = fl.check(current)['faces']
        rec.update(result=facts, check=chk, faces_before=before)
        ok = (facts['valid'] and facts['solids'] == v516_solids and chk['stl_max'] is not None
              and chk['stl_max'] <= STL_TOL and chk['surface_over'] == 0 and facts['faces'] < before)
        rec['outcome'] = 'accepted' if ok else 'kept v0.5.16'
        if ok:
            current = new
            sw = put_in(sharp_whole, region, lo, hi)
            sharp_whole = sw if sw is not None else sharp_whole
            feats = json.load(open(pre + '-features.json')).get('features', []) if os.path.exists(
                pre + '-features.json') else []
            for f in feats:
                f = dict(f)
                f['id'] = 'r%d-%s' % (k, f['id'])
                all_feats.append(f)
            for s in steps:
                s = dict(s)
                s['id'] = 'r%d-%s' % (k, s['id'])
                all_steps.append(s)
        rec['seconds'] = round(time.perf_counter() - tr, 1)
        report.append(rec)
        fl.log('region %d (%d free faces, %d tools, %s cells): %s; faces %d -> %d; STL max %s um, surface over %s '
               '(%.1f s)' % (k, len(members), len(tool_ids), notes.get('cells'), rec['outcome'], before,
                             facts['faces'], None if chk['stl_max'] is None else round(1000 * chk['stl_max'], 1),
                             chk['surface_over'], rec['seconds']))
    json.dump(fl.jsonable({'regions': report, 'seconds': time.perf_counter() - t0}),
              open(os.path.join(out, 'regions.json'), 'w'), indent=1)
    p = os.path.join(out, 'p')
    fl.write_step(sharp_whole, p + '-sharp.step', opts['--name'])
    fl.write_step(current, p + '-occ.step', opts['--name'])
    json.dump(fl.jsonable({'features': all_feats}), open(p + '-features.json', 'w'), indent=1)
    json.dump(fl.jsonable({'features': all_steps, 'final': fl.check(current)}), open(p + '-steps.json', 'w'), indent=1)
    acc = sum(1 for r in report if r.get('outcome') == 'accepted')
    fl.log('regions accepted %d of %d; faces %d -> %d (%.1f s)' % (
        acc, len(report), len(faces), fl.check(current)['faces'], time.perf_counter() - t0))


if __name__ == '__main__':
    main()
