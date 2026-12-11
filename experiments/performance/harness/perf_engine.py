"""One rebuild of an engine copy in this process, timed per stage and per function.

usage: python -I perf_engine.py --engine <engine folder> --stl <stl> --out <new run folder> [--workers 1]
                                [--timeout 1800] [--label text] [--option NAME=JSON ...]

The engine folder holds `flatface/` and the top-level modules it imports (flatface_files.py, flatface_workspace.py,
flatface_volume_runtime.py, flatface_rebuild_report.py). It is put first on sys.path; nothing in it is changed.
The rebuild is the worker's own call (rebuild.execute_rebuild) with the release benchmark's options, except
`workers` (default 1: the STL-surface route runs in this process, so every second of it is measured here) and the
time limit (default 1800 s, so no route is cut off by the profiler's overhead).

Writes into the run folder the engine's own report.json and result.step, and profile.json:
- stages: rebuild.py's own stages (_measure), each with wall, process CPU (all threads), main-thread CPU, and its
  start and end on time.perf_counter (one clock for every process: jobrun.py's memory samples line up with it);
- functions: inclusive wall and CPU, self wall (less the wrapped functions it called), calls, raised;
- drawings: every _State the STL-surface route plans with (one per drawing of a tier), with its rounds of _plan and
  _assemble, the kernel's rejections, and their times. Design snap's round 5 draws a tier without the pass and then
  with it: these show the cost of each drawing.
CPU times come from GetProcessTimes/GetThreadTimes (15.6 ms ticks): exact for stages, a sample per call for short
functions.
"""
from __future__ import annotations

import argparse
import functools
import json
import os
import sys
import time
import weakref
from pathlib import Path

FUNCTIONS = {
    'flatface.rebuild': ['_recognise', '_build', '_unchecked_step_bytes', '_read_step', '_hash', '_write_artifact'],
    'flatface.rebuild_recognise': ['load_mesh', 'recognise', 'find_cylinders', 'find_revolved', 'planar_regions',
                                   'mesh_facts'],
    'flatface.rebuild_threads': ['find_threads'],
    'flatface.rebuild_sections': ['build_body', 'extrusion_axis', 'write_dxf', 'fusion_script'],
    'flatface.rebuild_kernel': ['compare', 'self_check', 'merge_faces', 'tessellate', 'stated_gaps', 'face_kinds',
                                'fuse_and_unify', 'cut_into_cells', 'triangulate', 'surface_samples', 'winding_number'],
    'flatface.rebuild_repair': ['repair', 'splice', 'carve_whole', 'carve_box'],
    'flatface.rebuild_patches': ['build_on_mesh', '_plan', '_assemble', '_fit_stack', '_outline', '_candidates',
                                 '_regularise', '_interfering', '_set_aside', '_more_flat_groups', '_with_strays',
                                 '_settle_seams', '_flats', 'found_with_blends', '_State.give_up', '_State.release',
                                 '_State.__init__', '_directed', '_across'],
    'flatface.rebuild_blends': ['name_blends', 'fit_cylinder', 'fit_revolved', 'fit_sphere', '_bands_as_cones'],
    'flatface.rebuild_pipes': ['find_pipes', 'pipe_surface', '_pipe_surface', 'fit_pipe', 'trace_spine'],
    'flatface.converter': ['_face_normals_and_groups'],
    'flatface.volume_exact': ['shape_metrics'],
    'flatface.rebuild_ledger': ['surface_ledger'],
    'flatface.rebuild_overlap': ['volume_overlap'],
    'flatface.rebuild_helper': ['through_binary', 'to_binary', 'from_binary'],
    'flatface.design_snap': ['snap_engine', 'corner_hold', 'keep_solved', 'unsnap_objects', 'resnap_objects',
                             'refresh_pipes', 'apply_memo', 'memo_of', 'from_engine', 'to_engine', 'snap'],
}

