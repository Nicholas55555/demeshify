"""Tables for PROFILE.md from profiling runs.

usage: python -I tables.py engine <run folder> [<run folder 2> ...]     per part and stage (run_engine_profiles.py)
       python -I tables.py feature <run folder>                         per part and stage (run_feature_profile.py)
       python -I tables.py functions <run folder> [N]                  functions summed over the parts, by self time
Markdown on stdout.
"""
import csv
import glob
import json
import os
import sys
from collections import defaultdict

STAGE_ORDER = ['rebuild_load', 'rebuild_threads', 'rebuild_recognise', 'rebuild_direct_baseline', 'rebuild_sections',
               'rebuild_compare', 'rebuild_repair', 'rebuild_whole', 'rebuild_on_mesh', 'rebuild_splice',
               'rebuild_write']
SHORT = {'rebuild_load': 'load', 'rebuild_threads': 'threads', 'rebuild_recognise': 'recognise',
         'rebuild_direct_baseline': 'baseline', 'rebuild_sections': 'sections', 'rebuild_compare': 'compare',
         'rebuild_repair': 'repair', 'rebuild_whole': 'whole carve', 'rebuild_on_mesh': 'STL surface',
         'rebuild_splice': 'splice', 'rebuild_write': 'write+check'}
GB = 2 ** 30


def samples(path):
    out = []
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            for r in csv.DictReader(f):
                out.append((float(r['t']), int(r['ws']), int(r['commit'])))
    return out


def peak_in(series, spans):
    best = 0
    for t, ws, commit in series:
        if any(a <= t <= b for a, b in spans):
            best = max(best, commit)
    return best


def engine_rows(run):
    rows = []
    for d in sorted(glob.glob(os.path.join(run, '[0-9][0-9][0-9]'))):
        pj = os.path.join(d, 'run', 'profile.json')
        if not os.path.exists(pj):
            continue
        p = json.load(open(pj, encoding='utf-8'))
        job = json.load(open(os.path.join(d, 'job.json'))) if os.path.exists(os.path.join(d, 'job.json')) else {}
        series = samples(os.path.join(d, 'mem.csv'))
        rows.append((os.path.basename(d), p, job, series))
    return rows


def engine(runs):
    for run in runs:
        rows = engine_rows(run)
        print('\n### %s\n' % run.replace('\\', '/').split('/experiments/')[-1])
        print('| part | route | faces | wall s | CPU s | CPU/wall | peak commit GB | ' +
              ' | '.join(SHORT[s] for s in STAGE_ORDER if s not in ('rebuild_load', 'rebuild_threads')) + ' |')
        print('|' + '---|' * (7 + len(STAGE_ORDER) - 2))
        tot = defaultdict(lambda: [0.0, 0.0])
        tw = tc = 0.0
        for key, p, job, series in rows:
            st = p['stages']
            cells = []
            for s in STAGE_ORDER:
                if s in ('rebuild_load', 'rebuild_threads'):
                    continue
                if s in st:
                    w, c = st[s]['wall'], st[s]['cpu']
                    tot[s][0] += w
                    tot[s][1] += c
                    pk = peak_in(series, st[s]['spans'])
                    cells.append('%.1f / %.1f%s' % (w, c, (' (%.1f)' % (pk / GB)) if pk else ''))
                else:
                    cells.append('')
            tw += p['rebuild_wall_s']
            tc += p['rebuild_cpu_s']
            name = os.path.basename(p['stl'])[:-4][:24]
            print('| %s %s | %s | %s | %.1f | %.1f | %.2f | %.2f | %s |' % (
                key, name, (p.get('route') or p.get('status') or '')[:18], p.get('faces'), p['rebuild_wall_s'],
                p['rebuild_cpu_s'], p['rebuild_cpu_s'] / max(p['rebuild_wall_s'], 1e-9),
                job.get('peak_process_commit_bytes', 0) / GB, ' | '.join(cells)))
        print('| **sum** | | | %.1f | %.1f | %.2f | | %s |' % (
            tw, tc, tc / max(tw, 1e-9), ' | '.join('%.1f / %.1f' % tuple(tot[s]) if s in tot else ''
                                                for s in STAGE_ORDER if s not in ('rebuild_load', 'rebuild_threads'))))
        print('\nCells: wall / CPU seconds (largest committed memory of the process during the stage, GB). CPU counts '
              'every thread of the process.')
        drawings(rows)


