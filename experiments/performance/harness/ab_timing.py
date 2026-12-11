"""A/B timing of two engines on the same parts, each part run as the desktop app runs it.

usage: python -I -B ab_timing.py run --a <engine root> --b <engine root> --out <new folder>
           [--label-a 0.6.0] [--label-b 0.6.1] [--order 007,006,...] [--record <folder>]
           [--stop-after-minutes 55] [--min-free-gb 4]
       python -I -B ab_timing.py summarize <out folder>
An engine root holds flatface/, the flatface_*.py modules and scripts/Benchmark-Rebuild.py. --record is a folder of
<NNN-name>/report.json whose source paths are the parts (default: the release's 27 real parts); --order picks and
orders them by number.

Each engine gets a server process (`ab_timing.py serve`), in a Windows job object of its own. The server keeps one warm
worker and one warm helper: the engine's own flatface.worker_pool and flatface.helper_pool, started before the first
part, as the app starts them when STLs are chosen. The two engines take turns on each part: A then B, then B then A on
the next part, so a slow drift of the machine falls on both. For each part and engine it records:
- seconds: the engine's own benchmark measure (scripts/Benchmark-Rebuild.py, run_desktop, release options): from
  handing the request to the warm worker until the part is over, with its report and STEP written;
- cpu_s: user plus kernel time of the engine's job object over the same stretch (server, worker, helper and anything
  they start), read from the job's accounting just before the request and just after the end. Each server waits until
  its worker and helper are warm before a part starts, so a process start is never timed;
- the outcome, route, faces and peak memory from the report, and whether a warm process was restarted.
The machine's state goes in at the start and the end: Python processes, free memory, CPU load over 5 s and the power
plan. results.jsonl gets a line per part and engine as the run goes; summary.md and summary.csv hold the table.
"""
import argparse
import csv
import ctypes
import json
import math
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE = Path(os.environ.get('PERF_PACKAGE_ROOT') or HERE.parents[4])
RECORD =PACKAGE / 'release' / 'verification' / 'v0.5.16-preview' / 'desktop-cold-real-parts'
TAG = '@@AB '
# The release benchmark's options (scripts/Benchmark-Rebuild.py defaults), with a warm worker and a warm helper.
OPTIONS = dict(units='mm', max_deviation=0.1, max_triangles=150_000, timeout_seconds=600.0, memory_mib=4096, jobs=1,
               workers=None, threads=None, helper_min_triangles=None, warm_helpers=True,
               warm_helper_min_triangles=None, worker_mode='warm', analyze=False, exe=None, formats='stl')

# ------------------------------------------------------------------------------------------- Windows accounting

_kernel = ctypes.WinDLL('kernel32', use_last_error=True) if sys.platform == 'win32' else None


class _Accounting(ctypes.Structure):
    _fields_ = [('TotalUserTime', ctypes.c_longlong), ('TotalKernelTime', ctypes.c_longlong),
                ('ThisPeriodTotalUserTime', ctypes.c_longlong), ('ThisPeriodTotalKernelTime', ctypes.c_longlong),
                ('TotalPageFaultCount', wintypes.DWORD), ('TotalProcesses', wintypes.DWORD),
                ('ActiveProcesses', wintypes.DWORD), ('TotalTerminatedProcesses', wintypes.DWORD)]


class _BasicLimits(ctypes.Structure):
    _fields_ = [('PerProcessUserTimeLimit', ctypes.c_longlong), ('PerJobUserTimeLimit', ctypes.c_longlong),
                ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD), ('SchedulingClass', wintypes.DWORD)]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in ('ReadOperationCount', 'WriteOperationCount',
                                                        'OtherOperationCount', 'ReadTransferCount',
                                                        'WriteTransferCount', 'OtherTransferCount')]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [('BasicLimitInformation', _BasicLimits), ('IoInfo', _IoCounters),
                ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]


class _MemoryStatus(ctypes.Structure):
    _fields_ = [('dwLength', wintypes.DWORD), ('dwMemoryLoad', wintypes.DWORD), ('ullTotalPhys', ctypes.c_ulonglong),
                ('ullAvailPhys', ctypes.c_ulonglong), ('ullTotalPageFile', ctypes.c_ulonglong),
                ('ullAvailPageFile', ctypes.c_ulonglong), ('ullTotalVirtual', ctypes.c_ulonglong),
                ('ullAvailVirtual', ctypes.c_ulonglong), ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]


def make_job():
    """A job object whose processes all end when it is closed (or when this process ends)."""
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    job = _kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000              # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not _kernel.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())
    return job


