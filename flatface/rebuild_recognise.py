"""Recognise the simple surfaces an STL lies on (prototype rebuild engine).

STL vertices from a CAD export sit on the designer's surfaces; only the flat facets between
them are approximate. So a surface is accepted on vertex evidence (tight) and its facets are
then allowed to sit up to a stated deviation away (the STL's own chord error).

Order of work: flat regions, cylinders seeded from ruled strips, then cones, spheres, tori and
irregularly faceted cylinders among the smooth patches that are left. Threads are found
separately (rebuild_threads) and arrive here as plain cylinders.
"""
from __future__ import annotations

import itertools
import math
from collections import defaultdict

import numpy as np
import trimesh

from . import native
from .converter import ConversionError

PLANE_ANGLE_DEG = 0.06          # same as the direct converter's Precision preset
PLANE_DISTANCE_MM = 0.002
SOFT_CREASE_DEG = (0.5, 40.0)   # creases in this range may be tessellation steps of a curve
MIN_CYLINDER_STRIPS = 3
MIN_CYLINDER_ARC_DEG = 25.0     # a shorter arc needs five agreeing strips before it counts
MIN_PATCH_FACES = 8
TANGENCY_LIMIT = 0.06           # RMS sine between facet normals and "square to the motion"
DOMINANT_AREA_RATIO = 5.0       # a flat this much larger than each gently creased neighbour is a face, not a strip
NORMAL_NOISE_TAN = 0.25         # a triangle whose normal float32 noise can turn this far (14 degrees: a needle a few
                                # tenths of a micrometre high) is judged by its corners alone where a test asks its
                                # normal to agree within 30 degrees
WELD_MM = 0.002                 # edges shorter than this are collapsed as the mesh is read (flatface.weld): CAD exports
                                # leave pairs of vertices micrometres apart where two patches meet, and the kernel calls
                                # such an edge too short beside the gaps the STL-surface route states at its ends

FLAT, CYLINDER, UNNAMED = 0, 1, 2


# ----------------------------------------------------------------------------- mesh

def load_mesh(path, scale=1.0):
    """Read an STL, weld identical coordinates, drop triangles that collapsed, scale to millimetres, then collapse
    edges shorter than WELD_MM.

    3MF, OBJ, PLY, AMF and faceted STEP or IGES files go to mesh_formats, which gives the same mesh (`scale` only
    for OBJ and PLY: the others state their own units) and adds what the file says about itself to the facts."""
    from .mesh_formats import format_of, load_mesh as load_other

    if format_of(path) not in (None, 'stl'):
        return _welded(*load_other(path, scale))
    with open(path, 'rb') as stream:
        try:
            raw = trimesh.load_mesh(stream, file_type='stl', process=False)
        except (ValueError, IndexError, TypeError) as exc:
            raise ConversionError('File does not contain a usable STL triangle mesh') from exc
    if not isinstance(raw, trimesh.Trimesh) or raw.is_empty:
        raise ConversionError('File does not contain a usable STL triangle mesh')
    if not np.isfinite(raw.vertices).all():
        raise ConversionError('STL contains non-finite vertex coordinates')
    vertices, inverse = np.unique(raw.vertices, axis=0, return_inverse=True)
    faces = inverse.ravel()[raw.faces]
    collapsed = (faces[:, 0] == faces[:, 1]) | (faces[:, 1] == faces[:, 2]) | (faces[:, 0] == faces[:, 2])
    mesh = trimesh.Trimesh(vertices=vertices * scale, faces=faces[~collapsed], process=False)
    return _welded(mesh, {'triangles_in_file': int(len(raw.faces)), 'collapsed_triangles': int(collapsed.sum())})


def _welded(mesh, facts):
    """The mesh with its edges shorter than WELD_MM collapsed (flatface.weld), and the facts with what that did."""
    if WELD_MM <= 0:
        return mesh, facts
    from .weld import weld_micro_edges

    welded, report = weld_micro_edges(mesh, WELD_MM)
    return welded, {**facts, 'micro_edges_welded': report['collapsed'],
                    'micro_weld_largest_move_mm': report['largest_move_mm']}


def mesh_facts(mesh):
    _, counts = np.unique(mesh.edges_sorted, axis=0, return_counts=True)
    shells = trimesh.graph.connected_components(mesh.face_adjacency, nodes=np.arange(len(mesh.faces)))
    closed = bool(mesh.is_watertight)
    return {
        'triangles': int(len(mesh.faces)), 'vertices': int(len(mesh.vertices)),
        'size_mm': [round(float(x), 4) for x in mesh.bounds[1] - mesh.bounds[0]],
        'closed': closed, 'winding_consistent': bool(mesh.is_winding_consistent), 'shells': int(len(shells)),
        'open_edges': int((counts == 1).sum()), 'edges_shared_by_3_or_more': int((counts > 2).sum()),
        'volume_mm3': abs(float(mesh.volume)) if closed else None,
        'surface_area_mm2': float(mesh.area_faces.sum()),
    }


# ------------------------------------------------------------------- flats and cylinders

