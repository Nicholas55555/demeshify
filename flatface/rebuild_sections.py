"""Rebuild the body of a part from its cross-sections (prototype rebuild engine).

Most machined and printed parts are stacks of extrusions: every face is a cap (square to one
direction) or a wall (parallel to it). For such a part the designer's sketch can be read back:

  1. find the direction most of the surface is square or parallel to
  2. cut the part into slabs at each cap level; inside a slab the cross-section is constant
  3. slice each slab once and read the section as closed chains of wall pieces
  4. every run of pieces on one plane becomes a LINE, every run on one cylinder an ARC
  5. extrude each section through its slab and fuse the slabs

The sections are also written as a DXF, and as a Fusion 360 script that redraws them as
sketches and extrudes them. The script is not run or checked in Fusion by this program.
"""
from __future__ import annotations

import math
from collections import Counter

import numpy as np

from .rebuild_kernel import fuse_and_unify
from .rebuild_recognise import cross3, frame

SQUARE_DEG = 0.1               # how exactly a face must be a cap or a wall
SLICE_FRACTIONS = (0.5, 0.25, 0.75, 0.125, 0.875, 0.06, 0.94)
MIN_SLAB_MM = 1e-4


def extrusion_axis(mesh, regions, cylinders):
    """The direction most of the surface is either square to or parallel to, and that share."""
    areas, normals = mesh.area_faces, mesh.face_normals
    candidates = [cylinder.axis for cylinder in cylinders]
    candidates += [region['normal'] for region in sorted(regions, key=lambda region: -region['area'])[:12]
                   if not region['degenerate']]
    tried, best = [], (0.0, None)
    for axis in candidates:
        if any(abs(axis @ other) > 1 - 1e-9 for other in tried):
            continue
        tried.append(axis)
        along = np.abs(normals @ axis)
        fits = (along <= math.sin(math.radians(SQUARE_DEG))) | (along >= math.cos(math.radians(SQUARE_DEG)))
        share = float(areas[fits].sum() / areas.sum())
        if share > best[0]:
            best = (share, axis)
    share, axis = best
    if axis is not None:
        axis = np.asarray(axis, dtype=float)
        # Caps are measured planes; a fitted cylinder axis is an estimate. Where the two agree to
        # within the cap tolerance, the largest cap decides the direction.
        caps = [region for region in regions if not region['degenerate']
                and abs(region['normal'] @ axis) >= math.cos(math.radians(SQUARE_DEG))]
        if caps:
            normal = max(caps, key=lambda region: region['area'])['normal']
            axis = normal * (1.0 if normal @ axis > 0 else -1.0)
        if axis[int(np.argmax(np.abs(axis)))] < 0:
            axis = -axis
        snapped = np.round(axis)                     # a direction within rounding of X, Y or Z is that axis
        if np.abs(axis - snapped).max() < 1e-7 and np.count_nonzero(snapped) == 1:
            axis = snapped
        axis = axis + 0.0                            # no negative zeros in reports and scripts
    return share, axis


def section_frame(axis):
    """In-plane directions u, v with u x v = axis. For an extrusion along Z they are X and Y,
    so sections and the Fusion script land where the STL is."""
    for world, (u, v) in enumerate((((0, 1, 0), (0, 0, 1)), ((0, 0, 1), (1, 0, 0)), ((1, 0, 0), (0, 1, 0)))):
        if abs(axis[world] - 1) < 1e-12:
            return np.asarray(u, dtype=float), np.asarray(v, dtype=float)
    return frame(axis)


