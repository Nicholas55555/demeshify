"""Run the engine's first-tier preparation on one STL and return what the snapping pass works with.

Mirrors build_on_mesh's first tier: flat groups (with the ones touching themselves at a vertex), their planes after
_regularise, the blends rebuild_blends names, the candidates with strays gathered and the rolling-ball pipes.
"""
import sys


def prepare(engine, stl, max_deviation=0.1):
    if engine not in sys.path:
        sys.path.insert(0, engine)
    from flatface import rebuild_patches as rp
    from flatface.converter import Options, _face_normals_and_groups
    from flatface.rebuild_blends import name_blends
    from flatface.rebuild_pipes import find_pipes
    from flatface.rebuild_recognise import load_mesh, recognise
    from flatface.rebuild_threads import find_threads

    mesh, _ = load_mesh(stl, 1.0)
    if mesh.volume < 0:
        mesh.invert()
    found = recognise(mesh, max_deviation, find_threads(mesh) if len(mesh.faces) >= 500 else [])
    table = rp._directed(mesh.faces)
    across = rp._across(mesh.faces, table)
    groups = _face_normals_and_groups(mesh, Options(max_triangles=10**9, max_faces=10**9))[0]
    groups = groups + rp._more_flat_groups(mesh, groups, table)
    planes = rp._regularise(mesh, groups)
    named = name_blends(mesh, found, across, groups, max_deviation)
    strays = []
    candidates = rp._candidates(found, across, named, mesh, True, groups, max_deviation, strays)
    candidates, pipes = find_pipes(candidates, mesh, across,
                                   {id(s) for s in list(found['cylinders']) + list(found['revolved'])})
    return {'mesh': mesh, 'found': found, 'groups': groups, 'planes': planes, 'candidates': candidates,
            'named': named, 'pipes': pipes, 'across': across, 'table': table}
