"""How often the STL-surface route projects the same point onto the same rolling-ball fillet surface, and what it costs.

usage: python -I pipe_uv_repeats.py <perf_engine.py arguments>       one rebuild, as perf_engine.py runs it, recorded
       python -I pipe_uv_repeats.py summarize <run folder> ...       the table, from the runs' pipe_uv.json

rebuild_pipes.PipeGeometry is kept from one attempt to the next (rebuild_patches._assemble's pipe_geometry), and each
round's _assemble projects points onto its B-spline surface again: `uv` (GeomAPI_ProjectPointOnSurf, which builds its
search afresh on every call) and `param` (onto a contact curve). Each call is recorded with its time and whether the
same point (its exact bytes) went to the same geometry object before, in this round or an earlier one: the time a
memo on the geometry object would save. The geometry objects are kept alive here, so their ids stay their own.
Writes <out>/pipe_uv.json beside profile.json; the result is the same as without the recording.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CALLS = []
_SEEN = set()
_KEEP = []


def install():
    import numpy as np

    import flatface.rebuild_pipes as pipes

    def recorded(name, original):
        def method(self, point):
            key = (id(self), name, np.asarray(point, dtype=float).tobytes())
            repeat = key in _SEEN
            if not repeat:
                _SEEN.add(key)
                _KEEP.append(self)
            start = time.perf_counter()
            try:
                return original(self, point)
            finally:
                CALLS.append((name, repeat, time.perf_counter() - start))
        return method

    for name in ('uv', 'param'):
        original = getattr(pipes.PipeGeometry, name)
        if name == 'param':
            def param(self, which, point, original=original):
                key = (id(self), 'param', which, np.asarray(point, dtype=float).tobytes())
                repeat = key in _SEEN
                if not repeat:
                    _SEEN.add(key)
                    _KEEP.append(self)
                start = time.perf_counter()
                try:
                    return original(self, which, point)
                finally:
                    CALLS.append(('param', repeat, time.perf_counter() - start))
            pipes.PipeGeometry.param = param
        else:
            pipes.PipeGeometry.uv = recorded(name, original)


def record(argv):
    sys.path.insert(0, str(HERE))
    import perf_engine

    instrument = perf_engine.instrument

    def instrument_and_record():
        wrapped = instrument()
        install()
        return wrapped
    perf_engine.instrument = instrument_and_record
    sys.argv = [str(HERE / 'perf_engine.py')] + argv
    perf_engine.main()
    out = Path(argv[argv.index('--out') + 1])
    totals = {}
    for name, repeat, seconds in CALLS:
        t = totals.setdefault(name, {'calls': 0, 'seconds': 0.0, 'repeats': 0, 'repeat_seconds': 0.0})
        t['calls'] += 1
        t['seconds'] += seconds
        if repeat:
            t['repeats'] += 1
            t['repeat_seconds'] += seconds
    (out / 'pipe_uv.json').write_text(json.dumps({'totals': totals}, indent=1), encoding='utf-8')


def summarize(folders):
    print('| part | uv calls | uv s | uv repeats | their s | param calls | param s | param repeats | their s |')
    print('|---|---|---|---|---|---|---|---|---|')
    for folder in folders:
        for path in sorted(Path(folder).glob('*/run/pipe_uv.json')):
            totals = json.loads(path.read_text(encoding='utf-8'))['totals']
            uv = totals.get('uv', {'calls': 0, 'seconds': 0.0, 'repeats': 0, 'repeat_seconds': 0.0})
            pa = totals.get('param', {'calls': 0, 'seconds': 0.0, 'repeats': 0, 'repeat_seconds': 0.0})
            print('| %s | %d | %.2f | %d | %.2f | %d | %.2f | %d | %.2f |' % (
                path.parents[1].name, uv['calls'], uv['seconds'], uv['repeats'], uv['repeat_seconds'],
                pa['calls'], pa['seconds'], pa['repeats'], pa['repeat_seconds']))


if __name__ == '__main__':
    if sys.argv[1:2] == ['summarize']:
        summarize(sys.argv[2:])
    else:
        record(sys.argv[1:])
