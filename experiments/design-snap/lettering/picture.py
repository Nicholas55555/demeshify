"""Pictures of a mask's lettering regions: each seen from outside its host, along the text, the caps coloured by
level, the host around them light, the footprint outlined in red.

usage: python -I picture.py <mask.json> <stl> <out.png> [--flip L1,L2] [--turn L1]
--flip mirrors a region left-right, --turn rotates it by half a turn (only how the picture is drawn)
"""
import argparse
import json
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.collections import PolyCollection  # noqa: E402

sys.path.insert(0, __file__.replace('\\', '/').rsplit('/', 1)[0])
from detect import read_stl  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument('mask')
parser.add_argument('stl')
parser.add_argument('out')
parser.add_argument('--flip', default='')
parser.add_argument('--turn', default='')
args = parser.parse_args()
mask = json.load(open(args.mask, encoding='utf-8'))
vertices, faces, _ = read_stl(args.stl)
regions = mask['regions']
fig, axes = plt.subplots(len(regions), 1, figsize=(11, 3.6 * len(regions)), squeeze=False)
for ax, r in zip(axes[:, 0], regions):
    normal = np.array(r['frame']['normal'])
    loops = [np.array(loop) for loop in r['footprint_loops']]
    pts = np.vstack(loops)
    centre = pts.mean(axis=0)
    flat = pts - centre
    flat -= np.outer(flat @ normal, normal)
    u = np.linalg.svd(flat, full_matrices=False)[2][0]          # along the text
    u -= (u @ normal) * normal
    u /= np.linalg.norm(u)
    v = np.cross(normal, u)                                        # (u, v, normal) right-handed: seen from outside
    sign_u = -1.0 if r['name'] in args.flip.split(',') else 1.0
    turn = -1.0 if r['name'] in args.turn.split(',') else 1.0
    project = lambda p: np.c_[turn * sign_u * ((p - centre) @ u), turn * ((p - centre) @ v)]  # noqa: E731
    tri = vertices[faces]
    h = tri.mean(axis=1) @ normal - r['host']['offset']
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-300)
    facing = n @ normal > 0.999
    lo, hi = np.array(r['box'][0]) - 3, np.array(r['box'][1]) + 3
    c = tri.mean(axis=1)
    near = np.all((c >= lo) & (c <= hi), axis=1) & facing & (np.abs(h) < 0.02)
    ax.add_collection(PolyCollection([project(t) for t in tri[near]], facecolors='0.9', edgecolors='0.8',
                                     linewidths=0.1))
    mine = np.array(r['triangles'])
    caps = mine[facing[mine]]
    levels = sorted(r['levels_mm'])
    colours = plt.cm.viridis(np.linspace(0.15, 0.85, max(len(levels), 2)))
    for lev, col in zip(levels, colours):
        sel = caps[np.abs(h[caps] - lev) < 0.01]
        ax.add_collection(PolyCollection([project(t) for t in tri[sel]], facecolors=col, edgecolors='none',
                                         label=f'level {lev:+.2f} mm'))
    for loop in loops:
        p = project(np.vstack([loop, loop[:1]]))
        ax.plot(p[:, 0], p[:, 1], color='red', linewidth=0.6)
    every = project(pts)
    ax.set_xlim(every[:, 0].min() - 2, every[:, 0].max() + 2)
    ax.set_ylim(every[:, 1].min() - 2, every[:, 1].max() + 2)
    ax.set_aspect('equal')
    ax.legend(loc='upper right', fontsize=7)
    ax.set_title(f"{mask['part']} {r['name']}: {r['relief']} {r['depth_mm']} mm into the host n={r['host']['normal']}, "
                 f"{r['components']} components, footprint {r['footprint_area_mm2']} mm2, {r['triangle_count']} triangles",
                 fontsize=8)
    ax.tick_params(labelsize=7)
fig.tight_layout()
fig.savefig(args.out, dpi=120)
print('wrote', args.out)