def planar_regions(mesh):
    """Connected groups of coplanar triangles, and the crease angle between neighbouring groups.

    A triangle's normal counts only as far as float32 noise in its corners lets it (noise.Shapes): a sliver joins a
    region when its corners lie within that noise of a plane tilted no more than PLANE_ANGLE_DEG, and a region whose
    normal noise can turn it more than noise.NO_DIRECTION_TAN (slivers on their own) is degenerate: no plane, no
    creases, its triangles left to what they lie on."""
    from .noise import shapes_of, slack_of

    # Plain arrays: indexing the mesh's own arrays marks the mesh as possibly changed, and the next mesh
    # property read (one per region, in _region) then hashes all of it again.
    normals, faces, vertices = np.asarray(mesh.face_normals), np.asarray(mesh.faces), np.asarray(mesh.vertices)
    centers, areas = mesh.triangles_center, mesh.area_faces
    adjacency = [[] for _ in faces]
    for a, b in mesh.face_adjacency:
        adjacency[a].append(b)
        adjacency[b].append(a)
    cos_limit = math.cos(math.radians(PLANE_ANGLE_DEG))
    tan_limit = math.tan(math.radians(PLANE_ANGLE_DEG))
    shapes = shapes_of(mesh)
    label = np.full(len(faces), -1)
    regions = []
    for seed in np.argsort(-areas):
        if label[seed] >= 0:
            continue
        normal, origin = normals[seed], centers[seed]
        slack = slack_of(shapes.turn[seed], tan_limit)  # the seed's own normal is only this good, if fragile
        members, stack = [int(seed)], [int(seed)]      # a sliver grows by the distance test alone
        label[seed] = len(regions)
        while stack:
            for neighbor in adjacency[stack.pop()]:
                if (label[neighbor] < 0
                        and (normals[neighbor] @ normal >= cos_limit
                             or shapes.lies_flat(neighbor, normals[neighbor], normal, tan_limit, slack))
                        and np.abs((vertices[faces[neighbor]] - origin) @ normal).max() <= PLANE_DISTANCE_MM):
                    label[neighbor] = len(regions)
                    members.append(neighbor)
                    stack.append(neighbor)
        regions.append(_region(mesh, np.asarray(members)))
    return regions, _creases(mesh, regions, label)


def _region(mesh, ids, cylinder=-1):
    from .noise import NO_DIRECTION_TAN, region_noise, shapes_of

    weights = mesh.area_faces[ids]
    fitted = (mesh.face_normals[ids] * weights[:, None]).sum(axis=0)
    length = float(np.linalg.norm(fitted))
    flat = length > 0 and weights.sum() > 0
    centers = mesh.triangles_center[ids]
    shapes = shapes_of(mesh)
    # How far noise can turn the fitted normal: a tangent; a region that has no direction of its own is degenerate.
    noise = region_noise(shapes, ids, float(weights.sum()), fitted / length, shapes.regions) if flat else math.inf
    return {
        'faces': ids, 'normal': fitted / length if flat else np.zeros(3),
        'center': np.average(centers, weights=weights, axis=0) if flat else centers.mean(axis=0),
        'vertices': np.unique(np.asarray(mesh.faces)[ids]), 'area': float(weights.sum()),
        'degenerate': not flat or noise > NO_DIRECTION_TAN, 'noise': noise,
        'cylinder': cylinder,
    }


def _creases(mesh, regions, label):
    creases = {}
    for a, b in mesh.face_adjacency:
        i, j = sorted((int(label[a]), int(label[b])))
        if i != j and not (regions[i]['degenerate'] or regions[j]['degenerate']):
            cosine = float(np.clip(regions[i]['normal'] @ regions[j]['normal'], -1, 1))
            creases[(i, j)] = math.degrees(math.acos(cosine))
    return creases


def cross3(a, b):
    """np.cross of two 3-vectors: the same numbers, computed the same way, at a tenth of the cost."""
    a0, a1, a2 = float(a[0]), float(a[1]), float(a[2])
    b0, b1, b2 = float(b[0]), float(b[1]), float(b[2])
    return np.array((a1 * b2 - a2 * b1, a2 * b0 - a0 * b2, a0 * b1 - a1 * b0))


def frame(axis):
    """Two unit vectors square to an axis and to each other."""
    helper = np.eye(3)[int(np.argmin(np.abs(axis)))]
    u = cross3(axis, helper)
    u /= np.linalg.norm(u)
    return u, cross3(axis, u)


def _fit_circle(points):
    kernels = native.kernels
    if kernels is not None:
        fitted = kernels.fit_circle(np.ascontiguousarray(points, dtype=float))
        if fitted is not None:                       # None: close to rank-deficient, where NumPy's answer is the one
            (x, y), radius = fitted
            return np.array([x, y]), radius
    system = np.c_[points, np.ones(len(points))]
    d, e, f = np.linalg.lstsq(system, -(points ** 2).sum(axis=1), rcond=None)[0]
    center = np.array([-d / 2, -e / 2])
    radius = math.sqrt(max(center @ center - f, 0.0))
    for _ in range(12):  # geometric refinement of the algebraic start
        offset = points - center
        rho = np.linalg.norm(offset, axis=1)
        if np.any(rho < 1e-12):
            break
        jacobian = np.c_[-offset / rho[:, None], -np.ones(len(points))]
        step = np.linalg.lstsq(jacobian, -(rho - radius), rcond=None)[0]
        center, radius = center + step[:2], radius + step[2]
    return center, radius


class Cylinder:
    kind = 'cylinder'

    def __init__(self, axis, point, radius):
        self.axis = np.asarray(axis, dtype=float) / np.linalg.norm(axis)
        point = np.asarray(point, dtype=float)
        self.point = point - (point @ self.axis) * self.axis  # closest axis point to the origin
        self.radius = float(radius)
        self.regions = []
        self.faces = np.empty(0, dtype=int)
        self.thread = None

    def radial(self, points):
        offset = points - self.point
        offset = offset - np.outer(offset @ self.axis, self.axis)
        return np.linalg.norm(offset, axis=1) - self.radius

    def turn_between(self, one, two):
        """The angle two points make about the axis, in radians: how far the surface bends from one to the other."""
        first, second = one - self.point, two - self.point
        first, second = first - (first @ self.axis) * self.axis, second - (second @ self.axis) * self.axis
        return math.atan2(float(np.linalg.norm(cross3(first, second))), float(first @ second))