def assign(job, process):
    if not _kernel.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(int(process._handle))):
        raise ctypes.WinError(ctypes.get_last_error())


def job_cpu(job):
    """(user + kernel seconds of every process the job has held, processes active now)"""
    info = _Accounting()
    if not _kernel.QueryInformationJobObject(wintypes.HANDLE(job), 1, ctypes.byref(info), ctypes.sizeof(info), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return (info.TotalUserTime + info.TotalKernelTime) / 1e7, int(info.ActiveProcesses)


def memory_gb():
    status = _MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    _kernel.GlobalMemoryStatusEx(ctypes.byref(status))
    return {'free_commit_gb': round(status.ullAvailPageFile / 2**30, 2), 'free_physical_gb':
            round(status.ullAvailPhys / 2**30, 2), 'physical_gb': round(status.ullTotalPhys / 2**30, 1)}


def cpu_busy_percent(seconds=5.0):
    """The whole machine's CPU load over `seconds` (GetSystemTimes)."""
    def times():
        idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        _kernel.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        value = lambda t: (t.dwHighDateTime << 32) | t.dwLowDateTime  # noqa: E731
        return value(idle), value(kernel), value(user)
    first = times()
    time.sleep(seconds)
    last = times()
    idle, total = last[0] - first[0], (last[1] - first[1]) + (last[2] - first[2])
    return round(100.0 * (1.0 - idle / total), 1) if total else None


def python_processes(own=()):
    """Every python.exe now, with what it runs (script or module name only, no paths)."""
    script = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
              "Select-Object ProcessId, ParentProcessId, CommandLine | ConvertTo-Json -Compress")
    try:
        text = subprocess.run(['powershell.exe', '-NoProfile', '-Command', script], capture_output=True, text=True,
                              timeout=60).stdout.strip()
        found = json.loads(text) if text else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    found = found if isinstance(found, list) else [found]
    out = []
    for item in found:
        words = (item.get('CommandLine') or '').replace('"', ' ').split()
        what = next((Path(w).name for w in words[1:] if w.endswith('.py')), None)
        if what is None and '-m' in words:
            what = '-m ' + words[words.index('-m') + 1] if words.index('-m') + 1 < len(words) else '-m'
        out.append({'pid': item.get('ProcessId'), 'parent': item.get('ParentProcessId'), 'runs': what or '?',
                    'this_run': item.get('ProcessId') in own})
    return out


def power_plan():
    try:
        text = subprocess.run(['powercfg', '/getactivescheme'], capture_output=True, text=True, timeout=30).stdout
        return text.strip().split('(')[-1].rstrip(')') if '(' in text else text.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def machine_state(own=()):
    processes = python_processes(own)
    return {'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'logical_cpus': os.cpu_count(), **memory_gb(),
            'cpu_busy_percent_5s': cpu_busy_percent(5.0), 'power_plan': power_plan(),
            'python_processes': processes,
            'python_processes_other': None if processes is None else sum(1 for p in processes if not p['this_run'])}


# ------------------------------------------------------------------------------------------------ the server

def serve(root, out):
    """One engine's warm worker and warm helper; commands on stdin, answers on stdout (lines starting with TAG)."""
    import importlib.util

    root = Path(root).resolve()
    sys.path.insert(0, str(root))
    spec = importlib.util.spec_from_file_location('engine_benchmark', root / 'scripts' / 'Benchmark-Rebuild.py')
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    assert Path(bench.PROJECT).resolve() == root, (bench.PROJECT, root)
    from flatface.helper_pool import HelperPool
    from flatface.worker_pool import WorkerPool

    arguments = argparse.Namespace(output=Path(out), **OPTIONS)
    helpers = HelperPool(1, 0)
    workers = WorkerPool(1)

    def say(**data):
        sys.stdout.write(TAG + json.dumps(data) + '\n')
        sys.stdout.flush()

    def warm(limit=300.0):
        began = time.monotonic()
        while workers.warm() < 1 or helpers.warm() < 1:
            if time.monotonic() - began > limit:
                return False
            time.sleep(0.1)
        return True

    try:
        while True:
            line = sys.stdin.readline()
            if not line:
                break
            command = json.loads(line)
            if command['cmd'] == 'prepare':
                ok = warm()
                say(event='ready', ok=ok, worker_starts=workers.starts(), helper_starts=helpers.starts())
            elif command['cmd'] == 'run':
                row = bench.run_desktop(int(command['index']), Path(command['source']), arguments, workers, helpers)
                say(event='done', row=row, worker_starts=workers.starts(), helper_starts=helpers.starts())
            elif command['cmd'] == 'quit':
                break
    finally:
        helpers.close()
        workers.close()
    return 0