STATS = {}
STACK = []                    # [name, wall of wrapped callees]
DRAWINGS = []                 # per _State planned with
_STATE_INDEX = {}             # id(state) -> (weakref, index)
_LAST_DRAWING = [None]
_PER_DRAWING = {'_assemble': ('assembles', 'assemble_s'), '_interfering': ('interfering', 'interfering_s'),
                'merge_faces': ('merges', 'merge_s'), '_set_aside': ('set_aside', None)}


def _drawing_of(state):
    key = id(state)
    hit = _STATE_INDEX.get(key)
    if hit is not None and hit[0]() is state:
        return hit[1]
    try:
        ref = weakref.ref(state)
    except TypeError:
        ref = (lambda s=state: s)
    index = len(DRAWINGS)
    _STATE_INDEX[key] = (ref, index)
    DRAWINGS.append({'drawing': index, 'plans': 0, 'plan_s': 0.0, 'assembles': 0, 'assemble_s': 0.0, 'rejected': 0,
                     'interfering': 0, 'interfering_s': 0.0, 'merges': 0, 'merge_s': 0.0, 'set_aside': 0,
                     'first': time.perf_counter()})
    return index


def wrap(name, fn):
    stat = STATS.setdefault(name, {'calls': 0, 'wall': 0.0, 'cpu': 0.0, 'self': 0.0, 'raised': 0})

    @functools.wraps(fn)
    def inner(*args, **kwargs):
        frame = [name, 0.0]
        STACK.append(frame)
        w0, c0 = time.perf_counter(), time.process_time()
        raised = False
        try:
            return fn(*args, **kwargs)
        except BaseException:
            raised = True
            raise
        finally:
            dw, dc = time.perf_counter() - w0, time.process_time() - c0
            STACK.pop()
            stat['calls'] += 1
            stat['wall'] += dw
            stat['cpu'] += dc
            stat['self'] += dw - frame[1]
            if raised:
                stat['raised'] += 1
            if STACK:
                STACK[-1][1] += dw
            short = name.rsplit('.', 1)[-1]
            if short == '_plan':
                d = DRAWINGS[_drawing_of(args[6] if len(args) > 6 else kwargs['state'])]
                d['plans'] += 1
                d['plan_s'] += dw
                d['last'] = time.perf_counter()
                _LAST_DRAWING[0] = d['drawing']
            elif short in _PER_DRAWING and _LAST_DRAWING[0] is not None:
                d = DRAWINGS[_LAST_DRAWING[0]]
                count_key, time_key = _PER_DRAWING[short]
                d[count_key] += 1
                if time_key:
                    d[time_key] += dw
                if short == '_assemble' and raised:
                    d['rejected'] += 1
                d['last'] = time.perf_counter()
            elif short == 'build_on_mesh':
                _LAST_DRAWING[0] = None
    inner.__perf_original__ = fn
    return inner


