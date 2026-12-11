"""A solid built on the STL's own surface: the route that always has an answer (prototype rebuild engine).

The other routes construct a new body and hope it matches. This one keeps the STL's surface as
its topology and replaces groups of triangles by single faces wherever a surface is proven:

  flat regions      one planar face each, also where two holes of a region touch at one point
  cylinders, cones  a patch becomes one true face when its outline can be drawn exactly: arcs
                    where it meets a flat face square to its axis or another surface about the
                    same axis, straight lines along the surface everywhere else. That covers
                    holes, bosses, pins, counterbores, countersinks and chamfers, and also
                    partial cylinders: rounded corners, slot ends, half-round channels, fillets.
                    A cylinder may also end in an ellipse: where a flat face cuts it at a slant,
                    and where it meets a cylinder of its own radius in a mitre, as two fillets
                    do at a sharp corner. And it shares with a cylinder about another axis the
                    curve in which the two cross: a hole drilled into a bore, a rounded corner
                    that runs up into a channel. No simple curve lies on both, so that edge is a
                    spline through points of the true curve, set close enough together to stay
                    within a fraction of the kernel's tolerance of both. A face that another
                    cylinder goes into, or that a pocket is cut into, has a hole in it
  tori, spheres     the blends: a torus where a fillet goes round a hole or a rounded corner, a
                    sphere where three fillets meet or a channel ends. Their outline is circles
                    about the axis and arcs round the tube. Such an arc is shared with a flat
                    face that holds the axis, or with the fillet that ends there, which stands
                    on another axis
  ends on facets    a cylinder, cone or torus that runs on into facets ends in its true circle
                    there all the same. The facets keep their straight edges, their vertices along
                    the end are put a hair inside the circle, and one thin flat face in the plane
                    of the circle fills the sliver between. So a fillet is drawn up to a piece
                    that cannot be drawn, and one such piece no longer takes the whole run of
                    blends with it. Not where the thin face would have no room: where the surface
                    comes up level with that plane, or facets lie in it beyond the circle
  drawn whole       where part of a curved patch's outline is none of these, the face is drawn
                    whole all the same: there it ends on the STL's own straight edges, which it
                    shares with whatever lies beyond (facets, a flat face, a surface it crosses in a
                    curve that is not drawn), and each of those edges states how far it lies off the
                    true surface as its tolerance. A patch the search for blends named piece by piece
                    is drawn whole only where its own facets lie close to its surface: a free-form
                    surface named as a torus passes through the STL's vertices but can bulge past
                    its facets between them. A full round face whose outlines are both such edges
                    gets a seam that runs across it at a slant, exactly on the surface
  everything else   stays as the STL's own triangles

Recognition names a patch only when the whole patch is one surface, and a run of fillets is not,
so rebuild_blends first names the cylinders, cones, tori and spheres among what recognition
left unnamed. A cylinder or cone then takes in the stray triangles beside it that lie on it but
were not counted to it: a row of odd triangles across a face would otherwise keep the face from
being outlined.

The solid is assembled directly: every vertex and every edge is made once and shared by the
faces that meet there, so it is closed whenever the mesh is and nothing has to be sewn.

Everything else is exact to the kernel's own tolerance: no edge or vertex is given a larger one,
and no vertex lies further off a flat face of its own than a third of it (a program that opens the
STEP may hold an edge to that). STL coordinates are rounded, so vertices are moved (never further than MOVE_LIMIT_MM or a share of
the smallest thing beside them) onto the surfaces they belong to, larger faces first. Where a
vertex cannot be on every flat face that uses it, the smallest of those faces gives up the
triangles at that vertex and the rest stays whole; a curved face whose corners cannot be met
exactly stays faceted. Planes that are parallel or square to one another within rounding are
first made exactly so, which is what lets a cylinder stand square on both its ends and lie
exactly along the walls beside it. Blends that run into one another are given one radius, so
that a fillet ends on exactly the circle the torus or sphere beside it has there. A torus with
no cylinder on its own axis stands where the fillets that end on it say: the middle of its tube
runs into their axes, and its corners lie on their sides.

A surface drawn with an end on facets, with an ellipse or with a crossing curve, that then cannot
be built is tried again without, as it was drawn before those were possible; then with all of
its outline on the STL's straight edges, so that nothing of it has to be put anywhere exactly.
Where a gap it would state is too large for a short edge beside it, it is cut back from that
vertex. Where the finished solid meets itself, as a surface drawn whole can where it bulges past
its facets into something close by, the vertices there stay where the STL has them, and a surface
drawn whole there gives up its end on facets if it has one; otherwise, and in the last round of
that check at once, it is drawn as before. A patch that cannot be drawn whole at all is drawn as
before: single triangles that stick out are taken off until none is left, then, once, the strips
that run into what cannot be drawn, and where what went wrong was a corner that could not be put
where it belongs, it is cut back from that corner. If the solid cannot be built at all with
surfaces drawn whole, it is the solid built with every patch cut down like that; if not with ends
on facets either, the solid built without them.
"""
from __future__ import annotations

import math
import os
from collections import Counter, defaultdict

import numpy as np
import trimesh

from .rebuild_kernel import merge_faces
from .rebuild_pipes import _support_of, find_pipes
from .rebuild_recognise import Revolved, _fit_circle, cross3, frame
from .rebuild_repair import LeftAlone
from .stopping import checkpoint

MOVE_LIMIT_MM = 0.002           # most a vertex is moved onto its surfaces (the Direct planar limit)
FEATURE_SHARE = 0.1             # a move stays below this share of the smallest thing beside the vertex
MIN_SINGULAR = 1e-3             # planes closer to parallel than this are not intersected to place a vertex
KERNEL_MM = 1e-7                # the kernel's own default tolerance
EXACT_MM = 3e-8                 # a vertex this close to a plane is on it: under a third of the kernel's tolerance, because a
#                                 program that opens the STEP may hold an edge to a third of it (SolidCraft does)
ALIGN_RAD = 1e-4                # planes this close to parallel or square are made exactly so ...
ALIGN_SHIFT_MM = 2e-4           # ... unless that would move the far end of the face by more than this
COPLANAR_MM = 1e-5              # parallel flat regions this close together share one plane
SQUARE_DEG = 0.5                # how square to the axis a flat face must be to end a cylinder or cone
RIM_FIT_MM = 0.005              # how far outline vertices may sit from the arc or line that replaces them
TANGENT_SHARE = 1e-3            # a wall within this share of the radius of touching a cylinder is taken as tangent
AXIS_FIT_MM = 0.02              # how far apart two fitted axes may be and still be one axis
MIN_CLEAR = 6                   # triangles a part of a cylinder or cone must have to be kept when the rest cannot be drawn
MAX_TRIMS = 4                   # how often single triangles that stick out of a patch's outline are trimmed off it
SEAM_FIT_MM = 0.003             # how close to a blend a seam triangle's corners must be to go to the blend
MIN_SLANT = 0.08                # a plane that cuts a cylinder in an ellipse leans at least this far from along its axis (sine)
END_GAP_MM = 0.001              # where a surface ends on facets, their vertices along the end are put this far inside its circle ...
MIN_END_GAP_MM = 1e-4           # ... or less where there is little room, but never less than this
MIN_END_LEAN = 0.05             # the surface, and facets beyond on the far side, lean at least this far out of the plane of such an end (sine)
THIN_END_MM = 1e-4              # an end on one facet edge whose arc bulges less than this past the edge ends on the edge instead
NO_END = 'an end meets neither a flat face square to the axis nor another surface about the same axis'
MAX_CORNER_CUTS = 4             # how often a patch is cut back from a corner that cannot be put where it belongs
STRAY_FIT_MM = 0.002            # a triangle beside a cylinder or cone goes to it when its corners are this close to it
MIN_CROSS = 0.15                # two cylinders share a curve only where they cross at least at this angle (sine)
CURVE_STEP = 0.033              # a crossing curve gets a point every so many mm, times the smaller radius to the power 3/4 ...
CURVE_GAP_MM = 2e-8             # ... and more until the spline through them is this close to both cylinders
SELF_CHECK_ROUNDS = 3           # how often a place where the surface meets itself is given back to the STL and rebuilt
MESH_GAP_SHARE = 0.25           # where a surface ends on the straight edges of what lies beyond, the gap it states at a
#                                 vertex stays below this share of the shortest edge or gap beside it: the kernel's check
#                                 calls an edge too short when the tolerances of its ends cover it
WHOLE_FIT_SHARE = 0.2           # a patch the search for blends named is drawn whole only where its own facets lie within
#                                 this share of the deviation of its surface: a free-form surface named piece by piece as a
#                                 torus or a cylinder passes through the STL's vertices but can bulge past its facets between
#                                 them. What recognition found across a whole patch is trusted, however coarse its facets
CORNER_ON_MM = 1e-10            # a corner this close to a stack's curve through it is on it (as stacks agree on a corner)
MIN_MEET = 0.05                 # two curves through a corner must meet at least at this angle (sine) to fix it between them
MAX_SOLVES = 3                  # how often one corner is put where the curves of the stacks that share it meet
MAX_MESHED = 8                  # corners of one patch whose runs may be drawn on straight edges before all of it is
SHORTER_BY_LENGTH = False       # partly loose draws the run with fewer edges at a corner on straight edges (else the shorter)
TRIM_MESHED = True              # a run with a flat face beyond keeps all but its one edge at such a corner exact
CREASE_DEG = 20.0               # a small flat face that meets all its flat neighbours at least this sharply is kept whole
SPARE = True                    # keep such small flat faces whole (else they give up their triangles at the corner)
SPINDLE = True                  # a torus whose tube is wider than its ring may be drawn, on its outer part
SPINDLE_CLEAR = 0.25            # ... where its patch stays this many tube radii from its axis
SPINDLE_CLEAR_DEG = 10.0        # ... and this far round the tube from where it crosses itself
SPINDLE_MIN_RING = 0.9          # ... and only when its ring is at least this share of its tube (a fillet turning a corner a
                                # little tighter than its own radius; a fatter one strayed 0.12 mm from Magazine_body's STL)
TWO_PI = 2 * math.pi
_CHECK_REUSE = os.environ.get('FLATFACE_CHECK_REUSE') == '1'   # tests: work out every reused result again and compare
_DEBUG_REJECTED = None          # a list to collect curved faces the kernel's check rejects (diagnostics only)
_DEBUG_SPARED = None            # a list to collect the small flat faces spared at a corner (diagnostics only)


class _Flat:
    kind = 'flat'

    def __init__(self, faces, loops, normal, origin, area, group):
        self.faces, self.loops, self.normal, self.origin, self.area, self.group = faces, loops, normal, origin, area, group
        # the vertices at which its outline touches itself: two holes side by side that have one point in common
        corners = [vertex for loop in loops for vertex in loop]
        self.touches = ({vertex for vertex, times in Counter(corners).items() if times > 1}
                        if len(set(corners)) < len(corners) else frozenset())


class _NoBand(Exception):
    """Why a curved patch stays faceted: the reason is for the report, not a fault."""

    def __init__(self, reason, numbers=None, detail=None):
        super().__init__(reason)
        self.numbers, self.detail = numbers, detail


class _Band:
    """A cylinder, cone, torus or sphere patch with an outline of exact arcs and lines."""


# ------------------------------------------------------------------------ the mesh

def _directed(faces):
    """Which triangle has each directed edge. In a closed, consistently wound mesh every one has exactly one."""
    table = {}
    for index, (a, b, c) in enumerate(faces.tolist()):
        table[(a, b)] = index
        table[(b, c)] = index
        table[(c, a)] = index
    return table


def _across(faces, table):
    """For every triangle, the triangle on the other side of each of its edges (edge k runs from corner k)."""
    across = np.empty(faces.shape, dtype=np.int64)
    for index, (a, b, c) in enumerate(faces.tolist()):
        across[index] = (table[(b, a)], table[(c, b)], table[(a, c)])
    return across


def _pieces(ids, across):
    """Split a set of triangles into groups joined across edges."""
    remaining = set(int(face) for face in ids)
    while remaining:
        piece, stack = [], [remaining.pop()]
        while stack:
            face = stack.pop()
            piece.append(face)
            for other in across[face].tolist():
                if other in remaining:
                    remaining.discard(other)
                    stack.append(other)
        yield piece


def _touching_loops(faces, ids, table):
    """Boundary loops of a set of triangles joined across edges, whose outline may touch itself at a vertex.

    Two holes that touch, as the rims of two bores side by side do, share a vertex, and the strict
    tracing of outlines gives such a region up. Here the outline goes on round that vertex through
    the triangles that are not in the set, from the edge it arrives by to the next edge of the
    set: it stays with the hole it was going round. Each loop is then a simple one, and two of
    them have the vertex in common. None when that fails.
    """
    inside = set(int(face) for face in ids)
    edges, leaving = [], defaultdict(list)
    for face in inside:
        a, b, c = (int(vertex) for vertex in faces[face])
        for start, end in ((a, b), (b, c), (c, a)):
            if table.get((end, start)) not in inside:
                edges.append((start, end))
                leaving[start].append(end)
    following = {}
    for start, end in edges:
        if len(leaving[end]) == 1:
            following[(start, end)] = (end, leaving[end][0])
            continue
        face, leave = table.get((end, start)), start       # the triangle beyond the edge: it runs from `end` back to `start`
        for _ in range(len(faces)):
            if face is None:
                return None
            third = next(int(vertex) for vertex in faces[face] if vertex not in (end, leave))
            onward = table.get((end, third))               # round `end`: the next triangle, which runs from `end` on to `third`
            if onward in inside:
                following[(start, end)] = (end, third)
                break
            face, leave = onward, third
        else:
            return None
    loops, seen = [], set()
    for edge in edges:
        if edge in seen:
            continue
        loop, current = [], edge
        while current is not None and current not in seen:
            seen.add(current)
            loop.append(current[0])
            current = following.get(current)
        if current != edge or len(loop) < 3:
            return None
        loops.append(loop)
    return loops


def _more_flat_groups(mesh, groups, table):
    """Flat regions the strict grouping gave up because their outline touches itself at a vertex.

    The same triangles by the same measure: a seed, then every triangle joined to it that lies in
    its plane and faces its way. Only the outline is traced as _touching_loops does.
    """
    from .converter import Options, _loop_area, _region_loops, _Region
    from .noise import Shapes, outline_noise, slack_of

    options = Options()
    normals, vertices, faces = np.asarray(mesh.face_normals), np.asarray(mesh.vertices, dtype=float), np.asarray(mesh.faces)
    areas, centres = np.asarray(mesh.area_faces), np.asarray(mesh.triangles_center)
    beside = [[] for _ in range(len(faces))]
    for one, other in np.asarray(mesh.face_adjacency).tolist():
        beside[one].append(other)
        beside[other].append(one)
    cos_limit = math.cos(math.radians(options.angle_deg))
    tan_limit = math.tan(math.radians(options.angle_deg))
    shapes = Shapes(vertices, faces, adjacency=np.asarray(mesh.face_adjacency))   # as the strict grouping's
    taken = np.zeros(len(faces), dtype=bool)
    for group in groups:
        taken[np.asarray(group.face_ids, dtype=int)] = True
    more = []
    for seed in np.argsort(-areas).tolist():
        if taken[seed]:
            continue
        taken[seed] = True
        slack = slack_of(shapes.turn[seed], tan_limit)     # as in the strict grouping: a sliver grows by distance
        normal, origin = normals[seed], centres[seed]
        members, queue = [seed], [seed]
        while queue:
            for neighbour in beside[queue.pop()]:
                if (not taken[neighbour]
                        and (float(normals[neighbour] @ normal) >= cos_limit
                             or shapes.lies_flat(neighbour, normals[neighbour], normal, tan_limit, slack))
                        and float(np.abs((vertices[faces[neighbour]] - origin) @ normal).max()) <= options.plane_tolerance_mm):
                    taken[neighbour] = True
                    members.append(neighbour)
                    queue.append(neighbour)
        if len(members) < options.min_region_triangles or _region_loops(faces, members):
            continue                                       # too small, or given up for another reason than its outline
        ids = np.asarray(members)
        fitted = (normals[ids] * areas[ids][:, None]).sum(axis=0)
        fitted /= np.linalg.norm(fitted)
        centre = np.average(centres[ids], weights=areas[ids], axis=0)
        distinct = np.unique(faces[ids].ravel())
        residual = float(np.abs((vertices[distinct] - centre) @ fitted).max())
        if residual > options.plane_tolerance_mm:
            continue
        loops = _touching_loops(faces, members, table)
        if not loops:
            continue
        fitted_noise = slack_of(outline_noise(shapes, loops, float(areas[ids].sum()), fitted), tan_limit)
        if float((normals[ids] @ fitted).min()) < cos_limit and not all(
                shapes.lies_flat(int(face), normals[face], fitted, tan_limit, fitted_noise)
                for face in ids[normals[ids] @ fitted < cos_limit]):
            continue
        sizes = [_loop_area(vertices, loop, fitted, centre) for loop in loops]
        outer = int(np.argmax(np.abs(sizes)))
        if sizes[outer] <= 0.0 or any(size >= 0.0 for index, size in enumerate(sizes) if index != outer):
            continue
        more.append(_Region(members, distinct, [loops[outer]] + [loop for index, loop in enumerate(loops) if index != outer],
                            fitted, centre, residual))
    return more


def _ordered_loops(mesh, ids, normal, origin, table=None):
    """Boundary loops of a flat set of triangles, outer loop first, or None when they are not one outline with holes.
    With `table`, an outline that touches itself at a vertex is traced too."""
    from .converter import _loop_area, _region_loops

    loops = _region_loops(mesh.faces, ids)
    if not loops and table is not None:
        loops = _touching_loops(np.asarray(mesh.faces), ids, table)
    if not loops:
        return None
    areas = [_loop_area(mesh.vertices, loop, normal, origin) for loop in loops]
    outer = int(np.argmax(np.abs(areas)))
    if areas[outer] <= 0.0 or any(area >= 0.0 for index, area in enumerate(areas) if index != outer):
        return None
    return [loops[outer]] + [loop for index, loop in enumerate(loops) if index != outer]


def _to_segment(points, start, end):
    """Distance from each point to the segment between start and end."""
    along = end - start
    share = np.clip(np.einsum('ij,ij->i', points - start, along) / np.maximum(np.einsum('ij,ij->i', along, along), 1e-30), 0, 1)
    return np.linalg.norm(points - (start + share[:, None] * along), axis=1)


def _feature_sizes(points, faces, across, owner):
    """For every vertex, the smallest edge or gap beside it that will exist in the solid.

    Edges inside a merged region disappear, so they do not count: a fan of slivers across a
    large flat face says nothing about how much room there is at its rim.
    """
    size = np.full(len(points), np.inf)
    kept = (owner[:, None] < 0) | (owner[across] != owner[:, None])       # which of each triangle's edges survive
    corners = points[faces]
    for corner in range(3):
        here, following, last = faces[:, corner], (corner + 1) % 3, (corner + 2) % 3
        lengths = np.linalg.norm(corners[:, following] - corners[:, corner], axis=1)
        chosen = kept[:, corner]                                          # the edge leaving this corner
        np.minimum.at(size, here[chosen], lengths[chosen])
        np.minimum.at(size, faces[chosen, following], lengths[chosen])
        chosen = kept[:, following]                                       # the edge opposite this corner
        away = _to_segment(corners[chosen, corner], corners[chosen, following], corners[chosen, last])
        np.minimum.at(size, here[chosen], away)
    return size


def _runs(loop, owner, table):
    """Cut a boundary loop where the region on the other side changes.

    Returns a list of (path, other, closed): `path` is the run's vertices in loop order (for a
    closed run the first vertex is not repeated), `other` the region across or -1 for a triangle
    that stays a triangle (each such edge is a run of its own).
    """
    count = len(loop)
    other = [int(owner[table[(loop[(k + 1) % count], loop[k])]]) for k in range(count)]      # across the edge leaving k
    breaks = [k for k in range(count) if other[k] < 0 or other[k - 1] < 0 or other[k] != other[k - 1]]
    if not breaks:
        return [(list(loop), other[0], True)]
    runs = []
    for position, start in enumerate(breaks):
        end = breaks[(position + 1) % len(breaks)]
        length = (end - start) % count or count
        runs.append(([loop[(start + step) % count] for step in range(length + 1)], other[start], False))
    return runs


def _wrapped(angles, closed=False):
    """Steps between consecutive angles, each brought into (-pi, pi]."""
    return np.angle(np.exp(1j * np.diff(np.r_[angles, angles[:1]] if closed else angles)))


# ------------------------------------------------------------------ flat regions

def _regularise(mesh, groups):
    """The plane of every flat group, with directions that are parallel or square within rounding made exactly so.

    Larger faces are trusted first. A face is only turned if that moves none of its own vertices
    by more than ALIGN_SHIFT_MM. Parallel faces within COPLANAR_MM of one another get one plane.
    """
    count = len(groups)
    normals = np.asarray([group.normal for group in groups], dtype=float).reshape(count, 3)
    origins = np.asarray([group.center for group in groups], dtype=float).reshape(count, 3)
    if not count:
        return normals, origins
    areas = np.asarray([mesh.area_faces[np.asarray(group.face_ids, dtype=int)].sum() for group in groups])
    reach = np.asarray([np.linalg.norm(mesh.vertices[group.vertex_ids] - group.center, axis=1).max() for group in groups])
    allowed = np.minimum(ALIGN_RAD, ALIGN_SHIFT_MM / np.maximum(reach, 1e-9))
    principal, family, kept = np.empty((count, 3)), np.empty(count, dtype=int), 0
    for index in np.argsort(-areas):
        normal = normals[index]
        if kept:
            along = principal[:kept] @ normal
            same = np.flatnonzero(np.sqrt(np.maximum(2 * (1 - np.abs(along)), 0.0)) <= allowed[index])
            if len(same):
                first = int(same[0])
                normals[index] = principal[first] * (1.0 if along[first] > 0 else -1.0)
                family[index] = first
                continue
            square = np.flatnonzero(np.abs(along) <= allowed[index])
            if len(square):
                first = principal[square[0]]
                second = next((principal[k] for k in square[1:] if abs(principal[k] @ first) < 0.9), None)
                if second is not None:
                    turned = np.cross(first, second)
                    turned = turned if turned @ normal > 0 else -turned
                else:
                    turned = normal - (normal @ first) * first
                normal = turned / np.linalg.norm(turned)
        principal[kept], normals[index], family[index] = normal, normal, kept
        kept += 1
    offsets = np.einsum('ij,ij->i', principal[family], origins)
    by_family = defaultdict(list)
    for index, member in enumerate(family.tolist()):
        by_family[member].append(index)
    for member, ids in by_family.items():
        if len(ids) < 2:
            continue
        order = np.asarray(ids)[np.argsort(offsets[ids])]
        start = 0
        for position in range(1, len(order) + 1):
            if position == len(order) or offsets[order[position]] - offsets[order[position - 1]] > COPLANAR_MM:
                cluster = order[start:position]
                if len(cluster) > 1:
                    level = offsets[cluster[np.argmax(areas[cluster])]]
                    origins[cluster] += np.outer(level - offsets[cluster], principal[member])
                start = position
    return normals, origins


def _flats(mesh, groups, planes, across, removed, blocked, table=None):
    """The flat regions as they stand: each group less the triangles it gave up, split where that cut it apart.
    With `table`, a piece whose outline touches itself at a vertex is kept as well."""
    flats = []
    areas = mesh.area_faces
    normals, origins = planes
    for number, group in enumerate(groups):
        ids = [face for face in group.face_ids if not blocked[face] and face not in removed[number]]
        if len(ids) == len(group.face_ids):
            flats.append(_Flat(np.asarray(ids, dtype=int), group.loops, normals[number], origins[number],
                               float(areas[ids].sum()), number))
            continue
        for piece in _pieces(ids, across):
            if len(piece) < 2:
                continue
            loops = _ordered_loops(mesh, piece, normals[number], origins[number], table)
            if loops:
                flats.append(_Flat(np.asarray(piece, dtype=int), loops, normals[number], origins[number],
                                   float(areas[piece].sum()), number))
    return flats


def _place(original, flats, users, size, frozen, pinned, memo=None):
    """Move rim vertices onto the planes they belong to, larger faces first.

    `users` maps a vertex to the flat regions with it on their outline. `pinned` vertices already
    have their place (a corner of a cylinder or cone). Returns (points, missed) where `missed`
    lists (flat, vertex) for every vertex that is not on that flat's plane.

    `memo`, a dictionary kept for one drawing, holds what each vertex came to, keyed by everything that decides it:
    its place before the move, whether it is pinned or frozen, its feature size, and the planes of the flat faces on
    it in the order they are taken. A vertex whose key is there again goes where it went then.
    """
    points = original.copy()
    for vertex, position in pinned.items():
        points[vertex] = position
    missed = []
    for vertex, ids in users.items():
        ids = sorted(ids, key=lambda index: -flats[index].area)
        point = points[vertex]
        key = None
        if memo is not None:
            key = (vertex, point.tobytes(), vertex in pinned, bool(frozen[vertex]), float(size[vertex]),
                   tuple((flats[index].normal.tobytes(), flats[index].origin.tobytes()) for index in ids))
            known = memo.get(key)
            if known is not None and not _CHECK_REUSE:
                placed, misses = known
                if placed is not None:
                    points[vertex] = placed
                missed.extend((ids[position], vertex) for position in misses)
                continue
        moved = False
        rows = np.asarray([flats[index].normal for index in ids])
        wanted = np.asarray([flats[index].normal @ (flats[index].origin - point) for index in ids])
        move = np.zeros(3)
        if vertex not in pinned and not frozen[vertex] and np.abs(wanted).max() > 1e-12:
            limit = min(MOVE_LIMIT_MM, FEATURE_SHARE * size[vertex])
            chosen = []
            for row in range(len(ids)):                # larger faces first; one already met is still held to
                if len(chosen) == 3:
                    break
                trial_rows = rows[chosen + [row]]
                if len(chosen) and np.linalg.svd(trial_rows, compute_uv=False)[-1] < MIN_SINGULAR:
                    continue                           # as good as parallel to one already met
                trial = trial_rows.T @ np.linalg.solve(trial_rows @ trial_rows.T, wanted[chosen + [row]])
                if np.linalg.norm(trial) > limit:
                    continue
                chosen.append(row)
                move = trial
            gaps = np.abs(rows @ move - wanted)
            if gaps.max() > EXACT_MM:                  # more planes than fit: share the misfit out if it is that small
                shared = np.linalg.lstsq(rows, wanted, rcond=None)[0]
                if np.linalg.norm(shared) <= limit and np.abs(rows @ shared - wanted).max() <= EXACT_MM:
                    move = shared
            points[vertex] = point + move
            moved = True
        misses = [position for position, gap in enumerate(np.abs(rows @ move - wanted)) if gap > EXACT_MM]
        missed.extend((ids[position], vertex) for position in misses)
        if key is not None:
            entry = (points[vertex].copy() if moved else None, misses)
            if _CHECK_REUSE and key in memo:
                _same_reused(memo[key], entry, 'a vertex place')
            memo[key] = entry
    return points, missed


def _same_reused(kept, fresh, what):
    """FLATFACE_CHECK_REUSE: a reused result must be the one worked out again, bit for bit."""
    if repr(kept) != repr(fresh) or any(
            isinstance(a, np.ndarray) and a.tobytes() != b.tobytes() for a, b in zip(kept, fresh)):
        import sys
        message = f'reused {what} differs from the one worked out again: {kept!r} != {fresh!r}'
        sys.stderr.write('FLATFACE_CHECK_REUSE: ' + message[:2000] + '\n')   # a tier that fails falls back quietly
        raise AssertionError(message)


# ------------------------------------------------------------- cylinders and cones

def _settle_seams(surfaces, mesh, across):
    """Give the triangles on the seam between a cylinder and a blend to the blend.

    Where a fillet runs smoothly into a sphere or a torus, the first row of the blend's triangles
    lies on the cylinder as well, to within rounding, and recognition may have given some of them
    to the cylinder. The seam is then ragged, and neither face can be drawn. A triangle of a
    cylinder with no edge along the cylinder is not one of its strips: it goes to the blend
    beside it, if it lies on that.
    """
    vertices = np.asarray(mesh.vertices, dtype=float)
    owner = np.full(len(mesh.faces), -1)
    for index, (_, _, faces) in enumerate(surfaces):
        owner[faces] = index
    taken = defaultdict(list)
    for index, (kind, surface, faces) in enumerate(surfaces):
        if kind != 'cylinder' or not len(faces):
            continue
        corners = vertices[mesh.faces[faces]]
        edges = corners[:, [1, 2, 0]] - corners
        lengths = np.sqrt(np.einsum('ijk,ijk->ij', edges, edges))
        strips = (np.abs(edges @ (surface.axis / np.linalg.norm(surface.axis))) >= math.cos(math.radians(1.0)) * lengths).any(axis=1)
        for face in faces[~strips].tolist():
            for other in across[face].tolist():
                beside = int(owner[other])
                if (beside >= 0 and beside != index and surfaces[beside][0] in ('sphere', 'torus', 'cone')
                        and float(np.abs(surfaces[beside][1].distance(vertices[mesh.faces[face]])).max()) <= SEAM_FIT_MM):
                    taken[beside].append(face)
                    owner[face] = beside
                    break
    if not taken:
        return surfaces
    moved = np.asarray(sorted(face for faces in taken.values() for face in faces), dtype=int)
    return [(kind, surface, np.union1d(np.setdiff1d(faces, moved), np.asarray(taken.get(index, []), dtype=int)))
            for index, (kind, surface, faces) in enumerate(surfaces)]


def _with_strays(surfaces, found, mesh, across, groups, max_deviation):
    """Give each cylinder and cone the triangles beside it that lie on it but were not counted to it.

    Recognition counts a triangle to a surface when all its corners are on the surface to within a
    few ten-thousandths of a millimetre. Where two patterns of triangles meet on one surface, a row
    of odd triangles can miss that by a hair. It then lies across an otherwise whole face as a row
    of facets, and the face cannot be outlined. And where a surface was found in two goes, a small
    piece of it carries a fit of its own that differs in the fourth decimal.

    A triangle next to a patch goes to that patch when its corners are on the patch's surface as
    closely as a drawn face needs them (STRAY_FIT_MM), it faces the way the patch does, and it stays
    within the deviation of the surface. So does a whole smaller patch of the same kind beside it,
    when all of it lies on the surface like that. Larger patches choose first.

    Returns (the surfaces, what each gained as (kind, surface, triangles)).
    """
    vertices, faces, normals = np.asarray(mesh.vertices, dtype=float), np.asarray(mesh.faces), np.asarray(mesh.face_normals)
    surfaces = list(surfaces)
    holder = np.full(len(faces), -1)                       # which surface has each triangle; -2: not to be had
    for cylinder in found['cylinders']:
        holder[cylinder.faces] = -2                        # the threads too, which are not offered as patches
    holder[np.asarray(found['threaded'], dtype=bool)] = -2
    for group in groups:
        if len(group.face_ids) > 2:
            holder[np.asarray(group.face_ids, dtype=int)] = -2
    for index, (_, _, ids) in enumerate(surfaces):
        holder[ids] = index
    corners = vertices[faces]
    spots = np.concatenate([corners.mean(axis=1)[:, None], (corners + corners[:, [1, 2, 0]]) / 2], axis=1)     # middle, mid-edges
    gathered = []
    for index in sorted(range(len(surfaces)), key=lambda index: -len(surfaces[index][2])):
        kind, surface, ids = surfaces[index]
        if kind not in ('cylinder', 'cone') or not len(ids) or (holder[ids] != index).any():
            continue

        def off(places):
            if kind == 'cone':
                return surface.distance(places)
            offset = places - surface.point
            return np.linalg.norm(offset - np.outer(offset @ surface.axis, surface.axis), axis=1) - surface.radius

        def outward(places):
            if kind == 'cone':
                return surface.normals(places)
            offset = places - surface.point
            level = offset - np.outer(offset @ surface.axis, surface.axis)
            return level / np.maximum(np.linalg.norm(level, axis=1), 1e-12)[:, None]

        near = (np.abs(off(vertices)) <= STRAY_FIT_MM)[faces].all(axis=1)
        near &= (holder == -1) | ((holder >= 0) & (holder != index))
        if not near.any():
            continue
        some = np.flatnonzero(near)
        facing = np.einsum('ij,ij->i', outward(spots[some, 0]), normals[some])
        side = 1.0 if float(np.einsum('ij,ij->i', outward(spots[ids, 0]), normals[ids]).sum()) > 0 else -1.0
        good = (facing * side >= math.cos(math.radians(30.0))) & (
            np.abs(off(spots[some].reshape(-1, 3))).reshape(-1, 4).max(axis=1) <= max_deviation)
        fits = np.zeros(len(faces), dtype=bool)
        fits[some[good]] = True
        mine, added, frontier = set(ids.tolist()), [], ids.tolist()
        while frontier:
            for other in across[frontier.pop()].tolist():
                if other in mine or not fits[other]:
                    continue
                if holder[other] == -1:
                    more = [other]
                else:                                      # a smaller patch of the same kind: all of it, or none
                    beside = surfaces[holder[other]]
                    if beside[0] != kind or len(beside[2]) >= len(ids) or not fits[beside[2]].all():
                        continue
                    more = beside[2].tolist()
                    surfaces[holder[other]] = (beside[0], beside[1], np.empty(0, dtype=int))
                mine.update(more)
                added += more
                frontier += more
        if added:
            holder[added] = index
            surfaces[index] = (kind, surface, np.asarray(sorted(mine), dtype=int))
            gathered.append((kind, surface, np.asarray(sorted(added), dtype=int)))
    return surfaces, gathered


