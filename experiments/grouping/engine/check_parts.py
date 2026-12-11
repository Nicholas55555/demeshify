"""check_parts.py <root before> <root after> <out dir> [parts ...] [--off-for P1,P2,...] [--timeout S] [--min-free-gb G]

After the merge: run parts through the project's own command line (flatface_app.py --rebuild), one at a time, and
compare.
- before: the engine copied just before the merge (default settings);
- off: the merged engine, default settings (the setting off);
- on: the merged engine with --merge-smooth-patches.

Parts named in --off-for run all three ways. "before" and "off" must give the same result: the STEP byte for byte
once OpenCascade's time stamp in FILE_NAME is blanked, and the same result figures in the report.

Every part runs "on". Its reduction (faces before the merge -> after) is set beside the grouping pass's v3
reduction on v0.5.16's results (../out/final2-summary.md). The faces before the merge come from the "on" run itself
(stages.grouping.faces_before). They may differ from v0.5.16's (the noise fixes), so the comparison is of
reductions, close rather than equal.

Run conditions:
- Every run gets the same time limit (default 1800 s, more than the merge needs on the largest part), so no
  difference comes from a time-out.
- Every run gets the same empty data folder.
- Runs go one at a time, since other jobs share the machine. Each waits until --min-free-gb of commit memory is free
  (default 6; the machine ran out once).
- Each run's record is kept beside its folder, so an interrupted check resumes where it stopped.

Writes <out dir>/check.json and <out dir>/check.md.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PARTS = ['004-Hebel', '005-Hebelhalter', '006-Magazine_body', '007-Magazine_body_200mm_1', '008-Magazine_body_200mm_2',
         '010-pikatinirail', '011-pikatinirail_lang', '012-arm', '014-Compressed_slider', '015-left_magazine_front',
         '016-left_magazine_rear', '017-Left_magazine', '019-Picatinny_Rail__v1', '022-Right_magazine_front_',
         '023-Right_magazine_rear', '024-Right_magazine', '025-slide_block', '026-trigger', '027-washer']
REPORTS = 'release/verification/v0.5.16-preview/desktop-cold-real-parts'


def free_commit_gb():
    """Commit memory still available (Windows: the page file's free part, GlobalMemoryStatusEx), in GB."""
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong), ('ullTotalPhys', ctypes.c_ulonglong),
                    ('ullAvailPhys', ctypes.c_ulonglong), ('ullTotalPageFile', ctypes.c_ulonglong),
                    ('ullAvailPageFile', ctypes.c_ulonglong), ('ullTotalVirtual', ctypes.c_ulonglong),
                    ('ullAvailVirtual', ctypes.c_ulonglong), ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
    status = Status()
    status.dwLength = ctypes.sizeof(Status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.ullAvailPageFile / 1024**3


def wait_for_memory(least_gb, most_seconds=1800):
    """Hold the next run until at least `least_gb` of commit memory is free (others' jobs share the machine)."""
    waited = 0
    while free_commit_gb() < least_gb and waited < most_seconds:
        time.sleep(30)
        waited += 30
    return round(free_commit_gb(), 1), waited


def source_of(root, part):
    source = json.loads((Path(root) / REPORTS / part / 'report.json').read_text(encoding='utf-8'))['source']
    return source['path'], source.get('units') or 'mm'


def masked_sha(path):
    data = re.sub(rb"(FILE_NAME\('[^']*',')[^']*'", rb"\1'", Path(path).read_bytes(), count=1)
    return hashlib.sha256(data).hexdigest()


def run(root, part, kind, out, merge, timeout, least_gb, data_root, stl, units):
    record_path = out.parent / (out.name + '.json')
    if record_path.is_file():
        return json.loads(record_path.read_text(encoding='utf-8'))       # done in an earlier, interrupted check
    if out.exists():
        shutil.rmtree(out)                                               # a run cut off before its record
    command =[sys.executable, str(Path(root) / 'flatface_app.py'), '--rebuild', stl, '--units', units,
               '--output-dir', str(out), '--timeout-seconds', str(timeout)]
    if merge:
        command.append('--merge-smooth-patches')
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'OPENBLAS_NUM_THREADS': '1', 'FLATFACE_DATA_ROOT': str(data_root)}
    free_gb, waited = wait_for_memory(least_gb)
    if free_gb < least_gb:
        return {'error': f'only {free_gb} GB of commit memory free after waiting {waited} s; not started'}
    print(time.strftime('%H:%M:%S'), part, kind, 'started, %.1f GB free' % free_gb, flush=True)
    started = time.perf_counter()
    done = subprocess.run(command, cwd=str(root), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=timeout + 600)
    (out.parent / (out.name + '.log')).write_bytes(done.stdout)
    report = json.loads((out / 'report.json').read_text(encoding='utf-8')) if (out / 'report.json').is_file() else {}
    step = out / 'result.step'
    stages = report.get('stages', {})
    record = {'exit': done.returncode, 'seconds': round(time.perf_counter() - started, 1),
              'free_commit_gb_at_start': free_gb, 'waited_for_memory_s': waited, 'status': report.get('status'),
              'result': stages.get('result'), 'grouping': stages.get('grouping'),
              'step_sha_masked': masked_sha(step) if step.is_file() else None}
    record_path.write_text(json.dumps(record, indent=1), encoding='utf-8')
    print(time.strftime('%H:%M:%S'), part, kind, 'done: %s, %s faces, %.0f s' % (
        record['status'], (record['result'] or {}).get('faces'), record['seconds']), flush=True)
    return record


