"""Summary of a census (census_run.py's JSONL): rejected assemblies ranked by class, per part, with the kernel's view.

    python -I census_summary.py CENSUS.jsonl OUT.md

A class is the rejection's reason and its raise line in rebuild_patches.py; for "the kernel did not accept its face" the
refused shape's statuses are tallied too. Give-ups inside _plan (no assembly) are counted apart, by reason and caller.
"""
import collections
import json
import pathlib
import sys


def main():
    parts, cur = [], None
    for line in open(sys.argv[1], encoding='utf-8'):
        event = json.loads(line)
        if event['event'] == 'file':
            cur = {'file': event['file'], 'events': []}
            parts.append(cur)
        else:
            cur['events'].append(event)
    classes = collections.Counter()
    class_parts = collections.defaultdict(set)
    class_kinds = collections.defaultdict(collections.Counter)
    statuses = collections.defaultdict(collections.Counter)
    gaps = collections.defaultdict(list)
    plan_give_ups = collections.Counter()
    rows = []
    for part in parts:
        events = part['events']
        rejects = [e for e in events if e['event'] == 'reject']
        assembles = sum(1 for e in events if e['event'] == 'assemble') + len(rejects)
        done = next((e for e in events if e['event'] in ('done', 'failed')), {})
        facts = done.get('facts') or {}
        for e in rejects:
            key = (e['reason'], e.get('line'))
            classes[key] += 1
            class_parts[key].add(part['file'])
            for kind in e.get('kinds') or []:
                class_kinds[key][kind] += 1
            for refused in e.get('refused') or []:
                for status in (refused.get('statuses') or {}):
                    statuses[key][status] += 1
                if refused.get('vertex_gap'):
                    gaps[key].append(refused['vertex_gap'])
        for e in events:
            if e['event'] == 'give_up' and not e['caller'].startswith('build_on_mesh'):
                plan_give_ups[(e['reason'], e['caller'].split(':')[0])] += 1
        rows.append((part['file'], assembles, len(rejects), sum(1 for e in events if e['event'] == 'set_aside'),
                     sum(e.get('seconds', 0) for e in events if e['event'] in ('plan', 'assemble', 'reject')),
                     facts.get('triangle_faces'), facts.get('curved_triangles_left_faceted'),
                     facts.get('triangles_given_up_by_flat_faces'), done.get('seconds'), done.get('error')))
    total_assemblies = sum(row[1] for row in rows)
    total_rejects = sum(row[2] for row in rows)
    lines = ['# Census of the STL-surface route\'s rounds (live 0.6.0, 27 parts)', '',
             f'{total_assemblies} whole-part assemblies, {total_rejects} rejected, over {len(parts)} parts.', '',
             '## Rejected assemblies by class', '',
             '| rejections | parts | reason | raised at | band kinds | the kernel\'s statuses on the refused shape |',
             '|---|---|---|---|---|---|']
    for key, count in classes.most_common():
        reason, line = key
        kinds = ', '.join(f'{kind} {n}' for kind, n in class_kinds[key].most_common())
        found = ', '.join(f'{status} {n}' for status, n in statuses[key].most_common(6))
        if gaps[key]:
            worst = max(gaps[key], key=lambda gap: gap['gap'] / max(gap['allowed'], 1e-12))
            found += (f"; worst vertex gap {worst['gap']:.2e} mm against {worst['allowed']:.1e} allowed "
                      f"(vertex {worst['vertex_tol']:.1e}, edge {worst['edge_tol']:.1e}, {worst['curve']})")
        lines.append(f'| {count} | {len(class_parts[key])} | {reason} | {line} | {kinds} | {found} |')
    lines += ['', '## Per part', '',
              '| part | assemblies | rejected | set aside | plan+assemble s | triangle faces | curved triangles left faceted '
              '| triangles given up by flat faces | seconds |', '|---|---|---|---|---|---|---|---|---|']
    for row in sorted(rows, key=lambda r: -r[2]):
        lines.append(f'| {row[0]} | {row[1]} | {row[2]} | {row[3]} | {row[4]:.1f} | {row[5]} | {row[6]} | {row[7]} | '
                     f'{row[8]}{" FAILED " + row[9] if row[9] else ""} |')
    lines += ['', '## Give-ups inside _plan (no assembly spent)', '', '| count | reason | caller |', '|---|---|---|']
    for (reason, caller), count in plan_give_ups.most_common(15):
        lines.append(f'| {count} | {reason} | {caller} |')
    pathlib.Path(sys.argv[2]).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines[:40]))
    return 0


if __name__ == '__main__':
    sys.exit(main())