def cap_levels(found, axis, merge=MIN_SLAB_MM):
    """Heights of the recognised flat faces square to the axis, and how many were merged as too close.

    One level per recognised face, at the height of its area centre. Taking a level from every
    triangle instead turns a face that is a few thousandths of a degree out of square, or a row of
    faces meant to be coplanar that differ in the fourth decimal, into a staircase of slabs a
    ten-thousandth of a millimetre thick, which the kernel cannot fuse soundly.

    Levels still closer together than `merge` become one, at the height of whichever carries more
    area, so large faces stay exactly where the STL has them.
    """
    cosine = math.cos(math.radians(SQUARE_DEG))
    levels = []                                       # [height, cap area]
    for plane in found['planes']:
        if abs(plane['normal'] @ axis) >= cosine:
            parts = [found['regions'][index] for index in plane['regions']]
            area = sum(part['area'] for part in parts)
            if area > 0:
                levels.append([sum(part['area'] * float(part['center'] @ axis) for part in parts) / area, area])
    levels.sort()
    distinct = len(levels)
    while True:                                       # repeat until no two kept levels are within `merge`
        clusters = []                                 # [kept height, its area, first height in the cluster]
        for height, area in levels:
            if clusters and height - clusters[-1][2] <= merge:
                if area > clusters[-1][1]:
                    clusters[-1][0], clusters[-1][1] = height, area
            else:
                clusters.append([height, area, height])
        if len(clusters) == len(levels):
            return [height for height, _ in levels], distinct - len(levels)
        levels = [[height, area] for height, area, _ in clusters]


def slice_loops(mesh, axis, height, label):
    """Closed chains of (start point, wall label) where the plane at this height meets the mesh.

    Segments are ordered so material lies to the left when looking against the axis, which makes
    outer boundaries counter-clockwise and holes clockwise. Chains are joined through shared mesh
    edges, so no coordinates are compared.
    """
    # Plain arrays, read once. Indexing one of the mesh's own arrays marks the mesh as possibly changed, and
    # the next mesh.face_normals then hashes all of it again: once per crossing triangle, that was most of
    # the time this route took on a large part.
    vertices, faces, normals = np.asarray(mesh.vertices), np.asarray(mesh.faces), np.asarray(mesh.face_normals)
    distance = vertices @ axis - height
    above = distance > 0
    crossing = np.flatnonzero(above[faces].any(axis=1) & ~above[faces].all(axis=1))
    follow, point = {}, {}
    for face in crossing:
        a, b, c = (int(k) for k in faces[face])
        keys = []
        for start, end in ((a, b), (b, c), (c, a)):
            if above[start] != above[end]:
                key = (min(start, end), max(start, end))
                if key not in point:
                    t = distance[start] / (distance[start] - distance[end])
                    point[key] = vertices[start] + t * (vertices[end] - vertices[start])
                keys.append(key)
        first, second = keys
        if (point[second] - point[first]) @ cross3(axis, normals[face]) < 0:
            first, second = second, first
        follow[first] = (second, int(face))
    loops = []
    while follow:
        start = key = next(iter(follow))
        loop = []
        while True:
            following, face = follow.pop(key)
            loop.append((point[key], label[face]))
            key = following
            if key == start:
                break
            if key not in follow:
                raise RuntimeError('A cross-section of the STL is not a set of closed loops.')
        loops.append(loop)
    return loops


