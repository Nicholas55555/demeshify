"""Checks for face_kinds without cadquery (make_prototype.py).

usage: python -I -B check_face_kinds.py same --engine <engine folder> <folder> [<folder> ...]
           Every *.step under the folders, reopened with the engine's own reader (rebuild._read_step): the
           engine's face_kinds (the new one once the patch is in) and make_prototype.py's must give cadquery's kinds,
           counts and order. Markdown on stdout.
       python -I -B check_face_kinds.py import --engine <engine folder> [--times 5]
           In fresh processes that first import what a warm worker imports: the time and memory `import cadquery`
           adds, and whether it changes anything else in the process (OpenCascade's STEP settings and threads, the
           floating-point control word, NumPy's settings and random state, Python's settings, the environment, the
           DLLs loaded). JSON on stdout.
"""
import argparse
import glob
import hashlib
import importlib.util
import inspect
import json
import os
import statistics
import subprocess
import sys
import time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
WARM = ['flatface.converter', 'flatface.rebuild', 'flatface.rebuild_blends', 'flatface.rebuild_patches',
        'flatface.rebuild_recognise']                 # what flatface/worker_pool.serve imports before it is ready
STEP_SETTINGS = [
    'write.step.schema', 'write.step.unit', 'write.step.assembly', 'write.step.product.name', 'write.step.vertex.mode',
    'write.step.nonmanifold', 'write.step.tessellated', 'write.step.sequence', 'write.step.resource.name',
    'write.surfacecurve.mode', 'write.precision.mode', 'write.precision.val', 'write.stepcaf.subshapes.name',
    'xstep.cascade.unit', 'step.angleunit.mode', 'read.step.product.mode', 'read.step.product.context',
    'read.step.shape.repr', 'read.step.assembly.level', 'read.step.shape.relationship', 'read.step.shape.aspect',
    'read.step.constructivegeom.relationship', 'read.step.nonmanifold', 'read.step.ideas', 'read.step.tessellated',
    'read.step.root.transformation', 'read.step.codepage', 'read.step.resource.name', 'read.step.sequence',
    'read.precision.mode', 'read.precision.val', 'read.maxprecision.mode', 'read.maxprecision.val',
    'read.stdsameparameter.mode', 'read.surfacecurve.mode', 'read.encoderegularity.angle',
    'read.stepcaf.subshapes.name']


