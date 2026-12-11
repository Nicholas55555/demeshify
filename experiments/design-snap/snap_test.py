"""Run the design-snap pass alone on one STL (the engine's first-tier preparation, then the pass) and print what it
found, kept and refused.

usage: python -I snap_test.py <engine folder> <stl> [--json OUT] [--quiet]
"""
import argparse
import json
import sys
import time
from collections import Counter

parser = argparse.ArgumentParser()
parser.add_argument('engine')
parser.add_argument('stl')
parser.add_argument('--json')
parser.add_argument('--quiet', action='store_true')
args = parser.parse_args()
sys.path.insert(0, args.engine)
sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
from gather import prepare  # noqa: E402
from flatface import design_snap  # noqa: E402

started = time.perf_counter()
data = prepare(args.engine, args.stl)
prepared = time.perf_counter() - started
report = design_snap.snap_engine(data['mesh'], data['groups'], data['planes'], data['candidates'])
print(f'prepare {prepared:.1f} s, pass {report["summary"]["seconds"]:.1f} s')
print(json.dumps(report['summary'], indent=1))
kept = [entry for entry in report['relations'] if entry.get('kept')]
refused = [entry for entry in report['relations'] if not entry.get('kept')]
print('kept by kind', dict(Counter(entry['relation'] for entry in kept)))
print('refused by kind', dict(Counter(entry['relation'] for entry in refused)))
if not args.quiet:
    for entry in report['relations']:
        if entry['relation'] == 'direction' and entry.get('kept') and entry.get('turn_arcsec', 0) < 1e-3:
            continue
        flag = 'KEPT   ' if entry.get('kept') else 'refused'
        moved = entry.get('moved_mm')
        moved = '' if moved is None else f' moved {moved * 1000:.4f} um'
        why = '' if entry.get('kept') else f"  [{entry.get('why', '')}]"
        print(f"{flag} {entry['relation']:12s} {entry['surfaces']} {entry['what']}{moved}{why}")
    print('\nchanged surfaces:')
    for item in report['changed']:
        if item['kind'] == 'plane' and not item['relations']:
            continue
        print(f"  {item['name']:8s} {item['relations']} {item['direction']}\n      was {item['was']}\n      now {item['now']}")
if args.json:
    with open(args.json, 'w', encoding='utf-8') as handle:
        json.dump(report, handle, indent=1, default=float)