def fit_entities(loop, cylinders, to_plane, line_tol):
    """Turn one closed chain into lines, arcs or a circle. Returns (entities, polygon)."""
    count = len(loop)
    labels = [label for _, label in loop]
    points = np.asarray([to_plane(point) for point, _ in loop])
    change = next((i for i in range(count) if labels[i] != labels[i - 1]), None)
    if change is None:
        runs = [(labels[0], list(range(count)))]
    else:
        runs = []
        for offset in range(count):
            i = (change + offset) % count
            if runs and runs[-1][0] == labels[i]:
                runs[-1][1].append(i)
            else:
                runs.append((labels[i], [i]))
    entities = []
    for (kind, number), members in runs:
        chain = np.asarray([points[i] for i in members] + [points[(members[-1] + 1) % count]])
        closed = change is None
        if kind == 'cylinder':
            cylinder = cylinders[number]
            center = to_plane(cylinder.point)
            angles = np.unwrap(np.arctan2(chain[:, 1] - center[1], chain[:, 0] - center[0]))
            sweep = float(angles[-1] - angles[0])
            if closed:
                entities.append({'type': 'circle', 'center': center, 'radius': cylinder.radius,
                                 'clockwise': sweep < 0, 'start': chain[0]})
                continue
            if abs(sweep) > 1e-9 and np.linalg.norm(chain[-1] - chain[0]) > 0:
                entities.append({'type': 'arc', 'start': chain[0], 'end': chain[-1], 'center': center,
                                 'radius': cylinder.radius, 'sweep': sweep,
                                 'middle': center + cylinder.radius * np.array([math.cos(angles[0] + sweep / 2),
                                                                                math.sin(angles[0] + sweep / 2)])})
                continue
        chord = chain[-1] - chain[0]
        length = float(np.linalg.norm(chord))
        between = chain[1:-1] - chain[0]
        straight = kind == 'plane' and not closed and length > 0 and float(
            np.abs(between[:, 0] * chord[1] - between[:, 1] * chord[0]).max(initial=0.0)) / length <= line_tol
        if straight:
            entities.append({'type': 'line', 'start': chain[0], 'end': chain[-1]})
        else:  # unrecognised wall: keep its facets as short lines
            for k in range(len(chain) - 1):
                if np.linalg.norm(chain[k + 1] - chain[k]) > 0:
                    entities.append({'type': 'line', 'start': chain[k], 'end': chain[k + 1], 'raw': True})
    return entities, points


def signed_area(polygon):
    x, y = polygon[:, 0], polygon[:, 1]
    return float(0.5 * (x @ np.roll(y, -1) - y @ np.roll(x, -1)))


def inside(point, polygon):
    x, y = polygon[:, 0], polygon[:, 1]
    xn, yn = np.roll(x, -1), np.roll(y, -1)
    crosses = (y > point[1]) != (yn > point[1])
    with np.errstate(divide='ignore', invalid='ignore'):
        at = x + (point[1] - y) * (xn - x) / (yn - y)
    return bool(np.count_nonzero(crosses & (point[0] < at)) % 2)


