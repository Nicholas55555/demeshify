"""Where rebuild_patches._assemble spends its time: self time per line of rebuild_patches.py and the call made there.

usage: python -I assemble_costs.py <perf_engine.py arguments>        one rebuild, as perf_engine.py runs it, traced
       python -I assemble_costs.py summarize <run folder> [top]      the table, from the runs' assemble_costs.json

cProfile loses its call stack in this engine on Python 3.12 (a profile of Right magazine has `_plan` with no caller and
no `_assemble` at all), so this uses sys.setprofile, switched on only while `_assemble` runs. Every event closes the
time since the last one onto the innermost open entry, so each entry gets its own (self) time:
- a function of rebuild_patches.py (the nested helpers of `_assemble` included): ('line', function, the line it is on
  when the time is closed). Calling a class gives no event (a constructor of OCP's, such as BRepCheck_Analyzer's,
  which does its whole check there), so its time lands on the line of the next event: its own line, or one after;
- a call into compiled code (OpenCascade through OCP, NumPy's C functions): ('c', calling function, line, callee);
- a Python function elsewhere (NumPy's Python layer, trimesh): ('ext', function, line, callee), under the line of
  rebuild_patches.py that called it, however deep.
The tracer's own cost lands on whichever entry is open, so many cheap calls look dearer than they are; a call that
takes milliseconds stands out by its time per call. Also recorded: each `_assemble` with its time and whether it
raised (a round the gap check or the kernel threw away). Writes <out>/assemble_costs.json beside profile.json.
"""
from __future__ import annotations

import json
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROUNDS = []
SELF = defaultdict(lambda: [0.0, 0])          # key -> [self seconds, calls], over all rounds
SELF_REJECTED = defaultdict(lambda: [0.0, 0])  # the same, in rounds that raised


def _name(fn):
    name = getattr(fn, '__name__', None) or repr(fn)
    owner = getattr(fn, '__self__', None)
    if owner is None or isinstance(owner, type(sys)):
        return name
    kind = (owner if isinstance(owner, type) else type(owner)).__name__
    return name if kind in ('PyCapsule', 'builtin_function_or_method') else kind + '.' + name


def install():
    import flatface.rebuild_patches as rp

    target = rp.__file__
    perf = time.perf_counter

    def traced(*args, **kwargs):
        table = defaultdict(lambda: [0.0, 0])
        stack = []                                 # [key, frame or None]
        last = [perf()]

        def tracer(frame, event, arg):
            now = perf()
            if stack:
                key, open_frame = stack[-1]
                if key[0] == 'py':
                    table[('line', key[1], open_frame.f_lineno)][0] += now - last[0]
                else:
                    table[key][0] += now - last[0]
            if event == 'call':
                code = frame.f_code
                if code.co_filename == target:
                    key = ('py', code.co_name, code.co_firstlineno)
                else:
                    caller = frame.f_back
                    while caller is not None and caller.f_code.co_filename != target:
                        caller = caller.f_back
                    key = ('ext', caller.f_code.co_name if caller else '?', caller.f_lineno if caller else 0,
                           code.co_name)
                table[key][1] += 1
                stack.append((key, frame))
            elif event == 'return':
                while stack and stack[-1][1] is not frame:
                    stack.pop()                    # a C entry left open by an exception
                if stack:
                    stack.pop()
            elif event == 'c_call':
                code = frame.f_code
                if code.co_filename == target:
                    key = ('c', code.co_name, frame.f_lineno, _name(arg))
                else:
                    caller = frame
                    while caller is not None and caller.f_code.co_filename != target:
                        caller = caller.f_back
                    key = ('c', caller.f_code.co_name if caller else '?', caller.f_lineno if caller else 0,
                           code.co_name + ' > ' + _name(arg))
                table[key][1] += 1
                stack.append((key, None))
            elif event in ('c_return', 'c_exception'):
                if stack and stack[-1][1] is None:
                    stack.pop()
            last[0] = perf()

        start = perf()
        raised = None
        sys.setprofile(tracer)
        try:
            return original(*args, **kwargs)
        except BaseException as exc:
            raised = type(exc).__name__ + ': ' + str(exc)[:120]
            raise
        finally:
            sys.setprofile(None)
            seconds = perf() - start
            ROUNDS.append({'seconds': seconds, 'raised': raised})
            for key, (s, n) in table.items():
                SELF[key][0] += s
                SELF[key][1] += n
                if raised is not None:
                    SELF_REJECTED[key][0] += s
                    SELF_REJECTED[key][1] += n

    original = rp._assemble
    rp._assemble = traced


def record(argv):
    sys.path.insert(0, str(HERE))
    import perf_engine

    instrument = perf_engine.instrument

    def instrument_and_trace():
        wrapped = instrument()
        install()
        return wrapped
    perf_engine.instrument = instrument_and_trace
    sys.argv = [str(HERE / 'perf_engine.py')] + argv
    perf_engine.main()
    out = Path(argv[argv.index('--out') + 1])

    def rows(table):
        return sorted(([list(key), round(s, 6), n] for key, (s, n) in table.items()), key=lambda r: -r[1])
    (out / 'assemble_costs.json').write_text(json.dumps(
        {'rounds': ROUNDS, 'self': rows(SELF), 'self_in_rejected_rounds': rows(SELF_REJECTED)}, indent=0),
        encoding='utf-8')


def summarize(folder, top=40):
    for path in sorted(Path(folder).glob('*/run/assemble_costs.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        rounds = data['rounds']
        total = sum(r['seconds'] for r in rounds)
        rejected = sum(r['seconds'] for r in rounds if r['raised'])
        print(f'## {path.parents[1].name}: {len(rounds)} assemblies, {total:.1f} s traced '
              f'({sum(1 for r in rounds if r["raised"])} raised: {rejected:.1f} s)\n')
        print('| self s | share | calls | ms per call | where (function, line) | what |')
        print('|---|---|---|---|---|---|')
        whole = sum(s for _, s, _ in data['self']) or 1.0
        for key, s, n in data['self'][:top]:
            kind = key[0]
            where = f'{key[1]}:{key[2]}' if kind in ('c', 'ext', 'line') else f'{key[1]} (from line {key[2]})'
            what = key[3] if kind in ('c', 'ext') else '(own Python; constructors)' if kind == 'line' else 'calls'
            per_call = f'{1000 * s / n:.3f}' if n else '-'
            print(f'| {s:.2f} | {100 * s / whole:.1f}% | {n or "-"} | {per_call} | {where} | {what} |')
        print()


if __name__ == '__main__':
    if sys.argv[1:2] == ['summarize']:
        summarize(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 40)
    else:
        record(sys.argv[1:])
