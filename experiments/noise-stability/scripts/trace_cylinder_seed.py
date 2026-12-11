"""Follow find_cylinders for the seed pairs that touch one region, on several copies of one part.

    python -I trace_cylinder_seed.py ENGINE_ROOT X Y Z FILE [FILE ...]

The region is the planar region holding the triangle nearest the point. Prints, for each seed pair it is in, every
test find_cylinders makes, with the numbers it compares.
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
    for path in sys.argv[5:]:
        mesh = load(path)
        print(f'== {path.replace(chr(92), "/").split("/")[-1]}')
        diagonal = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
        vertex_tol, max_deviation = max(2e-4, 2e-6 * diagonal), 0.1
        regions, creases = rr.planar_regions(mesh)
        target_face = int(np.argmin(np.linalg.norm(mesh.triangles_center - point, axis=1)))
        target = next(index for index, region in enumerate(regions) if target_face in region['faces'])
        probe = rr.face_probe(mesh)
        free = mesh.area_faces > 0
        low, high = rr.SOFT_CREASE_DEG
        seeds = [pair for pair, angle in creases.items() if low < angle < high
                 and all(len(regions[index]['faces']) >= 2 for index in pair)]
        beside = {}
        for i, j in seeds:
            beside.setdefault(i, set()).add(j)
            beside.setdefault(j, set()).add(i)
        for i, j in seeds:
            if target not in (i, j):
                continue
            axis = rr.cross3(regions[i]['normal'], regions[j]['normal'])
            axis /= np.linalg.norm(axis)
            cylinder = rr._fit_cylinder(mesh, regions, [i, j], axis)
            print(f'  seed {i}-{j}: crease {creases[(i, j)]:.4f}, R {cylinder.radius:.5f}')
            for m in (i, j):
                radial = np.abs(cylinder.radial(mesh.vertices[regions[m]['vertices']])).max()
                print(f'    region {m} vertices off by {radial:.3e} (tol {vertex_tol:.1e}); on: '
                      f'{rr.on_cylinder(mesh, regions[m], cylinder, vertex_tol, max_deviation)}')
            local, frontier = {i, j}, list((beside[i] | beside[j]) - {i, j})
            while frontier:
                k = frontier.pop()
                if k in local:
                    continue
                radial = np.abs(cylinder.radial(mesh.vertices[regions[k]['vertices']])).max()
                ok = rr.on_cylinder(mesh, regions[k], cylinder, 10 * vertex_tol, max_deviation)
                print(f'    neighbour {k} ({len(regions[k]["faces"])} tri, area {regions[k]["area"]:.3f}): off by '
                      f'{radial:.3e} (tol {10 * vertex_tol:.1e}) -> {ok}')
                if ok:
                    local.add(k)
                    frontier.extend(beside[k] - local)
            print(f'    local {sorted(local)}')
            if len(local) < rr.MIN_CYLINDER_STRIPS:
                continue
            nearby = np.concatenate([regions[k]['faces'] for k in local])
            cylinder = rr.refine_cylinder(mesh.vertices[np.unique(mesh.faces[nearby])], cylinder)
            members = rr.faces_on_cylinder(mesh, probe, cylinder, vertex_tol, max_deviation, free)
            print(f'    refined R {cylinder.radius:.6f}: {len(members)} members')
            for round_ in range(8):
                refined = rr.refine_cylinder(mesh.vertices[np.unique(mesh.faces[members])], cylinder)
                again = rr.faces_on_cylinder(mesh, probe, refined, vertex_tol, max_deviation, free)
                off = np.abs(refined.radial(mesh.vertices[np.unique(mesh.faces[nearby])]))
                print(f'    round {round_}: R {refined.radius:.6f}, {len(again)} members; local vertices off '
                      f'{np.sort(off)[-6:].round(9).tolist()}')
                if len(again) < len(members):
                    break
                settled = len(again) == len(members)
                cylinder, members = refined, again
                if settled:
                    break
            points = mesh.vertices[np.unique(mesh.faces[members])]
            print(f'    final {len(members)} members, coverage {rr.coverage(points, cylinder):.3f} deg; '
                  f'accepted: {len(members) >= 2 * rr.MIN_CYLINDER_STRIPS and not (rr.coverage(points, cylinder) < rr.MIN_CYLINDER_ARC_DEG and len(members) < 10)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
