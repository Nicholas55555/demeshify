"""Regressions for the prototype rebuild: recognition, the three routes, the referee and the CLI."""

import hashlib
import json
import math
import py_compile
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cadquery as cq
import numpy as np
import trimesh

from flatface import ConversionError
from flatface.rebuild import execute_rebuild, run_desktop_rebuild
from flatface.rebuild_kernel import compare, deviation_of, tessellate, winding_number
from flatface.rebuild_ledger import surface_ledger
from flatface.rebuild_overlap import volume_overlap
from flatface.rebuild_patches import build_on_mesh, judged_without_thread_stand_ins
from flatface.rebuild_recognise import load_mesh, recognise, screw_motion, unique_planes
from flatface.rebuild_sections import cap_levels, fusion_script
from flatface.rebuild_threads import find_threads, nearest_metric

ROOT = Path(__file__).resolve().parents[1]
PLATE = ROOT / 'examples' / 'example_plate_with_hole.stl'


def export(shape, path):
    cq.exporters.export(shape, str(path), exportType='STL', tolerance=0.03, angularTolerance=0.24)


def threaded_rod(path, major=8.0, pitch=1.25, length=6.25):
    """A watertight rod with a flat-crested V thread, as a (turn, height) grid of triangles."""
    depth = 0.6134 * pitch
    around, along = 72, int(round(length / pitch * 32))
    theta = np.linspace(0, 2 * math.pi, around, endpoint=False)
    turn, height = np.meshgrid(theta, np.linspace(0, length, along + 1), indexing='ij')
    phase = (height / pitch - turn / (2 * math.pi)) % 1.0
    profile = np.interp(phase, [0, 0.125, 0.4375, 0.5625, 0.875, 1.0], [0, 0, 1, 1, 0, 0])
    radius = (major / 2 - depth) + depth * profile
    vertices = np.stack([radius * np.cos(turn), radius * np.sin(turn), height], axis=-1).reshape(-1, 3)

    def index(i, j):
        return (i % around) * (along + 1) + j

    faces = []
    for i in range(around):
        for j in range(along):
            a, b, c, d = index(i, j), index(i + 1, j), index(i + 1, j + 1), index(i, j + 1)
            faces += [(a, b, c), (a, c, d)]
    bottom, top = len(vertices), len(vertices) + 1
    vertices = np.vstack([vertices, [0, 0, 0], [0, 0, length]])
    for i in range(around):
        faces.append((bottom, index(i + 1, 0), index(i, 0)))
        faces.append((top, index(i, along), index(i + 1, along)))
    mesh = trimesh.Trimesh(vertices=vertices, faces=np.asarray(faces), process=False)
    if mesh.volume < 0:
        mesh.invert()
    mesh.export(path)


def threaded_ring(path, major=8.0, pitch=1.25, length=6.25, outside=16.0):
    """A watertight round nut: a plain outer cylinder and a threaded hole right through it."""
    depth = 0.6134 * pitch
    around, along = 72, int(round(length / pitch * 32))
    theta = np.linspace(0, 2 * math.pi, around, endpoint=False)
    turn, height = np.meshgrid(theta, np.linspace(0, length, along + 1), indexing='ij')
    phase = (height / pitch - turn / (2 * math.pi)) % 1.0
    profile = np.interp(phase, [0, 0.125, 0.4375, 0.5625, 0.875, 1.0], [0, 0, 1, 1, 0, 0])
    radius = major / 2 - depth * profile              # crests point inward: the bore is the minor diameter
    inner = np.stack([radius * np.cos(turn), radius * np.sin(turn), height], axis=-1).reshape(-1, 3)
    rim = np.stack([outside / 2 * np.cos(theta), outside / 2 * np.sin(theta)], axis=-1)
    outer = np.vstack([np.c_[rim, np.zeros(around)], np.c_[rim, np.full(around, length)]])
    vertices = np.vstack([inner, outer])

    def hole(i, j):
        return (i % around) * (along + 1) + j

    def shell(i, top):
        return len(inner) + (around if top else 0) + i % around

    faces = []
    for i in range(around):
        for j in range(along):                         # the hole wall faces the axis
            a, b, c, d = hole(i, j), hole(i + 1, j), hole(i + 1, j + 1), hole(i, j + 1)
            faces += [(a, c, b), (a, d, c)]
        a, b, c, d = shell(i, False), shell(i + 1, False), shell(i + 1, True), shell(i, True)
        faces += [(a, b, c), (a, c, d)]                # the outer wall faces away from it
        faces += [(hole(i, along), shell(i, True), shell(i + 1, True)),
                  (hole(i, along), shell(i + 1, True), hole(i + 1, along))]
        faces += [(hole(i, 0), shell(i + 1, False), shell(i, False)),
                  (hole(i, 0), hole(i + 1, 0), shell(i + 1, False))]
    mesh = trimesh.Trimesh(vertices=vertices, faces=np.asarray(faces), process=False)
    if mesh.volume < 0:
        mesh.invert()
    assert mesh.is_watertight and mesh.is_winding_consistent
    mesh.export(path)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def built_on_surface(source):
    """Build an STL on its own surface and referee the STEP written from it, reopened, as the final check does."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Check

    from flatface.rebuild import _read_step, _unchecked_step_bytes
    from flatface.rebuild_kernel import face_kinds
    from flatface.volume_exact import shape_metrics

    mesh, _ = load_mesh(source)
    found = recognise(mesh, 0.1)
    solid, facts = build_on_mesh(mesh, found)
    reopened = _read_step(_unchecked_step_bytes(solid))
    shape_metrics(reopened)
    return {'kinds': dict(face_kinds(reopened)), 'facts': facts,
            'sound': BRepAlgoAPI_Check(reopened, True, True).IsValid(),
            'deviation': deviation_of(compare(mesh, reopened, found, 0.1)),
            'tolerance': largest_tolerance(reopened)}


def largest_tolerance(shape):
    """The largest tolerance any edge or vertex of a shape carries."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    worst = 0.0
    for kind, cast in ((TopAbs_EDGE, TopoDS.Edge_s), (TopAbs_VERTEX, TopoDS.Vertex_s)):
        explorer = TopExp_Explorer(shape, kind)
        while explorer.More():
            worst = max(worst, BRep_Tool.Tolerance_s(cast(explorer.Current())))
            explorer.Next()
    return worst


