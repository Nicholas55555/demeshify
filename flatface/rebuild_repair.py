"""Displacement with simple tools, the STL's volume as referee (prototype rebuild engine).

A Boolean cut can only hand the stock the faces its tool already has, so cutting with the STL
itself returns the STL's triangles. Here the stock is instead cut by the *simple* surfaces
recognised on the STL (whole planes, cylinders, cones, spheres, tori), which splits it into
cells. The original volume then decides, cell by cell, what is material. Kept cells are fused.

Two uses:

  repair       where the section-built body and the STL disagree, box the difference and carve
               just that box (few surfaces, few cells)
  carve_whole  carve the whole padded bounding box at once, for small parts with few surfaces

Nothing here knows whether a cylinder is a hole or a boss: occupancy decides. A box or part
whose cells cannot be sorted cleanly is left alone and reported.
"""
from __future__ import annotations

import copy
import math
import time
from collections import Counter

import numpy as np

from .rebuild_kernel import (cut_into_cells, fuse_and_unify, interior_points, plane_face, shape_list, solids_of,
                             tool_faces, winding_number)
from .rebuild_recognise import frame, on_cylinder

MAX_RAW_TOOLS = 10      # unrecognised flats a box may contribute as plane tools before it is left alone
MAX_BOX_TOOLS = 28
MAX_BOXES = 60
MAX_WHOLE_TOOLS = 60    # surfaces the whole-stock carve will cut with at once
SNAP_ANGLE_DEG = 0.05
SNAP_DISTANCE_MM = 1e-3


class LeftAlone(RuntimeError):
    """A route declined to build: the reason is for the report, not a fault."""


# ----------------------------------------------------------------- where they differ

def boxes_around(points, cell, pad):
    """Group stray points that are near each other and return a padded box around each group."""
    if not len(points):
        return []
    keys = np.unique(np.floor(points / cell).astype(np.int64), axis=0)
    occupied = {tuple(key) for key in keys}
    seen, groups = set(), []
    for start in occupied:
        if start in seen:
            continue
        stack, group = [start], []
        seen.add(start)
        while stack:
            current = stack.pop()
            group.append(current)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        neighbour = (current[0] + dx, current[1] + dy, current[2] + dz)
                        if neighbour in occupied and neighbour not in seen:
                            seen.add(neighbour)
                            stack.append(neighbour)
        cells = np.asarray(group)
        groups.append((cells.min(axis=0) * cell - pad, (cells.max(axis=0) + 1) * cell + pad))
    merged = True
    while merged:                                     # boxes that overlap are one repair
        merged = False
        for a in range(len(groups)):
            for b in range(a + 1, len(groups)):
                if np.all(groups[a][0] <= groups[b][1]) and np.all(groups[b][0] <= groups[a][1]):
                    groups[a] = (np.minimum(groups[a][0], groups[b][0]), np.maximum(groups[a][1], groups[b][1]))
                    del groups[b]
                    merged = True
                    break
            if merged:
                break
    return groups


def touching_box(triangles, low, high):
    """Which triangles overlap an axis-aligned box (separating-axis test, exact for long thin facets)."""
    centre, half = (low + high) / 2, (high - low) / 2
    v = triangles - centre
    hit = np.all((v.min(axis=1) <= half) & (v.max(axis=1) >= -half), axis=1)
    normal = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])
    hit &= np.abs(np.einsum('ij,ij->i', normal, v[:, 0])) <= np.abs(normal) @ half
    edges = np.roll(v, -1, axis=1) - v
    for box_axis in np.eye(3):
        for edge in range(3):
            direction = np.cross(box_axis, edges[:, edge])
            shadow = np.einsum('fj,fcj->fc', direction, v)
            reach = np.abs(direction) @ half
            hit &= (shadow.min(axis=1) <= reach) & (shadow.max(axis=1) >= -reach)
    return hit


# ---------------------------------------------------------------------- local carving

