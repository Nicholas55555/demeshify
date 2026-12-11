"""The time and memory face_kinds without cadquery saves, part by part: two run_engine_profiles.py runs.

usage: python -I -B gain_table.py <run A (before)> <run B (after)>
Markdown on stdout: per part, the rebuild's wall and CPU time (the engine's imports left out, as perf_engine.py
times it), face_kinds' own time, and the process's peak working set and peak committed memory.
"""
import glob
import json
import os
import sys


def facts(run):
    out = {}
    for d in sorted(glob.glob(os.path.join(run, '[0-9][0-9][0-9]'))):
        p, j = os.path.join(d, 'run', 'profile.json'), os.path.join(d, 'job.json')
        if not (os.path.exists(p) and os.path.exists(j)):
            continue
        profile, job = json.load(open(p, encoding='utf-8')), json.load(open(j, encoding='utf-8'))
        kinds = profile['functions'].get('rebuild_kernel.face_kinds', {})
        out[os.path.basename(d)] = {
            'label': profile['label'], 'route': profile['route'], 'wall': profile['rebuild_wall_s'],
            'cpu': profile['rebuild_cpu_s'], 'kinds_wall': kinds.get('wall', 0.0), 'kinds_cpu': kinds.get('cpu', 0.0),
            'ws': job['sampled_peak_ws_bytes'] / 2 ** 20, 'commit': job['peak_process_commit_bytes'] / 2 ** 20}
    return out


def main():
    a, b = facts(sys.argv[1]), facts(sys.argv[2])
    keys = sorted(set(a) & set(b))
    print('| part | route | rebuild wall s | rebuild CPU s | face_kinds wall s | face_kinds CPU s | peak working set MB '
          '| peak committed MB |')
    print('|---|---|---|---|---|---|---|---|')
    sums = {k: [0.0, 0.0] for k in ('wall', 'cpu', 'kinds_wall', 'kinds_cpu')}
    for k in keys:
        x, y = a[k], b[k]
        for s in sums:
            sums[s][0] += x[s]
            sums[s][1] += y[s]
        print('| %s | %s | %.1f -> %.1f | %.1f -> %.1f | %.2f -> %.3f | %.2f -> %.3f | %.0f -> %.0f | %.0f -> %.0f |' % (
            x['label'], x['route'], x['wall'], y['wall'], x['cpu'], y['cpu'], x['kinds_wall'], y['kinds_wall'],
            x['kinds_cpu'], y['kinds_cpu'], x['ws'], y['ws'], x['commit'], y['commit']))
    print('| **sum (%d parts)** | | %.1f -> %.1f | %.1f -> %.1f | %.2f -> %.3f | %.2f -> %.3f | | |' % (
        len(keys), *sums['wall'], *sums['cpu'], *sums['kinds_wall'], *sums['kinds_cpu']))


if __name__ == '__main__':
    main()
