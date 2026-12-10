"""Follow converter._face_normals_and_groups for given triangles: which seed's flood fill takes them, how, and what
becomes of that group (kept, too small, outline refused, residual, normals).

    python -I trace_grouping.py ENGINE_ROOT FILE TRIANGLE [TRIANGLE ...]

Runs a copy of the engine's grouping loop with the engine's own helpers, so it reflects that engine copy (fixed or
base: it uses noise.Shapes when the copy has it).
"""
import math
import sys
from collections import deque

sys.path.insert(0, sys.argv[1])

import numpy as np  # noqa: E402

from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.converter import Options, _region_loops, _unit  # noqa: E402

try:
    from flatface.noise import Shapes, outline_noise, slack_of  # noqa: E402
except ImportError:
    Shapes = None


def main():
    mesh, _ = rr.load_mesh(sys.argv[2])
    if mesh.volume < 0:
        mesh.invert()
    watched = {int(t) for t in sys.argv[3:]}
    opts = Options(max_triangles=10**9, max_faces=10**9)
    normals, verts, faces = mesh.face_normals, mesh.vertices, mesh.faces
    face_areas, tri_centers = mesh.area_faces, mesh.triangles_center
    adjacency = [[] for _ in range(len(faces))]
    for a, b in mesh.face_adjacency:
        adjacency[int(a)].append(int(b))
        adjacency[int(b)].append(int(a))
    cos_limit = math.cos(math.radians(opts.angle_deg))
    tan_limit = math.tan(math.radians(opts.angle_deg))
    try:
        shapes = Shapes(verts, faces, adjacency=np.asarray(mesh.face_adjacency)) if Shapes else None
    except TypeError:                                   # an engine copy whose Shapes takes no adjacency
        shapes = Shapes(verts, faces) if Shapes else None
    visited = np.zeros(len(faces), dtype=bool)
    for seed in np.argsort(-face_areas):
        seed = int(seed)
        if visited[seed]:
            continue
        visited[seed] = True
        slack = slack_of(shapes.turn[seed], tan_limit) if shapes else 0.0
        normal, origin = normals[seed], tri_centers[seed]
        group, how = [seed], {seed: 'seed'}
        queue = deque([seed])
        while queue:
            current = queue.popleft()
            for neighbor in adjacency[current]:
                if visited[neighbor]:
                    continue
                strict = float(normals[neighbor] @ normal) >= cos_limit
                if not strict and not (shapes and shapes.lies_flat(neighbor, normals[neighbor], normal, tan_limit, slack)):
                    continue
                if float(np.max(np.abs((verts[faces[neighbor]] - origin) @ normal))) > opts.plane_tolerance_mm:
                    continue
                visited[neighbor] = True
                group.append(neighbor)
                how[neighbor] = 'strict' if strict else 'relaxed'
                queue.append(neighbor)
        if not watched & set(group):
            continue
        ids = np.asarray(group)
        fate = 'kept'
        if len(group) < opts.min_region_triangles:
            fate = 'too small'
        else:
            loops = _region_loops(faces, group)
            if not loops:
                fate = 'outline refused (_region_loops)'
            else:
                areas = face_areas[ids]
                n = _unit(np.sum(normals[ids] * areas[:, None], axis=0))
                center = np.average(tri_centers[ids], weights=areas, axis=0)
                distinct = np.unique(faces[ids].ravel())
                residual = float(np.max(np.abs((verts[distinct] - center) @ n)))
                if residual > opts.plane_tolerance_mm:
                    fate = f'residual {residual:.2e}'
                elif float(np.min(normals[ids] @ n)) < cos_limit:
                    fitted = slack_of(outline_noise(shapes, loops, float(areas.sum()), n), tan_limit) if shapes else 0
                    bad = [int(f) for f in ids[normals[ids] @ n < cos_limit]
                           if not (shapes and shapes.lies_flat(int(f), normals[f], n, tan_limit, fitted))]
                    if bad:
                        fate = f'normals: {len(bad)} members off the fitted normal'
        taken = sorted(watched & set(group))
        kinds = {}
        for t in taken:
            kinds[how[t]] = kinds.get(how[t], 0) + 1
        print(f'seed {seed} (area {face_areas[seed]:.4f}, normal {np.round(normals[seed], 5).tolist()}): group of '
              f'{len(group)}, takes {len(taken)} watched ({kinds}) -> {fate}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