# ------------------------------------------------------------------------------------------------- the run

def parts_of(record, order):
    found = {}
    for folder in sorted(Path(record).iterdir()):
        report = folder / 'report.json'
        if report.exists():
            found[folder.name[:3]] = (folder.name, json.loads(report.read_text(encoding='utf-8'))['source']['path'])
    numbers = order.split(',') if order else sorted(found)
    missing = [n for n in numbers if n not in found]
    if missing:
        raise SystemExit('not in the record: ' + ', '.join(missing))
    return [(n, *found[n]) for n in numbers]


def interpreter(environment):
    """The interpreter to start a server with, and its environment. In a venv that is the base interpreter with
    __PYVENV_LAUNCHER__ (as flatface.worker_pool starts its workers): one process, so it is in its job object before
    it can start anything. The venv's own python.exe would start the interpreter as a child of its own, which could
    begin before the job holds the launcher."""
    if sys.prefix != sys.base_prefix:
        return Path(sys.base_prefix) / 'python.exe', {**environment, '__PYVENV_LAUNCHER__': sys.executable}
    return Path(sys.executable), environment


class Server:
    def __init__(self, key, root, label, out, environment):
        self.key, self.root, self.label = key, Path(root).resolve(), label
        self.job = make_job()
        self.log = open(out / f'server-{key}.log', 'w', encoding='utf-8')
        program, environment = interpreter(environment)
        self.process = subprocess.Popen([str(program), '-I', '-B', str(Path(__file__).resolve()), 'serve',
                                         str(self.root), str(out / key)], cwd=str(self.root), env=environment,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, text=True,
                                        encoding='utf-8', creationflags=subprocess.CREATE_NO_WINDOW)
        assign(self.job, self.process)                       # before its imports are done: it has started nothing

    def send(self, **command):
        self.process.stdin.write(json.dumps(command) + '\n')
        self.process.stdin.flush()

    def receive(self, event):
        while True:
            line = self.process.stdout.readline()
            if not line:
                raise RuntimeError(f'engine {self.key} stopped (see server-{self.key}.log)')
            if line.startswith(TAG):
                data = json.loads(line[len(TAG):])
                if data.get('event') == event:
                    return data

    def close(self):
        try:
            self.send(cmd='quit')
            self.process.wait(timeout=60)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
        _kernel.CloseHandle(wintypes.HANDLE(self.job))       # ends whatever is left in the job
        self.log.close()


def clean_environment():
    """This environment without what would change an engine's behaviour or where it imports from."""
    dropped = sorted(k for k in os.environ if k.startswith(('FLATFACE_', 'PYTHON')) or k == '__PYVENV_LAUNCHER__')
    return {k: v for k, v in os.environ.items() if k not in dropped}, dropped


def wait_for_memory(least_gb, log, limit_s=600.0):
    began = time.monotonic()
    while memory_gb()['free_commit_gb'] < least_gb:
        if time.monotonic() - began > limit_s:
            return False
        log(f'waiting: free commit under {least_gb} GB')
        time.sleep(15.0)
    return True


