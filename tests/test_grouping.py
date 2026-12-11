"""Merge smooth facet patches (experimental, opt-in), on a synthetic part: a box whose top is a smooth pillow."""

import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path

import numpy as np
import trimesh

from flatface.rebuild import execute_rebuild, parser


def pillow_box(path, a=5.0, b=4.0, height=3.0, rise=1.0, n=14):
    """A closed box [-a, a] x [-b, b] x [0, height] whose top is z = height + rise (1 - x^2/a^2)(1 - y^2/b^2).

    No plane, cylinder, cone, sphere or torus fits the top, so the STL-surface route keeps it as facets. It meets the
    four walls at creases (no tangency), and a bicubic B-spline holds it exactly: the smooth patch the merge is for."""
    xs, ys = np.linspace(-a, a, n + 1), np.linspace(-b, b, n + 1)
    top = [(x, y, height + rise * (1 - x * x / (a * a)) * (1 - y * y / (b * b))) for y in ys for x in xs]
    bottom = [(x, y, 0.0) for y in ys for x in xs]
    count = (n + 1) ** 2

    def t(i, j):
        return j * (n + 1) + i

    def bo(i, j):
        return count + j * (n + 1) + i
    faces = []
    for j in range(n):
        for i in range(n):
            faces += [(t(i, j), t(i + 1, j), t(i + 1, j + 1)), (t(i, j), t(i + 1, j + 1), t(i, j + 1))]
            faces += [(bo(i, j), bo(i + 1, j + 1), bo(i + 1, j)), (bo(i, j), bo(i, j + 1), bo(i + 1, j + 1))]
    loop = ([(i, 0) for i in range(n)] + [(n, j) for j in range(n)] + [(i, n) for i in range(n, 0, -1)]
            + [(0, j) for j in range(n, 0, -1)])
    for k in range(len(loop)):
        (i0, j0), (i1, j1) = loop[k], loop[(k + 1) % len(loop)]
        faces += [(t(i0, j0), bo(i0, j0), bo(i1, j1)), (t(i0, j0), bo(i1, j1), t(i1, j1))]
    mesh = trimesh.Trimesh(vertices=np.array(top + bottom), faces=np.array(faces), process=False)
    mesh.fix_normals()
    assert mesh.is_watertight and mesh.volume > 0
    mesh.export(path)
    return path


def sha256_without_time(path):
    """SHA-256 of a STEP file with its header's time stamp blanked: OpenCascade writes the time of writing into
    FILE_NAME, so two runs of the same part never match byte for byte; everything else must."""
    data = re.sub(rb"(FILE_NAME\('[^']*',')[^']*'", rb"\1'", Path(path).read_bytes(), count=1)
    return hashlib.sha256(data).hexdigest()


class MergeSmoothPatchesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = pillow_box(self.root / 'pillow box.stl')

    def rebuild(self, name, **options):
        directory = self.root / name
        directory.mkdir()
        report = execute_rebuild(directory, {'stl': str(self.source), 'units': 'mm', 'workers': 1, **options})
        self.assertEqual(report, json.loads((directory / 'report.json').read_text(encoding='utf-8')))
        return directory, report

    def test_off_by_default_and_off_changes_nothing(self):
        default_dir, default = self.rebuild('default')
        off_dir, off = self.rebuild('off', merge_smooth_patches=False)
        self.assertEqual(default['status'], 'accepted')
        self.assertNotIn('grouping', default['stages'])
        self.assertNotIn('grouping', off['stages'])
        self.assertNotIn('merge_smooth_patches', default.get('options', {}))
        self.assertEqual(default['stages']['result'], off['stages']['result'])
        self.assertEqual(sha256_without_time(default_dir / 'result.step'), sha256_without_time(off_dir / 'result.step'))

    def test_the_pillow_becomes_one_face(self):
        _, before = self.rebuild('before')
        directory, report = self.rebuild('merged', merge_smooth_patches=True)
        self.assertEqual(report['status'], 'accepted')
        result, plain = report['stages']['result'], before['stages']['result']
        self.assertEqual(plain['route'], 'on the STL surface')
        self.assertGreater(plain['faces'], 100)                     # the pillow's facets, before
        grouping = report['stages']['grouping']
        self.assertEqual((grouping['merged'], grouping['new_faces'], grouping['grown_faces']), (1, 1, 0))
        self.assertEqual((result['faces'], result['face_kinds']), (6, {'plane': 5, 'bspline': 1}))
        self.assertTrue(result['step_reopened'])
        self.assertEqual(result['solids'], 1)
        self.assertLess(result['max_deviation_mm'], 0.05)          # the true pillow bows off its flat facets by their sag
        # the smooth top lies above its flat facets (chords of a dome) by their sag: about 80 mm2 x a few um
        self.assertLess(abs(result['volume_change_percent'] - plain['volume_change_percent']), 0.2)
        self.assertEqual(grouping['surface_margins'], {'extended': 1})
        self.assertTrue(any('fixed geometry' in str(warning) for warning in report['warnings']))
        step = (directory / 'result.step').read_text(encoding='ascii')
        self.assertEqual(step.count('ADVANCED_FACE'), 6)
        self.assertEqual(step.count('B_SPLINE_SURFACE_WITH_KNOTS'), 1)

    def test_left_alone_when_the_time_is_short(self):
        # The merge wants about 0.08 s per face (the pillow box has about 394) plus 30 s for the final check after it;
        # the box rebuilds in a few seconds, so a 50 s limit (35 s to its stop) leaves too little: the result must be
        # exactly the one without the setting.
        plain_dir, plain = self.rebuild('plain', timeout_seconds=50.0)
        directory, report = self.rebuild('short', timeout_seconds=50.0, merge_smooth_patches=True)
        self.assertIn('raise the time limit', report['stages']['grouping']['left_alone'])
        self.assertEqual(report['stages']['result'], plain['stages']['result'])
        self.assertEqual(sha256_without_time(directory / 'result.step'), sha256_without_time(plain_dir / 'result.step'))

    def test_one_split_per_turn_leaves_no_crease(self):
        # v3 (the default) starts a border run at every vertex the windowed turning marks near a sharp corner; the
        # one-edge pieces either side of each box corner put C0 joints into the sides, and the face creases there.
        # ONE_SPLIT_PER_TURN (not yet the default: it changes the results Fusion was checked on) keeps one per turn.
        from unittest import mock

        from flatface.grouping import grouping_pass, merge_smooth_patches
        from flatface.rebuild import _read_step
        directory, _ = self.rebuild('faceted')
        mesh = trimesh.load(str(self.source), process=False)
        found = {}
        for one in (False, True):
            with mock.patch.object(grouping_pass, 'ONE_SPLIT_PER_TURN', one):
                merged, stage = merge_smooth_patches(_read_step((directory / 'result.step').read_bytes()),
                                                     mesh.vertices, mesh.faces)
            self.assertIsNotNone(merged)
            found[one] = stage
        self.assertEqual((found[False]['faces_after'], found[True]['faces_after']), (6, 6))
        self.assertGreater(found[False]['fusion_split_estimate'], 0)
        self.assertEqual((found[True]['fusion_split_estimate'], found[True]['creased_faces']), (0, 0))
        self.assertEqual(found[True]['new_edges'], 4)

    def test_cli_flag(self):
        cli = parser()
        self.assertNotIn('merge_smooth_patches', vars(cli.parse_args(['x.stl', '--units', 'mm', '--output-dir', 'o'])))
        self.assertTrue(vars(cli.parse_args(['x.stl', '--units', 'mm', '--output-dir', 'o',
                                             '--merge-smooth-patches']))['merge_smooth_patches'])


if __name__ == '__main__':
    unittest.main()