class RecognitionTest(unittest.TestCase):
    def test_metric_names_follow_crest_diameter_and_pitch(self):
        self.assertEqual(nearest_metric(8.0, 1.25)['name'], 'M8')
        self.assertEqual(nearest_metric(7.9, 1.0)['name'], 'M8x1')
        self.assertEqual(nearest_metric(3.0, 0.5)['name'], 'M3')
        self.assertEqual(nearest_metric(10.0, 1.5)['name'], 'M10')

    def test_opposite_facing_flats_on_one_plane_share_a_tool(self):
        def region(normal, center, area):
            return {'normal': np.asarray(normal, dtype=float), 'center': np.asarray(center, dtype=float),
                    'area': area, 'degenerate': False}

        regions = [region((0, 0, 1), (0, 0, 5), 4.0), region((0, 0, -1), (9, 9, 5), 2.0),
                   region((0, 0, 1), (3, 3, 5.0005), 1.0), region((0, 0, 1), (0, 0, 6), 1.0),
                   region((1, 0, 0), (0, 0, 5), 1.0)]
        planes = unique_planes(regions, skip=set())
        self.assertEqual(sorted(sorted(plane['regions']) for plane in planes), [[0, 1, 2], [3], [4]])
        self.assertEqual(len(unique_planes(regions, skip={4})), 2)

    def test_winding_number_tells_material_from_empty_space(self):
        box = trimesh.creation.box(extents=(2, 2, 2))
        inside, outside = winding_number(box.vertices[box.faces], np.array([[0.2, 0.1, -0.3], [3.0, 0.0, 0.0]]))
        self.assertAlmostEqual(inside, 1.0, places=6)
        self.assertAlmostEqual(outside, 0.0, places=6)

    def test_screw_motion_reads_axis_and_pitch_from_a_helicoid(self):
        pitch = 1.5
        radius, angle = np.meshgrid(np.linspace(3, 4, 12), np.linspace(0, 5 * math.pi, 160), indexing='ij')
        radius, angle = radius.ravel(), angle.ravel()
        lead = pitch / (2 * math.pi)
        points = np.c_[radius * np.cos(angle), radius * np.sin(angle), lead * angle + 0.4 * (radius - 3)]
        along_radius = np.c_[np.cos(angle), np.sin(angle), np.full(len(angle), 0.4)]
        along_turn = np.c_[-radius * np.sin(angle), radius * np.cos(angle), np.full(len(angle), lead)]
        normals = np.cross(along_radius, along_turn)
        normals /= np.linalg.norm(normals, axis=1)[:, None]
        motion = screw_motion(points + [7.0, -2.0, 1.0], normals, np.ones(len(points)))
        self.assertLess(motion['rms'], 1e-6)
        self.assertAlmostEqual(abs(motion['pitch']), pitch, places=6)
        self.assertAlmostEqual(abs(motion['axis'][2]), 1.0, places=9)
        np.testing.assert_allclose(motion['point'][:2], [7.0, -2.0], atol=1e-6)

    def test_cap_levels_come_one_per_flat_face_and_close_ones_merge_to_the_larger(self):
        def flat(height, area, tilt=0.0):
            return {'normal': np.array([tilt, 0.0, math.sqrt(1 - tilt * tilt)]), 'area': area,
                    'center': np.array([0.0, 0.0, height])}

        regions = [flat(-2.0, 100.0), flat(2.0, 100.0), flat(2.0004, 40.0), flat(2.03, 5.0, tilt=0.001),
                   flat(1.0, 9.0, tilt=0.5)]
        found = {'regions': regions, 'planes': [{'normal': region['normal'], 'regions': [index]}
                                                for index, region in enumerate(regions)]}
        axis = np.array([0.0, 0.0, 1.0])
        levels, merged = cap_levels(found, axis, merge=0.002)
        self.assertEqual((levels, merged), ([-2.0, 2.0, 2.03], 1))         # 2.0004 joins 2.0; the tilted face is no cap
        levels, merged = cap_levels(found, axis, merge=0.05)
        self.assertEqual((levels, merged), ([-2.0, 2.0], 2))

    def test_the_fusion_script_joins_its_pieces_although_fusion_turns_clockwise_arcs_round(self):
        """Fusion keeps arcs counter-clockwise: drawn clockwise, an arc's end point is the one it was started from."""
        from types import SimpleNamespace as Name

        def line(a, b):
            return {'type': 'line', 'start': np.array(a, float), 'end': np.array(b, float)}

        def arc(x, y, radius, first, last):
            start, middle, end = (np.array([x + radius * math.cos(t), y + radius * math.sin(t)])
                                  for t in (first, (first + last) / 2, last))
            return {'type': 'arc', 'start': start, 'middle': middle, 'end': end, 'center': np.array([x, y], float),
                    'radius': radius, 'sweep': last - first}

        # an L with a rounded inner corner; starting with that arc also covers the point the outline closes on
        outline = [arc(20, 20, 10, -math.pi / 2, -math.pi), line((10, 20), (10, 40)), line((10, 40), (0, 40)),
                   line((0, 40), (0, 0)), line((0, 0), (36, 0)), arc(36, 4, 4, -math.pi / 2, 0),
                   line((40, 4), (40, 10)), line((40, 10), (20, 10))]
        slabs = [{'bottom': 0.0, 'top': 6.0, 'loops': [
            {'entities': outline, 'polygon': np.array([piece['start'] for piece in outline]), 'outer': True}]}]
        text = fusion_script('arcs', 'arcs.stl', '0', slabs, np.array([0.0, 0.0, 1.0]))
        drawn = []

        def add(start, end, middle=None):
            start, end = (p if hasattr(p, 'geometry') else Name(geometry=p) for p in (start, end))  # a given point is kept
            drawn.append((start, end))
            if middle is not None:
                (ax, ay), (bx, by), (cx, cy) = ((p.x, p.y) for p in (start.geometry, middle, end.geometry))
                if (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) < 0:  # clockwise: Fusion names the ends the other way round
                    start, end = end, start
            return Name(startSketchPoint=start, endSketchPoint=end)

        sketch = Name(sketchCurves=Name(sketchLines=Name(addByTwoPoints=lambda a, b: add(a, b)),
                                        sketchArcs=Name(addByThreePoints=lambda a, middle, b: add(a, b, middle))))
        adsk = Name(core=Name(Point3D=Name(create=lambda x, y, z: Name(x=x, y=y, z=z))))
        code = {'adsk': adsk, '__name__': 'generated'}
        exec(compile(text.replace('import adsk.core\nimport adsk.fusion\n', ''), 'generated', 'exec'), code)
        code['_draw'](sketch, code['SLABS'][0][2][0][2])
        self.assertEqual(len(drawn), len(outline))
        for (_, end), (start, _) in zip(drawn, drawn[1:] + drawn[:1]):
            self.assertIs(end, start)                          # one closed outline: each piece starts where the last ended
        for (start, end), piece in zip(drawn, outline):
            np.testing.assert_allclose([start.geometry.x, start.geometry.y, end.geometry.x, end.geometry.y],
                                       np.concatenate((piece['start'], piece['end'])) / 10, atol=1e-6)

    def test_region_growing_and_slicing_do_not_hash_the_mesh_once_per_triangle(self):
        # Indexing one of the mesh's own arrays makes trimesh hash the whole mesh at its next property read.
        # In a loop over triangles that was most of the time the sections route took on a large part.
        from unittest import mock

        from flatface.rebuild_recognise import planar_regions
        from flatface.rebuild_sections import build_body, extrusion_axis, slice_loops

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'boss.stl'
            export(cq.Workplane('XY').box(30, 20, 6).faces('>Z').workplane().circle(6).extrude(8)
                   .faces('>Z').workplane().hole(5, 4), source)
            mesh, _ = load_mesh(source)
        whole = min(mesh.vertices.nbytes, mesh.faces.nbytes)
        hashed = []
        real = trimesh.caching.hash_fast

        def counting(data, *args, **kwargs):
            if len(data) >= whole:                    # one of the mesh's arrays, not a handful of numbers
                hashed.append(len(data))
            return real(data, *args, **kwargs)

        with mock.patch.object(trimesh.caching, 'hash_fast', counting):
            regions, _ = planar_regions(mesh)
            self.assertGreater(len(regions), 100)
            self.assertLessEqual(len(hashed), 4)
            found = recognise(mesh, 0.1)
            _, axis = extrusion_axis(mesh, found['regions'], found['cylinders'])
            hashed.clear()
            loops = slice_loops(mesh, axis, 5.0, [('raw', face) for face in range(len(mesh.faces))])
            self.assertGreater(sum(len(loop) for loop in loops), 100)
            self.assertLessEqual(len(hashed), 2)
            hashed.clear()
            build_body(mesh, found, axis)
            self.assertLessEqual(len(hashed), 5)

    def test_plate_is_six_planes_and_one_true_cylinder(self):
        mesh, loaded = load_mesh(PLATE)
        found = recognise(mesh, 0.1)
        self.assertEqual(loaded['collapsed_triangles'], 0)
        self.assertEqual((len(found['planes']), len(found['cylinders']), len(found['revolved'])), (6, 1, 0))
        cylinder = found['cylinders'][0]
        self.assertAlmostEqual(cylinder.radius, 4.5, places=3)
        self.assertAlmostEqual(abs(cylinder.axis[2]), 1.0, places=9)
        self.assertEqual(found['area_percent'].get('unnamed', 0.0), 0.0)
        self.assertEqual({kind for kind, _ in found['label']}, {'plane', 'cylinder'})

    def test_stl_surface_route_makes_holes_true_and_keeps_threads_as_they_are(self):
        with tempfile.TemporaryDirectory() as directory:
            plate = Path(directory) / 'counterbored.stl'
            export(cq.Workplane('XY').box(40, 24, 6).faces('>Z').workplane().cboreHole(4, 8, 2.5), plate)
            sunk = Path(directory) / 'countersunk.stl'
            export(cq.Workplane('XY').box(40, 24, 6).faces('>Z').workplane().cskHole(4, 8, 82), sunk)
            nut = Path(directory) / 'nut.stl'
            threaded_ring(nut)
            meshes = [load_mesh(path)[0] for path in (PLATE, plate, sunk, nut)]
        from flatface.rebuild_kernel import face_kinds

        solid, facts = build_on_mesh(meshes[0], recognise(meshes[0], 0.1))
        self.assertEqual((dict(face_kinds(solid)), facts['ring_cylinders'], facts['tier']),
                         ({'plane': 6, 'cylinder': 1}, 1, 'flat faces, cylinders, cones and blends'))
        solid, facts = build_on_mesh(meshes[1], recognise(meshes[1], 0.1))
        self.assertEqual((dict(face_kinds(solid)), facts['ring_cylinders']), ({'plane': 7, 'cylinder': 2}, 2))
        # a countersunk hole: the cone and the bore share one exact circle
        found = recognise(meshes[2], 0.1)
        solid, facts = build_on_mesh(meshes[2], found)
        self.assertEqual((dict(face_kinds(solid)), facts['cone_faces'], facts['triangle_faces']),
                         ({'plane': 6, 'cylinder': 1, 'cone': 1}, 1, 0))
        self.assertLess(deviation_of(compare(meshes[2], solid, found, 0.1)), 0.05)
        # the nut's outside is a true cylinder; its thread stays as the STL has it
        found = recognise(meshes[3], 0.1, find_threads(meshes[3]))
        solid, facts = build_on_mesh(meshes[3], found)
        self.assertEqual((face_kinds(solid)['cylinder'], facts['ring_cylinders']), (1, 1))
        self.assertLess(deviation_of(compare(meshes[3], solid, judged_without_thread_stand_ins(found), 0.1)), 0.02)

    def assert_built_on_surface(self, shapes, limit):
        """Each shape must come out with exactly these faces, nothing left faceted, and pass the final check."""
        with tempfile.TemporaryDirectory() as directory:
            for name, (shape, kinds) in shapes.items():
                with self.subTest(name):
                    source = Path(directory) / f'{name}.stl'
                    export(shape, source)
                    built = built_on_surface(source)
                    self.assertEqual(built['kinds'], kinds)
                    self.assertEqual((built['facts']['triangle_faces'], built['facts']['curved_patches_left_faceted']), (0, {}))
                    self.assertTrue(built['sound'])
                    self.assertLess(built['deviation'], limit)

    def test_stl_surface_route_draws_partial_cylinders_with_exact_outlines(self):
        box = cq.Workplane('XY').box
        s_curve = (cq.Workplane('XY').moveTo(0, 0).lineTo(10, 0).tangentArcPoint((5, 5)).tangentArcPoint((5, 5))
                   .lineTo(30, 10).lineTo(30, -5).lineTo(0, -5).close().extrude(6))
        rib = (box(40, 30, 4).union(box(4, 30, 10).translate((0, 0, 5)))
               .cut(cq.Workplane('XY').circle(5).extrude(30).translate((0, 0, -10))))
        self.assert_built_on_surface({
            'rounded corners': (box(40, 30, 4).edges('|Z').fillet(5), {'plane': 6, 'cylinder': 4}),
            'slot': (box(40, 20, 5).faces('>Z').workplane().slot2D(16, 6).cutThruAll(), {'plane': 8, 'cylinder': 2}),
            'half-round channel': (box(40, 20, 10).cut(cq.Workplane('YZ').circle(4).extrude(60).translate((-30, 0, 5))),
                                   {'plane': 7, 'cylinder': 1}),
            'hole cut by an edge': (box(30, 20, 6).cut(cq.Workplane('XY').circle(5).extrude(20).translate((15, 0, -10))),
                                    {'plane': 7, 'cylinder': 1}),
            'two cylinders meeting along a line': (s_curve, {'plane': 7, 'cylinder': 2}),
            'hole touching the walls of a square pocket': (
                box(30, 30, 10).faces('>Z').workplane().rect(8, 8).cutBlind(-4).faces('>Z').workplane().hole(8),
                {'plane': 14, 'cylinder': 1}),
            'hole with a step in its rim': (rib, {'plane': 13, 'cylinder': 1}),
        }, 0.02)

    def test_stl_surface_route_draws_cones_and_the_circles_they_share_with_cylinders(self):
        box = cq.Workplane('XY').box
        pin = (cq.Workplane('XY').circle(8).extrude(4).faces('>Z').workplane().circle(6)
               .workplane(offset=10).circle(3).loft(combine=True))
        self.assert_built_on_surface({
            'chamfered boss': (box(30, 30, 4).faces('>Z').workplane().circle(6).extrude(8).faces('>Z').chamfer(1),
                               {'plane': 7, 'cylinder': 1, 'cone': 1}),
            'tapered pin': (pin, {'plane': 3, 'cylinder': 1, 'cone': 1}),
            'half a countersunk hole': (box(40, 24, 6).faces('>Z').workplane().cskHole(4, 8, 82)
                                        .cut(box(40, 24, 10).translate((0, 12, 0))), {'plane': 7, 'cylinder': 1, 'cone': 1}),
            'counterbore beside a countersink': (
                box(50, 24, 8).faces('>Z').workplane().pushPoints([(-12, 0)]).cboreHole(4, 8, 3)
                .faces('>Z').workplane().pushPoints([(12, 0)]).cskHole(4, 8, 90), {'plane': 7, 'cylinder': 3, 'cone': 1}),
        }, 0.05)

    def test_stl_surface_route_draws_fillets_and_the_blends_they_run_into(self):
        # Recognition names none of the fillets here: joined by gentle creases they are one patch of several
        # surfaces. Each must come back as the face it was: a torus round a hole or a rounded corner, a
        # short cylinder between two tori, a sphere where three fillets meet or a channel ends.
        box = cq.Workplane('XY').box
        pocket = (box(50, 40, 12).faces('>Z').workplane().rect(30, 20).cutBlind(-6)
                  .edges('|Z and (not(<X or >X or <Y or >Y))').fillet(4.0).faces('>Z[1]').edges().fillet(1.5))
        channel = (box(40, 20, 10).cut(cq.Workplane('YZ').circle(4).extrude(20).translate((-10, 0, 5)))
                   .cut(cq.Workplane('XY').sphere(4).translate((10, 0, 5))))
        self.assert_built_on_surface({
            'hole with a rounded mouth': (box(30, 30, 8).faces('>Z').workplane().hole(8).faces('>Z').edges('%CIRCLE').fillet(1.0),
                                          {'plane': 6, 'cylinder': 1, 'torus': 1}),
            'boss filleted at its foot and round its top': (
                box(40, 30, 6).faces('>Z').workplane().circle(6).extrude(8).faces('>Z').edges().fillet(1.0)
                .faces('>Z[1]').edges('%CIRCLE').fillet(2.0), {'plane': 7, 'cylinder': 1, 'torus': 2}),
            'pocket with rounded corners and a filleted floor': (pocket, {'plane': 11, 'cylinder': 8, 'torus': 4}),
            'plate with rounded corners and a filleted top edge': (
                box(40, 30, 8).edges('|Z').fillet(5.0).faces('>Z').edges().fillet(2.0), {'plane': 6, 'cylinder': 8, 'torus': 4}),
            'box with every edge filleted': (box(30, 20, 10).edges().fillet(2.0), {'plane': 6, 'cylinder': 12, 'sphere': 8}),
            'half-round channel with a ball end': (channel, {'plane': 7, 'cylinder': 1, 'sphere': 1}),
        }, 0.03)

    def test_stl_surface_route_ends_cylinders_in_ellipses_at_slanted_faces_and_mitres(self):
        # A plane that cuts a cylinder at a slant cuts it in an ellipse. So does the plane in which two fillets of
        # one radius meet at a sharp corner: a mitre. Either way the edge is exact for both faces that share it.
        box = cq.Workplane('XY').box

        def wedge():
            return cq.Workplane('XZ').polyline([(0, 0), (30, 0), (30, 8), (0, 14)]).close().extrude(20)

        def slab(tilt):
            return cq.Workplane('XY').transformed(offset=(0, 0, 9), rotate=(tilt, 0, 0)).rect(60, 60).extrude(30)

        plate, pin = box(30, 20, 4).translate((0, 0, -2)), cq.Workplane('XY').circle(4).extrude(12)
        self.assert_built_on_surface({
            'hole through a slanted face': (wedge().faces('<Z').workplane(centerOption='CenterOfBoundBox').hole(6),
                                            {'plane': 6, 'cylinder': 1}),
            'pin cut off at a slant': (plate.union(pin.cut(slab(20))), {'plane': 7, 'cylinder': 1}),
            'pin with a roof': (plate.union(pin.cut(slab(25)).cut(slab(-25))), {'plane': 8, 'cylinder': 1}),
            'rounded corners under a slanted top': (wedge().edges('|Z').fillet(3), {'plane': 6, 'cylinder': 4}),
            'hole across the edge of a chamfer': (
                box(30, 20, 10).edges('>Z and >X').chamfer(4)
                .cut(cq.Workplane('XY').circle(3).extrude(40, both=True).translate((11, 0, 0))), {'plane': 7, 'cylinder': 1}),
            'block with four filleted top edges': (box(30, 20, 10).faces('>Z').edges().fillet(2), {'plane': 6, 'cylinder': 4}),
            'pocket with sharp corners and a filleted floor': (
                box(40, 30, 12).faces('>Z').workplane().rect(24, 14).cutBlind(-6)
                .faces(cq.selectors.NearestToPointSelector((0, 0, 0))).edges().fillet(1.5), {'plane': 11, 'cylinder': 4}),
            'hexagon with filleted top edges': (cq.Workplane('XY').polygon(6, 30).extrude(8).faces('>Z').edges().fillet(2),
                                                {'plane': 8, 'cylinder': 6}),
            'L with filleted top edges': (
                cq.Workplane('XY').polyline([(0, 0), (30, 0), (30, 10), (12, 10), (12, 24), (0, 24)]).close().extrude(8)
                .faces('>Z').edges().fillet(2), {'plane': 8, 'cylinder': 6}),
        }, 0.03)

    def test_stl_surface_route_draws_the_curve_in_which_two_cylinders_cross(self):
        # A hole drilled into a bore, a tube drilled through both walls, a pin on a shaft, a keyway with round ends, a
        # slot whose rounded corners run up into a channel. No simple curve lies on both cylinders, so the edge they
        # share is a spline through points of the curve in which they cross, set close enough together to stay within
        # the kernel's own tolerance of both. The face that another cylinder goes into has a hole in it.
        box = cq.Workplane('XY').box

        def bored():
            return box(40, 24, 24).cut(cq.Workplane('YZ').circle(6).extrude(30, both=True))

        def drill(radius, length=14):
            return cq.Workplane('XY').circle(radius).extrude(length)

        tube = cq.Workplane('YZ').circle(8).circle(5).extrude(20, both=True)
        channel = box(60, 30, 16).cut(cq.Workplane('YZ').workplane(offset=-30).center(0, 8).circle(6.2).extrude(60))
        slot = cq.Workplane('XY').workplane(offset=-8).rect(22, 8).extrude(16).edges('|Z').fillet(2)
        boss = (box(30, 30, 6).translate((0, 0, -3)).union(cq.Workplane('XY').circle(8).extrude(14)).cut(drill(4))
                .cut(cq.Workplane('YZ').workplane(offset=-12).center(0, 8).circle(1.6).extrude(24)))
        shapes = {    # name: (shape, its faces, the edges where two cylinders cross)
            'hole drilled into a bore': (bored().cut(drill(2)), {'plane': 6, 'cylinder': 2}, 1),
            'hole into a bore, off its axis and at a slant': (
                bored().cut(drill(2, 20).rotate((0, 0, 0), (0, 1, 0), 25).translate((0, 2.0, 0))), {'plane': 6, 'cylinder': 2}, 1),
            'hole through a bore': (bored().cut(cq.Workplane('XY').circle(2).extrude(20, both=True)), {'plane': 6, 'cylinder': 3}, 2),
            'tube drilled through both walls': (tube.cut(cq.Workplane('XY').workplane(offset=-12).circle(2).extrude(24)),
                                                {'plane': 2, 'cylinder': 4}, 4),
            'pin on a shaft': (cq.Workplane('YZ').circle(6).extrude(20, both=True).union(drill(2, 11)), {'plane': 3, 'cylinder': 2}, 1),
            'boss with a set-screw hole': (boss, {'plane': 8, 'cylinder': 4}, 4),
            'shaft with a keyway that has round ends': (
                cq.Workplane('YZ').circle(8).extrude(20, both=True).cut(cq.Workplane('XY').workplane(offset=5).slot2D(16, 5).extrude(10)),
                {'plane': 5, 'cylinder': 3}, 2),
            'slot with rounded corners in the floor of a channel': (channel.cut(slot), {'plane': 11, 'cylinder': 5}, 4),
            'hole through one of four mitred fillets': (
                box(30, 20, 10).faces('>Z').edges().fillet(3)
                .cut(cq.Workplane('XY').circle(2).extrude(40, both=True).translate((0, 8.5, 0))), {'plane': 7, 'cylinder': 6}, 2),
        }
        with tempfile.TemporaryDirectory() as directory:
            for name, (shape, kinds, crossings) in shapes.items():
                with self.subTest(name):
                    source = Path(directory) / f'{name}.stl'
                    export(shape, source)
                    built = built_on_surface(source)
                    self.assertEqual(built['kinds'], kinds)
                    self.assertEqual((built['facts']['crossing_edges'], built['facts']['triangle_faces'],
                                      built['facts']['curved_patches_left_faceted']), (crossings, 0, {}))
                    self.assertTrue(built['sound'])
                    self.assertLess(built['deviation'], 0.05)
                    self.assertLessEqual(built['tolerance'], 1.0000001e-7)      # no edge needs more than the kernel's default

    def test_surfaces_that_cannot_share_the_curve_in_which_they_cross_are_drawn_whole(self):
        # Where two surfaces cross in a curve that is not drawn, each is drawn whole all the same, up to the straight
        # edges of the STL along that curve: both faces share those edges, and each edge states how far it lies off
        # them. Three ways to get there: the crossing switched off, a tapered hole (a cone and a cylinder share no
        # curve that is drawn), and a hole of the bore's own radius (the two cross in two ellipses that cross each
        # other). And where the solid cannot be built like that at all, it is the one built before: the cylinders
        # cut down to what is clear of the crossing or left faceted.
        from unittest import mock

        from flatface import rebuild_patches

        box = cq.Workplane('XY').box
        filleted = box(30, 20, 10).faces('>Z').edges().fillet(3)
        real_outline = rebuild_patches._outline

        def not_whole(*args, **kwargs):              # the tier that draws surfaces whole fails outright
            if (args[10] if len(args) > 10 else kwargs.get('whole')):
                raise RuntimeError('for the test')
            return real_outline(*args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'hole through a mitred fillet.stl'
            export(filleted.cut(cq.Workplane('XY').circle(2).extrude(40, both=True).translate((0, 8.5, 0))), source)
            with mock.patch('flatface.rebuild_patches._crosses', return_value=False):
                switched_off = built_on_surface(source)
                with mock.patch('flatface.rebuild_patches._outline', side_effect=not_whole):
                    as_before = built_on_surface(source)
            tapered_source = Path(directory) / 'tapered hole through a mitred fillet.stl'
            export(filleted.cut(cq.Workplane('XY').add(cq.Solid.makeCone(1.2, 2.8, 40)).translate((0, 8.5, -20))), tapered_source)
            tapered = built_on_surface(tapered_source)
            equal_source = Path(directory) / 'hole of the radius of the bore it crosses.stl'
            export(box(40, 24, 24).cut(cq.Workplane('YZ').circle(6).extrude(30, both=True))
                   .cut(cq.Workplane('XY').circle(6).extrude(14)), equal_source)
            equal = built_on_surface(equal_source)
        for built, kinds in ((switched_off, {'plane': 7, 'cylinder': 6}), (tapered, {'plane': 7, 'cylinder': 5, 'cone': 1}),
                             (equal, {'plane': 6, 'cylinder': 2})):
            self.assertTrue(built['sound'])
            self.assertLess(built['deviation'], 0.05)
            self.assertEqual(built['kinds'], kinds)
            self.assertEqual((built['facts']['crossing_edges'], built['facts']['triangle_faces']), (0, 0))
            self.assertGreaterEqual(built['facts']['drawn_whole_on_straight_edges'], 2)
            self.assertGreater(built['facts']['edges_stating_a_gap'], 0)
            self.assertLessEqual(built['tolerance'], 1.1 * built['facts']['largest_stated_gap_mm'] + 1e-6)
            self.assertLess(built['facts']['largest_stated_gap_mm'], 0.05)
            self.assertEqual(built['facts']['tier'], 'flat faces, cylinders, cones and blends')
        # As v0.5.5 built it: the hole and the fillet it goes through stay faceted, and the fillets beside that one lose
        # the mitres they shared with it. One fillet is drawn all the same: it meets each flat strip of the faceted
        # fillet beside it in a short piece of an ellipse.
        self.assertTrue(as_before['sound'])
        self.assertLess(as_before['deviation'], 0.03)
        self.assertEqual((as_before['kinds']['cylinder'], as_before['facts']['crossing_edges']), (1, 0))
        self.assertGreater(as_before['facts']['elliptical_edges'], 4)
        self.assertGreater(as_before['facts']['triangle_faces'], 0)
        self.assertEqual(sum(as_before['facts']['curved_patches_left_faceted'].values()), 7)
        self.assertEqual(as_before['facts']['tier'], 'flat faces, cylinders, cones and blends, cut to what can be drawn exactly')
        self.assertLessEqual(as_before['tolerance'], 1.0000001e-7)

    def test_stl_surface_route_draws_a_surface_whole_where_its_outline_is_no_exact_curve(self):
        # A channel that runs out through a free-form end, with and without rounded edges: where it meets that end its
        # outline is no circle, line or ellipse, and before, no part of it was drawn. A cone with a hole drilled
        # across it: the hole meets the cone in a curve that is not drawn, and the hole's two outlines are both such
        # curves, so its seam runs across it at a slant. A hole into a rounded rim. Each such surface is now one true
        # face up to the STL's own straight edges there, which state how far they lie off it; the free-form part stays
        # faceted. A cone that reaches its own apex cannot be drawn whole: it is cut down as before.
        box = cq.Workplane('XY').box
        body = (cq.Workplane('XY').moveTo(0, -12).lineTo(30, -12)
                .spline([(36, 0), (32, 12)], tangents=[(1, 0.6), (-0.6, 1)], includeCurrent=True)
                .lineTo(0, 12).close().extrude(10))
        channel = body.cut(cq.Workplane('YZ').workplane(offset=-5).center(0, 10).circle(4).extrude(50))
        cone = (box(30, 30, 4).translate((0, 0, -2)).union(cq.Workplane('XY').add(cq.Solid.makeCone(9, 5, 12)))
                .cut(cq.Workplane('YZ').workplane(offset=-15).center(0, 6).circle(1.5).extrude(30)))
        rim = (box(30, 30, 10).cut(cq.Workplane('XY').circle(6).extrude(10, both=True)).faces('>Z').edges('%CIRCLE').fillet(2.5)
               .cut(cq.Workplane('XZ').workplane(offset=-15).center(0, 3.6).circle(1.0).extrude(15)))
        lens = (cq.Workplane('XZ').moveTo(0, -4).lineTo(14, -1).lineTo(14, 1).lineTo(0, 4).close()
                .revolve(360, (0, 0, 0), (0, 1, 0)).cut(cq.Workplane('XY').center(5, 0).circle(2).extrude(10, both=True)))
        shapes = {    # name: (shape, true curved faces, drawn whole on straight edges at least, faces at most)
            'channel that runs out through a free-form end': (channel, {'cylinder': 1}, 1, 80),
            # one face per fillet: the one along y = +12 was two faces and a faceted strip before the noise work
            'rounded channel that runs out through a free-form end': (channel.edges('|X and >Z').fillet(1.0),
                                                                     {'cylinder': 5}, 3, 150),
            'cone with a hole drilled across it': (cone, {'cone': 1, 'cylinder': 1}, 2, 9),
            'hole into a rounded rim': (rim, {'torus': 1, 'cylinder': 2}, 2, 9),
            'bore through a lens off its axis': (lens, {'cone': 2, 'cylinder': 2}, 1, 380),
        }
        with tempfile.TemporaryDirectory() as directory:
            for name, (shape, curved, whole, most) in shapes.items():
                with self.subTest(name):
                    source = Path(directory) / f'{name}.stl'
                    export(shape, source)
                    built = built_on_surface(source)
                    self.assertTrue(built['sound'])
                    self.assertLess(built['deviation'], 0.08)
                    self.assertEqual({kind: built['kinds'].get(kind) for kind in curved}, curved)
                    self.assertGreaterEqual(built['facts']['drawn_whole_on_straight_edges'], whole)
                    self.assertLessEqual(sum(built['kinds'].values()), most)
                    gap = built['facts']['largest_stated_gap_mm']
                    self.assertLess(gap, 0.05)
                    self.assertLessEqual(built['tolerance'], 1.1 * gap + 1e-6)
                    self.assertEqual(built['facts']['tier'], 'flat faces, cylinders, cones and blends')

    def test_stl_surface_route_closes_surfaces_that_run_on_into_facets(self):
        # A fillet that runs on into a free-form bend, a bore that opens in a flare, a cone under a dome, a groove
        # that swings aside, a rounded rim on a turned body: the true face ends in its circle where the STL's
        # facets go on, and a thin flat face closes the gap between that circle and the straight edges of the facets.
        box = cq.Workplane('XY').box
        plate = (cq.Workplane('XY').moveTo(0, 0).lineTo(20, 0)
                 .spline([(30, 3), (40, 6)], tangents=[(1, 0), (1, 0)], includeCurrent=True)
                 .lineTo(60, 6).lineTo(60, 30).lineTo(0, 30).close().extrude(8).faces('>Z').edges().fillet(2))
        flare = (cq.Workplane('XZ').moveTo(0, 2).lineTo(4, 2)
                 .spline([(5, 4.5), (8, 6)], tangents=[(0, 1), (1, 0.2)], includeCurrent=True)
                 .lineTo(8, 7).lineTo(0, 7).close().revolve(360, (0, 0, 0), (0, 1, 0)))
        bore = box(30, 24, 12).cut(cq.Workplane('XY').circle(4).extrude(20, both=True)).cut(flare)
        dome = (cq.Workplane('XZ').moveTo(0, 10).lineTo(4, 10).ellipseArc(4, 2.5, 0, 90, sense=1, startAtCurrent=True).close()
                .revolve(360, (0, 0, 0), (0, 1, 0)))
        cone = box(30, 20, 4).translate((0, 0, -2)).union(cq.Workplane('XY').add(cq.Solid.makeCone(7, 4, 10))).union(dome)
        path = (cq.Workplane('XY').moveTo(-30, 0).lineTo(-10, 0)
                .spline([(0, 3), (10, 6)], tangents=[(1, 0), (1, 0)], includeCurrent=True).lineTo(30, 6))
        groove = box(60, 30, 10).translate((0, 3, -5)).cut(cq.Workplane('YZ').workplane(offset=-30).circle(3).sweep(path))
        body = (cq.Workplane('XZ').moveTo(0, 0).lineTo(9, 0)
                .spline([(7.5, 4), (7, 8)], tangents=[(0, 1), (0, 1)], includeCurrent=True)
                .threePointArc((6.414, 9.414), (5, 10)).lineTo(0, 10).close().revolve(360, (0, 0, 0), (0, 1, 0)))
        rim = box(30, 24, 4).translate((0, 0, -2)).union(body)
        # The free-form part stays faceted: the stretches of it that the search for blends names as cylinders, tori or
        # spheres, piece by piece, bulge past the STL's own facets between its vertices, so they are not drawn whole.
        shapes = {    # name: (shape, true curved faces, thin faces that close ends, drawn whole on straight edges,
                      #        faces at most, deviation below)
            'fillets round a plate with a free-form bend': (plate, {'cylinder': 5}, 2, 0, 200, 0.03),
            'bore that opens in a flare': (bore, {'cylinder': 1}, 1, 0, 380, 0.03),
            'cone under a dome': (cone, {'cone': 1}, 1, 0, 320, 0.06),
            'groove that swings aside': (groove, {'cylinder': 2}, 2, 0, 430, 0.03),
            'rounded rim on a turned body': (rim, {'torus': 1}, 1, 0, 320, 0.03),
        }
        with tempfile.TemporaryDirectory() as directory:
            for name, (shape, curved, ends, whole, most, limit) in shapes.items():
                with self.subTest(name):
                    source = Path(directory) / f'{name}.stl'
                    export(shape, source)
                    built = built_on_surface(source)
                    self.assertTrue(built['sound'])
                    self.assertLess(built['deviation'], limit)
                    self.assertEqual({kind: built['kinds'].get(kind) for kind in curved}, curved)
                    self.assertEqual((built['facts']['ends_on_facets'], built['facts']['drawn_whole_on_straight_edges']),
                                     (ends, whole))
                    self.assertLessEqual(sum(built['kinds'].values()), most)
                    self.assertEqual(built['facts']['tier'], 'flat faces, cylinders, cones and blends')

    def test_surface_whose_end_on_facets_cannot_be_closed_is_drawn_whole_or_built_as_before(self):
        # A pin under a dome. Its cylinder ends on the facets of the dome. Where the thin face that closes such an end
        # has no room, the pin is drawn whole up to the facets' own edges, which state their gap. Where building with
        # such ends fails outright, the solid is the one built before surfaces could end on facets: the pin stays
        # faceted. Either way the solid is sound.
        from unittest import mock

        dome = (cq.Workplane('XZ').moveTo(0, 12).lineTo(5, 12).ellipseArc(5, 3, 0, 90, sense=1, startAtCurrent=True).close()
                .revolve(360, (0, 0, 0), (0, 1, 0)))
        pin = cq.Workplane('XY').box(30, 20, 4).translate((0, 0, -2)).union(cq.Workplane('XY').circle(5).extrude(12)).union(dome)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'pin under a dome.stl'
            export(pin, source)
            drawn = built_on_surface(source)
            with mock.patch('flatface.rebuild_patches.MIN_END_GAP_MM', 1.0):      # as if there were no room beside any end
                cramped = built_on_surface(source)
            with mock.patch('flatface.rebuild_patches._more_flat_groups', side_effect=RuntimeError('for the test')):
                failed = built_on_surface(source)
        self.assertEqual((drawn['kinds'].get('cylinder'), drawn['facts']['ends_on_facets']), (1, 1))
        self.assertTrue(cramped['sound'])
        self.assertEqual((cramped['kinds'].get('cylinder'), cramped['facts']['ends_on_facets'],
                          cramped['facts']['drawn_whole_on_straight_edges']), (1, 0, 1))
        self.assertLess(cramped['deviation'], 0.05)
        self.assertEqual(cramped['facts']['tier'], 'flat faces, cylinders, cones and blends')
        # 442 faces. It was 437 while a vertex only had to lie within the kernel's tolerance of its planes: where four flat
        # strips of the faceted pin do not meet in one point to under a third of that, one of them now gives up its
        # corner there, so that no edge lies further off a face than a stricter program allows when it opens the STEP.
        self.assertTrue(failed['sound'])
        self.assertEqual((failed['kinds'], failed['facts']['ends_on_facets']), ({'plane': 442}, 0))
        self.assertEqual(failed['facts']['tier'], 'flat faces, cylinders, cones and blends, none ending on facets')
        self.assertEqual(len(failed['facts']['earlier_tiers_failed']), 2)

    def test_self_check_gives_up_an_end_on_facets_before_drawing_a_surface_as_before(self):
        # Where the finished solid meets itself beside a surface drawn whole, that surface first gives up its end on
        # facets if it has one: the thin face that closes such an end can be what meets something, as in the plain
        # channel above. Otherwise, and always in the last round of the check, it is drawn as before at once, cut down
        # to what can be drawn exactly. Easing its ellipses or cutting it back there only moved the place where it met
        # something, until the check ran out of rounds on a real part.
        from types import SimpleNamespace

        from flatface.rebuild_patches import _State

        mesh = trimesh.creation.box()
        surface = SimpleNamespace(radius=1.0)
        owner = np.full(len(mesh.faces), -1)
        owner[:4] = 0                                  # four triangles of one curved patch, the only region there is
        for ended, last, eased in ((True, False, 'blunt'), (True, True, 'exact'), (False, False, 'exact')):
            state = _State(mesh, [])
            state.whole, state.recognised = True, {id(surface)}
            state.ended, state.oval = ({0} if ended else set()), {0}
            state.candidates = [('cylinder', surface, np.arange(4))]
            state.release([], [SimpleNamespace(number=0)], owner, [int(mesh.faces[0][0])], 'for the test', last=last)
            self.assertEqual((0 in state.blunt, 0 in state.plain, 0 in state.exact, 0 in state.dropped),
                             (eased == 'blunt', False, eased == 'exact', False))

    def test_flat_face_whose_holes_touch_at_one_point_is_one_face(self):
        # Two countersinks side by side whose rims have one point of the top face in common. The outline of that
        # face touches itself there, and the strict grouping of flat regions gives such a region up. Here it is one
        # flat face with two holes that share a vertex, the solid is sound, and so is the STEP written from it.
        from flatface.converter import Options, _face_normals_and_groups
        from flatface.rebuild_patches import _directed, _more_flat_groups

        def sunk(x):
            cone = cq.Solid.makeCone(3.0, 5.25, 2.25).translate(cq.Vector(x, 0, 1.75))
            return cq.Workplane('XY').add(cone).union(cq.Workplane('XY').circle(3.0).extrude(10, both=True).translate((x, 0, 0)))

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'countersinks that touch.stl'
            export(cq.Workplane('XY').box(36, 20, 8).cut(sunk(-5.25)).cut(sunk(5.25)), source)
            mesh, _ = load_mesh(source)
            groups = _face_normals_and_groups(mesh, Options(max_triangles=10**9, max_faces=10**9))[0]
            more = _more_flat_groups(mesh, groups, _directed(mesh.faces))
            built = built_on_surface(source)
        self.assertEqual(len(more), 1)
        outer, *holes = more[0].loops
        self.assertEqual((len(holes), len(set(holes[0]) & set(holes[1]))), (2, 1))
        self.assertTrue(built['sound'])
        self.assertEqual(built['kinds'].get('cylinder'), 2)
        self.assertEqual(built['facts']['tier'], 'flat faces, cylinders, cones and blends')
        self.assertLess(sum(built['kinds'].values()), 400)

    def test_blend_search_tells_a_slice_of_a_torus_from_a_short_fillet(self):
        # A thin slice of a torus passes for a cylinder, and the end of a fillet with the first slice of
        # the torus beside it for a torus of enormous radius. Neither may be named.
        from flatface.converter import Options, _face_normals_and_groups
        from flatface.rebuild_blends import name_blends
        from flatface.rebuild_patches import _across, _directed

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'plate.stl'
            export(cq.Workplane('XY').box(40, 30, 8).edges('|Z').fillet(5.0).faces('>Z').edges().fillet(2.0), source)
            mesh, _ = load_mesh(source)
        found = recognise(mesh, 0.1)
        groups = _face_normals_and_groups(mesh, Options(max_triangles=10**9, max_faces=10**9))[0]
        named = name_blends(mesh, found, _across(mesh.faces, _directed(mesh.faces)), groups, 0.1)
        tori = sorted(len(faces) for kind, _, faces in named if kind == 'torus')
        fillets = sorted(len(faces) for kind, _, faces in named if kind == 'cylinder')
        self.assertEqual((len(tori), len(set(tori)), len(fillets), len(set(fillets))), (4, 1, 4, 1))
        self.assertEqual(len(named), 8)
        for kind, surface, _ in named:
            self.assertAlmostEqual(surface.radius if kind == 'cylinder' else surface.numbers[1], 2.0, places=3)
        self.assertEqual(int(found['unnamed'].sum()), sum(len(faces) for _, _, faces in named))

    def test_narrow_chamfer_is_a_cone_and_an_irregular_hole_a_cylinder(self):
        box = cq.Workplane('XY').box
        with tempfile.TemporaryDirectory() as directory:
            chamfer = Path(directory) / 'chamfer.stl'
            export(box(30, 30, 4).faces('>Z').workplane().circle(6).extrude(8).faces('>Z').chamfer(1), chamfer)
            rib = Path(directory) / 'rib.stl'
            export(box(40, 30, 4).union(box(4, 30, 10).translate((0, 0, 5)))
                   .cut(cq.Workplane('XY').circle(5).extrude(30).translate((0, 0, -10))), rib)
            found = recognise(load_mesh(chamfer)[0], 0.1)
            self.assertEqual([surface.kind for surface in found['revolved']], ['cone'])     # two rings also fit a sphere
            self.assertAlmostEqual(found['revolved'][0].numbers[0], math.pi / 4, places=4)
            found = recognise(load_mesh(rib)[0], 0.1)                                       # no strips of two triangles here
            self.assertEqual([round(cylinder.radius, 3) for cylinder in found['cylinders']], [5.0])
            self.assertEqual(found['area_percent'].get('unnamed', 0.0), 0.0)

    def test_flat_face_that_cannot_reach_a_corner_gives_up_that_corner_only(self):
        corners = np.array([[-5, -5, 0], [5, -5, 0], [5, 5, 0], [-5, 5, 0]], dtype=float)
        middles = (corners + np.roll(corners, -1, axis=0)) / 2
        vertices = np.vstack([corners, middles, [[0, 0, 6], [0, 0, 0]]])
        apex, centre = 8, 9
        faces = []
        for side in range(4):
            start, middle, end = side, 4 + side, (side + 1) % 4
            faces += [(start, middle, apex), (middle, end, apex), (centre, middle, start), (centre, end, middle)]
        normal = np.cross(vertices[4] - vertices[0], vertices[apex] - vertices[0])
        vertices[4] += 1e-4 * normal / np.linalg.norm(normal)          # one side is now a hair off flat
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'pyramid.stl'
            trimesh.Trimesh(vertices=vertices, faces=np.asarray(faces), process=False).export(source)
            built = built_on_surface(source)
        facts = built['facts']
        # four sloping faces cannot all pass through one rounded apex: one gives up its two triangles there,
        # the other three and the base stay whole
        self.assertEqual((facts['flat_faces'], facts['triangle_faces'], facts['triangles_given_up_by_flat_faces']), (4, 2, 2))
        self.assertEqual((built['kinds'], built['sound']), ({'plane': 6}, True))
        self.assertLess(built['deviation'], 1e-3)

    def test_thread_is_found_with_pitch_hand_and_nearest_metric_size(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'rod.stl'
            threaded_rod(path)
            mesh, _ = load_mesh(path)
            threads = find_threads(mesh)
        self.assertEqual(len(threads), 1)
        thread = threads[0]
        self.assertEqual(thread['nearest_metric']['name'], 'M8')
        self.assertAlmostEqual(thread['pitch_mm'], 1.25, places=2)
        self.assertEqual((thread['hand'], thread['kind']), ('right', 'external (stud or bolt)'))
        self.assertAlmostEqual(thread['outer_diameter_mm'], 8.0, places=2)
        self.assertGreater(thread['triangles'], 0.9 * (len(mesh.faces) - 144))


class RebuildTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.directory = self.root / 'run é'
        self.directory.mkdir()

    def rebuild(self, source, *, analyze=False, **options):
        before = sha256(source)
        report = execute_rebuild(self.directory, {'stl': str(source), 'units': 'mm', **options}, analyze=analyze)
        self.assertEqual(report, json.loads((self.directory / 'report.json').read_text(encoding='utf-8')))
        self.assertEqual(before, sha256(source))
        return report

    def test_plate_is_rebuilt_from_one_section_and_passes_the_referee(self):
        report = self.rebuild(PLATE)
        self.assertEqual((report['status'], report['accepted_step']), ('accepted', 'result.step'))
        result = report['stages']['result']
        self.assertEqual((result['route'], result['faces'], result['face_kinds']),
                         ('sections', 7, {'plane': 6, 'cylinder': 1}))
        self.assertEqual((result['solids'], result['shell_genera'], result['direct_planar_faces']), (1, [1], 132))
        self.assertLess(result['max_deviation_mm'], 0.01)
        self.assertLess(abs(result['volume_change_percent']), 0.01)
        step = (self.directory / 'result.step').read_text(encoding='ascii')
        self.assertEqual((step.count('ADVANCED_FACE'), step.count('CYLINDRICAL_SURFACE')), (7, 1))
        self.assertEqual(report['artifacts']['result']['sha256'], sha256(self.directory / 'result.step'))
        self.assertFalse((self.directory / 'partial.step').exists())
        dxf = (self.directory / 'sections.dxf').read_text(encoding='utf-8', errors='replace')
        self.assertIn('LWPOLYLINE', dxf)
        self.assertIn('CIRCLE', dxf)
        script = self.directory / report['artifacts']['fusion-script']['path']
        py_compile.compile(str(script), cfile=str(self.root / 'script.pyc'), doraise=True)
        text = script.read_text(encoding='utf-8')
        self.assertIn("('circle', 0.0, 0.0, 4.5)", text)
        self.assertIn("the numbers below are the STL's own X, Y and Z", text)
        self.assertIn('has not been run in Fusion', text)
        self.assertTrue(script.with_suffix('.manifest').is_file())

    def test_a_part_comes_out_the_same_with_its_routes_side_by_side_or_in_turn(self):
        # With two processes the solid on the STL surface is built in a helper beside the constructed routes and
        # reaches the worker in OpenCascade's binary format; built in the worker, it takes the same way. Either way
        # the part comes out the same, to the last digit of its STEP file. Where a constructed route matches, the
        # helper is stopped, and its working files go with it. A helper is started only for an STL large enough
        # to gain from it; these examples are small, so the test lowers that size.
        import re

        def body(path):
            text = path.read_text(encoding='ascii')
            return text[text.index('DATA;'):]           # the product too: it is named after the part in any process

        outcomes = {}
        for source in (ROOT / 'examples' / 'example_twisted_boss.stl', PLATE):
            steps = []
            for workers in (1, 2):
                self.directory = self.root / f'{source.stem} {workers}'
                self.directory.mkdir()
                report = self.rebuild(source, workers=workers, helper_min_triangles=0)   # a helper at any size
                self.assertEqual(report['status'], 'accepted')
                steps.append(body(self.directory / 'result.step'))
                self.assertFalse((self.directory / 'helper').exists())
                if workers == 1:
                    self.assertNotIn('helpers', report)
                else:
                    outcomes[source.stem] = [helper['outcome'] for helper in report['helpers']]
            self.assertEqual(steps[0], steps[1])
        self.assertEqual(outcomes, {'example_twisted_boss': ['used'],
                                    'example_plate_with_hole': ['not needed: a constructed route matched']})
        self.directory = self.root / 'plate at the usual size'
        self.directory.mkdir()
        report = self.rebuild(PLATE, workers=2)
        self.assertEqual([helper['outcome'] for helper in report['helpers']], ['not started: fewer than 4,000 triangles'])
        self.assertEqual(body(self.directory / 'result.step'), steps[0])

    def test_a_warm_helper_builds_part_after_part_and_the_parts_come_out_the_same(self):
        # A warm helper imports the engine once and serves one part after another. Where a constructed route
        # matches it drops that part and waits for the next, still warm; the solid it builds is the one a single
        # process builds, to the last digit.
        import re
        import time

        from flatface.helper_pool import HelperPool
        from flatface.rebuild_helper import Helper

        def body(path):
            text = path.read_text(encoding='ascii')
            return text[text.index('DATA;'):]           # the product too: it is named after the part in any process

        twisted = ROOT / 'examples' / 'example_twisted_boss.stl'
        with HelperPool(1, root=self.root) as pool:
            inbox = pool.acquire()
            until = time.monotonic() + 120
            while Helper.idle(inbox) is None and time.monotonic() < until:
                time.sleep(0.05)
            steps, outcomes = [], []
            for index, source in enumerate((twisted, PLATE, twisted)):
                self.directory = self.root / f'warm {index}'
                self.directory.mkdir()
                report = self.rebuild(source, workers=2, helper_inbox=inbox, warm_helper_min_triangles=0)
                self.assertEqual(report['status'], 'accepted')
                self.assertFalse((self.directory / 'helper').exists())
                outcomes.append([(helper.get('process'), helper['outcome']) for helper in report['helpers']])
                steps.append(body(self.directory / 'result.step'))
            self.assertEqual(outcomes, [[('warm', 'used')], [('warm', 'not needed: a constructed route matched')],
                                        [('warm', 'used')]])
            self.assertEqual(pool.starts(), 1)          # it stayed warm throughout
        self.directory = self.root / 'one process'
        self.directory.mkdir()
        self.rebuild(twisted, workers=1)
        self.assertEqual(steps[0], body(self.directory / 'result.step'))
        self.assertEqual(steps[2], steps[0])

    def test_a_warm_helper_holding_too_much_memory_after_a_part_makes_way_for_a_fresh_one(self):
        # A part's memory limit counts its helper too, so a warm helper may carry only an eighth of it into the
        # next part beyond what it held when it started; with a limit of 1 MiB any part leaves more than that.
        import time

        from flatface.helper_pool import HelperPool
        from flatface.rebuild_helper import ENDING, Helper

        twisted = ROOT / 'examples' / 'example_twisted_boss.stl'
        with HelperPool(1, root=self.root) as pool:
            inbox = pool.acquire()
            until = time.monotonic() + 120
            while Helper.idle(inbox) is None and time.monotonic() < until:
                time.sleep(0.05)
            report = self.rebuild(twisted, workers=2, helper_inbox=inbox, warm_helper_min_triangles=0, memory_mib=1)
            self.assertEqual(report['status'], 'accepted')
            self.assertEqual([(helper.get('process'), helper['outcome']) for helper in report['helpers']],
                             [('warm', 'used')])
            until = time.monotonic() + 30
            while not (Path(inbox) / ENDING).exists() and time.monotonic() < until:
                time.sleep(0.05)
            pool.release(inbox)
            self.assertEqual(pool.starts(), 2)
            self.assertFalse((Path(inbox) / ENDING).exists())

    def test_without_a_free_warm_helper_a_part_runs_as_before(self):
        empty = self.root / 'inbox nobody serves'
        empty.mkdir()
        report = self.rebuild(PLATE, workers=2, helper_inbox=str(empty), warm_helper_min_triangles=0)
        self.assertEqual(report['status'], 'accepted')
        self.assertEqual([helper['outcome'] for helper in report['helpers']],
                         ['not started: fewer than 4,000 triangles; the warm helper was busy'])

    def test_analysis_names_surfaces_and_builds_nothing(self):
        report = self.rebuild(PLATE, analyze=True)
        self.assertEqual((report['status'], report['accepted_step'], report['artifacts']),
                         ('analysis_complete', None, {}))
        recognition = report['stages']['recognition']
        self.assertEqual(recognition['surfaces'], {'planes': 6, 'cylinders': 1, 'cones': 0, 'spheres': 0,
                                                   'tori': 0, 'threads': 0})
        self.assertEqual((recognition['extrusion_share_percent'], recognition['extrusion_axis']),
                         (100.0, [0.0, 0.0, 1.0]))
        self.assertNotIn('result', report['stages'])
        self.assertEqual(sorted(path.name for path in self.directory.iterdir()), ['report.json', 'request.json'])

    def test_countersink_is_carved_locally_into_a_true_cone(self):
        source = self.root / 'countersunk.stl'
        export(cq.Workplane('XY').box(40, 24, 6).faces('>Z').workplane().cskHole(4, 8, 82), source)
        report = self.rebuild(source)
        self.assertEqual(report['status'], 'accepted')
        result = report['stages']['result']
        self.assertEqual((result['route'], result['face_kinds']),
                         ('sections + local carving', {'plane': 6, 'cylinder': 2, 'cone': 1}))
        self.assertGreater(report['stages']['sections']['max_deviation_mm'], 1.0)
        self.assertLess(result['max_deviation_mm'], 0.1)
        self.assertEqual(report['stages']['repair']['outcomes'], {'carved': 1})
        self.assertTrue((self.directory / 'sections-only.step').is_file())
        self.assertNotIn('fusion-script', report['artifacts'])     # only pure extrusions get a script

    def test_a_carved_part_comes_out_the_same_whatever_seed_the_process_hashes_strings_with(self):
        # Local carving cuts a block of stock with the surfaces found in a box. They were gathered in a set of
        # ('plane', 3) and the like, whose order follows the string hashing of the process, which Python seeds afresh
        # in each one: the stock was cut in another order in every run, and the carved solid differed in its last
        # digits from run to run. Two processes with other seeds must now write the same STEP data.
        import os

        source = self.root / 'cross drilled.stl'
        block = (cq.Workplane('XY').box(24, 24, 24)
                 .cut(cq.Solid.makeCylinder(4, 40, cq.Vector(0, 0, -20), cq.Vector(0, 0, 1)))
                 .cut(cq.Solid.makeCylinder(2.5, 40, cq.Vector(-20, 0, 0), cq.Vector(1, 0, 0))))
        export(block, source)
        steps = []
        for seed in ('1', '2'):
            out = self.root / f'seed {seed}'
            completed = subprocess.run(
                [sys.executable, '-m', 'flatface.rebuild', str(source), '--units', 'mm', '--output-dir', str(out),
                 '--workers', '1'], cwd=ROOT, env={**os.environ, 'PYTHONHASHSEED': seed}, capture_output=True,
                timeout=600)
            self.assertEqual(completed.returncode, 0, completed.stderr[-2000:])
            report = json.loads((out / 'report.json').read_text(encoding='utf-8'))
            self.assertEqual(report['stages']['result']['route'], 'sections + local carving')
            text = (out / 'result.step').read_bytes().replace(b'\r\n', b'\n')
            steps.append(text[text.index(b'DATA;'):])
        self.assertEqual(steps[0], steps[1])

    def test_cross_hole_is_recovered_as_cylinders_not_facets(self):
        source = self.root / 'cross drilled.stl'
        block = (cq.Workplane('XY').box(24, 24, 24)
                 .cut(cq.Solid.makeCylinder(4, 40, cq.Vector(0, 0, -20), cq.Vector(0, 0, 1)))
                 .cut(cq.Solid.makeCylinder(2.5, 40, cq.Vector(-20, 0, 0), cq.Vector(1, 0, 0))))
        export(block, source)
        report = self.rebuild(source)
        self.assertEqual(report['status'], 'accepted')
        result = report['stages']['result']
        self.assertEqual(set(result['face_kinds']), {'plane', 'cylinder'})
        self.assertLess(result['faces'], result['direct_planar_faces'] / 10)
        self.assertLess(result['max_deviation_mm'], 0.1)

    def test_thread_becomes_a_plain_cylinder_with_a_note(self):
        source = self.root / 'rod.stl'
        threaded_rod(source)
        report = self.rebuild(source)
        self.assertEqual(report['status'], 'accepted')
        result = report['stages']['result']
        self.assertEqual((result['faces'], result['face_kinds']), (3, {'plane': 2, 'cylinder': 1}))
        threads = report['stages']['recognition']['threads']
        self.assertEqual([(thread['designation'], thread['hand']) for thread in threads], [('M8', 'right')])
        self.assertAlmostEqual(threads[0]['replaced_by_cylinder_diameter_mm'], 8.0, places=2)
        self.assertTrue(any('Thread flanks' in warning for warning in report['warnings']))

    def test_tapped_hole_becomes_a_plain_bore_with_a_note(self):
        source = self.root / 'nut.stl'
        threaded_ring(source)
        report = self.rebuild(source)
        self.assertEqual(report['status'], 'accepted')
        result = report['stages']['result']
        self.assertEqual((result['faces'], result['face_kinds']), (4, {'plane': 2, 'cylinder': 2}))
        thread, = report['stages']['recognition']['threads']
        self.assertEqual((thread['designation'], thread['kind'], thread['hand']),
                         ('M8', 'internal (tapped hole)', 'right'))
        self.assertAlmostEqual(thread['replaced_by_cylinder_diameter_mm'], 8.0 - 2 * 0.6134 * 1.25, places=2)

    def test_referee_notices_a_tapped_hole_that_was_never_rebuilt(self):
        source = self.root / 'nut.stl'
        threaded_ring(source)
        mesh, _ = load_mesh(source)
        found = recognise(mesh, 0.1, find_threads(mesh))
        bore = 8.0 - 2 * 0.6134 * 1.25
        plugged = cq.Workplane('XY').circle(8).extrude(6.25).val().wrapped
        bored = cq.Workplane('XY').circle(8).circle(bore / 2).extrude(6.25).val().wrapped
        self.assertGreater(deviation_of(compare(mesh, plugged, found, 0.1)), 1.0)
        self.assertLess(deviation_of(compare(mesh, bored, found, 0.1)), 0.1)

    def test_step_a_hair_high_is_levelled_instead_of_making_a_sliver_slab(self):
        source = self.root / 'hair step.stl'
        part = (cq.Workplane('XY').box(30, 20, 6)
                .union(cq.Workplane('XY').box(10, 20, 6.0004).translate((20, 0, 0.0002))))
        export(part, source)
        report = self.rebuild(source)
        self.assertEqual(report['status'], 'accepted')
        self.assertEqual(report['stages']['sections']['slabs'], 1)
        self.assertEqual(report['stages']['result']['face_kinds'], {'plane': 6})
        self.assertLess(report['stages']['result']['max_deviation_mm'], 0.001)

    def test_surface_area_agrees_face_by_face_on_a_sound_rebuild(self):
        report = self.rebuild(PLATE)
        area = report['stages']['result']['surface_area']
        self.assertEqual((area['surfaces'], area['surfaces_balanced'], area['balanced_area_percent']), (7, 7, 100.0))
        self.assertLess(abs(area['total_area_change_percent']), 0.01)
        self.assertEqual((area['rebuilt_area_on_no_recognised_surface_mm2'], area['largest_gaps']), (0.0, []))
        self.assertGreater(area['expected_area_mm2'], area['stl_area_mm2'])   # a true cylinder has more area than its facets

    def test_surface_area_names_the_face_a_wrong_rebuild_is_missing(self):
        mesh, _ = load_mesh(PLATE)
        found = recognise(mesh, 0.1)
        plugged = cq.Workplane('XY').box(50, 30, 10).val().wrapped             # the plate without its hole
        area = surface_ledger(mesh, found, plugged, 0.1)
        self.assertLess(area['balanced_area_percent'], 100.0)
        self.assertEqual(area['surfaces'] - area['surfaces_balanced'], 3)      # the bore, and both faces it opens in
        bore = area['largest_gaps'][0]
        self.assertEqual((bore['surface'], bore['rebuilt_mm2']), ('cylinder of diameter 9.000 mm', 0.0))
        self.assertAlmostEqual(bore['expected_mm2'], math.pi * 9 * 10, delta=0.5)
        self.assertGreater(area['total_area_change_percent'], -6.0)             # the total alone moves by a few percent
        self.assertLess(area['total_area_change_percent'], -2.0)

    def test_overlay_finds_no_difference_in_a_sound_rebuild(self):
        report = self.rebuild(PLATE)
        overlay = report['stages']['result']['volume_overlay']
        self.assertGreater(overlay['coinciding_percent'], 99.99)
        self.assertLess(overlay['missing_material_mm3'] + overlay['extra_material_mm3'], 1.0)
        self.assertLess(overlay['grid_pitch_mm'], 0.2)

    def test_overlay_measures_and_locates_material_that_should_not_be_there(self):
        mesh, _ = load_mesh(PLATE)
        found = recognise(mesh, 0.1)
        plugged = tessellate(cq.Workplane('XY').box(50, 30, 10).val().wrapped)      # the plate without its hole
        overlay = volume_overlap(mesh, plugged, found)
        self.assertAlmostEqual(overlay['extra_material_mm3'], math.pi * 4.5 ** 2 * 10, delta=8.0)
        self.assertLess(overlay['missing_material_mm3'], 0.5)
        self.assertEqual(overlay['separate_differences'], 1)
        place = overlay['largest_differences'][0]
        self.assertEqual(place['kind'], 'extra material')
        np.testing.assert_allclose(place['centre_mm'], [0, 0, 0], atol=0.2)
        np.testing.assert_allclose(place['size_mm'], [9, 9, 10], atol=0.5)
        self.assertAlmostEqual(overlay['difference_percent_of_volume'], 100 * 636.17 / 14364.09, delta=0.1)

    def test_overlay_leaves_replaced_threads_out(self):
        source = self.root / 'nut.stl'
        threaded_ring(source)
        report = self.rebuild(source)
        overlay = report['stages']['result']['volume_overlay']
        self.assertLess(overlay['difference_percent_of_volume'], 0.5)

    def test_surface_area_judges_a_thread_by_its_stand_in_cylinder(self):
        source = self.root / 'nut.stl'
        threaded_ring(source)
        report = self.rebuild(source)
        area = report['stages']['result']['surface_area']
        self.assertEqual((area['surfaces'], area['surfaces_balanced']), (4, 4))
        self.assertLess(abs(area['total_area_change_percent']), 5.0)             # the end faces gain the thread's depth
        self.assertLess(area['expected_area_mm2'], 0.9 * area['stl_area_mm2'])  # thread flanks carry far more area

    def test_declared_units_scale_the_solid(self):
        report = self.rebuild(PLATE, units='in', max_deviation_mm=0.5)
        self.assertEqual(report['status'], 'accepted')
        self.assertEqual(report['stages']['source']['size_mm'], [1270.0, 762.0, 254.0])
        self.assertAlmostEqual(report['stages']['result']['volume_mm3'] / 25.4**3, 14363.8, delta=0.5)

    def test_shape_no_constructed_body_matches_is_rebuilt_on_the_stl_surface(self):
        source = self.root / 'twisted boss.stl'
        export(cq.Workplane('XY').box(30, 20, 4).faces('>Z').workplane().rect(8, 8).twistExtrude(6, 40), source)
        report = self.rebuild(source)
        self.assertEqual((report['status'], report['accepted_step']), ('accepted', 'result.step'))
        result = report['stages']['result']
        self.assertIn(result['route'], ('on the STL surface', 'constructed body with STL surface spliced in'))
        self.assertEqual(set(result['face_kinds']), {'plane'})
        self.assertLess(result['max_deviation_mm'], 0.1)
        self.assertGreater(report['stages']['sections']['max_deviation_mm'], 0.1)      # the constructed body was off
        self.assertEqual(report['stages']['on_mesh']['tier'], 'flat faces, cylinders, cones and blends')
        self.assertTrue(any('keeps the STL surface' in warning or 'spliced in' in warning
                            for warning in report['warnings']))
        self.assertTrue((self.directory / 'result.step').is_file())
        self.assertFalse((self.directory / 'partial.step').exists())
        self.assertNotIn('fusion-script', report['artifacts'])

    def test_splice_keeps_true_faces_and_facets_only_the_place_that_did_not_match(self):
        source = self.root / 'rounded plate with a ball and a twisted boss.stl'
        plate = cq.Workplane('XY').box(40, 30, 4).edges('|Z').fillet(5)
        export(plate.union(cq.Workplane('XY').sphere(5).translate((-10, 0, 0)))
               .union(cq.Workplane('XY').workplane(offset=2).center(10, 0).rect(8, 8).twistExtrude(6, 40)), source)
        report = self.rebuild(source)
        self.assertEqual(report['status'], 'accepted')
        result = report['stages']['result']
        self.assertEqual(result['route'], 'constructed body with STL surface spliced in')
        self.assertEqual((result['face_kinds']['cylinder'], result['face_kinds']['sphere'], result['solids']), (4, 2, 1))
        self.assertLess(result['max_deviation_mm'], 0.1)
        self.assertEqual(report['stages']['splice']['places'], 1)              # only the twisted boss is faceted
        on_surface = report['stages']['on_mesh']
        self.assertEqual(on_surface['cylinder_faces'], 4)                      # the surface route keeps the corners true too
        self.assertLess(result['faces'], on_surface['faces'] / 5)              # but it has to leave the ball as facets
        self.assertTrue(any('spliced in' in warning for warning in report['warnings']))

    def test_splice_is_left_alone_when_it_would_not_leave_time_for_the_final_check(self):
        from unittest import mock

        from flatface_rebuild_report import format_rebuild_report

        source = self.root / 'rounded plate with a ball and a twisted boss.stl'
        plate = cq.Workplane('XY').box(40, 30, 4).edges('|Z').fillet(5)
        export(plate.union(cq.Workplane('XY').sphere(5).translate((-10, 0, 0)))
               .union(cq.Workplane('XY').workplane(offset=2).center(10, 0).rect(8, 8).twistExtrude(6, 40)), source)
        with mock.patch('flatface.rebuild.SPLICE_SECONDS_PER_TRIANGLE', 1e6):      # as if the time limit were nearly used up
            report = self.rebuild(source)
        self.assertEqual(report['status'], 'accepted')                         # the complete solid is not put at risk
        self.assertEqual(report['stages']['result']['route'], 'on the STL surface')
        splice = report['stages']['splice']
        self.assertIn('of the time limit were left', splice['left_alone'])
        self.assertNotIn('places', splice)
        self.assertTrue(any(line.startswith('Splice not tried:') for line in format_rebuild_report(report)))

    def test_stl_surface_solid_is_kept_when_splicing_gains_nothing(self):
        source = self.root / 'rounded plate with twisted boss.stl'
        plate = cq.Workplane('XY').box(40, 30, 4).edges('|Z').fillet(5)
        export(plate.faces('>Z').workplane().rect(8, 8).twistExtrude(6, 40), source)
        report = self.rebuild(source)
        self.assertEqual(report['status'], 'accepted')
        result = report['stages']['result']
        self.assertEqual((result['route'], result['face_kinds']['cylinder']), ('on the STL surface', 4))
        self.assertEqual(report['stages']['splice']['places'], 1)
        self.assertEqual(report['stages']['splice']['faces'], result['faces'])  # same face count either way
        self.assertLess(result['max_deviation_mm'], 0.1)

    def test_separate_bodies_that_do_not_match_are_each_rebuilt_on_the_stl_surface(self):
        source = self.root / 'twisted boss and a block.stl'
        part = cq.Workplane('XY').box(30, 20, 4).faces('>Z').workplane().rect(8, 8).twistExtrude(6, 40)
        block = cq.Workplane('XY').box(5, 5, 5).translate((40, 0, 0))
        export(part.add(block), source)
        report = self.rebuild(source)
        self.assertEqual(report['stages']['source']['shells'], 2)
        self.assertEqual((report['status'], report['accepted_step']), ('accepted', 'result.step'))
        result = report['stages']['result']
        self.assertEqual((result['solids'], result['route'] in ('on the STL surface',
                                                                'constructed body with STL surface spliced in')), (2, True))
        self.assertLess(result['max_deviation_mm'], 0.1)
        self.assertFalse((self.directory / 'partial.step').exists())

    def test_sealed_cavity_that_does_not_match_stays_a_diagnostic_only(self):
        source = self.root / 'twisted boss with a void.stl'
        part = cq.Workplane('XY').box(30, 20, 4).faces('>Z').workplane().rect(8, 8).twistExtrude(6, 40)
        export(part.cut(cq.Workplane('XY').box(4, 4, 1.5).translate((-9, 0, 0))), source)
        report = self.rebuild(source)
        self.assertEqual(report['stages']['source']['shells'], 2)
        self.assertEqual((report['status'], report['accepted_step']), ('diagnostics_only', None))
        self.assertIn('sealed cavity', report['stages']['on_mesh']['left_alone'])
        self.assertGreater(report['stages']['result']['max_deviation_mm'], 0.1)
        self.assertTrue((self.directory / 'partial.step').is_file())
        self.assertFalse((self.directory / 'result.step').exists())

    def test_open_mesh_is_refused_before_any_cad_work(self):
        source = self.root / 'open box.stl'
        box = trimesh.creation.box(extents=(4, 3, 2))
        trimesh.Trimesh(vertices=box.vertices, faces=box.faces[:-1], process=False).export(source)
        report = self.rebuild(source)
        self.assertEqual(report['status'], 'rejected')
        self.assertIn('not one closed', report['error'])
        self.assertEqual(report['stages']['source']['open_edges'], 3)
        self.assertNotIn('recognition', report['stages'])
        self.assertFalse(list(self.directory.glob('*.step')))

    def test_limits_are_checked_before_recognition(self):
        report = self.rebuild(PLATE, max_triangles=100)
        self.assertEqual(report['status'], 'rejected')
        self.assertIn('520 triangles', report['error'])
        with self.assertRaisesRegex(ConversionError, 'new diagnostics directory'):
            execute_rebuild(self.directory, {'stl': str(PLATE), 'units': 'mm'})     # the folder now holds a report

    def test_desktop_worker_stages_the_same_checked_step_it_saved(self):
        staging = self.root / 'worker staging'
        staging.mkdir()
        request = {'source': str(PLATE), 'analyze': False, 'volume_directory': str(self.directory),
                   'rebuild': {'units': 'mm', 'max_deviation_mm': 0.05}}
        code = run_desktop_rebuild(staging / 'job.json', request)
        report = json.loads((staging / 'result.json').read_text(encoding='utf-8'))['report']
        self.assertEqual((code, report['status'], report['method']), (0, 'accepted', 'rebuild'))
        self.assertEqual(report, json.loads((self.directory / 'report.json').read_text(encoding='utf-8')))
        self.assertEqual((staging / 'result.step').read_bytes(), (self.directory / 'result.step').read_bytes())
        summary = (self.directory / 'validation.txt').read_text(encoding='utf-8')
        self.assertIn('Demeshify prototype rebuild', summary)
        self.assertIn('7 faces (6 plane, 1 cylinder)', summary)


class RebuildCLITest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'plate café.stl'
        self.source.write_bytes(PLATE.read_bytes())

    def invoke(self, output, *options):
        return subprocess.run(
            [sys.executable, '-m', 'flatface.rebuild', str(self.source), '--units', 'mm',
             '--output-dir', str(output), *options],
            cwd=ROOT, capture_output=True, timeout=180,
        )

    def test_cli_publishes_a_complete_result_once_and_refuses_to_replace_it(self):
        step = self.root / 'saved 機械.step'
        process = self.invoke(self.root / 'first', '--step-output', str(step))
        self.assertEqual(process.returncode, 0, process.stderr)
        report = json.loads((self.root / 'first' / 'report.json').read_text(encoding='utf-8'))
        self.assertEqual((report['status'], report['publication']['status']), ('accepted', 'published'))
        self.assertEqual(sha256(step), report['artifacts']['result']['sha256'])
        sidecar = json.loads(step.with_suffix('.report.json').read_text(encoding='utf-8'))
        self.assertEqual((sidecar['output_file'], sidecar['publication']['sha256']), (str(step), sha256(step)))
        self.assertEqual(self.source.read_bytes(), PLATE.read_bytes())

        again = self.invoke(self.root / 'second', '--step-output', str(step))
        self.assertEqual(again.returncode, 2)
        self.assertIn(b'already exists', again.stderr)
        self.assertFalse((self.root / 'second').exists())
        reused = self.invoke(self.root / 'first')
        self.assertEqual(reused.returncode, 2)
        self.assertIn(b'new output folder', reused.stderr)

    def test_cli_stops_a_worker_at_its_time_limit_and_keeps_the_report(self):
        process = self.invoke(self.root / 'timed out', '--timeout-seconds', '0.2')
        self.assertEqual(process.returncode, 2)
        report = json.loads((self.root / 'timed out' / 'report.json').read_text(encoding='utf-8'))
        self.assertEqual((report['status'], report['accepted_step']), ('rejected', None))
        self.assertIn('timeout', report['error'])
        self.assertFalse(list((self.root / 'timed out').glob('*.step')))


if __name__ == '__main__':
    unittest.main()
