"""Why an assembly fails 'An edge of the surface is not shared by exactly two faces': the edges and the faces made.

    python -I -B why_uses.py ENGINE_ROOT STL [WELD_MM]

Loads, welds (scripts/weld.py, default 0.002 mm) and recognises as census_run.py does, then runs build_on_mesh with
_assemble wrapped. When an assembly raises that RuntimeError, the frame's own locals give, per straight edge used other
than twice: its two mesh vertices and their places, its length, the triangles on it with their owners (flat index,
band number or loose), the faces made that hold it, and the vertices the experiment's shares let pass in that
assembly. Then it stops (no fallback tier). Set the engine's switches (FLATFACE_EDGE_SHARE ...) in the environment.
"""
import os
import sys

sys.path.insert(0, sys.argv[1])
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402
from OCP.TopAbs import TopAbs_EDGE  # noqa: E402
from OCP.TopExp import TopExp_Explorer  # noqa: E402

from flatface import rebuild_patches as rp  # noqa: E402
from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402
from weld import weld_micro_edges  # noqa: E402


class Found(BaseException):          # not an Exception: the tier loop must not catch it
    pass


def report(frame):
    L = frame.f_locals
    uses, edges, made, points = L['uses'], L['edges'], L['made'], np.asarray(L['points'], float)
    faces, owner, flats, bands = np.asarray(L['faces']), np.asarray(L['owner']), L['flats'], L['bands']
    relaxed = list(getattr(rp, '_RELAXED_LAST', []))
    bad = sorted((key, count) for key, count in uses.items() if count != 2)
    print(f'{len(bad)} straight edges used other than twice; {len(made)} faces made; '
          f'{len(relaxed)} vertices passed only by the shares: {relaxed[:20]}')
    band_numbers = {band.number for band in bands}
    for (a, b), count in bad[:12]:
        on = [int(t) for t in np.flatnonzero(((faces == a) | (faces == b)).sum(axis=1) == 2)]
        owners = []
        for t in on:
            o = int(owner[t])
            owners.append((t, 'flat %d' % o if 0 <= o < len(flats) else ('band %d' % (o - len(flats)) if o >= len(flats)
                                                                         else 'loose')))
        holders = []
        target = edges[(a, b)]
        for item, triangle, tag in made:
            explorer = TopExp_Explorer(item, TopAbs_EDGE)
            while explorer.More():
                if explorer.Current().IsSame(target):
                    holders.append(tag)
                    break
                explorer.Next()
        near = sorted(relaxed, key=lambda key: float(np.linalg.norm(points[key] - points[a])))[:3]
        print(f'  edge ({a}, {b}) used {count}x, length {np.linalg.norm(points[a] - points[b]) * 1000:.3f} um, '
              f'at {np.round(points[a], 4).tolist()}')
        print(f'    triangles on it (index, owner): {owners}')
        print(f'    faces made holding it: {holders}')
        print(f'    nearest relaxed vertices: {[(k, round(float(np.linalg.norm(points[k] - points[a])), 4)) for k in near]}')
        table = L['table']
        for t, _ in owners:
            o = int(owner[t])
            if o >= len(flats):
                print(f'    triangle {t}: position {o - len(flats)} is band number {bands[o - len(flats)].number} '
                      f'({bands[o - len(flats)].kind})')
        for band in bands:
            for run in getattr(band, 'runs', []):
                path = list(run.get('path', []))
                if a in path and b in path:
                    print(f'    band {band.number} ({band.kind}) run: kind {run.get("kind")}, facets {run.get("facets")}, '
                          f'other {run.get("other")}, beyond {run.get("beyond")}, closed {run.get("closed")}, '
                          f'{len(path)} vertices {path[:8]}{"..." if len(path) > 8 else ""}')
        for index, flat in enumerate(flats):
            for loop in flat.loops:
                if a in loop and b in loop:
                    for path, other, closed in rp._runs(loop, owner, table):
                        if a in path and b in path:
                            key = L['agreed'](path, closed)[0] if other >= len(flats) else None
                            ends = [k for k in L['arcs'] if isinstance(k, tuple) and len(k) > 2 and k[0] == 'end'
                                    and key is not None and tuple(k[2:]) == tuple(key)]
                            print(f'    flat {index} run: other {other} '
                                  f'(band number {bands[other - len(flats)].number if other >= len(flats) else None}), '
                                  f'closed {closed}, {len(path)} vertices {path[:8]}{"..." if len(path) > 8 else ""}; '
                                  f'key in arcs {key in L["arcs"] if key is not None else None}; as an end: {ends[:2]}; '
                                  f'kept {L["kept_of"].get(key)}')
    print('bands numbered:', sorted(band_numbers)[:5], '...', 'flats:', len(flats))


def main():
    stl = sys.argv[2]
    eps = float(sys.argv[3]) if len(sys.argv) > 3 else 0.002
    mesh, _ = rr.load_mesh(stl)
    if mesh.volume < 0:
        mesh.invert()
    if eps > 0:
        mesh, welded = weld_micro_edges(mesh, eps)
        print('weld:', welded)
    threads = find_threads(mesh) if len(mesh.faces) >= 500 else []
    found = rr.recognise(mesh, 0.1, threads)
    original = rp._assemble
    count = [0]

    def wrapped(*args, **kwargs):
        count[0] += 1
        try:
            return original(*args, **kwargs)
        except RuntimeError as error:
            if 'not shared by exactly two faces' not in str(error):
                raise
            tb, frame = error.__traceback__, None
            while tb is not None:
                if tb.tb_frame.f_code.co_name == '_assemble':
                    frame = tb.tb_frame
                tb = tb.tb_next
            print(f'assembly {count[0]}: {error}')
            report(frame)
            raise Found() from None

    rp._assemble = wrapped
    try:
        rp.build_on_mesh(mesh, found, 0.1, {})
        print(f'no such failure in {count[0]} assemblies')
    except Found:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