def build_slab(sections, lift, axis, bottom, top):
    """Extrude one slab's outer loops (each with the holes inside it) from bottom to top."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.GC import GC_MakeArcOfCircle
    from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pln, gp_Pnt, gp_Vec
    from OCP.ShapeFix import ShapeFix_Face
    from OCP.TopoDS import TopoDS

    def at(xy):
        return gp_Pnt(*map(float, lift(xy, bottom)))

    def wire(entities):
        maker = BRepBuilderAPI_MakeWire()
        for entity in entities:
            if entity['type'] == 'line':
                edge = BRepBuilderAPI_MakeEdge(at(entity['start']), at(entity['end'])).Edge()
            elif entity['type'] == 'arc':
                curve = GC_MakeArcOfCircle(at(entity['start']), at(entity['middle']), at(entity['end'])).Value()
                edge = BRepBuilderAPI_MakeEdge(curve).Edge()
            else:
                circle = gp_Circ(gp_Ax2(at(entity['center']), gp_Dir(*map(float, axis))), float(entity['radius']))
                edge = BRepBuilderAPI_MakeEdge(circle).Edge()
            maker.Add(edge)
        if not maker.IsDone():
            raise RuntimeError('A section loop did not close into a wire.')
        made = maker.Wire()
        if entities[0]['type'] == 'circle' and entities[0]['clockwise']:
            made = TopoDS.Wire_s(made.Reversed())
        return made

    plane = gp_Pln(at(np.zeros(2)), gp_Dir(*map(float, axis)))
    prisms = []
    for outer, holes in sections:
        maker = BRepBuilderAPI_MakeFace(plane, wire(outer), True)
        for hole in holes:
            maker.Add(wire(hole))
        face = maker.Face()
        if not BRepCheck_Analyzer(face).IsValid():
            fixer = ShapeFix_Face(face)
            fixer.Perform()
            face = fixer.Face()
            if not BRepCheck_Analyzer(face).IsValid():
                raise RuntimeError('A section did not make a valid flat face.')
        prisms.append(BRepPrimAPI_MakePrism(face, gp_Vec(*map(float, axis * (top - bottom)))).Shape())
    return prisms


def build_body(mesh, found, axis, min_slab=MIN_SLAB_MM):
    """Extrude one section per slab. Only walls along the axis become lines and arcs.

    Returns the fused solid, the slabs (each a dict with bottom, top and loops), a count of the
    sketch pieces used, and how many near-coincident cap levels were merged (see cap_levels).
    """
    u, v = section_frame(axis)
    scale = float(np.linalg.norm(mesh.bounds[1] - mesh.bounds[0]))
    along_axis = math.cos(math.radians(SQUARE_DEG))
    square = math.sin(math.radians(SQUARE_DEG))
    wall_label = []
    for face, (kind, number) in enumerate(found['label']):
        if kind == 'cylinder' and abs(found['cylinders'][number].axis @ axis) >= along_axis:
            wall_label.append((kind, number))
        elif kind == 'plane' and abs(found['planes'][number]['normal'] @ axis) <= square:
            wall_label.append((kind, number))
        else:
            wall_label.append(('raw', face))        # each off-axis triangle stands alone in a section

    def to_plane(point):
        return np.array([point @ u, point @ v])

    def lift(xy, height):
        return u * xy[0] + v * xy[1] + axis * height

    # Levels come from recognised flat faces only, so thread flanks never count as caps.
    levels, merged_levels = cap_levels(found, axis, max(min_slab, MIN_SLAB_MM))
    heights = mesh.vertices @ axis
    slabs, prisms, counts = [], [], Counter()
    for bottom, top in zip(levels[:-1], levels[1:]):
        best = None
        for fraction in SLICE_FRACTIONS:
            cut = bottom + fraction * (top - bottom)
            if np.abs(heights - cut).min() <= 1e-7:
                continue
            loops = slice_loops(mesh, axis, cut, wall_label)
            raw = sum(1 for loop in loops for _, (kind, _) in loop if kind == 'raw')
            if best is None or raw < best[0]:
                best = (raw, loops)
            if raw == 0:
                break
        if best is None or not best[1]:
            continue
        fitted = [fit_entities(loop, found['cylinders'], to_plane, 1e-6 * scale) for loop in best[1]]
        fitted = [(entities, polygon) for entities, polygon in fitted if entities]
        outers = [[entities, [], polygon, abs(signed_area(polygon))]
                  for entities, polygon in fitted if signed_area(polygon) > 0]
        for entities, polygon in fitted:
            if signed_area(polygon) <= 0:
                homes = [section for section in outers if inside(polygon[0], section[2])]
                if homes:
                    min(homes, key=lambda section: section[3])[1].append(entities)
        prisms += build_slab([(section[0], section[1]) for section in outers], lift, axis, bottom, top)
        slabs.append({'bottom': bottom, 'top': top,
                      'loops': [{'entities': entities, 'polygon': polygon, 'outer': signed_area(polygon) > 0}
                                for entities, polygon in fitted]})
        for entities, _ in fitted:
            counts.update('unfitted line' if entity.get('raw') else entity['type'] for entity in entities)
    if not prisms:
        raise RuntimeError('No section could be extruded along the chosen direction.')
    return fuse_and_unify(prisms), slabs, counts, merged_levels


# ----------------------------------------------------------------------------- outputs

def write_dxf(target, slabs):
    """Each slab's section on its own layer: closed polylines with arc bulges, and circles."""
    import ezdxf
    from ezdxf import units

    document = ezdxf.new('R2010')
    document.units = units.MM
    space = document.modelspace()
    for number, slab in enumerate(slabs):
        layer = f'slab{number + 1}_{slab["bottom"]:.3f}_to_{slab["top"]:.3f}'.replace('-', 'm')
        document.layers.add(layer)
        for loop in slab['loops']:
            entities = loop['entities']
            if entities[0]['type'] == 'circle':
                space.add_circle(tuple(map(float, entities[0]['center'])), float(entities[0]['radius']),
                                 dxfattribs={'layer': layer})
                continue
            corners = [(float(entity['start'][0]), float(entity['start'][1]),
                        math.tan(entity['sweep'] / 4) if entity['type'] == 'arc' else 0.0) for entity in entities]
            space.add_lwpolyline(corners, format='xyb', close=True, dxfattribs={'layer': layer})
    document.saveas(str(target))


