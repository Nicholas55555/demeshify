"""Shaded orthographic views of an STL (painter's order), for a first look.
usage: python -I look.py <stl> <out.png> [--views +x,-x,+y,-y,+z,-z] [--box x0,x1,y0,y1,z0,z1] [--size 9]"""
import argparse

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import trimesh  # noqa: E402
from matplotlib.collections import PolyCollection  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument('stl')
parser.add_argument('out')
parser.add_argument('--views', default='+x,-x,+y,-y,+z,-z')
parser.add_argument('--box')
parser.add_argument('--size', type=float, default=9.0)
parser.add_argument('--depth', action='store_true', help='colour by height along the view axis')
args = parser.parse_args()
mesh = trimesh.load(args.stl, process=False, force='mesh')
v, f = np.asarray(mesh.vertices, float), np.asarray(mesh.faces)
print('triangles', len(f), 'bounds', v.min(axis=0).round(3).tolist(), v.max(axis=0).round(3).tolist())
tri = v[f]
if args.box:
    b = [float(x) for x in args.box.split(',')]
    c = tri.mean(axis=1)
    keep = ((c[:, 0] >= b[0]) & (c[:, 0] <= b[1]) & (c[:, 1] >= b[2]) & (c[:, 1] <= b[3])
            & (c[:, 2] >= b[4]) & (c[:, 2] <= b[5]))
    tri = tri[keep]
n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-300)
views = args.views.split(',')
fig, axes = plt.subplots(len(views), 1, figsize=(args.size, args.size * 0.45 * len(views)))
axes = np.atleast_1d(axes)
for ax, view in zip(axes, views):
    k = 'xyz'.index(view[1])
    sign = 1.0 if view[0] == '+' else -1.0
    look = np.zeros(3)
    look[k] = sign                                   # looking from +k towards -k when sign is +
    others = [i for i in range(3) if i != k]
    facing = n @ look > 0
    t, nn = tri[facing], n[facing]
    order = np.argsort(t[:, :, k].mean(axis=1) * sign)   # far first
    light = look + 0.35 * np.eye(3)[others[0]] + 0.5 * np.eye(3)[others[1]]
    light /= np.linalg.norm(light)
    shade = 0.25 + 0.75 * np.clip(nn @ light, 0, 1)
    polys = t[order][:, :, others]
    if sign < 0:
        polys[:, :, 0] *= -1                         # seen from the other side: mirror the first axis
    if args.depth:
        h = t[order][:, :, k].mean(axis=1) * sign
        colours = plt.cm.viridis((h - h.min()) / max(h.max() - h.min(), 1e-12))
        print(view, 'height range', round(float(h.min()), 4), round(float(h.max()), 4))
    else:
        colours = plt.cm.gray(shade[order])
    pc = PolyCollection(polys, facecolors=colours, edgecolors='none', antialiased=False)
    ax.add_collection(pc)
    ax.autoscale_view()
    ax.set_aspect('equal')
    ax.set_title(f'seen from {view}: horizontal {"-" if sign < 0 else ""}{"xyz"[others[0]]}, vertical {"xyz"[others[1]]}',
                 fontsize=9)
    ax.tick_params(labelsize=7)
fig.tight_layout()
fig.savefig(args.out, dpi=110)
print('wrote', args.out)
