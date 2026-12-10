"""Tabulate a run folder (out of run_parts.sh) as markdown.

usage: python -I summarize.py <run dir> [<out.md>]
"""
import glob
import json
import os
import sys
from collections import Counter


def reason_kind(v):
    import re
    if v[0].isdigit():
        return 'several boundary loops'
    for key in ('area changes', 'fit misses a vertex', 'face strays', 'face normal disagrees', 'border curve strays',
                'border curve lies', 'border curve:', 'pinched boundary', 'faulty face', 'edge off its faces',
                'corners', 'error', 'a side without pieces', 'only', 'leaves face', 'tangent to kept face',
                'face creases'):
        if v.startswith(key):
            return 'leaves a neighbour a sliver' if key == 'leaves face' else key.rstrip(':')
    return re.sub(r'[0-9.]+', '#', v)


def v0516_seconds(part):
    """The packaged v0.5.16 run's time for the part (worker_elapsed_seconds of its report)."""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, '..', '..', '..', 'verification', 'v0.5.16-preview', 'desktop-cold-real-parts', part,
                        'report.json')
    try:
        return '%.1f' % json.load(open(path, encoding='utf-8'))['worker_elapsed_seconds']
    except Exception:
        return '-'


def fmt_um(x):
    return '%.2f' % (x * 1000) if x is not None else '-'


def main():
    # several run folders may be given; a later one replaces an earlier one part by part
    args = sys.argv[1:]
    out = None
    if args and args[-1].endswith('.md'):
        out = args.pop()
    runs = args
    rows = []
    reasons = Counter()
    found = {}
    for run in runs:
        for mpath in glob.glob(os.path.join(run, '*.measure.json')):
            found[os.path.basename(mpath)[:-len('.measure.json')]] = (run, mpath)
    for part in sorted(found):
        run, mpath = found[part]
        with open(mpath, encoding='utf-8') as fh:
            before, after = json.load(fh)
        ppath = os.path.join(run, part + '.pass.json')
        pas = json.load(open(ppath, encoding='utf-8')) if os.path.exists(ppath) else {}
        for v in pas.get('refused', {}).values():
            reasons[reason_kind(v)] += 1
        for v in pas.get('split', {}).values():
            reasons['(cut in two after: %s)' % reason_kind(v)] += 1
        rows.append((part, before, after, pas))
    lines = []
    lines.append('| part | faces v0.5.16 | faces | triangles v0.5.16 | triangles | gap edges v0.5.16 | gap edges | largest gap mm | '
                 'STL vertex max um (v0.5.16) | p95 um (v0.5.16) | valid, closed, solids as v0.5.16 | volume change mm3 | slivers (v0.5.16) | '
                 'zero-length edges | patches done / refused | pass s (v0.5.16 run s) |')
    lines.append('|' + '---|' * 16)
    tot = Counter()
    for part, b, a, p in rows:
        done = sum(p.get('modes', {}).values())
        lines.append('| %s | %d | %d | %d | %d | %d | %d | %.4f | %s (%s) | %s (%s) | %s | %+.4f | %d (%d) | %d | %d / %d | %s |' % (
            part, b['faces'], a['faces'], b['triangles'], a['triangles'], b['edges_gap'], a['edges_gap'], a['edge_tol_max'],
            fmt_um(a['dist_max']), fmt_um(b['dist_max']), fmt_um(a['dist_p95']), fmt_um(b['dist_p95']),
            'yes' if (a['valid'] and a['closed'] and a['solids'] == b['solids']) else 'NO', a['volume'] - b['volume'],
            a['slivers'], b['slivers'], a['zero_length_edges'], done, len(p.get('refused', {})),
            '%s (%s)' % (p.get('seconds', '-'), v0516_seconds(part))))
        for k in ('faces', 'triangles', 'edges_gap'):
            tot[k + '_b'] += b[k]
            tot[k + '_a'] += a[k]
        tot['done'] += done
        tot['refused'] += len(p.get('refused', {}))
    lines.append('| **total** | **%d** | **%d** | **%d** | **%d** | **%d** | **%d** | | | | | | | | **%d / %d** | |' % (
        tot['faces_b'], tot['faces_a'], tot['triangles_b'], tot['triangles_a'], tot['edges_gap_b'], tot['edges_gap_a'],
        tot['done'], tot['refused']))
    lines.append('')
    lines.append('Refusals by reason: ' + ', '.join('%s %d' % (k, v) for k, v in reasons.most_common()))
    text = '\n'.join(lines)
    print(text)
    if out:
        with open(out, 'w', encoding='utf-8') as fh:
            fh.write(text + '\n')


if __name__ == '__main__':
    main()
