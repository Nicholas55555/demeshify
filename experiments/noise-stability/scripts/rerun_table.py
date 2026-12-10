"""Per run of the reruns: the earlier fixed engine's result (out/final.md) beside the engine's now.

    python -I rerun_table.py OUT.md --before FOLDER [FOLDER ...] --after FOLDER [FOLDER ...]

One row per part and copy: outcome, route (where it moved), faces, STEP reopen check, largest distance from the STL
and volume, before and after; then whether the copy agrees with its STL run (stability_table's rule), before and after.
"""
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from stability_table import collect, differences  # noqa: E402

ORDER = ['stl', 'v1', 'v2', 'v3', '3mf', 'j1']


def cell(record):
    if record is None:
        return '-'
    text = f"{record['faces']} faces"
    if record['status'] != 'accepted':
        text += f", {record['status']}"
    if record.get('step_reopened') is False:
        text += ', reopen fails'
    if record.get('max_deviation_mm') is not None:
        text += f", {record['max_deviation_mm']} mm"
    if record.get('volume_mm3'):
        text += f", {record['volume_mm3']:.3f} mm3"
    return text


def agrees(copies, copy):
    if copy == 'stl' or copies.get('stl') is None or copies.get(copy) is None:
        return ''
    return 'agrees' if not differences(copies['stl'], copies[copy]) else 'differs'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('out')
    parser.add_argument('--before', nargs='+', required=True)
    parser.add_argument('--after', nargs='+', required=True)
    args = parser.parse_args()
    before, after = collect(args.before), collect(args.after)
    lines = ['| part | copy | before (out/final.md) | now | with its STL, before -> now |', '|---|---|---|---|---|']
    for part in sorted(after, key=str.lower):
        for copy in sorted(after[part], key=lambda name: ORDER.index(name) if name in ORDER else 99):
            old, new = before.get(part, {}).get(copy), after[part][copy]
            route = ''
            if old is not None and old.get('route') != new.get('route'):
                route = f" (route {old.get('route')} -> {new.get('route')})"
            together = agrees(before.get(part, {}), copy)
            now = agrees(after[part], copy)
            lines.append(f'| {part} | {copy} | {cell(old)} | {cell(new)}{route} | '
                         f"{f'{together} -> {now}' if now else ''} |")
    pathlib.Path(args.out).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines))
    return 0


if __name__ == '__main__':
    sys.exit(main())
