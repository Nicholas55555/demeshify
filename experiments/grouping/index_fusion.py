"""index_fusion.py <fusion dir>

Builds <dir>/index.json from the <part>-grouped[-bicubic].faces.json lists in the folder, in package_fusion.py's
format. Each list's `step` is pointed at the STEP in this folder (lists copied from another package keep their old
path), and each SHA-256 is recomputed from the STEP's bytes and checked against the list's.
"""
import glob
import hashlib
import json
import os
import sys


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for block in iter(lambda: fh.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def main():
    folder = sys.argv[1]
    index = {}
    bad = []
    for fj in sorted(glob.glob(os.path.join(folder, '*-grouped*.faces.json'))):
        name = os.path.basename(fj)[:-len('.faces.json')]
        kind = 'bicubic' if name.endswith('-grouped-bicubic') else 'exact'
        part = name[:-len('-grouped-bicubic')] if kind == 'bicubic' else name[:-len('-grouped')]
        step = os.path.join(folder, name + '.step')
        d = json.load(open(fj, encoding='utf-8'))
        digest = sha256(step)
        if digest != d['sha256']:
            bad.append((name, d['sha256'][:16], digest[:16]))
        step_rel = step.replace('\\', '/')
        if d.get('step') != step_rel:
            d['step'] = step_rel
            with open(fj, 'w', encoding='utf-8') as fh:
                json.dump(d, fh, indent=1)
        index.setdefault(part, dict(part=part))[kind] = dict(
            step=step_rel, sha256=digest, faces=d['faces'], v0516_faces=d['v0516_faces'],
            new_faces=sum(f.get('made', 'new') == 'new' for f in d['new_faces']),
            grown_faces=sum(f.get('made') == 'grown' for f in d['new_faces']), faces_json=step_rel[:-5] + '.faces.json')
    with open(os.path.join(folder, 'index.json'), 'w', encoding='utf-8') as fh:
        json.dump([index[p] for p in sorted(index)], fh, indent=1)
    for p in sorted(index):
        e = index[p]
        print('%-28s exact %s %5d faces (%5d), %3d new, %d grown | bicubic %s, %3d new, %d grown' % (
            p, e['exact']['sha256'], e['exact']['faces'], e['exact']['v0516_faces'], e['exact']['new_faces'],
            e['exact']['grown_faces'], e['bicubic']['sha256'] if 'bicubic' in e else '-',
            e['bicubic']['new_faces'] if 'bicubic' in e else 0, e['bicubic']['grown_faces'] if 'bicubic' in e else 0))
    if bad:
        print('SHA-256 MISMATCH (list, file):', bad)
        sys.exit(1)


if __name__ == '__main__':
    main()
