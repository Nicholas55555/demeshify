"""One row per part: v0.5.16 (release record, and its STEP measured) against a run_parts.py run with the pass on.

usage: python -I parts_table.py <v0.5.16 run record folder> <run_parts out folder>
Reads <out>/measure-NNN.json and <out>/v0516-measure-NNN.json (measure.py on v0.5.16's STEP), <out>/edges-NNN.txt.
"""
import json
import sys
from pathlib import Path

record, out = Path(sys.argv[1]), Path(sys.argv[2])


def facts(report_path):
    report = json.loads(report_path.read_text(encoding='utf-8'))
    on_mesh = (report.get('stages') or {}).get('on_mesh') or {}
    result = (report.get('stages') or {}).get('result') or {}
    return report, on_mesh, result


def measured(path):
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    return data[0] if isinstance(data, list) else data


def um(value):
    return '-' if value is None else f'{value * 1000:.3f}'


rows, notes = [], []
for folder in sorted(record.iterdir()):
    key = folder.name[:3]
    runs = sorted((out / key).glob('*/report.json')) if (out / key).exists() else []
    if not runs or not (folder / 'report.json').exists():
        continue
    rb, ob, resb = facts(folder / 'report.json')
    ra, oa, resa = facts(runs[0])
    mb, ma = measured(out / f'v0516-measure-{key}.json'), measured(out / f'measure-{key}.json')
    edges = (out / f'edges-{key}.txt').read_text(encoding='utf-8').strip().splitlines()[-1:] if (
        out / f'edges-{key}.txt').exists() else ['-']
    snap = oa.get('design_snap') or {}
    kept = sum((snap.get('kept') or {}).values())
    held_t = snap.get('held_for_tangent_junctions') or {}
    held_c = snap.get('held_beside_solved_corners') or {}
    corners = snap.get('reference_corners')
    row = {
        'part': folder.name, 'route': f"{resb.get('route')} -> {resa.get('route')}",
        'tier same': ob.get('tier') == oa.get('tier'), 'tier': oa.get('tier'),
        'faces': f"{ob.get('faces')} -> {oa.get('faces')}",
        'facets': f"{ob.get('triangle_faces')} -> {oa.get('triangle_faces')}",
        'gap edges': f"{ob.get('edges_stating_a_gap')} -> {oa.get('edges_stating_a_gap')}",
        'largest gap um': f"{um(ob.get('largest_stated_gap_mm'))} -> {um(oa.get('largest_stated_gap_mm'))}",
        'valid': None if ma is None else f"{ma['valid']} ({ma['solids']} solid{'s' if ma['solids'] != 1 else ''})",
        'volume change mm3': None if not (ma and mb) else f"{ma['volume_mm3'] - mb['volume_mm3']:+.4f}",
        'STL max um': None if not (ma and mb) else f"{um(mb['vertex_max_mm'])} -> {um(ma['vertex_max_mm'])}",
        'STL p95 um': None if not (ma and mb) else f"{um(mb['vertex_p95_mm'])} -> {um(ma['vertex_p95_mm'])}",
        'edges': edges[0],
        'kept': kept, 'held tangent c/f': f"{held_t.get('curved', 0)}/{held_t.get('flat', 0)}",
        'held corner c/f': f"{held_c.get('curved', 0)}/{held_c.get('flat', 0)}",
        'corners': None if corners is None else f"{corners.get('kept')} kept, {corners.get('found_again')} again",
        'error': (snap.get('error') or None),
        'drawn': (snap.get('compared_without_the_pass') or {}).get('kept'),
        'compared facets': (snap.get('compared_without_the_pass') or {}).get('facets'),
        'compared gaps': (snap.get('compared_without_the_pass') or {}).get('gap_edges'),
        'seconds': f"{rb.get('worker_elapsed_seconds')} -> {ra.get('worker_elapsed_seconds')}",
        'status': f"{rb.get('status')} -> {ra.get('status')}",
    }
    rows.append(row)
    if not row['tier same']:
        notes.append(f"{folder.name}: tier {ob.get('tier')!r} -> {oa.get('tier')!r}")
    if resb.get('route') != resa.get('route'):
        notes.append(f"{folder.name}: route {resb.get('route')} -> {resa.get('route')}")
    if ma is not None and (not ma['valid'] or (mb is not None and ma['solids'] != mb['solids'])):
        notes.append(f"{folder.name}: valid {ma['valid']}, solids {mb and mb['solids']} -> {ma['solids']}")
    if snap and corners is None:
        notes.append(f"{folder.name}: no reference plan (keep mode fell back to a fresh plan)")
    if snap.get('error'):
        notes.append(f"{folder.name}: the pass failed: {snap['error']}")
    if not snap:
        notes.append(f"{folder.name}: no design_snap facts (pass not run on the tier drawn)")
    if ma and mb and ma['vertex_max_mm'] > mb['vertex_max_mm'] + 1e-4:
        notes.append(f"{folder.name}: largest STL distance up {um(mb['vertex_max_mm'])} -> {um(ma['vertex_max_mm'])} um")
for row in rows:
    print(json.dumps(row))
print('NOTES' if notes else 'NOTES: none')
for note in notes:
    print('  ' + note)
