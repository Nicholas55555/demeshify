"""Which shape_metrics calls measure a solid that was measured before, what they cost, and what happened in between.

usage: python -I metrics_repeats.py <perf_engine.py arguments>       one rebuild, as perf_engine.py runs it, recorded
       python -I metrics_repeats.py summarize <run folder> ...       the table, from the runs' metrics.json

The rebuild is perf_engine.py's own (same options, same process layout), with three more wrappers put on after its own:
- volume_exact.shape_metrics: the call site, the solid (each one kept alive here, so its id stays its own), process CPU
  and wall time, and a fingerprint of the solid's exact content (rebuild_helper.to_binary: OpenCascade's binary format
  without triangles, so geometry, tolerances, flags and topology), timed on its own;
- rebuild._unchecked_step_bytes: each STEP written, and of which solid;
- OCP.BRepAlgoAPI.BRepAlgoAPI_Fuse built with arguments: a fuse that runs at once, in the kernel's default destructive
  mode (rebuild_kernel.fuse_and_unify's fallback), which may loosen tolerances inside the solids it is given.
They only read; the rebuild's result is the same as without them. Writes <out>/metrics.json beside profile.json.

The summary counts, among the calls made from rebuild.py (the ones a reuse in _build could answer):
- repeats: the same solid measured before from rebuild.py, both times without options;
- guarded repeats: those with no STEP written and no destructive fuse since that earlier measurement;
- changed: repeats whose solid's fingerprint differs from the earlier measurement's.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVENTS = []
_KEEP = []                    # every solid measured, kept alive so that no other solid can take its id
_INDEX = {}


def _object(shape):
    k = _INDEX.get(id(shape))
    if k is not None and _KEEP[k] is shape:
        return k
    _KEEP.append(shape)
    _INDEX[id(shape)] = len(_KEEP) - 1
    return len(_KEEP) - 1


def _site(frame):
    return '%s:%d:%s' % (Path(frame.f_code.co_filename).name, frame.f_lineno, frame.f_code.co_name)


def install():
    import OCP.BRepAlgoAPI as algo

    import flatface.rebuild as rebuild
    import flatface.volume_exact as volume_exact
    from flatface.rebuild_helper import to_binary

    measure = volume_exact.shape_metrics

    def recorded_metrics(shape, **options):
        site = _site(sys._getframe(1))
        w0, c0 = time.perf_counter(), time.process_time()
        fingerprint = hashlib.sha256(to_binary(shape)).hexdigest()[:16]
        w1, c1 = time.perf_counter(), time.process_time()
        event = {'what': 'measure', 'site': site, 'object': _object(shape), 'options': sorted(options),
                 'fingerprint': fingerprint, 'fingerprint_wall': w1 - w0, 'fingerprint_cpu': c1 - c0}
        try:
            metrics = measure(shape, **options)
            event['faces'] = metrics.get('faces')
            return metrics
        except BaseException as exc:
            event['raised'] = type(exc).__name__
            raise
        finally:
            event['wall'], event['cpu'] = time.perf_counter() - w1, time.process_time() - c1
            EVENTS.append(event)
    volume_exact.shape_metrics = recorded_metrics

    write = rebuild._unchecked_step_bytes

    def recorded_write(shape, *args, **kwargs):
        EVENTS.append({'what': 'step', 'site': _site(sys._getframe(1)), 'object': _object(shape)})
        return write(shape, *args, **kwargs)
    rebuild._unchecked_step_bytes = recorded_write

    fuse = algo.BRepAlgoAPI_Fuse

    def recorded_fuse(*args):
        if args:
            EVENTS.append({'what': 'destructive_fuse', 'site': _site(sys._getframe(1)),
                           'objects': [_INDEX.get(id(a)) for a in args]})
        return fuse(*args)
    algo.BRepAlgoAPI_Fuse = recorded_fuse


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
    (out / 'metrics.json').write_text(json.dumps({'events': EVENTS}, indent=0), encoding='utf-8')


def analyse(events):
    last = {}                 # object -> index of its last successful rebuild.py measurement without options
    rows = []
    for i, e in enumerate(events):
        if e['what'] != 'measure' or not e['site'].startswith('rebuild.py:'):
            continue
        prior = last.get(e['object']) if not e['options'] else None
        row = {'event': e, 'repeat': prior is not None, 'guarded': False, 'changed': False}
        if prior is not None:
            between = events[prior + 1:i]
            row['guarded'] = not any(x['what'] in ('step', 'destructive_fuse') for x in between)
            row['changed'] = events[prior]['fingerprint'] != e['fingerprint']
        rows.append(row)
        if not e['options'] and 'raised' not in e:
            last[e['object']] = i
    return rows


def summarize(folders):
    print('| part | calls in _build | their CPU s | repeats | repeat CPU s | repeat wall s | guarded | guarded CPU s '
          '| guarded wall s | changed | STEP writes | destructive fuses | fingerprint CPU s |')
    print('|---|---|---|---|---|---|---|---|---|---|---|---|---|')
    total = {}
    for folder in folders:
        for path in sorted(Path(folder).glob('*/run/metrics.json')):
            events = json.loads(path.read_text(encoding='utf-8'))['events']
            rows = analyse(events)
            line = {
                'calls': len(rows), 'cpu': sum(r['event']['cpu'] for r in rows),
                'repeats': sum(r['repeat'] for r in rows),
                'repeat_cpu': sum(r['event']['cpu'] for r in rows if r['repeat']),
                'repeat_wall': sum(r['event']['wall'] for r in rows if r['repeat']),
                'guarded': sum(r['guarded'] for r in rows),
                'guarded_cpu': sum(r['event']['cpu'] for r in rows if r['guarded']),
                'guarded_wall': sum(r['event']['wall'] for r in rows if r['guarded']),
                'changed': sum(r['changed'] for r in rows),
                'steps': sum(e['what'] == 'step' for e in events),
                'fuses': sum(e['what'] == 'destructive_fuse' for e in events),
                'fingerprint_cpu': sum(e.get('fingerprint_cpu', 0.0) for e in events),
            }
            for k, v in line.items():
                total[k] = total.get(k, 0) + v
            changed = [r['event']['site'] for r in rows if r['changed']]
            print('| %s | %d | %.2f | %d | %.2f | %.2f | %d | %.2f | %.2f | %d%s | %d | %d | %.2f |' % (
                path.parents[1].name, line['calls'], line['cpu'], line['repeats'], line['repeat_cpu'],
                line['repeat_wall'], line['guarded'], line['guarded_cpu'], line['guarded_wall'], line['changed'],
                (' (' + ', '.join(changed) + ')') if changed else '', line['steps'], line['fuses'],
                line['fingerprint_cpu']))
    if total:
        print('| all | %d | %.2f | %d | %.2f | %.2f | %d | %.2f | %.2f | %d | %d | %d | %.2f |' % (
            total['calls'], total['cpu'], total['repeats'], total['repeat_cpu'], total['repeat_wall'],
            total['guarded'], total['guarded_cpu'], total['guarded_wall'], total['changed'], total['steps'],
            total['fuses'], total['fingerprint_cpu']))


if __name__ == '__main__':
    if sys.argv[1:2] == ['summarize']:
        summarize(sys.argv[2:])
    else:
        record(sys.argv[1:])