def load_maker():
    spec = importlib.util.spec_from_file_location('face_kinds_maker', os.path.join(HERE, 'make_prototype.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def cadquery_kinds(shape):
    """The count as v0.5.16 made it, with cadquery: the reference."""
    import cadquery as cq
    return Counter(face.geomType().lower() for face in cq.Shape.cast(shape).Faces())


def same(engine, folders):
    """cadquery's count against the engine's face_kinds (the new one once the patch is in) and the prototype's."""
    sys.path.insert(0, os.path.abspath(engine))
    from flatface.rebuild import _read_step
    from flatface.rebuild_kernel import face_kinds as engine_kinds
    new_kinds = load_maker().new_face_kinds()
    engine_uses_cadquery = any(line.strip().startswith(('import cadquery', 'from cadquery'))
                               for line in inspect.getsource(engine_kinds).splitlines())
    files = sorted({p for folder in folders for p in glob.glob(os.path.join(folder, '**', '*.step'), recursive=True)})
    rows, differ, first, cq_s, engine_s = [], 0, None, 0.0, 0.0
    for path in files:
        with open(path, 'rb') as f:
            shape = _read_step(f.read())
        t0 = time.perf_counter()
        reference = cadquery_kinds(shape)
        t1 = time.perf_counter()
        found = engine_kinds(shape)
        t2 = time.perf_counter()
        prototype = new_kinds(shape)
        if first is None:
            first = t1 - t0                           # this call imported cadquery
        else:
            cq_s += t1 - t0
        engine_s += t2 - t1
        expected = list(reference.items())
        ok = list(found.items()) == expected and list(prototype.items()) == expected
        differ += not ok
        rows.append('| %s | %d | %s | %s | %.1f | %.1f |' % (
            os.path.relpath(path, os.path.commonpath(folders) if len(folders) > 1 else folders[0]).replace('\\', '/'),
            sum(reference.values()), ', '.join('%s %d' % kv for kv in reference.items()),
            'yes' if ok else '**NO: engine %s, prototype %s**' % (dict(found), dict(prototype)),
            1000 * (t1 - t0), 1000 * (t2 - t1)))
    print('# face_kinds: the same counts as cadquery?\n')
    print('Engine: %s (its face_kinds %s cadquery).\n' % (os.path.abspath(engine),
                                                         'imports' if engine_uses_cadquery else 'does not import'))
    print('%d STEP files, %d where the engine\'s face_kinds or the prototype differs from cadquery\'s count in kinds, '
          'counts or order. Counting (after the import): cadquery %.2f s, the engine %.2f s (the first cadquery '
          'call, %.2f s, imported cadquery).\n' % (len(files), differ, cq_s, engine_s, first or 0.0))
    print('| file | faces | kinds (in order) | same | cadquery ms | engine ms |')
    print('|---|---|---|---|---|---|')
    print('\n'.join(rows))
    return 1 if differ else 0


def dlls():
    import ctypes
    from ctypes import wintypes
    psapi, kernel32 = ctypes.WinDLL('psapi'), ctypes.WinDLL('kernel32')
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD,
                                         ctypes.POINTER(wintypes.DWORD)]
    psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    process = kernel32.GetCurrentProcess()
    modules = (wintypes.HMODULE * 8192)()
    needed = wintypes.DWORD()
    psapi.EnumProcessModules(process, modules, ctypes.sizeof(modules), ctypes.byref(needed))
    name = ctypes.create_unicode_buffer(2048)
    out = set()
    for i in range(min(needed.value // ctypes.sizeof(wintypes.HMODULE), len(modules))):
        psapi.GetModuleFileNameExW(process, modules[i], name, len(name))
        out.add(os.path.basename(name.value).lower())
    return out


def state():
    """What a later computation in this process could depend on, as plain values."""
    import ctypes
    import decimal
    import gc
    import locale
    import random
    import warnings

    import numpy as np
    from OCP.BOPAlgo import BOPAlgo_Options
    from OCP.Interface import Interface_Static
    from OCP.OSD import OSD_Parallel, OSD_ThreadPool
    from OCP.STEPControl import STEPControl_Controller

    STEPControl_Controller.Init_s()                   # registers the STEP settings (the engine's first writer does)
    crt = ctypes.CDLL('ucrtbase')
    crt._controlfp.argtypes, crt._controlfp.restype = [ctypes.c_uint, ctypes.c_uint], ctypes.c_uint
    return {
        'step_settings': {name: Interface_Static.CVal_s(name) for name in STEP_SETTINGS
                          if Interface_Static.IsPresent_s(name)},
        'occt_parallel_booleans': bool(BOPAlgo_Options.GetParallelMode_s()),
        'occt_own_threads': bool(OSD_Parallel.ToUseOcctThreads_s()),
        'occt_pool_threads': OSD_ThreadPool.DefaultPool_s().NbThreads(),
        'fp_control_word': crt._controlfp(0, 0),
        'numpy_errors': np.geterr(),
        'numpy_print': repr(np.get_printoptions()),
        'numpy_random': hashlib.sha256(repr(np.random.get_state()).encode()).hexdigest(),
        'python_random': hashlib.sha256(repr(random.getstate()).encode()).hexdigest(),
        'recursion_limit': sys.getrecursionlimit(),
        'switch_interval': sys.getswitchinterval(),
        'gc_threshold': list(gc.get_threshold()),
        'locale': locale.setlocale(locale.LC_ALL, None),
        'warning_filters': [repr(f) for f in warnings.filters],
        'decimal': repr(decimal.getcontext()),
        'environment': dict(os.environ),
    }


def import_once(engine):
    sys.path.insert(0, os.path.abspath(engine))
    sys.path.insert(0, os.path.join(HERE, '..', '..', 'harness'))
    from winproc import own_facts
    for name in WARM:
        __import__(name)
    before, modules, libraries = state(), set(sys.modules), dlls()
    facts0, t0, c0 = own_facts(), time.perf_counter(), time.process_time()
    import cadquery  # noqa: F401
    t1, c1, facts1 = time.perf_counter(), time.process_time(), own_facts()
    after = state()
    changed = {key: [before[key], after[key]] for key in before if before[key] != after[key]}
    if 'environment' in changed:
        a, b = before['environment'], after['environment']
        changed['environment'] = {k: [a.get(k), b.get(k)] for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}
    print(json.dumps({
        'wall_s': t1 - t0, 'cpu_s': c1 - c0,
        'working_set_added_mb': (facts1[0] - facts0[0]) / 2 ** 20, 'committed_added_mb': (facts1[2] - facts0[2]) / 2 ** 20,
        'changed': changed,
        'new_packages': sorted({m.split('.')[0] for m in set(sys.modules) - modules}),
        'new_dlls': sorted(dlls() - libraries),
    }))


def imports(engine, times):
    runs = []
    for _ in range(times):
        out = subprocess.run([sys.executable, '-I', '-B', os.path.abspath(__file__), '_import_once', '--engine', engine],
                             capture_output=True, text=True, check=True)
        runs.append(json.loads(out.stdout.strip().splitlines()[-1]))
    summary = {key: {'median': statistics.median(r[key] for r in runs), 'min': min(r[key] for r in runs),
                     'max': max(r[key] for r in runs)}
               for key in ('wall_s', 'cpu_s', 'working_set_added_mb', 'committed_added_mb')}
    summary['runs'] = times
    summary['changed_in_any_run'] = [r['changed'] for r in runs if r['changed']]
    summary['new_packages'] = runs[0]['new_packages']
    summary['new_dlls'] = runs[0]['new_dlls']
    print(json.dumps(summary, indent=1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('mode', choices=['same', 'import', '_import_once'])
    ap.add_argument('--engine', required=True)
    ap.add_argument('--times', type=int, default=5)
    ap.add_argument('folders', nargs='*')
    a = ap.parse_args()
    if a.mode == 'same':
        sys.exit(same(a.engine, a.folders))
    if a.mode == 'import':
        imports(a.engine, a.times)
    else:
        import_once(a.engine)


if __name__ == '__main__':
    main()