def _fit_cylinder(mesh, regions, members, axis):
    vertex_ids = np.unique(np.concatenate([regions[m]['vertices'] for m in members]))
    points = mesh.vertices[vertex_ids]
    origin = points.mean(axis=0)
    u, v = frame(axis)
    center, radius = _fit_circle(np.c_[(points - origin) @ u, (points - origin) @ v])
    return Cylinder(axis, origin + center[0] * u + center[1] * v, radius)


def on_cylinder(mesh, region, cylinder, vertex_tol, max_deviation):
    """A region belongs when its vertices sit on the cylinder and its flats stay within the deviation."""
    # Ruled strips have normals square to the axis; short facets beside a crossing bore tilt a little.
    if abs(region['normal'] @ cylinder.axis) > math.sin(math.radians(30.0)):
        return False
    if np.abs(cylinder.radial(mesh.vertices[region['vertices']])).max() > vertex_tol:
        return False
    triangles = mesh.vertices[mesh.faces[region['faces']]]
    interior = np.concatenate([triangles.mean(axis=1), (triangles + np.roll(triangles, 1, axis=1)).reshape(-1, 3) / 2])
    return bool(np.abs(cylinder.radial(interior)).max() <= max_deviation)


def coverage(points, cylinder):
    """Degrees of arc the points occupy around the axis."""
    offset = points - cylinder.point
    u, v = frame(cylinder.axis)
    angles = np.sort(np.arctan2(offset @ v, offset @ u))
    gaps = np.diff(np.concatenate([angles, angles[:1] + 2 * math.pi]))
    return 360.0 - math.degrees(gaps.max())


def refine_cylinder(points, cylinder):
    """Least-squares cylinder through points, starting from an estimate.

    Uses positions only, so it stays accurate along a long part where an axis taken from
    facet normals would drift.
    """
    from scipy.optimize import least_squares

    along = (points - cylinder.point) @ cylinder.axis
    if len(points) < 6 or along.max() - along.min() < 1e-9:
        return cylinder
    u, v = frame(cylinder.axis)
    base = cylinder.point + along.mean() * cylinder.axis

    def build(parameters):
        tilt_u, tilt_v, shift_u, shift_v, radius = parameters
        return Cylinder(cylinder.axis + tilt_u * u + tilt_v * v, base + shift_u * u + shift_v * v, radius)

    kernels = native.kernels
    if kernels is not None:
        return build(kernels.refine_cylinder(np.ascontiguousarray(points, dtype=float), native.triple(cylinder.axis),
                                             native.triple(base), native.triple(u), native.triple(v), cylinder.radius))
    solution = least_squares(lambda parameters: build(parameters).radial(points),
                             [0.0, 0.0, 0.0, 0.0, cylinder.radius], method='lm', xtol=1e-15, ftol=1e-15)
    return build(solution.x)


def face_probe(mesh):
    """Centre and edge midpoints of every triangle: where a flat strays furthest from a curved surface.

    Its normal too, read once here: callers index the mesh's own arrays between one surface and the next,
    and each later mesh.face_normals would then hash the whole mesh again (see planar_regions).
    """
    from .noise import shapes_of

    triangles = mesh.vertices[mesh.faces]
    return {'centroids': triangles.mean(axis=1), 'midpoints': (triangles + np.roll(triangles, 1, axis=1)) / 2,
            'normals': np.asarray(mesh.face_normals), 'turn': shapes_of(mesh).turn}


def faces_on_cylinder(mesh, probe, cylinder, vertex_tol, max_deviation, free):
    """Every free triangle whose corners sit on the cylinder and whose flat stays within the deviation."""
    on = np.abs(cylinder.radial(np.asarray(mesh.vertices))) <= vertex_tol      # plain array: see planar_regions
    candidates = np.flatnonzero(free & on[mesh.faces].all(axis=1))
    if not len(candidates):
        return candidates
    # A sliver's normal says nothing (noise.Shapes): its corners on the cylinder decide.
    keep = ((np.abs(probe['normals'][candidates] @ cylinder.axis) <= math.sin(math.radians(30.0)))
            | (probe['turn'][candidates] > NORMAL_NOISE_TAN))
    deviation = np.abs(cylinder.radial(probe['centroids'][candidates]))
    for corner in range(3):
        deviation = np.maximum(deviation, np.abs(cylinder.radial(probe['midpoints'][candidates, corner])))
    return candidates[keep & (deviation <= max_deviation)]


