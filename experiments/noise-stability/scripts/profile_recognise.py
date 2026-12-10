"""Profile recognition of one mesh by one engine copy: the functions taking the most time of their own.

    python -I profile_recognise.py ENGINE_ROOT FILE [ROWS]
"""
import cProfile
import io
import pathlib
import pstats
import sys

sys.path.insert(0, sys.argv[1])

from flatface import rebuild_recognise as rr  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402


def main():
    mesh, _ = rr.load_mesh(sys.argv[2])
    if mesh.volume < 0:
        mesh.invert()
    threads = find_threads(mesh)
    profile = cProfile.Profile()
    profile.enable()
    rr.recognise(mesh, 0.1, threads)
    profile.disable()
    stream = io.StringIO()
    stats = pstats.Stats(profile, stream=stream)
    stats.sort_stats('tottime').print_stats(int(sys.argv[3]) if len(sys.argv) > 3 else 16)
    text = stream.getvalue()
    for line in text[text.find('ncalls'):].splitlines():
        for marker in ('site-packages', 'flatface'):
            if marker in line:
                head, _, tail = line.partition(marker)
                line = head[:head.rfind(' ') + 1] + tail.lstrip('/\\')
        print(line)
    return 0


if __name__ == '__main__':
    sys.exit(main())
