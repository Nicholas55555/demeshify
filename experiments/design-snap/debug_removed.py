"""Build one STL in-process and list, for the tier that is returned, which flat groups gave up triangles at corners
(state.removed), with where. Run it with FLATFACE_DESIGN_SNAP=0 and =1 and compare.

usage: python -I debug_removed.py <engine folder> <stl> <out json>
"""
import json
import sys

import numpy as np

sys.path.insert(0, sys.argv[1])
from flatface import rebuild_patches as rp  # noqa: E402
from flatface.rebuild_recognise import load_mesh, recognise  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402

captured = {}
original_plan = rp._plan


def plan(mesh, groups, planes, candidates, across, table, state):
    result = original_plan(mesh, groups, planes, candidates, across, table, state)
    captured['removed'] = [(index, sorted(int(f) for f in faces)) for index, faces in enumerate(state.removed) if faces]
    captured['groups'] = groups
    captured['dropped'] = {int(k): v for k, v in state.dropped.items()}
    captured['kinds'] = {int(k): candidates[k][0] for k in state.dropped}
    return result


rp._plan = plan
mesh, _ = load_mesh(sys.argv[2], 1.0)
if mesh.volume < 0:
    mesh.invert()
found = recognise(mesh, 0.1, find_threads(mesh) if len(mesh.faces) >= 500 else [])
shape, facts = rp.build_on_mesh(mesh, found, 0.1, {})
vertices = np.asarray(mesh.vertices)
out = []
for index, faces in captured['removed']:
    group = captured['groups'][index]
    where = vertices[np.unique(mesh.faces[faces])].mean(axis=0)
    out.append({'group': index, 'normal': np.round(group.normal, 6).tolist(), 'triangles': len(faces),
                'of': len(group.face_ids), 'faces': faces, 'near': np.round(where, 3).tolist()})
print('snap', rp.DESIGN_SNAP, 'triangles given up', sum(item['triangles'] for item in out), 'tier', facts['tier'])
for item in out:
    print(f"  group {item['group']:5d} n={item['normal']} gave up {item['triangles']} of {item['of']} near {item['near']}")
json.dump({'removed': out, 'dropped': captured['dropped'], 'kinds': captured['kinds']}, open(sys.argv[3], 'w'), indent=1)