def v3_table():
    """faces before and after the v3 pass, patches done / refused and its seconds, per part it changed."""
    found = {}
    for line in (HERE.parent / 'out' / 'final2-summary.md').read_text(encoding='utf-8').splitlines():
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if len(cells) > 3 and re.match(r'\d{3}-', cells[0]):
            seconds = re.match(r'([\d.]+)', cells[-1])
            found[cells[0]] = {'faces_before': int(cells[1]), 'faces_after': int(cells[2]), 'patches': cells[-2],
                               'seconds': float(seconds.group(1)) if seconds else None}
    return found


def main():
    args = sys.argv[1:]

    def opt(name, default):
        if name in args:
            k = args.index(name)
            value = args[k + 1]
            del args[k:k + 2]
            return value
        return default
    timeout, least_gb = float(opt('--timeout', '1800')), float(opt('--min-free-gb', '6'))
    off_for = [p for p in opt('--off-for', '').split(',') if p]
    before, after, out = Path(args[0]).resolve(), Path(args[1]).resolve(), Path(args[2]).resolve()
    parts = args[3:] or PARTS
    unknown = [p for p in off_for if p not in parts]
    if unknown:
        raise SystemExit(f'--off-for names parts not being run: {unknown}')
    data_root = out / 'data-root'
    data_root.mkdir(parents=True, exist_ok=True)
    plan = [(p, k) for p in off_for for k in ('before', 'off', 'on')] + [(p, 'on') for p in parts if p not in off_for]
    results = {}
    for part, kind in plan:
        root = before if kind == 'before' else after
        (out / part).mkdir(parents=True, exist_ok=True)
        try:
            stl, units = source_of(after, part)          # the reports are in the project, not in the engine copy
            results.setdefault(part, {})[kind] = run(root, part, kind, out / part / kind, kind == 'on', timeout,
                                                     least_gb, data_root, stl, units)
        except Exception as exc:                                  # noqa: BLE001
            results.setdefault(part, {})[kind] = {'error': repr(exc)}
            print(time.strftime('%H:%M:%S'), part, kind, 'failed:', repr(exc), flush=True)
    v3 = v3_table()
    rows = []
    for part in parts:
        r = results.get(part, {})
        b, f, o = r.get('before', {}), r.get('off', {}), r.get('on', {})
        g = o.get('grouping') or {}
        res = o.get('result') or {}
        same = None
        if part in off_for:
            same = {'step': b.get('step_sha_masked') is not None and b.get('step_sha_masked') == f.get('step_sha_masked'),
                    'result': b.get('result') is not None and b.get('result') == f.get('result')}
        before_faces = g.get('faces_before', res.get('faces'))
        v = v3.get(part)
        rows.append(dict(
            part=part, off_equals_before=same, faces_before_merge=before_faces, faces_on=res.get('faces'),
            reduction=(before_faces - res['faces']) if before_faces is not None and res.get('faces') is not None else None,
            v0516_faces=v['faces_before'] if v else None, v3_faces=v['faces_after'] if v else None,
            v3_reduction=(v['faces_before'] - v['faces_after']) if v else 0, v3_patches=v['patches'] if v else None,
            v3_seconds=v['seconds'] if v else None,
            merged=g.get('merged'), patches=g.get('patches'), new_faces=g.get('new_faces'), grown=g.get('grown_faces'),
            refused=g.get('refused'), fusion_split_estimate=g.get('fusion_split_estimate'),
            wall_risks=g.get('wall_faces_at_delete_risk'), face_to_stl_mm=g.get('face_to_stl_max_mm'),
            deviation_mm=res.get('max_deviation_mm'), route=res.get('route'), status_on=o.get('status'),
            merge_seconds=g.get('seconds'), run_seconds=o.get('seconds'),
            note=g.get('left_alone') or g.get('set_aside') or g.get('error') or o.get('error')))
    (out / 'check.json').write_text(json.dumps({'rows': rows, 'runs': results}, indent=1), encoding='utf-8')

    def cell(value):
        return '-' if value is None else (('%g' % value) if isinstance(value, float) else str(value))
    lines = ['| part | off = before (STEP, result) | faces before merge | faces on | reduction | v3: v0.5.16 -> v3 '
             '(reduction) | merged / patches | v3 patches done / refused | Fusion splits est. | wall faces at risk | '
             'face to STL mm | deviation mm | status | merge s (v3 s) | run s | note |',
             '|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    for w in rows:
        same = w['off_equals_before']
        lines.append('| ' + ' | '.join([
            w['part'], '-' if same is None else ('same' if all(same.values()) else 'DIFFERS %s' % same),
            cell(w['faces_before_merge']), cell(w['faces_on']), cell(w['reduction']),
            ('%s -> %s (%s)' % (w['v0516_faces'], w['v3_faces'], w['v3_reduction'])) if w['v3_faces'] else 'unchanged',
            '%s / %s' % (cell(w['merged']), cell(w['patches'])), cell(w['v3_patches']),
            cell(w['fusion_split_estimate']), cell(w['wall_risks']), cell(w['face_to_stl_mm']), cell(w['deviation_mm']),
            cell(w['status_on']), '%s (%s)' % (cell(w['merge_seconds']), cell(w['v3_seconds'])), cell(w['run_seconds']),
            cell(w['note'])]) + ' |')
    total = lambda key: sum(w[key] or 0 for w in rows)                         # noqa: E731
    lines.append('')
    lines.append('Faces over these parts: %s before the merge -> %s with it (%s fewer); v3 on v0.5.16: %s fewer.' % (
        f"{total('faces_before_merge'):,}", f"{total('faces_on'):,}", f"{total('reduction'):,}", f"{total('v3_reduction'):,}"))
    (out / 'check.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
