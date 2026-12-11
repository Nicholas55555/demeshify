"""Run one feature-rebuild script with some of its functions timed (wall, CPU of all threads, calls, self time).

usage: python -I perf_script.py --dir <feature-rebuild folder> --script splice.py --out <timings.json>
                                [--wrap module.function,module.function ...] -- <the script's own arguments>
The script is imported as a module from --dir (nothing in the folder is changed), the listed functions are wrapped
there and wherever they were imported by name, and its main() runs with the given arguments. Default --wrap: the
frlib measuring functions, the OpenCascade booleans used by splice.py, and every top-level function of the script.
"""
import argparse
import functools
import importlib
import inspect
import json
import os
import sys
import time

STATS, STACK = {}, []


def wrap(name, fn):
    s = STATS.setdefault(name, {'calls': 0, 'wall': 0.0, 'cpu': 0.0, 'self': 0.0})

    @functools.wraps(fn)
    def inner(*a, **k):
        frame = [0.0]
        STACK.append(frame)
        w0, c0 = time.perf_counter(), time.process_time()
        try:
            return fn(*a, **k)
        finally:
            dw = time.perf_counter() - w0
            STACK.pop()
            s['calls'] += 1
            s['wall'] += dw
            s['cpu'] += time.process_time() - c0
            s['self'] += dw - frame[0]
            if STACK:
                STACK[-1][0] += dw
    inner.__perf_original__ = fn
    return inner


class TimedClass:
    """an OpenCascade algorithm class whose Build() is timed (the constructor and Build of BRepAlgoAPI_*)."""


def wrap_build(name, cls):
    original = cls.Build

    def build(self, *a, **k):
        return timed(self, *a, **k)
    timed = wrap(name + '.Build', original)
    try:
        cls.Build = build
        return True
    except (TypeError, AttributeError):
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dir', required=True)
    ap.add_argument('--script', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--wrap', default='')
    argv = sys.argv[1:]
    cut = argv.index('--') if '--' in argv else len(argv)
    a = ap.parse_args(argv[:cut])
    rest = argv[cut + 1:]
    folder = os.path.abspath(a.dir)
    sys.path.insert(0, folder)
    name = os.path.splitext(a.script)[0]
    module = importlib.import_module(name)
    targets = [t for t in a.wrap.split(',') if t]
    if not targets:
        targets = ['frlib.points_to_faces_exact', 'frlib.surface_misses', 'frlib.points_to_mesh', 'frlib.tessellate',
                   'frlib.check', 'frlib.read_step', 'frlib.write_step', 'frlib.read_stl', 'frlib.stated_gaps',
                   'sharp.unify']
        targets += ['%s.%s' % (name, f) for f, v in vars(module).items()
                    if inspect.isfunction(v) and v.__module__ == name and f != 'main']
    originals = {}
    for t in targets:
        mod_name, fn_name = t.rsplit('.', 1)
        mod = importlib.import_module(mod_name)
        fn = getattr(mod, fn_name, None)
        if fn is None or not callable(fn):
            continue
        w = wrap(t, fn)
        setattr(mod, fn_name, w)
        originals[id(fn)] = (fn, w)
    for mod in list(sys.modules.values()):
        if mod is None or not getattr(mod, '__file__', None) or not os.path.abspath(mod.__file__).startswith(folder):
            continue
        for attr, value in list(vars(mod).items()):
            hit = originals.get(id(value))
            if hit is not None and hit[0] is value:
                setattr(mod, attr, hit[1])
    # the booleans' Build (OCP classes may refuse new attributes: then only their callers are timed)
    try:
        from OCP import BRepAlgoAPI
        for cls_name in ('BRepAlgoAPI_Cut', 'BRepAlgoAPI_Common', 'BRepAlgoAPI_Fuse', 'BRepAlgoAPI_Splitter'):
            wrap_build(cls_name, getattr(BRepAlgoAPI, cls_name))
    except ImportError:
        pass
    sys.argv = [os.path.join(folder, a.script)] + rest
    t0, c0 = time.perf_counter(), time.process_time()
    code = 0
    try:
        module.main()
    except SystemExit as exc:
        code = exc.code
    out = {'script': a.script, 'args': rest, 'exit': code, 'wall_s': round(time.perf_counter() - t0, 3),
           'cpu_s': round(time.process_time() - c0, 3),
           'functions': dict(sorted(STATS.items(), key=lambda kv: -kv[1]['wall']))}
    json.dump(out, open(a.out, 'w'), indent=1)
    sys.exit(code if isinstance(code, int) else 1)


if __name__ == '__main__':
    main()
