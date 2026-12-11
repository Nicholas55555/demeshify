"""Faster STL-surface route for 0.6.1, same results: what does not change is not worked out again.

usage: python -I make_prototype.py <engine folder> <new folder> [step ...] [--native <_native.dll>]
       steps (default: tiers, place, outline, lock; also: winding, native-winding, metrics, pipe-uv)
Copies the engine (flatface/ and its top-level modules) and changes flatface/rebuild_patches.py:
- tiers: when the first tier (rolling-ball fillets drawn as one face) finds none, the tier after it asks for exactly
  the same groups, planes, named blends and candidates; it now uses the ones the first tier worked out (nothing has
  touched them) instead of working them out again. name_blends is the costly part.
- place: _place remembers, for one drawing, where each vertex went and which flat faces it missed, keyed by
  everything that decides that (its place, pinned or frozen, its feature size, and the planes of the flat faces on
  it in the order they are taken). A vertex whose key comes again, in the next attempt or round, is put there
  without working it out.
- outline: _plan works out every patch's outline in every attempt. _outline_reused keeps them for one drawing,
  keyed by everything an outline reads (see its docstring), and hands one back, with today's region numbers, when
  the key comes again. Only outlines next to a rolling-ball fillet are worked out every time.
- lock: the input mesh does not change during a rebuild, but trimesh hashes its arrays each time it hands out a
  cached property (80,000 times on Right magazine). rebuild_kernel.unchanging holds trimesh's own cache lock around
  _build and around the helper's build_on_mesh, so the cached values are handed out without the check.
- winding: rebuild_kernel.winding_number (the repair route's inside or outside test) works out its points side by
  side, as many as the kernel's thread setting allows; each point exactly as before.
With FLATFACE_CHECK_REUSE=1 in the environment, every reused result is worked out again and compared; a difference
stops the rebuild (for tests; it is as slow as before).
"""
import os
import shutil
import sys

