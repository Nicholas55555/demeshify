"""Profile an engine copy on the parts of the v0.5.16 release record, one part at a time.

usage: python -I run_engine_profiles.py --engine <engine folder> --out <new or resumed folder>
           [--record release/verification/v0.5.16-preview/desktop-cold-real-parts] [--only 004,005,...]
           [--env NAME=VALUE ...] [--option NAME=JSON ...] [--workers 1] [--timeout 1800]
           [--script perf_engine.py]     (or metrics_repeats.py: the same run, recording shape_metrics calls)

Per part <NNN>: <out>/<NNN>/job.json (jobrun.py: CPU of every process, exact peak commit), <out>/<NNN>/mem.csv (the
memory samples), <out>/<NNN>/run/ (perf_engine.py: report.json, result.step, profile.json), <out>/<NNN>.log.
A part with a profile.json already is skipped (resume). One line per part in <out>/progress.log.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE = Path(os.environ.get('PERF_PACKAGE_ROOT') or HERE.parents[4])
PY = Path(os.environ.get('PERF_PYTHON') or PACKAGE / '.build-venv' / 'Scripts' / 'python.exe')


def parts_of(record, only):
    out = []
    for folder in sorted(Path(record).iterdir()):
        rp = folder / 'report.json'
        if not rp.exists() or (only and folder.name[:3] not in only):
            continue
        report = json.loads(rp.read_text(encoding='utf-8'))
        out.append((folder.name[:3], folder.name, report['source']['path']))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--engine', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--record', default=str(PACKAGE / 'release' / 'verification' / 'v0.5.16-preview' /
                                            'desktop-cold-real-parts'))
    ap.add_argument('--only')
    ap.add_argument('--env', action='append', default=[])
    ap.add_argument('--option', action='append', default=[], help='NAME=JSON, passed to perf_engine.py')
    ap.add_argument('--workers', type=int, default=1)
    ap.add_argument('--timeout', type=float, default=1800.0)
    ap.add_argument('--script', default='perf_engine.py', help='the per-part script in this folder')
    a = ap.parse_args()
    out = Path(a.out).resolve()                 # the children run in the package folder: absolute paths only
    engine = str(Path(a.engine).resolve())
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    for item in a.env:
        k, v = item.split('=', 1)
        env[k] = v
    only = set(a.only.split(',')) if a.only else None
    parts = parts_of(a.record, only)
    (out / 'parts.json').write_text(json.dumps({'engine': engine, 'env': a.env, 'options': a.option,
                                                'workers': a.workers, 'parts': parts}, indent=1), encoding='utf-8')
    for key, name, stl in parts:
        d = out / key
        if (d / 'run' / 'profile.json').exists():
            continue
        if d.exists():
            import shutil
            shutil.rmtree(d)
        d.mkdir()
        cmd = [str(PY), '-I', str(HERE / 'jobrun.py'), '--out', str(d / 'job.json'), '--series', str(d / 'mem.csv'),
               '--tag', name, '--', str(PY), '-I', str(HERE / a.script), '--engine', engine, '--stl', stl,
               '--out', str(d / 'run'), '--workers', str(a.workers), '--timeout', str(a.timeout), '--label', name]
        for item in a.option:
            cmd += ['--option', item]
        t0 = time.time()
        with open(out / f'{key}.log', 'w', encoding='utf-8') as log:
            code = subprocess.call(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=str(PACKAGE), env=env)
        line = '%s %s exit %s %.1f s' % (time.strftime('%H:%M:%S'), name, code, time.time() - t0)
        with open(out / 'progress.log', 'a', encoding='utf-8') as f:
            f.write(line + '\n')
        print(line, flush=True)
    with open(out / 'progress.log', 'a', encoding='utf-8') as f:
        f.write('%s all done\n' % time.strftime('%H:%M:%S'))


if __name__ == '__main__':
    main()
