"""Surface area as a second judge of a rebuilt solid (prototype rebuild engine).

Volume says little about thin features: a missing rib or an engraved letter barely changes it.
Area does change. Two figures are reported:

  total     the rebuilt solid's whole area beside the STL's, after allowing for what smoothing
            facets into a true cylinder adds and for threads being replaced by plain cylinders
  ledger    for every recognised plane, cylinder, cone, sphere and torus, the STL area lying on
            it beside the area of the rebuilt faces lying on that same surface

A face whose outline moves by the allowed deviation changes area by about its perimeter times
that deviation, so that product is the allowance for each surface. Rebuilt faces that lie on no
recognised surface (seams, facets extruded the wrong way) are counted separately.

Unlike the distance check this is not sampled, so a small hole on a large face cannot slip
between sample points. Unlike a total, errors on different surfaces cannot cancel.
"""
from __future__ import annotations

import math

import numpy as np

MAX_LEDGER_SURFACES = 6000      # beyond this the pairing of planes is skipped as too slow
ANGLE_DEG = 0.3                 # how nearly parallel two surfaces must be to be the same one


def _chord_gain(mesh, faces, axis, point):
    """How much more area the true round surface has than each flat triangle lying on it."""
    helper = np.eye(3)[int(np.argmin(np.abs(axis)))]
    u = np.cross(axis, helper)
    u /= np.linalg.norm(u)
    v = np.cross(axis, u)
    offset = mesh.vertices[mesh.faces[faces]] - point
    turn = (offset @ u) + 1j * (offset @ v)                                # one complex number per corner
    spread = np.zeros(len(faces))
    for a, b in ((0, 1), (1, 2), (2, 0)):
        spread = np.maximum(spread, np.abs(np.angle(turn[:, a] * np.conj(turn[:, b]))))
    half = np.maximum(spread / 2, 1e-9)
    return half / np.sin(half)


def _stl_side(mesh, found, max_deviation):
    """Expected area and perimeter of every recognised surface, with coplanar planes grouped."""
    labels = found['label']
    areas = mesh.area_faces
    planes, cylinders, revolved = found['planes'], found['cylinders'], found['revolved']
    # planes within the deviation of one another are one entry: the rebuilt face may sit on either
    group = np.arange(len(planes))
    if planes:
        normals = np.asarray([plane['normal'] for plane in planes])
        offsets = np.asarray([plane['offset'] for plane in planes])
        cosine = math.cos(math.radians(ANGLE_DEG))
        for index in range(len(planes)):
            along = normals[index + 1:] @ normals[index]
            same = (np.abs(along) > cosine) & (np.abs(offsets[index + 1:] - np.sign(along) * offsets[index]) <= max_deviation)
            for other in np.flatnonzero(same) + index + 1:
                group[group == group[other]] = group[index]
    keys, entry_of = [], {}

    def entry(kind, number):
        key = (kind, int(group[number]) if kind == 'plane' else number)
        if key not in entry_of:
            entry_of[key] = len(keys)
            keys.append(key)
        return entry_of[key]

    face_entry = np.full(len(labels), -1)
    for face, (kind, number) in enumerate(labels):
        if kind != 'raw':
            face_entry[face] = entry(kind, number)
    expected = np.zeros(len(keys))
    stl_area = np.zeros(len(keys))
    np.add.at(stl_area, face_entry[face_entry >= 0], areas[face_entry >= 0])
    gain = np.ones(len(labels))
    for number, cylinder in enumerate(cylinders):
        if cylinder.thread is None and len(cylinder.faces):
            gain[cylinder.faces] = _chord_gain(mesh, cylinder.faces, cylinder.axis, cylinder.point)
    for surface in revolved:
        if surface.kind == 'cone' and len(surface.faces):
            gain[surface.faces] = _chord_gain(mesh, surface.faces, surface.axis, surface.point)
    np.add.at(expected, face_entry[face_entry >= 0], (areas * gain)[face_entry >= 0])
    perimeter = np.zeros(len(keys))
    pairs = mesh.face_adjacency
    first, second = face_entry[pairs[:, 0]], face_entry[pairs[:, 1]]
    border = first != second
    lengths = np.linalg.norm(mesh.vertices[mesh.face_adjacency_edges[:, 0]] - mesh.vertices[mesh.face_adjacency_edges[:, 1]], axis=1)
    for side in (first, second):
        chosen = border & (side >= 0)
        np.add.at(perimeter, side[chosen], lengths[chosen])
    # a face beside a thread has its outline moved by up to the thread's depth when the thread is replaced
    beside_thread = np.zeros(len(keys))
    depth = np.zeros(len(labels))
    for cylinder in cylinders:
        if cylinder.thread is not None:
            depth[cylinder.faces] = cylinder.thread.get('depth', 0.0)
    for near, far in ((pairs[:, 0], pairs[:, 1]), (pairs[:, 1], pairs[:, 0])):
        chosen = border & (depth[far] > 0) & (depth[near] == 0) & (face_entry[near] >= 0)
        np.add.at(beside_thread, face_entry[near][chosen], lengths[chosen] * depth[far][chosen])
    for number, cylinder in enumerate(cylinders):       # a thread is judged as the plain cylinder standing in for it
        if cylinder.thread is not None and ('cylinder', number) in entry_of:
            index = entry_of[('cylinder', number)]
            low, high = cylinder.thread['along']
            expected[index] = 2 * math.pi * cylinder.radius * (high - low)
            perimeter[index] = 4 * math.pi * cylinder.radius
    return keys, entry_of, group, expected, stl_area, perimeter, beside_thread