EDITS = {
    'tiers': [
        ("""    problems = []
    # Each tier is what the one before it built before it could do more: if a tier fails outright, the solid is the
""",
         """    problems = []
    prepared = None                                   # what a tier worked out before it found it had nothing to draw
    # Each tier is what the one before it built before it could do more: if a tier fails outright, the solid is the
"""),
        ("""        checkpoint()
        found_pipes = 0
        try:
            groups = _face_normals_and_groups(mesh, Options(max_triangles=10**9, max_faces=10**9))[0] if with_flats else []
            if with_ends:                             # also the flat regions whose outline touches itself at a vertex
                groups = groups + _more_flat_groups(mesh, groups, table)
            planes = _regularise(mesh, groups)
            named, search_failed = [], None
            if with_blends:
                try:
                    named = name_blends(mesh, found, across, groups, max_deviation)
                except Exception as exc:              # the search is an extra: without it the solid is what recognition alone gives
                    search_failed = str(exc) or type(exc).__name__
            strays = []                               # what cylinders and cones took in of the triangles beside them
            candidates = _candidates(found, across, named, mesh if with_blends else None, with_blends,
                                     groups if with_ends else None, max_deviation, strays) if with_curved else []
            if pipes:
                candidates, found_pipes = find_pipes(candidates, mesh, across,
                                                     {id(surface) for surface in list(found['cylinders']) + list(found['revolved'])})
                if not found_pipes:
                    continue                          # nothing to draw so: the tier as before
""",
         """        checkpoint()
        found_pipes = 0
        try:
            setup = (with_flats, with_curved, with_blends, with_ends)
            if prepared is not None and prepared[0] == setup:
                # The tier before found no rolling-ball fillets and stopped before drawing anything: it asked for the
                # same as this one, and what it worked out is untouched. It is used again rather than worked out twice.
                groups, planes, named, search_failed, strays, candidates = prepared[1]
            else:
                groups = _face_normals_and_groups(mesh, Options(max_triangles=10**9, max_faces=10**9))[0] if with_flats else []
                if with_ends:                         # also the flat regions whose outline touches itself at a vertex
                    groups = groups + _more_flat_groups(mesh, groups, table)
                planes = _regularise(mesh, groups)
                named, search_failed = [], None
                if with_blends:
                    try:
                        named = name_blends(mesh, found, across, groups, max_deviation)
                    except Exception as exc:          # the search is an extra: without it the solid is what recognition alone gives
                        search_failed = str(exc) or type(exc).__name__
                strays = []                           # what cylinders and cones took in of the triangles beside them
                candidates = _candidates(found, across, named, mesh if with_blends else None, with_blends,
                                         groups if with_ends else None, max_deviation, strays) if with_curved else []
            prepared = None
            if pipes:
                ready = (groups, planes, named, search_failed, strays, candidates)
                candidates, found_pipes = find_pipes(candidates, mesh, across,
                                                     {id(surface) for surface in list(found['cylinders']) + list(found['revolved'])})
                if not found_pipes:
                    prepared = (setup, ready)         # find_pipes found nothing and changed nothing
                    continue                          # nothing to draw so: the tier as before
"""),
    ],
    'place': [
        ("""        self.unspared = set()                          # patches that gave those back: there, the small flat faces give up triangles
""",
         """        self.unspared = set()                          # patches that gave those back: there, the small flat faces give up triangles
        self.placed = {}                               # for _place: what a vertex came to, by everything that decides it
"""),
        ("""def _place(original, flats, users, size, frozen, pinned):
    \"\"\"Move rim vertices onto the planes they belong to, larger faces first.

    `users` maps a vertex to the flat regions with it on their outline. `pinned` vertices already
    have their place (a corner of a cylinder or cone). Returns (points, missed) where `missed`
    lists (flat, vertex) for every vertex that is not on that flat's plane.
    \"\"\"
    points = original.copy()
    for vertex, position in pinned.items():
        points[vertex] = position
    missed = []
    for vertex, ids in users.items():
        ids = sorted(ids, key=lambda index: -flats[index].area)
        point = points[vertex]
        rows = np.asarray([flats[index].normal for index in ids])
""",
         """def _place(original, flats, users, size, frozen, pinned, memo=None):
    \"\"\"Move rim vertices onto the planes they belong to, larger faces first.

    `users` maps a vertex to the flat regions with it on their outline. `pinned` vertices already
    have their place (a corner of a cylinder or cone). Returns (points, missed) where `missed`
    lists (flat, vertex) for every vertex that is not on that flat's plane.

    `memo`, a dictionary kept for one drawing, holds what each vertex came to, keyed by everything that decides it:
    its place before the move, whether it is pinned or frozen, its feature size, and the planes of the flat faces on
    it in the order they are taken. A vertex whose key is there again goes where it went then.
    \"\"\"
    points = original.copy()
    for vertex, position in pinned.items():
        points[vertex] = position
    missed = []
    for vertex, ids in users.items():
        ids = sorted(ids, key=lambda index: -flats[index].area)
        point = points[vertex]
        key = None
        if memo is not None:
            key = (vertex, point.tobytes(), vertex in pinned, bool(frozen[vertex]), float(size[vertex]),
                   tuple((flats[index].normal.tobytes(), flats[index].origin.tobytes()) for index in ids))
            known = memo.get(key)
            if known is not None and not _CHECK_REUSE:
                placed, misses = known
                if placed is not None:
                    points[vertex] = placed
                missed.extend((ids[position], vertex) for position in misses)
                continue
        moved = False
        rows = np.asarray([flats[index].normal for index in ids])
"""),
        ("""                if np.linalg.norm(shared) <= limit and np.abs(rows @ shared - wanted).max() <= EXACT_MM:
                    move = shared
            points[vertex] = point + move
        for index, gap in zip(ids, np.abs(rows @ move - wanted)):
            if gap > EXACT_MM:
                missed.append((index, vertex))
    return points, missed
""",
         """                if np.linalg.norm(shared) <= limit and np.abs(rows @ shared - wanted).max() <= EXACT_MM:
                    move = shared
            points[vertex] = point + move
            moved = True
        misses = [position for position, gap in enumerate(np.abs(rows @ move - wanted)) if gap > EXACT_MM]
        missed.extend((ids[position], vertex) for position in misses)
        if key is not None:
            entry = (points[vertex].copy() if moved else None, misses)
            if _CHECK_REUSE and key in memo:
                _same_reused(memo[key], entry, 'a vertex place')
            memo[key] = entry
    return points, missed


def _same_reused(kept, fresh, what):
    \"\"\"FLATFACE_CHECK_REUSE: a reused result must be the one worked out again, bit for bit.\"\"\"
    if repr(kept) != repr(fresh) or any(
            isinstance(a, np.ndarray) and a.tobytes() != b.tobytes() for a, b in zip(kept, fresh)):
        import sys
        message = f'reused {what} differs from the one worked out again: {kept!r} != {fresh!r}'
        sys.stderr.write('FLATFACE_CHECK_REUSE: ' + message[:2000] + '\\n')   # a tier that fails falls back quietly
        raise AssertionError(message)
"""),
        ("""        points, missed = _place(original, flats, users, size, state.frozen, pinned)
""",
         """        points, missed = _place(original, flats, users, size, state.frozen, pinned, state.placed)
"""),
        ("""_DEBUG_REJECTED = None""",
         """_CHECK_REUSE = os.environ.get('FLATFACE_CHECK_REUSE') == '1'   # tests: work out every reused result again and compare
_DEBUG_REJECTED = None"""),
        ("""import math
from collections import Counter, defaultdict
""",
         """import math
import os
from collections import Counter, defaultdict
"""),
    ],
    'outline': [
        ("""        self.placed = {}                               # for _place: what a vertex came to, by everything that decides it
""",
         """        self.placed = {}                               # for _place: what a vertex came to, by everything that decides it
        self.outlined = {}                             # for _outline_reused: outlines by everything they read
"""),
        ("""                outlines[number] = _outline(candidates[number], mesh, original, owner, flats, table, others,
                                            not state.slanted or number in state.plain,
                                            state.ends and number not in state.blunt, state.crossing,
                                            state.may_be_whole(number), state.may_be_whole(number) and number in state.loose,
                                            dict(state.meshed.get(number, {})), number not in state.thick)
""",
         """                outlines[number] = _outline_reused(state.outlined, candidates[number], mesh, original, owner, flats,
                                                   table, others, not state.slanted or number in state.plain,
                                                   state.ends and number not in state.blunt, state.crossing,
                                                   state.may_be_whole(number),
                                                   state.may_be_whole(number) and number in state.loose,
                                                   dict(state.meshed.get(number, {})), number not in state.thick)
"""),
        ("""def _pipe_outline(candidate, loops, owner, flats, table, others, whole, loose=False):
""",
         """def _surface_key(surface):
    \"\"\"What an outline reads of a surface, as plain values: its kind, axis, point, radius and numbers.\"\"\"
    return (type(surface).__name__, getattr(surface, 'kind', None),
            np.asarray(surface.axis, dtype=float).tobytes(), np.asarray(surface.point, dtype=float).tobytes(),
            getattr(surface, 'radius', None), tuple(getattr(surface, 'numbers', ()) or ()))


def _outline_key(memo, candidate, mesh, owner, flats, table, others, switches):
    \"\"\"The key _outline_reused keeps an outline under, and the regions' numbers now: (key, slots, numbers), or None
    where an outline is not kept (a rolling-ball fillet or a patch beside one, an outline that is not a set of simple
    loops).\"\"\"
    from .converter import _region_loops

    kind, surface, ids = candidate
    if kind == 'pipe':
        return None
    loops_of = memo.setdefault('loops', {})
    triangles = (ids.dtype.str, ids.shape, ids.tobytes())
    if triangles not in loops_of:
        loops_of[triangles] = _region_loops(mesh.faces, ids.tolist())
    loops = loops_of[triangles]
    if not loops:
        return None
    count, slots, regions, rows = len(flats), {}, [], []
    for loop in loops:
        size, row = len(loop), []
        for k in range(size):
            region = int(owner[table[(loop[(k + 1) % size], loop[k])]])
            if region < 0:
                row.append(-1)
                continue
            slot = slots.get(region)
            if slot is None:
                if region < count:
                    flat = flats[region]
                    what = ('flat', flat.normal.tobytes(), flat.origin.tobytes(), len(flat.faces), tuple(sorted(flat.touches)))
                else:
                    beside_kind, beside_surface, _ = others[region - count]
                    if beside_kind == 'pipe':
                        return None
                    what = ('curved', beside_kind, _surface_key(beside_surface))
                slot = slots[region] = len(regions)
                regions.append(what)
            row.append(slot)
        rows.append(tuple(row))
    plain, ends, curves, whole, loose, meshed, thin = switches
    key = (kind, _surface_key(surface), triangles, plain, ends, curves, whole, loose,
           tuple(sorted(meshed.items())) if meshed else (), thin, tuple(rows), tuple(regions))
    numbers = [None] * len(regions)                   # slot -> the region's number now
    for region, slot in slots.items():
        numbers[slot] = region
    return key, slots, numbers


def _outline_reused(memo, candidate, mesh, original, owner, flats, table, others, *switches):
    \"\"\"_outline, kept for one drawing: an outline is worked out again only when something it reads has changed.

    An outline reads the patch (its kind, surface and triangles), the switches it is drawn with, and across each edge
    of its outline the region there: facets, a flat face (its plane, how many triangles it has, where its outline
    touches itself) or a curved patch (its kind and surface). The key holds those by what they are, not by their
    numbers, which change whenever a patch numbered before them is cut or dropped: the outline kept is given the
    numbers the regions have now. A patch beside a rolling-ball fillet is worked out every time.
    \"\"\"
    import copy

    if memo is None:
        return _outline(candidate, mesh, original, owner, flats, table, others, *switches)
    try:
        prepared = _outline_key(memo, candidate, mesh, owner, flats, table, others, switches)
    except Exception:                                 # the reuse is only a shortcut: anything odd goes the usual way
        prepared = None
    if prepared is None:
        return _outline(candidate, mesh, original, owner, flats, table, others, *switches)
    key, slots, numbers = prepared

    def renumbered(runs, mapping):
        out = copy.deepcopy(runs)
        for run in out:
            for field in ('other', 'beyond'):
                if run.get(field, -1) >= 0:
                    run[field] = mapping[run[field]]
        return out

    known = memo.get(key)
    if known is not None and not _CHECK_REUSE:
        checkpoint()
        if known[0] == 'raise':
            raise _NoBand(known[1], copy.deepcopy(known[2]), copy.deepcopy(known[3]))
        return renumbered(known[1], numbers)
    try:
        runs = _outline(candidate, mesh, original, owner, flats, table, others, *switches)
    except _NoBand as exc:
        entry = ('raise', str(exc), copy.deepcopy(exc.numbers), copy.deepcopy(exc.detail))
        if _CHECK_REUSE and known is not None:
            _same_reused(known, entry, 'an outline that cannot be drawn')
        memo[key] = entry
        raise
    if all(run.get(field, -1) < 0 or run[field] in slots for run in runs for field in ('other', 'beyond')):
        entry = ('runs', renumbered(runs, slots))
        if _CHECK_REUSE and known is not None:
            _same_reused(known, entry, 'an outline')
        memo[key] = entry
    return runs


def _pipe_outline(candidate, loops, owner, flats, table, others, whole, loose=False):
"""),
    ],
}