def run(a):
    out = Path(a.out)
    out.mkdir(parents=True)                                  # a new folder
    progress = open(out / 'progress.log', 'a', encoding='utf-8')

    def log(text):
        line = f'{time.strftime("%H:%M:%S")} {text}'
        print(line, flush=True)
        progress.write(line + '\n')
        progress.flush()

    parts = parts_of(a.record, a.order)
    environment, dropped = clean_environment()
    log(f'state at the start (5 s CPU sample) ...')
    start = machine_state(own={os.getpid(), os.getppid()})
    header = {'labels': {'A': a.label_a, 'B': a.label_b}, 'engines': {'A': Path(a.a).name, 'B': Path(a.b).name},
              'parts': [p[0] for p in parts], 'options': OPTIONS, 'environment_dropped': dropped,
              'stop_after_minutes': a.stop_after_minutes, 'min_free_gb': a.min_free_gb, 'start': start}
    (out / 'run.json').write_text(json.dumps(header, indent=1), encoding='utf-8')
    log(f"python processes besides this run: {start['python_processes_other']}; free commit "
        f"{start['free_commit_gb']} GB; CPU busy {start['cpu_busy_percent_5s']}%; plan {start['power_plan']}")
    for key in ('A', 'B'):
        (out / key).mkdir()
    servers = {'A': Server('A', a.a, a.label_a, out, environment), 'B': Server('B', a.b, a.label_b, out, environment)}
    results = open(out / 'results.jsonl', 'a', encoding='utf-8')
    stopped = None
    try:
        for server in servers.values():                      # both warm before the first part
            server.send(cmd='prepare')
        for server in servers.values():
            ready = server.receive('ready')
            if not ready['ok']:
                raise RuntimeError(f'engine {server.key} did not get warm')
        log('both engines warm')
        began = time.monotonic()
        for k, (number, name, stl) in enumerate(parts):
            if time.monotonic() - began > a.stop_after_minutes * 60:
                stopped = f'stopped before {number}: over {a.stop_after_minutes} minutes'
                log(stopped)
                break
            if not wait_for_memory(a.min_free_gb, log):
                stopped = f'stopped before {number}: free commit stayed under {a.min_free_gb} GB'
                log(stopped)
                break
            for position, key in enumerate(('A', 'B') if k % 2 == 0 else ('B', 'A')):
                server = servers[key]
                server.send(cmd='prepare')
                ready = server.receive('ready')
                cpu_before, _ = job_cpu(server.job)
                clock = time.perf_counter()
                server.send(cmd='run', index=int(number), source=stl)
                done = server.receive('done')
                outer = time.perf_counter() - clock
                cpu_after, active = job_cpu(server.job)
                row = done['row']
                record = {'part': number, 'name': name, 'engine': key, 'label': server.label, 'position': position,
                          'seconds': row.get('seconds'), 'outer_seconds': round(outer, 3),
                          'cpu_s': round(cpu_after - cpu_before, 3), 'outcome': row.get('outcome'),
                          'route': row.get('route'), 'faces': row.get('faces'), 'peak_mib': row.get('peak_mib'),
                          'max_deviation_mm': row.get('max_deviation_mm'), 'note': row.get('note'),
                          'warm_ok': ready['ok'],
                          'restarted': (done['worker_starts'] - ready['worker_starts'],
                                        done['helper_starts'] - ready['helper_starts']),
                          'active_processes_after': active, 'free_commit_gb': memory_gb()['free_commit_gb'],
                          'time': time.strftime('%H:%M:%S')}
                results.write(json.dumps(record) + '\n')
                results.flush()
                log(f"{number} {key} {server.label}: {record['seconds']} s, CPU {record['cpu_s']} s, "
                    f"{record['outcome']}, {record['faces']} faces")
    finally:
        for server in servers.values():
            server.close()
        results.close()
        header['end'] = machine_state(own={os.getpid(), os.getppid()})
        header['stopped'] = stopped
        (out / 'run.json').write_text(json.dumps(header, indent=1), encoding='utf-8')
        log('servers closed; state at the end written')
        progress.close()
    summarize(out)
    return 0


# --------------------------------------------------------------------------------------------- the summary

