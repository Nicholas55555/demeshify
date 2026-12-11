"""Which flat groups differ between two dumps of the same triangles (dump_recognition.py), and why.

    python -I group_diff.py ENGINE_ROOT DUMP_A.json DUMP_B.json

For every group of one that is not a group of the other: its triangles, their shapes (longest edge, height, noise
turn, exact) and normals, and the group(s) of the other dump holding them. Loads the meshes through the engine to
measure shapes.
"""
import json
import sys

sys.path.insert(0, sys.argv[1])

import numpy as np  # noqa: E402

from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.noise import shapes_of  # noqa: E402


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
    a, b = (json.load(open(path)) for path in sys.argv[2:4])
    groups_a, groups_b = set(map(tuple, a['groups'])), set(map(tuple, b['groups']))
    owner_b = {face: group for group in groups_b for face in group}
    owner_a = {face: group for group in groups_a for face in group}
    mesh_a, mesh_b = load(a['file']), load(b['file'])
    shapes_a, shapes_b = shapes_of(mesh_a), shapes_of(mesh_b)
    for name, mine, theirs, mesh, shapes, owner in (('only in A', groups_a - groups_b, groups_b, mesh_a, shapes_a, owner_b),
                                                     ('only in B', groups_b - groups_a, groups_a, mesh_b, shapes_b, owner_a)):
        for group in sorted(mine, key=len):
            ids = np.asarray(group)
            centre = mesh.triangles_center[ids].mean(axis=0)
            print(f'{name}: {len(group)} triangles near {np.round(centre, 3).tolist()}, area {mesh.area_faces[ids].sum():.5f}')
            for face in group[:6]:
                print(f'   tri {face}: L {shapes.length[face]:.4f} h {shapes.height[face]:.2e} turn {shapes.turn[face]:.2e} '
                      f'exact {bool(shapes.exact[face])} normal {np.round(mesh.face_normals[face], 6).tolist()}')
            held = {owner.get(face) for face in group}
            print(f'   in the other: {[len(g) if g else None for g in held]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