# Steps that change other files of the engine: {step: {file: [(old, new), ...]}}
FILE_EDITS = {
    'lock': {
        'flatface/rebuild_kernel.py': [
            ("""# --------------------------------------------------------------------- occupancy
""",
             """# --------------------------------------------------------------------- the mesh

class unchanging:
    \"\"\"While a rebuild works on a mesh it does not change it. trimesh, though, checks a mesh's data (it hashes the
    arrays) every time it hands out a cached property such as faces or face_normals: inside this block that check is
    put off, and the cached values are handed out as they are. With FLATFACE_CHECK_REUSE=1 the block makes sure,
    when it ends, that the mesh's data is what it was.\"\"\"

    def __init__(self, mesh):
        cache = getattr(mesh, '_cache', None)
        self.cache = cache if cache is not None and hasattr(cache, '__enter__') else None
        self.mesh, self.before = mesh, None

    def __enter__(self):
        import os

        if self.cache is not None:
            if os.environ.get('FLATFACE_CHECK_REUSE') == '1':
                self.before = hash(self.mesh._data)
            self.cache.__enter__()
        return self.mesh

    def __exit__(self, *exc):
        if self.cache is not None:
            self.cache.__exit__(*exc)
            if self.before is not None and hash(self.mesh._data) != self.before:
                raise AssertionError('the mesh changed while its cached properties were trusted')
        return False


# --------------------------------------------------------------------- occupancy
"""),
        ],
        'flatface/rebuild.py': [
            ("""            try:
                status, step = _build(data, mesh, found, axis, options, source_path, helper)
            finally:
""",
             """            try:
                from .rebuild_kernel import unchanging

                with unchanging(mesh):                # the mesh does not change: trimesh need not check it each time
                    status, step = _build(data, mesh, found, axis, options, source_path, helper)
            finally:
"""),
        ],
        'flatface/rebuild_helper.py': [
            ("""        try:
            shape, facts = build_on_mesh(mesh, task['found'], task['max_deviation'], named)
        except LeftAlone as exc:
""",
             """        try:
            from .rebuild_kernel import unchanging

            with unchanging(mesh):                    # the mesh does not change: trimesh need not check it each time
                shape, facts = build_on_mesh(mesh, task['found'], task['max_deviation'], named)
        except LeftAlone as exc:
"""),
        ],
    },
    'winding': {
        'flatface/rebuild_kernel.py': [
            ("""def winding_number(triangles, points):
    \"\"\"Generalised winding number: about 1 inside the solid, about 0 outside. No grid involved.\"\"\"
    out = np.empty(len(points))
    for index, point in enumerate(points):
        a, b, c = (triangles[:, k] - point for k in range(3))
        la, lb, lc = (np.linalg.norm(v, axis=1) for v in (a, b, c))
        numerator = np.einsum('ij,ij->i', a, np.cross(b, c))
        denominator = (la * lb * lc + np.einsum('ij,ij->i', a, b) * lc
                       + np.einsum('ij,ij->i', b, c) * la + np.einsum('ij,ij->i', c, a) * lb)
        out[index] = np.arctan2(numerator, denominator).sum() / (2 * math.pi)
    return out
""",
             """def _winding_at(triangles, point):
    a, b, c = (triangles[:, k] - point for k in range(3))
    la, lb, lc = (np.linalg.norm(v, axis=1) for v in (a, b, c))
    numerator = np.einsum('ij,ij->i', a, np.cross(b, c))
    denominator = (la * lb * lc + np.einsum('ij,ij->i', a, b) * lc
                   + np.einsum('ij,ij->i', b, c) * la + np.einsum('ij,ij->i', c, a) * lb)
    return np.arctan2(numerator, denominator).sum() / (2 * math.pi)


_WINDING_POOL = {}


def winding_number(triangles, points):
    \"\"\"Generalised winding number: about 1 inside the solid, about 0 outside. No grid involved.

    Each point's number is worked out as before, the same NumPy calls in the same order, so the bits are the same.
    The points are worked out side by side, as many at a time as the kernel's thread setting allows (NumPy lets go
    of the interpreter lock inside its array loops).\"\"\"
    from concurrent.futures import ThreadPoolExecutor

    from OCP.OSD import OSD_ThreadPool

    out = np.empty(len(points))
    threads = max(1, min(OSD_ThreadPool.DefaultPool_s().NbThreads(), len(points)))
    if threads == 1:
        for index, point in enumerate(points):
            out[index] = _winding_at(triangles, point)
        return out
    pool = _WINDING_POOL.get(threads)
    if pool is None:
        pool = _WINDING_POOL[threads] = ThreadPoolExecutor(max_workers=threads, thread_name_prefix='winding')
    for index, value in enumerate(pool.map(lambda point: _winding_at(triangles, point), points)):
        out[index] = value
    return out
"""),
        ],
    },
    'metrics': {
        'flatface/rebuild.py': [
            ("""    from .rebuild_sections import build_body, fusion_script, write_dxf
    from .volume_exact import shape_metrics

    directory = data['_report_path'].parent
""",
             """    from .rebuild_kernel import in_place_changes
    from .rebuild_sections import build_body, fusion_script, write_dxf
    from .volume_exact import shape_metrics as measured_now

    measured = {}                                     # id(solid) -> (that solid, in_place_changes then, its metrics)
    check_reuse = os.environ.get('FLATFACE_CHECK_REUSE') == '1'

    def shape_metrics(shape, **options):
        \"\"\"volume_exact.shape_metrics, kept for this rebuild: a solid measured again gives what it gave before.

        The metrics depend on a solid's geometry, tolerances, topology and stored triangles. Between two of its
        measurements here a solid is read, meshed with the triangles removed again (rebuild_kernel.tessellate; that
        also clears its faces' Checked flags, which the measurement does not read), and cut or fused without being
        changed (the kernel's non-destructive mode; merge_faces works on a copy). Two things may change more of a
        solid they are given, and count in rebuild_kernel.in_place_changes: the destructive fuses of fuse_and_unify's
        fallback, and the STEP writer. After either, every solid is measured again. Kept by the solid object itself,
        which stays alive while kept, so no other solid can take its place. With FLATFACE_CHECK_REUSE=1 a solid that
        would be answered from here is measured again and must give the same.\"\"\"
        import copy

        known = measured.get(id(shape)) if not options else None
        reusable = known is not None and known[0] is shape and known[1] == in_place_changes[0]
        if reusable and not check_reuse:
            return copy.deepcopy(known[2])
        metrics = measured_now(shape, **options)
        if reusable and repr(known[2]) != repr(metrics):
            message = f'reused metrics differ from the ones worked out again: {known[2]!r} != {metrics!r}'
            sys.stderr.write('FLATFACE_CHECK_REUSE: ' + message[:2000] + '\\n')
            raise AssertionError(message)
        if not options:
            measured[id(shape)] = (shape, in_place_changes[0], copy.deepcopy(metrics))
        return metrics

    directory = data['_report_path'].parent
"""),
            ("""    from .converter import name_step_product

    with BytesIO() as payload:
        writer = STEPControl_Writer()
""",
             """    from .converter import name_step_product
    from .rebuild_kernel import in_place_changes

    in_place_changes[0] += 1          # the writer's shape processing works on the solid itself (seen: faces' Checked flags)
    with BytesIO() as payload:
        writer = STEPControl_Writer()
"""),
        ],
        'flatface/rebuild_kernel.py': [
            ("""def fuse_and_unify(pieces, fuzzy=0.0):
""",
             """# How many times something may have changed, in place, a solid it was given: the destructive fuses below, and the STEP
# writer (rebuild._unchecked_step_bytes). Whoever keeps what it measured of a solid measures it again once this moves.
in_place_changes = [0]


def fuse_and_unify(pieces, fuzzy=0.0):
"""),
            ("""        else:                         # all at once failed: join the pieces one at a time instead
            for piece in pieces[1:]:
""",
             """        else:                         # all at once failed: join the pieces one at a time instead
            in_place_changes[0] += 1  # these fuses run destructive: they may loosen tolerances inside the pieces
            for piece in pieces[1:]:
"""),
        ],
    },
    'pipe-uv': {
        'flatface/rebuild_pipes.py': [
            ("""import math

import numpy as np

PIPE = True """,
             """import math
import os

import numpy as np

PIPE = True """),
            ("""EXACT_PIPE_MM = 2e-8            # the surface and its edges stay this close to the true pipe and contact curves
""",
             """EXACT_PIPE_MM = 2e-8            # the surface and its edges stay this close to the true pipe and contact curves
_CHECK_REUSE = os.environ.get('FLATFACE_CHECK_REUSE') == '1'   # a projection kept per point is worked out again
"""),
            ("""    def __init__(self, surface, iso, error, trail):
        self.surface, self.iso, self.error, self.trail = surface, iso, error, trail
        self.w_of = (0.0, 1.0)
""",
             """    def __init__(self, surface, iso, error, trail):
        self.surface, self.iso, self.error, self.trail = surface, iso, error, trail
        self.w_of = (0.0, 1.0)
        self._uv = {}                   # a point's exact coordinates -> where it lies on the surface (see uv)
"""),
            ("""    def uv(self, point):
        from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
        from OCP.gp import gp_Pnt

        projection = GeomAPI_ProjectPointOnSurf(gp_Pnt(*(float(value) for value in point)), self.surface)
        if projection.NbPoints() == 0:
            return None
        u, v = projection.LowerDistanceParameters()
        return float(u), float(v)
""",
             """    def uv(self, point):
        \"\"\"Where on the surface the point of it nearest `point` lies, (u, v), or None.

        Kept per point, by its exact coordinates. The surface is never changed once made, and the projection depends
        only on it and the point. This geometry is kept from one attempt of the STL-surface route to the next
        (rebuild_patches._assemble's pipe_geometry), and each round projects the same corners and edge points again:
        they give what they gave the first time. With FLATFACE_CHECK_REUSE=1 a kept point is projected again and must
        give the same.\"\"\"
        from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
        from OCP.gp import gp_Pnt

        key = np.asarray(point, dtype=float).tobytes()
        if key in self._uv and not _CHECK_REUSE:
            return self._uv[key]
        projection = GeomAPI_ProjectPointOnSurf(gp_Pnt(*(float(value) for value in point)), self.surface)
        if projection.NbPoints() == 0:
            found = None
        else:
            u, v = projection.LowerDistanceParameters()
            found = float(u), float(v)
        if key in self._uv and repr(self._uv[key]) != repr(found):
            import sys
            message = f'reused projection differs from the one worked out again: {self._uv[key]!r} != {found!r}'
            sys.stderr.write('FLATFACE_CHECK_REUSE: ' + message + '\\n')
            raise AssertionError(message)
        self._uv[key] = found
        return found
"""),
        ],
    },
    'native-winding': {
        'flatface/rebuild_kernel.py': [
            ("""def winding_number(triangles, points):
    \"\"\"Generalised winding number: about 1 inside the solid, about 0 outside. No grid involved.\"\"\"
    out = np.empty(len(points))
""",
             """def winding_number(triangles, points):
    \"\"\"Generalised winding number: about 1 inside the solid, about 0 outside. No grid involved.

    With the compiled kernels the points are worked out there, side by side, each in this function's own order of
    operations (native/src/winding.rs), so the numbers are the same to the last bit.\"\"\"
    kernels = native.kernels
    if kernels is not None and hasattr(kernels, 'winding_numbers') and len(points):
        return kernels.winding_numbers(np.ascontiguousarray(triangles, dtype=float),
                                       np.ascontiguousarray(np.asarray(points, dtype=float).reshape(-1, 3)))
    out = np.empty(len(points))
"""),
        ],
    },
}


