"""How many triangles of each STL have a normal that float32 noise can turn across the 0.06 degree flatness line.

    python -I census.py OUT.json FILE.stl [FILE.stl ...]

Noise model: every coordinate is good to half a float32 step (the STL's own rounding), and a copy jittered by one
step, or a 3MF printed from the float32 values, adds about one step more. NOISE_STEPS steps of the spacing at the
largest coordinate bound how far a vertex can move off its design surface. A triangle's normal can then turn by up
to noise / h about its longest edge, h being its height over that edge (a sliver's is tiny), and by noise / L the
other way. Counts triangles whose turn can reach a tenth of, or all of, the 0.06 degree line.
"""
import json
import math
import pathlib
import struct
import sys

import numpy as np

NOISE_STEPS = 4
LIMIT = math.tan(math.radians(0.06))
RECORD = np.dtype([('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')])


def spacing_at(value):
    return 2.0 ** (math.floor(math.log2(value)) - 23) if value > 0 else 2.0 ** -149


def main():
    rows = []
    for path in sys.argv[2:]:
        data = pathlib.Path(path).read_bytes()
        count = struct.unpack_from('<I', data, 80)[0]
        corners = np.frombuffer(data, dtype=RECORD, offset=84, count=count)['v'].astype(np.float64)
        largest = float(np.abs(corners).max())
        noise = NOISE_STEPS * spacing_at(largest)
        edges = np.linalg.norm(corners - np.roll(corners, 1, axis=1), axis=2)
        longest = edges.max(axis=1)
        area = 0.5 * np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1)
        height = np.divide(2 * area, longest, out=np.zeros_like(area), where=longest > 0)
        turn = np.divide(noise, height, out=np.full_like(height, np.inf), where=height > 0)
        row = {'file': pathlib.Path(path).name, 'triangles': int(count), 'largest_coordinate_mm': round(largest, 3),
               'noise_mm': noise, 'turn_over_tenth_of_limit': int((turn > 0.1 * LIMIT).sum()),
               'turn_over_limit': int((turn > LIMIT).sum()), 'turn_over_10x_limit': int((turn > 10 * LIMIT).sum()),
               'smallest_height_mm': float(height.min()), 'zero_area': int((area <= 0).sum())}
        rows.append(row)
        print(json.dumps(row), flush=True)
    pathlib.Path(sys.argv[1]).write_text(json.dumps(rows, indent=1), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
