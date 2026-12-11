"""Block carving with long-lived workers (prototype for blocks.py; the same block solids, fused in the same order).

blocks.py starts one process per block and wave. Each start costs the Python start, the imports, reading the STL,
building the inside test and, in the second wave, reading the whole first-wave solid and meshing it finely for every
block: 4.5 to 9 s per block, which on the rollout's parts is more than the carving itself (Hebel: 14 s of carving in
113 s of worker time). Here:

1. `jobs` workers each carve block after block (`blocks.py --serve`): every worker takes the next block nobody has
   taken (a claim file made with O_EXCL), the blocks crossed by the most surfaces first, so the heavy blocks start in
   fresh workers. The STL, the inside test and the first-wave solid are read once per worker, and the fine mesh and
   the surface signs of the first-wave solid are worked out once per worker instead of once per block (the same
   arrays: the same function of the same shape). A worker leaves after a block once its memory has grown by
   RECYCLE_GB, and the blocks left are taken by the others or by a new worker.
2. In the second wave, a block that no blend triangle comes near (the triangles carve_block hands the zone pass:
   all three corners within 3 mm of the block, lying on no design surface) gets exactly its first-wave result:
   zone_reclassify returns the first wave's classification unchanged there, so the worker would carve the same cells
   and write the same solid. Its first-wave files are copied instead.

The fuse reads the block solids in the order blocks.py does (the round's list of blocks), so it gets the same input.
A block whose worker was stopped (memory guard, crash) counts as failed, as a block whose process failed does now.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time

import numpy as np

RECYCLE_GB = 2.0          # a worker whose committed memory has grown by this much since its set-up takes no more blocks


def no_blend_near(blocks, design, vertices, triangles):
    """per block: True when carve_block's zone pass would find no blend triangle (so the second wave changes
    nothing there). The same test as carve_block + sharp.zone_reclassify: triangles with all corners within 3 mm of
    the block; blendfind.classify_triangles decides each triangle on its own, so it is worked out once for all."""
    from blendfind import classify_triangles
    owner, _ = classify_triangles(vertices, triangles, [d['surface'] for d in design])
    blend = owner < 0
    corners = vertices[triangles]
    out = []
    for lo, hi in blocks:
        near = np.all((corners >= lo - 3.0) & (corners <= hi + 3.0), axis=(1, 2))
        out.append(not bool((near & blend).any()))
    return out


def _private_bytes():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import batch
    return batch.private_bytes(os.getpid())


class _FirstCache:
    """What the zone pass works out from the first-wave solid alone, once per worker instead of once per block: its
    fine mesh (fl.tessellate cleans the shape's mesh before and after, so every call meshes it afresh to the same
    arrays), the distance locator over that mesh (fl.points_to_mesh builds a new one on every call), and the surface
    signs (sharp.surface_signs). Blocks after the first get exactly what the first block got."""

    def __init__(self, fl, sharp, first):
        self.first = first
        self.tess, self.signs, self.locators = {}, {}, {}
        self._tessellate, self._signs, self._points_to_mesh = fl.tessellate, sharp.surface_signs, fl.points_to_mesh
        self._locator = fl.MeshLocator
        fl.tessellate = self.tessellate
        fl.points_to_mesh = self.points_to_mesh
        sharp.surface_signs = self.surface_signs

    def tessellate(self, shape, *args, **kwargs):
        if shape is not self.first:
            return self._tessellate(shape, *args, **kwargs)
        key = (args, tuple(sorted(kwargs.items())))
        if key not in self.tess:
            p, t, owner = self._tessellate(shape, *args, **kwargs)
            for a in (p, t, owner):
                if isinstance(a, np.ndarray):
                    a.flags.writeable = False       # handed to every block as they are: none may change them
            self.tess[key] = (p, t, owner)
        return self.tess[key]

    def points_to_mesh(self, points, vertices, faces):
        for key, (p, t, _owner) in self.tess.items():
            if vertices is p and faces is t:
                if key not in self.locators:
                    self.locators[key] = self._locator(vertices, faces)
                d, tid, _ = self.locators[key].query(points)
                return d, tid
        return self._points_to_mesh(points, vertices, faces)

    def surface_signs(self, solid, design):
        if solid is not self.first:
            return self._signs(solid, design)
        key = id(design)
        if key not in self.signs:
            self.signs[key] = (design, self._signs(solid, design))
        return dict(self.signs[key][1])


def serve(state_path, claims, order_path, bdir, tag):
    """a worker: carve the blocks of `order` that nobody has taken yet, one after another."""
    import pickle
    import blocks
    import frlib as fl
    import sharp
    st = pickle.load(open(state_path, 'rb'))
    vertices, triangles = fl.read_stl(st['stl'])
    inside = fl.Inside(vertices, triangles)
    first = None
    if st.get('first'):
        first = fl.read_step(st['first'])
        parts = fl.items(first, fl.TopAbs_SOLID)
        first = parts[0] if len(parts) == 1 else first
        _FirstCache(fl, sharp, first)
    order = json.load(open(order_path))
    base = _private_bytes()
    for k in order:
        try:
            os.close(os.open(os.path.join(claims, str(k)), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            continue
        out = os.path.join(bdir, '%s%d.step' % (tag, k))
        t0 = time.perf_counter()
        lo, hi = st['blocks'][k]
        solid, notes = blocks.carve_block(lo, hi, st['design'], st['tools'][k], inside, first=first, vertices=vertices,
                                          triangles=triangles)
        notes['seconds'] = round(time.perf_counter() - t0, 1)
        if solid is not None:
            fl.write_step(solid, out, 'block')
        notes['worker'] = os.getpid()
        json.dump(fl.jsonable(notes), open(out + '.json', 'w'), indent=1)
        if _private_bytes() - base > RECYCLE_GB * 2 ** 30:
            return                                   # the blocks left go to the other workers or a fresh one


def run_round(tag, state, pending, bdir, jobs, tools, rnd, reuse=()):
    """the blocks of one round of a wave; [(k, code, seconds, peak)] in the order of `pending` (as blocks.py's
    ex.map(build, pending) gives them). `reuse`: second-wave blocks that take their first-wave files."""
    import concurrent.futures as cf
    import batch
    for k in pending:
        for f in ('%s%d.step' % (tag, k), '%s%d.step.json' % (tag, k)):
            if os.path.exists(os.path.join(bdir, f)):
                os.remove(os.path.join(bdir, f))
    reused = set()
    for k in reuse:
        a = os.path.join(bdir, 'a%d.step' % k)
        if not os.path.exists(a + '.json'):
            continue
        z = os.path.join(bdir, '%s%d.step' % (tag, k))
        if os.path.exists(a):
            shutil.copyfile(a, z)
        notes = json.load(open(a + '.json'))
        notes['reused_from_first_wave'] = True
        json.dump(notes, open(z + '.json', 'w'), indent=1)
        reused.add(k)
    todo = [k for k in pending if k not in reused]
    claims = os.path.join(bdir, '%s-claims-%d' % (tag, rnd))
    if os.path.isdir(claims):
        shutil.rmtree(claims)
    os.makedirs(claims)
    order = sorted(todo, key=lambda k: (-len(tools[k]), k))
    order_path = claims + '.json'
    json.dump(order, open(order_path, 'w'))
    peaks, codes, batch_no = {}, {}, 0
    here = os.path.dirname(os.path.abspath(__file__))
    while True:
        left = [k for k in order if not os.path.exists(os.path.join(claims, str(k)))]
        if not left:
            break
        n = min(jobs, len(left))

        def one(i):
            log = os.path.join(bdir, '%s-worker-%d-%d-%d-log.txt' % (tag, rnd, batch_no, i))
            open(log, 'w').close()
            code, secs, peak = batch.run([batch.PY, '-I', os.path.join(here, 'blocks.py'), '--serve', state, claims,
                                          order_path, bdir, tag], log, 3000 + 3000 * len(left) // n)
            return i, code, peak
        with cf.ThreadPoolExecutor(max_workers=n) as ex:
            for i, code, peak in ex.map(one, range(n)):
                codes[(batch_no, i)] = code
                peaks[(batch_no, i)] = peak
        batch_no += 1
    out = []
    for k in pending:
        js = os.path.join(bdir, '%s%d.step.json' % (tag, k))
        if os.path.exists(js):
            notes = json.load(open(js))
            out.append((k, 0, float(notes.get('seconds', 0.0)), max(peaks.values() or [0])))
        else:
            out.append((k, 'worker stopped', 0.0, max(peaks.values() or [0])))
    shutil.rmtree(claims, ignore_errors=True)
    if os.path.exists(order_path):
        os.remove(order_path)
    return out
