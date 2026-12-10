"""The hook that sends 3MF, OBJ, PLY, AMF and faceted STEP/IGES files to flatface/mesh_formats.py.

Goes into tests/ with the hook (release/mesh-formats/hook.diff); before the hook it fails by design.
"""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np

import flatface_files
from flatface import mesh_formats
from flatface.converter import Options, _load_mesh
from flatface.rebuild_recognise import load_mesh

CORE = 'http://schemas.microsoft.com/3dmanufacturing/core/2015/02'
RELS = ('<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')


def box_3mf(path, unit='millimeter'):
    vertices = [(0, 0, 0), (10, 0, 0), (10, 20, 0), (0, 20, 0), (0, 0, 5), (10, 0, 5), (10, 20, 5), (0, 20, 5)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    rows = ''.join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in vertices)
    tris = ''.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in faces)
    model = (f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="{unit}" xmlns="{CORE}"><resources>'
             f'<object id="1"><mesh><vertices>{rows}</vertices><triangles>{tris}</triangles></mesh></object>'
             '</resources><build><item objectid="1"/></build></model>')
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('_rels/.rels', RELS)
        archive.writestr('3D/3dmodel.model', model)


class HookTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.folder = Path(self._temp.name)

    def tearDown(self):
        self._temp.cleanup()

    def test_the_window_lists_match_the_reader(self):
        self.assertEqual(set(flatface_files.MESH_SUFFIXES), set(mesh_formats.SUFFIXES))
        self.assertEqual(set(flatface_files.FOLDER_SUFFIXES), set(mesh_formats.FOLDER_SUFFIXES))
        self.assertEqual(flatface_files.MESH_FILE_TYPES, list(mesh_formats.FILE_DIALOG_TYPES))

    def test_both_loaders_hand_other_formats_on(self):
        box_3mf(self.folder / 'box.3mf', unit='centimeter')
        mesh, facts = load_mesh(self.folder / 'box.3mf', 25.4)          # the units option is not applied
        reference, _ = mesh_formats.load_mesh(self.folder / 'box.3mf')
        np.testing.assert_array_equal(mesh.vertices, reference.vertices)
        self.assertEqual(facts['units']['name'], 'centimeter')
        self.assertAlmostEqual(mesh.volume, 1e6)
        direct = _load_mesh(self.folder / 'box.3mf', Options())
        self.assertAlmostEqual(direct.volume, 1e6)

    def test_the_rebuild_takes_a_3mf(self):
        from flatface.rebuild import DEFAULT_OPTIONS, execute_rebuild

        box_3mf(self.folder / 'box.3mf')
        options = {**DEFAULT_OPTIONS, 'units': 'mm', 'stl': str(self.folder / 'box.3mf'), 'workers': 1}
        (self.folder / 'run').mkdir()
        report = execute_rebuild(self.folder / 'run', options, analyze=True)
        self.assertEqual(report['status'], 'analysis_complete', report.get('error'))
        self.assertEqual(report['source']['format'], '3mf')
        self.assertEqual(report['source']['units_in_file'], 'millimeter')
        self.assertEqual(report['stages']['source']['triangles'], 12)
        json.dumps(report)

    def test_a_folder_gives_each_part_once(self):
        from flatface_desktop import find_stls

        for name in ('a.stl', 'a.3mf', 'b.3mf', 'b.obj', 'c.ply', 'result.step', 'notes.txt'):
            (self.folder / name).write_bytes(b'')
        self.assertEqual([path.name for path in find_stls(self.folder)], ['a.stl', 'b.3mf', 'c.ply'])


if __name__ == '__main__':
    unittest.main()
