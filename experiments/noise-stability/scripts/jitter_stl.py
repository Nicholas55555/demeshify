"""Copies of a binary STL with every vertex nudged by one float32 step (ULP) per coordinate.

    python -I jitter_stl.py SOURCE.stl OUT_FOLDER --seeds 1 2 3 [--mode pm1|pm1zero|value]

Modes:
- pm1 (default): each distinct vertex (identical float32 triples are one vertex, as the engine's weld sees them)
  gets every coordinate moved one step up or down, independently. This also breaks the exact equalities a CAD
  export keeps (every corner of a face square to an axis shares that coordinate), so it is harsher than any
  re-export: a stress test.
- pm1zero: the same with -1, 0 or +1 steps.
- value: each distinct float32 value moves one step up or down, and every coordinate holding that value (on any
  axis) moves with it. Equal coordinates stay equal, as when the same design is written again: this is the kind of
  noise that separates an STL from a 3MF printed from it (the 3MF's digits are a fixed function of each float32
  value).

Steps use numpy's nextafter in float32. Triangles keep their order and winding, the 80-byte header and the attribute
bytes, so triangle i of a copy is triangle i of the source. A copy where two vertices would meet is refused for that
seed rather than written.

Writes OUT_FOLDER/<stem>-j<seed>.stl (pm1), -z<seed> (pm1zero) or -v<seed> (value), one JSON line per copy.
"""
import argparse
import json
import pathlib
import struct
import sys

import numpy as np

RECORD = np.dtype([('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')])


def read_stl(path):
    data = pathlib.Path(path).read_bytes()
    if len(data) < 84:
        raise SystemExit(f'{path}: too short for a binary STL')
    count = struct.unpack_from('<I', data, 80)[0]
    if len(data) != 84 + 50 * count:
        raise SystemExit(f'{path}: not a binary STL of {count} triangles (size {len(data)})')
    return data[:80], np.frombuffer(data, dtype=RECORD, offset=84, count=count).copy()


def write_stl(path, header, records):
    corners = records['v'].astype(np.float64)
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    length = np.linalg.norm(normals, axis=1)
    normals = np.divide(normals, length[:, None], out=np.zeros_like(normals), where=length[:, None] > 0)
    records = records.copy()
    records['n'] = normals.astype(np.float32)
    with open(path, 'wb') as stream:
        stream.write(header)
        stream.write(struct.pack('<I', len(records)))
        stream.write(records.tobytes())


def jitter(records, seed, mode):
    corners = records['v'].reshape(-1, 3)
    unique, inverse = np.unique(corners, axis=0, return_inverse=True)
    inverse = inverse.ravel()
    rng = np.random.default_rng(seed)
    if mode == 'pm1':
        steps = rng.choice(np.array([-1, 1]), size=unique.shape)
    elif mode == 'pm1zero':
        steps = rng.integers(-1, 2, size=unique.shape)
    else:                                              # one step per distinct float32 value, whichever axis holds it
        values, back = np.unique(unique.ravel(), return_inverse=True)
        steps = rng.choice(np.array([-1, 1]), size=len(values))[back.ravel()].reshape(unique.shape)
    up = np.nextafter(unique, np.float32(np.inf)).astype(np.float32)
    down = np.nextafter(unique, np.float32(-np.inf)).astype(np.float32)
    moved = np.where(steps > 0, up, np.where(steps < 0, down, unique)).astype(np.float32)
    if len(np.unique(moved, axis=0)) != len(unique):
        return None, 'two vertices would meet'
    faces = inverse.reshape(-1, 3)
    out = records.copy()
    out['v'] = moved[faces]
    shift = np.abs(moved.astype(np.float64) - unique.astype(np.float64)).max()
    return out, float(shift)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('source')
    parser.add_argument('out')
    parser.add_argument('--seeds', type=int, nargs='+', default=[1, 2, 3])
    parser.add_argument('--mode', choices=('pm1', 'pm1zero', 'value'), default='pm1')
    args = parser.parse_args()
    header, records = read_stl(args.source)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = pathlib.Path(args.source).stem
    tag = {'pm1': 'j', 'pm1zero': 'z', 'value': 'v'}[args.mode]
    for seed in args.seeds:
        moved, shift = jitter(records, seed, args.mode)
        if moved is None:
            print(json.dumps({'source': stem, 'seed': seed, 'refused': shift}))
            continue
        target = out / f'{stem}-{tag}{seed}.stl'
        write_stl(target, header, moved)
        print(json.dumps({'source': stem, 'seed': seed, 'file': str(target), 'largest_shift_mm': shift,
                          'triangles': int(len(moved)), 'mode': args.mode}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
