"""Roll the feature rebuild out over a list of parts: per part a sharp solid, blend features (the rounds v0.5.16
recognised, plus per-part extras), OpenCascade blends, analytic rewrite, bicubic refit of the remaining B-spline blend
faces, blend list, STL check; the result is kept when the check passes, else v0.5.16's file is the part's output.

usage: python -I batch.py <parts.json> <out folder> [--jobs 2] [--only name,name] [--mem-gb 8] [--min-free-gb 4]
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
SPLICE_TIMEOUT = 2400               # s: (opt-in "local_splice") both box modes of the seam-safe splice, one after another
CONSUMED_TIMEOUT = 4800             # s: (opt-in "consumed_faces") the consumed-face rule, then features, blends, post
ACCEPT_STL_TO_RESULT = 0.005        # mm: every STL vertex this close to the result
ACCEPT_RESULT_TO_STL = 0.03         # mm: the result's surface this close to the STL's triangles (chord sag allowed)
KEEP_TIE_UM = 5.0                   # um: the default of config "keep_tie_um", the kept pass's tie-break (0 turns it
                                    # off). Since 2026-12-18 a run without the key applies the 5 um tie (the
                                    # coordinator: the tie rule is part of the one setting, as in the screens)


MEM_LIMIT = 8 * 2 ** 30              # bytes: a stage using more is stopped (four sessions share a 31 GB machine)
# (opt-in: --min-free-gb, or FEATURE_MIN_FREE_GB, which reaches the stages' own workers) a stage is stopped when the
# machine's free commit memory falls below this; on 2026-12-10 the commit limit was reached at 10:44 and every
# process on the machine started failing
MIN_FREE = int(float(os.environ.get('FEATURE_MIN_FREE_GB') or 0) * 2 ** 30)
# (opt-in: --floor-gb, or FEATURE_FLOOR_GB, which reaches the stages' own workers; the coordinator's rule of
# 2026-12-11) start nothing below MIN_FREE free commit: a stage (or a classify worker) waits for it, up to START_WAIT
# seconds; a stage already running continues below MIN_FREE and is stopped only below this hard floor. Floors reached,
# waits and allocation errors are logged in memory-floor.log beside this file.
FLOOR = int(float(os.environ.get('FEATURE_FLOOR_GB') or 0) * 2 ** 30)
START_WAIT = float(os.environ.get('FEATURE_START_WAIT_S') or 7200)
FLOOR_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'memory-floor.log')
ALLOC_ERRORS = ('WinError 1455', 'paging file is too small', 'MemoryError', 'bad_alloc', 'Standard_OutOfMemory',
                'Out of memory', 'out of memory')


def floor_note(text):
    """one line in memory-floor.log (the coordinator asked for every floor reached and every allocation error)"""
    try:
        with open(FLOOR_LOG, 'a', encoding='utf-8') as g:
            g.write('%s pid %d %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), os.getpid(), text))
    except OSError:
        pass


def alloc_error(log):
    """the first allocation-error line in the tail of a stage's log, or None"""
    try:
        with open(log, encoding='utf-8', errors='replace') as g:
            tail = g.readlines()[-400:]
    except OSError:
        return None
    for line in tail:
        if line.startswith('$ '):
            continue                    # the command line itself
        if any(e in line for e in ALLOC_ERRORS):
            return line.strip()[:200]
    return None