def find_cylinders(mesh, regions, creases, vertex_tol, max_deviation):
    """Cylinders the mesh lies on, each with the triangles it explains.

    Seeds come from pairs of ruled strips. Membership is then decided triangle by triangle over
    the whole mesh, so a strip that the planar pass happened to merge with a neighbouring facet,
    or a patch on the far side of a slot, still joins the cylinder it sits on.
    """
    probe = face_probe(mesh)
    free = mesh.area_faces > 0
    owner = np.full(len(mesh.faces), -1)
    low, high = SOFT_CREASE_DEG
    seeds = [pair for pair, angle in creases.items() if low < angle < high
             and all(len(regions[index]['faces']) >= 2 for index in pair)]

    def uneven(pair):
        smaller, larger = sorted((regions[pair[0]]['area'], regions[pair[1]]['area']))
        return larger >= DOMINANT_AREA_RATIO * smaller

    # A pair where one region is at least DOMINANT_AREA_RATIO times the other may be a flat face beside a fillet's
    # strip (as recognise decides below for flats), and then fits a far larger cylinder through the flat. Such pairs
    # are tried after all even ones, so a fillet takes its strips first: which seed came first used to hang on strip
    # areas equal to the last digit (Magazine_lock: an R 11.1 cylinder over a 45 degree flat cut both its R 1
    # fillets short, from the STL but not from its 3MF). A fillet tessellated unevenly still grows across such a
    # pair: `beside` keeps every gentle crease.
    seeds.sort(key=lambda pair: (uneven(pair), -min(regions[pair[0]]['area'], regions[pair[1]]['area'])))
    beside = defaultdict(set)
    for i, j in seeds:
        beside[i].add(j)
        beside[j].add(i)
    cylinders = []
    for i, j in seeds:
        seed_faces = np.concatenate([regions[i]['faces'], regions[j]['faces']])
        if not free[seed_faces].all():
            continue
        axis = cross3(regions[i]['normal'], regions[j]['normal'])
        axis /= np.linalg.norm(axis)
        cylinder = _fit_cylinder(mesh, regions, [i, j], axis)
        if not all(on_cylinder(mesh, regions[m], cylinder, vertex_tol, max_deviation) for m in (i, j)):
            continue
        # Any two strips fit some cylinder exactly, so two prove nothing. Before the costly whole-mesh
        # pass, require (a) a bend big enough to measure and (b) a third neighbouring strip that agrees.
        # This is what keeps engraved lettering from being tried wall by wall. The bend is the one the cylinder
        # makes between the two strips, where it is less than the crease between their normals: a strip of a few
        # triangles a degree off its neighbour fits a cylinder that hardly bends between them at all (Left magazine,
        # copy v1: a 0.02 mm2 strip 0.98 degrees off a wall, R 225 km, 0.0007 degrees between the two; built, a
        # cylinder of R 1e9 mm that no STEP file holds).
        bend = min(math.radians(creases[(i, j)]), cylinder.turn_between(regions[i]['center'], regions[j]['center']))
        if cylinder.radius * (1 - math.cos(bend)) < 10 * vertex_tol:
            continue
        local, frontier = {i, j}, list((beside[i] | beside[j]) - {i, j})
        while frontier:
            k = frontier.pop()
            if (k not in local and free[regions[k]['faces']].all()
                    and on_cylinder(mesh, regions[k], cylinder, 10 * vertex_tol, max_deviation)):
                local.add(k)
                frontier.extend(beside[k] - local)
        if len(local) < MIN_CYLINDER_STRIPS:
            continue
        nearby = np.concatenate([regions[k]['faces'] for k in local])
        cylinder = refine_cylinder(mesh.vertices[np.unique(mesh.faces[nearby])], cylinder)
        members = faces_on_cylinder(mesh, probe, cylinder, vertex_tol, max_deviation, free)
        if not len(members):
            continue
        for _ in range(8):  # refit on everything found and look again, until the membership settles
            refined = refine_cylinder(mesh.vertices[np.unique(mesh.faces[members])], cylinder)
            again = faces_on_cylinder(mesh, probe, refined, vertex_tol, max_deviation, free)
            if len(again) < len(members):
                break
            settled = len(again) == len(members)
            cylinder, members = refined, again
            if settled:
                break
        points = mesh.vertices[np.unique(mesh.faces[members])]
        if len(members) < 2 * MIN_CYLINDER_STRIPS:
            continue
        if coverage(points, cylinder) < MIN_CYLINDER_ARC_DEG and len(members) < 10:
            continue
        twin = next((k for k, kept in enumerate(cylinders)
                     if abs(abs(kept.axis @ cylinder.axis) - 1) < 1e-8
                     and abs(kept.radius - cylinder.radius) < 10 * vertex_tol
                     and abs(kept.radial(cylinder.point[None])[0] + kept.radius) < 10 * vertex_tol), None)
        index = len(cylinders) if twin is None else twin
        owner[members] = index
        free[members] = False
        if twin is None:
            cylinders.append(cylinder)

    # A torus or a bent tube, finely tessellated, looks like many short cylinders of one radius whose
    # axes turn a little from each to the next. Release those: they belong to the curved-surface pass.
    pairs, angles = mesh.face_adjacency, np.degrees(mesh.face_adjacency_angles)
    first, second = owner[pairs[:, 0]], owner[pairs[:, 1]]
    touching = (first >= 0) & (second >= 0) & (first != second) & (angles < high)
    links = defaultdict(set)
    for i, j in {(int(i), int(j)) for i, j in zip(first[touching], second[touching])}:
        if (abs(cylinders[i].radius - cylinders[j].radius) <= 0.01 * cylinders[i].radius
                and abs(cylinders[i].axis @ cylinders[j].axis) < 1 - 1e-6):
            links[i].add(j)
            links[j].add(i)
    released, seen = set(), set()
    for start in links:
        if start in seen:
            continue
        group, stack = [], [start]
        seen.add(start)
        while stack:
            current = stack.pop()
            group.append(current)
            for neighbour in links[current] - seen:
                seen.add(neighbour)
                stack.append(neighbour)
        if len(group) >= 3:
            released.update(group)
    if released:
        keep = [index for index in range(len(cylinders)) if index not in released]
        renumber = np.full(len(cylinders) + 1, -1)
        renumber[keep] = np.arange(len(keep))
        owner = renumber[owner]
        cylinders = [cylinders[index] for index in keep]
    for index, cylinder in enumerate(cylinders):
        cylinder.faces = np.flatnonzero(owner == index)
    return cylinders, owner


def split_regions(mesh, regions, owner, cylinders):
    """Regroup so every region is wholly one surface's or wholly unclaimed, then redo the creases."""
    refined, label = [], np.full(len(mesh.faces), -1)
    for region in regions:
        owners = owner[region['faces']]
        for value in np.unique(owners):
            ids = region['faces'][owners == value]
            label[ids] = len(refined)
            refined.append(_region(mesh, ids, int(value)))
    strips = set()
    for cylinder in cylinders:
        cylinder.regions = []
    for index, region in enumerate(refined):
        if region['cylinder'] >= 0:
            cylinders[region['cylinder']].regions.append(index)
            strips.add(index)
    return refined, _creases(mesh, refined, label), strips


