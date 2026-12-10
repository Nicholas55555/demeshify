"""Flat regions, creases and the triangles' shape near one point, for several copies of one part.

    python -I probe_regions.py ENGINE_ROOT X Y Z RADIUS FILE [FILE ...]

For each file: the planar regions recognition makes (rebuild_recognise.planar_regions) that have a triangle within
RADIUS mm of the point, with their normal, area and triangles; the creases between them; and for each triangle there:
its longest edge, its height over that edge and the angle between its normal and its region's.
"""
import math
import sys

sys.path.insert(0, sys.argv[1])

import numpy as np  # noqa: E402

from flatface import rebuild_recognise as rr  # noqa: E402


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
    point = np.array([float(v) for v in sys.argv[2:5]])
    radius = float(sys.argv[5])
    for path in sys.argv[6:]:
        mesh = load(path)
        regions, creases = rr.planar_regions(mesh)
        corners = mesh.vertices[mesh.faces]
        near = np.flatnonzero(np.linalg.norm(mesh.triangles_center - point, axis=1) <= radius)
        label = np.full(len(mesh.faces), -1)
        for index, region in enumerate(regions):
            label[region['faces']] = index
        print(f'== {path.split("/")[-1]}: {len(regions)} regions; {len(near)} triangles near')
        for index in sorted({int(label[i]) for i in near}):
            region = regions[index]
            print(f'  region {index}: {len(region["faces"])} tri, area {region["area"]:.4f}, normal '
                  f'{np.round(region["normal"], 6).tolist()}')
            for face in region['faces']:
                if face not in near:
                    continue
                edges = np.linalg.norm(corners[face] - np.roll(corners[face], 1, axis=0), axis=1)
                longest = float(edges.max())
                height = 2 * float(mesh.area_faces[face]) / longest
                turn = math.degrees(math.acos(min(1.0, abs(float(mesh.face_normals[face] @ region['normal'])))))
                print(f'     tri {face}: longest {longest:.5f} height {height:.3e} area {mesh.area_faces[face]:.3e}'
                      f' turn {turn:.4f} deg centre {np.round(mesh.triangles_center[face], 3).tolist()}')
        shown = {int(label[i]) for i in near}
        for (i, j), angle in sorted(creases.items()):
            if i in shown and j in shown:
                print(f'  crease {i}-{j}: {angle:.4f} deg')
    return 0


if __name__ == '__main__':
    sys.exit(main())
