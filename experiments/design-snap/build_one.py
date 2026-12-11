"""Build one STL on its surface in-process with the engine copy and print the facts that matter (quick check; the
measured runs use the whole pipeline through scripts/Benchmark-Rebuild.py in the engine copy).

usage: python -I build_one.py <engine folder> <stl> [<out.step>]      (FLATFACE_DESIGN_SNAP=0 turns the pass off)
"""
import json
import sys
import time

sys.path.insert(0, sys.argv[1])
from flatface import rebuild_patches as rp  # noqa: E402
from flatface.rebuild_recognise import load_mesh, recognise  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402

started = time.time()
mesh, _ = load_mesh(sys.argv[2], 1.0)
if mesh.volume < 0:
    mesh.invert()
found = recognise(mesh, 0.1, find_threads(mesh) if len(mesh.faces) >= 500 else [])
shape, facts = rp.build_on_mesh(mesh, found, 0.1, {})
print('design snap', rp.DESIGN_SNAP)
for key in ('faces', 'triangle_faces', 'edges_stating_a_gap', 'largest_stated_gap_mm', 'tier', 'earlier_tiers_failed',
            'curved_patches_left_faceted', 'curved_patches_cut_to_their_clear_strips', 'self_check_repairs',
            'face_kinds'):
    if key in facts:
        print('%-40s %s' % (key, facts[key]))
if 'design_snap' in facts:
    snap = dict(facts['design_snap'])
    changed = snap.pop('curved_surfaces_changed', [])
    print('design_snap', json.dumps(snap))
    print('curved surfaces changed:', len(changed))
print('%.0f s' % (time.time() - started))
if len(sys.argv) > 3:
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    writer.Write(sys.argv[3])
    print('wrote', sys.argv[3])
