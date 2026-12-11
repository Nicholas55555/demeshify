"""Same results? Compare the STEP files (and a few report facts) of two runs, part by part.

usage: python -I compare_runs.py engine <run A> <run B> [--edges] [--only 004,005]
           a run is a run_engine_profiles.py folder (<NNN>/run/result.step) or a release record folder
           (<NNN-name>/result.step, e.g. release/verification/v0.5.16-preview/desktop-cold-real-parts)
       python -I compare_runs.py reports <run A> <run B> [--only 004,005]
           every report.json fact part by part, in order, without the run's own times, process ids and peaks
       python -I compare_runs.py feature <run A> <run B> [--edges] [--only name,name]
           batch.py folders: <part>/<part>.step (the part's output), features.step, sharp.step, p-features.json,
           blends.json, faces.json, check.json (without its timings)
With --edges, a STEP pair that is not the same to the last digit also goes through design-snap/fast_edge_diff.py.
Markdown on stdout.
"""
import glob
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import compare_step  # noqa: E402

PACKAGE = os.environ.get('PERF_PACKAGE_ROOT') or os.path.abspath(os.path.join(HERE, *(['..'] * 5)))
PY = os.environ.get('PERF_PYTHON') or os.path.join(PACKAGE, '.build-venv', 'Scripts', 'python.exe')
EDGE_DIFF = os.environ.get('PERF_EDGE_DIFF') or os.path.join(PACKAGE, 'release', 'face-reduction', 'experiments',
                                                         'design-snap', 'fast_edge_diff.py')
SCRIPTS = os.environ.get('PERF_CHECK_SCRIPTS') or os.path.join(PACKAGE, 'release', 'fusion-test-pack', 'scripts')


def engine_parts(run):
    out = {}
    for d in glob.glob(os.path.join(run, '*')):
        name = os.path.basename(d)
        if not os.path.isdir(d) or not name[:3].isdigit():
            continue
        for step, report in ((os.path.join(d, 'run', 'result.step'), os.path.join(d, 'run', 'report.json')),
                             (os.path.join(d, 'result.step'), os.path.join(d, 'report.json'))):
            if os.path.exists(report):
                out[name[:3]] = (step if os.path.exists(step) else None, report)
                break
    return out


def edges(a, b):
    p = subprocess.run([PY, '-I', '-B', EDGE_DIFF, SCRIPTS, a, b], capture_output=True, text=True, errors='replace')
    lines = [line for line in p.stdout.splitlines() if line.strip()]
    return lines[-1] if lines else ('exit %d %s' % (p.returncode, p.stderr[-200:]))


def step_cell(a, b, with_edges):
    if not a or not b or not os.path.exists(a) or not os.path.exists(b):
        return 'missing'
    r = compare_step.compare(a, b)
    if r['identical']:
        return 'identical'
    cell = ('numbers differ, largest %.3g' % r['largest_number_change']) if r.get('same_entities') else \
        'different entities %s' % r.get('entities')
    if with_edges:
        cell += '; edges: ' + edges(a, b)
    return cell


def untimed(d):
    """a report's facts without the times (which differ run to run)."""
    if isinstance(d, dict):
        return {k: untimed(v) for k, v in d.items() if 'seconds' not in k and k not in ('relations_found_s',)}
    if isinstance(d, list):
        return [untimed(v) for v in d]
    return d


def engine(a, b, with_edges, only):
    pa, pb = engine_parts(a), engine_parts(b)
    print('| part | route A / B | faces A / B | status A / B | result.step | STL-surface facts | result facts |')
    print('|---|---|---|---|---|---|---|')
    for key in sorted(set(pa) & set(pb)):
        if only and key not in only:
            continue
        ra, rb = (json.load(open(p[1], encoding='utf-8')) for p in (pa[key], pb[key]))
        res_a, res_b = ra.get('stages', {}).get('result', {}), rb.get('stages', {}).get('result', {})
        om_a, om_b = untimed(ra.get('stages', {}).get('on_mesh')), untimed(rb.get('stages', {}).get('on_mesh'))
        facts = 'same' if om_a == om_b else 'DIFFER: ' + ', '.join(sorted(
            k for k in set(om_a or {}) | set(om_b or {}) if (om_a or {}).get(k) != (om_b or {}).get(k)))[:120]
        ra_, rb_ = untimed(res_a), untimed(res_b)
        result_facts = 'same' if ra_ == rb_ else 'DIFFER: ' + ', '.join(sorted(
            k for k in set(ra_) | set(rb_) if ra_.get(k) != rb_.get(k)))[:120]
        print('| %s | %s / %s | %s / %s | %s / %s | %s | %s | %s |' % (
            key, res_a.get('route'), res_b.get('route'), res_a.get('faces'), res_b.get('faces'), ra.get('status'),
            rb.get('status'), step_cell(pa[key][0], pb[key][0], with_edges), facts, result_facts))