def _tools_in_box(mesh, found, low, high, reach, centre):
    """Kernel faces for every recognised surface with triangles in the box, or None if too much is unknown."""
    inside = np.flatnonzero(touching_box(mesh.vertices[mesh.faces], low, high))
    # in a fixed order: a set of ('plane', 3) and the like follows the string hashing of the process, which Python
    # seeds afresh in each one, and the order in which the stock is cut shows in the last digits of the cells
    names = sorted({found['label'][face] for face in inside})
    if any(kind == 'cylinder' and found['cylinders'][number].thread is not None for kind, number in names):
        return None, {'reason': 'a thread runs through this box'}
    planes = [found['planes'][number] for kind, number in names if kind == 'plane']
    cylinders = [found['cylinders'][number] for kind, number in names if kind == 'cylinder']
    faces = tool_faces(planes, cylinders, centre, reach)
    faces += [found['revolved'][number].tool_face(reach) for kind, number in names if kind in ('cone', 'sphere', 'torus')]
    from .noise import NO_DIRECTION_TAN, shapes_of

    # A sliver's own plane is float32 noise turned by up to degrees (noise.Shapes): it would cut the stock at random.
    # Its sliver of area lies on whatever the surfaces beside it are, which cut there anyway.
    turn = shapes_of(mesh).turn
    raw = [face for face in inside if found['label'][face][0] == 'raw' and mesh.area_faces[face] > 0
           and turn[face] <= NO_DIRECTION_TAN]
    stray = []
    for face in raw:                                   # unrecognised flats: use their own planes if there are few
        normal, offset = mesh.face_normals[face], float(mesh.face_normals[face] @ mesh.triangles_center[face])
        if not any(abs(abs(normal @ other) - 1) < 1e-6 and abs(abs(offset) - abs(level)) < 1e-4 for other, level in stray):
            stray.append((normal, offset))
            if len(stray) > MAX_RAW_TOOLS:
                break
    kinds = Counter(kind for kind, _ in names if kind != 'raw')
    if len(stray) > MAX_RAW_TOOLS:
        return None, {'reason': 'too many unrecognised facets', **kinds}
    if len(faces) + len(stray) > MAX_BOX_TOOLS:
        return None, {'reason': f'{len(faces) + len(stray)} surfaces meet in one box', **kinds}
    faces += [plane_face(normal, offset, centre, reach) for normal, offset in stray]
    return faces, {'unknown_flats': len(stray), 'tools': len(faces), **kinds}