def summarize(out):
    out = Path(out)
    header = json.loads((out / 'run.json').read_text(encoding='utf-8'))
    rows = [json.loads(line) for line in (out / 'results.jsonl').read_text(encoding='utf-8').splitlines() if line]
    by_part = {}
    for row in rows:
        by_part.setdefault((row['part'], row['name']), {})[row['engine']] = row
    la, lb = header['labels']['A'], header['labels']['B']
    lines, table = [], []
    totals = {'A': [0.0, 0.0], 'B': [0.0, 0.0]}
    logs = []
    for (number, name), pair in sorted(by_part.items()):
        if 'A' not in pair or 'B' not in pair:
            continue
        ra, rb = pair['A'], pair['B']
        for key, r in pair.items():
            totals[key][0] += r['seconds'] or 0.0
            totals[key][1] += r['cpu_s'] or 0.0
        ratio = rb['seconds'] / ra['seconds'] if ra['seconds'] else None
        if ratio:
            logs.append(math.log(ratio))
        notes = [f"{k}: {r['outcome']}" for k, r in pair.items() if r['outcome'] != 'complete']
        notes += [f"{k}: restarted {r['restarted']}" for k, r in pair.items() if any(r['restarted'])]
        table.append([number, name[4:], ra['seconds'], rb['seconds'], ratio, ra['cpu_s'], rb['cpu_s'],
                      ra['faces'], rb['faces'], ra['position'] == 0, '; '.join(notes)])
    start, end = header['start'], header.get('end') or {}

    def state(s):
        if not s:
            return 'not recorded'
        others = [p['runs'] for p in (s.get('python_processes') or []) if not p['this_run']]
        return (f"{s['time']}: {s.get('python_processes_other')} other Python processes"
                f"{' (' + ', '.join(sorted(set(others))) + ')' if others else ''}, free commit "
                f"{s['free_commit_gb']} GB, free physical {s['free_physical_gb']} of {s['physical_gb']} GB, "
                f"CPU busy {s['cpu_busy_percent_5s']}% over 5 s")
    lines += [f'# {la} against {lb}, part by part, as the desktop app runs a part', '',
              f"- Engines: A = {la} (`{header['engines']['A']}`), B = {lb} (`{header['engines']['B']}`).",
              f"- Machine: {start.get('logical_cpus')} logical CPUs, {start.get('physical_gb')} GB, power plan "
              f"{start.get('power_plan')}.",
              f'- At the start: {state(start)}.', f'- At the end: {state(end)}.',
              '- Each engine kept one warm worker and one warm helper (its own worker_pool and helper_pool), warm '
              'before every part. The engines took turns on each part, A first on every other part.',
              "- Seconds: the engine's own benchmark measure (scripts/Benchmark-Rebuild.py run_desktop, release "
              'options: max deviation 0.1 mm, 150,000 triangles, 600 s, 4,096 MiB; workers and threads the '
              "rebuild's own), from handing the part to the warm worker to its end, report and STEP written.",
              "- CPU: user plus kernel time of the engine's job object (worker, helper and anything they start) "
              'over the same stretch.']
    if header.get('stopped'):
        lines.append(f"- {header['stopped']}.")
    lines += ['', f'| part | {la} s | {lb} s | {lb}/{la} | {la} CPU s | {lb} CPU s | faces {la} | faces {lb} | '
              'first | notes |', '|---|---|---|---|---|---|---|---|---|---|']
    fmt = lambda v, d=1: '' if v is None else f'{v:,.{d}f}'  # noqa: E731
    for number, name, sa, sb, ratio, ca, cb, fa, fb, a_first, notes in table:
        lines.append(f"| {number} {name} | {fmt(sa)} | {fmt(sb)} | {fmt(ratio, 2)} | {fmt(ca)} | {fmt(cb)} | "
                     f"{fa} | {fb} | {'A' if a_first else 'B'} | {notes} |")
    if table:
        ta, tb = totals['A'], totals['B']
        lines += [f"| **all {len(table)}** | **{fmt(ta[0])}** | **{fmt(tb[0])}** | **{fmt(tb[0] / ta[0], 2)}** | "
                  f"**{fmt(ta[1])}** | **{fmt(tb[1])}** | | | | |", '',
                  f"- Wall: {fmt(ta[0] / 60)} min -> {fmt(tb[0] / 60)} min ({fmt(100 * (tb[0] / ta[0] - 1))}%). "
                  f"CPU: {fmt(ta[1] / 60)} min -> {fmt(tb[1] / 60)} min ({fmt(100 * (tb[1] / ta[1] - 1))}%).",
                  f'- The middle part ratio (geometric mean over the parts): '
                  f'{fmt(math.exp(sum(logs) / len(logs)), 3) if logs else "-"}.']
    (out / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    with open(out / 'summary.csv', 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['part', 'name', f'{la}_s', f'{lb}_s', 'ratio', f'{la}_cpu_s', f'{lb}_cpu_s', f'{la}_faces',
                         f'{lb}_faces', 'first', 'notes'])
        for number, name, sa, sb, ratio, ca, cb, fa, fb, a_first, notes in table:
            writer.writerow([number, name, sa, sb, ratio, ca, cb, fa, fb, 'A' if a_first else 'B', notes])
    print('\n'.join(lines))


def main(argv):
    if argv[:1] == ['serve']:
        return serve(argv[1], argv[2])
    if argv[:1] == ['summarize']:
        summarize(argv[1])
        return 0
    if argv[:1] != ['run']:
        raise SystemExit(__doc__)
    parser = argparse.ArgumentParser(description='A/B timing of two engines, part by part')
    parser.add_argument('--a', required=True)
    parser.add_argument('--b', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--label-a', default='A')
    parser.add_argument('--label-b', default='B')
    parser.add_argument('--order')
    parser.add_argument('--record', default=str(RECORD))
    parser.add_argument('--stop-after-minutes', type=float, default=55.0)
    parser.add_argument('--min-free-gb', type=float, default=4.0)
    return run(parser.parse_args(argv[1:]))


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