def _candidates(found, across, named=(), mesh=None, blends=True, groups=None, max_deviation=0.1, strays=None):
    """Connected patches of the cylinders, cones, tori and spheres as (kind, surface, triangles), largest first.

    `named` adds what rebuild_blends found among the triangles recognition left unnamed. Without
    `blends`, only cylinders and cones are offered, as before tori and spheres could be drawn.
    With `groups`, the flat regions of the mesh, cylinders and cones take in the stray triangles
    beside them that lie on them; what each gained is added to `strays`.
    """
    surfaces = [('cylinder', cylinder, cylinder.faces) for cylinder in found['cylinders'] if cylinder.thread is None]
    surfaces += [(surface.kind, surface, surface.faces) for surface in found['revolved']
                 if surface.kind in (('cone', 'torus', 'sphere') if blends else ('cone',))]
    taken = np.unique(np.concatenate([faces for _, _, faces in named])) if named else np.empty(0, dtype=int)
    surfaces = [(kind, surface, np.setdiff1d(faces, taken)) for kind, surface, faces in surfaces]
    surfaces += [(kind, surface, faces) for kind, surface, faces in named if kind in ('cylinder', 'cone', 'torus', 'sphere')]
    surfaces = [(kind, surface, np.asarray(faces, dtype=int)) for kind, surface, faces in surfaces]
    if mesh is not None:
        surfaces = _settle_seams(surfaces, mesh, across)
    if mesh is not None and groups is not None:
        surfaces, gathered = _with_strays(surfaces, found, mesh, across, groups, max_deviation)
        if strays is not None:
            strays += gathered
    patches = []
    for kind, surface, faces in surfaces:
        if len(faces):
            patches += [(kind, surface, np.asarray(sorted(piece), dtype=int)) for piece in _pieces(faces, across) if len(piece) >= 2]
    patches.sort(key=lambda item: -len(item[2]))
    return patches


def _direction_rank(axis):
    """A fixed order on directions, whichever way they point.

    A sphere is drawn about the axis of one of the surfaces that run into it, and the others then
    end where it has put its corners. Choosing by one order for the whole part means no choice
    ever waits on another.
    """
    axis = np.asarray(axis, dtype=float) / np.linalg.norm(axis)
    lead = next((value for value in axis if abs(value) > 1e-6), 1.0)
    return tuple(np.round(axis * (1.0 if lead > 0 else -1.0), 5).tolist())


def _sphere_axes(live, candidates, owner, across, flats):
    """Give each sphere patch the axis it is drawn about.

    That is the axis of a cylinder, cone or torus beside it that passes through its centre: the
    circle they share is then a circle about the axis for both. Failing that, it is the normal
    of the largest flat face beside it.
    """
    count = len(flats)
    for number in live:
        kind, surface, ids = candidates[number]
        if kind != 'sphere':
            continue
        centre = np.asarray(surface.point, dtype=float)
        regions = np.unique(owner[across[ids]])
        through = []
        for region in regions[regions >= count].tolist():
            other = live[region - count]
            if other == number or candidates[other][0] == 'sphere':
                continue
            beside = candidates[other][1]
            apart = centre - np.asarray(beside.point, dtype=float)
            if float(np.linalg.norm(apart - (apart @ beside.axis) * beside.axis)) <= AXIS_FIT_MM:
                through.append(beside.axis / np.linalg.norm(beside.axis))
        if through:
            axis = min(through, key=_direction_rank)
        else:
            beside = [flats[region] for region in regions[(regions >= 0) & (regions < count)].tolist()]
            if not beside:
                continue
            axis = max(beside, key=lambda flat: flat.area).normal
        candidates[number] = (kind, Revolved('sphere', axis, centre, surface.numbers), ids)


def _cut_at_poles(pieces, original, surface, first, second, flats):
    """Cut the runs of a sphere's outline where they pass over one of its poles.

    A run along a flat face that holds the axis goes up one side of the sphere and down the
    other. Each half is an arc at one angle about the axis, and they meet at the pole. Returns
    (path, other, closed, whole, pole, apex): `whole` is the uncut run, `pole` says which end of
    the half is at the pole, and `apex` that the mesh has no vertex there, so that one is made.
    """
    out = []
    for path, other, closed in pieces:
        halves = None
        if not closed and len(path) >= 3:
            offset = original[path] - surface.point
            away = np.hypot(offset @ first, offset @ second)
            inside = [index for index in range(1, len(path) - 1) if away[index] <= RIM_FIT_MM]
            if len(inside) == 1:
                halves = (path[:inside[0] + 1], path[inside[0]:], False)
            elif not inside and 0 <= other < len(flats):
                normal = flats[other].normal
                if (abs(normal @ surface.axis) <= math.sin(math.radians(SQUARE_DEG))
                        and abs(normal @ (flats[other].origin - surface.point)) <= RIM_FIT_MM):
                    side = offset @ np.cross(surface.axis, normal)             # which side of the axis, within the flat face
                    flips = [index for index in range(len(path) - 1) if side[index] * side[index + 1] < 0]
                    if len(flips) == 1:
                        halves = (path[:flips[0] + 1], path[flips[0] + 1:], True)
        if halves is None:
            out.append((path, other, closed, None, None, False))
        else:
            out.append((halves[0], other, False, path, 'end', halves[2]))
            out.append((halves[1], other, False, path, 'start', halves[2]))
    return out


def _same_axis(one, other):
    """Whether two surfaces of revolution stand on one axis, as closely as their fits can tell."""
    if abs(one.axis @ other.axis) < math.cos(math.radians(SQUARE_DEG)):
        return False
    apart = np.asarray(other.point, dtype=float) - np.asarray(one.point, dtype=float)
    return float(np.linalg.norm(apart - (apart @ one.axis) * one.axis)) <= AXIS_FIT_MM


def _crosses(one, other, places):
    """Whether these places lie where two cylinders about different axes cross each other at a clear angle.

    They then share the curve in which they cross. Where two cylinders only touch, as a fillet
    touches the surface it runs out on, there is no such curve to draw.
    """
    if abs(float(one.axis @ other.axis)) >= math.cos(math.radians(SQUARE_DEG)):
        return False                                       # they run the same way: what they share is straight lines
    normals = []
    for surface in (one, other):
        offset = places - surface.point
        level = offset - np.outer(offset @ surface.axis, surface.axis)
        reach = np.linalg.norm(level, axis=1)
        if float(np.abs(reach - surface.radius).max()) > RIM_FIT_MM:
            return False
        normals.append(level / reach[:, None])
    return float(np.linalg.norm(np.cross(normals[0], normals[1]), axis=1).min()) >= MIN_CROSS


def _pierced(spot, way, across, near):
    """Where the line through `spot` along `way` goes through a cylinder, given as (axis, a point on it, radius):
    the place nearest to `near`. Where the line only touches the cylinder, that place. None when it misses."""
    their_axis, their_origin, their_radius = across[:3]
    offset = spot - their_origin
    level = offset - (offset @ their_axis) * their_axis
    slope = way - (way @ their_axis) * their_axis
    a, b, c = float(slope @ slope), 2 * float(level @ slope), float(level @ level) - their_radius ** 2
    if a < 1e-12:
        return None
    inside = b * b - 4 * a * c
    if inside < 0:
        if math.sqrt(max(c + their_radius ** 2 - b * b / (4 * a), 0.0)) - their_radius > 1e-9:
            return None
        inside = 0.0
    places = [spot + (-b + sign * math.sqrt(inside)) / (2 * a) * way for sign in (1.0, -1.0)]
    return min(places, key=lambda place: float(np.linalg.norm(place - near)))


def _mitre_plane(axis, point, other_axis, other_point, places):
    """The plane in which two cylinders of one radius meet when their axes cross: (normal, level, gap, off).

    Such cylinders cross in two ellipses, one in each of the planes that halve the angle between the
    axes. The plane returned is the one the given places lie nearest to; `off` is how far they are
    from it at most, and `gap` how far the axes are from crossing. None when the axes run almost
    the same way.
    """
    axis, other_axis = axis / np.linalg.norm(axis), other_axis / np.linalg.norm(other_axis)
    lean = float(axis @ other_axis)
    if 1 - lean * lean < MIN_SLANT * MIN_SLANT:
        return None
    point, other_point = np.asarray(point, dtype=float), np.asarray(other_point, dtype=float)
    apart = other_point - point
    mine = point + (apart @ axis - lean * (apart @ other_axis)) / (1 - lean * lean) * axis       # nearest to the other axis
    theirs = other_point + (lean * (apart @ axis) - apart @ other_axis) / (1 - lean * lean) * other_axis
    middle = (mine + theirs) / 2                           # one point for both cylinders, whichever is asked first
    best = None
    for sign in (1.0, -1.0):
        normal = axis + sign * other_axis
        normal = normal / np.linalg.norm(normal)
        off = float(np.abs((places - middle) @ normal).max())
        if best is None or off < best[1]:
            best = (normal, off)
    return best[0], float(best[0] @ middle), float(np.linalg.norm(mine - theirs)), best[1]


def _cut_at_corners(piece, original, surface, kind, first, second, flats, plain):
    """Cut a run of an outline where it turns from going round the axis to going along the surface.

    A run is one stretch of the outline with one face beyond it. Beyond a surface that ends on
    facets that face may be a strip of two triangles that reaches round a corner of the patch:
    the run is then neither an arc nor a line, but each of its parts is. Returns the parts in
    order; the run itself when it is an arc or a line as it stands, or may be an ellipse.
    """
    path, other, closed, whole, pole, apex = piece
    if closed or len(path) < 3 or not 0 <= other < len(flats):
        return [piece]
    offset = original[path] - surface.point
    height = offset @ surface.axis
    away = np.hypot(offset @ first, offset @ second)
    steps = _wrapped(np.arctan2(offset @ second, offset @ first))
    arc, stray = float(away.mean()) * abs(float(steps.sum())), float(away.mean()) * float(np.abs(np.cumsum(steps)).max())
    long = float(np.ptp(height)) if kind == 'cylinder' else max(float(np.ptp(height)), float(np.ptp(away)))
    if long <= RIM_FIT_MM or stray <= RIM_FIT_MM:          # an arc, a line, or too short to tell
        return [piece]
    if kind == 'cylinder' and not plain and abs(flats[other].normal @ surface.axis) >= MIN_SLANT:
        return [piece]                                     # a flat face that cuts the cylinder at a slant
    climbs = np.abs(np.diff(height)) if kind == 'cylinder' else np.maximum(np.abs(np.diff(height)), np.abs(np.diff(away)))
    rounds = np.abs(steps) * (away[:-1] + away[1:]) / 2
    ways = ['both' if climb > RIM_FIT_MM and round_ > RIM_FIT_MM else 'along' if climb > RIM_FIT_MM
            else 'round' if round_ > RIM_FIT_MM else None for climb, round_ in zip(climbs.tolist(), rounds.tolist())]
    cuts, way = [0], None
    for index, here in enumerate(ways):
        if here is None:                                   # too short to say: it goes with what it follows
            continue
        if way is not None and (here != way or here == 'both'):
            cuts.append(index)
        way = here
    if len(cuts) == 1:
        return [piece]
    cuts.append(len(path) - 1)
    return [(path[start:end + 1], other, False, whole, pole, apex) for start, end in zip(cuts, cuts[1:])]


def _cut_at_bends(piece, original, surface, first, second, others, count):
    """Cut a run between two cylinders that stand side by side where it stops being a straight line along them.

    Two cylinders that touch along a line share that line, exactly. Where the line runs on into a blend, the
    last vertices of the run already bend away with the blend, and the run as a whole is no line: its straight
    part is cut off and drawn as a line, and only the rest is drawn on straight edges. Returns the parts in order.
    """
    path, other, closed, whole, pole, apex = piece
    if closed or len(path) < 3 or other < count:
        return [piece]
    beside = others[other - count]
    if beside[0] != 'cylinder' or abs(float(beside[1].axis @ surface.axis)) < math.cos(math.radians(SQUARE_DEG)):
        return [piece]
    offset = original[path] - surface.point
    height = offset @ surface.axis
    turns = np.arctan2(offset @ second, offset @ first)
    away = float(np.hypot(offset @ first, offset @ second).mean())

    def straight(low, high):                               # vertices low..high lie on one line along the surface
        steps = np.cumsum(_wrapped(turns[low:high + 1]))
        return (abs(float(height[high] - height[low])) > RIM_FIT_MM
                and away * (float(np.abs(steps).max()) if len(steps) else 0.0) <= RIM_FIT_MM)

    last = len(path) - 1
    if straight(0, last):
        return [piece]
    head = max((end for end in range(1, last) if straight(0, end)), default=None)
    tail = min((start for start in range(1, last) if straight(start, last)), default=None)
    cuts = [0] + ([head] if head is not None else []) + ([tail] if tail is not None and (head is None or tail > head) else []) + [last]
    if len(cuts) == 2:
        return [piece]
    return [(path[start:end + 1], other, False, whole, pole, apex) for start, end in zip(cuts, cuts[1:])]


def _end_is_clear(path, closed, what, mesh, table, original, surface, first, second):
    """Whether a thin flat face can close the gap along a run that ends on facets.

    That face lies in the plane of the circle the run is drawn as, between the circle and the
    facets' own edges. It needs room there. The surface must leave that plane at an angle: where
    a rounded rim comes up level with the face round it, vertices put aside along the end would
    still lie on the rim. And no facet beyond may lie in that plane on the far side of the circle,
    where the thin face would lie on top of it.
    """
    normals, faces = np.asarray(mesh.face_normals), np.asarray(mesh.faces)
    offset = original[path] - surface.point
    height = offset @ surface.axis
    level = offset - np.outer(height, surface.axis)
    away = np.linalg.norm(level, axis=1)
    if what == 'arc':                                      # a circle about the axis, in a plane square to it
        about, reach = surface.axis / np.linalg.norm(surface.axis), away
    else:                                                  # the round of a torus's tube, in a plane that holds the axis
        outward = level.sum(axis=0)
        outward /= np.linalg.norm(outward)
        about = np.cross(surface.axis / np.linalg.norm(surface.axis), outward)
        middle = surface.point + float(surface.numbers[0]) * outward      # the middle of the tube, in that plane
        reach = np.linalg.norm(original[path] - middle, axis=1)
    count = len(path)
    for index in range(count if closed else count - 1):
        start, end = path[index], path[(index + 1) % count]
        if what == 'arc' and 1 - float(normals[table[(start, end)]] @ about) ** 2 < MIN_END_LEAN ** 2:
            return False
        beyond = table[(end, start)]
        if 1 - float(normals[beyond] @ about) ** 2 < MIN_END_LEAN ** 2:
            third = next(int(vertex) for vertex in faces[beyond] if vertex not in (start, end))
            far = original[third] - (surface.point if what == 'arc' else middle)
            if what == 'arc':
                far = far - (far @ about) * about
            if float(np.linalg.norm(far)) > (reach[index] + reach[(index + 1) % count]) / 2:
                return False
    return True


def _joined_ends(mine, total, original, surface, kind, mesh=False):
    """Join the runs of one outline that end on facets into one run for every stretch of them.

    `mine` holds the runs of one outline that can be drawn, in order, and `total` says how many
    pieces the outline has. Edge by edge the facets beyond are different faces, but the circle
    the surface ends in is one. Returns (runs, stretches that are not on one circle after all).
    With `mesh`, such a stretch ends on the facets' own edges instead, and none is returned.
    """
    if total == 1 or not any(run['facets'] for run in mine):
        return mine, []

    def follows(index):
        return (mine[index]['facets'] and mine[index - 1]['facets'] and mine[index]['kind'] == mine[index - 1]['kind']
                and mine[index]['piece'] == (mine[index - 1]['piece'] + 1) % total)

    start = next((index for index in range(len(mine)) if not follows(index)), None)
    if start is None:                                      # facets all the way round
        groups = [mine]
    else:
        mine = mine[start:] + mine[:start]
        groups = []
        for index, run in enumerate(mine):
            if index and follows(index):
                groups[-1].append(run)
            else:
                groups.append([run])
    first, second = frame(surface.axis)
    joined, uneven = [], []
    for group in groups:
        if not group[0]['facets']:
            joined += group
            continue
        whole = start is None
        path = [vertex for run in group for vertex in run['path'][:-1]] + ([] if whole else [group[-1]['path'][-1]])
        offset = original[path] - surface.point
        height = offset @ surface.axis
        away = np.hypot(offset @ first, offset @ second)
        if group[0]['kind'] == 'arc':                      # one circle about the axis
            even = float(np.ptp(height)) <= RIM_FIT_MM and (kind == 'cylinder' or float(np.ptp(away)) <= RIM_FIT_MM)
        else:                                              # once round the tube, at one angle about the axis
            steps = _wrapped(np.arctan2(offset @ second, offset @ first))
            even = not whole and float(away.mean()) * float(np.abs(np.cumsum(steps)).max()) <= RIM_FIT_MM
        if not even:
            if mesh:
                joined += [{**run, 'kind': 'mesh', 'other': run['beyond'], 'facets': False, 'cross': False} for run in group]
            else:
                uneven += [run['path'] for run in group]
            continue
        joined.append({**group[0], 'path': path, 'other': -1, 'closed': whole})
    return joined, uneven


def _outline(candidate, mesh, original, owner, flats, table, others, plain=False, ends=True, curves=True, whole=False,
             loose=False, meshed=None, thin=True):
    """The outline of one patch as runs that are arcs about its axis or lines along its surface.

    `others` lists the candidates that own the regions numbered beyond the flat faces. A line along
    a torus goes round its tube: it is drawn as an arc, and it can be shared with a flat face that
    holds the axis or with a cylinder that ends there (a fillet running into the torus). Such a run
    is marked `cross`: the two surfaces that share it stand on different axes.

    A run of a cylinder may also be an ellipse: where a flat face cuts it at a slant, and where a
    cylinder of its own radius meets it in a mitre. And, with `curves`, it may be the curve in
    which a cylinder about another axis crosses it. With `plain`, such runs are not looked for.

    With `ends`, a cylinder or cone may end where facets go on: the run is an arc all the same,
    marked `facets`, and a thin flat face will close the gap between it and the facets' edges.

    With `whole`, the patch is drawn whole: a stretch that cannot be drawn exactly is a run of kind
    'mesh'. It is drawn as the straight edges of whatever lies beyond it (facets, a flat face, or a
    surface that draws its side of the stretch the same way), and each of those edges states how far
    it lies off this surface. With `loose`, the whole outline is drawn like that; with `meshed`, which
    maps vertices (corners that could not be put where they belong) to 1 or 2, the shorter of the runs
    that end at such a vertex (1) or every run through it (2), and a run that passes it in between, and
    the rest stays exact. With `thin`, a one-edge end on facets that bulges next to nothing
    past the facet's edge ends on that edge (such runs are marked 'thin').
    """
    from .converter import _region_loops

    checkpoint()

    kind, surface, ids = candidate
    loops = _region_loops(mesh.faces, ids.tolist())
    if not loops:
        raise _NoBand('its outline is not a set of simple loops')
    if kind == 'pipe':
        return _pipe_outline(candidate, loops, owner, flats, table, others, whole, loose)

    def on_edges(path, beyond, closed, piece):
        return {'loop': loop_index, 'path': path, 'other': beyond, 'beyond': beyond, 'closed': closed, 'kind': 'mesh',
                'cross': False, 'pole': None, 'whole': None, 'apex': False, 'facets': False, 'piece': piece}

    axis = surface.axis
    first, second = frame(axis)
    count = len(flats)
    runs, spoiled, reason = [], [], None
    for loop_index, loop in enumerate(loops):
        pieces = _runs(loop, owner, table)
        pieces = (_cut_at_poles(pieces, original, surface, first, second, flats) if kind == 'sphere'
                  else [(path, other, closed, None, None, False) for path, other, closed in pieces])
        stretches, origins = list(pieces), list(range(len(pieces)))     # each piece, and the stretch it was cut from
        if ends and kind != 'sphere' and not loose:
            cut_up = [(part, index) for index, piece in enumerate(pieces)
                      for part in _cut_at_corners(piece, original, surface, kind, first, second, flats, plain)]
            pieces, origins = [part for part, _ in cut_up], [index for _, index in cut_up]
        if whole and kind == 'cylinder' and not loose:
            cut_up = [(part, origin) for piece, origin in zip(pieces, origins)
                      for part in _cut_at_bends(piece, original, surface, first, second, others, count)]
            pieces, origins = [part for part, _ in cut_up], [origin for _, origin in cut_up]
        begin = len(runs)
        drawn_on_edges = set()                         # pieces drawn on straight edges because of a corner in `meshed`
        if whole and meshed:
            ending = defaultdict(list)                 # a meshed corner -> the pieces that end there, as (length, edges, piece)
            passing, ends_at = set(), defaultdict(set)
            for index, (path, _, closed, _, pole, _) in enumerate(pieces):
                if pole is not None:
                    continue
                for vertex in (path if closed else path[1:-1]):
                    if vertex in meshed:
                        drawn_on_edges.add(index)      # it passes the corner in between: all of it
                        passing.add(index)
                for vertex in (() if closed else {path[0], path[-1]}):
                    if vertex in meshed:
                        length = float(np.linalg.norm(np.diff(original[path], axis=0), axis=1).sum())
                        ending[vertex].append((length, len(path) - 1, index) if SHORTER_BY_LENGTH
                                              else (len(path) - 1, length, index))
            for vertex, items in ending.items():
                chosen = [index for _, _, index in items] if meshed[vertex] >= 2 else [min(items)[2]] if items else []
                drawn_on_edges.update(chosen)          # at 1 the shorter run (the corner then lies on the longer one's
                for index in chosen:                   # curve), at 2 every run there
                    ends_at[index].add(vertex)
            if TRIM_MESHED:
                # Such a run with a flat face beyond keeps all of it exact but its one edge at that corner: the flat face
                # takes the pieces of what it shares with this surface in order (see 'shared' below).
                kept, kept_origins, drawn = [], [], set()
                for index, (piece, origin) in enumerate(zip(pieces, origins)):
                    path, other, closed, whole_run, pole, apex = piece
                    cut_start = path[0] in ends_at.get(index, ())
                    cut_end = path[-1] in ends_at.get(index, ())
                    low, high = (1 if cut_start else 0), (len(path) - 2 if cut_end else len(path) - 1)
                    if (index in ends_at and index not in passing and not closed and 0 <= other < count
                            and pole is None and whole_run is None and high - low >= 2):
                        if cut_start:
                            drawn.add(len(kept))
                            kept.append((path[:2], other, False, None, None, False))
                            kept_origins.append(origin)
                        kept.append((path[low:high + 1], other, False, None, None, False))
                        kept_origins.append(origin)
                        if cut_end:
                            drawn.add(len(kept))
                            kept.append((path[-2:], other, False, None, None, False))
                            kept_origins.append(origin)
                        continue
                    if index in drawn_on_edges:
                        drawn.add(len(kept))
                    kept.append(piece)
                    kept_origins.append(origin)
                pieces, origins, drawn_on_edges = kept, kept_origins, drawn
        for piece, (path, other, closed, whole_run, pole, apex) in enumerate(pieces):
            beyond = other                                     # the region across, whatever the run turns out to be
            if loose:
                if pole is not None:
                    raise _NoBand('its outline passes over a pole, which is not drawn on straight edges yet')
                runs.append({**on_edges(path, beyond, closed, piece), 'origin': origins[piece]})
                continue
            if piece in drawn_on_edges:
                runs.append({**on_edges(path, beyond, closed, piece), 'origin': origins[piece]})
                continue
            offset = original[path] - surface.point
            height = offset @ axis
            away = np.hypot(offset @ first, offset @ second)
            turns = np.arctan2(offset @ second, offset @ first)
            if kind == 'sphere' and not closed and pole is None and (away[0] <= RIM_FIT_MM) != (away[-1] <= RIM_FIT_MM):
                pole = 'start' if away[0] <= RIM_FIT_MM else 'end'
            if pole and not apex:                              # at a pole the angle about the axis says nothing
                turns = turns[1:] if pole == 'start' else turns[:-1]
            steps = _wrapped(turns, closed)
            arc = float(away.mean()) * abs(float(steps.sum()))
            stray = float(away.mean()) * (float(np.abs(np.cumsum(steps)).max()) if len(steps) else 0.0)
            rise = float(height.max() - height.min())
            long = rise if kind == 'cylinder' else max(rise, float(away.max() - away.min()))
            flat = flats[other] if 0 <= other < count else None
            beside = others[other - count] if other >= count else None
            if arc > RIM_FIT_MM and long <= RIM_FIT_MM:
                what = 'arc'
            elif long > RIM_FIT_MM and stray <= RIM_FIT_MM:
                what = 'line'
            elif arc <= RIM_FIT_MM and long <= RIM_FIT_MM:      # too short to tell by itself
                what = 'arc' if flat is not None and abs(flat.normal @ axis) > 0.5 else 'line'
            else:
                what = None
                wrong = 'part of its outline is neither an arc about the axis nor a line along the surface'
            cross, wrong = False, (wrong if what is None else None)
            if (beside is not None and beside[0] == 'pipe' and kind == 'cylinder' and not closed and whole
                    and _support_of(beside[1], surface) is not None):
                what, wrong = 'spring', None           # where a rolling-ball fillet touches it: an exact curve on both
            elif (beside is not None and beside[0] == 'pipe' and kind == 'cylinder' and not closed and whole
                  and id(surface) in getattr(beside[1], 'continuation_ids', ())):
                what, wrong = 'section', None          # a straight fillet that a rolling-ball fillet continues: one arc
            # One edge at one height, with two triangles in one plane beyond it: a strip of something faceted that
            # goes on from the end of this surface, not a face that cuts it. The end is closed there as on facets.
            strip = ends and what == 'arc' and flat is not None and len(path) == 2 and len(flat.faces) <= 2
            if kind == 'cylinder' and not plain and not strip and what not in ('spring', 'section') and (what is None or (what == 'arc' and flat is not None and abs(
                    flat.normal @ axis) < math.cos(math.radians(SQUARE_DEG)))):
                # A flat face that cuts the cylinder at a slant, or a cylinder of its own radius that meets it in a
                # mitre: either way the run lies in one plane, and a plane cuts a cylinder in an ellipse.
                if flat is not None:
                    slanted = abs(flat.normal @ axis) >= MIN_SLANT
                else:
                    slanted = False
                    if (beside is not None and beside[0] == 'cylinder' and not closed
                            and abs(beside[1].radius - surface.radius) <= RIM_FIT_MM):
                        mitre = _mitre_plane(axis, surface.point, beside[1].axis, beside[1].point, original[path])
                        slanted = mitre is not None and mitre[2] <= AXIS_FIT_MM and mitre[3] <= AXIS_FIT_MM
                if slanted:
                    what, wrong = 'ellipse', None
            if (kind == 'cylinder' and curves and not plain and what not in ('ellipse', 'spring', 'section') and beside is not None and beside[0] == 'cylinder'
                    and _crosses(surface, beside[1], original[path])):
                # A cylinder about another axis that this one crosses at a clear angle: a hole drilled into a bore, a
                # rounded corner that runs up into a channel. The two share the curve in which they cross.
                what, wrong = 'curve', None
            facets, parts = False, None
            if what == 'arc':
                if beside is None:
                    if flat is None or abs(flat.normal @ axis) < math.cos(math.radians(SQUARE_DEG)):
                        if ends and kind != 'sphere':
                            facets = True                  # the STL's facets go on beyond it: it ends in its circle all the same
                        else:
                            wrong = NO_END
                    elif flat.touches:
                        # Where the flat face touches itself, two holes in it have one point in common. An arc that
                        # passed that point would touch the arc round the other hole with no corner there: the
                        # surface gives up the strips that run into it, and both arcs stop short of it.
                        inner = range(len(path)) if closed else range(1, len(path) - 1)
                        parts = [[path[index - 1], path[index], path[(index + 1) % len(path)]]
                                 for index in inner if path[index] in flat.touches]
                        if parts:
                            wrong = 'an end passes a point where two holes in the flat face beside it touch'
                elif not _same_axis(surface, beside[1]):
                    if kind != 'cylinder' or beside[0] not in ('torus', 'sphere'):
                        wrong = 'an end meets a surface about another axis'
                    cross = True                           # a fillet that runs into a torus or a sphere ends on its round side
            elif what == 'line' and kind in ('torus', 'sphere'):
                if beside is not None:
                    if beside[0] != 'cylinder' or _same_axis(surface, beside[1]):
                        wrong = 'a round side of it meets a surface that does not end there'
                    cross = True
                elif other < 0 or abs(flat.normal @ axis) > math.sin(math.radians(SQUARE_DEG)) or abs(
                        flat.normal @ (flat.origin - surface.point)) > RIM_FIT_MM:
                    # facets, or a flat face that does not hold the axis: the round of the tube ends there all the same
                    if ends and kind == 'torus' and pole is None:
                        facets = True
                    elif other < 0:
                        wrong = 'a round side of it meets facets'
            elif what == 'line' and beside is not None and kind != 'cylinder':
                wrong = 'it meets another curved surface along a line'
            elif (what == 'line' and kind == 'cylinder' and ends and flat is not None
                  and abs(flat.normal @ axis) >= math.sin(math.radians(SQUARE_DEG))):
                other = -1                                 # a flat face that leans: no wall along the side, it is as facets there
            barred = facets and not _end_is_clear(path, closed, what, mesh, table, original, surface, first, second)
            if barred:                                     # the thin face that would close it would lie on what is there
                facets, wrong = False, (NO_END if what == 'arc' else 'a round side of it meets facets')
            thinned = False
            if facets and whole and thin and not closed and len(path) == 2:
                # One facet edge from corner to corner, and no vertex between to put aside: the thin face that closes the
                # end would lie between the arc and that edge, as wide as the arc bulges past it. Where that is next to
                # nothing, the two edges as good as lie on each other, which a strict kernel calls coincident edges. The
                # surface ends on the facet's edge instead, stating that bulge as its gap.
                bend = float(surface.numbers[-1]) if what == 'line' and kind in ('torus', 'sphere') else float(away.mean())
                chord = float(np.linalg.norm(original[path[1]] - original[path[0]]))
                if bend - math.sqrt(max(bend * bend - chord * chord / 4, 0.0)) < THIN_END_MM:
                    facets, wrong, thinned = False, 'the thin face closing an end would be next to nothing wide', True
            if wrong and whole and pole is None:
                # Drawn whole all the same: this stretch ends on the straight edges of whatever lies beyond.
                runs.append({**on_edges(path, beyond, closed, piece), 'origin': origins[piece], 'thin': thinned})
                continue
            if wrong and (kind == 'sphere' or (kind == 'torus' and not ends)):
                raise _NoBand(wrong)                       # a torus that may end on facets may also keep what is clear of this
            if pole and what != 'line':
                raise _NoBand('its outline passes over a pole in a way that is not drawn yet')
            if wrong:
                reason = reason or wrong
                teeth = [path] if (what is None or barred) and len(path) == 2 else []
                if what is None and ends and kind != 'sphere' and beside is None and not closed and len(path) > 2:
                    # Facets or a flat face beyond, and a surface that may end on facets: every edge of the run that
                    # goes neither round the axis nor along the surface has a triangle behind it that sticks out.
                    climbs = np.abs(np.diff(height)) if kind == 'cylinder' else np.maximum(np.abs(np.diff(height)),
                                                                                           np.abs(np.diff(away)))
                    rounds = np.abs(_wrapped(turns)) * (away[:-1] + away[1:]) / 2
                    teeth = [path[index:index + 2] for index in np.flatnonzero((climbs > RIM_FIT_MM) & (rounds > RIM_FIT_MM))]
                spoiled += [(part, []) for part in parts] if parts else [(path, teeth)]
            else:
                runs.append({'loop': loop_index, 'path': path, 'other': -1 if facets else other, 'beyond': beyond,
                             'closed': closed, 'kind': what, 'cross': cross, 'pole': pole, 'whole': whole_run, 'apex': apex,
                             'facets': facets, 'piece': piece, 'origin': origins[piece]})
        if len(stretches) < len(pieces):
            # A flat face draws all of what it shares with this surface as one stretch: where that stretch was cut into
            # pieces, each piece says so, and the solid gives the flat face their edges, exact or straight, in order.
            mine = runs[begin:]
            for run in mine:
                stretch = stretches[run.get('origin', -1)] if 0 <= run.get('origin', -1) < len(stretches) else None
                if (stretch is not None and 0 <= stretch[1] < count and not stretch[2]
                        and sum(other.get('origin') == run['origin'] for other in mine) > 1):
                    if run.get('whole') is None:
                        run['shared'] = tuple(int(vertex) for vertex in stretch[0])
        runs[begin:], uneven = _joined_ends(runs[begin:], len(pieces), original, surface, kind, whole)
        if uneven:
            reason = reason or NO_END
            spoiled += [(path, []) for path in uneven]
        if kind == 'sphere':                               # start each outline at a circle, so that no pole lies at its seam
            mine = runs[begin:]
            start = next((index for index, run in enumerate(mine) if run['kind'] == 'arc'), 0)
            runs[begin:] = mine[start:] + mine[:start]
    if spoiled:                                            # a cylinder, cone or torus may keep what is clear of these
        raise _NoBand(reason, detail={'spoiled': [path for path, _ in spoiled],
                                      'teeth': [tooth for _, teeth in spoiled for tooth in teeth]})
    return runs


