"""Per part: does the fixed engine differ from the base one, and do the noisy copies agree with their STL under each.

    python -I stability_table.py OUT_PREFIX --reference FOLDER --base FOLDER [FOLDER ...] --fixed FOLDER [FOLDER ...]

Every FOLDER holds run folders (NNN-name/report.json, as Benchmark-Rebuild.py or the desktop record writes them).
`--reference` is v0.5.16's record (desktop-cold-real-parts). `--base` and `--fixed` list each engine's run folders:
the STLs, their jittered copies and the 3MFs, in any number of folders. A run's part is the stem of its source file
with a jitter tag (-v1, -j2 ...) taken off; its copy is that tag, or the source's format ('stl', '3mf').

Two runs agree when outcome, route, face count and the STEP's reopen check are the same, the largest distance from
the STL is within 1 um and the volume within 1e-5 of it. Per part the table gives:
- v0.5.16's faces and distance; the base and fixed engines' on the STL, and the direction of any change (faces, distance,
  outcome);
- per engine, which copies disagree with that engine's STL run and how ('-j' copies are the per-vertex stress test and
  are listed apart).

Writes OUT_PREFIX.json and OUT_PREFIX.md.
"""
import argparse
import json
import pathlib
import re
import sys

TAG = re.compile(r'^(?P<stem>.*)-(?P<tag>[vjz]\d+)$')


def runs_in(folder):
    for report in sorted(pathlib.Path(folder).glob('*/report.json')):
        data = json.loads(report.read_text(encoding='utf-8'))
        source = pathlib.PureWindowsPath(data['source']['path'])
        stem, copy = source.stem, source.suffix.lower().lstrip('.')
        match = TAG.match(stem)
        if match:
            stem, copy = match.group('stem'), match.group('tag')
        result = data.get('stages', {}).get('result', {}) or {}
        on_mesh = data.get('stages', {}).get('on_mesh', {}) or {}
        yield stem, copy, {
            'status': data.get('status'), 'route': result.get('route'), 'faces': result.get('faces'),
            'face_kinds': result.get('face_kinds'), 'triangle_faces': on_mesh.get('triangle_faces'),
            'gap_edges': on_mesh.get('edges_stating_a_gap'), 'volume_mm3': result.get('volume_mm3'),
            'max_deviation_mm': result.get('max_deviation_mm'), 'step_reopened': result.get('step_reopened'),
            'seconds': data.get('worker_elapsed_seconds'), 'folder': f'{pathlib.Path(folder).name}/{report.parent.name}',
        }


def collect(folders):
    found = {}
    for folder in folders:
        for stem, copy, record in runs_in(folder):
            found.setdefault(stem, {})[copy] = record
    return found


def differences(a, b):
    reasons = []
    for key in ('status', 'route', 'faces', 'step_reopened'):
        if a.get(key) != b.get(key):
            reasons.append(f'{key} {a.get(key)} -> {b.get(key)}')
    if a.get('max_deviation_mm') is not None and b.get('max_deviation_mm') is not None:
        if abs(a['max_deviation_mm'] - b['max_deviation_mm']) > 1e-3:
            reasons.append(f"distance {a['max_deviation_mm']} -> {b['max_deviation_mm']}")
    if a.get('volume_mm3') and b.get('volume_mm3'):
        if abs(a['volume_mm3'] - b['volume_mm3']) > 1e-5 * abs(a['volume_mm3']):
            reasons.append(f"volume {a['volume_mm3']:.3f} -> {b['volume_mm3']:.3f}")
    return reasons


