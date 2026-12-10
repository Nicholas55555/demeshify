"""Run bicubic_step.py over every STEP in a folder; write each result, its report, and a summary table.

usage: python -I run_folder.py <in folder> <out folder> [--tolerance mm]

A file with no B-spline face to refit is not written again: the summary says so. The summary
(summary.md and summary.json in the out folder) lists per file the faces refitted and kept, why each kept face
was kept, the largest distance and edge tolerance after, validity, volume change and time.
"""
import json
import os
import sys
import time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bicubic_step as bs  # noqa: E402


def main():
    args = sys.argv[1:]
    tolerance = bs.TOLERANCE
    if '--tolerance' in args:
        k = args.index('--tolerance')
        tolerance = float(args[k + 1])
        del args[k:k + 2]
    source, target = args
    os.makedirs(target, exist_ok=True)
    rows = []
    for name in sorted(os.listdir(source)):
        if not name.lower().endswith(('.step', '.stp')):
            continue
        started = time.perf_counter()
        shape = bs.read_step(os.path.join(source, name))
        result, report = bs.refit_shape(shape, tolerance)
        report['input'] = name
        if report['refitted'] and result is not shape:
            out = os.path.join(target, os.path.splitext(name)[0] + '-bicubic.step')
            bs.write_step(result, out)
            again = bs.read_step(out)
            report.update({'output': os.path.basename(out), 'reread_valid': bs.BRepCheck_Analyzer(again).IsValid(),
                           'reread_faces': bs._mapped(again, bs.TopAbs_FACE).Extent(),
                           'reread_solids': bs._mapped(again, bs.TopAbs_SOLID).Extent()})
        report['total_seconds'] = round(time.perf_counter() - started, 1)
        with open(os.path.join(target, os.path.splitext(name)[0] + '-bicubic.json'), 'w', encoding='utf-8') as handle:
            json.dump(report, handle, indent=1)
        kept = Counter(record['outcome'] for record in report['candidates'] if record['outcome'] != 'refitted')
        refitted = [record for record in report['candidates'] if record['outcome'] == 'refitted']
        row = {'file': name, 'faces': report['faces'], 'candidates': len(report['candidates']),
               'refitted': len(refitted), 'kept': dict(kept), 'result': report['result'],
               'largest_distance_mm': max((r['distance_mm'] for r in refitted), default=None),
               'largest_edge_tolerance_after_mm': max((r['edge_tolerance_after_mm'] for r in refitted), default=None),
               'valid': '%s -> %s' % (report.get('valid_before'), report.get('valid_after')) if refitted else '',
               'volume_change_mm3': (round(report['volume_after_mm3'] - report['volume_before_mm3'], 6)
                                     if refitted else None),
               'reread': ('valid %s, %s solid(s), %s faces' % (report.get('reread_valid'), report.get('reread_solids'),
                                                              report.get('reread_faces')) if 'output' in report else ''),
               'seconds': report['total_seconds']}
        rows.append(row)
        print('%-36s %5d faces: %2d candidates, %2d refitted, kept %s; %s; %.1f s' % (
            name, row['faces'], row['candidates'], row['refitted'], row['kept'] or '-', row['result'], row['seconds']),
            flush=True)
    with open(os.path.join(target, 'summary.json'), 'w', encoding='utf-8') as handle:
        json.dump(rows, handle, indent=1)
    lines = ['| file | faces | B-spline faces to refit | refitted | kept (why) | largest distance | largest edge tolerance '
             'after | valid | volume change | read back | seconds |', '|' + '---|' * 11]
    for row in rows:
        lines.append('| %s | %d | %d | %d | %s | %s | %s | %s | %s | %s | %.1f |' % (
            row['file'], row['faces'], row['candidates'], row['refitted'],
            '; '.join('%d %s' % (count, why) for why, count in row['kept'].items()) or '-',
            '%.2g mm' % row['largest_distance_mm'] if row['largest_distance_mm'] is not None else '-',
            '%.2g mm' % row['largest_edge_tolerance_after_mm'] if row['largest_edge_tolerance_after_mm'] is not None else '-',
            row['valid'] or '-', '%+.2g mm3' % row['volume_change_mm3'] if row['volume_change_mm3'] is not None else '-',
            row['reread'] or '-', row['seconds']))
    with open(os.path.join(target, 'summary.md'), 'w', encoding='utf-8') as handle:
        handle.write('\n'.join(lines) + '\n')


if __name__ == '__main__':
    main()
