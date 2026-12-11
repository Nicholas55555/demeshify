"""Build one STL in-process and log every give-up of a curved patch of the given kinds (default: pipe), with the
patch's surface, so a change in what can be drawn can be traced to its reason.

usage: python -I debug_giveups.py <engine folder> <stl> [kind ...]
"""
import sys
import time

sys.path.insert(0, sys.argv[1])
from flatface import rebuild_patches as rp  # noqa: E402
from flatface.rebuild_recognise import load_mesh, recognise  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402

kinds = set(sys.argv[3:]) or {'pipe'}
original_give_up = rp._State.give_up
original_plan = rp._plan
log = []


def give_up(self, number, reason, *args, **kwargs):
    candidate = self.candidates[number] if self.candidates is not None and number < len(self.candidates) else None
    if candidate is not None and candidate[0] in kinds:
        surface = candidate[1]
        log.append(('give_up', number, candidate[0], len(candidate[2]), reason, kwargs.get('at'),
                    getattr(surface, 'radius', None), getattr(surface, 'supports', None)))
    return original_give_up(self, number, reason, *args, **kwargs)


def plan(mesh, groups, planes, candidates, across, table, state):
    result = original_plan(mesh, groups, planes, candidates, across, table, state)
    for number, reason in state.dropped.items():
        if candidates[number][0] in kinds:
            entry = ('dropped', number, candidates[number][0], len(candidates[number][2]), reason)
            if entry not in log:
                log.append(entry)
    return result


rp._State.give_up = give_up
rp._plan = plan
started = time.time()
mesh, _ = load_mesh(sys.argv[2], 1.0)
if mesh.volume < 0:
    mesh.invert()
found = recognise(mesh, 0.1, find_threads(mesh) if len(mesh.faces) >= 500 else [])
shape, facts = rp.build_on_mesh(mesh, found, 0.1, {})
print('design snap', rp.DESIGN_SNAP, 'tier', facts['tier'], 'failed', facts['earlier_tiers_failed'])
for entry in log:
    print(entry)
print('%.0f s' % (time.time() - started))
