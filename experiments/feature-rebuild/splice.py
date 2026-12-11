"""Per-region acceptance: keep the feature rebuild wherever it matches the STL and take v0.5.16's solid in boxes
around the places where it does not.

result = (features - boxes) + (v0.5.16 common boxes), fused with a small fuzzy value (the two solids' design surfaces
differ by about a micrometre where the box walls cut them); faces on one surface are merged afterwards.

usage: python -I splice.py <features.step> <v0.5.16 step> <stl> <out.step> [--report out.json]
       [--stl-tol 0.005] [--surface-tol 0.03] [--cell 1.5] [--pad 1.2]
"""
from __future__ import annotations

import json
import os
import sys
import time

import numpy as np
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Pnt

sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
import frlib as fl  # noqa: E402
from sharp import unify  # noqa: E402

FUZZY = 1e-3


ONCE = os.environ.get('FEATURE_SPLICE_ONCE', '1') != '0'   # each boolean built once (the two-shape constructor builds)


def _boolean(cls, a, b):
    """cls(a, b) with the fuzzy value. The two-shape constructor builds at once, so setting the fuzzy value after it
    and building again did the work twice; here it is built once (ONCE), else as before."""
    if not ONCE:
        op = cls(a, b)
        op.SetFuzzyValue(FUZZY)
        op.Build()
        return op
    op = cls()
    op.SetArguments(fl.shape_list([a]))
    op.SetTools(fl.shape_list([b]))
    op.SetFuzzyValue(FUZZY)
    op.Build()
    return op


def boxes_around(points, cell, pad):
    """connected clusters of points on a grid of `cell`, as padded boxes, overlapping boxes merged."""
    if not len(points):
        return []
    keys = np.floor(points / cell).astype(np.int64)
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
    for i in range(len(points)):
        groups.setdefault(find(inv[i]), []).append(i)
    boxes = [[points[g].min(axis=0) - pad, points[g].max(axis=0) + pad] for g in groups.values()]
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if np.all(a[0] <= b[1]) and np.all(b[0] <= a[1]):
                    boxes[i] = [np.minimum(a[0], b[0]), np.maximum(a[1], b[1])]
                    del boxes[j]
                    merged = True
                    break
            if merged:
                break
    return boxes


def misses(shape, vertices, triangles, stl_tol, surface_tol):
    d, _ = fl.points_to_faces_exact(vertices, shape)
    bad_v = vertices[d > stl_tol]
    pts, dr, excess = fl.surface_misses(shape, vertices, triangles, stl_tol)
    bad_r = pts[excess > surface_tol]
    return d, dr, bad_v, bad_r


def merge_boxes(boxes):
    boxes = [[np.asarray(lo, float), np.asarray(hi, float)] for lo, hi in boxes]
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if np.all(a[0] <= b[1]) and np.all(b[0] <= a[1]):
                    boxes[i] = [np.minimum(a[0], b[0]), np.maximum(a[1], b[1])]
                    del boxes[j]
                    merged = True
                    break
            if merged:
                break
    return boxes


def disagreement_boxes(feat_solids, v516_solids, boxes, pad, min_thickness=0.02):
    """grow the miss boxes to whole regions where the two solids disagree: each blob of (v0.5.16 - features) or
    (features - v0.5.16) thicker than `min_thickness` (2 x volume / area) that reaches a miss box adds its own box.
    The misses mark only STL vertices, so a box around them can stop short of the missing material."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from sharp import bbox
    out = list(boxes)
    added = 0

    def touches(lo, hi):
        return any(np.all(lo <= b[1] + pad) and np.all(b[0] - pad <= hi) for b in boxes)
    for A_, B_ in ((v516_solids, feat_solids), (feat_solids, v516_solids)):
        for a_ in A_:
            for b_ in B_:
                cut = _boolean(BRepAlgoAPI_Cut, a_, b_)
                if not cut.IsDone():
                    continue
                for blob in fl.items(cut.Shape(), fl.TopAbs_SOLID):
                    v = fl.volume(blob)
                    g = GProp_GProps()
                    BRepGProp.SurfaceProperties_s(blob, g)
                    area = g.Mass()
                    if area <= 0 or 2 * v / area < min_thickness:
                        continue
                    lo, hi = bbox(blob)
                    if touches(lo, hi):
                        out.append([lo - pad, hi + pad])
                        added += 1
    return merge_boxes(out), added


def splice_bodies(feat_solids, v516_solids, boxes, grow):
    """body by body: each feature body takes the boxes that reach it and v0.5.16's body that overlaps it most.
    While a v0.5.16 piece floats free of the body (the box stops short of what the rebuild lacks: the misses mark
    only STL vertices), the body's boxes grow by `grow`. Returns (result, boxes used, outcome)."""
    from sharp import bbox
    refs = [(r, bbox(r)) for r in v516_solids]
    results, used = [], []
    for body in feat_solids:
        blo, bhi = bbox(body)
        mine = [(lo, hi) for lo, hi in boxes if np.all(lo <= bhi + 1e-6) and np.all(blo <= hi + 1e-6)]

        def overlap(r):
            lo, hi = np.maximum(blo, r[1][0]), np.minimum(bhi, r[1][1])
            return float(np.prod(np.clip(hi - lo, 0, None)))
        ref = max(refs, key=overlap)[0]
        if not mine:
            results.append(body)
            continue
        got = []
        for attempt in range(5):
            shape, pieces = body, []
            for lo, hi in mine:
                box = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo)), gp_Pnt(*map(float, hi))).Solid()
                cut = _boolean(BRepAlgoAPI_Cut, shape, box)
                if not cut.IsDone():
                    return None, used, 'cut failed'
                shape = cut.Shape()
                com = _boolean(BRepAlgoAPI_Common, ref, box)
                if com.IsDone():
                    pieces.append(com.Shape())
            fuse = BRepAlgoAPI_Fuse()
            fuse.SetArguments(fl.shape_list([shape]))
            fuse.SetTools(fl.shape_list(pieces))
            fuse.SetFuzzyValue(FUZZY)
            fuse.SetRunParallel(True)
            fuse.Build()
            if not fuse.IsDone():
                return None, used, 'fuse failed'
            merged = unify(fuse.Shape())
            if not fl.check(merged)['valid']:
                # the merge of same-surface faces can leave the solid invalid (borderline, it varies run to run):
                # ShapeFix, else keep the fused solid unmerged
                from OCP.ShapeFix import ShapeFix_Shape
                sf = ShapeFix_Shape(merged)
                sf.Perform()
                if fl.check(sf.Shape())['valid']:
                    merged = sf.Shape()
                elif fl.check(fuse.Shape())['valid']:
                    merged = fuse.Shape()
            got = fl.items(merged, fl.TopAbs_SOLID)
            if len(got) == 1:
                break
            fl.log('  attempt %d: %d solids; boxes grown by %.2f' % (attempt + 1, len(got), grow))
            mine = [(np.asarray(lo) - grow, np.asarray(hi) + grow) for lo, hi in mine]
        if len(got) != 1:
            return None, used, 'a body came out as %d solids' % len(got)
        used += mine
        results.append(got[0])
    if len(results) == 1:
        return results[0], used, 'spliced'
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    bld = BRep_Builder()
    out = TopoDS_Compound()
    bld.MakeCompound(out)
    for r in results:
        bld.Add(out, r)
    return out, used, 'spliced'


