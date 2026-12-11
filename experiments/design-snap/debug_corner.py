"""Build one STL in-process and trace, for the given STL vertices, every stack fitted through them: which plan (in
keep mode the first is the reference plan without the pass), which fit, the stack's members, the corner cached in
shared_corners, where the stack put the corner (pins), and the curve it left for it (loci).

usage: python -I debug_corner.py <engine folder> <stl> <vertex>[,<vertex>...] [<dump.jsonl> <patch number>]
"""
import sys

import numpy as np

sys.path.insert(0, sys.argv[1])
from flatface import rebuild_patches as rp  # noqa: E402
from flatface.rebuild_recognise import load_mesh, recognise  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402

watch = [int(v) for v in sys.argv[3].split(',')]
DUMP = sys.argv[4] if len(sys.argv) > 4 else None             # (optional) JSON lines of one patch's stack fits
DUMP_NUMBER = int(sys.argv[5]) if len(sys.argv) > 5 else None
original_plan, original_fit_stack = rp._plan, rp._fit_stack
count = {'plan': 0, 'fit': 0}


def plan(*args, **kwargs):
    count['plan'] += 1
    count['fit'] = 0
    print(f'=== plan {count["plan"]}', flush=True)
    return original_plan(*args, **kwargs)


def fmt(value):
    if value is None:
        return None
    if isinstance(value, tuple) and value and isinstance(value[0], str):
        return (value[0],) + tuple(round(float(v), 9) if np.ndim(v) == 0 else np.round(np.asarray(v, dtype=float), 9).tolist()
                                   for v in value[1:])
    return np.round(np.asarray(value, dtype=float), 9).tolist()


def traced(stack, outlines, candidates, mesh, original, flats, users, size, fixed, blends, *args, **kwargs):
    faces = np.asarray(mesh.faces)
    mine = [v for v in watch if any(v in set(np.unique(faces[np.asarray(candidates[n][2], dtype=int)]).tolist())
                                    for n in stack)]
    count['fit'] += 1
    if not mine or kwargs.get('section_only') or (len(args) > 1 and args[1]):
        return original_fit_stack(stack, outlines, candidates, mesh, original, flats, users, size, fixed, blends,
                                  *args, **kwargs)
    shared, loci = kwargs.get('shared_corners'), kwargs.get('loci')
    before = {v: fmt((shared or {}).get(v, (None,))[0]) for v in mine}
    held = {v: fmt(fixed.get(v)) for v in mine}
    members = [(n, candidates[n][0], fmt(getattr(candidates[n][1], 'axis', None)),
                round(float(getattr(candidates[n][1], 'radius', 0) or 0), 9)) for n in stack]
    try:
        result = original_fit_stack(stack, outlines, candidates, mesh, original, flats, users, size, fixed, blends,
                                    *args, **kwargs)
    except rp._NoBand as exc:
        print(f'plan {count["plan"]} fit #{count["fit"]} stack {[m[:2] for m in members]} -> no band: {exc} '
              f'{exc.detail}', flush=True)
        for v in mine:
            print(f'    vertex {v}: cached {before[v]} fixed-before {held[v]} locus {fmt((loci or {}).get(v))}')
        raise
    pins = result[1] if isinstance(result, tuple) else {}
    if DUMP and DUMP_NUMBER in stack:
        import json
        number = DUMP_NUMBER
        ids = np.asarray(candidates[number][2], dtype=int)
        verts = np.unique(faces[ids])
        runs = []
        for run in outlines[number]:
            row = {k: (v if not isinstance(v, np.ndarray) else v.tolist()) for k, v in run.items()
                   if k in ('kind', 'other', 'loop', 'facets', 'closed', 'cross', 'beyond')}
            row['ends'] = [int(run['path'][0]), int(run['path'][-1])] if run.get('path') is not None else None
            other = run.get('other')
            if isinstance(other, (int, np.integer)) and 0 <= other < len(flats):
                row['flat'] = [np.asarray(flats[other].normal, dtype=float).tolist(),
                               float(np.asarray(flats[other].normal, dtype=float) @ np.asarray(flats[other].origin, dtype=float))]
            runs.append(row)
        record = {'plan': count['plan'], 'fit': count['fit'], 'stack': [int(n) for n in stack],
                  'axis': np.asarray(candidates[number][1].axis, dtype=float).tolist(),
                  'point': np.asarray(candidates[number][1].point, dtype=float).tolist(),
                  'radius': float(getattr(candidates[number][1], 'radius', 0) or 0),
                  'triangles': int(len(ids)), 'triangle_sum': int(ids.sum()),
                  'fixed': {int(v): np.asarray(fixed[v], dtype=float).tolist() for v in verts if v in fixed},
                  'shared': {int(v): np.asarray(kwargs['shared_corners'][v][0], dtype=float).tolist()
                             for v in verts if kwargs.get('shared_corners') and v in kwargs['shared_corners']},
                  'whole': kwargs.get('whole'), 'soft': None if kwargs.get('soft') is None else len(kwargs['soft']),
                  'blends': {int(k): float(v) for k, v in blends.items() if k in stack},
                  'runs': runs,
                  'pins': {int(v): np.asarray(p, dtype=float).tolist() for v, p in pins.items()},
                  'bands': [{k: (np.asarray(v, dtype=float).tolist() if isinstance(v, np.ndarray) else v)
                             for k, v in vars(band).items() if isinstance(v, (int, float, np.ndarray, str))}
                            for band in (result[0] if isinstance(result, tuple) else [])]}
        with open(DUMP, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, default=str) + chr(10))
    print(f'plan {count["plan"]} fit #{count["fit"]} stack {[m[:2] for m in members]} -> fitted', flush=True)
    for n, kind, axis, radius in members:
        print(f'    member {n} {kind} axis {axis} r {radius}')
    for v in mine:
        print(f'    vertex {v}: cached {before[v]} fixed-before {held[v]} pinned {fmt(pins.get(v))} '
              f'locus {fmt((loci or {}).get(v))}', flush=True)
    return result


rp._plan = plan
rp._fit_stack = traced
mesh, _ = load_mesh(sys.argv[2], 1.0)
if mesh.volume < 0:
    mesh.invert()
print('stl', {v: np.round(np.asarray(mesh.vertices[v], dtype=float), 6).tolist() for v in watch})
found = recognise(mesh, 0.1, find_threads(mesh) if len(mesh.faces) >= 500 else [])
shape, facts = rp.build_on_mesh(mesh, found, 0.1, {})
print('faces', facts.get('faces'), 'facets', facts.get('triangle_faces'), 'gaps', facts.get('edges_stating_a_gap'))
