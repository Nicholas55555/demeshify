"""Run one command in a job object of its own and record what it and every process it starts cost.

usage: python -I jobrun.py --out <facts.json> [--series <samples.csv>] [--interval 0.05] [--tag text] -- <cmd> [args...]

Writes <facts.json>:
  wall_s, start/end (time.perf_counter, one clock for all processes on Windows), exit code,
  cpu_user_s / cpu_kernel_s: every process of the job, also those that ended (exact, from the job's accounting),
  processes: how many processes ran in the job (the venv's python.exe launcher counts as one more per Python),
  peak_process_commit_bytes: the largest committed memory any single process reached (exact),
  peak_job_commit_bytes: the largest committed memory of all of them at once (exact),
  sampled_peak_ws_bytes / sampled_peak_commit_bytes: the largest sum of working sets / commit seen in the samples,
  per_process: the largest working set and commit and the CPU time sampled per process (the biggest few).
jobrun's own share (a few MB, the sampling CPU) is taken off the CPU totals and the process count.
With --series, every sample is a line: t, working set summed, commit summed, processes alive.
Exits with the command's exit code. Closing the job (jobrun killed) stops everything in it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import winproc  # noqa: E402


def main():
    args = sys.argv[1:]
    if '--' not in args:
        sys.exit(__doc__)
    cut = args.index('--')
    opts, cmd = args[:cut], args[cut + 1:]
    out, series, interval, tag = None, None, 0.05, ''
    i = 0
    while i < len(opts):
        if opts[i] == '--out':
            out = opts[i + 1]
        elif opts[i] == '--series':
            series = opts[i + 1]
        elif opts[i] == '--interval':
            interval = float(opts[i + 1])
        elif opts[i] == '--tag':
            tag = opts[i + 1]
        i += 2
    job = winproc.Job(kill_on_close=True)
    job.enter()
    me = os.getpid()
    t0 = time.perf_counter()
    child = subprocess.Popen(cmd)
    per = {}
    peak_ws = peak_commit = 0
    lines = [] if series else None
    code = None
    while code is None:
        try:
            code = child.wait(timeout=interval)
        except subprocess.TimeoutExpired:
            pass
        ws = commit = alive = 0
        for pid in job.pids():
            if pid == me:
                continue
            f = winproc.process_facts(pid)
            if f is None:
                continue
            alive += 1
            ws += f[0]
            commit += f[2]
            r = per.setdefault(pid, {'max_ws': 0, 'max_commit': 0, 'cpu_s': 0.0, 'first': time.perf_counter()})
            r['max_ws'] = max(r['max_ws'], f[1])           # the process's own peak working set
            r['max_commit'] = max(r['max_commit'], f[3])   # ... and peak commit
            r['cpu_s'] = f[4] + f[5]
            r['last'] = time.perf_counter()
        peak_ws, peak_commit = max(peak_ws, ws), max(peak_commit, commit)
        if lines is not None:
            lines.append('%.4f,%d,%d,%d' % (time.perf_counter(), ws, commit, alive))
    t1 = time.perf_counter()
    acc = job.accounting()
    mine = winproc.own_facts()
    own_cpu = (mine[4] + mine[5]) if mine else 0.0
    facts = {
        'tag': tag, 'cmd': cmd, 'exit': code, 'wall_s': round(t1 - t0, 4), 'start': t0, 'end': t1,
        'cpu_user_s': round(acc['cpu_user_s'] - (mine[4] if mine else 0.0), 3),
        'cpu_kernel_s': round(acc['cpu_kernel_s'] - (mine[5] if mine else 0.0), 3),
        'cpu_s': round(acc['cpu_user_s'] + acc['cpu_kernel_s'] - own_cpu, 3),
        'jobrun_cpu_s': round(own_cpu, 3),
        'processes': acc['processes'] - 1,
        'peak_process_commit_bytes': acc['peak_process_commit_bytes'],
        'peak_job_commit_bytes': acc['peak_job_commit_bytes'],
        'sampled_peak_ws_bytes': peak_ws, 'sampled_peak_commit_bytes': peak_commit,
        'per_process': sorted(({'pid': pid, **{k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()}}
                               for pid, r in per.items()), key=lambda r: -r['max_commit'])[:40],
    }
    if out:
        with open(out, 'w', encoding='utf-8') as f:
            json.dump(facts, f, indent=1)
    if lines is not None:
        with open(series, 'w', encoding='utf-8') as f:
            f.write('t,ws,commit,alive\n' + '\n'.join(lines) + '\n')
    # the job closes with this process: closing it here would end jobrun itself (it is in the job)
    sys.exit(code if isinstance(code, int) else 1)


if __name__ == '__main__':
    main()
