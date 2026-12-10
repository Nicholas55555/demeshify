"""Where an STL's small triangles are: triangle centroids projected along each axis, coloured by count per cell.
usage: python -I density.py <stl> <out.png> [--cell 1.0]"""
import argparse

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import trimesh  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument('stl')
parser.add_argument('out')
parser.add_argument('--cell', type=float, default=1.0)
args = parser.parse_args()
mesh = trimesh.load(args.stl, process=False, force='mesh')
v, f = np.asarray(mesh.vertices, float), np.asarray(mesh.faces)
tri = v[f]
c = tri.mean(axis=1)
area = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
print('triangles', len(f), 'area quantiles', np.percentile(area, [5, 25, 50, 75, 95]).round(4).tolist())
fig, axes = plt.subplots(3, 1, figsize=(10, 12))
for ax, (k, name) in zip(axes, ((1, 'y'), (2, 'z'), (0, 'x'))):
    o = [i for i in range(3) if i != k]
    lo, hi = v[:, o].min(axis=0), v[:, o].max(axis=0)
    bins = [max(1, int((hi[i] - lo[i]) / args.cell) + 1) for i in range(2)]
    h, xe, ye = np.histogram2d(c[:, o[0]], c[:, o[1]], bins=bins, range=[[lo[0], hi[0]], [lo[1], hi[1]]])
    ax.imshow(np.log1p(h.T), origin='lower', extent=[xe[0], xe[-1], ye[0], ye[-1]], cmap='magma', aspect='equal')
    ax.set_title(f'triangles per {args.cell} mm cell, along {name} (horizontal {"xyz"[o[0]]}, vertical {"xyz"[o[1]]})',
                 fontsize=9)
    ax.tick_params(labelsize=7)
fig.tight_layout()
fig.savefig(args.out, dpi=110)
print('wrote', args.out)