def unique_planes(regions, skip, vertices=None):
    """One plane per distinct flat, whichever way its faces look. The largest flat defines the plane.

    Buckets keep this quick when there are thousands of small flats (engraved lettering).

    A region whose normal float32 noise can turn by half the angle limit (a small flat, a sliver between curves), or
    far enough to move its offset from the origin by half the distance limit, is matched by what noise cannot change:
    its normal within the limit plus the fragile normals' noise (noise.slack_of), and its centre's distance from the
    plane measured along the plane's own normal from the plane's own centre (within the distance limit plus what the
    plane normal's noise makes of the way between the centres), and with `vertices` (the mesh's) every corner of the
    region within that of the plane. It goes to the nearest such plane.
    """
    from .noise import FRAGILE_SHARE, slack_of

    planes, buckets = [], defaultdict(list)
    cos_limit = math.cos(math.radians(PLANE_ANGLE_DEG))
    tan_limit = math.tan(math.radians(PLANE_ANGLE_DEG))
    nearby = list(itertools.product((-1, 0, 1), repeat=4))
    around = list(itertools.product((-1, 0, 1), repeat=3))
    by_direction = defaultdict(list)                   # normal bucket -> plane numbers, for noisy regions
    store = {'normal': np.empty((256, 3)), 'center': np.empty((256, 3)), 'noise': np.empty(256)}

    def remember(number, normal, centre, noise):
        if number >= len(store['noise']):
            for name in store:
                store[name] = np.concatenate([store[name], np.empty_like(store[name])])
        store['normal'][number], store['center'][number], store['noise'][number] = normal, centre, noise
        by_direction[tuple(int(k) for k in np.round(normal / 0.02))].append(number)

    def key_of(normal, offset):
        return (*(int(k) for k in np.round(normal / 0.02)), int(round(offset / 0.05)))

    def home_of(normal, offset):
        key = key_of(normal, offset)
        for delta in nearby:
            for number in buckets.get((key[0] + delta[0], key[1] + delta[1], key[2] + delta[2], key[3] + delta[3]), ()):
                plane = planes[number]
                if plane['normal'] @ normal > cos_limit and abs(plane['offset'] - offset) <= PLANE_DISTANCE_MM:
                    return number
        return None

    def noisy_home_of(normal, region):
        # Every plane whose normal falls in this or a neighbouring bucket (0.02 wide: more than any normal noise
        # allowed here, which NO_DIRECTION_TAN caps), tested at once; no offset bucket, as the offset from the origin
        # is what noise moves.
        centre, noise = region['center'], region['noise']
        key = tuple(int(k) for k in np.round(normal / 0.02))
        numbers = [number for delta in around
                   for number in by_direction.get((key[0] + delta[0], key[1] + delta[1], key[2] + delta[2]), ())]
        if not numbers:
            return None
        numbers = np.asarray(numbers)
        normals, noises = store['normal'][numbers], store['noise'][numbers]
        facing = normals @ normal
        with np.errstate(divide='ignore', invalid='ignore'):
            tilt = np.sqrt(np.maximum(0.0, 1 - facing * facing)) / facing
        apart = centre - store['center'][numbers]
        distance = np.abs(np.einsum('ij,ij->i', normals, apart))
        # the plane is placed only as well as its normal is known, further out from its own centre
        reach_out = noises * np.linalg.norm(apart, axis=1)
        # angles allow for fragile normals only (noise.slack_of)
        slack = slack_of(noise, tan_limit) + np.where(noises > FRAGILE_SHARE * tan_limit, noises, 0.0)
        good = (facing > 0) & (tilt <= tan_limit + slack) & (distance <= PLANE_DISTANCE_MM + reach_out)
        if not good.any():
            return None
        # every corner within the distance limit of the plane, as planar_regions asks of its members (a triangle of a
        # gently curved strip has its centre on a neighbouring strip's plane and its corners micrometres off it)
        numbers, distance, reach_out = numbers[good], distance[good], reach_out[good]
        if vertices is not None:
            corners = vertices[region['vertices']]
            off = np.abs(np.einsum('mkj,mj->mk', corners[None, :, :] - store['center'][numbers][:, None, :],
                                   store['normal'][numbers])).max(axis=1)
            good = off <= PLANE_DISTANCE_MM + reach_out
            if not good.any():
                return None
            numbers, distance = numbers[good], distance[good]
        return int(numbers[np.argmin(distance)])

    order = sorted((index for index, region in enumerate(regions) if index not in skip and not region['degenerate']),
                   key=lambda index: -regions[index]['area'])
    for index in order:
        region = regions[index]
        normal, offset = region['normal'], float(region['normal'] @ region['center'])
        noise = region.get('noise', 0.0)          # a region made without one (by a caller) is taken as exact
        if (noise > FRAGILE_SHARE * tan_limit
                or noise * float(np.linalg.norm(region['center'])) > 0.5 * PLANE_DISTANCE_MM):
            home = noisy_home_of(normal, region)
            if home is None:
                home = noisy_home_of(-normal, region)
        else:
            home = home_of(normal, offset)
            if home is None:
                home = home_of(-normal, -offset)
        if home is None:
            buckets[key_of(normal, offset)].append(len(planes))
            remember(len(planes), normal, region['center'], noise)
            planes.append({'normal': normal, 'offset': offset, 'area': region['area'], 'regions': [index],
                           'center': region['center'], 'noise': noise})
        else:
            planes[home]['regions'].append(index)
    return planes


# ------------------------------------------------------------------- other curved surfaces

