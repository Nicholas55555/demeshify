"""Recognition and flat grouping of meshes by one engine copy, saved for comparing engines or copies.

    python -I dump_recognition.py ENGINE_ROOT OUT_FOLDER FILE [FILE ...]

Writes OUT_FOLDER/<file name>.json per file: the label of every triangle (kind and surface number), the surfaces with
their numbers, the planes (normal, offset, regions' triangles), the flat groups of the STL-surface route (strict and
touching-outline ones) as sorted triangle lists, and seconds taken. compare_dumps.py compares two folders.
"""
import json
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


def main():
    out = pathlib.Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    for path in sys.argv[3:]:
        started = time.perf_counter()
        mesh = load(path)
        threads = find_threads(mesh) if len(mesh.faces) >= 500 else []
        found = rr.recognise(mesh, 0.1, threads)
        recognised = time.perf_counter() - started
        groups = _face_normals_and_groups(mesh, Options(max_triangles=10**9, max_faces=10**9))[0]
        more = _more_flat_groups(mesh, groups, _directed(mesh.faces))
        surfaces = []
        for number, cylinder in enumerate(found['cylinders']):
            surfaces.append({'kind': 'cylinder', 'number': number, 'radius': cylinder.radius,
                             'axis': [float(x) for x in cylinder.axis], 'point': [float(x) for x in cylinder.point],
                             'triangles': int(len(cylinder.faces))})
        for number, surface in enumerate(found['revolved']):
            surfaces.append({'kind': surface.kind, 'number': number, 'numbers': surface.numbers,
                             'axis': [float(x) for x in surface.axis], 'point': [float(x) for x in surface.point],
                             'triangles': int(len(surface.faces))})
        planes = []
        for plane in found['planes']:
            ids = sorted(int(face) for region in plane['regions'] for face in found['regions'][region]['faces'])
            planes.append({'normal': [float(x) for x in plane['normal']], 'offset': float(plane['offset']),
                           'triangles': ids})
        record = {
            'file': path, 'triangles': int(len(mesh.faces)),
            'labels': [[kind, int(number)] for kind, number in found['label']],
            'unnamed': [int(i) for i in np.flatnonzero(found['unnamed'])],
            'surfaces': surfaces, 'planes': planes,
            'groups': sorted(sorted(int(i) for i in group.face_ids) for group in groups),
            'more': sorted(sorted(int(i) for i in group.face_ids) for group in more),
            'recognise_seconds': round(recognised, 3), 'seconds': round(time.perf_counter() - started, 3),
        }
        (out / (pathlib.Path(path).name + '.json')).write_text(json.dumps(record), encoding='utf-8')
        print(json.dumps({'file': pathlib.Path(path).name, 'planes': len(planes), 'surfaces': len(surfaces),
                          'groups': len(record['groups']), 'more': len(record['more']),
                          'seconds': record['seconds']}), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