RUN_FACTS = ('seconds', 'worker_process_id', 'peak_', '_peak', 'memory_used', 'helper_process_id', 'stage_performance',
             'sha256', 'bytes')   # sha256 and bytes: a STEP header and a DXF carry the time they were written


def report_differences(a, b, path=''):
    """Where two reports differ, with key order counted (report.json lists face kinds in the order they first
    appear), leaving out the facts of the run itself (times, process ids, memory peaks)."""
    if isinstance(a, dict) and isinstance(b, dict):
        ka = [k for k in a if not any(f in k for f in RUN_FACTS)]
        kb = [k for k in b if not any(f in k for f in RUN_FACTS)]
        out = [] if ka == kb else ['%s (keys or their order)' % (path or '.')]
        for k in ka:
            if k in b:
                out += report_differences(a[k], b[k], '%s.%s' % (path, k))
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [d for i, (x, y) in enumerate(zip(a, b)) for d in report_differences(x, y, '%s[%d]' % (path, i))]
    return [] if a == b else [path]


def reports(a, b, only):
    """Whole reports compared part by part (see report_differences)."""
    pa, pb = engine_parts(a), engine_parts(b)
    print('| part | report (in order, without the run\'s own times and ids) |')
    print('|---|---|')
    for key in sorted(set(pa) & set(pb)):
        if only and key not in only:
            continue
        ra, rb = (json.load(open(p[1], encoding='utf-8')) for p in (pa[key], pb[key]))
        found = report_differences(ra, rb)
        print('| %s | %s |' % (key, 'same' if not found else 'DIFFER: ' + ', '.join(found[:12])))


def strip(d):
    if isinstance(d, dict):
        return {k: strip(v) for k, v in d.items() if k not in ('seconds', 'sha256')}
    if isinstance(d, list):
        return [strip(v) for v in d]
    return d


def feature(a, b, with_edges, only):
    print('| part | route A / B | output .step | features.step | sharp.step | p-features.json | blends.json | faces.json | check.json |')
    print('|---|---|---|---|---|---|---|---|---|')
    for d in sorted(glob.glob(os.path.join(a, '*'))):
        name = os.path.basename(d)
        e = os.path.join(b, name)
        if not os.path.isdir(d) or not os.path.isdir(e) or (only and name not in only):
            continue
        rows = []
        for f in ('row.json',):
            ra = json.load(open(os.path.join(d, f))) if os.path.exists(os.path.join(d, f)) else {}
            rb = json.load(open(os.path.join(e, f))) if os.path.exists(os.path.join(e, f)) else {}
        rows.append('%s / %s' % (ra.get('route'), rb.get('route')))
        for f in (name + '.step', 'features.step', 'sharp.step'):
            rows.append(step_cell(os.path.join(d, f), os.path.join(e, f), with_edges and f == name + '.step'))
        for f in ('p-features.json', 'blends.json', 'faces.json'):
            x, y = os.path.join(d, f), os.path.join(e, f)
            rows.append('missing' if not (os.path.exists(x) and os.path.exists(y)) else
                        ('identical' if open(x, 'rb').read() == open(y, 'rb').read() else 'DIFFERS'))
        x, y = os.path.join(d, 'check.json'), os.path.join(e, 'check.json')
        if os.path.exists(x) and os.path.exists(y):
            rows.append('same' if strip(json.load(open(x))) == strip(json.load(open(y))) else 'DIFFERS')
        else:
            rows.append('missing')
        print('| %s | %s |' % (name, ' | '.join(rows)))


def main():
    args = sys.argv[1:]
    with_edges = '--edges' in args
    only = None
    if '--only' in args:
        k = args.index('--only')
        only = set(args[k + 1].split(','))
        del args[k:k + 2]
    args = [x for x in args if x != '--edges']
    what, a, b = args[:3]
    if what == 'reports':
        reports(a, b, only)
    else:
        (engine if what == 'engine' else feature)(a, b, with_edges, only)


if __name__ == '__main__':
    main()