def free_commit():
    """the machine's free commit memory in bytes (GlobalMemoryStatusEx: ullAvailPageFile), None when unreadable"""
    import ctypes

    class MS(ctypes.Structure):
        _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong),
                    ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                    ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                    ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                    ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
    m = MS()
    m.dwLength = ctypes.sizeof(MS)
    try:
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return None
    except Exception:       # noqa: BLE001 - not Windows
        return None
    return int(m.ullAvailPageFile)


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
        if FLOOR and MIN_FREE:
            # (opt-in) start nothing below MIN_FREE: wait for it; the wait does not count toward the stage's time
            free = free_commit()
            if free is not None and free < MIN_FREE:
                what = os.path.basename(cmd[2]) if len(cmd) > 2 else cmd[0]
                f.write('[waiting for %.1f GB free commit (%.1f GB now)]\n' % (MIN_FREE / 2 ** 30, free / 2 ** 30))
                f.flush()
                while free is not None and free < MIN_FREE and time.perf_counter() - t0 < START_WAIT:
                    time.sleep(5.0)
                    free = free_commit()
                floor_note('start of %s waited %.0f s for %.1f GB free commit (%s)' % (
                    what, time.perf_counter() - t0, MIN_FREE / 2 ** 30, log))
                if free is not None and free < MIN_FREE:
                    code = 'machine memory (no %.1f GB free commit for %.0f s)' % (MIN_FREE / 2 ** 30, START_WAIT)
                    f.write('\n[exit %s]\n' % code)
                    return code, 0.0, 0
                t0 = time.perf_counter()
        p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, cwd=ROOT, env=ENV)
        code, peak = None, 0
        below = False
        while code is None:
            try:
                code = p.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                mem = tree_private_bytes(p.pid)
                peak = max(peak, mem)
                free = free_commit() if MIN_FREE else None
                if mem > MEM_LIMIT:
                    p.kill()
                    p.wait()
                    code = 'memory (%.1f GB)' % (mem / 2 ** 30)
                elif free is not None and FLOOR and free < FLOOR:
                    p.kill()
                    p.wait()
                    code = 'machine memory floor (%.1f GB free commit)' % (free / 2 ** 30)
                    floor_note('FLOOR reached: %.1f GB free commit < %.1f GB; stopped %s (tree %.1f GB; %s)' % (
                        free / 2 ** 30, FLOOR / 2 ** 30, ' '.join(cmd[2:4]), mem / 2 ** 30, log))
                elif free is not None and free < MIN_FREE and not FLOOR:
                    p.kill()
                    p.wait()
                    code = 'machine memory (%.1f GB free commit)' % (free / 2 ** 30)
                elif free is not None and free < MIN_FREE and not below:
                    below = True        # (opt-in floor) running on below MIN_FREE, down to FLOOR
                    f.write('[%.1f GB free commit, below %.1f GB: running on to the %.1f GB floor]\n' % (
                        free / 2 ** 30, MIN_FREE / 2 ** 30, FLOOR / 2 ** 30))
                    f.flush()
                elif time.perf_counter() - t0 > timeout:
                    p.kill()
                    p.wait()
                    code = 'timeout'
        f.write('\n[exit %s after %.1f s, peak %.1f GB]\n' % (code, time.perf_counter() - t0, peak / 2 ** 30))
    if FLOOR and code not in (0, '0'):
        err = alloc_error(log)
        if err:
            floor_note('ALLOCATION ERROR (exit %s) in %s: %s' % (code, log, err))
            code = '%s (allocation error: %s)' % (code, err[:80])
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
    sj = json.load(open(prefix + '-sharp.json')) if ok else {}
    # (opt-in, config "retry_zone_split") a zone pass that split the bounded carve's solid (more solids than its raw
    # boundary: 024's detached 0.033 mm3 piece, slide block's two halves) counts as a failure too, though "valid"
    split = (bool(part.get('config', {}).get('retry_zone_split')) and 'bounded' in sj
             and sj['unified'].get('solids', 1) > (sj['bounded'].get('raw') or {}).get('solids', 1))
    if ok and (not sj['unified']['valid'] or split):
        # an invalid sharp solid: carve again without the blend-zone pass and keep that if it is valid
        cfg2 = os.path.join(d, 'config-nozone.json')
        json.dump(dict(part.get('config', {}), zone_pass=False), open(cfg2, 'w'))
        code2, secs2, peak2 = run([PY, '-I', os.path.join(HERE, carver), part['v516'], part['stl'], prefix + 'nz', cfg2],
                           log, SHARP_TIMEOUT)
        row['stages']['sharp_no_zone'] = {'exit': code2, 'seconds': round(secs2, 1), 'peak_gb': round(peak2 / 2 ** 30, 2)}
        if code2 == 0 and os.path.exists(prefix + 'nz-sharp.json') and                 json.load(open(prefix + 'nz-sharp.json'))['unified']['valid'] and (
                not split or json.load(open(prefix + 'nz-sharp.json'))['unified'].get('solids', 1)
                < sj['unified'].get('solids', 1)):
            for suffix in ('-sharp.step', '-sharp.json', '-surfaces.json'):
                shutil.copyfile(prefix + 'nz' + suffix, prefix + suffix)
            row['sharp_without_zone_pass'] = True
    if ok:
        fit_jobs = int(part.get('config', {}).get('fit_jobs', 1))
        fit_cmd = ([PY, '-I', os.path.join(HERE, 'blendfit_par.py')] if fit_jobs > 1 else
                   [PY, '-I', os.path.join(HERE, 'blendfit.py')])
        code, secs, peak = run(fit_cmd + [prefix + '-sharp.step', part['stl'],
                          prefix + '-surfaces.json', prefix + '-blendfit.json']
                               + (['--jobs', str(fit_jobs)] if fit_jobs > 1 else [])
                               + (['--end-rails'] if part.get('config', {}).get('blendfit_end_rails') else []),
                               log, FIT_TIMEOUT)
        row['stages']['blendfit'] = {'exit': code, 'seconds': round(secs, 1), 'peak_gb': round(peak / 2 ** 30, 2)}
        fit = prefix + '-blendfit.json' if code == 0 and os.path.exists(prefix + '-blendfit.json') else '-'
        extra = os.path.join(d, 'extra-features.json')
        json.dump(part.get('extra_features', []), open(extra, 'w'))
        code, secs, peak = run([PY, '-I', os.path.join(HERE, 'features_auto.py'), part['v516'], prefix + '-surfaces.json',
                          fit, prefix + '-features.json', extra, name, cfg], log, STEP_TIMEOUT)
        row['stages']['features'] = {'exit': code, 'seconds': round(secs, 1), 'peak_gb': round(peak / 2 ** 30, 2)}
        ok = code == 0
    if ok:
        # (opt-in, config "refillet_order_rule" / "refillet_corner_joints") refillet.py measures its results against the STL
        cfg_ = part.get('config') or {}
        stl_arg = ['--stl=' + part['stl']] if (cfg_.get('refillet_order_rule') or cfg_.get('refillet_corner_joints')
                                               or isinstance(cfg_.get('refillet_retry'), dict)) else []
        code, secs, peak = run([PY, '-I', os.path.join(HERE, 'refillet.py'), prefix + '-sharp.step', prefix + '-surfaces.json',
                          prefix + '-features.json', prefix] + stl_arg, log, STEP_TIMEOUT)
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
    chosen = os.path.join(d, 'features.step')
    if not accepted and (part.get('config') or {}).get('consumed_faces') and os.path.exists(chosen) \
            and os.path.exists(check):
        # (opt-in, config "consumed_faces"; the corner-solver's consumed_retry.py, 2026-12-12) where a listed blend
        # did not build whole: the cells beside the slivers and tiny corner faces of a third surface its blends
        # consume are flipped, the sharp solid made again, features, blends and post run again in <part>/consumed/;
        # kept only when no worse (valid; missed and surface misses do not rise and one falls; STL max up 5 um at most)
        code4, secs4, peak4 = run([PY, '-I', os.path.join(HERE, 'consumed_retry.py'), os.path.abspath(d), part['stl'],
                                   part['v516'], cfg, '--name', name], log, CONSUMED_TIMEOUT)
        row['stages']['consumed'] = {'exit': code4, 'seconds': round(secs4, 1), 'peak_gb': round(peak4 / 2 ** 30, 2)}
        cj_path = os.path.join(d, 'consumed', 'consumed.json')
        cj = json.load(open(cj_path)) if code4 == 0 and os.path.exists(cj_path) else {}
        res4, ref4, ok4 = check_facts(cj.get('check')) if cj.get('keep') else (None, None, False)
        if res4 is not None and cj.get('result') and os.path.exists(cj['result']):
            row['consumed'] = {'before': row.get('result'), 'flips': len(cj.get('flips') or []),
                               'reason': cj.get('reason')}
            row['result'] = res4
            row['v0516'] = ref4 or row.get('v0516')
            chosen, accepted = cj['result'], ok4
    if not accepted and (part.get('config') or {}).get('second_pass') and os.path.exists(chosen):
        # (opt-in, config "second_pass") 1a: the first pass's misses sorted by cause into a second pass
        # (second_pass.py: refused blends carved, blends over edges the STL keeps sharp left out, other misses cut as
        # sheet regions), run whole in <part>/second and kept if it passes the same check
        cfg2 = os.path.join(d, 'config-second.json')
        code2, secs2, peak2 = run([PY, '-I', os.path.join(HERE, 'second_pass.py'), d, part['stl'], cfg, cfg2],
                                  log, STEP_TIMEOUT)
        row['stages']['second_pass'] = {'exit': code2, 'seconds': round(secs2, 1), 'peak_gb': round(peak2 / 2 ** 30, 2)}
        if code2 == 0 and os.path.exists(cfg2):
            c2 = json.load(open(cfg2))
            if row.get('sharp_without_zone_pass'):
                c2['zone_pass'] = False
            row2 = one(dict(part, name='second', config=c2), d)
            row['second'] = {k: row2.get(k) for k in ('route', 'result', 'seconds', 'stages', 'sharp_without_zone_pass',
                                                      'consumed') if k in row2 or k != 'consumed'}
            if row2.get('route') == 'feature rebuild':
                accepted = True
                chosen = os.path.join(d, 'second', 'features.step')
                row['first'] = row.get('result')
                row['result'] = row2.get('result')
                row['v0516'] = row2.get('v0516', row.get('v0516'))
            elif misses_less(row2.get('result'), row.get('result'), (row.get('v0516') or {}).get('faces'),
                             keep_tie_mm(part.get('config'))):
                # the never-worse rule: a second pass that misses too is kept only when it misses by less
                row['first'] = row.get('result')
                row['result'] = row2.get('result')
                row['kept'] = 'second'
    if not accepted and name != 'second' and (part.get('config') or {}).get('local_splice'):
        # (opt-in, config "local_splice") the seam-safe splice (root-cause review, 2026-12-12: splice_stage.py,
        # seam_splice.py, seam_merge.py): on a part not accepted, 0.6.1's solid inside boxes around the kept pass's
        # misses (missed STL vertices and surface misses) and the rebuild everywhere else, with seams only where the
        # two solids' cross-sections agree within 5 um; each box mode is judged by checkpart.py with this file's rule
        # and the accepted one with the fewest faces is kept. Never worse: nothing changes unless a splice is accepted
        kept = os.path.join(d, 'second') if row.get('kept') == 'second' else d
        kept_row = (row.get('second') or {}) if kept != d else row
        if 'consumed' in kept_row:
            kept = os.path.join(kept, 'consumed')        # (opt-in "consumed_faces") the kept pass is its retry
        if os.path.exists(os.path.join(kept, 'features.step')):
            # (an absolute folder: splice.json then names its result absolutely, whatever folder the stage runs in)
            code3, secs3, peak3 = run([PY, '-I', os.path.join(HERE, 'splice_stage.py'), os.path.abspath(kept), part['stl'],
                                       part['v516'], name], log, SPLICE_TIMEOUT)
            row['stages']['splice'] = {'exit': code3, 'seconds': round(secs3, 1), 'peak_gb': round(peak3 / 2 ** 30, 2)}
            sj_path = os.path.join(kept, 'splice', 'splice.json')
            sj = json.load(open(sj_path)) if code3 == 0 and os.path.exists(sj_path) else {}
            res3, ref3, ok3 = splice_check(sj.get('result'))
            if ok3:
                row['splice'] = {'mode': sj.get('chosen'), 'pass': os.path.relpath(kept, d).replace('\\', '/') if kept != d
                                 else 'first',
                                 'step': os.path.relpath(sj['result'], d), 'before': row.get('result')}
                row['result'] = res3
                row['v0516'] = ref3 or row.get('v0516')
                chosen, accepted = sj['result'], True
    pipe = None
    if (part.get('config') or {}).get('pipeline') and name != 'second':
        # (opt-in, config "pipeline"; the coordinator's merged pipeline, 2026-12-17: pipeline.py) the rebuild when it
        # is accepted with at least 10 % fewer faces than 0.6.1; else, of the rebuild, its splice, the region loop and
        # the lettering walls, the one with the fewest faces that passes checkpart against 0.6.1, if it has at least
        # 10 % fewer faces; else 0.6.1's file
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import pipeline
        pipe = pipeline.run(sys.modules[__name__], part, d, row, chosen, accepted, log)
    if pipe is not None:
        shutil.copyfile(pipe[0] or part['v516'], final)
        row['route'] = pipe[1]
    elif accepted:
        shutil.copyfile(chosen, final)
        row['route'] = 'feature rebuild' + (' (local splice)' if 'splice' in row else
                                            ' (second pass)' if 'first' in row else
                                            ' (consumed faces)' if 'consumed' in row else '')
    else:
        shutil.copyfile(part['v516'], final)
        row['route'] = 'v0.5.16 (fallback)'
    row['seconds'] = round(time.perf_counter() - t0, 1)
    json.dump(row, open(os.path.join(d, 'row.json'), 'w'), indent=1)
    return row


