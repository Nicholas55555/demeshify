"""Copies of a part's design-snap input files without the surfaces of its lettering (a detect.py mask): every record
whose box lies inside a lettering region's box, except planes on the host plane itself (the host stays and runs on
across the footprint). Same formats; each file gains 'lettering_left_out' (what went and from which region).

usage: python -I strip_inputs.py <mask.json> <design-snap-input folder> <out folder> [--route-surfaces <p-surfaces.json>]
Writes <out>/<part>-design.json and <out>/lite/<part>-planes.json, <part>-design-lite.json. With --route-surfaces, also
<out>/<part>-route-surfaces-without-lettering.json: the route's last list less the surfaces made only of v0.5.16 faces
inside the lettering (mask 'drop_faces'), for reference.
"""
import argparse
import json
from pathlib import Path

import numpy as np


def inside(record, region, pad=0.01):
    box = record.get('bbox')
    if not box:
        return False
    lo, hi = np.array(box[0], float), np.array(box[1], float)
    rlo, rhi = np.array(region['box'][0], float) - pad, np.array(region['box'][1], float) + pad
    return bool(np.all(lo >= rlo) and np.all(hi <= rhi))


def on_host(record, region):
    s = record.get('snapped') or {}
    if s.get('kind') != 'plane':
        return False
    normal = np.array(region['frame']['normal'], float)
    n = np.array(s['normal'], float)
    along = float(n @ normal)
    return abs(abs(along) - 1) < 1e-9 and abs(along * float(s['level']) - float(region['host']['offset'])) < 1e-4


def strip(records, regions):
    kept, gone = [], []
    for record in records:
        hit = next((r['name'] for r in regions if inside(record, r) and not on_host(record, r)), None)
        if hit:
            gone.append({'name': record.get('name'), 'kind': (record.get('snapped') or {}).get('kind',
                                                                                             record.get('kind')),
                         'region': hit})
        else:
            kept.append(record)
    return kept, gone


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mask')
    parser.add_argument('source')
    parser.add_argument('out')
    parser.add_argument('--route-surfaces')
    args = parser.parse_args()
    mask = json.load(open(args.mask, encoding='utf-8'))
    part, regions = mask['part'], mask['regions']
    source, out = Path(args.source), Path(args.out)
    (out / 'lite').mkdir(parents=True, exist_ok=True)
    note = f'surfaces inside the lettering of {part} (lettering/{part}-lettering.json) left out'
    rows = {}
    for rel, key in ((f'{part}-design.json', 'surfaces'), (f'lite/{part}-planes.json', 'planes'),
                     (f'lite/{part}-design-lite.json', 'surfaces')):
        data = json.load(open(source / rel, encoding='utf-8'))
        before = len(data[key])
        data[key], gone = strip(data[key], regions)
        if key == 'surfaces' and 'strip_cylinders' in data:
            data['strip_cylinders'], more = strip(data['strip_cylinders'], regions)
            gone += more
        data['lettering_left_out'] = {'note': note, 'records': gone}
        json.dump(data, open(out / rel, 'w', encoding='utf-8'), indent=1)
        rows[rel] = {'before': before, 'left_out': len(gone), 'after': len(data[key])}
    if args.route_surfaces and mask.get('drop_faces') is not None:
        drop = set(mask['drop_faces'])
        design = json.load(open(args.route_surfaces, encoding='utf-8'))
        kept = [d for d in design if not (d['faces'] and all(f in drop for f in d['faces']))]
        json.dump({'note': f'the route\'s design surfaces of {part} (sharp.py <prefix>-surfaces.json, '
                           f'{Path(args.route_surfaces).parent.name}) less those made only of v0.5.16 faces inside '
                           'the lettering (mask drop_faces); for reference: the route builds its own list',
                   'surfaces': kept}, open(out / f'{part}-route-surfaces-without-lettering.json', 'w', encoding='utf-8'))
        rows['route surfaces'] = {'before': len(design), 'left_out': len(design) - len(kept), 'after': len(kept)}
    for rel, row in rows.items():
        print(f'{part} {rel}: {row}')


if __name__ == '__main__':
    main()