def _surface_key(surface):
    """What an outline reads of a surface, as plain values: its kind, axis, point, radius and numbers."""
    return (type(surface).__name__, getattr(surface, 'kind', None),
            np.asarray(surface.axis, dtype=float).tobytes(), np.asarray(surface.point, dtype=float).tobytes(),
            getattr(surface, 'radius', None), tuple(getattr(surface, 'numbers', ()) or ()))


def _outline_key(memo, candidate, mesh, owner, flats, table, others, switches):
    """The key _outline_reused keeps an outline under, and the regions' numbers now: (key, slots, numbers), or None
    where an outline is not kept (a rolling-ball fillet or a patch beside one, an outline that is not a set of simple
    loops)."""
    from .converter import _region_loops

    kind, surface, ids = candidate
    if kind == 'pipe':
        return None
    loops_of = memo.setdefault('loops', {})
    triangles = (ids.dtype.str, ids.shape, ids.tobytes())
    if triangles not in loops_of:
        loops_of[triangles] = _region_loops(mesh.faces, ids.tolist())
    loops = loops_of[triangles]
    if not loops:
        return None
    count, slots, regions, rows = len(flats), {}, [], []
    for loop in loops:
        size, row = len(loop), []
        for k in range(size):
            region = int(owner[table[(loop[(k + 1) % size], loop[k])]])
            if region < 0:
                row.append(-1)
                continue
            slot = slots.get(region)
            if slot is None:
                if region < count:
                    flat = flats[region]
                    what = ('flat', flat.normal.tobytes(), flat.origin.tobytes(), len(flat.faces), tuple(sorted(flat.touches)))
                else:
                    beside_kind, beside_surface, _ = others[region - count]
                    if beside_kind == 'pipe':
                        return None
                    what = ('curved', beside_kind, _surface_key(beside_surface))
                slot = slots[region] = len(regions)
                regions.append(what)
            row.append(slot)
        rows.append(tuple(row))
    plain, ends, curves, whole, loose, meshed, thin = switches
    key = (kind, _surface_key(surface), triangles, plain, ends, curves, whole, loose,
           tuple(sorted(meshed.items())) if meshed else (), thin, tuple(rows), tuple(regions))
    numbers = [None] * len(regions)                   # slot -> the region's number now
    for region, slot in slots.items():
        numbers[slot] = region
    return key, slots, numbers


def _outline_reused(memo, candidate, mesh, original, owner, flats, table, others, *switches):
    """_outline, kept for one drawing: an outline is worked out again only when something it reads has changed.

    An outline reads the patch (its kind, surface and triangles), the switches it is drawn with, and across each edge
    of its outline the region there: facets, a flat face (its plane, how many triangles it has, where its outline
    touches itself) or a curved patch (its kind and surface). The key holds those by what they are, not by their
    numbers, which change whenever a patch numbered before them is cut or dropped: the outline kept is given the
    numbers the regions have now. A patch beside a rolling-ball fillet is worked out every time.
    """
    import copy

    if memo is None:
        return _outline(candidate, mesh, original, owner, flats, table, others, *switches)
    try:
        prepared = _outline_key(memo, candidate, mesh, owner, flats, table, others, switches)
    except Exception:                                 # the reuse is only a shortcut: anything odd goes the usual way
        prepared = None
    if prepared is None:
        return _outline(candidate, mesh, original, owner, flats, table, others, *switches)
    key, slots, numbers = prepared

    def renumbered(runs, mapping):
        out = copy.deepcopy(runs)
        for run in out:
            for field in ('other', 'beyond'):
                if run.get(field, -1) >= 0:
                    run[field] = mapping[run[field]]
        return out

    known = memo.get(key)
    if known is not None and not _CHECK_REUSE:
        checkpoint()
        if known[0] == 'raise':
            raise _NoBand(known[1], copy.deepcopy(known[2]), copy.deepcopy(known[3]))
        return renumbered(known[1], numbers)
    try:
        runs = _outline(candidate, mesh, original, owner, flats, table, others, *switches)
    except _NoBand as exc:
        entry = ('raise', str(exc), copy.deepcopy(exc.numbers), copy.deepcopy(exc.detail))
        if _CHECK_REUSE and known is not None:
            _same_reused(known, entry, 'an outline that cannot be drawn')
        memo[key] = entry
        raise
    if all(run.get(field, -1) < 0 or run[field] in slots for run in runs for field in ('other', 'beyond')):
        entry = ('runs', renumbered(runs, slots))
        if _CHECK_REUSE and known is not None:
            _same_reused(known, entry, 'an outline')
        memo[key] = entry
    return runs


def _pipe_outline(candidate, loops, owner, flats, table, others, whole, loose=False):
    """The outline of a rolling-ball fillet (see rebuild_pipes): where it touches one of its two cylinders a run of kind
    'spring', the exact curve of contact; everything else on straight edges (kind 'mesh'). Only drawn whole."""
    if not whole:
        raise _NoBand('a rolling-ball fillet is only drawn whole')
    kind, pipe, ids = candidate
    count = len(flats)
    runs = []
    for loop_index, loop in enumerate(loops):
        for piece, (path, other, closed) in enumerate(_runs(loop, owner, table)):
            beside = others[other - count] if other >= count else None
            which = _support_of(pipe, beside[1]) if beside is not None and beside[0] == 'cylinder' else None
            continuing = (beside is not None and beside[0] == 'cylinder' and not closed and not loose
                          and id(beside[1]) in getattr(pipe, 'continuation_ids', ()))
            runs.append({'loop': loop_index, 'path': path, 'other': other, 'beyond': other, 'closed': closed,
                         'kind': ('spring' if which is not None and not closed and not loose
                                  else 'section' if continuing else 'mesh'), 'which': which,
                         'cross': False, 'pole': None, 'whole': None, 'apex': False, 'facets': False, 'piece': piece,
                         'origin': piece})
    return runs


def _pipe_band(number, runs, candidates, mesh, live, count):
    """A rolling-ball fillet's band: nothing to fit, its geometry follows from its two cylinders when the solid is
    assembled (see _assemble). Its corners lie where the faces beside it put them."""
    kind, pipe, ids = candidates[number]
    band = _Band()
    band.number, band.kind, band.faces, band.shape, band.runs = number, 'pipe', ids, 'patch', runs
    band.winding, band.holes, band.reach = [0] * (1 + max((run['loop'] for run in runs), default=0)), set(), {}
    band.pipe, band.radius, band.cone, band.torus = pipe, pipe.radius, None, None
    band.axis = pipe.axis
    band.first, band.second = frame(pipe.axis)
    band.origin = pipe.point
    band.hole = False
    band.pinned, band.nudged, band.needed = {}, set(), defaultdict(set)
    band.seam, band.seam_stops, band.seam_turns = 0.0, {}, {}
    band.supports = {}
    for run in runs:
        if run.get('which') is not None:
            band.supports[run['which']] = live[run['other'] - count]
    if len(band.supports) != 2:
        raise _NoBand('a rolling-ball fillet touches only one of its cylinders here', [number])
    return band


def _settle_pipe_corners(bands, count, pinned, loci, original, size):
    """Put the corners at the ends of each curve where a rolling-ball fillet touches a cylinder (a run of kind 'spring')
    where that curve meets the ruling or circle the cylinder put the corner on: the corner is then on both exactly."""
    from .rebuild_pipes import Pipe, contact_meeting

    by_number = {band.number: band for band in bands}
    for band in bands:
        if band.kind != 'pipe':
            continue
        supports = [by_number.get(band.supports.get(which)) for which in (0, 1)]
        if any(support is None or support.kind != 'cylinder' for support in supports):
            continue
        exact = Pipe(*((support.axis, support.origin, support.radius) for support in supports), band.pipe.signs,
                     band.pipe.radius)
        for run in band.runs:
            if run['kind'] != 'spring':
                continue
            for vertex in (run['path'][0], run['path'][-1]):
                locus = loci.get(vertex)
                if vertex not in pinned or locus is None or locus[0] not in ('line', 'circle'):
                    continue
                spot = contact_meeting(exact, run['which'], locus, pinned[vertex],
                                       min(RIM_FIT_MM, FEATURE_SHARE * size[vertex]))
                if spot is not None and float(np.linalg.norm(spot - original[vertex])) <= min(RIM_FIT_MM,
                                                                                               FEATURE_SHARE * size[vertex]):
                    pinned[vertex] = spot


def _without_teeth(candidate, across, table, teeth):
    """A cylinder or cone patch without the triangles that stick out of it across the grain.

    Where a patch was claimed raggedly, single triangles reach past the circle or the line its
    outline should follow, and one of their edges, running neither way, lies on the outline.
    Without them the outline may be drawn. Returns the connected pieces that are left.
    """
    kind, surface, ids = candidate
    gone = {int(table[(path[0], path[1])]) for path in teeth}
    kept = [face for face in ids.tolist() if face not in gone]
    if len(kept) == len(ids) or not kept:
        return []
    return [np.asarray(sorted(piece), dtype=int) for piece in _pieces(kept, across) if len(piece) >= MIN_CLEAR]


def _without_all_teeth(candidate, mesh, original, owner, flats, table, others, plain, across, teeth):
    """A cylinder, cone or torus patch without the triangles that stick out of it, taken off until none is left.

    Taking one off may bare another. Where the rows of triangles on a surface do not line up, as
    at the thin first row of a rounded rim, a whole row comes off like this, and the outline then
    follows the next row, which can be drawn. Returns the connected pieces that are left.
    """
    kind, surface, ids = candidate
    local = owner.copy()
    waiting, pieces = [(set(ids.tolist()), teeth)], []
    while waiting:
        kept, teeth = waiting.pop()
        gone = {int(table[(path[0], path[1])]) for path in teeth} & kept
        kept -= gone
        local[sorted(gone)] = -1
        for piece in (_pieces(kept, across) if gone else []):
            if len(piece) < MIN_CLEAR:
                local[piece] = -1
                continue
            part = np.asarray(sorted(piece), dtype=int)
            try:
                _outline((kind, surface, part), mesh, original, local, flats, table, others, plain, True)
                teeth = None
            except _NoBand as exc:
                teeth = (exc.detail or {}).get('teeth')
            if teeth:
                waiting.append((set(piece), teeth))
            else:
                pieces.append(part)
    return pieces


def _clear_strips(candidate, mesh, original, across, spoiled):
    """What is left of a cylinder or cone patch without the strips that run into a part of its outline that cannot be drawn.

    A strip runs along the surface from end to end, so what is left ends on straight lines. Returns
    the connected pieces as arrays of triangles; none when nothing worth keeping is left.
    """
    kind, surface, ids = candidate
    first, second = frame(surface.axis)

    def turn(vertices):
        offset = original[vertices] - surface.point
        return np.arctan2(offset @ second, offset @ first)

    turns = turn(mesh.faces[ids].ravel()).reshape(-1, 3)
    spread = np.angle(np.exp(1j * (turns - turns[:, :1])))
    low, high = turns[:, 0] + spread.min(axis=1), turns[:, 0] + spread.max(axis=1)
    keep = np.ones(len(ids), dtype=bool)
    for path in spoiled:
        angles = turn(path)
        along = angles[0] + np.r_[0.0, np.cumsum(np.angle(np.exp(1j * np.diff(angles))))]
        start, end = float(along.min()), float(along.max())
        if end - start >= TWO_PI - 1e-6:
            return []
        shift = TWO_PI * np.round(((start + end) - (low + high)) / (2 * TWO_PI))
        keep &= np.minimum(high + shift, end) - np.maximum(low + shift, start) <= 1e-7      # sharing one ruling is fine
    if keep.all() or not keep.any():
        return []
    return [np.asarray(sorted(piece), dtype=int) for piece in _pieces(ids[keep], across) if len(piece) >= MIN_CLEAR]


# ------------------------------------------------------------ corners shared by stacks
#
# A stack of surfaces about one axis puts each corner of its outline where its own surfaces say. Where a corner is
# shared with a stack about another axis, each says it in its own way, and the two places differ by the STL's
# rounding: each puts the vertex on its own curve, nearest to where the STL has it. Most corners are fixed by one
# stack alone only along a curve (its locus): the end of a ruling whose other side is drawn on straight edges may lie
# anywhere along that ruling, the end of an arc anywhere round its circle. Where two such loci cross, that one point
# is on both stacks' surfaces, and both put the corner there.

def _on_locus(locus, spot, tolerance=CORNER_ON_MM):
    """Whether a point lies on a corner's locus: ('point', place), ('line', point, direction) or
    ('circle', centre, normal, radius)."""
    kind = locus[0]
    if kind == 'point':
        return float(np.linalg.norm(spot - locus[1])) <= tolerance
    if kind == 'line':
        offset = spot - locus[1]
        return float(np.linalg.norm(offset - (offset @ locus[2]) * locus[2])) <= tolerance
    centre, normal, radius = locus[1:]
    offset = spot - centre
    height = float(offset @ normal)
    return abs(height) <= tolerance and abs(float(np.linalg.norm(offset - height * normal)) - radius) <= tolerance


def _meet(one, two, near, tolerance=CORNER_ON_MM):
    """Where two corner loci meet, nearest to `near`. None where they do not meet, or meet at so shallow an angle that
    the rounding of either would move the place along the other."""
    if one[0] == 'point' or two[0] == 'point':
        point, other = (one, two) if one[0] == 'point' else (two, one)
        return np.asarray(point[1], dtype=float) if _on_locus(other, point[1], tolerance) else None
    if one[0] == 'circle' and two[0] == 'line':
        one, two = two, one
    if one[0] == 'line' and two[0] == 'line':
        start, way, other_start, other_way = one[1], one[2], two[1], two[2]
        lean = float(way @ other_way)
        if 1 - lean * lean < MIN_MEET * MIN_MEET:
            return None
        apart = start - other_start
        along = (lean * float(other_way @ apart) - float(way @ apart)) / (1 - lean * lean)
        other_along = (float(other_way @ apart) - lean * float(way @ apart)) / (1 - lean * lean)
        mine, theirs = start + along * way, other_start + other_along * other_way
        return (mine + theirs) / 2 if float(np.linalg.norm(mine - theirs)) <= tolerance else None
    places = []
    if one[0] == 'line':                                   # a line and a circle
        start, way = one[1], one[2]
        centre, normal, radius = two[1:]
        lean = float(way @ normal)
        if abs(lean) >= MIN_MEET:                          # it goes through the circle's plane at one point
            places = [start + float((centre - start) @ normal) / lean * way]
        elif abs(lean) <= 1e-9 and abs(float((start - centre) @ normal)) <= tolerance:
            offset = start - centre
            half = float(offset @ way)
            inside = half * half - (float(offset @ offset) - radius * radius)
            if inside > (MIN_MEET * radius) ** 2:          # it crosses the circle, at a clear angle
                places = [start + (-half + sign * math.sqrt(inside)) * way for sign in (1.0, -1.0)]
    else:                                                  # two circles
        (centre, normal, radius), (other_centre, other_normal, other_radius) = one[1:], two[1:]
        across = np.cross(normal, other_normal)
        sine = float(np.linalg.norm(across))
        if sine <= 1e-9 and abs(float((other_centre - centre) @ normal)) <= tolerance:
            apart = other_centre - centre                  # in one plane
            gap = float(np.linalg.norm(apart))
            if gap > 1e-9:
                along = (gap * gap + radius * radius - other_radius * other_radius) / (2 * gap)
                inside = radius * radius - along * along
                if inside > (MIN_MEET * min(radius, other_radius)) ** 2:
                    way = apart / gap
                    side = np.cross(normal, way)
                    places = [centre + along * way + sign * math.sqrt(inside) * side for sign in (1.0, -1.0)]
        elif sine >= MIN_MEET:                             # the line in which their planes meet, through the first circle
            way = across / sine
            level, other_level = float(normal @ centre), float(other_normal @ other_centre)
            lean = float(normal @ other_normal)
            start = ((level - lean * other_level) * normal + (other_level - lean * level) * other_normal) / (1 - lean * lean)
            offset = start - centre
            half = float(offset @ way)
            inside = half * half - (float(offset @ offset) - radius * radius)
            if inside > (MIN_MEET * radius) ** 2:
                places = [start + (-half + sign * math.sqrt(inside)) * way for sign in (1.0, -1.0)]
    places = [place for place in places if _on_locus(one, place, tolerance) and _on_locus(two, place, tolerance)]
    return min(places, key=lambda place: float(np.linalg.norm(place - near))) if places else None


def _through_plane(locus, normal, origin, near, tolerance=CORNER_ON_MM):
    """Where a corner locus goes through a plane, nearest to `near`; None where it does not, or only at a shallow angle."""
    level = float(normal @ origin)
    if locus[0] == 'point':
        return np.asarray(locus[1], dtype=float) if abs(float(normal @ locus[1]) - level) <= tolerance else None
    if locus[0] == 'line':
        start, way = locus[1], locus[2]
        lean = float(normal @ way)
        if abs(lean) < MIN_MEET:
            return None
        return start + (level - float(normal @ start)) / lean * way
    centre, axis, radius = locus[1:]
    across = cross3(axis, normal)
    sine = float(np.linalg.norm(across))
    if sine < MIN_MEET:                                    # the plane is (nearly) the circle's own: no single crossing
        return None
    way = across / sine
    lean = float(axis @ normal)
    # the line in which the circle's plane and this plane meet: through `start`, along `way`
    start = (((float(axis @ centre) - lean * level) * axis + (level - lean * float(axis @ centre)) * normal)
             / (1 - lean * lean))
    offset = start - centre
    half = float(offset @ way)
    inside = half * half - (float(offset @ offset) - radius * radius)
    if inside <= (MIN_MEET * radius) ** 2:
        return None
    places = [start + (-half + sign * math.sqrt(inside)) * way for sign in (1.0, -1.0)]
    return min(places, key=lambda place: float(np.linalg.norm(place - near)))


def _solve_circles(centre, radii, tangents, through, on_centre, known=()):
    """The smallest change to one centre and the radii about it that meets every condition exactly.

    tangents   (which radius, normal, level, touch): the circle touches the line normal . x = level
    through    (which radius, place): the circle passes through that point
    on_centre  (normal, level): the centre lies on the line
    known      (which radius, value): that radius has this value
    """
    values = np.r_[centre, radii].astype(float)
    if not (tangents or through or on_centre or known):
        return values[:2], values[2:]
    for _ in range(60):
        gaps, rows = [], []
        for which, normal, level, touch in tangents:
            gaps.append(normal @ values[:2] + touch * values[2 + which] - level)
            row = np.zeros(len(values))
            row[:2], row[2 + which] = normal, touch
            rows.append(row)
        for which, place in through:
            away = values[:2] - place
            reach = float(np.linalg.norm(away))
            gaps.append(reach - values[2 + which])
            row = np.zeros(len(values))
            row[:2], row[2 + which] = away / max(reach, 1e-12), -1.0
            rows.append(row)
        for normal, level in on_centre:
            gaps.append(normal @ values[:2] - level)
            row = np.zeros(len(values))
            row[:2] = normal
            rows.append(row)
        for which, value in known:
            gaps.append(values[2 + which] - value)
            row = np.zeros(len(values))
            row[2 + which] = 1.0
            rows.append(row)
        gaps = np.asarray(gaps)
        if np.abs(gaps).max() < 1e-13:
            return values[:2], values[2:]
        values = values - np.linalg.pinv(np.asarray(rows), rcond=1e-9) @ gaps
    raise _NoBand('the walls and surfaces beside it cannot all be met exactly')


