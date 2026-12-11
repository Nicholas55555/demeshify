"""Parts list for the lettering run: the parts design-snap's lettering folder has a mask for, their config pointing
at the mask ("lettering") and at the lettering-free copies of the design files.

usage: python -I make_lettering_parts.py <parts.json> <lettering dir> <out parts.json>
"""
import json
import os
import sys


def main():
    parts_json, ldir, out_json = sys.argv[1:4]
    J = json.load(open(parts_json))
    parts = J['parts'] if isinstance(J, dict) else J
    keep = []
    for p in parts:
        mask = os.path.join(ldir, p['name'] + '-lettering.json')
        if not os.path.exists(mask):
            continue
        cfg = dict(p.get('config') or {})
        cfg['lettering'] = os.path.abspath(mask)
        # the shared machine had under 14 GB free (2026-12-10 10:27): fewer block and fit workers than the 12 elsewhere
        cfg['block_jobs'] = min(int(cfg.get('block_jobs', 8)), 8)
        cfg['fit_jobs'] = min(int(cfg.get('fit_jobs', 8)), 8)
        design = os.path.join(ldir, p['name'] + '-design.json')
        if os.path.exists(design):
            cfg['design_file'] = os.path.abspath(design)
        lite = os.path.join(ldir, 'lite', p['name'])
        if os.path.exists(lite + '-planes.json') or os.path.exists(lite + '-design-lite.json'):
            cfg['design_lite'] = os.path.abspath(lite)
        keep.append(dict(p, config=cfg))
        print('%s: mask %s, design %s, lite %s' % (p['name'], os.path.basename(mask),
                                                   os.path.basename(cfg.get('design_file', '-')),
                                                   cfg.get('design_lite', '-')))
    out = dict(J, parts=keep) if isinstance(J, dict) else keep
    json.dump(out, open(out_json, 'w'), indent=1)
    print('%d parts -> %s' % (len(keep), out_json))


if __name__ == '__main__':
    main()
