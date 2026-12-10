"""Parts list for a rerun that carves the blends OCC refused: for each part with a finished run, carve_blends.py
writes <carve dir>/<part>-carved.json, and the part's config gets "carved_blends" pointing to it.

usage: python -I make_carve_parts.py <parts.json> <out parts.json> <carve dir> <run dir> [<run dir> ...]
(each run dir holds <part>/ folders; the first run with a part's refillet output is used)
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    parts_json, out_json, carve_dir = sys.argv[1:4]
    runs = sys.argv[4:]
    os.makedirs(carve_dir, exist_ok=True)
    J = json.load(open(parts_json))
    parts = J['parts'] if isinstance(J, dict) else J
    done = []
    for p in parts:
        src = next((os.path.join(r, p['name']) for r in runs
                    if os.path.exists(os.path.join(r, p['name'], 'p-occ.step'))
                    and os.path.exists(os.path.join(r, p['name'], 'p-steps.json'))), None)
        if src is None:
            continue
        out = os.path.join(carve_dir, p['name'] + '-carved.json')
        log = os.path.join(carve_dir, p['name'] + '-carved.log')
        with open(log, 'w') as fh:
            code = subprocess.call([sys.executable, '-I', os.path.join(HERE, 'carve_blends.py'), src, p['stl'], out],
                                   stdout=fh, stderr=subprocess.STDOUT)
        if code != 0 or not os.path.exists(out):
            print('%s: carve_blends failed (exit %s), see %s' % (p['name'], code, log))
            continue
        n = len(json.load(open(out))['surfaces'])
        print('%s: %d carved surfaces from %s' % (p['name'], n, src))
        if n:
            cfg = p.setdefault('config', {})
            cfg['carved_blends'] = os.path.abspath(out)
            # the shared machine had under 14 GB free (2026-12-10 10:27): 8 block and fit workers, not 12
            cfg['block_jobs'] = min(int(cfg.get('block_jobs', 8)), 8)
            cfg['fit_jobs'] = min(int(cfg.get('fit_jobs', 8)), 8)
            done.append(p['name'])
    json.dump(J, open(out_json, 'w'), indent=1)
    print('parts with carved blends: %s -> %s' % (done, out_json))


if __name__ == '__main__':
    main()