def direction(base, fixed):
    if base is None or fixed is None:
        return 'missing'
    notes = []
    if base['status'] != fixed['status']:
        notes.append(f"outcome {base['status']} -> {fixed['status']}")
    if base.get('faces') is not None and fixed.get('faces') is not None and base['faces'] != fixed['faces']:
        change = fixed['faces'] - base['faces']
        notes.append(f"{'fewer' if change < 0 else 'more'} faces ({base['faces']} -> {fixed['faces']})")
    if base.get('route') != fixed.get('route'):
        notes.append(f"route {base.get('route')} -> {fixed.get('route')}")
    if (base.get('max_deviation_mm') is not None and fixed.get('max_deviation_mm') is not None
            and abs(base['max_deviation_mm'] - fixed['max_deviation_mm']) > 1e-3):
        notes.append(f"distance {base['max_deviation_mm']} -> {fixed['max_deviation_mm']}")
    if base.get('step_reopened') != fixed.get('step_reopened'):
        notes.append(f"reopen check {base.get('step_reopened')} -> {fixed.get('step_reopened')}")
    return '; '.join(notes) if notes else 'same'


def agreement(copies):
    first = copies.get('stl')
    if first is None:
        return {'note': 'no STL run'}, [], []
    realistic, stress = [], []
    for copy, record in sorted(copies.items()):
        if copy == 'stl':
            continue
        reasons = differences(first, record)
        (stress if copy.startswith('j') or copy.startswith('z') else realistic).append((copy, reasons))
    return first, realistic, stress


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('out')
    parser.add_argument('--reference', required=True)
    parser.add_argument('--base', nargs='+', required=True)
    parser.add_argument('--fixed', nargs='+', required=True)
    args = parser.parse_args()
    reference = {stem: copies.get('stl') for stem, copies in collect([args.reference]).items()}
    base, fixed = collect(args.base), collect(args.fixed)
    rows = []
    for stem in sorted(set(reference) | set(base) | set(fixed), key=str.lower):
        row = {'part': stem, 'v0516': reference.get(stem)}
        for name, runs in (('base', base), ('fixed', fixed)):
            first, realistic, stress = agreement(runs.get(stem, {}))
            row[name] = {'stl': first, 'copies': {copy: reasons for copy, reasons in realistic},
                         'stress': {copy: reasons for copy, reasons in stress}}
        row['fixed_vs_base'] = direction(row['base']['stl'] if isinstance(row['base']['stl'], dict) and 'status' in row['base']['stl'] else None,
                                         row['fixed']['stl'] if isinstance(row['fixed']['stl'], dict) and 'status' in row['fixed']['stl'] else None)
        rows.append(row)
    pathlib.Path(args.out + '.json').write_text(json.dumps(rows, indent=1), encoding='utf-8')

    def verdict(entry):
        copies = entry['copies']
        if not copies:
            return 'no copies'
        bad = {copy: reasons for copy, reasons in copies.items() if reasons}
        text = f"{len(copies) - len(bad)}/{len(copies)} agree"
        if bad:
            text += ': ' + '; '.join(f"{copy} ({', '.join(reasons)})" for copy, reasons in bad.items())
        stress = {copy: reasons for copy, reasons in entry['stress'].items() if reasons}
        if entry['stress']:
            text += f" [per-vertex: {len(entry['stress']) - len(stress)}/{len(entry['stress'])} agree]"
        return text

    lines = ['# Noise stability: engine runs per part', '',
             '| part | v0.5.16 faces / distance | base: faces / distance | fixed: faces / distance | fixed vs base | '
             'base: copies agree with its STL | fixed: copies agree with its STL |',
             '|---|---|---|---|---|---|---|']
    for row in rows:
        ref = row['v0516'] or {}
        cells = [row['part'], f"{ref.get('faces')} / {ref.get('max_deviation_mm')}"]
        for name in ('base', 'fixed'):
            first = row[name]['stl'] if isinstance(row[name]['stl'], dict) else {}
            cells.append(f"{first.get('faces')} / {first.get('max_deviation_mm')}" + (
                '' if first.get('status') in (None, 'accepted') else f" ({first.get('status')})"))
        cells.append(row['fixed_vs_base'])
        cells += [verdict(row['base']), verdict(row['fixed'])]
        lines.append('| ' + ' | '.join(str(cell) for cell in cells) + ' |')
    pathlib.Path(args.out + '.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines))
    return 0


if __name__ == '__main__':
    sys.exit(main())
