"""Why the STL-surface route goes round so often: every round of one rebuild, recorded.

usage: python -I -B diagnose_rounds.py --engine <engine folder> --stl <stl> --out <new folder> [--workers 1]
                                       [--timeout 1800] [--cprofile]

The engine copy runs in this process (workers 1, as perf_engine.py runs it) with its STL-surface route watched:
- a round is one call of rebuild_patches._plan and the _assemble after it (build_on_mesh's loop);
- an attempt is one pass of _plan's own loop (it calls state.restore() at the start of each);
- every give_up and release, with what it changed in the state (the rung of the easing ladder the patch moved to);
- what changed in the state between attempts, whatever changed it;
- each _assemble: accepted, or the patch the kernel rejected, the reason and the line that raised it;
- per round, the time in _plan, _assemble and the helpers they call.
Nothing the engine computes is changed. Writes <out>/rounds.json, <out>/report.json and result.step (the engine's
own), and with --cprofile <out>/profile.pstats.
"""
from __future__ import annotations

import argparse
import functools
import json
import os
import sys
import time
import traceback
from pathlib import Path

LADDER = ('meshed', 'sparing', 'unspared', 'thick', 'blunt', 'plain', 'loose', 'cut', 'exact', 'corners', 'dropped')
HELPERS = ('_outline', '_outline_reused', '_fit_stack', '_flats', '_place', '_feature_sizes', '_sphere_axes', '_blend_radii',
           '_settle_pipe_corners', '_pipe_band', '_without_all_teeth', '_without_teeth', '_clear_strips',
           '_interfering', '_set_aside', 'merge_faces', 'shape_metrics')


def snapshot(state):
    """The state's easing ladder as plain, comparable values."""
    if state is None:
        return {}
    return {
        'meshed': {n: dict(v) for n, v in state.meshed.items() if v},
        'sparing': {n: dict(v) for n, v in state.sparing.items() if v},
        'unspared': set(state.unspared), 'thick': set(state.thick), 'blunt': set(state.blunt),
        'plain': set(state.plain), 'loose': set(state.loose), 'cut': set(state.cut), 'exact': set(state.exact),
        'corners': set(state.corners), 'dropped': set(state.dropped),
        'removed': sum(len(r) for r in state.removed), 'frozen': int(state.frozen.sum()),
        'candidates': len(state.candidates) if state.candidates is not None else 0,
    }