def instrument():
    import importlib
    originals = {}
    for module_name, names in FUNCTIONS.items():
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        for qual in names:
            owner, attr = module, qual
            if '.' in qual:
                cls, attr = qual.split('.', 1)
                owner = getattr(module, cls, None)
                if owner is None:
                    continue
            fn = owner.__dict__.get(attr) if isinstance(owner, type) else getattr(owner, attr, None)
            if fn is None or not callable(fn):
                continue
            wrapped = wrap('%s.%s' % (module_name.split('.')[-1], qual), fn)
            setattr(owner, attr, wrapped)
            originals[id(fn)] = (fn, wrapped)
    # the same function imported by name into other modules (from .x import y) is replaced there too
    for module_name, module in list(sys.modules.items()):
        if not (module_name == 'flatface' or module_name.startswith('flatface.')) or module is None:
            continue
        for attr, value in list(vars(module).items()):
            hit = originals.get(id(value))
            if hit is not None and hit[0] is value:
                setattr(module, attr, hit[1])
    return len(originals)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--engine', required=True)
    ap.add_argument('--stl', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--workers', type=int, default=1)
    ap.add_argument('--timeout', type=float, default=1800.0)
    ap.add_argument('--label', default='')
    ap.add_argument('--option', action='append', default=[],
                    help='NAME=JSON: one more rebuild option, e.g. a setting that is off by default')
    a = ap.parse_args()
    engine = str(Path(a.engine).resolve())
    sys.path.insert(0, engine)
    t_start = time.perf_counter()
    c_start = time.process_time()
    import flatface.rebuild as rebuild          # noqa: E402  (the engine copy's)
    for name in ('flatface.rebuild_recognise', 'flatface.rebuild_threads', 'flatface.rebuild_sections',
                 'flatface.rebuild_kernel', 'flatface.rebuild_repair', 'flatface.rebuild_patches',
                 'flatface.rebuild_blends', 'flatface.rebuild_pipes', 'flatface.converter', 'flatface.volume_exact',
                 'flatface.rebuild_ledger', 'flatface.rebuild_overlap', 'flatface.rebuild_helper'):
        __import__(name)
    try:
        __import__('flatface.design_snap')
    except ImportError:
        pass
    t_imported = time.perf_counter()
    wrapped = instrument()
    assert Path(rebuild.__file__).resolve().is_relative_to(Path(engine)), rebuild.__file__

    stages = {}
    original_measure = rebuild._measure

    def measure(data, stage, operation):
        w0, c0, th0 = time.perf_counter(), time.process_time(), time.thread_time()
        try:
            return original_measure(data, stage, operation)
        finally:
            s = stages.setdefault(stage, {'calls': 0, 'wall': 0.0, 'cpu': 0.0, 'thread_cpu': 0.0, 'spans': []})
            w1 = time.perf_counter()
            s['calls'] += 1
            s['wall'] += w1 - w0
            s['cpu'] += time.process_time() - c0
            s['thread_cpu'] += time.thread_time() - th0
            s['spans'].append([w0, w1])
    rebuild._measure = measure

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=False)
    options = {**rebuild.DEFAULT_OPTIONS, 'stl': str(Path(a.stl).resolve()), 'units': 'mm',
               'max_deviation_mm': 0.1, 'max_triangles': 150_000, 'timeout_seconds': a.timeout,
               'memory_mib': 4096, 'workers': a.workers}
    for item in a.option:
        name, value = item.split('=', 1)
        if name not in rebuild.DEFAULT_OPTIONS:
            raise SystemExit('this engine has no option %r' % name)
        options[name] = json.loads(value)
    (out / 'request.json').write_text(json.dumps({**options, 'analyze': False}), encoding='utf-8')
    t0, c0 = time.perf_counter(), time.process_time()
    report = rebuild.execute_rebuild(out, options)
    t1, c1 = time.perf_counter(), time.process_time()
    result = report.get('stages', {}).get('result', {})
    on_mesh = report.get('stages', {}).get('on_mesh', {})
    profile = {
        'label': a.label, 'engine': engine, 'stl': options['stl'], 'workers': a.workers,
        'env': {k: v for k, v in os.environ.items() if k.startswith(('FLATFACE', 'OPENBLAS', 'OMP'))},
        'import_s': round(t_imported - t_start, 3), 'wrapped_functions': wrapped,
        'rebuild_wall_s': round(t1 - t0, 3), 'rebuild_cpu_s': round(c1 - c0, 3), 'start': t0, 'end': t1,
        'status': report.get('status'), 'route': result.get('route'), 'faces': result.get('faces'),
        'tier': on_mesh.get('tier'), 'design_snap': (on_mesh.get('design_snap') or {}).get('compared_without_the_pass'),
        'engine_stage_performance': report.get('stage_performance'),
        'stages': stages,
        'functions': dict(sorted(STATS.items(), key=lambda kv: -kv[1]['wall'])),
        'drawings': DRAWINGS,
        'result_sha256': report.get('artifacts', {}).get('result', {}).get('sha256'),
    }
    (out / 'profile.json').write_text(json.dumps(profile, indent=1, default=float), encoding='utf-8')
    print('%s: %s %s faces %s, rebuild %.1f s wall, %.1f s cpu' % (
        Path(a.stl).name, profile['status'], profile['route'], profile['faces'], t1 - t0, c1 - c0), flush=True)


if __name__ == '__main__':
    main()