def carve_box(mesh, found, low, high):
    """Cut a block of stock with the surfaces found in a box; keep the cells the STL's volume occupies."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    centre, reach = (low + high) / 2, 2.5 * float(np.linalg.norm(high - low))
    faces, note = _tools_in_box(mesh, found, low, high, reach, centre)
    if faces is None:
        return None, None, {**note, 'outcome': f"left alone: {note.pop('reason')}"}
    block = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, low)), gp_Pnt(*map(float, high))).Solid()
    cells = cut_into_cells(block, faces) if faces else [block]
    triangles = mesh.vertices[mesh.faces]
    kept = []
    for cell in cells:
        points, _, _ = interior_points(cell, wanted=8)
        if not points:
            continue
        votes = winding_number(triangles, np.asarray(points)) > 0.5
        if votes.all():
            kept.append(cell)
        elif votes.any():
            return None, None, {**note, 'outcome': 'left alone: a cell held both material and empty space'}
    return block, kept, {**note, 'cells': len(cells), 'kept': len(kept), 'outcome': 'carved'}


def repair(mesh, found, body, picture, max_deviation, deadline=None):
    """Swap the contents of every box where body and STL disagree for locally carved cells.

    Returns (solid, notes). The solid is `body` itself when nothing could be carved.
    """
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut

    size = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
    stray = np.vstack([picture['stl_points'][picture['stl_distance'] > max_deviation],
                       picture['rebuilt_points'][picture['rebuilt_distance'] > max_deviation]])
    cell = max(0.6, 0.012 * size)
    boxes = boxes_around(stray, cell, pad=0.37 * cell + 0.113)
    if len(boxes) > MAX_BOXES:
        return body, [{'outcome': f'left alone: {len(boxes)} separate differences is more than this prototype repairs'}]
    notes, blocks, cells = [], [], []
    for low, high in boxes:
        low, high = np.maximum(low, mesh.bounds[0] - 0.731), np.minimum(high, mesh.bounds[1] + 0.731)
        if deadline is not None and time.monotonic() > deadline:
            block, kept, note = None, None, {'outcome': 'left alone: out of time'}
        else:
            try:
                block, kept, note = carve_box(mesh, found, low, high)
            except Exception as exc:
                block, kept, note = None, None, {'outcome': f'left alone: {str(exc) or type(exc).__name__}'}
        note['box_mm'] = [round(float(x), 3) for x in (*low, *high)]
        notes.append(note)
        if block is not None:
            blocks.append(block)
            cells += kept
    if not blocks:
        return body, notes
    cut = BRepAlgoAPI_Cut()
    cut.SetArguments(shape_list([body]))
    cut.SetTools(shape_list(blocks))
    # Without this the cut may loosen tolerances inside `body` itself, and a body that was a valid
    # solid before a repair attempt is then refused when the attempt is undone (seen on real parts).
    cut.SetNonDestructive(True)
    cut.SetRunParallel(True)
    cut.Build()
    if not cut.IsDone() or cut.Shape().IsNull():
        raise RuntimeError('The kernel could not remove the repair boxes from the body.')
    remaining = solids_of(cut.Shape())
    if not remaining and not cells:
        raise RuntimeError('Repairing would leave no solid.')
    return fuse_and_unify(remaining + cells, fuzzy=1e-4), notes


def splice(mesh, body, on_mesh, picture, max_deviation):
    """Keep a constructed body where it matches the STL and take the STL's own surface where it does not.

    `on_mesh` is the solid built on the STL surface (flats merged, the rest facets). Every place
    where `body` and the STL disagree is boxed, the box's contents are removed from the body, and
    the same box cut out of `on_mesh` is put in their place. True faces survive everywhere the
    constructed body was right; only the boxed places are faceted.

    Returns (solid, facts).
    """
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    size = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
    stray = np.vstack([picture['stl_points'][picture['stl_distance'] > max_deviation],
                       picture['rebuilt_points'][picture['rebuilt_distance'] > max_deviation]])
    if not len(stray):
        raise LeftAlone('the constructed body already matches')
    cell = max(0.6, 0.012 * size)
    boxes = boxes_around(stray, cell, pad=0.37 * cell + 0.113)
    blocks, volume = [], 0.0
    for low, high in boxes:
        low, high = np.maximum(low, mesh.bounds[0] - 0.731), np.minimum(high, mesh.bounds[1] + 0.731)
        blocks.append(BRepPrimAPI_MakeBox(gp_Pnt(*map(float, low)), gp_Pnt(*map(float, high))).Solid())
        volume += float(np.prod(high - low))
    cut = BRepAlgoAPI_Cut()
    cut.SetArguments(shape_list([body]))
    cut.SetTools(shape_list(blocks))
    cut.SetNonDestructive(True)
    cut.SetRunParallel(True)
    cut.Build()
    if not cut.IsDone() or cut.Shape().IsNull():
        raise RuntimeError('The kernel could not remove the mismatching places from the constructed body.')
    common = BRepAlgoAPI_Common()
    common.SetArguments(shape_list([on_mesh]))
    common.SetTools(shape_list(blocks))
    common.SetNonDestructive(True)
    common.SetRunParallel(True)
    common.Build()
    if not common.IsDone() or common.Shape().IsNull():
        raise RuntimeError('The kernel could not cut the mismatching places out of the STL surface solid.')
    pieces = solids_of(cut.Shape()) + solids_of(common.Shape())
    if not pieces:
        raise RuntimeError('Splicing would leave no solid.')
    box_volume = float(np.prod(mesh.bounds[1] - mesh.bounds[0]))
    return fuse_and_unify(pieces, fuzzy=1e-4), {
        'places': len(boxes), 'share_of_bounding_box_percent': round(100 * min(volume / box_volume, 1.0), 2)}


# --------------------------------------------------------------- whole-stock carving

def snap(cylinders, planes, mesh, regions, vertex_tol, max_deviation):
    """Make nearly-perpendicular and nearly-tangent relations exact, so cuts meet cleanly."""
    notes = Counter()
    for cylinder in cylinders:
        original = (cylinder.axis.copy(), cylinder.point.copy(), cylinder.radius)
        perpendicular = [plane for plane in planes
                         if abs(plane['normal'] @ cylinder.axis) > math.cos(math.radians(SNAP_ANGLE_DEG))]
        if perpendicular:
            best = max(perpendicular, key=lambda plane: plane['area'])
            cylinder.axis = best['normal'] * (1.0 if best['normal'] @ cylinder.axis > 0 else -1.0)
            notes['axis made perpendicular to a plane'] += 1
        tangent = []
        for plane in planes:
            if abs(plane['normal'] @ cylinder.axis) > math.sin(math.radians(SNAP_ANGLE_DEG)):
                continue
            distance = plane['offset'] - plane['normal'] @ cylinder.point  # signed, along the plane normal
            if abs(abs(distance) - cylinder.radius) >= SNAP_DISTANCE_MM:
                continue
            # A leftover facet strip of this same cylinder is a chord, not a tangent neighbour.
            on_plane = np.unique(np.concatenate([regions[r]['vertices'] for r in plane['regions']]))
            if np.abs(cylinder.radial(mesh.vertices[on_plane])).max() > 10 * SNAP_DISTANCE_MM:
                tangent.append((plane, math.copysign(1.0, distance)))
        tangent = tangent[:2]
        if (len(tangent) == 2 and abs(tangent[0][0]['normal'] @ tangent[1][0]['normal'])
                > math.cos(math.radians(SNAP_ANGLE_DEG))):
            first, second = tangent[0][0], tangent[1][0]
            facing = 1.0 if first['normal'] @ second['normal'] > 0 else -1.0
            cylinder.radius = abs(first['offset'] - facing * second['offset']) / 2
            tangent = tangent[:1]
            notes['radius set by two parallel tangent planes'] += 1
        if len(tangent) == 2 and not perpendicular:
            direction = np.cross(tangent[0][0]['normal'], tangent[1][0]['normal'])
            if np.linalg.norm(direction) > 0.1:
                direction /= np.linalg.norm(direction)
                cylinder.axis = direction * (1.0 if direction @ cylinder.axis > 0 else -1.0)
        if tangent:
            u, v = frame(cylinder.axis)
            rows = np.asarray([[plane['normal'] @ u, plane['normal'] @ v] for plane, _ in tangent])
            along = cylinder.point @ cylinder.axis
            base = cylinder.point - along * cylinder.axis
            target = np.asarray([plane['offset'] - sign * cylinder.radius - plane['normal'] @ (along * cylinder.axis)
                                 for plane, sign in tangent])
            current = np.asarray([base @ u, base @ v])
            if len(tangent) == 2 and abs(np.linalg.det(rows)) > 0.1:
                solved = np.linalg.solve(rows, target)
            else:
                row = rows[0]
                solved = current + row * (target[0] - row @ current) / (row @ row)
            cylinder.point = solved[0] * u + solved[1] * v
            notes[f'made tangent to {len(tangent)} plane(s)'] += 1
        cylinder.point = cylinder.point - (cylinder.point @ cylinder.axis) * cylinder.axis
        if not all(on_cylinder(mesh, regions[m], cylinder, max(vertex_tol, SNAP_DISTANCE_MM), max_deviation)
                   for m in cylinder.regions):
            cylinder.axis, cylinder.point, cylinder.radius = original
            notes['snap reverted, would leave the STL'] += 1
    return dict(notes)


def carve_whole(mesh, found, max_deviation, progress=lambda update: None):
    """Cut the padded bounding box with every recognised surface at once and keep the STL's cells.

    Only for parts with few surfaces: the number of cells grows quickly with the number of tools.
    Returns (solid, facts). Raises LeftAlone when the part is not a candidate or the cells cannot
    be sorted cleanly into material and empty space.
    """
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    if found['threads']:
        raise LeftAlone('the part has threads, which this route does not handle')
    planes, revolved = found['planes'], found['revolved']
    tools = len(planes) + len(found['cylinders']) + len(revolved)
    if tools > MAX_WHOLE_TOOLS:
        raise LeftAlone(f'{tools} surfaces is more than the {MAX_WHOLE_TOOLS} this route cuts with at once')
    cylinders = [copy.copy(cylinder) for cylinder in found['cylinders']]   # snapping must not disturb the originals
    snaps = snap(cylinders, planes, mesh, found['regions'], found['vertex_tol'], max_deviation)

    diagonal = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
    margin = max(1.0, 0.1 * diagonal)
    centre = mesh.bounds.mean(axis=0)
    reach = 4 * (diagonal + margin)
    stock = BRepPrimAPI_MakeBox(gp_Pnt(*map(float, mesh.bounds[0] - margin)),
                                gp_Pnt(*map(float, mesh.bounds[1] + margin))).Solid()
    faces = tool_faces(planes, cylinders, centre, reach) + [surface.tool_face(reach) for surface in revolved]
    cells = cut_into_cells(stock, faces)
    progress({'cells': len(cells)})

    triangles = mesh.vertices[mesh.faces]
    kept, mixed, unsampled = [], 0, 0
    for cell in cells:
        points, _, _ = interior_points(cell)
        if not points:
            unsampled += 1
            continue
        votes = winding_number(triangles, np.asarray(points)) > 0.5
        if votes.all():
            kept.append(cell)
        elif votes.any():
            mixed += 1
    facts = {'tools': tools, 'cells': len(cells), 'cells_kept': len(kept), 'cells_mixed': mixed,
             'cells_unsampled': unsampled, 'snaps': snaps}
    if mixed:
        raise LeftAlone(f'{mixed} of {len(cells)} cells held both material and empty space, so the surfaces '
                        'found do not separate the volume')
    if not kept:
        raise LeftAlone('no cell of the cut stock lies inside the STL volume')
    return fuse_and_unify(kept), facts