def screw_motion(points, normals, weights):
    """Axis, pitch and fit quality of the turning-or-screwing motion a patch is unchanged by.

    A surface made by turning or screwing a curve about an axis has, everywhere, a normal square
    to the velocity of that motion. Pitch zero means a surface of revolution; otherwise a helix.
    """
    center = np.average(points, weights=weights, axis=0)
    local = points - center
    scale = math.sqrt(float(np.average((local ** 2).sum(axis=1), weights=weights))) or 1.0
    local = local / scale
    moments = np.cross(local, normals)
    weighted = normals * weights[:, None]
    a11, a12 = weighted.T @ normals, weighted.T @ moments
    a22 = (moments * weights[:, None]).T @ moments
    a11_inverse = np.linalg.pinv(a11, rcond=1e-6)
    values, vectors = np.linalg.eigh(a22 - a12.T @ a11_inverse @ a12)
    axis = vectors[:, 0]
    shift = -a11_inverse @ a12 @ axis                      # velocity is shift + axis x point
    velocity = shift + np.cross(axis, local)
    speed = np.maximum(np.linalg.norm(velocity, axis=1), 1e-12)
    sine = np.abs((normals * velocity).sum(axis=1)) / speed
    foot = cross3(axis, shift)                              # closest axis point to the patch centre
    radial = local - foot
    radial -= np.outer(radial @ axis, axis)
    return {
        'axis': axis, 'point': center + foot * scale, 'pitch': 2 * math.pi * float(axis @ shift) * scale,
        'rms': math.sqrt(float(np.average(sine ** 2, weights=weights))),
        'mean_radius': float(np.average(np.linalg.norm(radial, axis=1), weights=weights)) * scale,
    }


def outline(points, motion):
    """Coordinates of points along and away from a motion's axis."""
    offset = points - motion['point']
    along = offset @ motion['axis']
    away = np.linalg.norm(offset - np.outer(along, motion['axis']), axis=1)
    return along, away


def name_revolution(points, motion, tolerance):
    """Call a surface of revolution a cylinder, cone, sphere, torus or just 'turned'."""
    along, away = outline(points, motion)
    slope, level = np.polyfit(along, away, 1)
    if np.abs(away - (slope * along + level)).max() <= tolerance:
        return 'cylinder' if abs(slope) < 2e-3 else 'cone'
    system = np.c_[along, away, np.ones(len(along))]
    d, e, f = np.linalg.lstsq(system, -(along ** 2 + away ** 2), rcond=None)[0]
    centre_along, centre_away = -d / 2, -e / 2
    minor = math.sqrt(max(centre_along ** 2 + centre_away ** 2 - f, 0.0))
    if np.abs(np.hypot(along - centre_along, away - centre_away) - minor).max() <= tolerance:
        return 'sphere' if abs(centre_away) <= max(tolerance, 0.02 * minor) else 'torus'
    return 'turned'


def patches_of(mesh, candidate):
    """Groups of candidate triangles joined across gentle creases."""
    pairs, angles = mesh.face_adjacency, np.degrees(mesh.face_adjacency_angles)
    keep = candidate[pairs].all(axis=1) & (angles < SOFT_CREASE_DEG[1])
    parent = np.arange(len(mesh.faces))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in pairs[keep]:
        root_a, root_b = find(int(a)), find(int(b))
        if root_a != root_b:
            parent[root_a] = root_b
    groups = defaultdict(list)
    for face in np.flatnonzero(candidate):
        groups[find(int(face))].append(int(face))
    return [np.asarray(members) for members in groups.values()]


class Revolved:
    """A cone, sphere or torus: distance, refit and a kernel face to cut with."""

    def __init__(self, kind, axis, point, numbers):
        self.kind, self.axis, self.point = kind, np.asarray(axis, dtype=float) / np.linalg.norm(axis), point
        self.numbers = [float(x) for x in numbers]
        self.faces = np.empty(0, dtype=int)

    def distance(self, points):
        offset = points - self.point
        along = offset @ self.axis
        away = np.linalg.norm(offset - np.outer(along, self.axis), axis=1)
        if self.kind == 'cone':        # point is the apex, numbers = [half angle]
            angle = self.numbers[0]
            return away * math.cos(angle) - along * math.sin(angle)
        if self.kind == 'sphere':      # point is the centre, numbers = [radius]
            return np.hypot(along, away) - self.numbers[0]
        major, minor = self.numbers    # torus: point is the centre
        return np.hypot(along, away - major) - minor

    def normals(self, points):
        step = 1e-6
        gradient = np.stack([(self.distance(points + step * np.eye(3)[k]) - self.distance(points - step * np.eye(3)[k]))
                             / (2 * step) for k in range(3)], axis=1)
        return gradient / np.maximum(np.linalg.norm(gradient, axis=1), 1e-12)[:, None]

    def refit(self, points):
        from scipy.optimize import least_squares

        u, v = frame(self.axis)
        start = [0.0, 0.0, 0.0, 0.0, 0.0, *self.numbers]

        def build(parameters):
            tilt_u, tilt_v, dx, dy, dz = parameters[:5]
            return Revolved(self.kind, self.axis + tilt_u * u + tilt_v * v,
                            self.point + dx * u + dy * v + dz * self.axis, parameters[5:])

        if self.kind == 'sphere':     # a sphere has no axis to tilt
            solution = least_squares(lambda p: build([0, 0, *p]).distance(points), start[2:], method='lm')
            return build([0, 0, *solution.x])
        solution = least_squares(lambda p: build(p).distance(points), start, method='lm', xtol=1e-14, ftol=1e-14)
        return build(solution.x)

    def tool_face(self, reach):
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
        from OCP.gp import gp_Ax3, gp_Cone, gp_Dir, gp_Pnt, gp_Sphere, gp_Torus

        direction = gp_Dir(*map(float, self.axis))
        if self.kind == 'sphere':
            return BRepBuilderAPI_MakeFace(gp_Sphere(gp_Ax3(gp_Pnt(*map(float, self.point)), direction),
                                                     self.numbers[0])).Face()
        if self.kind == 'torus':
            return BRepBuilderAPI_MakeFace(gp_Torus(gp_Ax3(gp_Pnt(*map(float, self.point)), direction),
                                                    self.numbers[0], self.numbers[1])).Face()
        angle = self.numbers[0]
        base = 1.0                                      # reference circle one unit of radius from the apex
        origin = self.point + self.axis * (base / math.tan(angle))
        cone = gp_Cone(gp_Ax3(gp_Pnt(*map(float, origin)), direction), angle, base)
        slant_to_apex = base / math.sin(angle)
        return BRepBuilderAPI_MakeFace(cone, 0.0, 2 * math.pi, -slant_to_apex * (1 - 1e-6),
                                       reach / math.sin(angle)).Face()


