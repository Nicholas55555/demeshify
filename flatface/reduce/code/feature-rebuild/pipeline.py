"""(opt-in, config "pipeline"; the coordinator's merged pipeline, 2026-12-17) The part's file after the feature rebuild.

batch.one runs the feature rebuild as always (first pass, second pass, and the local splice on the kept pass when
nothing is accepted), then calls run() here:
1. a rebuild accepted by its own passes (first pass, second pass, consumed faces) with at least 10 % fewer faces than
   0.6.1 is the part's file, and nothing else runs;
2. otherwise candidates made from the 0.6.1 solid run, each as a stage of its own with a time budget and batch.py's
   memory floors: the region loop (the region session's region_stage.py, one part per call) and the lettering walls
   (the approaches session's letters_extrude.py). A stage that fails or times out gives no candidate. An accepted
   local splice does not stop here: it is a candidate like these (the plan: "if that is not accepted: the splice on
   the kept pass, and the region loop on the 0.6.1 solid", then the fewest faces);
3. every candidate file is judged by judge.py against the STL and 0.6.1, which gives three verdicts:
     "absolute"         batch.py's acceptance rule: valid, 0.6.1's solid count, every STL vertex within 5 um, no
                        surface misses (the route's own check; an accepted rebuild passes all three);
     "not_worse"        the coordinator's rule B (2026-12-17): valid, 0.6.1's solid count, no STL vertex farther than
                        max(5 um, its distance to 0.6.1), and no new surface misses (misses only where 0.6.1 has
                        them: judge.py's identity and location matching); the same as "absolute" where 0.6.1 is clean;
     "not_worse_count"  the same with surface misses judged by count only (no more than 0.6.1's);
   config "pipeline_rule" picks the one that decides (default "not_worse"); all three are recorded. The rebuild's kept pass
   is judged too when it was not accepted. Of the candidates that pass, the one with the fewest faces is the part's
   file if it has at most THRESHOLD x 0.6.1's faces (one threshold for every route); otherwise 0.6.1's file.
row['pipeline'] records every candidate (its verdicts, and why it fails each), the winner, the delivered file's facts,
what a 0 % threshold would pick, and the part's stage time per route.
A candidate whose own report shows no fewer faces than 0.6.1 is not judged (it could not be picked at any threshold).

Code folders (frozen copies in measured runs; the live folders by default):
  FEATURE_REGION        the region loop's code, with its entry script FEATURE_REGION_ENTRY (default region_stage.py)
  FEATURE_WALLS         the lettering walls' code (letters_extrude.py)
"""
from __future__ import annotations

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
EXPERIMENTS = os.path.normpath(os.path.join(HERE, '..'))
REGION_DIR = os.environ.get('FEATURE_REGION') or os.path.join(EXPERIMENTS, 'region-rebuild')
REGION_ENTRY = os.environ.get('FEATURE_REGION_ENTRY') or 'region_stage.py'
REGION_KINDS = 'absorb,extrusion,analytic,fitted,pipe'
WALLS_DIR = os.environ.get('FEATURE_WALLS') or os.path.join(EXPERIMENTS, 'approaches', 'lettering')
REGION_TIMEOUT = 2400               # s: one region-loop call (012, the slowest: 1,407 s idle, more under load)
REGION_BUDGET = 1950                # s: region_stage.py --budget: no new item after this; the item running then
                                    # (up to 296 s on 012) and the final checks (about 100 s) finish inside
                                    # REGION_TIMEOUT (the region session's margin: about 450 s)
WALLS_TIMEOUT = 1800                # s: the lettering walls (022 took 100 s)
CHECK_TIMEOUT = 3000                # s: judge.py on one candidate
THRESHOLD = 0.9                     # a candidate is the part's file only with at most this share of 0.6.1's faces
RULES = ('absolute', 'not_worse', 'not_worse_count')


