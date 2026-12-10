"""Where the gap at each rejected crowded vertex comes from: diagnose_rounds.py runs on an engine copy whose
_DEBUG_CROWDED hook records every crowded vertex with its edges and chords (local/engines/v060-diag).

usage: python -I -B crowded_edges.py <diag run folder> [...] [--json out.json]
For the vertex each gap rejection names: the gap stated there, its feature size, the chord that states the largest
gap (its length), the shortest edge kept in the solid at the vertex, and which of these it is:
- a longer chord: the gap comes from a chord longer than the short edge it is compared with;
- its own chord: the shortest edge's own chord states the gap;
- no chord: no straight edge at the vertex states it (a seam end, an oval's end, the vertex's own offset).
Markdown on stdout; with --json, every record.
"""
import json
import os
import statistics
import sys
from collections import Counter


def main():
    args = sys.argv[1:]
    out_json = None
    if '--json' in args:
        k = args.index('--json')
        out_json = args[k + 1]
        del args[k:k + 2]
    records = []
    for folder in args:
        with open(os.path.join(folder, 'rounds.json'), encoding='utf-8') as f:
            d = json.load(f)
        part = os.path.basename(os.path.normpath(folder))
        for r in d['rounds']:
            a = r['assemble'] or {}
            det = a.get('detail') or {}
            if not det.get('gap') or 'crowded' not in r:
                continue
            vertex = int(det['vertex'])
            entry = next((e for e in r['crowded'] if e[0] == vertex), None)
            if entry is None or len(entry) < 6:
                continue
            _, gap, size, by, edges, chords = entry
            kept = [length for length, keep in edges if keep]
            shortest = min(kept) if kept else None
            stating = [c for c in chords if c[2] is not None]
            largest = max(stating, key=lambda c: c[2]) if stating else None
            if largest is None or largest[2] < gap * (1 - 1e-12):
                source = 'no chord'
            elif shortest is not None and largest[1] > shortest * (1 + 1e-9):
                source = 'a longer chord'
            else:
                source = 'its own chord'
            records.append({'part': part, 'round': r['round'], 'vertex': vertex, 'gap_mm': gap, 'size_mm': size,
                            'ratio': gap / size if size else None, 'patches': by,
                            'kinds': [p[1] for p in a.get('patches', [])],
                            'largest_chord_mm': largest[1] if largest else None,
                            'largest_chord_gap_mm': largest[2] if largest else None,
                            'shortest_kept_edge_mm': shortest, 'source': source,
                            'chords': chords, 'edges': edges})
    print('# Where the gap at each rejected crowded vertex comes from\n')
    print('%d gap rejections with edge data, on %d parts.\n' % (len(records), len({r['part'] for r in records})))
    print('| source of the gap | rejections |')
    print('|---|---|')
    for source, n in Counter(r['source'] for r in records).most_common():
        print('| %s | %d |' % (source, n))
    longer = [r for r in records if r['source'] == 'a longer chord']
    if longer:
        q = lambda xs: '%.3g / %.3g / %.3g' % (min(xs), statistics.median(xs), max(xs))
        print('\nFor "a longer chord" (smallest / median / largest):\n')
        print('| | value |')
        print('|---|---|')
        print('| length of the chord stating the gap, mm | %s |' % q([r['largest_chord_mm'] for r in longer]))
        print('| gap it states, mm | %s |' % q([r['largest_chord_gap_mm'] for r in longer]))
        print('| shortest kept edge at the vertex, mm | %s |' % q([r['shortest_kept_edge_mm'] for r in longer
                                                                    if r['shortest_kept_edge_mm'] is not None]))
        print('| chord length / shortest edge | %s |' % q([r['largest_chord_mm'] / r['shortest_kept_edge_mm']
                                                           for r in longer if r['shortest_kept_edge_mm']]))
    print('\n| part | gap rejections | a longer chord | its own chord | no chord |')
    print('|---|---|---|---|---|')
    for part in sorted({r['part'] for r in records}):
        mine = [r for r in records if r['part'] == part]
        c = Counter(r['source'] for r in mine)
        print('| %s | %d | %d | %d | %d |' % (part, len(mine), c['a longer chord'], c['its own chord'], c['no chord']))
    if out_json:
        with open(out_json, 'w', encoding='utf-8') as f:
            json.dump(records, f, indent=1)


if __name__ == '__main__':
    main()
