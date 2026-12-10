"""Compare recognition dumps (dump_recognition.py) file by file.

    python -I compare_dumps.py OUT.json REFERENCE_JSON OTHER_JSON [OTHER_JSON ...]

Each OTHER is compared with REFERENCE, triangle by triangle (they must be the same triangles in the same order: one
mesh through two engines, or copies of one mesh through one engine). Reports label kinds that differ, surfaces found
in only one (matched by kind, axis and numbers), planes (as sets of triangles) found in only one, and flat groups of
the STL-surface route that are not the same sets of triangles.
"""
import json
import pathlib
import sys
from collections import Counter

import numpy as np


def same_surface(a, b):
    """One surface fitted twice: same kind and axis, numbers within 1 um or 1e-4 of themselves (a large radius fitted
    to a few strips moves by micrometres with the input, its triangles staying the same), and the same triangle count."""
    if a['kind'] != b['kind'] or abs(abs(float(np.dot(a['axis'], b['axis']))) - 1) > 1e-6:
        return False
    if a.get('triangles') != b.get('triangles'):
        return False
    first = [a['radius']] if a['kind'] == 'cylinder' else a['numbers']
    second = [b['radius']] if b['kind'] == 'cylinder' else b['numbers']
    return all(abs(x - y) <= max(1e-3, 1e-4 * abs(x)) for x, y in zip(first, second))


def describe(surface):
    numbers = [round(surface['radius'], 4)] if surface['kind'] == 'cylinder' else [round(x, 4) for x in surface['numbers']]
    return f"{surface['kind']} {numbers} ({surface['triangles']} tri)"


def compare(ref, other):
    kinds = Counter((a[0], b[0]) for a, b in zip(ref['labels'], other['labels']) if a[0] != b[0])
    only_ref = [describe(s) for s in ref['surfaces'] if not any(same_surface(s, t) for t in other['surfaces'])]
    only_other = [describe(s) for s in other['surfaces'] if not any(same_surface(s, t) for t in ref['surfaces'])]
    planes_ref = {tuple(p['triangles']) for p in ref['planes']}
    planes_other = {tuple(p['triangles']) for p in other['planes']}
    groups_ref, groups_other = {tuple(g) for g in ref['groups']}, {tuple(g) for g in other['groups']}
    more_ref, more_other = {tuple(g) for g in ref['more']}, {tuple(g) for g in other['more']}
    in_groups = lambda groups: sum(len(g) for g in groups)
    return {
        'label_changes': sum(kinds.values()), 'label_kinds': {f'{a}->{b}': n for (a, b), n in sorted(kinds.items())},
        'surfaces_only_in_ref': only_ref, 'surfaces_only_in_other': only_other,
        'planes': [len(planes_ref), len(planes_other)],
        'planes_only_in_ref': len(planes_ref - planes_other), 'planes_only_in_other': len(planes_other - planes_ref),
        'unnamed': [len(ref['unnamed']), len(other['unnamed'])],
        'groups': [len(groups_ref), len(groups_other)],
        'grouped_triangles': [in_groups(groups_ref), in_groups(groups_other)],
        'groups_only_in_ref': len(groups_ref - groups_other), 'groups_only_in_other': len(groups_other - groups_ref),
        'more': [len(more_ref), len(more_other)],
        'more_only_in_ref': len(more_ref - more_other), 'more_only_in_other': len(more_other - more_ref),
        'seconds': [ref.get('seconds'), other.get('seconds')],
    }


def main():
    ref = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding='utf-8'))
    rows = []
    for path in sys.argv[3:]:
        other = json.loads(pathlib.Path(path).read_text(encoding='utf-8'))
        if other['triangles'] != ref['triangles']:
            rows.append({'file': path, 'note': 'different triangle counts'})
        else:
            rows.append({'file': pathlib.Path(path).name, **compare(ref, other)})
        print(json.dumps(rows[-1]), flush=True)
    pathlib.Path(sys.argv[1]).write_text(json.dumps(rows, indent=1), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