def choose(candidates, ref_faces, rule='not_worse', threshold=THRESHOLD):
    """(winner or None, winner at a 0 % threshold or None) among the candidates that pass `rule`: the fewest faces, if
    at most threshold x ref_faces (0 %: fewer than ref_faces); ties go to the earlier candidate (the route order)"""
    passing = [c for c in candidates if (c.get('verdicts') or {}).get(rule) and c.get('faces') is not None]
    best = min(passing, key=lambda c: c['faces']) if passing else None
    if best is None or not ref_faces:
        return None, None
    winner = best if best['faces'] <= threshold * ref_faces else None
    winner0 = best if best['faces'] < ref_faces else None
    return winner, winner0


def _stage(b, row, key, cmd, log, timeout):
    code, secs, peak = b.run(cmd, log, timeout)
    row['stages'][key] = {'exit': code, 'seconds': round(secs, 1), 'peak_gb': round(peak / 2 ** 30, 2)}
    return code


def _failed(why):
    return {'verdicts': {r: False for r in RULES}, 'why': {r: list(why) for r in RULES}}


def _judge(b, row, key, part, step, out_json, log):
    """judge.py on a candidate file against the STL and 0.6.1: {result, reference, verdicts, why}"""
    code = _stage(b, row, key, [b.PY, '-I', os.path.join(b.HERE, 'judge.py'), part['stl'], step, part['v516'],
                                '--json', out_json], log, CHECK_TIMEOUT)
    if code != 0 or not os.path.exists(out_json):
        return _failed(['%s stage: %s' % (key, 'timeout' if code == 'timeout' else 'exit %s' % code)])
    res, ref, _ = b.check_facts(out_json)
    j = json.load(open(out_json))
    return {'result': res, 'reference': ref, 'ref_solids': (j.get('reference') or {}).get('solids'),
            'verdicts': j['verdicts'], 'why': j['why'], 'versus': j.get('versus')}


def _pass_why(folder, stages):
    """why one pass of the feature rebuild was not accepted: its first failed stage, else the checks it failed"""
    for k in ('sharp', 'blendfit', 'features', 'blends', 'post'):
        s = (stages or {}).get(k)
        if s is None:
            return ['stopped before %s' % k] if k != 'sharp' else ['no sharp stage']
        if s.get('exit') not in (0, '0'):
            return ['%s stage: %s' % (k, 'timeout' if s.get('exit') == 'timeout' else 'exit %s' % s.get('exit'))]
    try:
        c = json.load(open(os.path.join(folder, 'check.json')))
    except (OSError, ValueError):
        return ['no check.json']
    r, want = c.get('result') or {}, (c.get('reference') or {}).get('solids', 1)
    out = [] if r.get('valid') else ['invalid solid']
    if r.get('solids') != want:
        out.append('%s solids, 0.6.1 has %s' % (r.get('solids'), want))
    dmax = (r.get('stl_vertex_distance') or {}).get('max')
    if dmax is None or dmax > 0.005:
        out.append('STL vertices up to %s um off' % ('?' if dmax is None else '%.1f' % (1000 * dmax)))
    if (r.get('surface_misses') or {}).get('over', 1) != 0:
        out.append('%s surface misses' % (r.get('surface_misses') or {}).get('over'))
    return out


def _splice_why(d, row):
    """why the local splice gave no accepted file (each box mode's outcome), or None when it did not run"""
    s = (row.get('stages') or {}).get('splice')
    if s is None:
        return None
    kept = os.path.join(d, 'second') if row.get('kept') == 'second' else d
    kept_row = (row.get('second') or {}) if kept != d else row
    if 'consumed' in kept_row:
        kept = os.path.join(kept, 'consumed')
    why = ['splice stage: timeout'] if s.get('exit') == 'timeout' else []
    try:
        sj = json.load(open(os.path.join(kept, 'splice', 'splice.json')))
    except (OSError, ValueError):
        return why or ['splice stage: exit %s, no splice.json' % s.get('exit')]
    for mode, m in (sj.get('modes') or {}).items():
        chk = m.get('merged_check') if (m.get('merged_check') or {}).get('accepted') else m.get('check')
        facts = '' if not chk else ' (STL %s um, %s surface misses, valid %s, %s solids)' % (
            '%.1f' % (1000 * chk['stl_max']) if chk.get('stl_max') is not None else '?',
            chk.get('surface_over'), chk.get('valid'), chk.get('solids'))
        why.append('%s: %s%s' % (mode, m.get('outcome'), facts))
    if sj.get('error'):
        why.append(sj['error'])
    return why