def _start_from_outline(kind, points, motion):
    """First guess for a cone, sphere or torus from a patch's outline around its fitted axis."""
    along, away = outline(points, motion)
    axis, point = motion['axis'], motion['point']
    if kind == 'cone':
        slope, level = np.polyfit(along, away, 1)
        apex = point + axis * (-level / slope)
        return Revolved('cone', axis if slope > 0 else -axis, apex, [math.atan(abs(slope))])
    system = np.c_[along, away, np.ones(len(along))]
    d, e, f = np.linalg.lstsq(system, -(along ** 2 + away ** 2), rcond=None)[0]
    centre_along, centre_away = -d / 2, -e / 2
    minor = math.sqrt(max(centre_along ** 2 + centre_away ** 2 - f, 0.0))
    centre = point + axis * centre_along
    if kind == 'sphere':
        return Revolved('sphere', axis, centre, [minor])
    return Revolved('torus', axis, centre, [abs(centre_away), minor])


def find_revolved(mesh, unnamed, free, vertex_tol, max_deviation):
    """Cones, spheres, tori and irregularly faceted cylinders among the triangles still unnamed."""
    areas, normals, centres = mesh.area_faces, mesh.face_normals, mesh.triangles_center
    probe = face_probe(mesh)
    size = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
    loose = max(vertex_tol, 5e-4)
    found, cylinders, free = [], [], free.copy()
    for members in sorted(patches_of(mesh, unnamed), key=lambda members: -areas[members].sum()):
        members = members[free[members]]
        if len(members) < MIN_PATCH_FACES:
            continue
        motion = screw_motion(centres[members], normals[members], areas[members])
        if motion['rms'] > TANGENCY_LIMIT:
            continue
        points = mesh.vertices[np.unique(mesh.faces[members])]
        # The motion's axis is rough for a narrow band (a chamfer fits a sphere as well as a cone) and for
        # irregular triangles. So every guess is refined on the vertex positions, and the ruled surfaces
        # are tried first: facets between two rings are a cone's, whatever else passes through the rings.
        guesses = [motion]
        try:
            guesses.append(_axis_from_normals(points, normals[members], areas[members]))
        except Exception:
            pass
        trials = [(kind, guess) for guess in guesses for kind in ('cylinder', 'cone')]
        named = name_revolution(points, motion, max(0.02, 2e-4 * size))
        if named in ('sphere', 'torus'):
            trials.append((named, motion))
        surface = None
        for kind, guess in trials:
            try:
                fitted, chosen = _claim(mesh, probe, kind, guess, points, loose, max_deviation, free)
            except Exception:
                continue
            if len(chosen) >= MIN_PATCH_FACES and areas[chosen].sum() >= 0.5 * areas[members].sum():
                surface = fitted
                break
        if surface is None:
            continue
        surface.faces = chosen
        free[chosen] = False
        (cylinders if kind == 'cylinder' else found).append(surface)
    return found, cylinders


def _axis_from_normals(points, normals, weights):
    """Axis guess for a cylinder or cone: all its normals lean the same way towards the axis."""
    spread = normals - np.average(normals, weights=weights, axis=0)
    axis = np.linalg.eigh((spread * weights[:, None]).T @ spread)[1][:, 0]
    u, v = frame(axis)
    origin = points.mean(axis=0)
    centre, _ = _fit_circle(np.c_[(points - origin) @ u, (points - origin) @ v])
    return {'axis': axis, 'point': origin + centre[0] * u + centre[1] * v}


def _claim(mesh, probe, kind, guess, points, loose, max_deviation, free):
    """Fit one kind of surface to a patch from a guessed axis; return it with the free triangles that lie on it."""
    along, away = outline(points, guess)
    if kind == 'cylinder':
        surface = refine_cylinder(points, Cylinder(guess['axis'], guess['point'], float(np.median(away))))
        return surface, faces_on_cylinder(mesh, probe, surface, loose, max_deviation, free)
    if kind == 'cone' and abs(np.polyfit(along, away, 1)[0]) < 1e-3:
        raise ValueError('no taper to start a cone from')
    surface = _start_from_outline(kind, points, guess).refit(points)
    on = np.abs(surface.distance(mesh.vertices)) <= loose
    candidates = np.flatnonzero(free & on[mesh.faces].all(axis=1))
    centres = probe['centroids'][candidates]
    deviation = np.abs(surface.distance(centres))
    for corner in range(3):
        deviation = np.maximum(deviation, np.abs(surface.distance(probe['midpoints'][candidates, corner])))
    agree = ((np.abs((surface.normals(centres) * probe['normals'][candidates]).sum(axis=1)) >= math.cos(math.radians(30)))
             | (probe['turn'][candidates] > NORMAL_NOISE_TAN))         # a sliver's normal says nothing
    return surface, candidates[(deviation <= max_deviation) & agree]


def _width_across(mesh, region, neighbour):
    """How wide a flat is, measured square to the crease it shares with a neighbour."""
    crease = cross3(region['normal'], neighbour['normal'])
    length = float(np.linalg.norm(crease))
    if length < 1e-12:
        return float('inf')
    spread = mesh.vertices[region['vertices']] @ cross3(region['normal'], crease / length)
    return float(spread.max() - spread.min())