def changes(before, after):
    """What moved between two snapshots: {field: [patch numbers]} and the counts that changed."""
    out = {}
    for key in LADDER:
        a, b = before.get(key, set()), after.get(key, set())
        if isinstance(a, dict):
            moved = sorted(n for n in set(a) | set(b) if a.get(n) != b.get(n))
        else:
            moved = sorted(set(b) - set(a))
            gone = sorted(set(a) - set(b))
            if gone:
                out[key + '-'] = gone
        if moved:
            out[key] = moved
    for key in ('removed', 'frozen', 'candidates'):
        if before.get(key) != after.get(key):
            out[key] = [before.get(key), after.get(key)]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--engine', required=True)
    ap.add_argument('--stl', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--workers', type=int, default=1)
    ap.add_argument('--timeout', type=float, default=1800.0)
    ap.add_argument('--cprofile', action='store_true')
    a = ap.parse_args()
    engine = str(Path(a.engine).resolve())
    sys.path.insert(0, engine)
    import flatface.rebuild as rebuild
    import flatface.rebuild_patches as rp
    assert Path(rp.__file__).resolve().is_relative_to(Path(engine)), rp.__file__

    rounds = []                                       # one record per _plan call
    tiers = []                                        # one record per _State made (a tier of build_on_mesh)
    where = {'state': None, 'round': None, 'in_plan': False, 'phase': 'outside'}

    def new_round():
        record = {'round': len(rounds), 'tier': len(tiers) - 1, 'attempts': [], 'plan_s': 0.0, 'assemble_s': None,
                  'assemble': None, 'after': [], 'helpers': {}, 'helper_calls': {}}
        rounds.append(record)
        where['round'] = record
        return record

    # tiers: a new _State is a new drawing
    original_init = rp._State.__init__

    @functools.wraps(original_init)
    def state_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        tiers.append({'tier': len(tiers), 'first_round': len(rounds)})
        where['state'] = self
    rp._State.__init__ = state_init

    # attempts: _plan calls state.restore() at the start of each
    original_restore = rp._State.restore

    @functools.wraps(original_restore)
    def restore(self):
        record = where['round']
        now = time.perf_counter()
        if record is not None and where['in_plan']:
            if record['attempts']:
                last = record['attempts'][-1]
                last['s'] = now - last['t0']
                last['changed'] = changes(last['start'], snapshot(self))
                del last['start']
            record['attempts'].append({'t0': now, 'start': snapshot(self), 'give_ups': []})
        return original_restore(self)
    rp._State.restore = restore

    # give_up and release, with the rung they moved patches to (top-level calls only: a give_up that calls unspare or
    # cut_back is one entry, whose `changed` holds what those did)
    depth = [0]

    def watch(method_name):
        original = getattr(rp._State, method_name)

        @functools.wraps(original)
        def wrapped(self, *args, **kwargs):
            if depth[0]:
                return original(self, *args, **kwargs)
            depth[0] += 1
            before = snapshot(self)
            try:
                result = original(self, *args, **kwargs)
            finally:
                depth[0] -= 1
            record = where['round']
            number = int(args[0]) if args and method_name in ('give_up', 'cut_back', 'unspare') else None
            if method_name in ('give_up', 'cut_back'):
                reason = args[1] if len(args) > 1 else kwargs.get('reason')
            elif method_name == 'release':
                reason = args[4] if len(args) > 4 else kwargs.get('reason')
            else:
                reason = None
            entry = {'call': method_name, 'phase': where['phase'], 'number': number, 'reason': reason,
                     'flags': {k: (v if isinstance(v, (bool, int, str, type(None))) else len(v)) for k, v in kwargs.items()},
                     'changed': changes(before, snapshot(self))}
            if number is not None and self.candidates is not None and number < len(self.candidates):
                kind, _, ids = self.candidates[number]
                entry['kind'], entry['triangles'] = kind, int(len(ids))
            if record is not None:
                target = record['attempts'][-1]['give_ups'] if where['in_plan'] and record['attempts'] else record['after']
                target.append(entry)
            return result
        setattr(rp._State, method_name, wrapped)
    for name in ('give_up', 'release', 'cut_back', 'unspare'):
        watch(name)

    # helpers: time per round
    for name in HELPERS:
        module = rp
        if not hasattr(rp, name):
            continue
        original = getattr(module, name)

        def make(original, name):
            @functools.wraps(original)
            def timed(*args, **kwargs):
                t0 = time.perf_counter()
                try:
                    return original(*args, **kwargs)
                finally:
                    record = where['round']
                    if record is not None:
                        record['helpers'][name] = record['helpers'].get(name, 0.0) + time.perf_counter() - t0
                        record['helper_calls'][name] = record['helper_calls'].get(name, 0) + 1
            return timed
        setattr(module, name, make(original, name))

    original_plan = rp._plan

    @functools.wraps(original_plan)
    def plan(*args, **kwargs):
        record = new_round()
        where['in_plan'], where['phase'] = True, 'plan'
        t0 = time.perf_counter()
        try:
            return original_plan(*args, **kwargs)
        finally:
            now = time.perf_counter()
            record['plan_s'] = now - t0
            if record['attempts']:
                last = record['attempts'][-1]
                last['s'] = now - last['t0']
                last['changed'] = changes(last.pop('start'), snapshot(where['state']))
            for attempt in record['attempts']:
                attempt.pop('t0', None)
            where['in_plan'], where['phase'] = False, 'after-plan'
    rp._plan = plan

    original_assemble = rp._assemble
    crowded_log = None
    if hasattr(rp, '_DEBUG_CROWDED'):                 # a diagnosis copy of the engine: every crowded vertex per round
        crowded_log = rp._DEBUG_CROWDED = []

    @functools.wraps(original_assemble)
    def assemble(*args, **kwargs):
        record = where['round']
        where['phase'] = 'assemble'
        seen = len(crowded_log) if crowded_log is not None else 0
        t0 = time.perf_counter()
        try:
            result = original_assemble(*args, **kwargs)
            record['assemble'] = {'outcome': 'built'}
            where['phase'] = 'after-assemble'
            return result
        except Exception as exc:
            frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename.endswith('rebuild_patches.py')]
            last = frames[-1] if frames else None
            record['assemble'] = {'outcome': type(exc).__name__, 'reason': str(exc),
                                  'numbers': list(getattr(exc, 'numbers', None) or []),
                                  'detail': {k: (v if isinstance(v, (bool, int, float, str, type(None))) else repr(v)[:80])
                                             for k, v in (getattr(exc, 'detail', None) or {}).items()},
                                  'raised_at': [last.name, last.lineno] if last else None}
            state = where['state']
            kinds = []
            for number in record['assemble']['numbers']:
                if state is not None and state.candidates is not None and number < len(state.candidates):
                    kinds.append([number, state.candidates[number][0], int(len(state.candidates[number][2]))])
            record['assemble']['patches'] = kinds
            where['phase'] = 'after-reject'
            raise
        finally:
            record['assemble_s'] = time.perf_counter() - t0
            if crowded_log is not None and len(crowded_log) > seen:
                record['crowded'] = crowded_log[seen]
    rp._assemble = assemble

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=False)
    options = {**rebuild.DEFAULT_OPTIONS, 'stl': str(Path(a.stl).resolve()), 'units': 'mm', 'max_deviation_mm': 0.1,
               'max_triangles': 150_000, 'timeout_seconds': a.timeout, 'memory_mib': 4096, 'workers': a.workers}
    profiler = None
    if a.cprofile:
        import cProfile
        profiler = cProfile.Profile()
        profiler.enable()
    t0 = time.perf_counter()
    report = rebuild.execute_rebuild(out, options)
    wall = time.perf_counter() - t0
    if profiler is not None:
        profiler.disable()
        profiler.dump_stats(str(out / 'profile.pstats'))

    def plain(value):
        if isinstance(value, set):
            return sorted(value)
        if isinstance(value, dict):
            return {str(k): plain(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [plain(v) for v in value]
        if hasattr(value, 'item'):
            return value.item()
        return value
    result = report.get('stages', {}).get('result', {})
    (out / 'rounds.json').write_text(json.dumps(plain({
        'stl': str(Path(a.stl).resolve()), 'engine': engine, 'wall_s': wall, 'status': report.get('status'),
        'route': result.get('route'), 'faces': result.get('faces'), 'tiers': tiers, 'rounds': rounds}), indent=1),
        encoding='utf-8')
    print('%s: %s, %s faces, %d rounds, %.1f s' % (Path(a.stl).name, report.get('status'), result.get('faces'),
                                                  len(rounds), wall), flush=True)


if __name__ == '__main__':
    main()
