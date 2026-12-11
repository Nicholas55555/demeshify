"""What diagnose_rounds.py recorded, summed up: why the STL-surface route goes round, and what each round costs.

usage: python -I -B summarize_rounds.py <diag run folder> [<diag run folder> ...]
A diag run folder holds rounds.json (diagnose_rounds.py --out). Markdown on stdout:
- per part: rounds, rejected assemblies, plan attempts, time in _plan and _assemble (rejected rounds apart);
- the rejections by reason and by the line in _assemble that raised them, and by kind of patch;
- how many rounds one patch costs: the rungs of the easing ladder it walks down, one per round;
- what changes the state between plan attempts (the give_ups inside _plan);
- the helpers _plan spends its time in.
"""
import json
import os
import sys
from collections import Counter, defaultdict


def load(folder):
    with open(os.path.join(folder, 'rounds.json'), encoding='utf-8') as f:
        return json.load(f)


def rung(changed):
    """The ladder rung a give_up moved its patch to, from what it changed."""
    keys = [k for k in ('dropped', 'exact', 'cut', 'loose', 'plain', 'blunt', 'thick', 'unspared', 'sparing', 'meshed')
            if k in changed]
    return '+'.join(keys) if keys else 'nothing'


def main():
    parts = [(os.path.basename(os.path.normpath(folder)), load(folder)) for folder in sys.argv[1:]]
    print('## Rounds per part\n')
    print('| part | faces | rounds | rejected | attempts (max per round) | plan s | assemble s (in rejected rounds) | '
          'patches rejected | most rounds for one patch |')
    print('|---|---|---|---|---|---|---|---|---|')
    reasons, lines, kinds, rungs, plan_reasons, helpers = Counter(), Counter(), Counter(), Counter(), Counter(), Counter()
    walks = Counter()
    totals = defaultdict(float)
    for name, d in parts:
        rounds = d['rounds']
        rejected = [r for r in rounds if r['assemble'] and r['assemble']['outcome'] != 'built']
        attempts = [len(r['attempts']) for r in rounds]
        plan_s = sum(r['plan_s'] for r in rounds)
        asm_s = sum(r['assemble_s'] or 0 for r in rounds)
        asm_rej = sum(r['assemble_s'] or 0 for r in rejected)
        per_patch = Counter()
        for r in rejected:
            a = r['assemble']
            reasons[a['reason']] += 1
            lines[tuple(a['raised_at'] or ('?', 0))] += 1
            for number, kind, triangles in a.get('patches', []):
                kinds[kind] += 1
                per_patch[(r['tier'], number)] += 1
            for e in r['after']:
                rungs[rung(e['changed'])] += 1
        for r in rounds:
            for attempt in r['attempts']:
                for e in attempt['give_ups']:
                    plan_reasons[e['reason'] or e['call']] += 1
            for helper, seconds in r['helpers'].items():
                helpers[helper] += seconds
        for count in per_patch.values():
            walks[count] += 1
        totals['plan'] += plan_s
        totals['assemble'] += asm_s
        totals['assemble_rejected'] += asm_rej
        totals['rounds'] += len(rounds)
        totals['rejected'] += len(rejected)
        totals['attempts'] += sum(attempts)
        print('| %s | %s | %d | %d | %d (%d) | %.1f | %.1f (%.1f) | %d | %d |' % (
            name, d.get('faces'), len(rounds), len(rejected), sum(attempts), max(attempts or [0]), plan_s, asm_s, asm_rej,
            len(per_patch), max(per_patch.values() or [0])))
    print('| **all** | | %d | %d | %d | %.1f | %.1f (%.1f) | | |\n' % (
        totals['rounds'], totals['rejected'], totals['attempts'], totals['plan'], totals['assemble'],
        totals['assemble_rejected']))
    print('## Why _assemble rejected the plan\n')
    print('| reason | rejections |')
    print('|---|---|')
    for reason, count in reasons.most_common():
        print('| %s | %d |' % (reason, count))
    print('\n| raised in, line | rejections |')
    print('|---|---|')
    for (function, line), count in lines.most_common():
        print('| %s, %s | %d |' % (function, line, count))
    print('\n| kind of patch rejected | rejections |')
    print('|---|---|')
    for kind, count in kinds.most_common():
        print('| %s | %d |' % (kind, count))
    print('\n## What each rejection did to the patch (the rung of the easing ladder)\n')
    print('| rung | rejections |')
    print('|---|---|')
    for name, count in rungs.most_common():
        print('| %s | %d |' % (name, count))
    print('\n| rejections of one patch | patches |')
    print('|---|---|')
    for count, patches in sorted(walks.items()):
        print('| %d | %d |' % (count, patches))
    print('\n## Give-ups inside _plan (each one makes another attempt)\n')
    print('| reason | give-ups |')
    print('|---|---|')
    for reason, count in plan_reasons.most_common(15):
        print('| %s | %d |' % (reason, count))
    crowded_parts = [(name, d) for name, d in parts if any('crowded' in r for r in d['rounds'])]
    if crowded_parts:
        print('\n## The gap check: every crowded vertex, round by round (diagnosis copy of the engine)\n')
        print('A vertex is crowded when a gap stated there is larger than its share of the smallest edge beside it. '
              'The check rejects only the worst one each round.\n')
        print('| part | rounds with a gap check | crowded in the first | rejections at a vertex crowded in the first '
              '(same patches) | most crowded in one round |')
        print('|---|---|---|---|---|')
        for name, d in crowded_parts:
            checked = [r for r in d['rounds'] if 'crowded' in r]
            first = {entry[0]: tuple(entry[3]) for entry in checked[0]['crowded']} if checked else {}
            gap_rejections = [r for r in d['rounds'] if r['assemble'] and r['assemble']['outcome'] != 'built'
                              and (r['assemble'].get('detail') or {}).get('gap')]
            known = sum(1 for r in gap_rejections if r['assemble']['detail'].get('vertex') is not None
                        and int(r['assemble']['detail']['vertex']) in first
                        and first[int(r['assemble']['detail']['vertex'])] == tuple(r['assemble']['numbers']))
            print('| %s | %d | %d | %d of %d | %d |' % (name, len(checked), len(first), known, len(gap_rejections),
                                                       max(len(r['crowded']) for r in checked)))
    print('\n## Where _plan and the loop spend their time (s, all rounds)\n')
    print('| helper | s |')
    print('|---|---|')
    for helper, seconds in helpers.most_common():
        print('| %s | %.1f |' % (helper, seconds))


if __name__ == '__main__':
    main()