def recognise(mesh, max_deviation, threads=()):
    """Planes, cylinders, cones, spheres, tori, and for every triangle which one it lies on.

    `threads` come from rebuild_threads.find_threads; each becomes a plain cylinder at its crest
    (the bore of a tapped hole, the shank of a stud) carrying a thread note.
    """
    diagonal = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
    vertex_tol = max(2e-4, 2e-6 * diagonal)
    count = len(mesh.faces)
    threaded = np.zeros(count, dtype=bool)
    for thread in threads:
        threaded[thread['faces']] = True
    keep = np.flatnonzero(~threaded)
    rest = mesh if not len(threads) else trimesh.Trimesh(vertices=mesh.vertices, faces=mesh.faces[keep], process=False)

    regions, creases = planar_regions(rest)
    cylinders, owner = find_cylinders(rest, regions, creases, vertex_tol, max_deviation)
    regions, creases, strips = split_regions(rest, regions, owner, cylinders)

    # Which unclaimed flats are really strips of some smooth surface? A chord of width w turning by
    # angle t bulges (w/2)tan(t/4); if smoothing it would move it further than the deviation limit it
    # is a real flat. Two long straight edges meeting at 20 degrees are two faces, not a coarse curve.
    low, high = SOFT_CREASE_DEG
    gentle = defaultdict(list)
    for (i, j), angle in creases.items():
        if low < angle < high and i not in strips and j not in strips:
            gentle[i].append((j, angle))
            gentle[j].append((i, angle))
    labels = np.full(len(rest.faces), FLAT)
    for index, region in enumerate(regions):
        if index in strips:
            labels[region['faces']] = CYLINDER
        elif gentle[index] and not region['degenerate']:
            strip_like = any(_width_across(rest, region, regions[n]) / 2 * math.tan(math.radians(angle) / 4)
                             <= max_deviation for n, angle in gentle[index])
            largest = max(regions[n]['area'] for n, _ in gentle[index])
            if strip_like and region['area'] < DOMINANT_AREA_RATIO * largest:
                labels[region['faces']] = UNNAMED

    revolved, extra = find_revolved(rest, labels == UNNAMED, owner < 0, vertex_tol, max_deviation)
    for cylinder in extra:
        owner[cylinder.faces] = len(cylinders)
        cylinders.append(cylinder)
    claimed = np.zeros(len(rest.faces), dtype=bool)
    for surface in revolved:
        claimed[surface.faces] = True
    regions, creases, strips = split_regions(rest, regions, np.where(claimed, -2, owner), cylinders)
    for region in regions:                 # triangles a cone, sphere or torus took are no longer plane material
        if region['cylinder'] == -2:
            region['degenerate'] = True
    planes = unique_planes(regions, strips, np.asarray(rest.vertices))

    label = [('raw', -1)] * count
    for number, plane in enumerate(planes):
        for region in plane['regions']:
            for face in regions[region]['faces']:
                label[keep[face]] = ('plane', number)
    for number, cylinder in enumerate(cylinders):
        cylinder.faces = keep[np.flatnonzero(owner == number)]
        for face in cylinder.faces:
            label[face] = ('cylinder', number)
    for number, surface in enumerate(revolved):
        surface.faces = keep[surface.faces]
        for face in surface.faces:
            label[face] = (surface.kind, number)
    still_unnamed = np.zeros(count, dtype=bool)
    still_unnamed[keep[(labels == UNNAMED) & ~claimed & (owner < 0)]] = True

    from .rebuild_threads import describe as describe_thread

    notes = []
    for thread in threads:
        axis, point = np.asarray(thread['axis'], dtype=float), np.asarray(thread['axis_point'], dtype=float)
        square = [plane['normal'] for plane in planes if abs(plane['normal'] @ axis) > math.cos(math.radians(1.0))]
        if square:                         # a tapped hole is square to the face it is drilled in
            best = max(square, key=lambda normal: abs(normal @ axis))
            axis = best * (1.0 if best @ axis > 0 else -1.0)
        internal = thread['kind'].startswith('internal')
        radius = (thread['inner_diameter_mm'] if internal else thread['outer_diameter_mm']) / 2
        cylinder = Cylinder(axis, point, radius)
        cylinder.faces = thread['faces']
        corners = mesh.vertices[np.unique(mesh.faces[thread['faces']])]
        along = (corners - cylinder.point) @ cylinder.axis
        cylinder.thread = {'outer_radius': thread['outer_diameter_mm'] / 2, 'pitch': thread['pitch_mm'],
                           'depth': (thread['outer_diameter_mm'] - thread['inner_diameter_mm']) / 2,
                           'along': (float(along.min()), float(along.max()))}
        for face in thread['faces']:
            label[face] = ('cylinder', len(cylinders))
        cylinders.append(cylinder)
        notes.append({**describe_thread(thread), 'replaced_by_cylinder_diameter_mm': round(2 * radius, 3)})

    areas = mesh.area_faces
    share = defaultdict(float)
    for face, (kind, _) in enumerate(label):
        if threaded[face]:
            share['thread'] += areas[face]
        elif still_unnamed[face]:
            share['unnamed'] += areas[face]
        else:
            share['flat' if kind in ('plane', 'raw') else kind] += areas[face]
    total = float(areas.sum())
    return {'regions': regions, 'planes': planes, 'cylinders': cylinders, 'revolved': revolved, 'label': label,
            'threads': notes, 'threaded': threaded, 'unnamed': still_unnamed, 'vertex_tol': vertex_tol,
            'area_percent': {kind: round(100 * value / total, 2) for kind, value in sorted(share.items())}}