FUSION_TEMPLATE = '''"""{title}

Written by Demeshify {version} (prototype rebuild) from {source}. Units below are millimetres.
Run from Fusion: Utilities > Scripts and Add-Ins > Scripts > + > choose this file's folder > Run.
Creates {slab_count} sketch(es) and {slab_count} extrude(s) in the active design.

This script was generated and syntax-checked. It has not been run in Fusion itself, but scripts like it drew four test
parts there exactly. Compare its body with the STEP file before you rely on it.
The part is drawn with its extrusion direction along Z. {placement}
"""
import math
import traceback

import adsk.core
import adsk.fusion

# (bottom_mm, top_mm, loops). A loop is (is_outer, (xmin, ymin, xmax, ymax), pieces).
# A piece is ('line', x1, y1, x2, y2), ('arc', x1, y1, xm, ym, x2, y2) or ('circle', cx, cy, r).
SLABS = {slabs}

CM = 0.1  # Fusion's API works in centimetres


def _draw(sketch, pieces):
    curves = sketch.sketchCurves
    point = adsk.core.Point3D.create
    first = previous = None
    for piece in pieces:
        if piece[0] == 'circle':
            curves.sketchCircles.addByCenterRadius(point(piece[1] * CM, piece[2] * CM, 0), piece[3] * CM)
            continue
        start = previous if previous is not None else point(piece[1] * CM, piece[2] * CM, 0)
        last = piece is pieces[-1]
        end = first if last and first is not None else point(piece[-2] * CM, piece[-1] * CM, 0)
        if piece[0] == 'line':
            curve = curves.sketchLines.addByTwoPoints(start, end)
        else:
            curve = curves.sketchArcs.addByThreePoints(start, point(piece[3] * CM, piece[4] * CM, 0), end)
        # Fusion keeps every arc counter-clockwise, so one drawn clockwise has its start and end swapped. The end
        # is therefore the point lying where this piece ends, whatever Fusion calls it.
        ends = sorted((curve.startSketchPoint, curve.endSketchPoint), key=lambda found: math.hypot(
            found.geometry.x - piece[-2] * CM, found.geometry.y - piece[-1] * CM))
        if first is None:
            first = ends[1]
        previous = ends[0]


def _is_material(profile, loops):
    box = profile.boundingBox
    low, high = box.minPoint, box.maxPoint
    for is_outer, (xmin, ymin, xmax, ymax), _ in loops:
        close = (abs(low.x - xmin * CM) < 1e-4 and abs(low.y - ymin * CM) < 1e-4
                 and abs(high.x - xmax * CM) < 1e-4 and abs(high.y - ymax * CM) < 1e-4)
        if close:
            return is_outer
    return False


def run(context):
    ui = None
    try:
        app = adsk.core.Application.get()
        ui = app.userInterface
        design = adsk.fusion.Design.cast(app.activeProduct)
        if design is None:
            ui.messageBox('Open a design first.')
            return
        root = design.rootComponent
        body = None
        for number, (bottom, top, loops) in enumerate(SLABS):
            planes = root.constructionPlanes
            plane_input = planes.createInput()
            plane_input.setByOffset(root.xYConstructionPlane, adsk.core.ValueInput.createByReal(bottom * CM))
            plane = planes.add(plane_input)
            sketch = root.sketches.add(plane)
            sketch.name = 'Section %d (%.3f to %.3f mm)' % (number + 1, bottom, top)
            sketch.isComputeDeferred = True
            for _, _, pieces in loops:
                _draw(sketch, pieces)
            sketch.isComputeDeferred = False
            chosen = adsk.core.ObjectCollection.create()
            for profile in sketch.profiles:
                if _is_material(profile, loops):
                    chosen.add(profile)
            if chosen.count == 0:
                raise RuntimeError('No closed profile found in ' + sketch.name)
            extrudes = root.features.extrudeFeatures
            operation = (adsk.fusion.FeatureOperations.NewBodyFeatureOperation if body is None
                         else adsk.fusion.FeatureOperations.JoinFeatureOperation)
            extrude_input = extrudes.createInput(chosen, operation)
            extrude_input.setDistanceExtent(False, adsk.core.ValueInput.createByReal((top - bottom) * CM))
            feature = extrudes.add(extrude_input)
            if body is None:
                body = feature.bodies.item(0)
        ui.messageBox('{title}: %d sketch(es) and extrude(s) created.' % len(SLABS))
    except Exception:
        if ui:
            ui.messageBox('Failed:\\n' + traceback.format_exc())
'''


