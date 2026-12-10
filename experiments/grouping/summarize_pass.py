"""Second table of a run: what the pass itself did per part (from the *.pass.json reports).

usage: python -I summarize_pass.py <run dir> [<out.md>]
"""
import glob
import json
import os
import sys


def main():
    # several run folders may be given; a later one replaces an earlier one part by part
    args = sys.argv[1:]
    out = None
    if args and args[-1].endswith('.md'):
        out = args.pop()
    runs = args
    lines = ['| part | patches | absorbed | free-form faces | cut in two | refused | new edges | new edges over 1e-6 mm '
             '(all at junctions v0.5.16 left open) | largest new-edge gap um | junctions moved / pinned | chord error um '
             '| largest face-to-STL um (limit) | faces creasing > 4 deg inside (worst deg) | extra faces Fusion will '
             'split off (estimate) |',
             '|' + '---|' * 14]
    found = {}
    for run in runs:
        for path in glob.glob(os.path.join(run, '*.pass.json')):
            found[os.path.basename(path)[:-len('.pass.json')]] = path
    for part in sorted(found):
        path = found[part]
        d = json.load(open(path, encoding='utf-8'))
        modes = d.get('modes', {})
        dev = d.get('new_edge_dev_max')
        f2m = d.get('face_to_mesh_max')
        crease = '-' if 'creased_faces' not in d else '%d (%.1f)' % (d['creased_faces'], d.get('worst_crease_deg', 0.0))
        lines.append('| %s | %d | %d | %d | %d | %d | %s | %s | %s | %s | %s | %s | %s | %s |' % (
            part, d.get('patches', 0), modes.get('absorb', 0), modes.get('freeform', 0), len(d.get('split', {})),
            len(d.get('refused', {})), d.get('new_edges', '-'), d.get('new_edges_over_1e6', '-'),
            '-' if dev is None else '%.3f' % (dev * 1000),
            '%s / %s' % (d.get('junctions_moved', '-'), d.get('junctions_pinned', '-')),
            '-' if d.get('chord_error') is None else '%.1f' % (d['chord_error'] * 1000),
            '-' if f2m is None else '%.1f (%.1f)' % (f2m * 1000, d.get('mesh_tol', 0) * 1000),
            crease, d.get('fusion_split_estimate', '-')))
    text = '\n'.join(lines)
    print(text)
    if out:
        with open(out, 'w', encoding='utf-8') as fh:
            fh.write(text + '\n')


if __name__ == '__main__':
    main()