def _rebuilt_side(shape, found, entry_of, group, max_deviation, count):
    """Area of the rebuilt faces on each recognised surface, and the area on none of them."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS

    from .rebuild_kernel import _subshapes

    planes, cylinders, revolved = found['planes'], found['cylinders'], found['revolved']
    normals = np.asarray([plane['normal'] for plane in planes]) if planes else np.empty((0, 3))
    offsets = np.asarray([plane['offset'] for plane in planes]) if planes else np.empty(0)
    axes = np.asarray([cylinder.axis for cylinder in cylinders]) if cylinders else np.empty((0, 3))
    points = np.asarray([cylinder.point for cylinder in cylinders]) if cylinders else np.empty((0, 3))
    radii = np.asarray([cylinder.radius for cylinder in cylinders]) if cylinders else np.empty(0)
    cosine = math.cos(math.radians(ANGLE_DEG))
    reach = max(0.02, max_deviation)
    rebuilt, unmatched, total = np.zeros(count), 0.0, 0.0

    def vector(item):
        return np.array([item.X(), item.Y(), item.Z()])

    def find(adaptor):
        kind = adaptor.GetType()
        if kind == GeomAbs_Plane:
            plane = adaptor.Plane()
            normal, at = vector(plane.Axis().Direction()), vector(plane.Location())
            if not len(normals):
                return None
            along = normals @ normal
            gap = np.where(np.abs(along) > cosine, np.abs(offsets - np.sign(along) * float(normal @ at)), np.inf)
            best = int(np.argmin(gap))
            return entry_of.get(('plane', int(group[best]))) if gap[best] <= reach else None
        if kind == GeomAbs_Cylinder:
            solid = adaptor.Cylinder()
            axis, at, radius = vector(solid.Axis().Direction()), vector(solid.Location()), solid.Radius()
            if not len(radii):
                return None
            away = at - points
            away = away - np.outer(away @ axis, axis)                # how far each recognised axis is from this one
            fits = (np.abs(axes @ axis) > cosine) & (np.abs(radii - radius) <= reach) & (np.linalg.norm(away, axis=1) <= reach)
            chosen = np.flatnonzero(fits)
            if not len(chosen):
                return None
            return entry_of.get(('cylinder', int(chosen[np.argmin(np.abs(radii[chosen] - radius))])))
        names = {GeomAbs_Cone: 'cone', GeomAbs_Sphere: 'sphere', GeomAbs_Torus: 'torus'}
        if kind not in names:
            return None
        for number, surface in enumerate(revolved):
            if surface.kind != names[kind]:
                continue
            if kind == GeomAbs_Sphere:
                solid = adaptor.Sphere()
                if (np.linalg.norm(vector(solid.Location()) - surface.point) <= reach
                        and abs(solid.Radius() - surface.numbers[0]) <= reach):
                    return entry_of.get(('sphere', number))
            elif kind == GeomAbs_Cone:
                solid = adaptor.Cone()
                if (abs(vector(solid.Axis().Direction()) @ surface.axis) > cosine
                        and abs(abs(solid.SemiAngle()) - surface.numbers[0]) <= math.radians(0.5)
                        and np.linalg.norm(vector(solid.Apex()) - surface.point) <= 20 * reach):
                    return entry_of.get(('cone', number))
            else:
                solid = adaptor.Torus()
                if (abs(vector(solid.Axis().Direction()) @ surface.axis) > cosine
                        and np.linalg.norm(vector(solid.Location()) - surface.point) <= reach
                        and abs(solid.MajorRadius() - surface.numbers[0]) <= reach
                        and abs(solid.MinorRadius() - surface.numbers[1]) <= reach):
                    return entry_of.get(('torus', number))
        return None

    for item in _subshapes(shape, TopAbs_FACE):
        face = TopoDS.Face_s(item)
        properties = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, properties)
        area = float(properties.Mass())
        total += area
        index = find(BRepAdaptor_Surface(face))
        if index is None:
            unmatched += area
        else:
            rebuilt[index] += area
    return rebuilt, unmatched, total


def _name(key, found):
    kind, number = key
    if kind == 'plane':
        plane = found['planes'][number]
        normal = ', '.join(f'{value + 0.0:.3g}' for value in np.round(plane['normal'], 3))
        return f'plane with normal ({normal}) at {plane["offset"]:.3f} mm'
    if kind == 'cylinder':
        cylinder = found['cylinders'][number]
        return (f'thread stand-in cylinder of diameter {2 * cylinder.radius:.3f} mm' if cylinder.thread is not None
                else f'cylinder of diameter {2 * cylinder.radius:.3f} mm')
    surface = found['revolved'][number]
    if kind == 'cone':
        return f'cone with half angle {math.degrees(surface.numbers[0]):.1f} degrees'
    if kind == 'sphere':
        return f'sphere of diameter {2 * surface.numbers[0]:.3f} mm'
    return f'torus of radii {surface.numbers[0]:.3f} and {surface.numbers[1]:.3f} mm'


def surface_ledger(mesh, found, shape, max_deviation):
    """Total and face-by-face area of a rebuilt solid beside what the STL calls for."""
    surfaces = len(found['planes']) + len(found['cylinders']) + len(found['revolved'])
    if surfaces > MAX_LEDGER_SURFACES:
        return {'skipped': f'{surfaces:,} surfaces is more than the {MAX_LEDGER_SURFACES:,} this check pairs up'}
    keys, entry_of, group, expected, stl_area, perimeter, beside_thread = _stl_side(mesh, found, max_deviation)
    rebuilt, unmatched, total = _rebuilt_side(shape, found, entry_of, group, max_deviation, len(keys))
    curved = np.asarray([key[0] in ('cone', 'sphere', 'torus') for key in keys], dtype=bool)
    allowance = perimeter * max_deviation + 0.005 * expected + np.where(curved, 0.01 * expected, 0.0) + beside_thread
    gap = rebuilt - expected
    balanced = np.abs(gap) <= allowance
    worst = [index for index in np.argsort(-np.abs(gap)) if not balanced[index]][:8]
    whole = float(expected.sum())
    return {
        'stl_area_mm2': round(float(mesh.area_faces.sum()), 3),
        'expected_area_mm2': round(whole, 3),
        'rebuilt_area_mm2': round(total, 3),
        'total_area_change_percent': round(100 * (total / whole - 1), 4) if whole else None,
        'surfaces': len(keys),
        'surfaces_balanced': int(balanced.sum()),
        'balanced_area_percent': round(100 * float(expected[balanced].sum()) / whole, 3) if whole else None,
        'rebuilt_area_on_no_recognised_surface_mm2': round(unmatched, 3),
        'rebuilt_area_on_no_recognised_surface_percent': round(100 * unmatched / total, 3) if total else None,
        'largest_gaps': [{'surface': _name(keys[index], found), 'expected_mm2': round(float(expected[index]), 3),
                          'rebuilt_mm2': round(float(rebuilt[index]), 3), 'allowance_mm2': round(float(allowance[index]), 3)}
                         for index in worst],
    }
