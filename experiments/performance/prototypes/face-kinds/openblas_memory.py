"""What OpenBLAS's threads cost a warm engine process in memory, with its default thread count and with one.

usage: python -I -B openblas_memory.py --engine <engine folder>
Starts one fresh process per setting; each imports what a warm worker imports, then multiplies two 300x300
matrices (OpenBLAS starts its threads and buffers on first use) and reports its working set and committed memory.
JSON on stdout.
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WARM = ['flatface.converter', 'flatface.rebuild', 'flatface.rebuild_blends', 'flatface.rebuild_patches',
        'flatface.rebuild_recognise']


def once(engine):
    sys.path.insert(0, os.path.abspath(engine))
    sys.path.insert(0, os.path.join(HERE, '..', '..', 'harness'))
    from winproc import own_facts
    for name in WARM:
        __import__(name)
    import numpy as np
    ready = own_facts()
    a = np.random.default_rng(0).random((300, 300))
    (a @ a).sum()
    used = own_facts()
    mb = 2 ** 20
    print(json.dumps({'threads': os.environ.get('OPENBLAS_NUM_THREADS', 'default'),
                      'ready_working_set_mb': ready[0] / mb, 'ready_committed_mb': ready[2] / mb,
                      'after_blas_working_set_mb': used[0] / mb, 'after_blas_committed_mb': used[2] / mb}))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--engine', required=True)
    ap.add_argument('--once', action='store_true')
    a = ap.parse_args()
    if a.once:
        once(a.engine)
        return
    out = []
    for threads in (None, '1'):
        env = dict(os.environ)
        env.pop('OPENBLAS_NUM_THREADS', None)
        if threads:
            env['OPENBLAS_NUM_THREADS'] = threads
        p = subprocess.run([sys.executable, '-I', '-B', os.path.abspath(__file__), '--once', '--engine', a.engine],
                           capture_output=True, text=True, check=True, env=env)
        out.append(json.loads(p.stdout.strip().splitlines()[-1]))
    print(json.dumps(out, indent=1))


if __name__ == '__main__':
    main()
