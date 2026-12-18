"""1a of the opt-in plan (release/v0.6.2-prep/FEATURE_OPT_IN_PLAN.md): the second pass. After a part's first pass
fails the STL check, each miss is sorted by its cause and turned into what a second pass should do differently:

- a blend OpenCascade refused, or built only in part: carve_blends.py carves it. Its cylinder, torus or plane joins the
  design list as "carved_blends", and features_skip_carved then leaves it out of OpenCascade's list;
- a blend OpenCascade built over an edge the STL has sharp: STL vertices on the corner line of two design surfaces, with
  the result off them (Right magazine's r 2 rim). The edge stays sharp: "features_keep_sharp" keeps OpenCascade from
  being asked for a pair whose two surfaces both hold such a point;
- any other miss, a missed STL vertex or a point of the result that lies off the STL: its blend patches become sheet
  regions. One box goes round each cluster of misses ("sheet_boxes"). The regions are cut with their own STL
  triangles, fitted (sheets_fit) or merged by grouping where they can be, and their pairs leave the blend list
  ("features_skip_boxes"). Hebel's corner, which needed a hand-placed box, is one. A box names every blend patch
  with a triangle centred in it, whole, so a box is kept only where each patch it names lies mostly in it (half its
  triangles centred within the box grown by LINK): a cluster on a chain of ordinary rounds that runs on past it (015's
  r 1 edges, 3,108 triangles) would make the whole chain a sheet (slide block: 5,743 faces). Its misses are recorded.

A point of the result off the STL near a carved blend (within 2 r of its surface, by its support) is the corner the
carve removes: the carve explains it too.

Misses with none of these causes are recorded as unexplained: thin features the carve lost, a cell voted wrong under
a design surface. The second pass cannot reach them.

usage: python -I second_pass.py <part run folder> <stl> <first config.json> <second config.json> [--prefix p]
writes the second config and <run folder>/second-pass.json (the misses, their causes, what was done)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import numpy as np
from scipy.spatial import cKDTree

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import frlib as fl  # noqa: E402
import geom  # noqa: E402

ACCEPT = 0.005          # mm: batch.py's ACCEPT_STL_TO_RESULT
ENCLOSED = 0.5          # share of a blend patch's triangles a sheet box must hold (centred within it grown by LINK)
ON = 0.005              # mm: an STL vertex this close to a surface lies on it
CORNER = 0.002          # mm: ... and this close to two design surfaces, on their corner line
LINK = 1.5              # mm: misses closer than this belong to one cluster
MARGIN = 0.5            # mm: a cluster's box grown by this
KEEP_SHARP_MOST = 200   # points of features_keep_sharp at most (a spread sample)


def surfaces_of(rows):
    return [{q: (np.asarray(v, float) if isinstance(v, list) else v) for q, v in r['surface'].items()} for r in rows]


def clusters(points, link=LINK):
    """index lists of points linked within `link` mm (single linkage)"""
    if not len(points):
        return []
    tree = cKDTree(points)
    pairs = tree.query_pairs(link, output_type='ndarray')
    parent = np.arange(len(points))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in pairs:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    groups = {}
    for i in range(len(points)):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def merged_boxes(boxes):
    """boxes [x0, x1, y0, y1, z0, z1] merged where they overlap"""
    boxes = [list(map(float, b)) for b in boxes]
    changed = True
    while changed:
        changed = False
        out = []
        for b in boxes:
            for o in out:
                if all(b[2 * k] <= o[2 * k + 1] and o[2 * k] <= b[2 * k + 1] for k in range(3)):
                    for k in range(3):
                        o[2 * k] = min(o[2 * k], b[2 * k])
                        o[2 * k + 1] = max(o[2 * k + 1], b[2 * k + 1])
                    changed = True
                    break
            else:
                out.append(list(b))
        boxes = out
    return boxes


def run_carve_blends(run_dir, stl, prefix, out, missed=None):
    """carve_blends.py on the first pass, in its own process: (surfaces carved, skipped). With `missed` (the STL
    vertex indices the first pass missed), also the blends the sharp solid has no edge for (carve_blends --no-edge)"""
    py = os.environ.get('FEATURE_PY') or sys.executable
    need = [os.path.join(run_dir, prefix + s) for s in ('-surfaces.json', '-blendfit.json', '-features.json',
                                                         '-steps.json', '-occ.step')]
    if not all(os.path.exists(p) for p in need):
        return [], ['carve_blends: the first pass has no blend stage output']
    extra = []
    if missed is not None:
        mpath = os.path.join(run_dir, 'second-missed.npy')
        np.save(mpath, np.asarray(missed, int))
        extra = ['--no-edge', mpath]
    code = subprocess.run([py, '-I', os.path.join(HERE, 'carve_blends.py'), run_dir, stl, out, '--prefix', prefix]
                          + extra, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    if code != 0 or not os.path.exists(out):
        return [], ['carve_blends exited %s' % code]
    d = json.load(open(out))
    return d.get('surfaces', []), d.get('skipped', [])


def main():
    args = sys.argv[1:]
    prefix = 'p'
    if '--prefix' in args:
        k = args.index('--prefix')
        prefix = args[k + 1]
        del args[k:k + 2]
    run_dir, stl, cfg1_path, cfg2_path = args[:4]
    t0 = time.perf_counter()
    cfg1 = json.load(open(cfg1_path)) if os.path.exists(cfg1_path) else {}
    report = {'run': run_dir, 'causes': {}, 'boxes': [], 'keep_sharp': 0, 'carved': 0, 'unexplained': []}
    result = os.path.join(run_dir, 'features.step')
    surf_path = os.path.join(run_dir, prefix + '-surfaces.json')
    if not os.path.exists(result) or not os.path.exists(surf_path):
        report['why'] = 'the first pass made no result to measure'
        json.dump(report, open(os.path.join(run_dir, 'second-pass.json'), 'w'), indent=1)
        print(report['why'])
        sys.exit(2)
    V, T = fl.read_stl(stl)
    shape = fl.read_step(result)
    rows = json.load(open(surf_path))
    surfs = surfaces_of(rows)
    # the misses: STL vertices off the result, and points of the result off the STL
    import checkpart
    dist, _ = checkpart.vertex_check(V, shape)
    missed = np.flatnonzero(dist > ACCEPT)
    sp, _, excess = fl.surface_misses(shape, V, T)
    over = np.asarray(sp, float)[np.asarray(excess) > 0] if len(sp) else np.zeros((0, 3))
    report['missed_vertices'] = int(len(missed))
    report['result_points_off_stl'] = int(len(over))
    fl.log('first pass: %d STL vertices off the result (max %.4f mm), %d points of the result off the STL' % (
        len(missed), float(dist.max()) if len(dist) else 0.0, len(over)))
    pts = V[missed]
    left = np.ones(len(pts), bool)
    over_left = np.ones(len(over), bool)
    # 1. refused blends: carve_blends carves them; misses on a carved surface are its
    carved_path = os.path.join(run_dir, 'second-carved.json')
    carved, skipped = run_carve_blends(run_dir, stl, prefix, carved_path,
                                       missed if cfg1.get('second_no_edge') else None) \
        if len(pts) or len(over) else ([], [])
    for c in carved:
        s = {q: (np.asarray(v, float) if isinstance(v, list) else v) for q, v in c['surface'].items()}
        sup = np.asarray(c.get('support', []), float).reshape(-1, 3)
        if not len(sup):
            continue
        lo, hi = sup.min(axis=0) - 1.0, sup.max(axis=0) + 1.0
        near = ((pts >= lo) & (pts <= hi)).all(axis=1)
        on = near & (geom.distance(s, pts) <= ON)
        left &= ~on
        # the result's corner the carve removes: within 2 r of the carved surface, by its support
        size = c.get('size')
        r = float(max(size)) if isinstance(size, list) else float(size or 0.0)
        if len(over) and r > 0:
            lo_r, hi_r = sup.min(axis=0) - max(1.0, r), sup.max(axis=0) + max(1.0, r)
            near_r = ((over >= lo_r) & (over <= hi_r)).all(axis=1)
            if near_r.any():
                on_r = np.zeros(len(over), bool)
                on_r[near_r] = geom.distance(s, over[near_r]) <= 2 * r + ON
                over_left &= ~on_r
    report['carved'] = len(carved)
    report['carved_no_edge'] = sum(1 for c in carved if c.get('no_edge'))
    report['causes']['refused blend (carved)'] = int((~left).sum())
    report['causes']['refused blend (carved): result corner points'] = int((~over_left).sum())
    over = over[over_left]
    if skipped:
        report['carve_skipped'] = skipped[:20]
    # 2. blends built over an edge the STL has sharp: the missed vertex sits on two design surfaces' corner line
    on_surface = np.zeros((len(pts), len(surfs)), bool)
    for k, s in enumerate(surfs):
        on_surface[:, k] = geom.distance(s, pts) <= CORNER
    corner = left & (on_surface.sum(axis=1) >= 2)
    sharp_pts = pts[corner]
    if len(sharp_pts) > KEEP_SHARP_MOST:
        sharp_pts = sharp_pts[np.linspace(0, len(sharp_pts) - 1, KEEP_SHARP_MOST).astype(int)]
    report['causes']['blend over a sharp STL edge (kept sharp)'] = int(corner.sum())
    report['keep_sharp'] = int(len(sharp_pts))
    left &= ~corner
    # 3. any other miss: a sheet region round each cluster, where it holds a blend patch
    rest = np.vstack([pts[left], over]) if len(over) else pts[left]
    boxes, unexplained, runs_on = [], [], []
    if len(rest):
        from blendfind import classify_triangles, components
        owner, _ = classify_triangles(V, T, surfs)
        centres = V[T].mean(axis=1)
        blend = np.flatnonzero(owner < 0)
        comps = [np.asarray(c, int) for c in components(T, blend)]
        comp_of = np.full(len(T), -1)
        for i, c in enumerate(comps):
            comp_of[c] = i
        cands = []
        for idx in clusters(rest):
            P = rest[idx]
            cands.append((np.ravel(np.column_stack([P.min(axis=0) - MARGIN, P.max(axis=0) + MARGIN])).tolist(), len(idx)))
        # overlapping boxes merged first (a merged box names what its parts name together)
        merged = []
        for box, n in cands:
            for m in merged:
                if all(box[2 * k] <= m[0][2 * k + 1] and m[0][2 * k] <= box[2 * k + 1] for k in range(3)):
                    m[0] = [min(m[0][j], box[j]) if j % 2 == 0 else max(m[0][j], box[j]) for j in range(6)]
                    m[1] += n
                    break
            else:
                merged.append([list(box), n])
        changed = True
        while changed:
            changed = False
            for a in range(len(merged)):
                for b in range(a + 1, len(merged)):
                    A, B = merged[a][0], merged[b][0]
                    if all(A[2 * k] <= B[2 * k + 1] and B[2 * k] <= A[2 * k + 1] for k in range(3)):
                        merged[a] = [[min(A[j], B[j]) if j % 2 == 0 else max(A[j], B[j]) for j in range(6)],
                                     merged[a][1] + merged[b][1]]
                        del merged[b]
                        changed = True
                        break
                if changed:
                    break
        for box, n in merged:
            lo, hi = np.array(box[0::2]), np.array(box[1::2])
            inside = np.flatnonzero(((centres[blend] >= lo) & (centres[blend] <= hi)).all(axis=1))
            named = sorted(set(int(comp_of[blend[t]]) for t in inside) - {-1})
            if not named:
                unexplained.append({'points': n, 'box': [round(x, 3) for x in box]})
                continue
            lo2, hi2 = lo - LINK, hi + LINK
            share = min(float(((centres[comps[i]] >= lo2) & (centres[comps[i]] <= hi2)).all(axis=1).mean())
                        for i in named)
            if share >= ENCLOSED:
                boxes.append(box)
            else:
                runs_on.append({'points': n, 'box': [round(x, 3) for x in box], 'patch_triangles': [
                    len(comps[i]) for i in named], 'share': round(share, 3)})
    report['causes']['other (sheet regions)'] = int(len(rest) - sum(u['points'] for u in unexplained)
                                                    - sum(u['points'] for u in runs_on))
    report['causes']['other, on a blend patch that runs on past them (left)'] = int(sum(u['points'] for u in runs_on))
    report['causes']['unexplained (no blend patch there)'] = int(sum(u['points'] for u in unexplained))
    report['runs_on'] = runs_on[:20]
    report['boxes'] = [[round(x, 3) for x in b] for b in boxes]
    report['unexplained'] = unexplained[:20]
    # the second config: the first one, with what each cause needs, and no third pass
    cfg2 = dict(cfg1, second_pass=False)
    if carved:
        cfg2['carved_blends'] = os.path.abspath(carved_path)
        cfg2['features_skip_carved'] = True
    if len(sharp_pts):
        cfg2['features_keep_sharp'] = np.round(sharp_pts, 5).tolist()
    if boxes:
        cfg2['sheets'] = True
        cfg2['sheet_boxes'] = list(cfg1.get('sheet_boxes') or []) + report['boxes']
        cfg2['features_skip_boxes'] = list(cfg1.get('features_skip_boxes') or []) + report['boxes']
    changed = bool(carved or len(sharp_pts) or boxes)
    report['changed'] = changed
    report['seconds'] = round(time.perf_counter() - t0, 1)
    json.dump(cfg2, open(cfg2_path, 'w'), indent=1)
    json.dump(fl.jsonable(report), open(os.path.join(run_dir, 'second-pass.json'), 'w'), indent=1)
    fl.log('second pass: %s; %d carved, %d points kept sharp, %d sheet boxes, %d unexplained clusters (%.1f s)' % (
        report['causes'], len(carved), len(sharp_pts), len(boxes), len(unexplained), report['seconds']))
    sys.exit(0 if changed else 3)


if __name__ == '__main__':
    main()