def _rebuild_candidate(b, part, d, row, ref_faces, log):
    """(not accepted) the rebuild's kept pass as a candidate, judged when it has fewer faces than 0.6.1; with why
    the route's passes and its splice gave no accepted file"""
    kept = os.path.join(d, 'second') if row.get('kept') == 'second' else d
    c = {'route': 'feature rebuild (kept pass, not accepted)', 'step': os.path.join(kept, 'features.step'),
         'route_why': {'first': _pass_why(d, row.get('stages'))}}
    if row.get('second'):
        c['route_why']['second'] = _pass_why(os.path.join(d, 'second'), row['second'].get('stages'))
    sw = _splice_why(d, row)
    if sw is not None:
        c['route_why']['splice'] = sw
    faces = (row.get('result') or {}).get('faces')
    if not os.path.exists(c['step']) or faces is None:
        c.update(_failed(['no rebuilt file']))
        return c
    c['faces'] = faces
    if ref_faces and faces >= ref_faces:
        c.update(_failed(['no fewer faces than 0.6.1 (%s -> %s)' % (ref_faces, faces)]))
        return c
    c.update(_judge(b, row, 'rebuild_check', part, c['step'], os.path.join(kept, 'judge.json'), log))
    return c


def _report_faces(path, before, after):
    """(faces before, faces after) from a candidate stage's own report, or (None, None)"""
    try:
        r = json.load(open(path))
        return r.get(before), r.get(after)
    except (OSError, ValueError):
        return None, None


def _made_candidate(b, row, route, check_key, part, step, report, before, after, ref_faces, log, out_json):
    """a candidate made from the 0.6.1 solid, judged unless its own report shows no gain"""
    c = {'route': route, 'step': step}
    n0, n1 = _report_faces(report, before, after)
    c['report_faces'] = [n0, n1]
    if n1 is not None and (n0 or ref_faces) and n1 >= (n0 or ref_faces):
        c.update(_failed(['no fewer faces than 0.6.1 (%s -> %s)' % (n0 or ref_faces, n1)]))
        return c
    c.update(_judge(b, row, check_key, part, step, out_json, log))
    c['faces'] = (c.get('result') or {}).get('faces')
    return c


def _stage_failed(key, code, step):
    """why a candidate stage gave no file"""
    if code == 'timeout':
        return ['%s stage: timeout' % key]
    if code not in (0, '0'):
        return ['%s stage: exit %s' % (key, code)]
    return ['%s stage: no result file (%s)' % (key, os.path.basename(step))]


def _seconds(row):
    """the part's stage time per route (s)"""
    st = row.get('stages') or {}

    def t(*keys):
        return round(sum(float((st.get(k) or {}).get('seconds') or 0) for k in keys), 1)
    feature = t('sharp', 'sharp_no_zone', 'blendfit', 'features', 'blends', 'post', 'consumed', 'second_pass',
                'rebuild_check') + float((row.get('second') or {}).get('seconds') or 0)
    return {'feature rebuild': round(feature, 1), 'local splice': t('splice'),
            'region loop': t('region', 'region_check'), 'lettering walls': t('walls', 'walls_check')}


