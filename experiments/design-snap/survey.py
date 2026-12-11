"""List the surfaces the engine's first tier works with on one STL: the flat groups' planes after _regularise and the
curved candidates (grouped by the surface object they share), each with how far its own vertices lie from it and how
that compares with the float32 rounding of those vertices.

usage: python -I survey.py <engine folder> <stl> [--min-area MM2] [--json OUT]
"""
import argparse
import json
import math
import sys
import time

import numpy as np

parser = argparse.ArgumentParser()
parser.add_argument('engine')
parser.add_argument('stl')
parser.add_argument('--min-area', type=float, default=1.0)
parser.add_argument('--json')
args = parser.parse_args()
sys.path.insert(0, args.engine)

from flatface import rebuild_patches as rp  # noqa: E402
from flatface.converter import Options, _face_normals_and_groups  # noqa: E402
from flatface.rebuild_blends import name_blends  # noqa: E402
from flatface.rebuild_pipes import find_pipes  # noqa: E402
from flatface.rebuild_recognise import load_mesh, recognise  # noqa: E402
from flatface.rebuild_threads import find_threads  # noqa: E402

AXES = np.eye(3)


def half_ulp(values):
    values = np.abs(np.asarray(values, dtype=np.float32))
    return np.spacing(values).astype(float) / 2


def off_axis(direction):
    direction = np.asarray(direction, dtype=float)
    direction = direction / np.linalg.norm(direction)
    best = int(np.argmax(np.abs(direction)))
    return best, math.degrees(math.acos(min(1.0, abs(direction[best])))) * 3600   # arc seconds off the nearest axis


def distance(kind, surface, points):
    if kind == 'cylinder':
        offset = points - surface.point
        return np.linalg.norm(offset - np.outer(offset @ surface.axis, surface.axis), axis=1) - surface.radius
    return surface.distance(points)


def gradient(kind, surface, points):
    step = 1e-6
    rows = [(distance(kind, surface, points + step * AXES[k]) - distance(kind, surface, points - step * AXES[k])) / (2 * step)
            for k in range(3)]
    grad = np.stack(rows, axis=1)
    return grad / np.maximum(np.linalg.norm(grad, axis=1), 1e-12)[:, None]


started = time.time()
mesh, _ = load_mesh(args.stl, 1.0)
if mesh.volume < 0:
    mesh.invert()
vertices = np.asarray(mesh.vertices, dtype=float)
print('float32 exact vertices:', bool(np.all(vertices == vertices.astype(np.float32).astype(float))),
      ' bounds', np.round(mesh.bounds, 3).tolist())
found = recognise(mesh, 0.1, find_threads(mesh) if len(mesh.faces) >= 500 else [])
table = rp._directed(mesh.faces)
across = rp._across(mesh.faces, table)
groups = _face_normals_and_groups(mesh, Options(max_triangles=10**9, max_faces=10**9))[0]
groups = groups + rp._more_flat_groups(mesh, groups, table)
normals, origins = rp._regularise(mesh, groups)
named = name_blends(mesh, found, across, groups, 0.1)
strays = []
candidates = rp._candidates(found, across, named, mesh, True, groups, 0.1, strays)
candidates, pipes = find_pipes(candidates, mesh, across, {id(s) for s in list(found['cylinders']) + list(found['revolved'])})
print(f'{len(groups)} flat groups, {len(candidates)} curved patches ({pipes} pipes), {time.time() - started:.1f} s')

records = {'planes': [], 'surfaces': []}
areas = mesh.area_faces
print('\nPLANES (area >= %g mm2): index area n_off_axis(arcsec) normal d  max|dist|um  bound-ratio' % args.min_area)
for index, group in enumerate(groups):
    area = float(areas[np.asarray(group.face_ids, dtype=int)].sum())
    normal, origin = normals[index], origins[index]
    level = float(normal @ origin)
    ids = np.asarray(group.vertex_ids, dtype=int)
    dist = vertices[ids] @ normal - level
    bound = half_ulp(vertices[ids]) @ np.abs(normal)
    axis_index, arcsec = off_axis(normal)
    rec = {'index': index, 'area': area, 'normal': normal.tolist(), 'level': level, 'vertices': len(ids),
           'max_um': float(np.abs(dist).max() * 1000), 'ratio': float((np.abs(dist) / np.maximum(bound, 1e-9)).max()),
           'arcsec': arcsec, 'axis': axis_index, 'faces': len(group.face_ids)}
    records['planes'].append(rec)
    if area >= args.min_area:
        print(f'  P{index:<4d} {area:9.2f} {"xyz"[axis_index]}{arcsec:9.3f}" n={np.round(normal, 7).tolist()} d={level:.7f}'
              f'  {rec["max_um"]:.3f}um  x{rec["ratio"]:.2f}')

by_surface = {}
for number, (kind, surface, faces) in enumerate(candidates):
    by_surface.setdefault(id(surface), (kind, surface, []))[2].append(number)
print('\nCURVED SURFACES: kind  patches  triangles  axis-off(arcsec)  params  max|dist|um  bound-ratio')
for key, (kind, surface, numbers) in sorted(by_surface.items(), key=lambda item: -sum(len(candidates[n][2]) for n in item[1][2])):
    if kind == 'pipe':
        tri = np.concatenate([candidates[n][2] for n in numbers])
        print(f'  pipe     patches {numbers} triangles {len(tri)} radius {getattr(surface, "radius", None)}')
        records['surfaces'].append({'kind': kind, 'patches': numbers, 'triangles': int(len(tri))})
        continue
    tri = np.concatenate([candidates[n][2] for n in numbers])
    ids = np.unique(mesh.faces[tri])
    points = vertices[ids]
    dist = distance(kind, surface, points)
    bound = np.einsum('ij,ij->i', half_ulp(points), np.abs(gradient(kind, surface, points)))
    axis_index, arcsec = off_axis(surface.axis)
    if kind == 'cylinder':
        params = f'r={surface.radius:.7f}'
        numbers_ = [surface.radius]
    else:
        params = ' '.join(f'{value:.7f}' for value in surface.numbers)
        numbers_ = list(surface.numbers)
        if kind == 'cone':
            params = f'half_angle={math.degrees(surface.numbers[0]):.6f}deg'
    point = np.asarray(surface.point, dtype=float)
    rec = {'kind': kind, 'patches': numbers, 'triangles': int(len(tri)), 'vertices': int(len(ids)),
           'axis': np.asarray(surface.axis, dtype=float).tolist(), 'point': point.tolist(), 'numbers': numbers_,
           'max_um': float(np.abs(dist).max() * 1000), 'rms_um': float(np.sqrt(np.mean(dist ** 2)) * 1000),
           'ratio': float((np.abs(dist) / np.maximum(bound, 1e-9)).max()), 'arcsec': arcsec, 'axis_index': axis_index,
           'centroid': points.mean(axis=0).tolist()}
    records['surfaces'].append(rec)
    print(f'  {kind:8s} {str(numbers):14s} tri {len(tri):5d} {"xyz"[axis_index]}{arcsec:10.3f}" {params:28s} '
          f'pt={np.round(point, 5).tolist()} near={np.round(points.mean(axis=0), 2).tolist()}  {rec["max_um"]:.3f}um '
          f'rms {rec["rms_um"]:.3f}  x{rec["ratio"]:.2f}')
if args.json:
    with open(args.json, 'w', encoding='utf-8') as handle:
        json.dump(records, handle, indent=1)
print(f'{time.time() - started:.1f} s')
