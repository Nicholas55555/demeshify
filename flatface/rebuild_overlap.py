"""Overlay the STL and the rebuilt solid in place and measure where their volumes disagree.

Both closed surfaces are rasterised onto one grid of sample points. A point inside one and
outside the other is a discrepancy: "missing" where the STL has material and the rebuilt solid
has none, "extra" the other way round. Neighbouring discrepancies are grouped, so the report
can say how much material is involved and where.

This complements the other judges. The net volume change lets a missing boss cancel an extra
pocket; here they are counted separately. The distance check says how far apart the surfaces
are; this says which way each difference goes and how large it is.

Volumes are estimates: every sample stands for one grid cell, so a difference much smaller
than a cell can be missed. Thread zones are left out, because threads are replaced on purpose.
"""
from __future__ import annotations

import math

import numpy as np

MAX_GRID_POINTS = 6_000_000
MIN_PITCH_MM = 0.05
OFFSET = 0.381966011                # an irrational share of a cell, so sample planes miss faces at round numbers


def volume_overlap(mesh, rebuilt, found, max_points=MAX_GRID_POINTS):
    """Volumes present in only one of the two bodies, and the largest places where they differ.

    `mesh` is the STL and `rebuilt` a closed triangle mesh of the rebuilt solid, both in place.
    """
    from scipy import ndimage

    from .volume_sampled import _occupancy, _vtk_mesh

    if rebuilt.metadata.get('unmeshed_faces') or not rebuilt.is_watertight:
        return {'skipped': 'the rebuilt solid could not be triangulated into a closed surface'}
    low = np.minimum(mesh.bounds[0], rebuilt.bounds[0])
    high = np.maximum(mesh.bounds[1], rebuilt.bounds[1])
    size = np.maximum(high - low, 1e-6)
    pitch = max(MIN_PITCH_MM, 1.03 * float(np.cbrt(np.prod(size + 3 * MIN_PITCH_MM) / max_points)))
    dimensions = tuple(int(math.ceil(extent / pitch)) + 3 for extent in size)
    while math.prod(dimensions) > max_points:                       # thin parts: the padding can tip it over
        pitch *= 1.05
        dimensions = tuple(int(math.ceil(extent / pitch)) + 3 for extent in size)
    origin = low - (1 + OFFSET) * pitch
    in_stl = _occupancy(_vtk_mesh(mesh), origin, pitch, dimensions)
    in_rebuilt = _occupancy(_vtk_mesh(rebuilt), origin, pitch, dimensions)
    missing, extra = in_stl & ~in_rebuilt, in_rebuilt & ~in_stl

    for cylinder in found['cylinders']:                             # a thread is replaced on purpose
        thread = cylinder.thread
        if thread is None:
            continue
        for mask in (missing, extra):
            cells = np.argwhere(mask)
            if not len(cells):
                continue
            offset = origin + cells * pitch - cylinder.point
            along = offset @ cylinder.axis
            away = np.linalg.norm(offset - np.outer(along, cylinder.axis), axis=1)
            inside = ((away <= thread['outer_radius'] + pitch) & (along >= thread['along'][0] - pitch)
                      & (along <= thread['along'][1] + pitch))
            mask[tuple(cells[inside].T)] = False

    cell = pitch ** 3
    both = float((in_stl & in_rebuilt).sum())
    either = float((in_stl | in_rebuilt).sum())
    labels, count = ndimage.label(missing | extra, structure=np.ones((3, 3, 3), dtype=bool))
    largest = []
    if count:
        sizes = ndimage.sum(np.ones_like(labels, dtype=np.int64), labels, index=np.arange(1, count + 1))
        boxes = ndimage.find_objects(labels)
        for number in np.argsort(-sizes)[:6]:
            box = boxes[number]
            here = labels[box] == number + 1
            lost = int((missing[box] & here).sum())
            start = np.array([axis.start for axis in box])
            stop = np.array([axis.stop for axis in box])
            largest.append({
                'kind': 'missing material' if lost * 2 >= int(here.sum()) else 'extra material',
                'volume_mm3': round(float(sizes[number]) * cell, 3),
                'centre_mm': [round(float(x), 2) for x in origin + (start + stop - 1) / 2 * pitch],
                'size_mm': [round(float(x), 2) for x in (stop - start) * pitch],
            })
    stl_volume = float(in_stl.sum()) * cell
    return {
        'grid_pitch_mm': round(pitch, 4),
        'samples': int(math.prod(dimensions)),
        'coinciding_percent': round(100 * both / either, 4) if either else None,
        'missing_material_mm3': round(float(missing.sum()) * cell, 3),
        'extra_material_mm3': round(float(extra.sum()) * cell, 3),
        'difference_percent_of_volume': round(100 * float(missing.sum() + extra.sum()) * cell / stl_volume, 4)
        if stl_volume else None,
        'separate_differences': int(count),
        'largest_differences': largest,
    }
