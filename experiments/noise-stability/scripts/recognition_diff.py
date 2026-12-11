"""Recognition and flat grouping of several copies of one part, compared with the first.

    python -I recognition_diff.py ENGINE_ROOT OUT.json REFERENCE OTHER [OTHER ...]

Every file must hold the same triangles in the same order (an STL and its jittered copies, or an STL and a 3MF of
the same export), so triangle i of one is triangle i of the others. For each file this runs what the engine runs
before it draws anything:

- recognition (`rebuild_recognise.recognise`, with threads as the engine finds them), and
- the flat groups the STL-surface route starts from (`converter._face_normals_and_groups` plus
  `rebuild_patches._more_flat_groups`),

and reports, against the reference: triangles whose recognised label kind differs, surfaces found in one and not
the other (cylinders, cones, spheres, tori by their numbers; planes by count), and flat groups that are not the same
set of triangles. Seconds per file on parts of a few thousand triangles.
"""
import json
import math
import pathlib
import sys
import time

sys.path.insert(0, sys.argv[1])

import numpy as np  # noqa: E402

from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.converter import Options, _face_normals_and_groups  # noqa: E402
from flatface.rebuild_patches import _directed, _more_flat_groups  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402


def load(path):
    if path.lower().endswith('.stl'):
        mesh, _ = rr.load_mesh(path)
    else:
        from flatface import mesh_formats
        mesh, _ = mesh_formats.load_mesh(path)
    if mesh.volume < 0:
        mesh.invert()
    return mesh


def surfaces(found):
    out = []
    for number, cylinder in enumerate(found['cylinders']):
        out.append({'kind': 'cylinder', 'number': number, 'radius': round(cylinder.radius, 5),
                    'axis': [round(float(x), 5) for x in cylinder.axis], 'triangles': int(len(cylinder.faces))})
    for number, surface in enumerate(found['revolved']):
        out.append({'kind': surface.kind, 'number': number, 'numbers': [round(x, 5) for x in surface.numbers],
                    'axis': [round(float(x), 5) for x in surface.axis], 'triangles': int(len(surface.faces))})
    return out


def run(path):
    started = time.perf_counter()
    mesh = load(path)
    threads = find_threads(mesh) if len(mesh.faces) >= 500 else []
    found = rr.recognise(mesh, 0.1, threads)
    groups = _face_normals_and_groups(mesh, Options(max_triangles=10**9, max_faces=10**9))[0]
    more = _more_flat_groups(mesh, groups, _directed(mesh.faces))
    seconds = time.perf_counter() - started
    labels = [kind for kind, _ in found['label']]
    return {
        'mesh': mesh, 'labels': labels, 'surfaces': surfaces(found), 'planes': len(found['planes']),
        'groups': {frozenset(int(i) for i in group.face_ids) for group in groups},
        'more': {frozenset(int(i) for i in group.face_ids) for group in more},
        'unnamed': int(np.count_nonzero(found['unnamed'])), 'seconds': round(seconds, 2),
    }


def same_surface(a, b):
    if a['kind'] != b['kind']:
        return False
    if abs(abs(np.dot(a['axis'], b['axis'])) - 1) > 1e-6:
        return False
    if a['kind'] == 'cylinder':
        return abs(a['radius'] - b['radius']) < 1e-3
    return all(abs(x - y) < 1e-3 for x, y in zip(a['numbers'], b['numbers']))


def compare(ref, other):
    kinds = [(i, a, b) for i, (a, b) in enumerate(zip(ref['labels'], other['labels'])) if a != b]
    missing = [s for s in ref['surfaces'] if not any(same_surface(s, t) for t in other['surfaces'])]
    extra = [s for s in other['surfaces'] if not any(same_surface(s, t) for t in ref['surfaces'])]
    mesh = ref['mesh']
    changed_groups = ref['groups'] ^ other['groups']
    changed_more = ref['more'] ^ other['more']
    involved = set()
    for group in changed_groups | changed_more:
        involved |= group
    return {
        'label_changes': len(kinds),
        'label_examples': [{'triangle': i, 'ref': a, 'other': b,
                            'centre': [round(float(x), 3) for x in mesh.triangles_center[i]]} for i, a, b in kinds[:12]],
        'surfaces_only_in_ref': missing, 'surfaces_only_in_other': extra,
        'planes': [ref['planes'], other['planes']], 'unnamed': [ref['unnamed'], other['unnamed']],
        'flat_groups': [len(ref['groups']), len(other['groups'])],
        'flat_groups_not_shared': len(changed_groups), 'more_groups_not_shared': len(changed_more),
        'triangles_in_changed_groups': len(involved),
    }


def main():
    out_path, files = sys.argv[2], sys.argv[3:]
    ref = run(files[0])
    rows = [{'file': pathlib.Path(files[0]).name, 'reference': True, 'seconds': ref['seconds'],
             'planes': ref['planes'], 'surfaces': len(ref['surfaces']), 'flat_groups': len(ref['groups'])}]
    print(json.dumps(rows[-1]), flush=True)
    for path in files[1:]:
        other = run(path)
        row = {'file': pathlib.Path(path).name, 'seconds': other['seconds'], **compare(ref, other)}
        rows.append(row)
        print(json.dumps({k: v for k, v in row.items() if k not in ('label_examples',)}), flush=True)
    pathlib.Path(out_path).write_text(json.dumps(rows, indent=1), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
