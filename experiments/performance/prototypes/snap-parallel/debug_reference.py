"""Why does the parallel prototype's helper not reproduce round 5's drawing without the pass?

usage: python -I debug_reference.py <engine folder> <stl> <out folder> [--snap 0|1]
Runs the whole rebuild of one part in this process (workers 1) with the given engine and FLATFACE_DESIGN_SNAP, and
records every tier build_on_mesh tries: its label, whether rolling-ball pipes were on, and the full traceback of any
exception the tier caught. With --snap 0 this is the drawing the prototype's helper makes (the same engine with the
pass off), in this process instead of a helper: if it succeeds here where the helper failed, the helper's inputs
differ; if it fails here too, the engine with the pass off is not round 5's drawing without the pass.
"""
import json
import os
import sys
import traceback
from pathlib import Path


def main():
    engine, stl, out = sys.argv[1:4]
    snap = sys.argv[sys.argv.index('--snap') + 1] if '--snap' in sys.argv else '0'
    parallel = sys.argv[sys.argv.index('--parallel') + 1] if '--parallel' in sys.argv else '0'
    os.environ['FLATFACE_DESIGN_SNAP'] = snap
    os.environ['FLATFACE_DESIGN_PARALLEL'] = parallel
    sys.path.insert(0, str(Path(engine).resolve()))
    import flatface.rebuild as rebuild
    import flatface.rebuild_patches as rp
    caught = []

    # every exception a tier catches goes through problems.append: record the traceback there (the module's source is
    # compiled again with `problems = _DebugProblems()`; nothing on disk changes)
    class Problems(list):
        def append(self, item):
            caught.append({'problem': item, 'traceback': traceback.format_exc()})
            super().append(item)
    import inspect
    text = inspect.getsource(rp)
    marker = '    problems = []\n'
    assert text.count(marker) == 1
    patched = text.replace(marker, '    problems = _DebugProblems()\n')
    code = compile(patched, rp.__file__, 'exec')
    rp.__dict__['_DebugProblems'] = Problems
    exec(code, rp.__dict__)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    options = {**rebuild.DEFAULT_OPTIONS, 'stl': str(Path(stl).resolve()), 'units': 'mm', 'max_deviation_mm': 0.1,
               'max_triangles': 150_000, 'timeout_seconds': 1800.0, 'memory_mib': 4096, 'workers': 1}
    (out / 'request.json').write_text(json.dumps({**options, 'analyze': False}), encoding='utf-8')
    report = rebuild.execute_rebuild(out, options)
    om = report.get('stages', {}).get('on_mesh', {})
    result = {'snap': snap, 'tier': om.get('tier'), 'faces': report.get('stages', {}).get('result', {}).get('faces'),
              'earlier_tiers_failed': om.get('earlier_tiers_failed'), 'caught': caught}
    (out / 'debug.json').write_text(json.dumps(result, indent=1), encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'caught'}, indent=1))
    for c in caught:
        print('---', c['problem'])
        print(c['traceback'])


if __name__ == '__main__':
    main()