def main():
    args = sys.argv[1:]
    opts = {'--report': None, '--stl-tol': '0.005', '--surface-tol': '0.02', '--cell': '1.0', '--pad': '1.0',
            '--rounds': '4', '--boxes': None}
    for k in list(opts):
        if k in args:
            i = args.index(k)
            opts[k] = args[i + 1]
            del args[i:i + 2]
    feat_step, v516_step, stl, out = args[:4]
    stl_tol, surface_tol = float(opts['--stl-tol']), float(opts['--surface-tol'])
    cell, pad = float(opts['--cell']), float(opts['--pad'])
    t0 = time.perf_counter()
    report = {}

    def finish(outcome, code=None):
        report['outcome'] = outcome
        report['seconds'] = time.perf_counter() - t0
        if opts['--report']:
            json.dump(fl.jsonable(report), open(opts['--report'], 'w'), indent=1)
        if code:
            sys.exit(code)
    vertices, triangles = fl.read_stl(stl)
    feat_shape = fl.read_step(feat_step)
    feat_solids = fl.items(feat_shape, fl.TopAbs_SOLID)
    v516_solids = fl.items(fl.read_step(v516_step), fl.TopAbs_SOLID)
    feat = feat_solids[0] if len(feat_solids) == 1 else feat_shape
    d, dr, bad_v, bad_r = misses(feat, vertices, triangles, stl_tol, surface_tol)
    report['stl_tol'], report['surface_excess'] = stl_tol, surface_tol
    bad = np.vstack([bad_v, bad_r]) if len(bad_r) else bad_v
    boxes = boxes_around(bad, cell, pad)
    if opts['--boxes']:
        # given boxes (the lettering's regions): v0.5.16 is kept there whatever the misses say
        given = [[np.asarray(lo, float), np.asarray(hi, float)] for lo, hi in json.load(open(opts['--boxes']))]
        boxes = merge_boxes(given + boxes)
        report['boxes_given'] = len(given)
    report.update({'stl_vertices_missed': int(len(bad_v)), 'surface_points_missed': int(len(bad_r)),
                   'boxes_first': [[b[0].round(4).tolist(), b[1].round(4).tolist()] for b in boxes]})
    fl.log('missed: %d STL vertices, %d surface points -> %d boxes' % (len(bad_v), len(bad_r), len(boxes)))
    if not boxes:
        fl.write_step(feat, out, 'part')
        finish('nothing to splice')
        return
    boxes, added = disagreement_boxes(feat_solids, v516_solids, boxes, pad)
    fl.log('disagreement blobs reaching the misses: %d -> %d boxes' % (added, len(boxes)))
    result = None
    for rnd in range(int(opts['--rounds'])):
        # splice, measure again, and add boxes around what is still missed (the rebuild can lack material next to
        # a box that the STL's vertices did not mark)
        result, used, outcome = splice_bodies(feat_solids, v516_solids, boxes, pad)
        report['boxes'] = [[np.round(lo, 4).tolist(), np.round(hi, 4).tolist()] for lo, hi in used]
        if result is None:
            finish(outcome, 3)
        facts = fl.check(result)
        report['result'] = facts
        fl.log('round %d: %s' % (rnd + 1, facts))
        if facts['solids'] != len(feat_solids) or not facts['valid']:
            finish('invalid or body count changed', 3)
        _, _, bv, br = misses(result, vertices, triangles, stl_tol, surface_tol)
        left = np.vstack([bv, br]) if len(br) else bv
        report['rounds'] = rnd + 1
        report['still_missed'] = [int(len(bv)), int(len(br))]
        if not len(left):
            break
        fl.log('  still missed: %d STL vertices, %d surface points' % (len(bv), len(br)))
        boxes = merge_boxes(used + boxes_around(left, cell, pad))
    fl.write_step(result, out, 'part')
    finish('spliced')


if __name__ == '__main__':
    main()