def run(b, part, d, row, chosen, accepted, log):
    """(source file, or None for 0.6.1's file; route label). b: the batch module (run, check_facts, PY, HERE)"""
    name = part['name']
    rule = (part.get('config') or {}).get('pipeline_rule') or 'not_worse'
    if rule not in RULES:
        raise ValueError('pipeline_rule must be one of %s' % (RULES,))
    ref_faces = (row.get('v0516') or {}).get('faces')
    candidates = []
    if accepted:
        label = 'feature rebuild' + (' (local splice)' if 'splice' in row else
                                     ' (second pass)' if 'first' in row else
                                     ' (consumed faces)' if 'consumed' in row else '')
        candidates.append({'route': label, 'step': chosen, 'faces': row['result']['faces'], 'result': row['result'],
                           'verdicts': {r: True for r in RULES}, 'why': {r: [] for r in RULES}})
    # an accepted splice (row['splice'], set by batch.one only when the splice's result is accepted) competes with the
    # walls and the region loop; only a rebuild accepted by its own passes stops the pipeline
    rebuild_wins = (accepted and 'splice' not in row and ref_faces
                    and row['result']['faces'] <= THRESHOLD * ref_faces)
    if not rebuild_wins:
        if not accepted:
            candidates.append(_rebuild_candidate(b, part, d, row, ref_faces, log))
        # the lettering walls on the 0.6.1 solid
        wd = os.path.join(d, 'walls')
        os.makedirs(wd, exist_ok=True)
        step = os.path.join(wd, name + '-walls.step')
        report = os.path.join(wd, name + '-walls.json')
        code = _stage(b, row, 'walls', [b.PY, '-I', os.path.join(WALLS_DIR, 'letters_extrude.py'), part['v516'], step,
                                        report], log, WALLS_TIMEOUT)
        if code == 0 and os.path.exists(step):
            candidates.append(_made_candidate(b, row, 'lettering walls', 'walls_check', part, step, report,
                                              'faces_in', 'faces_out', ref_faces, log, os.path.join(wd, 'judge.json')))
        else:
            candidates.append(dict({'route': 'lettering walls'}, **_failed(_stage_failed('walls', code, step))))
        # the region loop on the 0.6.1 solid
        rd = os.path.join(d, 'region')
        os.makedirs(rd, exist_ok=True)
        step = os.path.join(rd, name + '.step')
        code = _stage(b, row, 'region', [b.PY, '-I', '-B', os.path.join(REGION_DIR, REGION_ENTRY), part['v516'],
                                         part['stl'], rd, '--name', name, '--kinds', REGION_KINDS,
                                         '--budget', str(REGION_BUDGET)], log, REGION_TIMEOUT)
        if code == 0 and os.path.exists(step):
            candidates.append(_made_candidate(b, row, 'region loop', 'region_check', part, step,
                                              os.path.join(rd, 'report.json'), 'faces_before', 'faces_after',
                                              ref_faces, log, os.path.join(rd, 'judge.json')))
        elif code in (2, '2'):
            candidates.append(dict({'route': 'region loop'}, **_failed(['nothing converted (exit 2)'])))
        else:
            candidates.append(dict({'route': 'region loop'}, **_failed(_stage_failed('region', code, step))))
        if not ref_faces:
            # the rebuild stopped before its check: 0.6.1's facts from any candidate's judge
            ref_faces = next((c['reference']['faces'] for c in candidates if c.get('reference')), None)
    picks = {r: choose(candidates, ref_faces, r) for r in RULES}
    winner, winner0 = picks[rule]
    row['pipeline'] = {
        'rule': rule, 'ref_faces': ref_faces, 'threshold': THRESHOLD,
        'candidates': [{k: (os.path.relpath(v, d).replace('\\', '/') if k == 'step' and v else v)
                        for k, v in c.items() if k != 'reference'} for c in candidates],
        'winner': winner['route'] if winner else '0.6.1',
        'faces': winner['faces'] if winner else ref_faces,
        'winner_at_0': winner0['route'] if winner0 else '0.6.1',
        'faces_at_0': winner0['faces'] if winner0 else ref_faces,
        'other_rules': {r: {'winner': p[0]['route'] if p[0] else '0.6.1', 'faces': p[0]['faces'] if p[0] else ref_faces,
                            'winner_at_0': p[1]['route'] if p[1] else '0.6.1',
                            'faces_at_0': p[1]['faces'] if p[1] else ref_faces}
                        for r, p in picks.items() if r != rule},
        'delivered': (winner or {}).get('result'),
        'seconds': _seconds(row),
    }
    if winner is None:
        return None, 'v0.5.16 (fallback)'
    return winner['step'], winner['route']