def splice_check(step):
    """(opt-in "local_splice") the check checkpart.py wrote beside a splice file (<name>-check.json, or
    <name>-merged-check.json for the seam-merged file), as this file's row fields, judged by this file's acceptance
    rule: (result, v0516, accepted); (None, None, False) when there is none"""
    path = None
    for tail, check_tail in (('-splice-merged.step', '-merged-check.json'), ('-splice.step', '-check.json')):
        if step and step.endswith(tail):
            path = step[:-len(tail)] + check_tail
            break
    return check_facts(path)


def check_facts(path):
    """a check.json (checkpart.py's) as this file's row fields, judged by this file's acceptance rule: (result,
    v0516, accepted); (None, None, False) when there is none"""
    if path is None or not os.path.exists(path):
        return None, None, False
    c = json.load(open(path))
    r = c['result']
    res = {k: r[k] for k in ('valid', 'solids', 'faces', 'triangles', 'gap_edges', 'worst_gap', 'volume')}
    res['stl_max'] = r['stl_vertex_distance']['max']
    res['stl_p95'] = r['stl_vertex_distance']['p95']
    res['to_stl_max'] = r['result_to_stl']['max']
    res['surface_over'] = r.get('surface_misses', {}).get('over')
    ref = None
    if 'reference' in c:
        rf = c['reference']
        ref = {k: rf[k] for k in ('valid', 'faces', 'triangles', 'gap_edges', 'volume')}
        ref['stl_max'] = rf['stl_vertex_distance']['max']
        ref['stl_p95'] = rf['stl_vertex_distance']['p95']
    solids_wanted = c['reference']['solids'] if 'reference' in c else 1
    ok = bool(r['valid'] and r['solids'] == solids_wanted and r['stl_vertex_distance']['max'] <= ACCEPT_STL_TO_RESULT
              and r.get('surface_misses', {}).get('over', 1) == 0)
    return res, ref, ok


