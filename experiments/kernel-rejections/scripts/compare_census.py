"""Census runs side by side: per part and per run, rounds, rejections, self-check hits, the weld and the faces made.

    python -I compare_census.py LABEL=CENSUS.jsonl [LABEL=CENSUS.jsonl ...]

Faces made (in memory, before merge_faces): flat + triangle + cylinder + cone + torus + sphere faces from build_on_mesh's
facts. Rejections by class (reason, raise line).
"""
import collections
import json
import sys

KINDS = ('flat_faces', 'triangle_faces', 'cylinder_faces', 'cone_faces', 'torus_faces', 'sphere_faces')


def load(path):
    parts, cur = {}, None
    for line in open(path, encoding='utf-8'):
        e = json.loads(line)
        if e['event'] == 'file':
            cur = parts.setdefault(e['file'], {'counts': collections.Counter(), 'classes': collections.Counter()})
        elif e['event'] == 'weld':
            cur['weld'] = f"{e['collapsed']} collapsed (skipped {e['skipped_link']} link, {e['skipped_flip']} flip), " \
                          f"largest move {e['largest_move_mm'] * 1000:.2f} um"
        else:
            cur['counts'][e['event']] += 1
            if e['event'] == 'reject':
                cur['classes'][(e['reason'][:40], e.get('line'))] += 1
            if e['event'] in ('done', 'failed'):
                cur['facts'] = e.get('facts') or {'error': e.get('error')}
                cur['seconds'] = e.get('seconds')
    return parts


def main():
    runs = []
    for arg in sys.argv[1:]:
        label, path = arg.split('=', 1)
        runs.append((label, load(path)))
    names = sorted({name for _, parts in runs for name in parts}, key=str.lower)
    for name in names:
        print(f'## {name}')
        for label, parts in runs:
            p = parts.get(name)
            if p is None:
                print(f'   {label:10s} no run')
                continue
            c, f = p['counts'], p.get('facts') or {}
            made = sum((f.get(k) or 0) for k in KINDS)
            faceted = sum((f.get('curved_patches_left_faceted') or {}).values())
            print(f"   {label:10s} assemblies {c['assemble'] + c['reject']:3d} rejected {c['reject']:3d} self-check {c['touching']:2d}"
                  f" | made {made:5d} (flat {f.get('flat_faces')}, triangles {f.get('triangle_faces')}, cyl {f.get('cylinder_faces')},"
                  f" torus {f.get('torus_faces')}) patches faceted {faceted}, given up by flats {f.get('triangles_given_up_by_flat_faces')}"
                  f" | {p.get('seconds')} s" + (f" | weld {p['weld']}" if p.get('weld') else ''))
            if p['classes']:
                print(f"              rejections: {dict(p['classes'])}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