def _number(value):
    return round(float(value), 6) + 0.0              # six decimals, and never a negative zero


def fusion_slabs(slabs):
    """Sections as plain numbers for the Fusion script."""
    plain = []
    for slab in slabs:
        loops = []
        for loop in slab['loops']:
            entities, polygon = loop['entities'], loop['polygon']
            pieces = []
            for entity in entities:
                if entity['type'] == 'line':
                    pieces.append(('line', *entity['start'], *entity['end']))
                elif entity['type'] == 'arc':
                    pieces.append(('arc', *entity['start'], *entity['middle'], *entity['end']))
                else:
                    pieces.append(('circle', *entity['center'], entity['radius']))
            if entities[0]['type'] == 'circle':
                centre, radius = entities[0]['center'], entities[0]['radius']
                box = (centre[0] - radius, centre[1] - radius, centre[0] + radius, centre[1] + radius)
                outer = not entities[0]['clockwise']
            else:
                low, high = polygon.min(axis=0), polygon.max(axis=0)
                for entity in entities:                  # an arc can bulge past its end points
                    if entity['type'] == 'arc':
                        first = math.atan2(entity['start'][1] - entity['center'][1],
                                           entity['start'][0] - entity['center'][0])
                        for k in range(1, 16):
                            angle = first + entity['sweep'] * k / 16
                            point = entity['center'] + entity['radius'] * np.array([math.cos(angle), math.sin(angle)])
                            low, high = np.minimum(low, point), np.maximum(high, point)
                box = (low[0], low[1], high[0], high[1])
                outer = loop['outer']
            loops.append((bool(outer), tuple(_number(x) for x in box),
                          [piece[0:1] + tuple(_number(x) for x in piece[1:]) for piece in pieces]))
        plain.append((_number(slab['bottom']), _number(slab['top']), loops))
    return plain


def fusion_script(title, source_name, version, slabs, axis):
    """Text of a Fusion 360 Python script that redraws the sections and extrudes them."""
    along_z = abs(axis[2] - 1) < 1e-12
    placement = ("The STL's extrusion direction is Z, so the numbers below are the STL's own X, Y and Z."
                 if along_z else
                 "The STL's extrusion direction is (%.4f, %.4f, %.4f), so the part is drawn turned to stand on Z."
                 % tuple(float(x) for x in axis))
    body = repr(fusion_slabs(slabs)).replace('), (', '),\n    (').replace('[(', '[\n    (', 1)

    def safe(text):                                  # the text lands inside string literals of the script
        return ''.join(ch if ch.isalnum() or ch in ' ._-()+,' else '_' for ch in str(text))

    return FUSION_TEMPLATE.format(title=safe(title), source=safe(source_name), version=safe(version),
                                  slab_count=len(slabs), slabs=body, placement=placement)