def _fit_stack(stack, outlines, candidates, mesh, original, flats, users, size, fixed, blends, peek=None, section_only=False,
               soft=None, whole=False, loci=None, shared_corners=None):
    """Exact geometry for the cylinders, cones and tori about one axis that share circles.

    `stack` lists candidate numbers, `fixed` the vertices already placed by other stacks, and
    `blends` the radius a blend must have because it runs into other blends (a fillet's radius, the
    tube of a torus). Returns one _Band per member. Raises _NoBand, naming the members to leave
    faceted, when an outline cannot be drawn exactly. `soft` says which of the fixed vertices
    were only put aside along another surface's end on facets, and for which surface.

    Runs of kind 'mesh' (see _outline) ask nothing of the fit. With `whole`, an end on a flat face
    that is not exactly parallel to the others becomes such a run, and a cone that does not run
    between two circles is the cone recognition found, through the circle it has, if any.

    A cylinder that ends in a mitre needs the exact axis of the cylinder it meets there, which
    stands in another stack: `peek` gives it, for the region across the run. With `section_only`
    only that much is worked out and returned, for each member: (axis, a point on it, radius).

    `loci` gives, for each fixed vertex, the curve along which the stack that fixed it could have put
    it (see _meet), and gets this stack's when it is fitted. `shared_corners` holds corners put where
    the curves of two stacks meet; a corner this stack fixes only along a curve goes there, or where
    another stack has put it, if that lies on its curve. Where it does not, and the two curves meet
    near the STL's vertex, the place where they meet is added to `shared_corners` and _NoBand says so
    ('solved'): the stacks are then fitted again, and both put the corner there.
    """
    checkpoint()
    count = len(flats)
    members = sorted(stack, key=lambda number: -len(candidates[number][2]))
    kinds = {number: candidates[number][0] for number in members}
    lead = next((number for number in members if kinds[number] == 'cylinder'), members[0])
    fitted_axis = candidates[lead][1].axis / np.linalg.norm(candidates[lead][1].axis)
    ends = [(flats[run['other']], number) for number in members for run in outlines[number]
            if run['kind'] == 'arc' and 0 <= run['other'] < count]
    if ends:
        largest = max(ends, key=lambda item: item[0].area)[0]
        axis = largest.normal * (1.0 if largest.normal @ fitted_axis > 0 else -1.0)
        crooked = sorted({number for flat, number in ends if abs(abs(flat.normal @ axis) - 1) > 1e-12})
        if crooked and whole:
            # the end on a face that leans a hair is drawn on that face's own straight edges, and states its gap
            for number in members:
                for run in outlines[number]:
                    if (run['kind'] == 'arc' and 0 <= run['other'] < count
                            and abs(abs(flats[run['other']].normal @ axis) - 1) > 1e-12):
                        run.update({'kind': 'mesh', 'other': run['beyond'], 'facets': False, 'cross': False})
        elif crooked:
            raise _NoBand('its ends are not exactly parallel', crooked)
    else:
        # no flat end to stand square on: the walls along the sides of its cylinders say which way it runs
        walls = sorted({run['other'] for number in members if kinds[number] == 'cylinder' for run in outlines[number]
                        if run['kind'] == 'line' and 0 <= run['other'] < count
                        and abs(flats[run['other']].normal @ fitted_axis) < math.sin(math.radians(SQUARE_DEG))},
                       key=lambda wall: -flats[wall].area)
        axis, drawn = fitted_axis, None
        if soft is not None:
            # A side that a cylinder beside it has drawn already, both ends of it: a fillet along a channel lies
            # along the channel. That line says which way this one runs more exactly than any wall or fit.
            for number in members:
                for run in (outlines[number] if kinds[number] == 'cylinder' else ()):
                    if run['kind'] == 'line' and run['path'][0] in fixed and run['path'][-1] in fixed:
                        along = fixed[run['path'][-1]] - fixed[run['path'][0]]
                        length = float(np.linalg.norm(along))
                        if (length > RIM_FIT_MM and abs(along @ fitted_axis) >= math.cos(math.radians(SQUARE_DEG)) * length
                                and (drawn is None or length > float(np.linalg.norm(drawn)))):
                            drawn = along
        one = flats[walls[0]].normal if walls else None
        two = next((flats[wall].normal for wall in walls[1:] if abs(flats[wall].normal @ one) < 1 - 1e-6), None)
        if two is not None:                                # two walls: it runs along both
            axis = np.cross(one, two)
        elif drawn is not None:
            axis = drawn
        elif one is not None:
            axis = fitted_axis - (fitted_axis @ one) * one
        axis = axis / np.linalg.norm(axis) * (1.0 if axis @ fitted_axis > 0 else -1.0)
    for number in members:
        if abs(candidates[number][1].axis @ axis) < math.cos(math.radians(SQUARE_DEG)):
            raise _NoBand('its axis is not square to its ends', [number])
    first, second = frame(axis)
    base = candidates[lead][1].point

    def flat_of(points):
        offset = np.atleast_2d(points) - base
        return np.column_stack((offset @ first, offset @ second))     # what np.c_ gives, without its indexing cost

    def height_of(points):
        return (points - base) @ axis

    def solid_of(place, height):
        return base + place[0] * first + place[1] * second + height * axis

    if kinds[lead] == 'cylinder':
        centre, _ = _fit_circle(flat_of(original[np.unique(mesh.faces[candidates[lead][2]])]))
    else:
        centre = np.zeros(2)                               # a cone's point is its apex and a torus's its centre: on the axis
    radii = {}
    for number in members:
        if kinds[number] == 'cylinder':
            away = np.linalg.norm(flat_of(original[np.unique(mesh.faces[candidates[number][2]])]) - centre, axis=1)
            radii[number] = float(np.median(away))
            if np.abs(away - radii[number]).max() > RIM_FIT_MM:
                raise _NoBand('its vertices do not lie on one circle about an axis square to its ends', [number])
            if abs(blends.get(number, radii[number]) - radii[number]) > RIM_FIT_MM:
                raise _NoBand('its radius is not that of the blends it runs into', [number])

    # sides: runs of lines between two ends (arcs, or the ellipses of slanted cuts); sides that share a vertex are
    # one line across several surfaces
    sides = []
    for number in members:
        for loop_index in sorted({run['loop'] for run in outlines[number]}):
            mine = [run for run in outlines[number] if run['loop'] == loop_index]
            what = [run['kind'] for run in mine]
            if 'line' not in what:
                continue
            begin = next((index for index, kind in enumerate(what) if kind != 'line'), None)
            if begin is None:
                raise _NoBand('one of its outlines has no arc', [number])
            mine = mine[begin:] + mine[:begin]
            current = None
            for run in mine:
                if run['kind'] != 'line':
                    current = None
                    continue
                if current is None:
                    current = {'number': number, 'runs': []}
                    sides.append(current)
                current['runs'].append(run)
                if run.get('pole') == 'end':               # beyond a pole the outline comes down at another angle
                    current = None
    parent = list(range(len(sides)))

    def root(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    seen = {}
    for index, side in enumerate(sides):
        side['poles'] = {run['path'][0 if run['pole'] == 'start' else -1] for run in side['runs']
                         if run.get('pole') and not run.get('apex')}
        side['vertices'] = [vertex for vertex in dict.fromkeys(vertex for run in side['runs'] for vertex in run['path'])
                            if vertex not in side['poles']]
        side['walls'] = sorted({run['other'] for run in side['runs'] if 0 <= run['other'] < count},
                               key=lambda wall: -flats[wall].area)
        for vertex in side['vertices']:
            if vertex in seen:
                parent[root(index)] = root(seen[vertex])
            seen[vertex] = index
    lines = defaultdict(lambda: {'sides': []})
    for index, side in enumerate(sides):
        lines[root(index)]['sides'].append(side)
    lines = list(lines.values())

    order = {number: position for position, number in enumerate(n for n in members if kinds[n] == 'cylinder')}

    def passing(vertex, height, skip=(), upright=False):
        """Flat faces that only touch a vertex: each says the vertex is on a line, at that height.
        With `upright`, only faces exactly along the axis count: they hold a whole line along it."""
        for index in sorted(users.get(vertex, ()), key=lambda index: -flats[index].area):
            lean = float(flats[index].normal @ axis)
            if index in skip or (upright and abs(lean) > 1e-12):
                continue
            normal = np.array([flats[index].normal @ first, flats[index].normal @ second])
            length = float(np.linalg.norm(normal))
            if length > 0.05:                              # one square to the axis says nothing about where round it
                yield normal / length, float(flats[index].normal @ (flats[index].origin - base) - lean * height) / length

    def touches(normal, level, radius, spot=None):
        """Which way round (-1 or 1) the line normal . x = level as good as touches the circle, or None if it does not.
        With `spot`, the place where it touches must also be where the STL has the corner: a wall that meets the
        circle at a small angle crosses it a little way off, and is then no tangent."""
        away = float(normal @ centre - level)
        if abs(abs(away) - radius) > max(1e-4, TANGENT_SHARE * radius):
            return None
        touch = -1.0 if away > 0 else 1.0                  # normal . centre + touch * radius = level
        if spot is not None and np.linalg.norm(centre + touch * radius * normal - spot) > RIM_FIT_MM:
            return None
        return touch

    # What the circles must meet. A wall along a side must be met; a wall that only touches a line or a corner is
    # met exactly if the rest allows it. Each tangent is (which radius, normal, level, touch, what it belongs to).
    required, optional, through, on_centre = [], [], [], []
    # A flat face that holds the axis, along a line that a cylinder shares with the round of a torus's tube: the
    # mouth of a half-round channel rounded by a torus. The centre is put on it if the rest allows that, so that the
    # corners at the ends of the tube's round lie on that face exactly.
    held_axis = []
    wide = {}                                              # a torus whose ring two fillets settle -> the radius of that ring
    # Where a cylinder may end on facets (`soft` is given), a wall that does not fit along one of its sides
    # gives way instead of the cylinder: member -> those flat faces. They lose what they have at that side.
    aside = defaultdict(set)
    mitred = {vertex for number in members for run in outlines[number]
              if (run['kind'] == 'ellipse' and run['other'] >= count) or (run['kind'] == 'curve' and not run['closed'])
              for vertex in (run['path'][0], run['path'][-1])}
    for line in lines:
        line['vertices'] = sorted({vertex for side in line['sides'] for vertex in side['vertices']})
        line['numbers'] = sorted({side['number'] for side in line['sides']})
        line['wall'] = line['touch'] = line['held'] = None
        line['axial'] = line['beside'] = line['grazes'] = False
        held = [fixed[vertex] for vertex in line['vertices'] if vertex in fixed]
        if held:
            places = flat_of(np.asarray(held))
            if np.abs(places - places[0]).max() > 1e-10:
                raise _NoBand('a line it shares with another cylinder is not along its axis', line['numbers'],
                              {'ends_apart_mm': float(np.abs(places - places[0]).max())})
            line['held'] = places[0]
        line['walls'] = {wall for side in line['sides'] for wall in side['walls']}
        for side in line['sides']:
            for wall in side['walls']:
                normal = flats[wall].normal
                if abs(normal @ axis) > 1e-12:
                    if kinds[side['number']] == 'cylinder':
                        if soft is None:
                            raise _NoBand('a wall beside it is not exactly along the axis', [side['number']])
                        aside[side['number']].add(wall)    # it gives way: the side is a straight line all the same
                        continue
                    if kinds[side['number']] == 'torus':
                        raise _NoBand('a flat face along the round of its tube does not hold its axis', [side['number']])
                    continue                               # beside a cone: checked when the corners are placed
                trace = (np.array([normal @ first, normal @ second]), float(normal @ (flats[wall].origin - base)))
                if line['wall'] is None:
                    line['wall'] = trace
                elif (abs(abs(line['wall'][0] @ trace[0]) - 1) > 1e-12
                      or abs((line['wall'][0] @ trace[0]) * trace[1] - line['wall'][1]) > 1e-10):
                    if soft is None or kinds[side['number']] != 'cylinder':
                        raise _NoBand('two walls along one side are not one plane', [side['number']])
                    aside[side['number']].add(wall)        # the larger wall is kept to; this one gives way
        line['on'] = next((side['number'] for side in line['sides'] if kinds[side['number']] == 'cylinder'), None)
        if line['on'] is not None:
            which, radius = order[line['on']], radii[line['on']]
            # A corner of a mitre was put there by the cylinder across it, which touches the same wall: where this
            # one touches the wall says the same thing again, and is exact, so the corner is not asked for twice.
            # So it is with a corner a blend has put there, where this cylinder may end on facets (`soft` is given).
            at_mitre = line['held'] is not None and (soft is not None or all(vertex in mitred for vertex in line['vertices']
                                                                             if vertex in fixed))
            if line['held'] is not None and not at_mitre:
                through.append((which, line['held']))
            spot = flat_of(original[sorted({vertex for side in line['sides'] if kinds[side['number']] == 'cylinder'
                                            for vertex in side['vertices']})]).mean(axis=0)
            if line['held'] is None and line['wall'] is None:   # a wall that only touches the line has to hold it all the same
                line['wall'] = next((trace for vertex in line['vertices'] for trace in passing(vertex, 0.0, line['walls'], True)
                                     if abs(trace[0] @ spot - trace[1]) <= RIM_FIT_MM), None)
                line['beside'] = line['wall'] is not None
            if line['wall'] is not None:
                touch = touches(*line['wall'], radius, spot)
                if touch is not None:
                    line['grazes'] = True
                    (optional if line['beside'] else required).append((which, *line['wall'], touch, line))
                elif abs(line['wall'][0] @ centre - line['wall'][1]) <= RIM_FIT_MM and any(
                        kinds[side['number']] == 'sphere' for side in line['sides']):
                    on_centre.append(line['wall'])         # the wall of a half-round channel holds its axis, and the pole of its ball end
                elif abs(line['wall'][0] @ centre - line['wall'][1]) <= RIM_FIT_MM and any(
                        kinds[side['number']] == 'torus' for side in line['sides']):
                    held_axis.append(line['wall'])
            if at_mitre and not line['grazes']:
                through.append((which, line['held']))
        elif line['wall'] is not None and abs(line['wall'][0] @ centre - line['wall'][1]) <= RIM_FIT_MM:
            line['axial'] = True                           # a wall along a cone's line holds the axis
            on_centre.append(line['wall'])
        rounds = sorted({side['number'] for side in line['sides'] if kinds[side['number']] in ('torus', 'sphere') and side['walls']})
        if rounds and abs(line['wall'][0] @ centre - line['wall'][1]) > RIM_FIT_MM:
            raise _NoBand('a flat face along the round of its tube does not hold its axis', rounds)
    lined = {vertex for line in lines for vertex in line['vertices']}
    corners = {}                                           # a corner between two arcs of a cylinder that a wall touches
    for number in order:
        for run in outlines[number]:
            if run['kind'] != 'arc' or run['closed']:
                continue
            for vertex in (run['path'][0], run['path'][-1]):
                if vertex in lined or vertex in corners or vertex in fixed:
                    continue
                corners[vertex] = {'touch': None, 'wall': None}
                spot = flat_of(original[vertex])[0]
                for normal, level in passing(vertex, 0.0, (), True):
                    touch = touches(normal, level, radii[number], spot)
                    if touch is not None:
                        corners[vertex]['wall'] = (normal, level)
                        optional.append((order[number], normal, level, touch, corners[vertex]))
                        break
    if soft is not None and peek is not None and not order:
        # A blend with no cylinder on its own axis to say where it stands: the fillets that end on it do. The middle
        # of its tube runs exactly into the axis of each of them, so the corners it gives a fillet are the fillet's
        # own to the last digit. Two fillets that run different ways settle where it stands. Two that run the same
        # way, as at the round end of a slot, settle how wide its ring is, and that it stands midway between them.
        asked = []                                         # (the member, its normal, its level, where it stands in on_centre)
        for number in members:
            if kinds[number] != 'torus':
                continue
            major = float(candidates[number][1].numbers[0])
            for run in outlines[number]:
                if run['kind'] != 'line' or not run['cross'] or run['other'] < count or len(asked) == 2:
                    continue
                partner = peek(run['other'])
                if partner is None or abs(float(partner[0] @ axis)) > math.sin(math.radians(SQUARE_DEG)):
                    continue
                way = np.array([partner[0] @ first, partner[0] @ second])
                normal = np.array([-way[1], way[0]]) / np.linalg.norm(way)
                level = float(normal @ flat_of(partner[1])[0])
                over = float(normal @ centre) - level      # which side of the fillet's axis the middle of the blend lies on
                if abs(abs(over) - major) > RIM_FIT_MM:
                    continue
                same = next((item for item in asked if abs(float(normal @ item[1])) >= 0.99), None)
                if same is None:
                    asked.append((number, normal, level, len(on_centre)))
                    on_centre.append((normal, level + math.copysign(major, over)))
                elif same[0] == number and abs(float(normal @ same[1])) > 1 - 1e-12:
                    other_level = level * (1.0 if normal @ same[1] > 0 else -1.0)      # the second axis, by the first one's normal
                    if abs(abs(other_level - same[2]) / 2 - major) <= RIM_FIT_MM and abs(other_level - same[2]) > 2 * RIM_FIT_MM:
                        wide[number] = abs(other_level - same[2]) / 2
                        on_centre[same[3]] = (same[1], (other_level + same[2]) / 2)
    fitted_centre, fitted = centre, [radii[number] for number in order]
    known = [(order[number], blends[number]) for number in order if number in blends]

    def solve(tangents):
        answer, solved = _solve_circles(fitted_centre, fitted, [item[:4] for item in tangents], through, on_centre, known)
        if (np.linalg.norm(answer - fitted_centre) > RIM_FIT_MM
                or any(abs(new - old) > RIM_FIT_MM or new <= 0 for new, old in zip(solved, fitted))):
            raise _NoBand('meeting the walls and surfaces beside it exactly would move it too far', None,
                          {'centre_moved_mm': float(np.linalg.norm(answer - fitted_centre)),
                           'radii': [(float(old), float(new)) for new, old in zip(solved, fitted)],
                           'tangent_walls': len(tangents), 'held_lines': len(through), 'walls_through_the_axis': len(on_centre)})
        return answer, solved

    centre, solved = solve(required)
    met = list(required)
    for wall in held_axis:
        on_centre.append(wall)
        try:
            centre, solved = solve(met)
        except _NoBand:
            on_centre.pop()
    for item in optional:
        try:
            centre, solved = solve(met + [item])
            met.append(item)
        except _NoBand:
            pass
    for item in met:
        item[4]['touch'] = item[3]
    for number, which in order.items():
        radii[number] = float(solved[which])
    if section_only:
        # with, for every side that touches a wall, a point of that line: a blend this cylinder runs into has its
        # corner on it
        sides_at = {number: {} for number in members}
        for line in lines:
            if line['on'] is not None and line['touch'] is not None:
                spot = solid_of(centre + line['touch'] * radii[line['on']] * line['wall'][0], 0.0)
                for vertex in line['vertices']:
                    sides_at[line['on']][vertex] = spot
        return {number: (axis, solid_of(centre, 0.0), radii.get(number), sides_at[number]) for number in members}

    # Slanted ends: the plane each ellipse lies in, as (its normal in the section, its level there, how it leans
    # along the axis). A flat face that cuts the cylinder gives its own plane. A mitre lies in the plane that halves
    # the angle between this axis and the axis of the cylinder across it, which must have this radius exactly.
    cut_of = defaultdict(list)                             # a vertex that ends an ellipse -> (member, plane)
    for number in members:
        for run in outlines[number]:
            if run['kind'] != 'ellipse':
                continue
            if run['other'] < count:
                normal = flats[run['other']].normal
                level = float(normal @ flats[run['other']].origin)
            else:
                partner = peek(run['other']) if peek is not None else None
                if partner is None or partner[2] is None:
                    raise _NoBand('the cylinder it meets in a mitre is not drawn', [number])
                if abs(partner[2] - radii[number]) > 1e-10:
                    raise _NoBand('the cylinder it meets in a mitre has another radius', [number])
                mitre = _mitre_plane(axis, solid_of(centre, 0.0), partner[0], partner[1], original[run['path']])
                if mitre is None or mitre[2] > 1e-10:
                    raise _NoBand('the axis of the cylinder it meets in a mitre does not cross its own', [number])
                if mitre[3] > RIM_FIT_MM:
                    raise _NoBand('the mitre it ends in is not where the two cylinders cross', [number])
                normal, level = mitre[0], mitre[1]
            lean = float(normal @ axis)
            if abs(lean) < MIN_SLANT / 2:
                raise _NoBand('a face that cuts it runs almost along it', [number])
            run['plane'] = (normal, level)
            trace = (np.array([normal @ first, normal @ second]), level - float(normal @ base), lean)
            if not run['closed']:
                for vertex in (run['path'][0], run['path'][-1]):
                    cut_of[vertex].append((number, trace))

    # Crossing curves: the cylinder across each, as it will stand. Such a curve ends where a side line of one of the
    # two cylinders ends on the other, or where an end circle of this one runs into the other.
    crossed = defaultdict(list)                            # a vertex that ends a crossing curve -> (member, the cylinder across)
    for number in members:
        for run in outlines[number]:
            if run['kind'] != 'curve':
                continue
            partner = peek(run['other'], True) if peek is not None else None
            if partner is None or partner[2] is None:
                raise _NoBand('the cylinder it crosses is not drawn', [number], {'waits_for': run['other'], 'crossing': True})
            if not run['closed']:
                for vertex in (run['path'][0], run['path'][-1]):
                    crossed[vertex].append((number, partner))

    def crossing_corner(vertex, number, mine=None):
        """Where a crossing curve of a member ends at a vertex, if a side line ends there: of the cylinder across (one
        along a wall that touches it) or of this one, given as (its place in the section, whether a wall touches it
        there). Both cylinders must come to the same place, each from what it knows, so the choice between two
        lines is one both make alike: the line of the smaller cylinder. None when no side line ends there."""
        if vertex in fixed:                                # the cylinder across has had its turn, and put the corner there
            return fixed[vertex]
        across = next(partner for member, partner in crossed[vertex] if member == number)
        theirs = across[3].get(vertex)
        if theirs is not None and (mine is None or not mine[1]
                                   or (across[2], tuple(across[0])) < (radii[number], tuple(axis))):
            return _pierced(theirs, across[0], (axis, solid_of(centre, 0.0), radii[number]), original[vertex])
        if mine is not None:
            return _pierced(solid_of(mine[0], 0.0), axis, across, original[vertex])
        return None

    def circle_crossing(vertex, number, height, radius):
        """Where an end circle of a member runs into the cylinder it crosses, nearest to a vertex. None when it does
        not, or only touches it."""
        across = next(partner for member, partner in crossed[vertex] if member == number)
        near = flat_of(original[vertex])[0] - centre
        turn = math.atan2(near[1], near[0])

        def gap(angle):
            spot = solid_of(centre + radius * np.array([math.cos(angle), math.sin(angle)]), height) - across[1]
            return float(np.linalg.norm(spot - (spot @ across[0]) * across[0])) - across[2]

        for _ in range(40):
            here = gap(turn)
            if abs(here) < 1e-13:
                break
            slope = (gap(turn + 1e-6) - gap(turn - 1e-6)) / 2e-6
            if abs(slope) < MIN_CROSS * radius / 4:
                return None
            turn -= here / slope
        else:
            return None
        return solid_of(centre + radius * np.array([math.cos(turn), math.sin(turn)]), height)

    # the circles: one height for every level, one radius for every circle on it
    rims = [(number, run) for number in members for run in outlines[number] if run['kind'] == 'arc']
    for number, run in rims:
        run['exact'] = 0 <= run['other'] < count
        if run['exact']:
            run['height'] = float(axis @ (flats[run['other']].origin - base))
        elif run['cross']:                                 # the torus it runs into has put its corners where they belong
            held = [fixed[vertex] for vertex in (run['path'][0], run['path'][-1]) if vertex in fixed]
            if len(held) < 2:
                raise _NoBand('the blend it runs into is not drawn', [number], {'waits_for': run['other']})
            heights = height_of(np.asarray(held))
            if float(np.ptp(heights)) > 1e-10:
                raise _NoBand('the blend it runs into does not end square to it', [number],
                              {'at': [run['path'][0], run['path'][-1]]})
            run['exact'], run['height'] = True, float(heights.mean())
        else:
            run['height'] = float(height_of(original[run['path']]).mean())
            if run['facets'] and not run['closed']:
                # Where an end on facets stops at a slanted cut, the cut says how high its circle lies: the corner
                # then stays where the STL has it round the axis, however shallow the cut is.
                held = []
                for vertex in (run['path'][0], run['path'][-1]):
                    for member, (normal, level, lean) in cut_of.get(vertex, ()):
                        if member == number:
                            near = flat_of(original[vertex])[0] - centre
                            held.append(float(level - normal @ (centre + radii[number] * near / np.linalg.norm(near))) / lean)
                if held:
                    run['height'] = float(np.mean(held))
                elif loci is not None:
                    # Nothing fixes how high an end on facets lies but its vertices. Where another stack has put one of
                    # its corners already, the circle goes through that corner, if it lies within the fit's limits.
                    for vertex in (run['path'][0], run['path'][-1]):
                        spot = (shared_corners or {}).get(vertex, (fixed.get(vertex),))[0]
                        if spot is not None and abs(float(height_of(spot)) - run['height']) <= RIM_FIT_MM:
                            run['height'], run['held'] = float(height_of(spot)), True
                            break
        away = np.linalg.norm(flat_of(original[run['path']]) - centre, axis=1)
        if away.max() - away.min() > 2 * RIM_FIT_MM:
            raise _NoBand('an end is not a circle about the axis', [number])
        run['radius'] = float(away.mean())
    rims.sort(key=lambda item: item[1]['height'])
    circles = []
    start = 0
    for position in range(1, len(rims) + 1):
        if position < len(rims) and rims[position][1]['height'] - rims[position - 1][1]['height'] <= RIM_FIT_MM:
            continue
        level = rims[start:position]
        exact = [run['height'] for _, run in level if run['exact']]
        if exact and max(exact) - min(exact) > 1e-10:
            raise _NoBand('two ends meet at different heights', sorted({number for number, _ in level}))
        held = [run['height'] for _, run in level if run.get('held')]
        height = exact[0] if exact else held[0] if held else float(np.mean([run['height'] for _, run in level]))
        level.sort(key=lambda item: item[1]['radius'])
        begin = 0
        for inner in range(1, len(level) + 1):
            if inner < len(level) and level[inner][1]['radius'] - level[inner - 1][1]['radius'] <= RIM_FIT_MM:
                continue
            circle = level[begin:inner]
            given = [radii[number] for number, _ in circle if kinds[number] == 'cylinder']
            if given and max(given) - min(given) > 1e-10:
                raise _NoBand('two cylinders of different radius meet in one circle', sorted({number for number, _ in circle}))
            weights = [len(run['path']) for _, run in circle]
            radius = given[0] if given else float(np.average([run['radius'] for _, run in circle], weights=weights))
            for _, run in circle:
                run['height'], run['radius'] = height, radius
            circles.append({'runs': circle, 'height': height, 'radius': radius, 'level': bool(exact), 'round': bool(given)})
            begin = inner
        start = position
    # A torus: where it as good as touches a flat end or a cylinder it is made to touch it exactly. Every circle
    # it shares is then put on its tube: at the height of the flat face, at the radius of the cylinder, or, where
    # neither says, at the nearest place on the tube.
    tori = {}                                              # a sphere is kept here too, as a torus whose ring has no radius
    for number in members:
        if kinds[number] not in ('torus', 'sphere'):
            continue
        surface, ball = candidates[number][1], kinds[number] == 'sphere'
        if float(np.linalg.norm(flat_of(surface.point)[0] - centre)) > RIM_FIT_MM:
            raise _NoBand('it does not stand on the axis of the surfaces it shares circles with', [number])
        middle, major = float(height_of(np.asarray(surface.point, dtype=float))), (0.0 if ball else float(surface.numbers[0]))
        major = wide.get(number, major)
        minor = float(blends.get(number, surface.numbers[-1]))
        if abs(minor - surface.numbers[-1]) > RIM_FIT_MM:
            raise _NoBand('its radius is not that of the blends it runs into', [number])
        mine = [circle for circle in circles if any(member == number for member, _ in circle['runs'])]
        levels = [circle['height'] - math.copysign(minor, circle['height'] - middle) for circle in mine
                  if circle['level'] and abs(abs(circle['height'] - middle) - minor) <= RIM_FIT_MM]
        if ball:
            # it touches a flat face at its pole, and a cylinder of its own radius round its middle
            for run in outlines[number]:
                if run.get('pole') and not run.get('apex'):
                    for index in users.get(run['path'][0 if run['pole'] == 'start' else -1], ()):
                        level = float(axis @ (flats[index].origin - base))
                        if abs(abs(flats[index].normal @ axis) - 1) <= 1e-12 and abs(abs(level - middle) - minor) <= RIM_FIT_MM:
                            levels.append(level - math.copysign(minor, level - middle))
            rounds = []
            for circle in mine:
                if circle['round'] and abs(circle['radius'] - minor) <= RIM_FIT_MM:
                    if number in blends and abs(circle['radius'] - minor) > 1e-10:
                        raise _NoBand('its radius is not that of the cylinder it ends', [number])
                    minor = circle['radius']
        else:
            rounds = [circle['radius'] - math.copysign(minor, circle['radius'] - major) for circle in mine
                      if circle['round'] and abs(abs(circle['radius'] - major) - minor) <= RIM_FIT_MM]
        if (levels and max(levels) - min(levels) > 1e-10) or (rounds and max(rounds) - min(rounds) > 1e-10):
            raise _NoBand('it cannot touch everything it runs up against', [number])
        middle, major = (levels[0] if levels else middle), (rounds[0] if rounds else major)
        if major <= minor and not ball:
            # a spindle torus crosses itself on its axis; a patch is drawn on it only well clear of there, on its outer part
            offset = original[np.unique(mesh.faces[candidates[number][2]])] - solid_of(centre, middle)
            rise = offset @ axis
            away = np.linalg.norm(offset - np.outer(rise, axis), axis=1)
            round_tube = np.arctan2(rise, away - major)
            crossing = math.acos(max(-1.0, min(1.0, -major / minor)))
            if (not SPINDLE or major < SPINDLE_MIN_RING * minor or float(away.min()) < SPINDLE_CLEAR * minor
                    or float(np.abs(round_tube).max()) > crossing - math.radians(SPINDLE_CLEAR_DEG)):
                raise _NoBand('its tube is wider than its ring', [number])
        tori[number] = (middle, major, minor)
    for circle in circles:
        round_ones = sorted({number for number, _ in circle['runs'] if kinds[number] in ('torus', 'sphere')})
        if not round_ones:
            continue
        if len(round_ones) > 1:
            # the largest may still be drawn: it then ends on the facets the others leave
            largest = max(round_ones, key=lambda number: len(candidates[number][2]))
            raise _NoBand('two blends meet in a circle, which is not drawn yet', [number for number in round_ones if number != largest],
                          {'sure': True})
        middle, major, minor = tori[round_ones[0]]
        height, radius = circle['height'], circle['radius']
        if circle['level'] and not circle['round']:
            radius = major + math.copysign(math.sqrt(max(minor * minor - (height - middle) ** 2, 0.0)), radius - major)
        elif circle['round'] and not circle['level']:
            height = middle + math.copysign(math.sqrt(max(minor * minor - (radius - major) ** 2, 0.0)), height - middle)
        elif not circle['level']:
            reach = math.hypot(height - middle, radius - major)
            height, radius = middle + minor * (height - middle) / reach, major + minor * (radius - major) / reach
            # Where the circle ends at a fillet that runs into this blend, the fillet's own side, which touches a
            # wall, says where on the tube it lies: the corner is on that line, to the last digit.
            spots = []
            for _, run in (circle['runs'] if soft is not None and peek is not None else ()):
                for vertex in (() if run['closed'] else (run['path'][0], run['path'][-1])):
                    for side in outlines[round_ones[0]]:
                        if (side['kind'] == 'line' and side['cross'] and side['other'] >= count
                                and vertex in (side['path'][0], side['path'][-1])):
                            partner = peek(side['other'])
                            spot = partner[3].get(vertex) if partner is not None and len(partner) > 3 else None
                            if spot is not None:
                                way = np.array([partner[0] @ first, partner[0] @ second])
                                normal = np.array([-way[1], way[0]]) / np.linalg.norm(way)
                                spots.append((float(height_of(spot)), abs(float(normal @ (flat_of(spot)[0] - centre)))))
            if spots and max(abs(one - spots[0][0]) + abs(two - spots[0][1]) for one, two in spots) <= 1e-10 and (
                    abs(spots[0][0] - height) + abs(spots[0][1] - radius) <= RIM_FIT_MM):
                height, radius = spots[0]
        if abs(math.hypot(height - middle, radius - major) - minor) > 1e-9 or radius <= RIM_FIT_MM:
            raise _NoBand('a circle it shares does not lie on its tube', round_ones)
        for _, run in circle['runs']:
            run['height'], run['radius'] = height, radius
    # A cone is what its lowest and its highest circle say. The pieces a cone was cut into are one cone still, and
    # a cone that ends on facets may have more circles between those two, where it stops short of something that
    # is not drawn: each of those is put on the cone, at the height it has.
    cones, pieces_of = {}, defaultdict(list)
    for number in members:
        if kinds[number] == 'cone':
            pieces_of[id(candidates[number][1])].append(number)

    def ring_at(circle):
        """Height and radius of a circle as its runs have them: a torus that shares it has put them on its tube."""
        return circle['runs'][0][1]['height'], circle['runs'][0][1]['radius']

    for pieces in pieces_of.values():
        rings = sorted((circle for circle in circles if any(member in pieces for member, _ in circle['runs'])), key=ring_at)
        if len(rings) < 2 and whole:
            # Drawn whole without two circles to stand between: the cone recognition found, through the circle it has.
            surface = candidates[pieces[0]][1]             # its apex, its axis towards where it widens, its half angle
            slope = math.tan(surface.numbers[0]) * (1.0 if surface.axis @ axis > 0 else -1.0)
            height, radius = ring_at(rings[0]) if rings else (float(height_of(np.asarray(surface.point, dtype=float))), 0.0)
            heights = height_of(original[np.unique(mesh.faces[np.concatenate([candidates[number][2] for number in pieces])])])
            low, high = float(heights.min()), float(heights.max())
            narrow, wide = radius + slope * (low - height), radius + slope * (high - height)
            if high - low <= RIM_FIT_MM or min(narrow, wide) <= RIM_FIT_MM:
                raise _NoBand('it is not a cone between two circles', pieces)
            for number in pieces:
                cones[number] = (low, narrow, high, wide)
            continue
        if len(rings) < 2:
            raise _NoBand('it does not run between exactly two circles', pieces)
        (low, narrow), (high, wide) = ring_at(rings[0]), ring_at(rings[-1])
        if high - low <= RIM_FIT_MM or abs(wide - narrow) <= RIM_FIT_MM or min(narrow, wide) <= RIM_FIT_MM:
            raise _NoBand('it is not a cone between two circles', pieces)
        for circle in rings[1:-1]:
            height, measured = ring_at(circle)
            radius = narrow + (wide - narrow) * (height - low) / (high - low)
            free = not circle['round'] and all(member in pieces for member, _ in circle['runs'])
            if abs(measured - radius) > (RIM_FIT_MM if free else 1e-10):
                raise _NoBand('a circle between its ends does not lie on it',
                              sorted({member for member, _ in circle['runs'] if member in pieces}))
            if free:
                circle['radius'] = radius
                for _, run in circle['runs']:
                    run['radius'] = radius
        for number in pieces:
            if sum(1 for circle in rings if any(member == number for member, _ in circle['runs'])) < 2 and not whole:
                raise _NoBand('it does not run between exactly two circles', [number])
            cones[number] = (low, narrow, high, wide)

    level_of, ring_of = {}, {}
    for number, run in rims:
        if not run['closed']:
            for vertex in (run['path'][0], run['path'][-1]):
                if abs(level_of.setdefault(vertex, run['height']) - run['height']) > 1e-10:
                    raise _NoBand('two ends meet at different heights', [number])
                ring_of.setdefault(vertex, (run['height'], run['radius']))

    def on_surface(number, vertex):
        """Height and distance from the axis of a vertex of a side, on that member's surface."""
        height = level_of.get(vertex, float(height_of(original[vertex])))
        if kinds[number] == 'cylinder':
            return height, radii[number]
        if kinds[number] == 'cone':
            low, narrow, high, wide = cones[number]
            return height, narrow + (wide - narrow) * (height - low) / (high - low)
        if vertex in ring_of:
            return ring_of[vertex]
        middle, major, minor = tori[number]
        away = float(np.linalg.norm(flat_of(original[vertex])[0] - centre))
        reach = math.hypot(height - middle, away - major)
        return middle + minor * (height - middle) / reach, major + minor * (away - major) / reach

    pinned, turn_of, needed, nudged = {}, {}, defaultdict(set), set()
    mine = {}                                              # a corner this stack puts -> the curve it could have put it along

    def settle(vertex, locus):
        """Where a corner this stack fixes only along a curve goes, if not where the STL has it: where the corners of two
        stacks were found to meet, or where another stack has put it, when that lies on this stack's curve; else where
        the curve goes through a flat face that has the vertex on its outline (the largest that it crosses near the
        vertex), so that the face keeps its triangles there."""
        for spot in ((shared_corners or {}).get(vertex, (None,))[0], fixed.get(vertex)):
            if spot is not None and _on_locus(locus, spot):
                return np.asarray(spot, dtype=float)
        if loci is None:                                   # as before the solver: where the STL has it
            return None
        limit = min(RIM_FIT_MM, FEATURE_SHARE * size[vertex])
        for index in sorted(users.get(vertex, ()), key=lambda index: -flats[index].area):
            spot = _through_plane(locus, flats[index].normal, flats[index].origin, original[vertex])
            if spot is not None and float(np.linalg.norm(spot - original[vertex])) <= limit:
                return spot
        return None

    def side_locus(number, aim):
        """The curve along which a side's corner may lie where only the side holds it: a ruling of a cylinder or cone,
        the round of a torus's or sphere's tube at the side's angle about the axis."""
        if kinds[number] == 'cylinder':
            return 'line', solid_of(centre + radii[number] * aim, 0.0), axis
        if kinds[number] == 'cone':
            low, narrow, high, wide = cones[number]
            start, end = solid_of(centre + narrow * aim, low), solid_of(centre + wide * aim, high)
            return 'line', start, (end - start) / np.linalg.norm(end - start)
        middle, major, minor = tori[number]
        outward = aim[0] * first + aim[1] * second
        return 'circle', solid_of(centre + major * aim, middle), cross3(axis, outward) / np.linalg.norm(outward), minor

    def pin(vertex, place, height, number, locus=None):
        position = solid_of(place, height)
        known = pinned.get(vertex, fixed.get(vertex))
        if known is not None and np.abs(known - position).max() > 1e-10:
            if shared_corners is not None and loci is not None and vertex not in pinned and vertex in loci:
                # Each stack put the corner on its own curve, nearest to where the STL has it. Where the two curves meet
                # near there, both stacks put it there on their next fitting.
                spot = _meet(locus or ('point', position), loci[vertex], original[vertex])
                before, times = shared_corners.get(vertex, (None, 0))
                if (spot is not None and times < MAX_SOLVES
                        and float(np.linalg.norm(spot - original[vertex])) <= min(RIM_FIT_MM, FEATURE_SHARE * size[vertex])
                        and (before is None or np.abs(before - spot).max() > 1e-10)):
                    shared_corners[vertex] = (spot, times + 1)
                    raise _NoBand('a corner it shares with another surface is put where both meet', [number],
                                  {'solved': vertex})
            # a vertex that was only put aside for another surface's end on facets: that end gives way, not this corner
            raise _NoBand('one of its corners is held somewhere else by another surface',
                          [soft[vertex]] if soft and vertex in soft and vertex not in pinned else [number], {'vertex': vertex})
        moved = float(np.linalg.norm(position - original[vertex]))
        if moved > min(RIM_FIT_MM, FEATURE_SHARE * size[vertex]):
            raise _NoBand('a corner would have to move further than is allowed', [number],
                          {'move_mm': moved, 'smallest_thing_beside_it_mm': float(size[vertex]), 'vertex': vertex})
        pinned[vertex] = position
        mine.setdefault(vertex, locus or ('point', position))
        turn_of[vertex] = math.atan2(place[1] - centre[1], place[0] - centre[0])

    def crossing(normal, level, radius, near):
        """Where a line meets the circle of that radius about the centre, on the side nearest to `near`."""
        away = float(normal @ centre - level)
        if abs(away) >= radius:
            return None
        foot, half, along = centre - away * normal, math.sqrt(radius * radius - away * away), np.array([-normal[1], normal[0]])
        return min((foot + half * along, foot - half * along), key=lambda option: np.linalg.norm(option - near))

    def nearest(normal, level, radius):
        """The point of the circle nearest to a line that as good as touches it."""
        foot = centre - float(normal @ centre - level) * normal
        return centre + radius * (foot - centre) / np.linalg.norm(foot - centre)

    for line in lines:
        places = flat_of(original[line['vertices']]) - centre
        aim = (places / np.linalg.norm(places, axis=1)[:, None]).sum(axis=0)
        aim /= np.linalg.norm(aim)
        if np.abs(places @ np.array([-aim[1], aim[0]])).max() > RIM_FIT_MM:
            raise _NoBand('a side of it is not a straight line along the surface', line['numbers'])
        if line['on'] is not None:
            radius = radii[line['on']]
            near = centre + radius * aim
            if line['touch'] is not None:
                place = centre + line['touch'] * radius * line['wall'][0]
            elif line['held'] is not None:
                place = line['held']
            elif line['wall'] is None:
                place = near
            elif line['grazes']:                           # as good as tangent, but it could not be made exactly so
                place = nearest(*line['wall'], radius)
            else:
                place = crossing(*line['wall'], radius, near)
                if place is None and not line['beside']:
                    raise _NoBand('a wall beside it does not reach the cylinder', [line['on']])
                place = near if place is None else place
            aim = (place - centre) / np.linalg.norm(place - centre)
        elif line['axial']:
            along = np.array([-line['wall'][0][1], line['wall'][0][0]])
            aim = along if along @ aim > 0 else -along
        elif soft is not None and peek is not None:
            # The round of a tube that a fillet ends on: the fillet runs square to it. The fillet's own axis, which
            # its walls give exactly, says which way this side faces more exactly than the STL's vertices do, and
            # the corners this blend gives the fillet are then square to it to the last digit.
            across = next((run['other'] for side in line['sides'] for run in side['runs'] if run['cross'] and run['other'] >= count),
                          None)
            partner = peek(across) if across is not None else None
            if partner is not None and abs(float(partner[0] @ axis)) <= math.sin(math.radians(SQUARE_DEG)):
                way = np.array([partner[0] @ first, partner[0] @ second])
                square = np.array([-way[1], way[0]]) / np.linalg.norm(way)
                square = square if square @ aim > 0 else -square
                if np.abs(places @ np.array([-square[1], square[0]])).max() <= RIM_FIT_MM:
                    aim = square
        for side in line['sides']:
            # a round side of a torus or sphere is drawn as one arc from end to end, so only its ends are held
            stops = (side['vertices'] if kinds[side['number']] not in ('torus', 'sphere')
                     else [vertex for run in side['runs']
                           for vertex in ((run['path'][0], run['path'][-1]) if not run.get('apex')
                                          else (run['path'][0 if run['pole'] == 'end' else -1],))
                           if vertex not in side['poles']])
            for vertex in stops:
                height, away = on_surface(side['number'], vertex)
                place = centre + away * aim
                locus = None                               # the line alone holds this vertex, not where along it
                if (vertex not in level_of and not any(member == side['number'] for member, _ in cut_of.get(vertex, ()))
                        and not any(member == side['number'] for member, _ in crossed.get(vertex, ()))):
                    locus = side_locus(side['number'], aim)
                    spot = settle(vertex, locus)
                    if spot is not None:
                        place, height = flat_of(spot)[0], float(height_of(spot))
                for member, (normal, level, lean) in cut_of.get(vertex, ()):
                    if member == side['number']:           # the line ends where the slanted plane cuts it
                        height = float(level - normal @ place) / lean
                if any(member == side['number'] for member, _ in crossed.get(vertex, ())):
                    # the line ends where it goes through the cylinder across, or where a line of that one meets it
                    spot = crossing_corner(vertex, side['number'], (place, line['touch'] is not None))
                    if spot is None or float(np.linalg.norm(flat_of(spot)[0] - place)) > 1e-8:
                        raise _NoBand('a side of it does not end on the cylinder it crosses', [side['number']])
                    place, height = flat_of(spot)[0], float(height_of(spot))
                pin(vertex, place, height, side['number'], locus)
            for run in side['runs']:
                if not run['facets']:
                    continue
                # The round of a torus's tube that ends on facets: their vertices along it go a hair inside the
                # tube's circle, in its plane, as along an end on a circle about the axis.
                middle, major, minor = tori[side['number']]
                for vertex in run['path'][1:-1]:
                    gap = min(END_GAP_MM, FEATURE_SHARE * size[vertex] / 2)
                    if gap < MIN_END_GAP_MM:
                        raise _NoBand('there is too little room beside one of its ends for the thin face that closes it',
                                      [side['number']])
                    height = float(height_of(original[vertex]))
                    away = float(np.linalg.norm(flat_of(original[vertex])[0] - centre))
                    share = (minor - gap) / math.hypot(height - middle, away - major)
                    pin(vertex, centre + (major + share * (away - major)) * aim, middle + share * (height - middle), side['number'])
                    nudged.add(vertex)
            for vertex in side['poles']:                   # a pole is on the axis, whichever way the side leaves it
                middle, _, minor = tori[side['number']]
                pin(vertex, centre, middle + math.copysign(minor, float(height_of(original[vertex])) - middle), side['number'])
            for run in side['runs']:
                run['turn'] = math.atan2(aim[1], aim[0])
            for run in side['runs']:
                if 0 <= run['other'] < count and run['other'] not in aside[side['number']]:
                    for vertex in run['path']:
                        needed[vertex].add(run['other'])
    for number, run in rims:
        if run['exact']:
            for vertex in run['path']:
                needed[vertex].add(run['other'])
        if run['facets']:
            # The facets beyond keep their own straight edges. Their vertices along the end go a hair inside the
            # circle, at its height, so that the thin face between the circle and those edges has a clear outline.
            for vertex in (run['path'] if run['closed'] else run['path'][1:-1]):
                gap = min(END_GAP_MM, FEATURE_SHARE * size[vertex] / 2)   # the other half of what it may move is for the fit
                if gap < MIN_END_GAP_MM:
                    raise _NoBand('there is too little room beside one of its ends for the thin face that closes it', [number])
                near = flat_of(original[vertex])[0] - centre
                pin(vertex, centre + (run['radius'] - gap) * near / np.linalg.norm(near), run['height'], number)
                nudged.add(vertex)
        if run['closed']:
            continue
        for vertex in (run['path'][0], run['path'][-1]):   # a corner between two arcs
            if vertex in pinned:
                continue
            near = flat_of(original[vertex])[0] - centre
            near = centre + run['radius'] * near / np.linalg.norm(near)
            corner = corners.get(vertex, {'touch': None, 'wall': None})
            slanted = [plane for member, plane in cut_of.get(vertex, ()) if member == number]
            if any(member == number for member, _ in crossed.get(vertex, ())):
                # the circle ends on the cylinder across: where a side line of that one ends, or where the two cross
                spot = crossing_corner(vertex, number)
                spot = circle_crossing(vertex, number, run['height'], run['radius']) if spot is None else spot
                if (spot is None or abs(float(height_of(spot)) - run['height']) > 1e-8
                        or abs(float(np.linalg.norm(flat_of(spot)[0] - centre)) - run['radius']) > 1e-8):
                    raise _NoBand('an end of it does not run into the cylinder it crosses', [number])
                pin(vertex, flat_of(spot)[0], float(height_of(spot)), number)
                continue
            if slanted:                                    # the circle ends where a slanted cut crosses it
                normal, level, lean = slanted[0]
                length = float(np.linalg.norm(normal))
                place = (crossing(normal / length, (level - lean * run['height']) / length, run['radius'], near)
                         if length > 1e-9 else None)
                if place is None or np.linalg.norm(place - near) > RIM_FIT_MM:
                    raise _NoBand('a slanted cut does not cross the circle it ends on', [number])
            elif corner['touch'] is not None:
                place = centre + corner['touch'] * run['radius'] * corner['wall'][0]
            elif corner['wall'] is not None:
                place = nearest(*corner['wall'], run['radius'])
            else:
                options = [crossing(normal, level, run['radius'], near)
                           for normal, level in passing(vertex, run['height'], needed[vertex])]
                options = [option for option in options if option is not None and np.linalg.norm(option - near) <= RIM_FIT_MM]
                place = options[0] if options else near
                if not options:                            # the circle alone holds this corner, not where round it
                    locus = 'circle', solid_of(centre, run['height']), axis, run['radius']
                    spot = settle(vertex, locus)
                    pin(vertex, place if spot is None else flat_of(spot)[0], run['height'], number, locus)
                    continue
            pin(vertex, place, run['height'], number)

    # A corner between two slanted cuts with no line between them: where the line in which their planes meet goes
    # through the cylinder, on the side the STL has it.
    for number in members:
        for run in outlines[number]:
            if run['kind'] != 'ellipse':
                continue
            if run['other'] < count:
                for vertex in run['path']:
                    needed[vertex].add(run['other'])
            if run['closed']:
                continue
            for vertex in (run['path'][0], run['path'][-1]):
                if vertex in pinned:
                    continue
                planes = [plane for member, plane in cut_of[vertex] if member == number]
                if len(planes) == 1 and any(other['kind'] in ('mesh', 'spring', 'section') and vertex in (other['path'][0], other['path'][-1])
                                            for other in outlines[number]):
                    # the ellipse runs on into a stretch drawn on straight edges: its corner stays where the STL has it
                    # round the axis
                    normal, level, lean = planes[0]
                    near = flat_of(original[vertex])[0] - centre
                    place = centre + radii[number] * near / np.linalg.norm(near)
                    pin(vertex, place, float(level - normal @ place) / lean, number)
                    continue
                if len(planes) != 2:
                    raise _NoBand('a slanted cut ends where nothing holds its corner', [number])
                (one, one_level, one_lean), (two, two_level, two_lean) = planes
                pull = radii[number] * (one / one_lean - two / two_lean)
                gap = (one_level - one @ centre) / one_lean - (two_level - two @ centre) / two_lean
                reach = float(np.linalg.norm(pull))
                if reach < 1e-9 or abs(gap) > reach:
                    raise _NoBand('two slanted cuts of it do not meet on it', [number])
                middle, spread = math.atan2(pull[1], pull[0]), math.acos(gap / reach)
                near = flat_of(original[vertex])[0] - centre
                near = math.atan2(near[1], near[0])
                turn = min((middle + spread, middle - spread), key=lambda turn: abs(math.remainder(turn - near, TWO_PI)))
                place = centre + radii[number] * np.array([math.cos(turn), math.sin(turn)])
                pin(vertex, place, float(one_level - one @ place) / one_lean, number)

    for number in members:
        for run in outlines[number]:
            if run['kind'] == 'curve' and not run['closed'] and not all(
                    vertex in pinned for vertex in (run['path'][0], run['path'][-1])):
                raise _NoBand('a crossing curve ends where nothing holds its corner', [number])

    def turn_at(vertex):
        """The angle of a vertex about the axis: where it was put, or where the STL has it."""
        if vertex in turn_of:
            return turn_of[vertex]
        place = flat_of(original[vertex])[0] - centre
        return math.atan2(place[1], place[0])

    # how far round the axis each run goes, without the jumps of an angle
    bands = []
    for number in members:
        runs = outlines[number]
        winding = []
        for loop_index in sorted({run['loop'] for run in runs}):
            turn, total, over_pole = None, 0.0, None
            for run in (run for run in runs if run['loop'] == loop_index):
                places = flat_of(original[run['path']]) - centre
                swept = float(_wrapped(np.arctan2(places[:, 1], places[:, 0]), run['closed']).sum())
                run['jump'] = 0.0
                if run['kind'] == 'spring' and run['closed']:
                    raise _NoBand('a rolling-ball fillet goes all the way round it, which is not drawn yet', [number])
                if run['closed'] and run['kind'] == 'mesh':
                    # straight edges all the way round, or round a place that is not drawn: from its first vertex
                    run['from'] = turn_at(run['path'][0])
                    run['sweep'] = math.copysign(TWO_PI, swept) if abs(swept) >= math.pi else 0.0
                elif run['closed']:
                    run['from'], run['sweep'] = 0.0, math.copysign(TWO_PI, swept)
                    if run['kind'] == 'curve' and abs(swept) < math.pi:
                        # it comes back without going round the axis: the cylinder across makes a hole in this one
                        run['from'], run['sweep'] = float(math.atan2(places[0][1], places[0][0])), 0.0
                elif run['kind'] in ('mesh', 'spring', 'section'):
                    exact = turn_at(run['path'][-1]) - turn_at(run['path'][0])
                    run['from'] = turn_at(run['path'][0]) if turn is None else turn
                    run['sweep'] = exact + TWO_PI * round((swept - exact) / TWO_PI)
                elif run['kind'] == 'line':
                    run['from'], run['sweep'] = (run['turn'] if turn is None else turn), 0.0
                    if run.get('pole') == 'start' and turn is not None:
                        # over a pole the outline turns to another angle about the axis without going anywhere
                        if over_pole is not None:
                            raise _NoBand('its outline passes over a pole in a way that is not drawn yet', [number])
                        over_pole = run
                        run['jump'] = math.remainder(run['turn'] - turn, TWO_PI)
                        run['from'] = turn + run['jump']
                        total += run['jump']
                else:
                    exact = turn_of[run['path'][-1]] - turn_of[run['path'][0]]
                    run['from'] = turn_of[run['path'][0]] if turn is None else turn
                    run['sweep'] = exact + TWO_PI * round((swept - exact) / TWO_PI)
                turn = run['from'] + run['sweep']
                total += run['sweep']
            if over_pole is not None and abs(abs(over_pole['jump']) - math.pi) < 1e-6 and abs(total) > 1e-6:
                # half a turn can be taken either way; the way that closes the outline is the right one
                mine = [run for run in runs if run['loop'] == loop_index]
                shift = -math.copysign(TWO_PI, over_pole['jump'])
                over_pole['jump'] += shift
                for run in mine[mine.index(over_pole):]:
                    run['from'] += shift
                total += shift
            winding.append(round(total / TWO_PI))
            if abs(total - TWO_PI * winding[-1]) > 1e-9:
                raise _NoBand('its outline does not close round the axis', [number])
        # An outline that comes back without going round the axis is the edge of a patch, or of a hole in the face:
        # where a cylinder about another axis goes into this one, or a pocket is cut into it. Of several such
        # outlines the one that reaches furthest round the axis is the edge of the patch. Holes are drawn in
        # cylinders and cones.
        loops = sorted({run['loop'] for run in runs})
        reach = {}
        for loop_index in loops:
            turns = [value for run in runs if run['loop'] == loop_index for value in (run['from'], run['from'] + run['sweep'])]
            for run in (run for run in runs if run['loop'] == loop_index and run['kind'] in ('curve', 'mesh', 'spring', 'section')):
                places = flat_of(original[run['path']]) - centre
                steps = np.r_[0.0, np.cumsum(_wrapped(np.arctan2(places[:, 1], places[:, 0]), run['closed']))]
                turns += [run['from'] + float(steps.min()), run['from'] + float(steps.max())]
            reach[loop_index] = (min(turns), max(turns))
        level = [loop_index for loop_index, turns in zip(loops, winding) if turns == 0]
        rest = [turns for turns in winding if turns != 0]
        if not rest and level:
            shape = 'patch'
            holes = set(level) - {max(level, key=lambda loop_index: reach[loop_index][1] - reach[loop_index][0])}
        elif sorted(rest) == [-1, 1]:
            shape, holes = 'ring', set(level)
        else:
            raise _NoBand('its outline goes round the axis in a way that is not drawn yet', [number])
        if shape == 'ring' and any(run['kind'] in ('spring', 'section') for run in runs):
            raise _NoBand('a rolling-ball fillet runs along a ring, which is not drawn yet', [number])
        if holes and (soft is None or (kinds[number] not in ('cylinder', 'cone') and not all(
                run['kind'] in ('mesh', 'spring', 'section') for run in runs if run['loop'] in holes))):
            raise _NoBand('its outline goes round the axis in a way that is not drawn yet', [number])
        if holes and shape == 'patch':                     # each hole lies in the turn of the edge of the patch
            edge = next(loop_index for loop_index in level if loop_index not in holes)
            middle = sum(reach[edge]) / 2
            for loop_index in holes:
                shift = TWO_PI * round((middle - sum(reach[loop_index]) / 2) / TWO_PI)
                reach[loop_index] = (reach[loop_index][0] + shift, reach[loop_index][1] + shift)
                for run in runs:
                    if run['loop'] == loop_index:
                        run['from'] += shift
        ids = candidates[number][2]
        origin = solid_of(centre, 0.0)
        middles = mesh.triangles_center[ids] - origin
        middles -= np.outer(middles @ axis, axis)
        band = _Band()
        band.number, band.kind, band.faces, band.shape, band.runs, band.winding = number, kinds[number], ids, shape, runs, winding
        band.holes, band.reach = holes, reach
        band.axis, band.first, band.second, band.origin = axis, first, second, origin
        band.radius, band.cone, band.torus = radii.get(number), cones.get(number), tori.get(number)
        if band.torus:                                     # a torus faces away from the middle of its tube, not from the axis
            reach = np.maximum(np.linalg.norm(middles, axis=1), 1e-12)
            middles = (middles * ((reach - band.torus[1]) / reach)[:, None]
                       + np.outer((mesh.triangles_center[ids] - origin) @ axis - band.torus[0], axis))
        band.hole = float(np.einsum('ij,ij->i', mesh.face_normals[ids], middles).sum()) < 0
        band.pinned = {vertex: pinned[vertex] for vertex in {vertex for run in runs for vertex in run['path']} if vertex in pinned}
        band.nudged = {vertex for run in runs if run['facets'] for vertex in run['path'] if vertex in nudged}
        band.needed = needed
        bands.append(band)
    # One seam for every ring of the stack. With lines in a rim it goes in the widest gap between corners, so
    # that no line lies on it; otherwise at a corner, if there is one, that is clear of all the others.
    rings = [band for band in bands if band.shape == 'ring']
    corners = sorted(math.remainder(run['from'], TWO_PI) for band in rings for run in band.runs if not run['closed'])
    if not corners:
        seam = 0.0
    elif any(run['kind'] == 'line' for band in rings for run in band.runs):
        gaps = np.diff(np.r_[corners, corners[0] + TWO_PI])
        widest = int(np.argmax(gaps))
        seam = corners[widest] + gaps[widest] / 2 if gaps[widest] > 1e-3 else None
    else:
        seam = next((turn for turn in corners if all(abs(math.remainder(other - turn, TWO_PI)) < 1e-10
                                                     or abs(math.remainder(other - turn, TWO_PI)) > 1e-4 for other in corners)), None)
    # A crossing curve is drawn in one piece, so the seam must not lie on one: neither on a hole that the cylinder
    # across makes in a ring, nor on a curve that runs from corner to corner.
    busy = []
    for band in rings:
        busy += [(band.reach[loop_index][0] - 1e-3, band.reach[loop_index][1] + 1e-3) for loop_index in band.holes]
        for run in band.runs:
            if run['kind'] == 'curve' and not run['closed'] and run['loop'] not in band.holes:
                places = flat_of(original[run['path']]) - centre
                steps = np.r_[0.0, np.cumsum(_wrapped(np.arctan2(places[:, 1], places[:, 0])))]
                busy.append((run['from'] + float(steps.min()) - 1e-3, run['from'] + float(steps.max()) + 1e-3))

    def clear(turn):
        return all((turn - low) % TWO_PI > high - low for low, high in busy)

    if busy and (seam is None or not clear(seam)):
        marks = sorted({value % TWO_PI for value in corners} | {value % TWO_PI for span in busy for value in span})
        gaps = [(marks[(index + 1) % len(marks)] - mark) % TWO_PI or TWO_PI for index, mark in enumerate(marks)]
        seam = None
        for gap, mark in sorted(zip(gaps, marks), reverse=True):
            if gap > 1e-3 and clear(mark + gap / 2):
                seam = mark + gap / 2
                break
    for band in bands:
        band.seam_stops, band.seam_turns = {}, {}
    if any(run['kind'] == 'mesh' and run['loop'] not in band.holes for band in rings for run in band.runs):
        # A stretch on straight edges can only meet the seam at one of its vertices. The seam goes where every outline
        # of every ring has a vertex there or an arc or ellipse it can be cut on, clear of lines, holes and curves.
        # Where an outline is all straight edges and has no vertex at that angle, the seam meets it at its vertex
        # nearest to it: the seam then runs across the surface at a slant, exactly on it all the same.
        lines_at = [run['from'] for band in rings for run in band.runs if run['kind'] == 'line']

        def free(turn):
            return clear(turn) and not any(abs(math.remainder(turn - other, TWO_PI)) < 1e-4 for other in lines_at)

        def spanned(band, loop_index, turn):
            """Whether a straight edge of a stretch of this outline passes the angle without ending there."""
            for run in band.runs:
                if run['loop'] != loop_index or run['kind'] != 'mesh':
                    continue
                path = run['path'] + (run['path'][:1] if run['closed'] else [])
                for one, two in zip(path, path[1:]):
                    one, two = (math.remainder(turn_at(vertex) - turn, TWO_PI) for vertex in (one, two))
                    if abs(one) > 1e-9 and abs(two) > 1e-9 and one * two < 0 and abs(one - two) < math.pi:
                        return True
            return False

        def cuttable(band, loop_index, turn):
            for run in band.runs:
                if run['loop'] == loop_index and run['kind'] in ('arc', 'ellipse'):
                    if run['closed']:
                        return True
                    low, high = sorted((run['from'], run['from'] + run['sweep']))
                    if 1e-6 < (turn - low) % TWO_PI < high - low - 1e-6:
                        return True
            return False

        def stop_at(band, loop_index, turn):
            """Where an outline meets a seam at `turn`: (its vertex there, or None where an arc is cut there, and the angle).
            None when it cannot."""
            mine = sorted(((abs(math.remainder(turn_at(vertex) - turn, TWO_PI)), vertex) for run in band.runs
                           if run['loop'] == loop_index and run['kind'] == 'mesh' for vertex in run['path']))
            if mine and mine[0][0] < 1e-9 and not spanned(band, loop_index, turn):
                return mine[0][1], turn
            if cuttable(band, loop_index, turn):
                return None, turn
            for _, vertex in mine:
                angle = turn + math.remainder(turn_at(vertex) - turn, TWO_PI)
                if free(angle) and not spanned(band, loop_index, angle):
                    return vertex, angle
            return None

        outlines_of = [(band, loop_index) for band in rings
                       for loop_index in sorted({run['loop'] for run in band.runs} - band.holes)]
        options = sorted({turn_at(vertex) for band in rings for run in band.runs
                          if run['kind'] == 'mesh' and run['loop'] not in band.holes for vertex in run['path']},
                         key=lambda turn: abs(math.remainder(turn - (seam or 0.0), TWO_PI)))[:32]
        chosen = None
        for turn in ([seam] if seam is not None else []) + options:
            if not free(turn):
                continue
            stops, slant = {}, 0.0
            for band, loop_index in outlines_of:
                found = stop_at(band, loop_index, turn)
                if found is None:
                    break
                if found[0] is not None:
                    stops[(band.number, loop_index)] = found
                slant = max(slant, abs(found[1] - turn))
            else:
                if chosen is None or slant < chosen[2]:
                    chosen = (turn, stops, slant)
                if slant == 0.0:
                    break
        if chosen is None:
            raise _NoBand('no seam can be put where its stretches on straight edges have a vertex', [band.number for band in rings])
        seam = chosen[0]
        for (number, loop_index), (vertex, angle) in chosen[1].items():
            band = next(band for band in rings if band.number == number)
            band.seam_stops[loop_index], band.seam_turns[loop_index] = vertex, angle
    if seam is None:
        raise _NoBand('there is no clear place for its seam', [band.number for band in rings])
    for band in bands:
        band.seam = seam
    if loci is not None:
        # A corner another stack had put already is held by both now: it may no longer move along either curve, unless
        # both put it on one line (two cylinders that share a ruling).
        for vertex, locus in mine.items():
            theirs = loci.get(vertex)
            same = (vertex in fixed and theirs is not None and theirs[0] == 'line' and locus[0] == 'line'
                    and abs(abs(float(theirs[2] @ locus[2])) - 1) < 1e-12 and _on_locus(theirs, locus[1]))
            loci[vertex] = locus if vertex not in fixed or same else ('point', np.asarray(fixed[vertex], dtype=float))
    return bands, pinned


# ------------------------------------------------------------------- the plan

def _blend_radii(live, outlines, candidates, count):
    """One radius for each run of blends: a fillet and the torus it runs into must agree on it exactly."""
    parent = {number: number for number in live}

    def root(number):
        while parent[number] != number:
            parent[number] = parent[parent[number]]
            number = parent[number]
        return number

    def radius_of(number):
        kind, surface, _ = candidates[number]
        return float(surface.radius if kind == 'cylinder' else surface.numbers[-1])

    for number in live:
        for run in outlines[number]:
            if run['cross'] or (run['kind'] == 'ellipse' and run['other'] >= count):   # also two fillets that meet in a mitre
                parent[root(number)] = root(live[run['other'] - count])
            elif run['kind'] == 'arc' and run['other'] >= count:
                # a sphere that ends a cylinder of its own radius: the ball end of a channel, the corner of three fillets
                other = live[run['other'] - count]
                if ({candidates[number][0], candidates[other][0]} == {'sphere', 'cylinder'}
                        and abs(radius_of(number) - radius_of(other)) <= RIM_FIT_MM):
                    parent[root(number)] = root(other)
    chains = defaultdict(list)
    for number in live:
        chains[root(number)].append(number)
    radii = {}
    for chain in chains.values():
        if len(chain) < 2:
            continue
        sizes = sorted((radius_of(number), len(candidates[number][2])) for number in chain)
        half, counted = sum(weight for _, weight in sizes) / 2, 0
        for radius, weight in sizes:                       # the radius in the middle, counted by triangles
            counted += weight
            if counted >= half:
                break
        for number in chain:
            radii[number] = radius
    return radii


class _State:
    """What has been learnt about a part so far and is kept to on the next try."""

    def __init__(self, mesh, groups):
        self.removed = [set() for _ in groups]         # per flat group, the triangles it has given up
        self.frozen = np.zeros(len(mesh.vertices), dtype=bool)
        self.dropped = {}                              # curved patch -> why it stays faceted
        self.cut = {}                                  # curved patch that was cut down to what can be drawn -> (why, triangles given up)
        self.depth = {}                                # a patch that is what is left of another -> how often it was cut down
        self.stripped = set()                          # patches that are what is left after strips were taken off: not done twice
        self.nibbled = {}                              # a patch that is what is left of one cut back from a corner -> how often
        # a patch that gave up its ends on facets or its ellipses over corners that could not be met -> (why, those corners)
        self.corners = {}
        self.candidates = self.across = None           # set by _plan: what a patch is cut back from, and across what
        # (flat group, triangles it gave up, the curved patches that had moved that corner, which of them were drawn
        # without ellipses or without ends on facets then)
        self.blamed = []
        self.asked = Counter()                         # flat group -> how often the kernel has rejected its face
        self.slanted = True                            # whether cylinders may end in ellipses at all
        self.crossing = True                           # whether cylinders may share the curves in which they cross at all
        self.plain = set()                             # curved patches whose slanted ends could not be drawn: tried again without
        self.ends = True                               # whether cylinders and cones may end on facets at all
        self.whole = False                             # whether a patch is drawn whole, on the straight edges of what lies beyond
        self.loose = set()                             # patches drawn with all of their outline on such edges
        self.exact = set()                             # patches that could not be drawn whole: drawn as before, cut down
        self.fit_limit = 0.0                           # how far a named patch's facets may lie off its surface for it to be drawn whole
        self.recognised = set()                        # id() of the surfaces recognition found, which are trusted
        self._fits = {}                                # a patch -> how far its facets lie off its surface at most
        self.blunt = set()                             # curved patches whose ends on facets could not be closed: tried again without
        self.fresh = set()                             # patches that have a second chance coming from the attempt now running
        self.mates = {}                                # in the latest plan: a patch -> the patches fitted with it about one axis
        self.oval = set()                              # in the latest plan: the patches that end in ellipses
        self.ended = set()                             # in the latest plan: the patches that end on facets
        self.why_eased = {}                            # a patch tried again without ends on facets or ellipses -> what went wrong first
        self.solved = {}                               # a corner two stacks share -> (where their curves meet, how often found)
        self.meshed = defaultdict(dict)                # a patch -> {corner: 1 the shorter run there, 2 every run there} on straight edges
        self.thinned = set()                           # in the latest plan: patches with a one-edge end drawn on the facet's edge
        self.thick = set()                             # patches that close every end on facets with a thin face, as before
        self.sparing = {}                              # a patch -> Counter of the corners it drew on straight edges for small flat faces
        self.unspared = set()                          # patches that gave those back: there, the small flat faces give up triangles
        self.placed = {}                               # for _place: what a vertex came to, by everything that decides it
        self.outlined = {}                             # for _outline_reused: outlines by everything they read
        self._faces = mesh.faces
        self._points = np.asarray(mesh.vertices, dtype=float)
        self._incident = None

    @property
    def trimmed(self):
        return sum(len(given_up) for given_up in self.removed)

    def may_be_whole(self, number):
        """Whether a patch may be drawn whole: where patches are, on a surface recognition found, or on one the search
        for blends named whose own facets lie close to it."""
        if not self.whole or number in self.exact:
            return False
        if id(self.candidates[number][1]) in self.recognised or self.candidates[number][0] == 'pipe':
            return True                                # a rolling-ball fillet was checked on every vertex when found
        if number not in self._fits:
            kind, surface, ids = self.candidates[number]
            corners = self._points[self._faces[ids]]
            places = np.concatenate([corners, (corners + corners[:, [1, 2, 0]]) / 2, corners.mean(axis=1, keepdims=True)],
                                    axis=1).reshape(-1, 3)
            if kind == 'cylinder':
                offset = places - surface.point
                gaps = np.linalg.norm(offset - np.outer(offset @ surface.axis, surface.axis), axis=1) - surface.radius
            else:
                gaps = surface.distance(places)
            self._fits[number] = float(np.abs(gaps).max()) if len(gaps) else 0.0
        return self._fits[number] <= self.fit_limit

    def may_spare(self, number, vertex, more=()):
        """Whether a patch can draw its runs at a corner on straight edges so that a small flat face beside it keeps its
        triangles there: only as one more corner drawn so (besides the corners `more` it is to draw so already), never
        by being eased any further."""
        if (number in self.unspared or number in self.loose or number in self.dropped or number in self.exact
                or not self.may_be_whole(number)):
            return False
        mine = self.meshed.get(number, {})
        return mine.get(vertex, 0) < 2 and len(set(mine) | set(more) | {vertex}) <= MAX_MESHED

    def unspare(self, number):
        """Take back the corners a patch drew on straight edges for small flat faces (see may_spare), when it is to be
        eased further: it is first tried as it was without them. True when there were any."""
        given = self.sparing.pop(number, None)
        if not given:
            return False
        mine = self.meshed[number]
        for vertex, times in given.items():
            left = mine.get(vertex, 0) - times
            if left > 0:
                mine[vertex] = left
            else:
                mine.pop(vertex, None)
        self.unspared.add(number)
        self.fresh.add(number)
        return True

    def give_up(self, number, reason, keep=False, corners=None, loosen=True, exactly=False, at=None, spare=False):
        """Leave a curved patch faceted. With `keep`, an earlier reason stands.

        While the patch, or one fitted with it about the same axis, still ends on facets or in ellipses,
        nothing is left faceted yet. Those patches are tried once more without: first without their ends on
        facets, then without their ellipses, as they were drawn before either was possible. The rest is
        looked at again after that.

        Where patches are drawn whole (`whole`), a patch is then tried once more with all of its outline on
        the straight edges of what lies beyond: nothing of it has to be put anywhere exactly. Not when what
        went wrong is a gap too large for an edge beside it (`loosen` False): more such edges do not help;
        it is cut back from that vertex instead. If it cannot be drawn whole at all, it is drawn as it was
        before patches could be: cut down to what can be drawn exactly. With `exactly`, at once: where a
        surface drawn whole bulges past its facets into something close by, as the self-check finds.

        `corners` names the vertices that could not be put where the patch needs them, when that is what
        went wrong. A patch that cannot be drawn without its ends on facets either is then not left faceted
        whole: it is cut back from those corners, and the rest is tried as it was.

        `at` names the vertices where it went wrong, when that is known. A patch drawn whole then first draws
        only the runs through those vertices on straight edges, and keeps the rest of its outline exact: a corner
        that no exact curve of it can reach should not cost it its exact curves everywhere else. Up to
        MAX_MESHED such corners; after that, and where nothing names the place, as before.
        """
        if number in self.fresh:                       # it has its second chance coming: nothing more to give up yet
            return
        if spare:                                      # for a small flat face beside it: one more corner on straight edges
            mine, given = self.meshed[number], self.sparing.setdefault(number, Counter())
            for vertex in {int(vertex) for vertex in at}:
                mine[vertex] = mine.get(vertex, 0) + 1
                given[vertex] += 1
            self.fresh.add(number)
            self.why_eased.setdefault(number, reason)
            return
        if exactly and self.unspare(number):
            return
        if exactly and number not in self.dropped and self.may_be_whole(number):
            self.exact.add(number)
            self.fresh.add(number)
            self.why_eased.setdefault(number, reason)
            return
        if number in self.thinned and number not in self.thick:
            self.thick.add(number)                     # first as before: every end on facets closed by a thin face
            self.fresh.add(number)
            return
        if at and loosen and number not in self.loose and number not in self.dropped and self.may_be_whole(number):
            mine = self.meshed[number]
            more = {int(vertex) for vertex in at if mine.get(int(vertex), 0) < 2}
            if more and len(set(mine) | more) <= MAX_MESHED:
                for vertex in more:                    # first the shorter run at the corner, then every run there
                    mine[vertex] = mine.get(vertex, 0) + 1
                self.fresh.add(number)
                self.why_eased.setdefault(number, reason)
                return
        if self.unspare(number):                       # before it is eased any further
            return
        mates = self.mates.get(number, (number,))
        eased = [number] if number in self.ended and number not in self.blunt else []      # its own ends on facets first
        eased = eased or [mate for mate in mates if mate in self.ended and mate not in self.blunt]
        if eased:
            self.blunt.update(eased)
        else:
            eased = [mate for mate in mates if mate in self.oval and mate not in self.plain]
            self.plain.update(eased)
        if eased:
            self.fresh.update(eased, mates)
            for mate in eased:
                self.why_eased.setdefault(mate, reason)
            if corners and number in eased:
                self.corners.setdefault(number, (reason, list(corners)))
        elif loosen and number not in self.loose and number not in self.dropped and self.may_be_whole(number):
            self.loose.add(number)
            self.fresh.add(number)
            self.why_eased.setdefault(number, reason)
        elif corners and not loosen and self.may_be_whole(number) and self.cut_back(number, reason, corners):
            pass                                       # a gap too large beside a short edge: the rest is still drawn whole
        elif number not in self.dropped and self.may_be_whole(number):
            self.exact.add(number)                     # as it was drawn before patches could be drawn whole
            self.fresh.add(number)
            self.why_eased.setdefault(number, reason)
        elif corners and self.cut_back(number, reason, corners):
            pass
        elif keep:
            self.dropped.setdefault(number, reason)
        else:
            self.dropped[number] = reason

    def cut_back(self, number, reason, vertices):
        """Cut a curved patch back from corners that cannot be put where they belong. True when that was done.

        One corner that cannot be met should not cost the whole of a large patch. The triangles of the
        patch at those vertices are given up, and what is left goes on as patches of its own, which end
        on facets there. Only where surfaces may end on facets at all, only while most of the patch is
        left, and only a few times over.
        """
        if number in self.cut:                             # cut back already in this attempt
            return True
        candidates = self.candidates
        if (candidates is None or not self.ends or number in self.fresh or number in self.dropped
                or self.nibbled.get(number, 0) >= MAX_CORNER_CUTS):
            return False
        kind, surface, ids = candidates[number]
        if kind == 'sphere':
            return False
        gone = np.isin(self._faces[ids], np.asarray(sorted({int(vertex) for vertex in vertices}), dtype=int)).any(axis=1)
        pieces = [np.asarray(sorted(piece), dtype=int) for piece in _pieces(ids[~gone], self.across) if len(piece) >= MIN_CLEAR]
        kept = sum(len(piece) for piece in pieces)
        if not gone.any() or 2 * kept < len(ids):
            return False
        self.cut[number] = (reason, len(ids) - kept)
        for piece in pieces:
            self.depth[len(candidates)] = self.depth.get(number, 0) + 1
            self.nibbled[len(candidates)] = self.nibbled.get(number, 0) + 1
            if number in self.stripped:
                self.stripped.add(len(candidates))
            if number in self.exact:
                self.exact.add(len(candidates))
            candidates.append((kind, surface, piece))
        return True

    def restore(self):
        """Give a flat face back what it gave up at a corner that a curved patch had moved, once that patch is not drawn,
        or is drawn again without the ellipses or the end on facets that had put the corner there."""
        kept = []
        for group, given_up, movers, eased_then in self.blamed:
            if all(number in self.dropped or (self.ends and number in self.cut)
                   or (number in self.plain and (number, 'plain') not in eased_then)
                   or (number in self.blunt and (number, 'blunt') not in eased_then)
                   or (number in self.loose and (number, 'loose') not in eased_then)
                   or (number in self.exact and (number, 'exact') not in eased_then) for number in movers):
                self.removed[group].difference_update(given_up)
            else:
                kept.append((group, given_up, movers, eased_then))
        self.blamed = kept

    def triangles_at(self, vertex):
        if self._incident is None:
            self._incident = defaultdict(list)
            for face, corners in enumerate(self._faces.tolist()):
                for corner in corners:
                    self._incident[corner].append(face)
        return self._incident[vertex]

    def release(self, flats, bands, owner, vertices, reason, last=False):
        """Leave these vertices where the STL has them: flat regions give them up, curved faces there stay faceted.

        A surface drawn whole that meets something there gives up its end on facets first, if it has one: the thin
        face that closes such an end can be what meets something. Otherwise, and in the check's last round (`last`)
        always, it is drawn as before at once. Easing its ellipses or cutting it back at those corners only moves
        the place where it meets something, and the check runs out of rounds.

        Where a patch there drew corners on straight edges for small flat faces (see may_spare), those are taken back
        first, and nothing else is given up this round: True is then returned, and the round does not count."""
        spared = {bands[owner[face] - len(flats)].number for vertex in vertices for face in self.triangles_at(vertex)
                  if owner[face] >= len(flats)}
        spared = [number for number in sorted(spared) if self.sparing.get(number)]
        if spared:
            for number in spared:
                self.unspare(number)
            return True
        at = defaultdict(list)
        for vertex in vertices:
            self.frozen[vertex] = True
            for face in self.triangles_at(vertex):
                region = owner[face]
                if 0 <= region < len(flats):
                    self.removed[flats[region].group].add(face)
                elif region >= len(flats) and vertex not in at[bands[region - len(flats)].number]:
                    at[bands[region - len(flats)].number].append(vertex)
        for number, mine in at.items():
            ended = not last and number in self.ended and number not in self.blunt
            self.give_up(number, reason, True, mine, loosen=False, exactly=not ended)
        return False


def _plan(mesh, groups, planes, candidates, across, table, state):
    """Settle which triangles each region keeps and where every vertex sits. Returns (flats, bands, owner, points)."""
    faces, original = mesh.faces, np.asarray(mesh.vertices, dtype=float)
    state.candidates, state.across = candidates, across
    for attempt in range(400):
        checkpoint()
        state.fresh.clear()
        state.restore()
        live = [number for number in range(len(candidates)) if number not in state.dropped and number not in state.cut]
        blocked = np.zeros(len(faces), dtype=bool)
        for number in live:
            blocked[candidates[number][2]] = True
        flats = _flats(mesh, groups, planes, across, state.removed, blocked, table if state.ends else None)
        owner = np.full(len(faces), -1)
        for index, flat in enumerate(flats):
            owner[flat.faces] = index
        for position, number in enumerate(live):
            owner[candidates[number][2]] = len(flats) + position
        size = _feature_sizes(original, faces, across, owner)
        _sphere_axes(live, candidates, owner, across, flats)
        users = defaultdict(set)
        for index, flat in enumerate(flats):
            for loop in flat.loops:
                for vertex in loop:
                    users[vertex].add(index)
        outlines, others = {}, [candidates[number] for number in live]
        for number in live:
            try:
                outlines[number] = _outline_reused(state.outlined, candidates[number], mesh, original, owner, flats,
                                                   table, others, not state.slanted or number in state.plain,
                                                   state.ends and number not in state.blunt, state.crossing,
                                                   state.may_be_whole(number),
                                                   state.may_be_whole(number) and number in state.loose,
                                                   dict(state.meshed.get(number, {})), number not in state.thick)
            except _NoBand as exc:
                corner = state.corners.pop(number, None)
                if corner is not None and state.cut_back(number, *corner):
                    continue                           # it had given up its ends over a corner: cut back from that instead
                detail, depth, clear, strips = exc.detail or {}, state.depth.get(number, 0), [], False
                free = state.ends and number not in state.blunt     # it may end on facets: more of it can be kept
                if detail.get('teeth') and free:           # first the single triangles that stick out of its outline
                    clear = _without_all_teeth(candidates[number], mesh, original, owner, flats, table, others,
                                               not state.slanted or number in state.plain, across, detail['teeth'])
                elif detail.get('teeth') and depth < MAX_TRIMS:
                    clear = _without_teeth(candidates[number], across, table, detail['teeth'])
                elif detail.get('spoiled') and (number not in state.stripped if free else depth == 0):
                    # then, once, the strips that run into what cannot be drawn
                    clear, strips = _clear_strips(candidates[number], mesh, original, across, detail['spoiled']), True
                if clear:                              # what is left goes on as patches of its own
                    state.cut[number] = (str(exc), len(candidates[number][2]) - sum(len(piece) for piece in clear))
                    for piece in clear:
                        state.depth[len(candidates)] = depth + 1
                        if number in state.nibbled:        # how often it was cut back from a corner goes with what is left
                            state.nibbled[len(candidates)] = state.nibbled[number]
                        if number in state.exact:          # and that it could not be drawn whole
                            state.exact.add(len(candidates))
                        if strips or number in state.stripped:
                            state.stripped.add(len(candidates))
                        candidates.append((candidates[number][0], candidates[number][1], piece))
                else:
                    state.dropped[number] = str(exc)
        if len(outlines) != len(live):
            continue
        if state.whole:
            # A stretch one surface draws on the straight edges of what lies beyond is drawn so by the surface beyond
            # as well, whatever that one would have made of it: both sides share the same edges.
            region = {number: len(flats) + position for position, number in enumerate(live)}
            meshed = [(number, run) for number in live for run in outlines[number]
                      if run['kind'] == 'mesh' and run['other'] >= len(flats)]
            poled = set()
            while meshed:
                number, run = meshed.pop()
                partner, mine = live[run['other'] - len(flats)], set(run['path'])
                for theirs in outlines[partner]:
                    if (theirs['kind'] != 'mesh' and theirs['beyond'] == region[number]
                            and len(mine.intersection(theirs['path'])) >= 2):
                        if theirs['pole']:                 # over a pole: not drawn on straight edges
                            poled.add(partner)
                            continue
                        theirs.update({'kind': 'mesh', 'other': theirs['beyond'], 'facets': False, 'cross': False,
                                       'whole': None, 'apex': False})
                        meshed.append((partner, theirs))
            if poled:
                for number in poled:
                    state.dropped[number] = 'its outline passes over a pole, which is not drawn on straight edges yet'
                continue
        # surfaces that share an arc stand on one axis and are fitted together
        parent = {number: number for number in live}

        def root(number):
            while parent[number] != number:
                parent[number] = parent[parent[number]]
                number = parent[number]
            return number

        for number in live:
            for run in outlines[number]:
                if run['kind'] == 'arc' and run['other'] >= len(flats) and not run['cross']:
                    parent[root(number)] = root(live[run['other'] - len(flats)])
        stacks = defaultdict(list)
        for number in live:
            stacks[root(number)].append(number)
        blends = _blend_radii(live, outlines, candidates, len(flats))
        state.mates = {number: tuple(stack) for stack in stacks.values() for number in stack}
        state.oval = {number for number in live if any(run['kind'] in ('ellipse', 'curve') for run in outlines[number])}
        state.ended = {number for number in live if any(run['facets'] for run in outlines[number])}
        state.thinned = {number for number in live if any(run.get('thin') for run in outlines[number])}
        by_number, pinned, pinned_by = {}, {}, defaultdict(list)
        # A torus or a sphere goes before the fillets that run into it: they end where it has put its corners.
        # Spheres were given their axes in one fixed order of directions, and the stacks are fitted in that order.
        def turn_of_stack(stack):
            kinds = {candidates[number][0] for number in stack}
            return (0 if 'torus' in kinds else 1 if 'sphere' in kinds else 2,
                    _direction_rank(candidates[stack[0]][1].axis) if 'torus' not in kinds else (),
                    -sum(len(candidates[number][2]) for number in stack))

        sections = {}                                  # a stack -> the exact axis and radius of each member, once worked out

        soft = {}                                      # a vertex put aside along an end on facets -> the patch that ends there
        loose = {}                                     # as `sections`, for stacks that only fit where walls may give way

        def peek(region, lenient=False):
            """The exact axis, a point on it and the radius of the cylinder that owns a region, before its stack is fitted.
            With `lenient`, also as that stack stands where a wall beside a cylinder may give way to it."""
            number = live[region - len(flats)]
            key = root(number)
            if key not in sections:
                try:
                    sections[key] = _fit_stack(stacks[key], outlines, candidates, mesh, original, flats, users, size, pinned,
                                               blends, None, True, whole=state.whole)
                except _NoBand:
                    sections[key] = {}
            if lenient and state.ends and number not in sections[key]:
                if key not in loose:
                    try:
                        loose[key] = _fit_stack(stacks[key], outlines, candidates, mesh, original, flats, users, size, pinned,
                                                blends, None, True, soft, whole=state.whole)
                    except _NoBand:
                        loose[key] = {}
                return loose[key].get(number)
            return sections[key].get(number)

        failed = set()                                 # the patches that could not be fitted in this attempt
        loci = {}                                      # a corner put by a stack -> the curve that stack could have put it along
        queue, put_off = sorted(stacks.values(), key=turn_of_stack), set()
        while queue:
            stack = queue.pop(0)
            try:
                if candidates[stack[0]][0] == 'pipe':  # nothing to fit: it follows its two cylinders
                    bands, pins = [_pipe_band(stack[0], outlines[stack[0]], candidates, mesh, live, len(flats))], {}
                else:
                    bands, pins = _fit_stack(stack, outlines, candidates, mesh, original, flats, users, size, pinned, blends,
                                             peek, False, soft if state.ends else None, whole=state.whole, loci=loci,
                                             shared_corners=state.solved)
            except _NoBand as exc:
                detail, numbers = exc.detail or {}, list(exc.numbers or stack)
                if detail.get('solved') is not None:
                    # A corner shared with another stack was found where both stacks' curves meet: nothing is wrong with
                    # either. The plan is made again, and both put the corner there.
                    failed.update(numbers)
                    continue
                waits = detail.get('waits_for')
                partner = None if waits is None or not (state.ends or detail.get('crossing')) else live[waits - len(flats)]
                if partner is not None and partner in failed:
                    # The blend this fillet runs into, or the cylinder this one crosses, could not be fitted just now.
                    # What becomes of that comes first: if it stays faceted, this one ends on its facets or is cut
                    # back from them, and nothing is wrong with this one.
                    failed.update(numbers)
                    continue
                if partner is not None and detail.get('crossing') and partner not in by_number and id(stack) not in put_off:
                    put_off.add(id(stack))             # the cylinder across has its turn first; then this one again
                    queue.append(stack)
                    continue
                failed.update(numbers)
                for number in numbers:
                    if detail.get('sure') and not state.whole:      # nothing it could be drawn without would change that
                        state.dropped[number] = str(exc)
                    else:
                        state.give_up(number, str(exc), corners=None if detail.get('vertex') is None else [detail['vertex']],
                                      loosen=not detail.get('gap'),
                                      at=detail.get('at') or (None if detail.get('vertex') is None else [detail['vertex']]))
                continue
            sections[root(stack[0])] = {band.number: (band.axis, band.origin, band.radius, {}) for band in bands}
            pinned.update(pins)
            for band in bands:
                by_number[band.number] = band
                for vertex in band.pinned:
                    pinned_by[vertex].append(band.number)
                for vertex in band.nudged:
                    soft[vertex] = band.number
        if len(by_number) != len(live):
            continue
        bands = [by_number[number] for number in live]
        _settle_pipe_corners(bands, len(flats), pinned, loci, original, size)
        points, missed = _place(original, flats, users, size, state.frozen, pinned, state.placed)
        # a triangle that stays must not be turned over or flattened by the moves
        loose = np.flatnonzero(owner < 0)
        before, after = original[faces[loose]], points[faces[loose]]
        normal_before = np.cross(before[:, 1] - before[:, 0], before[:, 2] - before[:, 0])
        normal_after = np.cross(after[:, 1] - after[:, 0], after[:, 2] - after[:, 0])
        turned = np.einsum('ij,ij->i', normal_before, normal_after) <= 0.25 * np.einsum('ij,ij->i', normal_before, normal_before)
        moved = np.any(after != before, axis=(1, 2))
        spoiled = np.unique(faces[loose[turned & moved]])
        if len(spoiled):
            held = [vertex for vertex in spoiled.tolist() if vertex in pinned]
            turning = defaultdict(list)
            for vertex in held:
                for number in pinned_by[vertex]:
                    turning[number].append(vertex)
            for number, corners in turning.items():
                state.give_up(number, 'moving one of its corners would turn a triangle beside it over', corners=corners,
                              at=corners)
            if held or not state.frozen[spoiled].all():
                state.frozen[spoiled] = True
                continue
        if not missed:
            return flats, bands, owner, points
        off = defaultdict(list)                        # a curved patch -> its corners that a flat face it rests on misses
        for index, vertex in missed:
            for number in pinned_by.get(vertex, ()):
                if index in by_number[number].needed.get(vertex, ()) and vertex not in off[number]:
                    off[number].append(vertex)
        for number, corners in off.items():
            state.give_up(number, 'a flat face it rests on is not exactly on one of its corners', corners=corners, at=corners)
        spared, crisp = defaultdict(set), {}           # a patch -> the corners it draws on straight edges for small flat faces

        def is_crisp(index):
            """Whether a flat face meets every flat face and facet beside it at a crease, as a chamfer does, and not
            smoothly, as a strip of facets standing in for a curved surface does."""
            if index not in crisp:
                ids = flats[index].faces
                beside = across[ids].ravel()
                beside = beside[(owner[beside] != index) & (owner[beside] < len(flats))]
                crisp[index] = bool(len(beside) == 0 or float(np.abs(mesh.face_normals[beside] @ flats[index].normal).max())
                                    <= math.cos(math.radians(CREASE_DEG)))
            return crisp[index]

        for index, vertex in missed:
            resting = [number for number in pinned_by.get(vertex, ()) if index in by_number[number].needed.get(vertex, ())]
            if not resting:                            # the flat region gives up the triangles at that vertex
                mine = (flats[index].faces.tolist() if attempt >= 300
                        else [face for face in state.triangles_at(vertex) if owner[face] == index])
                movers = [number for number in pinned_by.get(vertex, ()) if state.may_spare(number, vertex, spared[number])]
                if SPARE and attempt < 300 and movers and 4 * len(mine) >= len(flats[index].faces) and is_crisp(index):
                    # A small flat face, a chamfer strip say, would lose much of itself to a corner that a curved patch
                    # put off its plane: the patch draws its runs at that corner on straight edges instead, so that the
                    # corner goes where the flat faces put it.
                    if _DEBUG_SPARED is not None:
                        ids = flats[index].faces
                        beside = across[ids].ravel()
                        beside = beside[(owner[beside] != index) & (owner[beside] < len(flats))]
                        nearest = float(np.abs(mesh.face_normals[beside] @ flats[index].normal).max()) if len(beside) else 0.0
                        _DEBUG_SPARED.append((float(flats[index].area), len(flats[index].faces), len(mine), vertex,
                                              math.degrees(math.acos(min(1.0, nearest)))))
                    for number in movers:
                        spared[number].add(vertex)
                    continue
                state.removed[flats[index].group].update(mine)
                if pinned_by.get(vertex):              # a corner a curved patch moved: undone if that patch is not drawn after all
                    state.blamed.append((flats[index].group, tuple(mine), tuple(pinned_by[vertex]),
                                         frozenset([(number, 'plain') for number in pinned_by[vertex] if number in state.plain]
                                                   + [(number, 'blunt') for number in pinned_by[vertex] if number in state.blunt]
                                                   + [(number, 'loose') for number in pinned_by[vertex] if number in state.loose]
                                                   + [(number, 'exact') for number in pinned_by[vertex] if number in state.exact])))
        for number, corners in spared.items():         # all of a patch's corners at once: one more attempt, not one each
            if corners:
                state.give_up(number, 'a small flat face beside it would lose its triangles at a corner', at=sorted(corners),
                              spare=True)
    raise RuntimeError('The regions did not settle.')


def _interfering(shape, points):
    """Mesh vertices at the places where the kernel's own check finds the surface meeting itself.

    This is the check the final referee applies to the reopened STEP: no edge too short for its
    tolerances, and no vertex, edge or face touching another it is not joined to.
    """
    from OCP.BRep import BRep_Tool
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Check
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_VERTEX
    from OCP.TopoDS import TopoDS
    from scipy.spatial import cKDTree

    from .rebuild_kernel import _subshapes, self_check

    check = self_check(shape)                          # on all threads; the vertices are sorted below, so order is moot
    if check.IsValid():
        return []
    places = []
    for item in check.Result():
        faulty = list(item.GetFaultyShapes1()) + list(item.GetFaultyShapes2())
        small = [part for part in faulty if part.ShapeType() in (TopAbs_VERTEX, TopAbs_EDGE)]
        if not small:                                  # only faces were named: take the one with the fewest corners
            faces = [part for part in faulty if part.ShapeType() == TopAbs_FACE]
            small = sorted(faces, key=lambda part: len(_subshapes(part, TopAbs_VERTEX)))[:1]
        for part in small:
            for corner in ([part] if part.ShapeType() == TopAbs_VERTEX else _subshapes(part, TopAbs_VERTEX)):
                at = BRep_Tool.Pnt_s(TopoDS.Vertex_s(corner))
                places.append((at.X(), at.Y(), at.Z()))
    distance, nearest = cKDTree(points).query(np.asarray(places).reshape(-1, 3))
    found = sorted(set(int(index) for index in nearest[distance < 1e-6]))
    if not found:
        raise RuntimeError('The kernel finds the surface meeting itself but names no vertex of the STL.')
    return found


# ------------------------------------------------------------------- the solid

def _simplify(path, points):
    """Indices of the vertices of a run that are needed to follow it exactly (always both ends)."""
    keep = [0, len(path) - 1]
    stack = [(0, len(path) - 1)]
    while stack:
        first, last = stack.pop()
        if last - first < 2:
            continue
        between = points[path[first + 1:last]]
        start = np.broadcast_to(points[path[first]], between.shape)
        end = np.broadcast_to(points[path[last]], between.shape)
        away = _to_segment(between, start, end)
        worst = int(np.argmax(away))
        if away[worst] > EXACT_MM:
            middle = first + 1 + worst
            keep.append(middle)
            stack += [(first, middle), (middle, last)]
    return sorted(keep)


def _assemble(mesh, flats, bands, owner, points, table, shells):
    """Build the solid from shared vertices and edges. Returns (solid or compound, facts, the faces made and what each
    stands for, the corners put on the circles of ends on facets, which a later joining of edges must leave alone).

    Every piece of an outline is kept as (edge, along, start, end): the edge, whether it is
    walked the way it runs, and the vertices the walk starts and ends at.
    """
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.GCPnts import GCPnts_AbscissaPoint
    from OCP.GeomAdaptor import GeomAdaptor_Curve
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.Geom import (Geom_Circle, Geom_ConicalSurface, Geom_CylindricalSurface, Geom_Ellipse, Geom_Plane,
                          Geom_SphericalSurface, Geom_ToroidalSurface)
    from OCP.Geom2d import Geom2d_BSplineCurve, Geom2d_Line
    from OCP.Geom2dAPI import Geom2dAPI_Interpolate
    from OCP.GeomAPI import GeomAPI_Interpolate
    from OCP.gp import gp_Ax2, gp_Ax3, gp_Dir, gp_Dir2d, gp_Pln, gp_Pnt, gp_Pnt2d, gp_Vec, gp_Vec2d
    from OCP.TColgp import TColgp_Array1OfPnt2d, TColgp_HArray1OfPnt, TColgp_HArray1OfPnt2d
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal, TColStd_HArray1OfReal
    from OCP.TopAbs import TopAbs_FORWARD, TopAbs_REVERSED
    from OCP.TopoDS import (TopoDS, TopoDS_Compound, TopoDS_Edge, TopoDS_Face, TopoDS_Shell, TopoDS_Solid,
                            TopoDS_Vertex, TopoDS_Wire)

    builder = BRep_Builder()
    faces = mesh.faces
    vertices, edges, uses = {}, {}, defaultdict(int)
    kept_of, arcs, spans = {}, {}, {}                  # a run in the direction both its sides agree on -> how it is drawn
    added = {}                                         # vertices that are not vertices of the STL -> where they are

    def point(values):
        return gp_Pnt(*(float(value) for value in values))

    def direction(values):
        return gp_Dir(*(float(value) for value in values))

    def vertex(key, position=None):
        if key not in vertices:
            item = TopoDS_Vertex()
            builder.MakeVertex(item, point(points[key] if position is None else position), KERNEL_MM)
            vertices[key] = item
            if position is not None:
                added[key] = np.asarray(position, dtype=float)
        return vertices[key]

    def place_of(key):
        return added[key] if key in added else points[key]

    def edge(start, end):
        """The straight edge between two mesh vertices, as a piece walked from start to end."""
        key = (start, end) if start < end else (end, start)
        if key not in edges:
            edges[key] = BRepBuilderAPI_MakeEdge(vertex(key[0]), vertex(key[1])).Edge()
        uses[key] += 1
        return edges[key], start < end, start, end

    def agreed(path, closed):
        """A run's vertices in the direction both its sides agree on, and whether `path` runs that way."""
        if closed:
            low = int(np.argmin(path))
            path = path[low:] + path[:low] + [path[low]]
        forward = path[0] < path[-1] if path[0] != path[-1] else path[1] < path[-2]
        return tuple(path if forward else path[::-1]), forward

    def straight(path, closed):
        """The pieces of a run of straight edges, in the order and direction of `path`."""
        if len(path) == 2 and not closed:
            return [edge(path[0], path[1])]
        key, forward = agreed(path, closed)
        if key not in kept_of:
            if key[0] == key[-1]:                      # a closed run: hold it at the vertex furthest from its first
                far = int(np.argmax(np.linalg.norm(points[list(key)] - points[key[0]], axis=1)))
                head, tail = _simplify(list(key[:far + 1]), points), _simplify(list(key[far:]), points)
                kept_of[key] = [key[k] for k in head] + [key[far + k] for k in tail[1:]]
            else:
                kept_of[key] = [key[k] for k in _simplify(list(key), points)]
        stops = kept_of[key] if forward else kept_of[key][::-1]
        return [edge(start, end) for start, end in zip(stops, stops[1:])]

    def backwards(parts):
        """The same pieces walked the other way."""
        return [(item, not along, end, start) for item, along, start, end in reversed(parts)]

    def mend_turns(parts, face, seam_edge, round_the_tube):
        """A ring's outline in the order walked, the seam edge's way up and back down among its pieces: where a piece's
        curve on the face starts a whole turn away from where the piece before it ends, it is moved by that turn.

        A stretch that lies exactly at the seam's angle (a line up the side of a notch, the seam put at the notch's
        corner) may go on either side of the seam, and run_parts puts it at the side the turns start from; the walk
        may reach it at the other. pikatinirail_lang from its 3MF had such a line a turn off, and its ring face then
        held 72 instead of 159 mm2: valid to the kernel, until a reader of the STEP worked the face out again from its
        edges and found a different solid. With `round_the_tube` (a torus) the turn round the tube is mended too."""
        count = len(parts)
        begin = next((index for index, piece in enumerate(parts) if piece[0].IsSame(seam_edge)), None)
        if begin is None:
            return 0
        previous, mended = None, 0
        for step in range(count):
            item, along, _, _ = parts[(begin + step) % count]
            on_seam = item.IsSame(seam_edge)
            edge = TopoDS.Edge_s(item.Oriented(TopAbs_FORWARD if along else TopAbs_REVERSED)) if on_seam else item
            curve = BRep_Tool.CurveOnSurface_s(edge, face, 0.0, 0.0)
            first, last = BRep_Tool.Range_s(edge)
            start, end = (curve.Value(first), curve.Value(last)) if along else (curve.Value(last), curve.Value(first))
            if previous is not None and not on_seam:
                across, round_tube = previous.X() - start.X(), previous.Y() - start.Y()
                turns = round(across / TWO_PI)
                tube_turns = round(round_tube / TWO_PI) if round_the_tube else 0
                if ((turns or tube_turns) and abs(across - turns * TWO_PI) < 1e-7
                        and abs(round_tube - tube_turns * TWO_PI) < 1e-7):
                    shift = gp_Vec2d(turns * TWO_PI, tube_turns * TWO_PI)
                    builder.UpdateEdge(item, curve.Translated(shift), face, BRep_Tool.Tolerance_s(item))
                    end = gp_Pnt2d(end.X() + shift.X(), end.Y() + shift.Y())
                    mended += 1
            previous = end
        return mended

    def wire_of(parts):
        wire = TopoDS_Wire()
        builder.MakeWire(wire)
        for item, along, _, _ in parts:
            builder.Add(wire, item if along else item.Reversed())
        wire.Closed(True)
        return wire

    made = []                                          # (face, one of the triangles it stands for, what it is)
    rounds = {}                                        # a round edge -> the circle it lies on: (centre, x, y, radius)
    ovals = {}                                         # an elliptical edge -> its ellipse: (centre, x, y, long half, short half)
    # an edge where two cylinders cross -> (the points it runs through, how far along it each lies, which way it leaves
    # the first and reaches the last, its curve)
    crossings = {}
    # Where a surface is drawn whole on the straight edges of what lies beyond: such an edge -> how far it lies off the
    # surface at most, and a vertex -> how far it lies, or an edge of it, off a surface it bounds; and which surfaces
    # state a gap at each vertex
    stated_edges, stated_at, stated_by = {}, defaultdict(float), defaultdict(set)

    def curve_gap(item, curve2d, surface):
        """How far an edge's own curve lies from the surface at most, where its curve on that surface says it is."""
        adaptor = BRepAdaptor_Curve(item)
        low, high = adaptor.FirstParameter(), adaptor.LastParameter()
        gap = 0.0
        for share in np.linspace(0.0, 1.0, 9):
            at = low + float(share) * (high - low)
            place = curve2d.Value(at)
            gap = max(gap, adaptor.Value(at).Distance(surface.Value(place.X(), place.Y())))
        return gap

    # ---- rolling-ball fillets (rebuild_pipes): their geometry follows from the two cylinders they touch
    pipe_cache = {}

    def pipe_geometry(pipe_band):
        if pipe_band.number not in pipe_cache:
            from .rebuild_pipes import EXACT_PIPE_MM, Pipe, pipe_surface

            supports = []
            for which in (0, 1):
                number = pipe_band.supports.get(which)
                support = next((other for other in bands if other.number == number), None)
                if support is None or support.kind != 'cylinder':
                    raise _NoBand('a cylinder the rolling-ball fillet touches is not drawn', [pipe_band.number])
                supports.append((support.axis, support.origin, support.radius))
            exact = Pipe(supports[0], supports[1], pipe_band.pipe.signs, pipe_band.pipe.radius)
            outline = sorted({vertex for run in pipe_band.runs for vertex in run['path']})
            # the same cylinders and outline give the same surface: kept from one attempt to the next
            key = (tuple(float(value) for support in supports for item in support for value in np.atleast_1d(item)),
                   tuple(outline))
            store = pipe_band.pipe.__dict__.setdefault('_surfaces', {})
            if key not in store:
                store[key] = pipe_surface(exact, points[outline])
            geometry = store[key]
            if geometry is not None:
                geometry.pipe = exact
            if geometry is None or geometry.error > EXACT_PIPE_MM:
                raise _NoBand('the surface of the rolling-ball fillet could not be made exact', [pipe_band.number],
                              {'error': None if geometry is None else geometry.error})
            pipe_cache[pipe_band.number] = geometry
        return pipe_cache[pipe_band.number]

    def pipe_face(band):
        """The face of a rolling-ball fillet: its B-spline surface, bounded by the contact curves the cylinders beside it
        have drawn and by the straight edges of whatever else lies beyond."""
        from OCP.GeomLProp import GeomLProp_SLProps

        geometry = pipe_geometry(band)
        surface = geometry.surface
        if len({run['loop'] for run in band.runs}) != 1:
            raise _NoBand('a rolling-ball fillet with a hole in it is not drawn yet', [band.number])
        triangle = int(band.faces[0])
        where = geometry.uv(mesh.triangles_center[triangle])
        if where is None:
            raise _NoBand('a triangle of the rolling-ball fillet is not on its surface', [band.number])
        props = GeomLProp_SLProps(surface, where[0], where[1], 1, 1e-9)
        if not props.IsNormalDefined():
            raise _NoBand('the kernel did not accept its face', [band.number])
        normal = props.Normal()
        flip = float(np.array([normal.X(), normal.Y(), normal.Z()]) @ mesh.face_normals[triangle]) < 0
        face = TopoDS_Face()
        builder.MakeFace(face, surface, KERNEL_MM)
        parts = []
        for run in band.runs:
            if run['kind'] == 'spring':
                key, forward = agreed(run['path'], False)
                if key not in arcs:
                    raise _NoBand('a curve of contact of the rolling-ball fillet was not drawn', [band.number])
                pieces = arcs[key] if forward else backwards(arcs[key])
                for item, along, start, end in pieces:
                    adaptor = BRepAdaptor_Curve(item)
                    low, high = adaptor.FirstParameter(), adaptor.LastParameter()
                    count = max(33, int(math.ceil(GCPnts_AbscissaPoint.Length_s(adaptor) / 0.02)) + 1)
                    wheres = np.linspace(low, high, count)
                    across = geometry.w_of[run['which']]
                    flat_places = [(float(where), across) for where in wheres]
                    for index, key in ((0, start if along else end), (count - 1, end if along else start)):
                        spot = geometry.uv(place_of(key))
                        if spot is None:
                            raise _NoBand('the kernel did not accept its face', [band.number])
                        flat_places[index] = spot
                    places, params = TColgp_HArray1OfPnt2d(1, count), TColStd_HArray1OfReal(1, count)
                    for index in range(count):
                        places.SetValue(index + 1, gp_Pnt2d(*flat_places[index]))
                        params.SetValue(index + 1, float(wheres[index]))
                    interpolation = Geom2dAPI_Interpolate(places, params, False, 1e-12)
                    interpolation.Perform()
                    if not interpolation.IsDone():
                        raise _NoBand('the kernel did not accept its face', [band.number])
                    drawn = interpolation.Curve()
                    gap = 0.0
                    for where in np.r_[wheres, (wheres[:-1] + wheres[1:]) / 2].tolist():
                        flat_spot = drawn.Value(where)
                        gap = max(gap, adaptor.Value(where).Distance(surface.Value(flat_spot.X(), flat_spot.Y())))
                    builder.UpdateEdge(item, drawn, face, max(KERNEL_MM, BRep_Tool.Tolerance_s(item), 1.1 * gap))
                parts += pieces
                continue
            if run['kind'] == 'section':
                key, forward = agreed(run['path'], False)
                if key not in arcs:
                    raise _NoBand('a straight fillet the rolling-ball fillet continues was not drawn', [band.number])
                pieces = arcs[key] if forward else backwards(arcs[key])
                for item, along, start, end in pieces:
                    adaptor = BRepAdaptor_Curve(item)
                    low, high = adaptor.FirstParameter(), adaptor.LastParameter()
                    count = 17
                    places, wheres = TColgp_HArray1OfPnt2d(1, count), TColStd_HArray1OfReal(1, count)
                    for index, where in enumerate(np.linspace(low, high, count).tolist(), start=1):
                        spot = geometry.uv(np.array(adaptor.Value(where).Coord()))
                        if spot is None:
                            raise _NoBand('the kernel did not accept its face', [band.number])
                        places.SetValue(index, gp_Pnt2d(*spot))
                        wheres.SetValue(index, where)
                    interpolation = Geom2dAPI_Interpolate(places, wheres, False, 1e-12)
                    interpolation.Perform()
                    if not interpolation.IsDone():
                        raise _NoBand('the kernel did not accept its face', [band.number])
                    drawn = interpolation.Curve()
                    gap = curve_gap(item, drawn, surface)
                    builder.UpdateEdge(item, drawn, face, max(KERNEL_MM, BRep_Tool.Tolerance_s(item), 1.1 * gap))
                parts += pieces
                continue
            pieces = straight(run['path'], run['closed'])
            for item, along, start, end in pieces:
                adaptor = BRepAdaptor_Curve(item)
                low, high = adaptor.FirstParameter(), adaptor.LastParameter()
                ends = (place_of(start), place_of(end)) if along else (place_of(end), place_of(start))
                count = int(min(17, max(3, math.ceil(float(np.linalg.norm(ends[1] - ends[0])) / 0.05) + 1)))
                places, wheres = TColgp_HArray1OfPnt2d(1, count), TColStd_HArray1OfReal(1, count)
                for index, share in enumerate(np.linspace(0.0, 1.0, count).tolist(), start=1):
                    spot = geometry.uv(ends[0] + share * (ends[1] - ends[0]))
                    if spot is None:
                        raise _NoBand('the kernel did not accept its face', [band.number])
                    places.SetValue(index, gp_Pnt2d(*spot))
                    wheres.SetValue(index, low + share * (high - low))
                spline = Geom2dAPI_Interpolate(places, wheres, False, 1e-12)
                spline.Perform()
                if not spline.IsDone():
                    raise _NoBand('the kernel did not accept its face', [band.number])
                drawn = spline.Curve()
                gap = curve_gap(item, drawn, surface)
                builder.UpdateEdge(item, drawn, face, max(KERNEL_MM, 1.1 * gap))
                stated_edges[id(item)] = max(stated_edges.get(id(item), 0.0), gap)
                for key in (start, end):
                    spot = geometry.uv(place_of(key))
                    away = surface.Value(*spot).Distance(point(place_of(key))) if spot is not None else gap
                    stated_at[key] = max(stated_at[key], gap, away)
                    stated_by[key].add(band.number)
            parts += pieces
        builder.Add(face, wire_of(backwards(parts) if flip else parts))
        if flip:
            face = TopoDS.Face_s(face.Reversed())
        if not BRepCheck_Analyzer(face).IsValid():
            if _DEBUG_REJECTED is not None:
                _DEBUG_REJECTED.append((band.number, band.kind, face))
            raise _NoBand('the kernel did not accept its face', [band.number])
        made.append((face, triangle, ('curved', band.number)))

    # ---- curved faces first: they decide how the arcs they share with flat faces and each other are drawn
    # Rings first: they cut arcs at their seam. A face with holes in it comes after the cylinders that make them:
    # each of those goes all the way round the curve it shares with the face, and draws it from its own seam.
    # Rolling-ball fillets last: the cylinders they touch draw the curves of contact.
    for band in sorted(bands, key=lambda band: (band.kind == 'pipe', bool(band.holes), band.shape != 'ring')):
        checkpoint()
        if band.kind == 'pipe':
            pipe_face(band)
            continue
        if band.kind == 'cylinder':
            surface = Geom_CylindricalSurface(gp_Ax3(point(band.origin), direction(band.axis), direction(band.first)), band.radius)
            along_surface = lambda height, away: height
        elif band.kind == 'cone':
            low_height, narrow, high_height, wide = band.cone
            slope = math.atan2(wide - narrow, high_height - low_height)
            surface = Geom_ConicalSurface(gp_Ax3(point(band.origin + low_height * band.axis), direction(band.axis),
                                                 direction(band.first)), slope, narrow)
            # how far up the slant the point of the cone nearest to it lies: for a point on the cone, (height - low_height)
            # / cos(slope); for a vertex a little off it, where a program that reads the STEP puts it too
            along_surface = lambda height, away: (away - narrow) * math.sin(slope) + (height - low_height) * math.cos(slope)
        else:
            middle, major, minor = band.torus
            place = gp_Ax3(point(band.origin + middle * band.axis), direction(band.axis), direction(band.first))
            surface = Geom_SphericalSurface(place, minor) if band.kind == 'sphere' else Geom_ToroidalSurface(place, major, minor)
            spots = mesh.triangles_center[band.faces] - band.origin
            rise = spots @ band.axis
            about = math.atan2(float(rise.mean()) - middle,
                               float(np.linalg.norm(spots - np.outer(rise, band.axis), axis=1).mean()) - major)

            def along_surface(height, away):           # how far round the tube, within half a turn of the patch's middle
                turn = math.atan2(height - middle, away - major)
                return turn - TWO_PI * round((turn - about) / TWO_PI)
        face = TopoDS_Face()
        builder.MakeFace(face, surface, KERNEL_MM)

        def along_at(key):
            """How far along the surface a vertex is: up a cylinder, along the slant of a cone, round the tube of a torus."""
            offset = place_of(key) - band.origin
            height = float(band.axis @ offset)
            return along_surface(height, float(np.linalg.norm(offset - height * band.axis)))

        def rim_point(turn, height, radius):
            return (band.origin + radius * (math.cos(turn) * band.first + math.sin(turn) * band.second)
                    + height * band.axis)

        def pole_key(run):
            """The vertex at the pole a run of a sphere's outline ends at: the mesh's own, or one made there."""
            if not run.get('apex'):
                return run['path'][0 if run['pole'] == 'start' else -1]
            north = float(np.mean((points[run['path']] - band.origin) @ band.axis)) > middle
            key = ('pole', band.number, north)
            vertex(key, band.origin + (middle + (minor if north else -minor)) * band.axis)
            return key

        def round_edge(low_key, low, high_key, high, centre, x, y, radius):
            """An edge on a circle, from one angle to a larger one, with a vertex at each end."""
            item = TopoDS_Edge()
            builder.MakeEdge(item, Geom_Circle(gp_Ax2(point(centre), direction(np.cross(x, y)), direction(x)), radius), KERNEL_MM)
            builder.Add(item, vertex(low_key).Oriented(TopAbs_FORWARD))
            builder.Add(item, vertex(high_key).Oriented(TopAbs_REVERSED))
            builder.Range(item, low, high)
            rounds[id(item)] = (np.asarray(centre, dtype=float), np.asarray(x, dtype=float), np.asarray(y, dtype=float), radius)
            spans[id(item)] = (low, high)
            return item

        def oval_point(run, turn):
            """The point of a slanted cut at one angle about the axis."""
            normal, level = run['plane']
            place = band.origin + band.radius * (math.cos(turn) * band.first + math.sin(turn) * band.second)
            return place + (level - float(normal @ place)) / float(normal @ band.axis) * band.axis

        def oval_curve(item, along, turn, in_turn):
            """Give an elliptical edge its curve on this surface. `turn` is this surface's angle where the
            walk along the edge starts. Returns how far round the axis the walk goes.

            In the surface's own coordinates an ellipse is no straight line: the angle grows evenly along
            it and the height swings like a cosine. The curve is a spline through enough points of it,
            with the right slopes at both ends, to stay a hundred times closer than the kernel asks.
            """
            centre, x, y, long, short = ovals[id(item)]
            lowest, highest = spans[id(item)]

            def spot(where):
                """Angle and height on this surface, and how fast each changes along the ellipse."""
                offset = centre + long * math.cos(where) * x + short * math.sin(where) * y - band.origin
                speed = -long * math.sin(where) * x + short * math.cos(where) * y
                height, climb = float(band.axis @ offset), float(band.axis @ speed)
                level = offset - height * band.axis
                return (math.atan2(float(level @ band.second), float(level @ band.first)),
                        along_surface(height, float(np.linalg.norm(level))),
                        float(cross3(level, speed) @ band.axis) / float(level @ level), climb)

            way = spot((lowest + highest) / 2)[2]
            if abs(abs(way) - 1) > 1e-6:                   # it does not go evenly round this axis: no ellipse of this cylinder
                raise _NoBand('the kernel did not accept its face', [band.number])
            way = 1.0 if way > 0 else -1.0
            swept = way * (highest - lowest) * (1.0 if along else -1.0)
            small = min(turn, turn + swept)
            start = (turn if along else turn + swept) + in_turn(small) - small     # this surface's angle at `lowest`
            if abs(math.remainder(spot(lowest)[0] - start, TWO_PI)) > 1e-6:
                raise _NoBand('the kernel did not accept its face', [band.number])
            swing = math.hypot(long * float(x @ band.axis), short * float(y @ band.axis))
            step = min(0.05, (7.68e-8 / max(swing, 1e-3)) ** 0.25)
            count = max(int(math.ceil((highest - lowest) / step)) + 1, 4)
            places, wheres = TColgp_HArray1OfPnt2d(1, count), TColStd_HArray1OfReal(1, count)
            for index, where in enumerate(np.linspace(lowest, highest, count).tolist(), start=1):
                places.SetValue(index, gp_Pnt2d(start + way * (where - lowest), spot(where)[1]))
                wheres.SetValue(index, where)
            spline = Geom2dAPI_Interpolate(places, wheres, False, 1e-12)
            spline.Load(gp_Vec2d(way, spot(lowest)[3]), gp_Vec2d(way, spot(highest)[3]), False)
            spline.Perform()
            if not spline.IsDone():
                raise _NoBand('the kernel did not accept its face', [band.number])
            builder.UpdateEdge(item, spline.Curve(), face, KERNEL_MM)
            return swept

        def oval(run, start, start_turn, end, end_turn):
            """One piece of the ellipse in which a plane cuts this cylinder, between two stops, with its curve
            on this surface; a piece walked from start to end."""
            along = end_turn > start_turn
            low_key, low, high_key, high = (start, start_turn, end, end_turn) if along else (end, end_turn, start, start_turn)
            normal, level = run['plane']
            lean = float(normal @ band.axis)
            if lean < 0:
                normal, level, lean = -normal, -level, -lean
            tilt = normal - lean * band.axis
            slope = float(np.linalg.norm(tilt))
            downhill = tilt / slope if slope > 1e-12 else band.first      # the way the plane falls; any way when it is square
            centre = band.origin + (level - float(normal @ band.origin)) / lean * band.axis
            x, y = lean * downhill - slope * band.axis, np.cross(band.axis, downhill)
            # along the ellipse the angle about the axis, counted from `downhill`, is the ellipse's own
            zero = math.atan2(float(downhill @ band.second), float(downhill @ band.first))
            begin = (low - zero) - TWO_PI * math.floor((low - zero) / TWO_PI)
            item = TopoDS_Edge()
            builder.MakeEdge(item, Geom_Ellipse(gp_Ax2(point(centre), direction(normal), direction(x)), band.radius / lean,
                                                band.radius), KERNEL_MM)
            builder.Add(item, vertex(low_key).Oriented(TopAbs_FORWARD))
            builder.Add(item, vertex(high_key).Oriented(TopAbs_REVERSED))
            builder.Range(item, begin, begin + (high - low))
            ovals[id(item)] = (centre, x, y, band.radius / lean, band.radius)
            spans[id(item)] = (begin, begin + (high - low))
            oval_curve(item, True, low, lambda value: value)
            return item, along, start, end

        def across_of(run):
            """The cylinder on the other side of a crossing curve, as it stands: (axis, a point on it, radius)."""
            other = bands[run['other'] - len(flats)]
            return other.axis, other.origin, other.radius

        def on_both(spot, across):
            """The place nearest to `spot` that lies on this cylinder and on the one across."""
            for _ in range(40):
                gaps, rows = [], []
                for c_axis, c_origin, c_radius in ((band.axis, band.origin, band.radius), across):
                    offset = spot - c_origin
                    level = offset - (offset @ c_axis) * c_axis
                    reach = float(np.linalg.norm(level))
                    gaps.append(reach - c_radius)
                    rows.append(level / reach)
                if max(abs(gap) for gap in gaps) < 5e-13:
                    return spot
                spot = spot - np.linalg.pinv(np.asarray(rows)) @ np.asarray(gaps)
            raise _NoBand('the kernel did not accept its face', [band.number])

        def crossing_curve(item, along, turn, in_turn):
            """Give an edge where two cylinders cross its curve on this surface: a spline through the same points, in
            this surface's own coordinates, at the same places along the edge. `turn` is this surface's angle where
            the walk along the edge starts. Returns how far round the axis the walk goes."""
            spots, wheres, speeds, curve = crossings[id(item)]
            order = list(range(len(spots))) if along else list(range(len(spots) - 1, -1, -1))
            flat_places, near = [None] * len(spots), turn
            for index in order:
                offset = spots[index] - band.origin
                height = float(band.axis @ offset)
                level = offset - height * band.axis
                angle = math.atan2(float(level @ band.second), float(level @ band.first))
                near = angle + TWO_PI * round((near - angle) / TWO_PI)
                flat_places[index] = (near, along_surface(height, float(np.linalg.norm(level))))
            swept = flat_places[order[-1]][0] - flat_places[order[0]][0]
            low = min(place[0] for place in flat_places)
            shift = low - in_turn(low)
            places, params = TColgp_HArray1OfPnt2d(1, len(spots)), TColStd_HArray1OfReal(1, len(spots))
            for index, (angle, height) in enumerate(flat_places, start=1):
                places.SetValue(index, gp_Pnt2d(angle - shift, height))
                params.SetValue(index, float(wheres[index - 1]))

            def speed(index, way):
                offset = spots[index] - band.origin
                level = offset - (offset @ band.axis) * band.axis
                return gp_Vec2d(float(cross3(level, way) @ band.axis) / float(level @ level), float(way @ band.axis))

            spline = Geom2dAPI_Interpolate(places, params, False, 1e-12)
            spline.Load(speed(0, speeds[0]), speed(-1, speeds[1]), False)
            spline.Perform()
            if not spline.IsDone():
                raise _NoBand('the kernel did not accept its face', [band.number])
            flat_curve = spline.Curve()
            for where in ((wheres[:-1] + wheres[1:]) / 2).tolist():     # the two curves agree between the points as well
                spot = flat_curve.Value(where)
                if curve.Value(where).Distance(surface.Value(spot.X(), spot.Y())) > 5 * CURVE_GAP_MM:
                    raise _NoBand('the kernel did not accept its face', [band.number])
            builder.UpdateEdge(item, flat_curve, face, KERNEL_MM)
            return swept

        def crossing(run, start, start_turn, end, in_turn):
            """The edge along the curve in which this cylinder and the one across cross, as a piece walked from `start`
            to `end`: the same vertex for a curve that goes all the way round. With its curve on this surface.

            No simple curve lies on both cylinders. The edge is a spline through points of the true curve, set so
            close together that it stays within a fraction of the kernel's own tolerance of both cylinders.
            """
            across, path = across_of(run), run['path']
            if start == end:                               # all the way round: the vertices in the order of the walk from the seam
                offsets = points[path] - band.origin
                ahead = ((np.arctan2(offsets @ band.second, offsets @ band.first) - start_turn)
                         * (1.0 if run['sweep'] > 0 else -1.0)) % TWO_PI
                inner = [path[index] for index in np.argsort(ahead)]
            else:
                inner = path[1:-1]
            ends = [place_of(start), place_of(end)]
            if any(float(np.linalg.norm(on_both(place, across) - place)) > 1e-9 for place in ends):
                raise _NoBand('the kernel did not accept its face', [band.number])     # a corner that is not on both cylinders
            step = CURVE_STEP * min(band.radius, across[2]) ** 0.75
            guide = [ends[0]]
            for key in inner:
                spot = on_both(points[key], across)
                if min(float(np.linalg.norm(spot - guide[-1])), float(np.linalg.norm(spot - ends[1]))) > step / 4:
                    guide.append(spot)
            guide.append(ends[1])
            if len(guide) < 3:
                raise _NoBand('the kernel did not accept its face', [band.number])
            trail = [guide[0]]                             # the curve, followed closely from vertex to vertex
            for one, other in zip(guide, guide[1:]):
                count = max(int(math.ceil(2 * float(np.linalg.norm(other - one)) / step)), 1)
                trail += [on_both(one + (other - one) * (index / count), across) for index in range(1, count)] + [other]
            trail = np.asarray(trail)
            far = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(trail, axis=0), axis=1))]
            for _ in range(5):
                spots = [trail[0]]                         # evenly spaced points of it: an even spline strays least
                for target in np.linspace(0.0, far[-1], max(int(math.ceil(float(far[-1]) / step)), 4) + 1)[1:-1].tolist():
                    index = min(max(int(np.searchsorted(far, target)), 1), len(far) - 1)
                    share = (target - far[index - 1]) / (far[index] - far[index - 1])
                    spots.append(on_both(trail[index - 1] + share * (trail[index] - trail[index - 1]), across))
                spots = np.asarray(spots + [trail[-1]])
                wheres = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(spots, axis=0), axis=1))]
                speeds = []
                for index, onward in ((0, spots[1] - spots[0]), (-1, spots[-1] - spots[-2])):
                    normals = []
                    for c_axis, c_origin, _ in ((band.axis, band.origin, band.radius), across):
                        offset = spots[index] - c_origin
                        normals.append(offset - (offset @ c_axis) * c_axis)
                    way = np.cross(normals[0], normals[1])
                    way /= np.linalg.norm(way)
                    speeds.append(way if way @ onward > 0 else -way)
                array, params = TColgp_HArray1OfPnt(1, len(spots)), TColStd_HArray1OfReal(1, len(spots))
                for index in range(len(spots)):
                    array.SetValue(index + 1, point(spots[index]))
                    params.SetValue(index + 1, float(wheres[index]))
                spline = GeomAPI_Interpolate(array, params, False, 1e-12)
                spline.Load(gp_Vec(*(float(value) for value in speeds[0])), gp_Vec(*(float(value) for value in speeds[1])), False)
                spline.Perform()
                if not spline.IsDone():
                    raise _NoBand('the kernel did not accept its face', [band.number])
                curve = spline.Curve()
                worst = 0.0                                # how far the spline strays from either cylinder between its points
                for where in ((wheres[:-1] + wheres[1:]) / 2).tolist():
                    here = curve.Value(where)
                    here = np.array([here.X(), here.Y(), here.Z()])
                    for c_axis, c_origin, c_radius in ((band.axis, band.origin, band.radius), across):
                        offset = here - c_origin
                        worst = max(worst, abs(float(np.linalg.norm(offset - (offset @ c_axis) * c_axis)) - c_radius))
                if worst <= CURVE_GAP_MM:
                    break
                step /= 2
            else:
                raise _NoBand('the kernel did not accept its face', [band.number])
            item = TopoDS_Edge()
            builder.MakeEdge(item, curve, KERNEL_MM)
            builder.Add(item, vertex(start).Oriented(TopAbs_FORWARD))
            builder.Add(item, vertex(end).Oriented(TopAbs_REVERSED))
            builder.Range(item, 0.0, float(wheres[-1]))
            crossings[id(item)] = (spots, wheres, speeds, curve)
            crossing_curve(item, True, start_turn, in_turn)
            return item, True, start, end

        def curve_here(item, along, turn, in_turn):
            """Give a round edge its curve on this surface: a straight line in the surface's own coordinates.

            The edge may have been drawn by a face about another axis. `turn` is this surface's angle
            where the walk along the edge starts. Returns how far round the axis the walk goes.
            """
            if id(item) in crossings:                      # the cylinder across drew it
                return crossing_curve(item, along, turn, in_turn)
            if id(item) in ovals:                          # the other cylinder of a mitre drew it
                return oval_curve(item, along, turn, in_turn)
            centre, x, y, radius = rounds[id(item)]
            lowest, highest = spans[id(item)]

            def spot(angle):
                offset = centre + radius * (math.cos(angle) * x + math.sin(angle) * y) - band.origin
                height = float(band.axis @ offset)
                level = offset - height * band.axis
                return (math.atan2(float(level @ band.second), float(level @ band.first)),
                        along_surface(height, float(np.linalg.norm(level))))

            # a third of the way along: halfway round a whole circle the angle has turned by half a turn,
            # which says nothing about the way it turns
            (first_turn, first_along), (next_turn, next_along) = spot(lowest), spot(lowest + (highest - lowest) / 3)
            swing = math.remainder(next_turn - first_turn, TWO_PI)
            if abs(next_along - first_along) <= 1e-7:  # it runs round the axis
                way = 1.0 if swing > 0 else -1.0
                swept = way * (highest - lowest) * (1.0 if along else -1.0)
                small = min(turn, turn + swept)
                wanted = (turn if along else turn + swept) + in_turn(small) - small     # this surface's angle at `lowest`
                start = first_turn - way * lowest
                start += TWO_PI * round((wanted - way * lowest - start) / TWO_PI)
                if abs(start + way * lowest - wanted) > 1e-6:
                    raise _NoBand('the kernel did not accept its face', [band.number])
                builder.UpdateEdge(item, Geom2d_Line(gp_Pnt2d(start, first_along), gp_Dir2d(way, 0.0)), face, KERNEL_MM)
                return swept
            if abs(swing) > 1e-7:
                raise _NoBand('the kernel did not accept its face', [band.number])
            way = 1.0 if next_along > first_along else -1.0
            builder.UpdateEdge(item, Geom2d_Line(gp_Pnt2d(in_turn(turn), first_along - way * lowest), gp_Dir2d(0.0, way)),
                               face, KERNEL_MM)
            return 0.0

        def arc(run, start, start_turn, end, end_turn):
            """One arc between two stops, with its curve on this surface; a piece walked from start to end."""
            along = end_turn > start_turn
            low_key, low, high_key, high = (start, start_turn, end, end_turn) if along else (end, end_turn, start, start_turn)
            lap = TWO_PI * math.floor(low / TWO_PI)
            item = round_edge(low_key, low - lap, high_key, high - lap, band.origin + run['height'] * band.axis,
                              band.first, band.second, run['radius'])
            builder.UpdateEdge(item, Geom2d_Line(gp_Pnt2d(lap, along_surface(run['height'], run['radius'])), gp_Dir2d(1.0, 0.0)),
                               face, KERNEL_MM)
            return item, along, start, end

        def angle_at(key):
            """The angle of a vertex about the axis, where it stands now."""
            offset = place_of(key) - band.origin
            return math.atan2(float(offset @ band.second), float(offset @ band.first))

        def on_edges(run, turn, seam, in_turn):
            """A stretch drawn as the straight edges of what lies beyond it, walked from angle `turn`. Each edge gets a
            curve on this surface: the line between its ends' places in the surface's own coordinates. How far the edge
            lies off the surface becomes its tolerance, and how far each end lies off it that of the vertex. Returns the
            pieces in loop order and their (vertex, angle) stops."""
            parts = straight(run['path'], run['closed'])
            if run['closed']:                          # from the vertex where the outline meets the seam, or its first
                start = band.seam_stops.get(run['loop'])
                begin = next((index for index, part in enumerate(parts)
                              if part[2] == (run['path'][0] if start is None else start)), None)
                if begin is None and start is not None:
                    raise _NoBand('the kernel did not accept its face', [band.number])
                begin = begin or 0
                if start is None:                      # `turn` is the angle of its first vertex
                    turn += math.remainder(angle_at(parts[begin][2]) - angle_at(run['path'][0]), TWO_PI)
                parts = parts[begin:] + parts[:begin]
            target = turn + run['sweep']
            stops, guess = [(parts[0][2], turn)], turn
            for index, (_, _, start, end) in enumerate(parts):
                guess += math.remainder(angle_at(end) - angle_at(start), TWO_PI)
                if index == len(parts) - 1:
                    if abs(guess - target) > 0.01:
                        raise _NoBand('the kernel did not accept its face', [band.number])
                    at = target
                else:
                    at = guess
                    if seam is not None and band.seam_stops.get(run['loop']) == end:
                        at = seam + TWO_PI * round((guess - seam) / TWO_PI)        # exactly on the seam
                stops.append((end, at))
            for (item, along, start, end), (_, start_turn), (_, end_turn) in zip(parts, stops, stops[1:]):
                shift = min(start_turn, end_turn) - in_turn(min(start_turn, end_turn))
                ends = {start: (start_turn - shift, along_at(start)), end: (end_turn - shift, along_at(end))}
                first, last = (start, end) if along else (end, start)        # the edge runs from its first vertex
                adaptor = BRepAdaptor_Curve(item)
                low, high = adaptor.FirstParameter(), adaptor.LastParameter()
                # Its curve on this surface is where the points of the edge lie nearest to on it: a program that reads
                # the STEP works that out again, and so finds the same face.
                begin_at, finish_at = place_of(first), place_of(last)
                count = int(min(17, max(3, math.ceil(float(np.linalg.norm(finish_at - begin_at)) / 0.05) + 1)))
                places, wheres = TColgp_HArray1OfPnt2d(1, count), TColStd_HArray1OfReal(1, count)
                turned = ends[first][0]
                for index, share in enumerate(np.linspace(0.0, 1.0, count).tolist(), start=1):
                    offset = begin_at + share * (finish_at - begin_at) - band.origin
                    height = float(band.axis @ offset)
                    level = offset - height * band.axis
                    if index == 1:
                        spot = ends[first]
                    elif index == count:
                        spot = ends[last]
                    else:
                        angle = math.atan2(float(level @ band.second), float(level @ band.first))
                        turned += math.remainder(angle - turned, TWO_PI)
                        spot = (turned, along_surface(height, float(np.linalg.norm(level))))
                    places.SetValue(index, gp_Pnt2d(*spot))
                    wheres.SetValue(index, low + share * (high - low))
                spline = Geom2dAPI_Interpolate(places, wheres, False, 1e-12)
                spline.Perform()
                if spline.IsDone():
                    drawn = spline.Curve()
                else:                                  # the line between its ends in the surface's own coordinates
                    poles = TColgp_Array1OfPnt2d(1, 2)
                    poles.SetValue(1, gp_Pnt2d(*ends[first]))
                    poles.SetValue(2, gp_Pnt2d(*ends[last]))
                    knots, multiplicities = TColStd_Array1OfReal(1, 2), TColStd_Array1OfInteger(1, 2)
                    knots.SetValue(1, low)
                    knots.SetValue(2, high)
                    multiplicities.SetValue(1, 2)
                    multiplicities.SetValue(2, 2)
                    drawn = Geom2d_BSplineCurve(poles, knots, multiplicities, 1)
                gap = curve_gap(item, drawn, surface)
                builder.UpdateEdge(item, drawn, face, max(KERNEL_MM, 1.1 * gap))
                stated_edges[id(item)] = max(stated_edges.get(id(item), 0.0), gap)
                for key, (u, v) in ends.items():
                    away = surface.Value(u, v).Distance(point(place_of(key)))
                    stated_at[key] = max(stated_at[key], gap, away)
                    stated_by[key].add(band.number)
            return parts, stops

        def spring(run, turn, seam):
            """The curve along which a rolling-ball fillet touches this cylinder, between the run's corners: the fillet's
            own contact curve (rebuild_pipes), and on this surface a spline through the same points at the same places.
            A corner a hair off that curve states how far as its tolerance."""
            if seam is not None or run['closed'] or band.kind != 'cylinder':
                raise _NoBand('the kernel did not accept its face', [band.number])
            pipe_band = bands[run['other'] - len(flats)]
            geometry = pipe_geometry(pipe_band)
            which = next((side for side, number in pipe_band.supports.items() if number == band.number), None)
            if which is None:
                raise _NoBand('the kernel did not accept its face', [pipe_band.number])
            curve = geometry.iso[which]
            start, end = run['path'][0], run['path'][-1]
            at_start, at_end = geometry.param(which, place_of(start)), geometry.param(which, place_of(end))
            if at_start is None or at_end is None or abs(at_end - at_start) < 1e-9:
                raise _NoBand('the kernel did not accept its face', [pipe_band.number])
            rising = at_start < at_end
            low_key, low, high_key, high = (start, at_start, end, at_end) if rising else (end, at_end, start, at_start)
            item = TopoDS_Edge()
            builder.MakeEdge(item, curve, KERNEL_MM)
            builder.Add(item, vertex(low_key).Oriented(TopAbs_FORWARD))
            builder.Add(item, vertex(high_key).Oriented(TopAbs_REVERSED))
            builder.Range(item, low, high)
            reach = float(GCPnts_AbscissaPoint.Length_s(GeomAdaptor_Curve(curve, low, high)))
            count = max(33, int(math.ceil(reach / 0.02)) + 1)
            wheres = np.linspace(low, high, count)
            spots = np.array([curve.Value(float(where)).Coord() for where in wheres])
            offset = spots - band.origin
            height = offset @ band.axis
            level = offset - np.outer(height, band.axis)
            angles = np.unwrap(np.arctan2(level @ band.second, level @ band.first))
            begin = angles[0] if rising else angles[-1]
            angles = angles + TWO_PI * round((turn - begin) / TWO_PI)
            flat_places = [(float(angles[index]), along_surface(float(height[index]), float(np.linalg.norm(level[index]))))
                           for index in range(count)]
            for index, key in ((0, low_key), (count - 1, high_key)):
                # the corner itself, where the faces beside it have it, which may lie a hair off the curve of contact
                offset = place_of(key) - band.origin
                rise = float(offset @ band.axis)
                flat_level = offset - rise * band.axis
                angle = math.atan2(float(flat_level @ band.second), float(flat_level @ band.first))
                flat_places[index] = (angle + TWO_PI * round((flat_places[index][0] - angle) / TWO_PI),
                                      along_surface(rise, float(np.linalg.norm(flat_level))))
            places, params = TColgp_HArray1OfPnt2d(1, count), TColStd_HArray1OfReal(1, count)
            for index in range(count):
                places.SetValue(index + 1, gp_Pnt2d(*flat_places[index]))
                params.SetValue(index + 1, float(wheres[index]))
            interpolation = Geom2dAPI_Interpolate(places, params, False, 1e-12)
            interpolation.Perform()
            if not interpolation.IsDone():
                raise _NoBand('the kernel did not accept its face', [band.number])
            drawn = interpolation.Curve()
            gap = 0.0                                      # between every two points, where the two curves may part most
            for where in np.r_[wheres, (wheres[:-1] + wheres[1:]) / 2, (3 * wheres[:-1] + wheres[1:]) / 4].tolist():
                flat_spot = drawn.Value(where)
                gap = max(gap, curve.Value(where).Distance(surface.Value(flat_spot.X(), flat_spot.Y())))
            builder.UpdateEdge(item, drawn, face, max(KERNEL_MM, 1.1 * gap))
            for key, at in ((start, at_start), (end, at_end)):
                off = curve.Value(at).Distance(point(place_of(key)))
                if off > KERNEL_MM:
                    stated_at[key] = max(stated_at[key], off)
                    stated_by[key].add(band.number)
                    builder.UpdateVertex(vertex(key), max(BRep_Tool.Tolerance_s(vertex(key)), 1.1 * off))
            parts = [(item, rising, start, end)]
            key, forward = agreed(run['path'], False)
            arcs[key] = parts if forward else backwards(parts)
            sweep = float(angles[-1] - angles[0]) * (1.0 if rising else -1.0)
            return parts, [(start, turn), (end, turn + sweep)]

        def section(run, turn, seam):
            """The arc in which a straight fillet meets the rolling-ball fillet that continues it: the pipe's cross-section
            where the fillet's axis touches the spine; on this cylinder, its end circle there."""
            from .rebuild_pipes import touching

            if seam is not None or run['closed'] or band.kind != 'cylinder':
                raise _NoBand('the kernel did not accept its face', [band.number])
            pipe_band = bands[run['other'] - len(flats)]
            geometry = pipe_geometry(pipe_band)
            exact = geometry.pipe
            start, end = run['path'][0], run['path'][-1]
            centre = touching(exact, band.axis, band.origin, place_of(start))
            if centre is None:
                raise _NoBand('a straight fillet does not meet the rolling-ball fillet it continues in one circle',
                              [band.number])
            normal = exact.tangent(centre)
            first_dir = place_of(start) - centre
            first_dir = first_dir - float(first_dir @ normal) * normal
            first_dir = first_dir / np.linalg.norm(first_dir)
            second_dir = cross3(normal, first_dir)

            def angle_of(spot):
                offset = spot - centre
                return math.atan2(float(offset @ second_dir), float(offset @ first_dir))

            end_angle = angle_of(place_of(end))
            if len(run['path']) > 2:                       # the way the run goes round: through its middle vertex
                middle = angle_of(points[run['path'][len(run['path']) // 2]])
                if not min(0.0, end_angle) <= middle <= max(0.0, end_angle):
                    end_angle -= math.copysign(TWO_PI, end_angle)
            rising = end_angle > 0
            low_key, low, high_key, high = (start, 0.0, end, end_angle) if rising else (end, end_angle, start, 0.0)
            if low < 0:
                low, high = low + TWO_PI, high + TWO_PI
            circle = Geom_Circle(gp_Ax2(point(centre), direction(normal), direction(first_dir)), exact.radius)
            item = TopoDS_Edge()
            builder.MakeEdge(item, circle, KERNEL_MM)
            builder.Add(item, vertex(low_key).Oriented(TopAbs_FORWARD))
            builder.Add(item, vertex(high_key).Oriented(TopAbs_REVERSED))
            builder.Range(item, low, high)
            count = 33
            wheres = np.linspace(low, high, count)
            spots = np.array([circle.Value(float(where)).Coord() for where in wheres])
            offset = spots - band.origin
            height = offset @ band.axis
            level = offset - np.outer(height, band.axis)
            angles = np.unwrap(np.arctan2(level @ band.second, level @ band.first))
            begin = angles[0] if rising else angles[-1]
            angles = angles + TWO_PI * round((turn - begin) / TWO_PI)
            places, params = TColgp_HArray1OfPnt2d(1, count), TColStd_HArray1OfReal(1, count)
            for index in range(count):
                places.SetValue(index + 1, gp_Pnt2d(float(angles[index]),
                                                    along_surface(float(height[index]), float(np.linalg.norm(level[index])))))
                params.SetValue(index + 1, float(wheres[index]))
            interpolation = Geom2dAPI_Interpolate(places, params, False, 1e-12)
            interpolation.Perform()
            if not interpolation.IsDone():
                raise _NoBand('the kernel did not accept its face', [band.number])
            drawn = interpolation.Curve()
            gap = 0.0
            for where in np.r_[wheres, (wheres[:-1] + wheres[1:]) / 2].tolist():
                flat_spot = drawn.Value(where)
                gap = max(gap, circle.Value(where).Distance(surface.Value(flat_spot.X(), flat_spot.Y())))
            builder.UpdateEdge(item, drawn, face, max(KERNEL_MM, 1.1 * gap))
            for key, at in ((low_key, low), (high_key, high)):
                off = circle.Value(at).Distance(point(place_of(key)))
                if off > KERNEL_MM:
                    stated_at[key] = max(stated_at[key], off)
                    stated_by[key].add(band.number)
                    builder.UpdateVertex(vertex(key), max(BRep_Tool.Tolerance_s(vertex(key)), 1.1 * off))
            parts = [(item, rising, start, end)]
            key, forward = agreed(run['path'], False)
            arcs[key] = parts if forward else backwards(parts)
            sweep = float(angles[-1] - angles[0]) * (1.0 if rising else -1.0)
            return parts, [(start, turn), (end, turn + sweep)]

        def run_parts(run, turn, seam=None):
            """Pieces of one run in loop order, starting at angle `turn`, and the (vertex, angle) stops of an arc.
            With a seam, arcs are cut at it and every piece is put in the turn that starts at the seam."""
            def in_turn(value):
                return value if seam is None else value - TWO_PI * math.floor((value - seam + 1e-9) / TWO_PI)

            if run['kind'] == 'mesh':
                return on_edges(run, turn, seam, in_turn)
            if run['kind'] == 'spring':
                return spring(run, turn, seam)
            if run['kind'] == 'section':
                return section(run, turn, seam)
            if run['kind'] == 'line' and band.kind not in ('torus', 'sphere'):
                parts = straight(run['path'], run['closed'])
                for item, _, start, end in parts:      # the same line as a curve on this surface
                    low, high = min(start, end), max(start, end)
                    rise = along_at(high) - along_at(low)
                    builder.UpdateEdge(item, Geom2d_Line(gp_Pnt2d(in_turn(turn), along_at(low)),
                                                         gp_Dir2d(0.0, 1.0 if rise > 0 else -1.0)), face, KERNEL_MM)
                return parts, []
            key, forward = agreed(run['path'], run['closed'])
            if run['facets']:                          # no face beyond shares this arc: the thin face that closes the end takes it
                key = ('end', band.number) + key
            if key in arcs:                            # drawn already by the surface on its other side
                parts = arcs[key] if forward else backwards(arcs[key])
                stops, at = [], turn
                for item, along, start, _ in parts:
                    stops.append((start, at))
                    at += curve_here(item, along, at, in_turn)
                return parts, (stops + [(parts[-1][3], at)] if run['kind'] in ('arc', 'ellipse', 'curve') else [])
            if run['kind'] == 'curve':                 # where a cylinder about another axis crosses this one
                if run['closed'] and not run['sweep']:
                    # a hole in this face: the cylinder that makes it draws the curve first, and it has not
                    raise _NoBand('the kernel did not accept its face', [band.number])
                if run['closed']:                      # all the way round this cylinder: from a vertex made on the curve
                    offsets = points[run['path']] - band.origin
                    nearby = np.abs(np.angle(np.exp(1j * (np.arctan2(offsets @ band.second, offsets @ band.first) - turn))))
                    spot = _pierced(rim_point(turn, 0.0, band.radius), band.axis, across_of(run),
                                    points[run['path'][int(np.argmin(nearby))]])
                    if spot is None:
                        raise _NoBand('the kernel did not accept its face', [band.number])
                    mark = ('rim', key)
                    vertex(mark, spot)
                    stops = [(mark, turn), (mark, turn + run['sweep'])]
                else:
                    stops = [(run['path'][0], turn), (run['path'][-1], turn + run['sweep'])]
                parts = [crossing(run, stops[0][0], stops[0][1], stops[1][0], in_turn)]
                arcs[key] = parts if forward else backwards(parts)
                return parts, stops
            if run['kind'] == 'line':                  # the round of a torus's tube, at one angle about the axis
                start, end = run['path'][0], run['path'][-1]
                if run.get('apex'):                    # the mesh has no vertex at the pole: the arc runs on to one made there
                    start, end = (pole_key(run), end) if run['pole'] == 'start' else (start, pole_key(run))
                outward = math.cos(turn) * band.first + math.sin(turn) * band.second
                hub = band.origin + middle * band.axis + major * outward
                stations = [(start, along_at(start)), (end, along_at(end))]
                rising = stations[0][1] < stations[1][1]
                for inner in (run['path'][1:-1] if run['facets'] else ()):     # a corner beside every vertex of the facets: see below
                    at = along_at(inner)
                    if all(abs(at - other) * minor > 10 * MIN_END_GAP_MM for _, other in stations):
                        mark = ('on', band.number, inner)
                        vertex(mark, hub + minor * (math.cos(at) * outward + math.sin(at) * band.axis))
                        stations.append((mark, at))
                stations.sort(key=lambda station: station[1], reverse=not rising)
                parts = []
                for (one, one_at), (other, other_at) in zip(stations, stations[1:]):
                    low_key, low, high_key, high = (one, one_at, other, other_at) if rising else (other, other_at, one, one_at)
                    item = round_edge(low_key, low, high_key, high, hub, outward, band.axis, minor)
                    builder.UpdateEdge(item, Geom2d_Line(gp_Pnt2d(in_turn(turn), 0.0), gp_Dir2d(0.0, 1.0)), face, KERNEL_MM)
                    parts.append((item, rising, one, other))
                arcs[key] = parts if forward else backwards(parts)
                return parts, []
            if run['kind'] == 'ellipse':               # a slanted cut: drawn like an arc, but along its ellipse
                draw, at_turn = oval, lambda value: oval_point(run, value)
            else:
                draw, at_turn = arc, lambda value: rim_point(value, run['height'], run['radius'])
            if run['closed']:
                mark = ('rim', key)
                vertex(mark, at_turn(turn))
                stops = [(mark, turn), (mark, turn + run['sweep'])]
            else:
                stops = [(run['path'][0], turn), (run['path'][-1], turn + run['sweep'])]
                if seam is not None:
                    low, high = sorted((turn, turn + run['sweep']))
                    cut = seam + TWO_PI * math.ceil((low - seam) / TWO_PI - 1e-9)
                    if low + 1e-6 < cut < high - 1e-6:
                        mark = ('cut', key)
                        vertex(mark, at_turn(cut))
                        stops.insert(1, (mark, cut))
            if run['facets']:
                # An end on facets gets a corner on its circle beside every vertex of the facets' edges. The thin face
                # between is then a row of cells, none narrower at one place than at another, and whatever turns the
                # solid into triangles, to measure it or to show it, can follow the circle without crossing those edges.
                for inner in (run['path'] if run['closed'] else run['path'][1:-1]):
                    offset = points[inner] - band.origin
                    step = math.remainder(math.atan2(float(offset @ band.second), float(offset @ band.first)) - turn, TWO_PI)
                    step += TWO_PI if run['sweep'] > 0 and step < 0 else -TWO_PI if run['sweep'] < 0 and step > 0 else 0.0
                    if all(abs(turn + step - other) * run['radius'] > 10 * MIN_END_GAP_MM for _, other in stops):
                        mark = ('on', band.number, inner)
                        vertex(mark, at_turn(turn + step))
                        stops.append((mark, turn + step))
                stops.sort(key=lambda stop: stop[1], reverse=run['sweep'] < 0)
            parts = []
            for (start, start_turn), (end, end_turn) in zip(stops, stops[1:]):
                shift = min(start_turn, end_turn) - in_turn(min(start_turn, end_turn))
                parts.append(draw(run, start, start_turn - shift, end, end_turn - shift))
            arcs[key] = parts if forward else backwards(parts)
            return parts, stops

        shared = defaultdict(list)                     # a stretch shared with a flat face, cut into pieces -> their edges
        if band.shape == 'patch':
            parts, halves = [], defaultdict(list)
            for run in band.runs:
                if run['loop'] in band.holes:
                    continue
                if run.get('jump'):                    # over a pole: an edge with no length, all the way from one angle to the other
                    pole = pole_key(run)
                    item = TopoDS_Edge()
                    builder.MakeEdge(item)
                    builder.Add(item, vertex(pole).Oriented(TopAbs_FORWARD))
                    builder.Add(item, vertex(pole).Oriented(TopAbs_REVERSED))
                    low, high = sorted((run['from'] - run['jump'], run['from']))
                    builder.UpdateEdge(item, Geom2d_Line(gp_Pnt2d(0.0, along_at(pole)), gp_Dir2d(1.0, 0.0)), face, KERNEL_MM)
                    builder.Range(item, low, high)
                    builder.Degenerated(item, True)
                    parts.append((item, run['jump'] > 0, pole, pole))
                pieces = run_parts(run, run['from'])[0]
                parts += pieces
                if run.get('whole') is not None:
                    halves[id(run['whole'])].append((run['whole'], pieces))
                if run.get('shared') is not None:
                    shared[run['shared']] += pieces
            for both in halves.values():               # a flat face through the axis sees the two halves as one run
                key, forward = agreed(both[0][0], False)
                joined = [piece for _, pieces in both for piece in pieces]
                arcs[key] = joined if forward else backwards(joined)
            wires = [backwards(parts) if band.hole else parts]
        else:
            # A ring: both outlines go once round. Seen from the side the surface's own normal points to, the
            # lower one runs with the angle and the upper one against it, and a seam along the surface joins
            # them. For a hole the STL's outlines run the other way and the face is turned over at the end.
            loops = sorted({run['loop'] for run in band.runs} - band.holes)
            lower = next(loop for loop in loops if band.winding[loop] == (-1 if band.hole else 1))
            upper = next(loop for loop in loops if loop != lower)
            # Each outline meets the seam at the ring's own angle, or, where it is all straight edges and has no vertex
            # there, at its vertex nearest to it (see _fit_stack). The seam then runs across the surface at a slant.
            turns_of = {lower: band.seam_turns.get(lower, band.seam)}
            turns_of[upper] = turns_of[lower] + math.remainder(band.seam_turns.get(upper, band.seam) - turns_of[lower], TWO_PI)
            walked, seam_at = {}, {}
            for loop in (lower, upper):
                here = turns_of[loop]
                parts, stops = [], []
                for run in (run for run in band.runs if run['loop'] == loop):
                    pieces, marks = run_parts(run, here if run['closed'] else run['from'], here)
                    parts += pieces
                    stops += marks
                    if run.get('shared') is not None:
                        shared[run['shared']] += pieces
                seam_at[loop] = next((key for key, turn in stops if abs(math.remainder(turn - here, TWO_PI)) < 1e-9), None)
                if seam_at[loop] is None:
                    raise _NoBand('the kernel did not accept its face', [band.number])
                parts = backwards(parts) if band.hole else parts
                begin = next(index for index, piece in enumerate(parts) if piece[2] == seam_at[loop])
                walked[loop] = parts[begin:] + parts[:begin]
            low, high = along_at(seam_at[lower]), along_at(seam_at[upper])
            if high - low <= EXACT_MM:
                raise _NoBand('the kernel did not accept its face', [band.number])

            def hold_seam_end(key, off):
                """A seam that ends a hair from its vertex: the vertex's tolerance covers that now, as an oval's ends do,
                not only once every curved face is made, or the kernel's check of this face finds the vertex off the
                seam's curve. Its stated gap is raised to the same at the end anyway."""
                if off > KERNEL_MM:
                    builder.UpdateVertex(vertex(key), max(BRep_Tool.Tolerance_s(vertex(key)), 1.1 * off))

            seam = turns_of[lower]
            if abs(turns_of[upper] - seam) > 1e-12:
                # across the surface at a slant: the line between its ends in the surface's own coordinates, and in
                # space a spline through points of the surface along that line
                ends_uv = np.array([[seam, low], [turns_of[upper], high]])
                count = 8
                for _ in range(8):
                    shares = np.linspace(0.0, 1.0, count + 1)
                    spots, wheres = TColgp_HArray1OfPnt(1, count + 1), TColStd_HArray1OfReal(1, count + 1)
                    for index, share in enumerate(shares.tolist(), start=1):
                        u, v = ends_uv[0] + share * (ends_uv[1] - ends_uv[0])
                        spots.SetValue(index, surface.Value(float(u), float(v)))
                        wheres.SetValue(index, share)
                    spline = GeomAPI_Interpolate(spots, wheres, False, 1e-12)
                    spline.Perform()
                    if not spline.IsDone():
                        raise _NoBand('the kernel did not accept its face', [band.number])
                    slant_curve = spline.Curve()
                    worst = max(slant_curve.Value(share).Distance(surface.Value(*(float(value) for value in
                                                                             ends_uv[0] + share * (ends_uv[1] - ends_uv[0]))))
                                for share in ((shares[:-1] + shares[1:]) / 2).tolist())
                    if worst <= CURVE_GAP_MM:
                        break
                    count *= 2
                seam_edge = TopoDS_Edge()
                builder.MakeEdge(seam_edge, slant_curve, KERNEL_MM)
                builder.Add(seam_edge, vertex(seam_at[lower]).Oriented(TopAbs_FORWARD))
                builder.Add(seam_edge, vertex(seam_at[upper]).Oriented(TopAbs_REVERSED))
                builder.Range(seam_edge, 0.0, 1.0)

                def drawn(shift):
                    poles = TColgp_Array1OfPnt2d(1, 2)
                    poles.SetValue(1, gp_Pnt2d(float(ends_uv[0][0] + shift), float(ends_uv[0][1])))
                    poles.SetValue(2, gp_Pnt2d(float(ends_uv[1][0] + shift), float(ends_uv[1][1])))
                    knots, multiplicities = TColStd_Array1OfReal(1, 2), TColStd_Array1OfInteger(1, 2)
                    knots.SetValue(1, 0.0)
                    knots.SetValue(2, 1.0)
                    multiplicities.SetValue(1, 2)
                    multiplicities.SetValue(2, 2)
                    return Geom2d_BSplineCurve(poles, knots, multiplicities, 1)

                gap = curve_gap(seam_edge, drawn(0.0), surface)
                builder.UpdateEdge(seam_edge, drawn(TWO_PI), drawn(0.0), face, max(KERNEL_MM, 1.1 * gap))
                stated_edges[id(seam_edge)] = gap
                for key in (seam_at[lower], seam_at[upper]):
                    off = surface.Value(
                        *(float(value) for value in ends_uv[0 if key == seam_at[lower] else 1])).Distance(point(place_of(key)))
                    stated_at[key] = max(stated_at[key], gap, off)
                    stated_by[key].add(band.number)
                    hold_seam_end(key, off)
                wires = [walked[lower] + [(seam_edge, True, seam_at[lower], seam_at[upper])] + walked[upper]
                         + [(seam_edge, False, seam_at[upper], seam_at[lower])]]
            else:
                if band.kind in ('torus', 'sphere'):   # the seam goes round the tube
                    outward = math.cos(seam) * band.first + math.sin(seam) * band.second
                    tube_centre = band.origin + middle * band.axis + major * outward
                    seam_edge = round_edge(seam_at[lower], low, seam_at[upper], high, tube_centre, outward, band.axis, minor)
                    for key, at in ((seam_at[lower], low), (seam_at[upper], high)):
                        # The circle round the tube lies on the surface; a vertex of a stretch on straight edges lies a
                        # hair off it, by what that stretch states (0.19 um on arm's tori, copy v1).
                        end = tube_centre + minor * (math.cos(at) * outward + math.sin(at) * band.axis)
                        off = float(np.linalg.norm(end - place_of(key)))
                        if off > KERNEL_MM:
                            stated_at[key] = max(stated_at[key], off)
                            stated_by[key].add(band.number)
                            hold_seam_end(key, off)
                    low = 0.0
                else:
                    seam_edge = BRepBuilderAPI_MakeEdge(vertices[seam_at[lower]], vertices[seam_at[upper]]).Edge()
                builder.UpdateEdge(seam_edge, Geom2d_Line(gp_Pnt2d(seam + TWO_PI, low), gp_Dir2d(0.0, 1.0)),
                                   Geom2d_Line(gp_Pnt2d(seam, low), gp_Dir2d(0.0, 1.0)), face, KERNEL_MM)
                if seam_at[lower] in stated_at or seam_at[upper] in stated_at:
                    # it ends at a vertex of a stretch on straight edges, which lies a little off the surface
                    gap = curve_gap(seam_edge, Geom2d_Line(gp_Pnt2d(seam, low), gp_Dir2d(0.0, 1.0)), surface)
                    builder.UpdateEdge(seam_edge, max(KERNEL_MM, 1.1 * gap))
                    stated_edges[id(seam_edge)] = gap
                    for key in (seam_at[lower], seam_at[upper]):
                        stated_at[key] = max(stated_at[key], gap)
                        stated_by[key].add(band.number)
                wires = [walked[lower] + [(seam_edge, True, seam_at[lower], seam_at[upper])] + walked[upper]
                         + [(seam_edge, False, seam_at[upper], seam_at[lower])]]
            mend_turns(wires[0], face, seam_edge, band.kind == 'torus')
        for loop in sorted(band.holes):                    # the holes in this face, each with an outline of its own
            parts = []
            for run in (run for run in band.runs if run['loop'] == loop):
                pieces = run_parts(run, run['from'], band.seam if band.shape == 'ring' else None)[0]
                parts += pieces
                if run.get('shared') is not None:
                    shared[run['shared']] += pieces
            wires.append(backwards(parts) if band.hole else parts)
        for stretch, pieces in shared.items():         # the flat face beside it sees those pieces as one run
            key, forward = agreed(list(stretch), False)
            arcs[key] = pieces if forward else backwards(pieces)
        for parts in wires:
            builder.Add(face, wire_of(parts))
        if band.hole:
            face = TopoDS.Face_s(face.Reversed())
        if not BRepCheck_Analyzer(face).IsValid():
            if _DEBUG_REJECTED is not None:
                _DEBUG_REJECTED.append((band.number, band.kind, face))
            raise _NoBand('the kernel did not accept its face', [band.number])
        made.append((face, int(band.faces[0]), ('curved', band.number)))

    # ---- flat faces
    def plane_face(normal, origin, wires):
        item = TopoDS_Face()
        builder.MakeFace(item, Geom_Plane(gp_Pln(point(origin), direction(normal))), KERNEL_MM)
        for wire in wires:
            builder.Add(item, wire)
        return item

    if stated_at:
        # A vertex of a stretch on straight edges carries the gaps beside it. The kernel's check calls an edge too short
        # when the tolerances of its two ends cover it, so where such a gap is large beside a short edge, the surfaces
        # that state it give way there.
        sizes = _feature_sizes(points, np.asarray(faces), _across(np.asarray(faces), table), owner)
        crowded = [key for key, gap in stated_at.items() if not isinstance(key, tuple) and gap > MESH_GAP_SHARE * sizes[key]]
        if crowded:
            worst = max(crowded, key=lambda key: stated_at[key] / sizes[key])
            raise _NoBand('a gap it would state is too large for a short edge beside it', sorted(stated_by[worst]),
                          {'vertex': worst, 'gap': True})
        for key, gap in stated_at.items():
            builder.UpdateVertex(vertex(key), max(KERNEL_MM, 1.1 * gap))

    # ---- where a surface ends on facets: a thin flat face between its circle and their edges, in the circle's plane
    closed_ends = 0
    for band in bands:
        for run in band.runs:
            if not run['facets']:
                continue
            key, forward = agreed(run['path'], run['closed'])
            drawn = arcs[('end', band.number) + key]
            rim = drawn if forward else backwards(drawn)   # the circle, walked the way the surface walks it
            path = run['path'] + run['path'][:1] if run['closed'] else run['path']
            chords = [edge(start, end) for start, end in zip(path, path[1:])]
            # The facets' edges are walked the way the surface walks its end, and the circle, which lies outside
            # them, the other way: seen along the circle's own axis the face turns against the way the surface goes.
            if run['kind'] == 'arc':                       # a circle about the axis, in a plane square to it
                about, onward, level = band.axis, run['sweep'] > 0, band.origin + run['height'] * band.axis
            else:                                          # the round of a torus's tube, in a plane that holds the axis
                outward = math.cos(run['turn']) * band.first + math.sin(run['turn']) * band.second
                about, onward, level = np.cross(outward, band.axis), rim[0][1], band.origin
            normal = about * (-1.0 if onward else 1.0)
            wires = [wire_of(chords), wire_of(backwards(rim))] if run['closed'] else [wire_of(chords + backwards(rim))]
            item = plane_face(normal, level, wires)
            if not BRepCheck_Analyzer(item).IsValid():
                raise _NoBand('the kernel did not accept the thin face that closes its end', [band.number])
            made.append((item, int(band.faces[0]), ('end', band.number)))
            closed_ends += 1

    for index, flat in enumerate(flats):
        wires = []
        for loop in flat.loops:
            parts = []
            for path, other, closed in _runs(loop, owner, table):
                key, forward = agreed(path, closed) if other >= len(flats) else (None, True)
                if key in arcs:
                    parts += arcs[key] if forward else backwards(arcs[key])
                    for item, _, start, end in arcs[key]:   # the straight edges among them are this face's too
                        pair = next((pair for pair in ((start, end), (end, start)) if edges.get(pair) is item), None)
                        if pair is not None:
                            uses[pair] += 1
                else:
                    parts += straight(path, closed) if other >= 0 else [edge(path[0], path[1])]
            wires.append(wire_of(parts))
        made.append((plane_face(flat.normal, flat.origin, wires), int(flat.faces[0]), ('flat', index)))
    loose = np.flatnonzero(owner < 0)
    for index in loose:
        a, b, c = (int(corner) for corner in faces[index])
        normal = np.cross(points[b] - points[a], points[c] - points[a])
        length = float(np.linalg.norm(normal))
        if length <= 0.0:
            raise RuntimeError('A triangle that stays a triangle has no area.')
        made.append((plane_face(normal / length, points[a], [wire_of([edge(a, b), edge(b, c), edge(c, a)])]), int(index),
                     ('triangle', int(index))))
    if any(count != 2 for count in uses.values()):
        raise RuntimeError('An edge of the surface is not shared by exactly two faces.')

    shell_of = np.empty(len(faces), dtype=int)
    for number, members in enumerate(shells):
        shell_of[members] = number
    sorted_faces = [[] for _ in shells]
    for item, triangle, _ in made:
        sorted_faces[shell_of[triangle]].append(item)
    solids = []
    for members in sorted_faces:
        shell = TopoDS_Shell()
        builder.MakeShell(shell)
        for item in members:
            builder.Add(shell, item)
        shell.Closed(True)
        solid = TopoDS_Solid()
        builder.MakeSolid(solid)
        builder.Add(solid, shell)
        solids.append(solid)
    if len(solids) == 1:
        shape = solids[0]
    else:
        shape = TopoDS_Compound()
        builder.MakeCompound(shape)
        for solid in solids:
            builder.Add(shape, solid)
    return shape, {'flat_faces': len(flats), 'cylinder_faces': sum(1 for band in bands if band.kind == 'cylinder'),
                   'cone_faces': sum(1 for band in bands if band.kind == 'cone'),
                   'torus_faces': sum(1 for band in bands if band.kind == 'torus'),
                   'sphere_faces': sum(1 for band in bands if band.kind == 'sphere'),
                   'ring_cylinders': sum(1 for band in bands if band.kind == 'cylinder' and band.shape == 'ring'),
                   'elliptical_edges': len(ovals), 'crossing_edges': len(crossings), 'ends_on_facets': closed_ends,
                   'drawn_whole_on_straight_edges': len({number for numbers in stated_by.values() for number in numbers}),
                   'edges_stating_a_gap': sum(1 for gap in stated_edges.values() if gap > KERNEL_MM),
                   'largest_stated_gap_mm': float(max(stated_at.values(), default=0.0)),
                   'triangle_faces': int(len(loose))}, [(item, what) for item, _, what in made], [
        item for key, item in vertices.items() if isinstance(key, tuple) and key[0] == 'on']


def _set_aside(solid, made, flats, bands, state):
    """After the kernel's check rejected the solid: leave faceted what its complaints point at.

    A curved face it rejects stays faceted. A flat face it rejects has usually been cut by a true arc that
    bulges past the STL's chords into something close by, so the curved faces that put arcs on it stay faceted.
    Returns False when the complaints point at nothing that can be given back.
    """
    from OCP.BRepCheck import BRepCheck_Analyzer, BRepCheck_NoError
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX, TopAbs_WIRE

    from .rebuild_kernel import _subshapes, occ_items

    analyzer = BRepCheck_Analyzer(solid, True, True)   # in parallel: the same verdicts, sooner

    def rejected(face):
        if analyzer.IsValid(face):                     # nothing wrong with it or with anything on it: nearly every face, and quick
            return False
        own = analyzer.Result(face)
        if own is not None and any(status != BRepCheck_NoError for status in occ_items(own.Status())):
            return True
        for kind in (TopAbs_WIRE, TopAbs_EDGE, TopAbs_VERTEX):
            for part in _subshapes(face, kind):
                result = analyzer.Result(part)
                if result is None:
                    continue
                result.InitContextIterator()
                while result.MoreShapeInContext():
                    if result.ContextualShape().IsSame(face) and any(
                            status != BRepCheck_NoError for status in occ_items(result.StatusOnShape())):
                        return True
                    result.NextShapeInContext()
        return False

    changed = False
    for face, (kind, key) in made:
        if kind == 'triangle' or not rejected(face):
            continue
        changed = True
        if kind in ('curved', 'end'):
            state.give_up(key, 'the kernel did not accept its face' if kind == 'curved'
                          else 'the kernel did not accept the thin face that closes its end')
            continue
        beside = [band for band in bands
                  if any((run['kind'] in ('arc', 'ellipse') or band.kind in ('torus', 'sphere')) and run['other'] == key
                         for run in band.runs)]
        blends = [band for band in beside if band.kind in ('torus', 'sphere') or any(run['cross'] for run in band.runs)]
        state.asked[flats[key].group] += 1
        if blends and state.asked[flats[key].group] == 1:
            beside = blends                            # first the blends on it: they are the most delicate of what it carries
        for band in beside:
            state.give_up(band.number, 'a flat face beside it would be cut by its true arc')
        if not beside:
            state.removed[flats[key].group].update(flats[key].faces.tolist())
    return changed


def found_with_blends(found, named):
    """The recognition result with the blends rebuild_blends named: what a solid on the STL surface is judged by."""
    if not named:
        return found
    from .rebuild_recognise import Cylinder

    taken = np.unique(np.concatenate([faces for _, _, faces in named]))
    cylinders, revolved = list(found['cylinders']), list(found['revolved'])
    for index, cylinder in enumerate(cylinders):       # what a blend took from a recognised surface is no longer on it
        if len(cylinder.faces) and np.isin(cylinder.faces, taken).any():
            less = Cylinder(cylinder.axis, cylinder.point, cylinder.radius)
            less.thread, less.faces = cylinder.thread, np.setdiff1d(cylinder.faces, taken)
            cylinders[index] = less
    for index, surface in enumerate(revolved):
        if len(surface.faces) and np.isin(surface.faces, taken).any():
            less = Revolved(surface.kind, surface.axis, surface.point, surface.numbers)
            less.faces = np.setdiff1d(surface.faces, taken)
            revolved[index] = less
    label, unnamed = list(found['label']), np.array(found['unnamed'], dtype=bool)
    for kind, surface, faces in named:
        if kind == 'cylinder':
            more = Cylinder(surface.axis, surface.point, surface.radius)
            cylinders.append(more)
            number = len(cylinders) - 1
        else:
            more = Revolved(kind, surface.axis, surface.point, surface.numbers)
            revolved.append(more)
            number = len(revolved) - 1
        more.faces = np.asarray(faces, dtype=int)
        for face in more.faces.tolist():
            label[face] = (kind, number)
        unnamed[more.faces] = False
    return {**found, 'cylinders': cylinders, 'revolved': revolved, 'label': label, 'unnamed': unnamed}


def build_on_mesh(mesh, found, max_deviation=0.1, judged=None):
    """The STL's surface as a solid: flat regions, cylinders, cones, tori and spheres as single faces where exact,
    the rest facets.

    `judged`, a dictionary, is given the recognition result under 'found' with the blends that
    were named for this solid added: the result to measure its surfaces against.

    Returns (solid, facts). Separate bodies are built one by one. Raises LeftAlone when a shell is
    a sealed cavity inside another, which this builder does not handle.
    """
    from .converter import ConversionError, Options, _face_normals_and_groups
    from .rebuild_blends import name_blends
    from .volume_exact import shape_metrics

    shells = trimesh.graph.connected_components(mesh.face_adjacency, nodes=np.arange(len(mesh.faces)))
    for shell in shells:
        corners = mesh.vertices[mesh.faces[shell]] - mesh.vertices[mesh.faces[shell[0]][0]]
        if float(np.einsum('ij,ij->i', corners[:, 0], np.cross(corners[:, 1], corners[:, 2])).sum()) <= 0:
            raise LeftAlone('the STL holds a sealed cavity, which this route does not build')
    table = _directed(mesh.faces)
    across = _across(mesh.faces, table)
    problems = []
    prepared = None                                   # what a tier worked out before it found it had nothing to draw
    # Each tier is what the one before it built before it could do more: if a tier fails outright, the solid is the
    # one the tier after it gives. The second is the solid as it was before surfaces were drawn whole on the straight
    # edges of what lies beyond, the third as it was before surfaces could end on facets.
    # The first tier is tried with rolling-ball fillets drawn as one face each (rebuild_pipes) where there are any, and
    # again as before if one of them could not be drawn so.
    for label, with_flats, with_curved, with_blends, with_ends, whole, pipes in (
            ('flat faces, cylinders, cones and blends', True, True, True, True, True, True),
            ('flat faces, cylinders, cones and blends', True, True, True, True, True, False),
            ('flat faces, cylinders, cones and blends, cut to what can be drawn exactly', True, True, True, True, False, False),
            ('flat faces, cylinders, cones and blends, none ending on facets', True, True, True, False, False, False),
            ('flat faces, cylinders and cones', True, True, False, False, False, False),
            ('flat faces', True, False, False, False, False, False),
            ('triangles only', False, False, False, False, False, False)):
        checkpoint()
        found_pipes = 0
        try:
            setup = (with_flats, with_curved, with_blends, with_ends)
            if prepared is not None and prepared[0] == setup:
                # The tier before found no rolling-ball fillets and stopped before drawing anything: it asked for the
                # same as this one, and what it worked out is untouched. It is used again rather than worked out twice.
                groups, planes, named, search_failed, strays, candidates = prepared[1]
            else:
                groups = _face_normals_and_groups(mesh, Options(max_triangles=10**9, max_faces=10**9))[0] if with_flats else []
                if with_ends:                         # also the flat regions whose outline touches itself at a vertex
                    groups = groups + _more_flat_groups(mesh, groups, table)
                planes = _regularise(mesh, groups)
                named, search_failed = [], None
                if with_blends:
                    try:
                        named = name_blends(mesh, found, across, groups, max_deviation)
                    except Exception as exc:          # the search is an extra: without it the solid is what recognition alone gives
                        search_failed = str(exc) or type(exc).__name__
                strays = []                           # what cylinders and cones took in of the triangles beside them
                candidates = _candidates(found, across, named, mesh if with_blends else None, with_blends,
                                         groups if with_ends else None, max_deviation, strays) if with_curved else []
            prepared = None
            if pipes:
                ready = (groups, planes, named, search_failed, strays, candidates)
                candidates, found_pipes = find_pipes(candidates, mesh, across,
                                                     {id(surface) for surface in list(found['cylinders']) + list(found['revolved'])})
                if not found_pipes:
                    prepared = (setup, ready)         # find_pipes found nothing and changed nothing
                    continue                          # nothing to draw so: the tier as before
            state = _State(mesh, groups)
            state.slanted, state.ends, state.crossing, state.whole = with_blends, with_ends, with_ends, whole
            state.fit_limit = WHOLE_FIT_SHARE * max_deviation
            state.recognised = {id(surface) for surface in list(found['cylinders']) + list(found['revolved'])}
            repairs = 0
            while True:
                checkpoint()
                flats, bands, owner, points = _plan(mesh, groups, planes, candidates, across, table, state)
                try:
                    solid, facts, made, corners = _assemble(mesh, flats, bands, owner, points, table, shells)
                except _NoBand as exc:                # the kernel rejected the face of one patch, or a gap it states
                    detail = exc.detail or {}
                    for number in exc.numbers:
                        state.give_up(number, str(exc), corners=None if detail.get('vertex') is None else [detail['vertex']],
                                      loosen=not detail.get('gap'))
                    continue
                try:
                    shape_metrics(solid)
                except ConversionError:
                    if not _set_aside(solid, made, flats, bands, state):
                        raise
                    continue
                touching = _interfering(solid, points) if with_flats else []
                if not touching:
                    break
                if repairs == SELF_CHECK_ROUNDS:
                    raise RuntimeError(f'the surface still met itself at {len(touching)} vertices after '
                                       f'{SELF_CHECK_ROUNDS} local repairs')
                repairs += 1
                if state.release(flats, bands, owner, touching, 'the surface met itself beside it',
                                 last=repairs == SELF_CHECK_ROUNDS):
                    repairs -= 1                      # only corners given back that were drawn for small flat faces
            drawn_pipes = sum(1 for band in bands if band.kind == 'pipe' and band.number not in state.loose)
            if pipes and drawn_pipes < found_pipes:
                raise RuntimeError(f'{found_pipes - drawn_pipes} of {found_pipes} rolling-ball fillets could not be drawn '
                                   'as one face; built as before')
            merged = merge_faces(solid, kept=corners)      # faces left side by side on one plane or one cylinder
            try:
                shape_metrics(merged)
                solid = merged
            except Exception:                         # the unmerged solid is sound; keep it
                pass
            left = Counter()
            patches = Counter(state.dropped.values())
            for number, reason in state.dropped.items():
                left[reason] += len(candidates[number][2])
            for reason, given_up in state.cut.values():
                patches[reason] += 1
                left[reason] += given_up
            blends = Counter()
            for kind, _, faces in named:
                blends[kind] += len(faces)
            gained = np.unique(np.concatenate([faces for _, _, faces in strays])) if strays else np.empty(0, dtype=int)
            if judged is not None:
                kept = [(kind, surface, np.setdiff1d(faces, gained)) for kind, surface, faces in named]
                judged['found'] = found_with_blends(found, [piece for piece in kept if len(piece[2])] + strays)
            return solid, {**facts, 'rolling_ball_fillets': drawn_pipes,
                           'triangles_named_as_blends': dict(blends), 'stray_triangles_gathered': int(len(gained)),
                           **({'blend_search_failed': search_failed} if search_failed else {}),
                           'curved_patches_left_faceted': dict(patches),
                           'curved_patches_cut_to_their_clear_strips': len(state.cut),
                           'curved_triangles_left_faceted': dict(left),
                           'triangles_given_up_by_flat_faces': state.trimmed, 'self_check_repairs': repairs,
                           'tier': label, 'earlier_tiers_failed': problems}
        except Exception as exc:
            if pipes and not found_pipes:
                continue                              # it failed before any rolling-ball fillet came into it: the next tier says why
            problems.append(f'{label}{", rolling-ball fillets as one face" if pipes else ""}: {str(exc) or type(exc).__name__}')
    raise LeftAlone('the STL surface could not be built into a solid (' + '; '.join(problems) + ')')


def judged_without_thread_stand_ins(found):
    """The recognition result as this route must be judged: threads are kept as facets, not replaced."""
    plain = dict(found)
    plain['threaded'] = np.zeros_like(found['threaded'])
    plain['label'] = [('raw', -1) if threaded else label for label, threaded in zip(found['label'], found['threaded'])]
    cylinders = []
    for cylinder in found['cylinders']:
        if cylinder.thread is not None:
            cylinder = type(cylinder)(cylinder.axis, cylinder.point, cylinder.radius)   # same place, no thread, no faces
        cylinders.append(cylinder)
    plain['cylinders'] = cylinders
    plain['threads'] = []
    return plain
