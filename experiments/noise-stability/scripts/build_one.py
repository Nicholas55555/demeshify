"""Build one part's solid on the STL surface in this process, as the engine does, and print its facts.

    python -I build_one.py ENGINE_ROOT FILE

For tracing with an engine copy's debug switches (FLATFACE_DEBUG_*). Single process.
"""
import json
import sys
import time

sys.path.insert(0, sys.argv[1])

from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.rebuild_patches import build_on_mesh  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402


def main():
    path = sys.argv[2]
    if path.lower().endswith('.stl'):
        mesh, _ = rr.load_mesh(path)
    else:
        from flatface import mesh_formats
        mesh, _ = mesh_formats.load_mesh(path)
    if mesh.volume < 0:
        mesh.invert()
    started = time.perf_counter()
    threads = find_threads(mesh) if len(mesh.faces) >= 500 else []
    found = rr.recognise(mesh, 0.1, threads)
    named = {}
    shape, facts = build_on_mesh(mesh, found, 0.1, named)
    from flatface.volume_exact import shape_metrics
    facts = {key: value for key, value in facts.items() if not isinstance(value, (list, dict)) or key in (
        'curved_patches_left_faceted', 'earlier_tiers_failed')}
    print('FACTS', json.dumps({'faces': shape_metrics(shape)['faces'], **facts,
                               'seconds': round(time.perf_counter() - started, 1)}, default=str), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
