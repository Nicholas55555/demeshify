"""A runnable engine with the design-snap pass, built beside the repository's own (which is not changed): the engine
copied to a new folder, patch/design_snap.py added as flatface/design_snap.py, and patch/rebuild_patches.diff (the
pass's hooks) applied to the copy's flatface/rebuild_patches.py.

usage: python -I make_engine.py <repository root> <new folder>

Copies flatface/ (with its compiled module), the top-level flatface_*.py modules and scripts/Benchmark-Rebuild.py.
The diff was made against v0.5.16's rebuild_patches.py. Each hunk goes where its lines are found, so changes
elsewhere in the file (v0.6.0's noise fixes) do not stop it; a hunk whose lines are not there stops it, named.
Line endings do not matter. Writes <new folder>/DESIGN_SNAP_ENGINE.json: where it came from, and where each hunk
went.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def parse(diff):
    """the hunks of a one-file unified diff: (first line of the original, old lines, new lines), lines without endings"""
    lines = diff.splitlines()
    out, i = [], 0
    while i < len(lines):
        m = re.match(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@', lines[i])
        i += 1
        if not m:
            continue
        old_n = int(m.group(2)) if m.group(2) is not None else 1
        new_n = int(m.group(4)) if m.group(4) is not None else 1
        old, new = [], []
        while len(old) < old_n or len(new) < new_n:
            line = lines[i]
            i += 1
            if line.startswith('\\'):                 # "\ No newline at end of file"
                continue
            tag, text = (line[0], line[1:]) if line else (' ', '')
            if tag == ' ':
                old.append(text)
                new.append(text)
            elif tag == '-':
                old.append(text)
            elif tag == '+':
                new.append(text)
            else:
                raise SystemExit(f'not a unified diff line ({i}): {line!r}')
        out.append((int(m.group(1)), old, new))
    return out


def find(lines, block, expected):
    """where `block` starts in `lines`, nearest to `expected`; None when it is nowhere"""
    n = len(block)
    for distance in range(len(lines) + 1):
        for at in (expected - distance, expected + distance):
            if 0 <= at <= len(lines) - n and lines[at:at + n] == block:
                return at
    return None


def apply(text, hunks):
    ending = '\r\n' if '\r\n' in text else '\n'
    lines = [line.rstrip('\r') for line in text.split('\n')]
    if lines and lines[-1] == '':
        lines.pop()
        last = True
    else:
        last = False
    placed, shift = [], 0
    for number, (start, old, new) in enumerate(hunks, 1):
        old = [line.rstrip('\r') for line in old]
        new = [line.rstrip('\r') for line in new]
        where = find(lines, old, start - 1 + shift)
        if where is None:
            raise SystemExit(f'hunk {number} of the diff (line {start} of v0.5.16 rebuild_patches.py) does not apply: '
                             'its lines are not in this rebuild_patches.py')
        lines[where:where + len(old)] = new
        placed.append({'hunk': number, 'original_line': start, 'placed_at': where + 1,
                       'offset': where - (start - 1 + shift)})   # lines the file differs from v0.5.16 before it
        shift = where - (start - 1) + len(new) - len(old)
    return ending.join(lines) + (ending if last else ''), placed


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('root', help='the repository root (it holds flatface/)')
    parser.add_argument('out', help='a new folder for the engine with the pass')
    args = parser.parse_args()
    root, out = Path(args.root).resolve(), Path(args.out).resolve()
    if not (root / 'flatface' / 'rebuild_patches.py').is_file():
        raise SystemExit(f'{root} holds no flatface/rebuild_patches.py')
    if out.exists():
        raise SystemExit(f'{out} exists already: give a new folder')
    if out == root or root in out.parents and out.parent == root / 'flatface':
        raise SystemExit('the new folder may not be the engine itself')
    try:
        return build(root, out)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)        # the folder this made, and nothing else (it did not exist)
        raise


def build(root, out):
    shutil.copytree(root / 'flatface', out / 'flatface', ignore=shutil.ignore_patterns('__pycache__'))
    copied = ['flatface/']
    for path in sorted(root.glob('flatface_*.py')):
        shutil.copy2(path, out / path.name)
        copied.append(path.name)
    bench = root / 'scripts' / 'Benchmark-Rebuild.py'
    if bench.is_file():
        (out / 'scripts').mkdir()
        shutil.copy2(bench, out / 'scripts' / bench.name)
        copied.append('scripts/Benchmark-Rebuild.py')
    shutil.copy2(HERE / 'patch' / 'design_snap.py', out / 'flatface' / 'design_snap.py')
    target = out / 'flatface' / 'rebuild_patches.py'
    diff = (HERE / 'patch' / 'rebuild_patches.diff').read_text(encoding='utf-8')
    text, placed = apply(target.read_bytes().decode('utf-8'), parse(diff))
    target.write_bytes(text.encode('utf-8'))
    record = {'from': str(root), 'copied': copied,
              'rebuild_patches_before_sha256': sha(root / 'flatface' / 'rebuild_patches.py'),
              'rebuild_patches_after_sha256': sha(target),
              'design_snap_sha256': sha(out / 'flatface' / 'design_snap.py'),
              'diff_sha256': sha(HERE / 'patch' / 'rebuild_patches.diff'), 'hunks': placed}
    (out / 'DESIGN_SNAP_ENGINE.json').write_text(json.dumps(record, indent=1), encoding='utf-8')
    moved = [p for p in placed if p['offset']]
    print(f'engine with the design-snap pass in {out}: {len(placed)} hunks applied'
          + (f', {len(moved)} of them shifted (the file differs from v0.5.16 elsewhere)' if moved else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
