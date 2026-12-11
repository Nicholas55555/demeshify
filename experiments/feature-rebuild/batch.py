"""Roll the feature rebuild out over a list of parts: per part a sharp solid, blend features (the rounds v0.5.16
recognised, plus per-part extras), OpenCascade blends, analytic rewrite, bicubic refit of the remaining B-spline blend
faces, blend list, STL check; the result is kept when the check passes, else v0.5.16's file is the part's output.

usage: python -I batch.py <parts.json> <out folder> [--jobs 2] [--only name,name] [--mem-gb 8]
parts.json: [{"name": "015-left_magazine_front", "stl": "...", "v516": "...step", "config": {...} (optional),
              "extra_features": [...] (optional)}]
Writes <out>/<name>/ (sharp.step, features.step, <name>.step = the part's output, blends.json, check.json, log.txt)
and <out>/summary.json + summary.md.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# the folder relative paths in a parts list are read from (the current folder: run from the package or repo root),
# and the Python every stage runs with: FEATURE_PY, else the project's .build-venv when it sits four folders up (the
# original package layout), else this interpreter
ROOT = os.path.abspath(os.environ.get('FEATURE_ROOT') or os.getcwd())
_VENV = os.path.join(os.path.abspath(os.path.join(HERE, '..', '..', '..', '..')), '.build-venv', 'Scripts', 'python.exe')
PY = os.environ.get('FEATURE_PY') or (_VENV if os.path.exists(_VENV) else sys.executable)
ENV = dict(os.environ, OPENBLAS_NUM_THREADS='1', PYTHONDONTWRITEBYTECODE='1')
SHARP_TIMEOUT = 2400
STEP_TIMEOUT = 1200
FIT_TIMEOUT = 1500
ACCEPT_STL_TO_RESULT = 0.005        # mm: every STL vertex this close to the result
ACCEPT_RESULT_TO_STL = 0.03         # mm: the result's surface this close to the STL's triangles (chord sag allowed)


MEM_LIMIT = 8 * 2 ** 30              # bytes: a stage using more is stopped (four sessions share a 31 GB machine)


def private_bytes(pid):
    """the committed memory of a process (Windows), 0 when it cannot be read."""
    import ctypes
    import ctypes.wintypes as w

    class PMC(ctypes.Structure):
        _fields_ = [('cb', w.DWORD), ('PageFaultCount', w.DWORD), ('PeakWorkingSetSize', ctypes.c_size_t),
                    ('WorkingSetSize', ctypes.c_size_t), ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
                    ('QuotaPagedPoolUsage', ctypes.c_size_t), ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
                    ('QuotaNonPagedPoolUsage', ctypes.c_size_t), ('PagefileUsage', ctypes.c_size_t),
                    ('PeakPagefileUsage', ctypes.c_size_t)]
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    k32.OpenProcess.restype = w.HANDLE                 # a 64-bit handle: the default int return would cut it
    k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k32.CloseHandle.argtypes = [w.HANDLE]
    psapi.GetProcessMemoryInfo.argtypes = [w.HANDLE, ctypes.POINTER(PMC), w.DWORD]
    h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return 0
    try:
        c = PMC()
        c.cb = ctypes.sizeof(PMC)
        if not psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb):
            return 0
        return int(c.PagefileUsage)
    finally:
        k32.CloseHandle(h)


def tree_private_bytes(pid):
    """committed memory of a process and all its descendants: the venv's python.exe is a launcher whose child is
    the real interpreter, so the launcher alone reads about zero."""
    import ctypes
    import ctypes.wintypes as w

    class PE(ctypes.Structure):
        _fields_ = [('dwSize', w.DWORD), ('cntUsage', w.DWORD), ('th32ProcessID', w.DWORD),
                    ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', w.DWORD), ('cntThreads', w.DWORD),
                    ('th32ParentProcessID', w.DWORD), ('pcPriClassBase', ctypes.c_long), ('dwFlags', w.DWORD),
                    ('szExeFile', ctypes.c_char * 260)]
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = w.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k32.Process32First.argtypes = [w.HANDLE, ctypes.POINTER(PE)]
    k32.Process32Next.argtypes = [w.HANDLE, ctypes.POINTER(PE)]
    k32.CloseHandle.argtypes = [w.HANDLE]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)       # TH32CS_SNAPPROCESS
    children = {}
    try:
        e = PE()
        e.dwSize = ctypes.sizeof(PE)
        ok = k32.Process32First(snap, ctypes.byref(e))
        while ok:
            children.setdefault(e.th32ParentProcessID, []).append(e.th32ProcessID)
            ok = k32.Process32Next(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    total, todo, seen = 0, [pid], set()
    while todo:
        q = todo.pop()
        if q in seen:
            continue
        seen.add(q)
        total += private_bytes(q)
        todo += children.get(q, [])
    return total


def run(cmd, log, timeout):
    t0 = time.perf_counter()
    with open(log, 'a', encoding='utf-8') as f:
        f.write('\n$ %s\n' % ' '.join(cmd))
        f.flush()
        p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT, env=ENV)
        code, peak = None, 0
        while code is None:
            try:
                code = p.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                mem = tree_private_bytes(p.pid)
                peak = max(peak, mem)
                if mem > MEM_LIMIT:
                    p.kill()
                    p.wait()
                    code = 'memory (%.1f GB)' % (mem / 2 ** 30)
                elif time.perf_counter() - t0 > timeout:
                    p.kill()
                    p.wait()
                    code = 'timeout'
        f.write('\n[exit %s after %.1f s, peak %.1f GB]\n' % (code, time.perf_counter() - t0, peak / 2 ** 30))
    return code, time.perf_counter() - t0, peak


def one(part, out_root):
    # the lettering mask (config "lettering") reaches every stage and their workers through the environment
    if (part.get('config') or {}).get('lettering'):
        ENV['FEATURE_LETTERING'] = os.path.abspath(part['config']['lettering'])
    else:
        ENV.pop('FEATURE_LETTERING', None)
    name = part['name']
    d = os.path.join(out_root, name)
    os.makedirs(d, exist_ok=True)
    log = os.path.join(d, 'log.txt')
    open(log, 'w').close()
    row = {'name': name, 'stl': part['stl'], 'v516': part['v516'], 'stages': {}}
    t0 = time.perf_counter()
    cfg = os.path.join(d, 'config.json')
    json.dump(part.get('config', {}), open(cfg, 'w'))
    prefix = os.path.join(d, 'p')
    # config "carve": "bounded": the bounded whole-part carve (bounded.py) makes the sharp solid instead of sharp.py
    carver = 'bounded.py' if (part.get('config') or {}).get('carve') == 'bounded' else 'sharp.py'
    code, secs, peak = run([PY, '-I', os.path.join(HERE, carver), part['v516'], part['stl'], prefix, cfg], log, SHARP_TIMEOUT)
    row['stages']['sharp'] = {'exit': code, 'seconds': round(secs, 1), 'peak_gb': round(peak / 2 ** 30, 2)}
    ok = code == 0 and os.path.exists(prefix + '-sharp.step')
    if ok and not json.load(open(prefix + '-sharp.json'))['unified']['valid']:
        # an invalid sharp solid: carve again without the blend-zone pass and keep that if it is valid
        cfg2 = os.path.join(d, 'config-nozone.json')
        json.dump(dict(part.get('config', {}), zone_pass=False), open(cfg2, 'w'))
        code2, secs2, peak2 = run([PY, '-I', os.path.join(HERE, carver), part['v516'], part['stl'], prefix + 'nz', cfg2],
                           log, SHARP_TIMEOUT)
        row['stages']['sharp_no_zone'] = {'exit': code2, 'seconds': round(secs2, 1), 'peak_gb': round(peak2 / 2 ** 30, 2)}
        if code2 == 0 and os.path.exists(prefix + 'nz-sharp.json') and                 json.load(open(prefix + 'nz-sharp.json'))['unified']['valid']:
            for suffix in ('-sharp.step', '-sharp.json', '-surfaces.json'):
                shutil.copyfile(prefix + 'nz' + suffix, prefix + suffix)
            row['sharp_without_zone_pass'] = True
    if ok:
        fit_jobs = int(part.get('config', {}).get('fit_jobs', 1))
        fit_cmd = ([PY, '-I', os.path.join(HERE, 'blendfit_par.py')] if fit_jobs > 1 else
                   [PY, '-I', os.path.join(HERE, 'blendfit.py')])
        code, secs, peak = run(fit_cmd + [prefix + '-sharp.step', part['stl'],
                          prefix + '-surfaces.json', prefix + '-blendfit.json']
                               + (['--jobs', str(fit_jobs)] if fit_jobs > 1 else []), log, FIT_TIMEOUT)
        row['stages']['blendfit'] = {'exit': code, 'seconds': round(secs, 1), 'peak_gb': round(peak / 2 ** 30, 2)}
        fit = prefix + '-blendfit.json' if code == 0 and os.path.exists(prefix + '-blendfit.json') else '-'
        extra = os.path.join(d, 'extra-features.json')
        json.dump(part.get('extra_features', []), open(extra, 'w'))
        code, secs, peak = run([PY, '-I', os.path.join(HERE, 'features_auto.py'), part['v516'], prefix + '-surfaces.json',
                          fit, prefix + '-features.json', extra, name, cfg], log, STEP_TIMEOUT)
        row['stages']['features'] = {'exit': code, 'seconds': round(secs, 1), 'peak_gb': round(peak / 2 ** 30, 2)}
        ok = code == 0
    if ok:
        code, secs, peak = run([PY, '-I', os.path.join(HERE, 'refillet.py'), prefix + '-sharp.step', prefix + '-surfaces.json',
                          prefix + '-features.json', prefix], log, STEP_TIMEOUT)
        row['stages']['blends'] = {'exit': code, 'seconds': round(secs, 1), 'peak_gb': round(peak / 2 ** 30, 2)}
        ok = code == 0 and os.path.exists(prefix + '-occ.step')
    if ok:
        code, secs, peak = run([PY, '-I', os.path.join(HERE, 'post.py'), d, part['stl'], part['v516'], name], log, STEP_TIMEOUT)
        row['stages']['post'] = {'exit': code, 'seconds': round(secs, 1), 'peak_gb': round(peak / 2 ** 30, 2)}
        ok = code == 0
    check = os.path.join(d, 'check.json')
    final = os.path.join(d, name + '.step')
    accepted = False
    if ok and os.path.exists(check):
        c = json.load(open(check))
        r = c['result']
        row['result'] = {k: r[k] for k in ('valid', 'solids', 'faces', 'triangles', 'gap_edges', 'worst_gap', 'volume')}
        row['result']['stl_max'] = r['stl_vertex_distance']['max']
        row['result']['stl_p95'] = r['stl_vertex_distance']['p95']
        row['result']['to_stl_max'] = r['result_to_stl']['max']
        if 'reference' in c:
            ref = c['reference']
            row['v0516'] = {k: ref[k] for k in ('valid', 'faces', 'triangles', 'gap_edges', 'volume')}
            row['v0516']['stl_max'] = ref['stl_vertex_distance']['max']
            row['v0516']['stl_p95'] = ref['stl_vertex_distance']['p95']
        row['result']['surface_over'] = r.get('surface_misses', {}).get('over')
        solids_wanted = c['reference']['solids'] if 'reference' in c else 1
        accepted = (r['valid'] and r['solids'] == solids_wanted and r['stl_vertex_distance']['max'] <= ACCEPT_STL_TO_RESULT
                    and r.get('surface_misses', {}).get('over', 1) == 0)
    if accepted:
        shutil.copyfile(os.path.join(d, 'features.step'), final)
        row['route'] = 'feature rebuild'
    else:
        shutil.copyfile(part['v516'], final)
        row['route'] = 'v0.5.16 (fallback)'
    row['seconds'] = round(time.perf_counter() - t0, 1)
    json.dump(row, open(os.path.join(d, 'row.json'), 'w'), indent=1)
    return row


def table(rows):
    lines = ['| part | route | faces (v0.5.16) | 3-edge planes (v0.5.16) | STL max / p95 um (v0.5.16) | result to STL max um | '
             'valid | gap edges | volume change mm3 | time s |', '|' + '---|' * 10]
    for r in rows:
        res, ref = r.get('result'), r.get('v0516')
        if res:
            lines.append('| %s | %s | %d (%s) | %d (%s) | %.1f / %.1f (%s) | %.1f | %s | %d | %s | %.0f |' % (
                r['name'], r['route'], res['faces'], ref['faces'] if ref else '?', res['triangles'],
                ref['triangles'] if ref else '?', 1000 * res['stl_max'], 1000 * res['stl_p95'],
                '%.1f / %.1f' % (1000 * ref['stl_max'], 1000 * ref['stl_p95']) if ref else '?',
                1000 * res['to_stl_max'], res['valid'], res['gap_edges'],
                '%+.3f' % (res['volume'] - ref['volume']) if ref else '?', r['seconds']))
        else:
            stages = ', '.join('%s %s' % (k, v['exit']) for k, v in r['stages'].items())
            lines.append('| %s | %s | - | - | - | - | - | - | - | %.0f (%s) |' % (r['name'], r['route'], r['seconds'], stages))
    return '\n'.join(lines)


def main():
    args = sys.argv[1:]
    jobs = 2
    only = None
    if '--jobs' in args:
        k = args.index('--jobs')
        jobs = int(args[k + 1])
        del args[k:k + 2]
    if '--only' in args:
        k = args.index('--only')
        only = set(args[k + 1].split(','))
        del args[k:k + 2]
    if '--mem-gb' in args:
        global MEM_LIMIT
        k = args.index('--mem-gb')
        MEM_LIMIT = int(float(args[k + 1]) * 2 ** 30)
        del args[k:k + 2]
    parts = json.load(open(args[0]))
    out = args[1]
    os.makedirs(out, exist_ok=True)
    if only:
        parts = [p for p in parts if p['name'] in only]
    rows = []
    with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
        futures = {ex.submit(one, p, out): p['name'] for p in parts}
        for f in cf.as_completed(futures):
            try:
                row = f.result()
            except Exception as error:      # noqa: BLE001
                row = {'name': futures[f], 'route': 'error: %s' % error, 'stages': {}, 'seconds': 0}
            rows.append(row)
            print('%s: %s (%s s)' % (row['name'], row['route'], row.get('seconds')), flush=True)
            json.dump(sorted(rows, key=lambda r: r['name']), open(os.path.join(out, 'summary.json'), 'w'), indent=1)
            open(os.path.join(out, 'summary.md'), 'w').write(table(sorted(rows, key=lambda r: r['name'])) + '\n')
    print(table(sorted(rows, key=lambda r: r['name'])))


if __name__ == '__main__':
    main()