def edits_for(steps):
    """{file: [(old, new), ...]} for these steps, in step order."""
    out = {}
    for step in steps:
        if step in EDITS:
            out.setdefault('flatface/rebuild_patches.py', []).extend(EDITS[step])
        for name, pairs in FILE_EDITS.get(step, {}).items():
            out.setdefault(name, []).extend(pairs)
        if step not in EDITS and step not in FILE_EDITS:
            raise SystemExit('no step %r' % step)
    return out


def patched(text, pairs, name='rebuild_patches.py'):
    newline = '\r\n' if '\r\n' in text else '\n'
    for old, new in pairs:
        old, new = old.replace('\n', newline), new.replace('\n', newline)
        if text.count(old) != 1:
            raise SystemExit('the text it changes is not in %s (%d matches): %r' % (name, text.count(old), old[:70]))
        text = text.replace(old, new)
    return text


ALL_STEPS = ['tiers', 'place', 'outline', 'lock']        # 'winding' on request: threads gave no measurable gain
METRICS_STEPS = ['metrics', 'pipe-uv']                     # the next candidates, on top of the 0.6.1 set


def main():
    arguments = sys.argv[1:]
    native_library = None
    if '--native' in arguments:                       # a build of native/ with the winding kernel (local/native-061)
        at = arguments.index('--native')
        native_library = arguments[at + 1]
        del arguments[at:at + 2]
    source, target = arguments[:2]
    steps = arguments[2:] or ALL_STEPS
    if 'native-winding' in steps and not native_library:
        raise SystemExit('native-winding needs --native <the built _native.dll>')
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    if native_library:
        import glob
        pyd = glob.glob(os.path.join(target, 'flatface', '_native*.pyd'))
        if len(pyd) != 1:
            raise SystemExit('the engine has no single flatface/_native*.pyd to replace')
        shutil.copyfile(native_library, pyd[0])
    for name, pairs in edits_for(steps).items():
        path = os.path.join(target, *name.split('/'))
        with open(path, encoding='utf-8', newline='') as f:
            text = f.read()
        with open(path, 'w', encoding='utf-8', newline='') as f:
            f.write(patched(text, pairs, name))
    print('%s: %s' % (target, ', '.join(steps)))


if __name__ == '__main__':
    main()