def deliverable(result, ref_faces):
    """whether a rebuild's face count passes the app's 10 % rule (at least 10 % fewer faces than the normal result);
    None when unknown"""
    if not result or result.get('faces') is None or not ref_faces:
        return None
    return result['faces'] <= 0.9 * ref_faces


def keep_tie_mm(config):
    """the kept pass's tie-break in mm: config "keep_tie_um" (0 turns it off), else KEEP_TIE_UM (2026-12-18)"""
    v = (config or {}).get('keep_tie_um')
    return float(KEEP_TIE_UM if v is None else v) / 1000.0


def misses_less(new, old, ref_faces=None, tie=None):
    """(second pass, never-worse rule) whether a rebuild that missed beats another that missed: one that could still
    be delivered (deliverable) beats one that could not; then the lower STL max. `tie` (mm; config "keep_tie_um",
    default KEEP_TIE_UM: see keep_tie_mm; the coordinator's tie-break): STL maxima closer than that are a tie, won
    by fewer surface misses (checkpart's count; 013 in the baseline-4 candidate: 317.1 um with 729 against 318.0 um
    with 33)"""
    if not new or new.get('stl_max') is None:
        return False
    if not old or old.get('stl_max') is None:
        return True
    dn, do = deliverable(new, ref_faces), deliverable(old, ref_faces)
    if dn is not None and do is not None and dn != do:
        return dn
    if tie and abs(new['stl_max'] - old['stl_max']) < tie and new.get('surface_over') is not None \
            and old.get('surface_over') is not None and new['surface_over'] != old['surface_over']:
        return new['surface_over'] < old['surface_over']
    return new['stl_max'] < old['stl_max']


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
    if '--min-free-gb' in args:
        global MIN_FREE
        k = args.index('--min-free-gb')
        MIN_FREE = int(float(args[k + 1]) * 2 ** 30)
        ENV['FEATURE_MIN_FREE_GB'] = args[k + 1]         # the stages' own workers (bounded.py's classify) too
        del args[k:k + 2]
    if '--floor-gb' in args:
        global FLOOR
        k = args.index('--floor-gb')
        FLOOR = int(float(args[k + 1]) * 2 ** 30)
        ENV['FEATURE_FLOOR_GB'] = args[k + 1]            # the classify workers keep the same rule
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
