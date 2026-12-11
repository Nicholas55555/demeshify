"""Run dump_recognition.py for several engines over parts and their jittered copies, a few processes at a time.

    python -I run_dumps.py PYTHON OUT_ROOT PARTS_LIST JITTER_FOLDER --engines NAME=ROOT [NAME=ROOT ...]
                           [--tags v1 v2 v3 j1 j2 j3] [--jobs 4] [--extra NAME=FILE ...]

For each part in PARTS_LIST (one STL path per line) and each engine, one process dumps the original and its copies
JITTER_FOLDER/<stem>-<tag>.stl into OUT_ROOT/<engine>/. --extra adds files (a 3MF of a part) to that part's process:
NAME is the part's stem. Prints a line per finished process.
"""
import argparse
import concurrent.futures
import os
import pathlib
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('python')
    parser.add_argument('out')
    parser.add_argument('parts')
    parser.add_argument('jitter')
    parser.add_argument('--engines', nargs='+', required=True)
    parser.add_argument('--tags', nargs='*', default=['v1', 'v2', 'v3', 'j1', 'j2', 'j3'])
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--extra', nargs='*', default=[])
    args = parser.parse_args()
    script = pathlib.Path(__file__).with_name('dump_recognition.py')
    parts = [line.strip() for line in pathlib.Path(args.parts).read_text(encoding='utf-8').splitlines() if line.strip()]
    extra = {}
    for item in args.extra:
        name, path = item.split('=', 1)
        extra.setdefault(name, []).append(path)
    jobs = []
    for engine in args.engines:
        name, root = engine.split('=', 1)
        for part in parts:
            stem = pathlib.Path(part).stem
            files = [part] + [str(pathlib.Path(args.jitter) / f'{stem}-{tag}.stl') for tag in args.tags] + extra.get(stem, [])
            jobs.append((name, root, stem, files))
    # Largest first, so the long ones do not end up last.
    jobs.sort(key=lambda job: -os.path.getsize(job[3][0]))
    env = {**os.environ, 'OPENBLAS_NUM_THREADS': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'RAYON_NUM_THREADS': '1'}

    def run(job):
        name, root, stem, files = job
        out = pathlib.Path(args.out) / name
        out.mkdir(parents=True, exist_ok=True)
        started = time.perf_counter()
        done = subprocess.run([args.python, '-I', str(script), root, str(out), *files], capture_output=True, text=True,
                              env=env)
        (out / f'{stem}.log').write_text(done.stdout + done.stderr, encoding='utf-8')
        return name, stem, done.returncode, round(time.perf_counter() - started, 1)

    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        for name, stem, code, seconds in pool.map(run, jobs):
            print(f'{name} {stem}: exit {code}, {seconds} s', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