def drawings(rows):
    print('\n| part | drawings | plans | plan s | assembles | assemble s | rejected | self-checks s | merge s |')
    print('|---|---|---|---|---|---|---|---|---|')
    for key, p, job, series in rows:
        ds = p.get('drawings') or []
        if not ds:
            continue
        print('| %s | %d | %s | %s | %s | %s | %s | %s | %s |' % (
            key, len(ds), ' + '.join(str(d['plans']) for d in ds), ' + '.join('%.1f' % d['plan_s'] for d in ds),
            ' + '.join(str(d['assembles']) for d in ds), ' + '.join('%.1f' % d['assemble_s'] for d in ds),
            ' + '.join(str(d['rejected']) for d in ds), ' + '.join('%.1f' % d['interfering_s'] for d in ds),
            ' + '.join('%.1f' % d['merge_s'] for d in ds)))


def functions(run, n=30):
    tot = defaultdict(lambda: {'calls': 0, 'wall': 0.0, 'cpu': 0.0, 'self': 0.0, 'raised': 0})
    parts = 0
    for key, p, job, series in engine_rows(run):
        parts += 1
        for name, s in p['functions'].items():
            t = tot[name]
            for k in t:
                t[k] += s[k]
    print('\n| function | calls | inclusive wall s | inclusive CPU s | self wall s | raised |')
    print('|---|---|---|---|---|---|')
    for name, s in sorted(tot.items(), key=lambda kv: -kv[1]['self'])[:n]:
        print('| %s | %d | %.1f | %.1f | %.1f | %d |' % (name, s['calls'], s['wall'], s['cpu'], s['self'], s['raised']))
    print('\n(%d parts)' % parts)


def jobfacts(path):
    try:
        return json.load(open(path))
    except (OSError, ValueError):
        return None


def feature(run):
    print('\n### %s\n' % run.replace('\\', '/').split('/experiments/')[-1])
    print('| part | route | stage | wall s | CPU s | processes | peak process GB | peak all GB | notes |')
    print('|---|---|---|---|---|---|---|---|---|')
    for d in sorted(p for p in glob.glob(os.path.join(run, '*')) if os.path.isdir(p)):
        rowp = os.path.join(d, 'row.json')
        if not os.path.exists(rowp):
            continue
        row = json.load(open(rowp))
        jobs = sorted(glob.glob(os.path.join(d, 'log.txt.job-*.json')), key=os.path.getmtime)
        for jp in jobs:
            j = jobfacts(jp)
            if not j:
                continue
            note = ''
            if j['tag'] == 'sharp.py':
                bj = [jobfacts(x) for x in glob.glob(os.path.join(d, 'p-blocks', '*-log.txt.job-*.json'))]
                bj = [x for x in bj if x]
                if bj:
                    note = '%d block processes: CPU %.0f s, wall summed %.0f s' % (
                        len(bj), sum(x['cpu_s'] for x in bj), sum(x['wall_s'] for x in bj))
            if j['tag'] in ('blendfit_par.py', 'blendfit.py'):
                fj = [jobfacts(x) for x in glob.glob(os.path.join(d, 'p-blendfit.json.part*.log.job-*.json'))]
                fj = [x for x in fj if x]
                if fj:
                    walls = sorted(x['wall_s'] for x in fj)
                    note = '%d fit workers: wall %.0f-%.0f s, CPU %.0f s' % (len(fj), walls[0], walls[-1],
                                                                          sum(x['cpu_s'] for x in fj))
            if j['tag'] == 'post.py':
                pj = [jobfacts(x) for x in glob.glob(os.path.join(d, 'post.job-*.json'))]
                pj = [x for x in pj if x]
                if pj:
                    note = ', '.join('%s %.0f s' % (x['tag'].replace('.py', ''), x['wall_s']) for x in pj)
            print('| %s | %s | %s | %.1f | %.1f | %d | %.2f | %.2f | %s |' % (
                os.path.basename(d), row.get('route', '')[:18], j['tag'].replace('.py', ''), j['wall_s'], j['cpu_s'],
                j['processes'], j['peak_process_commit_bytes'] / GB, j['peak_job_commit_bytes'] / GB, note))


def main():
    what = sys.argv[1]
    if what == 'engine':
        engine(sys.argv[2:])
    elif what == 'functions':
        functions(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 30)
    elif what == 'feature':
        feature(sys.argv[2])


if __name__ == '__main__':
    main()
