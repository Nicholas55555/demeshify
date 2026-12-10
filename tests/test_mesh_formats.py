"""Mesh input formats (flatface/mesh_formats.py): 3MF, OBJ, PLY, AMF and faceted STEP/IGES.

Every file here is made by the test itself, in a temporary folder.
"""

import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np

from flatface import mesh_formats
from flatface.converter import ConversionError
from flatface.rebuild_recognise import load_mesh as load_stl, mesh_facts

CORE = 'http://schemas.microsoft.com/3dmanufacturing/core/2015/02'
PRODUCTION = 'http://schemas.microsoft.com/3dmanufacturing/production/2015/06'
RELS = ('<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
TYPES = ('<?xml version="1.0" encoding="UTF-8"?>\n'
         '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
         '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')


def box(origin=(0.0, 0.0, 0.0), size=(10.0, 20.0, 5.0)):
    """Eight corners and twelve outward-wound triangles of a box."""
    x, y, z = origin
    dx, dy, dz = size
    vertices = np.array([(x, y, z), (x + dx, y, z), (x + dx, y + dy, z), (x, y + dy, z),
                         (x, y, z + dz), (x + dx, y, z + dz), (x + dx, y + dy, z + dz), (x, y + dy, z + dz)])
    faces = np.array([(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
                      (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)])
    return vertices, faces


def box_quads(origin=(0.0, 0.0, 0.0), size=(10.0, 20.0, 5.0)):
    vertices, _ = box(origin, size)
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return vertices, quads


def write_stl(path, vertices, faces):
    corners = np.asarray(vertices, dtype=np.float32)[np.asarray(faces)]
    with open(path, 'wb') as stream:
        stream.write(b'\0' * 80 + struct.pack('<I', len(corners)))
        for triangle in corners:
            stream.write(struct.pack('<3f', 0, 0, 0) + triangle.astype('<f4').tobytes() + b'\0\0')


def mesh_xml(vertices, faces, triangle_extra=''):
    rows = ''.join(f'<vertex x="{x!r}" y="{y!r}" z="{z!r}"/>' for x, y, z in np.asarray(vertices, dtype=float).tolist())
    tris = ''.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"{triangle_extra}/>' for a, b, c in np.asarray(faces).tolist())
    return f'<mesh><vertices>{rows}</vertices><triangles>{tris}</triangles></mesh>'


def model(resources, build, unit='millimeter', extra=''):
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="{unit}" xml:lang="en-US" xmlns="{CORE}" '
            f'xmlns:p="{PRODUCTION}" {extra}><resources>{resources}</resources><build>{build}</build></model>')


def write_3mf(path, root, extra_entries=(), rels=True):
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', TYPES)
        if rels:
            archive.writestr('_rels/.rels', RELS)
        archive.writestr('3D/3dmodel.model', root)
        for name, text in extra_entries:
            archive.writestr(name, text)


class Folder(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.folder = Path(self._temp.name)

    def tearDown(self):
        self._temp.cleanup()


class ThreeMFTests(Folder):
    def test_same_mesh_as_the_stl_reader(self):
        vertices, faces = box((1.5, -2.25, 0.125), (10.0, 20.5, 5.0))
        write_stl(self.folder / 'part.stl', vertices, faces)
        write_3mf(self.folder / 'part.3mf',
                  model(f'<object id="1" type="model">{mesh_xml(vertices, faces)}</object>', '<item objectid="1"/>'))
        stl, stl_facts = load_stl(self.folder / 'part.stl')
        mesh, facts = mesh_formats.load_mesh(self.folder / 'part.3mf')
        np.testing.assert_array_equal(mesh.vertices, stl.vertices)
        np.testing.assert_array_equal(mesh.faces, stl.faces)
        self.assertEqual(facts['triangles_in_file'], stl_facts['triangles_in_file'])
        self.assertEqual(facts['collapsed_triangles'], 0)
        self.assertEqual(facts['format'], '3mf')
        self.assertEqual(facts['units'], {'from': 'file', 'name': 'millimeter', 'to_mm': 1.0})
        self.assertAlmostEqual(mesh.volume, 10.0 * 20.5 * 5.0)

    def test_the_file_unit_is_used(self):
        vertices, faces = box(size=(1.0, 2.0, 0.5))
        write_3mf(self.folder / 'inch.3mf', model(f'<object id="1">{mesh_xml(vertices, faces)}</object>',
                                                  '<item objectid="1"/>', unit='inch'))
        mesh, facts = mesh_formats.load_mesh(self.folder / 'inch.3mf', scale=1000.0)   # the units option is ignored
        np.testing.assert_allclose(mesh.extents, (25.4, 50.8, 12.7))
        self.assertEqual(facts['units']['name'], 'inch')

    def test_build_and_component_transforms(self):
        vertices, faces = box(size=(10.0, 2.0, 1.0))
        resources = (f'<object id="1">{mesh_xml(vertices, faces)}</object>'
                     '<object id="2"><components><component objectid="1" transform="1 0 0 0 1 0 0 0 1 5 0 0"/>'
                     '</components></object>')
        # build item: a quarter turn about z (x -> y, y -> -x), then up 100
        item = '<item objectid="2" transform="0 1 0 -1 0 0 0 0 1 0 0 100"/>'
        write_3mf(self.folder / 'placed.3mf', model(resources, item))
        mesh, facts = mesh_formats.load_mesh(self.folder / 'placed.3mf')
        np.testing.assert_allclose(mesh.bounds, [(-2.0, 5.0, 100.0), (0.0, 15.0, 101.0)], atol=1e-12)
        self.assertGreater(mesh.volume, 0)
        self.assertEqual(facts['placed_objects'], 1)

    def test_a_mirrored_placement_keeps_the_outside_out(self):
        vertices, faces = box()
        write_3mf(self.folder / 'mirror.3mf', model(f'<object id="1">{mesh_xml(vertices, faces)}</object>',
                                                    '<item objectid="1" transform="-1 0 0 0 1 0 0 0 1 0 0 0"/>'))
        mesh, facts = mesh_formats.load_mesh(self.folder / 'mirror.3mf')
        self.assertAlmostEqual(mesh.volume, 1000.0)
        self.assertTrue(mesh.is_winding_consistent)
        self.assertIn('mirrored placements (winding reversed to keep the outside out)', facts['ignored'])

    def test_several_objects_become_several_shells(self):
        a, fa = box()
        b, fb = box(origin=(50.0, 0.0, 0.0))
        resources = (f'<object id="1" name="left">{mesh_xml(a, fa)}</object>'
                     f'<object id="2" name="right">{mesh_xml(b, fb)}</object>')
        write_3mf(self.folder / 'two.3mf', model(resources, '<item objectid="1"/><item objectid="2"/>'))
        mesh, facts = mesh_formats.load_mesh(self.folder / 'two.3mf')
        self.assertEqual(mesh_facts(mesh)['shells'], 2)
        self.assertEqual([obj['name'] for obj in facts['objects']], ['left', 'right'])
        # one object placed twice is two shells too
        write_3mf(self.folder / 'twice.3mf', model(f'<object id="1">{mesh_xml(a, fa)}</object>',
                                                   '<item objectid="1"/>'
                                                   '<item objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 30"/>'))
        mesh, facts = mesh_formats.load_mesh(self.folder / 'twice.3mf')
        self.assertEqual(mesh_facts(mesh)['shells'], 2)
        self.assertEqual(facts['objects'][0]['placed'], 2)

    def test_objects_in_other_model_parts(self):
        vertices, faces = box()
        part = model(f'<object id="1">{mesh_xml(vertices, faces)}</object>', '')
        root = model('<object id="2"><components><component p:path="/3D/Objects/object_1.model" objectid="1"/>'
                     '</components></object>', '<item objectid="2"/>', extra='requiredextensions="p"')
        write_3mf(self.folder / 'parts.3mf', root, [('3D/Objects/object_1.model', part)])
        mesh, facts = mesh_formats.load_mesh(self.folder / 'parts.3mf')
        self.assertEqual(len(mesh.faces), 12)
        self.assertEqual(facts['model_parts'], ['3D/3dmodel.model', '3D/Objects/object_1.model'])

    def test_prusaslicer_modifier_volumes_are_dropped(self):
        a, fa = box()
        b, fb = box(origin=(2.0, 2.0, 2.0), size=(1.0, 1.0, 1.0))
        vertices, faces = np.vstack((a, b)), np.vstack((fa, fb + 8))
        config = ('<?xml version="1.0" encoding="UTF-8"?>\n<config><object id="1" instances_count="1">'
                  '<metadata type="object" key="name" value="part"/>'
                  '<volume firstid="0" lastid="11"><metadata type="volume" key="name" value="part"/>'
                  '<metadata type="volume" key="volume_type" value="ModelPart"/></volume>'
                  '<volume firstid="12" lastid="23"><metadata type="volume" key="name" value="infill box"/>'
                  '<metadata type="volume" key="volume_type" value="ParameterModifier"/></volume>'
                  '</object></config>')
        write_3mf(self.folder / 'prusa.3mf', model(f'<object id="1">{mesh_xml(vertices, faces)}</object>',
                                                   '<item objectid="1"/>'),
                  [('Metadata/Slic3r_PE_model.config', config)])
        mesh, facts = mesh_formats.load_mesh(self.folder / 'prusa.3mf')
        self.assertEqual(len(mesh.faces), 12)
        self.assertAlmostEqual(mesh.volume, 1000.0)
        self.assertEqual(facts['dropped'], [{'name': 'infill box', 'object': 1, 'why': 'modifier (slicer setting)',
                                             'triangles': 12}])

    def test_bambu_and_orca_modifier_parts_are_dropped(self):
        a, fa = box()
        b, fb = box(origin=(2.0, 2.0, 2.0), size=(1.0, 1.0, 1.0))
        objects = model(f'<object id="1">{mesh_xml(a, fa)}</object><object id="3">{mesh_xml(b, fb)}</object>', '')
        root = model('<object id="2"><components>'
                     '<component p:path="/3D/Objects/object_1.model" objectid="1"/>'
                     '<component p:path="/3D/Objects/object_1.model" objectid="3"/>'
                     '</components></object>', '<item objectid="2" transform="1 0 0 0 1 0 0 0 1 128 128 0"/>',
                     extra='requiredextensions="p"')
        config = ('<?xml version="1.0" encoding="UTF-8"?>\n<config><object id="2">'
                  '<metadata key="name" value="part"/>'
                  '<part id="1" subtype="normal_part"><metadata key="name" value="part"/></part>'
                  '<part id="3" subtype="negative_part"><metadata key="name" value="cutter"/></part>'
                  '</object><plate><metadata key="plater_id" value="1"/></plate></config>')
        write_3mf(self.folder / 'bambu.3mf', root, [('3D/Objects/object_1.model', objects),
                                                    ('Metadata/model_settings.config', config)])
        mesh, facts = mesh_formats.load_mesh(self.folder / 'bambu.3mf')
        self.assertEqual(len(mesh.faces), 12)
        self.assertEqual(facts['dropped'][0]['why'], 'negative volume (slicer setting)')
        self.assertEqual(facts['slicer_settings'], ['Metadata/model_settings.config'])

    def test_cura_modifier_meshes_and_support_objects_are_dropped(self):
        a, fa = box()
        b, fb = box(origin=(20.0, 0.0, 0.0))
        c, fc = box(origin=(40.0, 0.0, 0.0))
        resources = (f'<object id="1">{mesh_xml(a, fa)}</object>'
                     f'<object id="2"><metadatagroup><metadata name="cura:infill_mesh" preserve="true">True'
                     f'</metadata></metadatagroup>{mesh_xml(b, fb)}</object>'
                     f'<object id="3" type="support">{mesh_xml(c, fc)}</object>')
        write_3mf(self.folder / 'cura.3mf', model(resources, '<item objectid="1"/><item objectid="2"/>'
                                                             '<item objectid="3"/>'))
        mesh, facts = mesh_formats.load_mesh(self.folder / 'cura.3mf')
        self.assertEqual(len(mesh.faces), 12)
        self.assertEqual(sorted(drop['why'] for drop in facts['dropped']),
                         ['infill mesh (Cura)', 'object type support'])

    def test_colour_and_paint_data_are_ignored(self):
        vertices, faces = box()
        resources = ('<m:colorgroup id="5"><m:color color="#FF0000"/></m:colorgroup>'
                     f'<object id="1" pid="5" pindex="0">{mesh_xml(vertices, faces, " p1=\"0\" paint_color=\"4\"")}'
                     '</object>')
        extra = 'xmlns:m="http://schemas.microsoft.com/3dmanufacturing/material/2015/02"'
        write_3mf(self.folder / 'paint.3mf', model(resources, '<item objectid="1"/>', extra=extra))
        mesh, facts = mesh_formats.load_mesh(self.folder / 'paint.3mf')
        self.assertEqual(len(mesh.faces), 12)
        self.assertIn('colour, material or paint data ignored', facts['ignored'])

    def test_precision_of_the_digits(self):
        vertices, faces = box((10.0, 20.0, 30.0), (40.0, 50.0, 60.0))
        rng = np.random.default_rng(1)
        moved = vertices + rng.uniform(0.1, 0.9, size=vertices.shape)
        rows = ''.join(f'<vertex x="{x:.6f}" y="{y:.6f}" z="{z:.6f}"/>' for x, y, z in moved)
        tris = ''.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in faces)
        write_3mf(self.folder / 'six.3mf', model(f'<object id="1"><mesh><vertices>{rows}</vertices><triangles>'
                                                 f'{tris}</triangles></mesh></object>', '<item objectid="1"/>'))
        precision = mesh_formats.read(self.folder / 'six.3mf').facts['precision']
        self.assertEqual(precision['fixed_decimals'], 6)
        self.assertEqual(precision['resolution_mm'], 5e-7)
        # float32 values printed with nine significant digits: the test recognises them (needs 50 telling values)
        cloud = rng.uniform(40.0, 120.0, size=(60, 3)).astype(np.float32)
        rows = ''.join(f'<vertex x="{x:.9g}" y="{y:.9g}" z="{z:.9g}"/>' for x, y, z in cloud.astype(float))
        tris = ''.join(f'<triangle v1="{i}" v2="{i + 1}" v3="{i + 2}"/>' for i in range(0, 57, 3))
        write_3mf(self.folder / 'f32.3mf', model(f'<object id="1"><mesh><vertices>{rows}</vertices><triangles>'
                                                 f'{tris}</triangles></mesh></object>', '<item objectid="1"/>'))
        precision = mesh_formats.read(self.folder / 'f32.3mf').facts['precision']
        self.assertTrue(precision['printed_from_float32'])
        self.assertAlmostEqual(precision['resolution_mm'], float(np.spacing(np.float32(120.0))) / 2, delta=4e-6)
        # float32 values printed in full (repr of the double they convert to), and six significant digits ('%g')
        for name, form, expected, digits in (('full', repr, float(np.spacing(np.float32(120.0))) / 2,
                                              'float32 values printed in full'),
                                             ('six', lambda v: f'{v:g}', 5e-4, 'about 6 significant digits')):
            rows = ''.join(f'v {form(float(x))} {form(float(y))} {form(float(z))}\n' for x, y, z in cloud)
            faces = ''.join(f'f {i + 1} {i + 2} {i + 3}\n' for i in range(0, 57, 3))
            (self.folder / f'{name}.obj').write_text(rows + faces, encoding='ascii')
            precision = mesh_formats.read(self.folder / f'{name}.obj').facts['precision']
            self.assertEqual(precision['digits'], digits)
            self.assertAlmostEqual(precision['resolution_mm'], expected, delta=expected * 1e-6)

    def test_untrusted_files_are_refused_cleanly(self):
        vertices, faces = box()
        good = f'<object id="1">{mesh_xml(vertices, faces)}</object>'
        cases = {
            'doctype': model(good, '<item objectid="1"/>').replace(
                '<model', '<!DOCTYPE model [<!ENTITY a "aaaa">]>\n<model', 1),
            'outside': model(good, '<item objectid="1" p:path="/../../evil.model"/>'),
            'external': model(good, '<item objectid="1" p:path="http://example.invalid/a.model"/>'),
            'missing': model(good, '<item objectid="7"/>'),
            'loop': model('<object id="1"><components><component objectid="2"/></components></object>'
                          '<object id="2"><components><component objectid="1"/></components></object>',
                          '<item objectid="1"/>'),
            'index': model(f'<object id="1">{mesh_xml(vertices, np.vstack((faces, [(0, 1, 99)])))}</object>',
                           '<item objectid="1"/>'),
            'required': model(good, '<item objectid="1"/>',
                              extra='xmlns:q="http://example.invalid/unknown" requiredextensions="q"'),
            'unit': model(good, '<item objectid="1"/>', unit='furlong'),
            'empty build': model(good, ''),
            'not xml': '<model><resources>',
        }
        for name, text in cases.items():
            with self.subTest(name):
                write_3mf(self.folder / f'{name}.3mf', text)
                with self.assertRaises(ConversionError):
                    mesh_formats.load_mesh(self.folder / f'{name}.3mf')
        (self.folder / 'plain.3mf').write_text('not a zip', encoding='utf-8')
        with self.assertRaises(ConversionError):
            mesh_formats.load_mesh(self.folder / 'plain.3mf')
        write_3mf(self.folder / 'big.3mf', model(good, '<item objectid="1"/>'))
        with self.assertRaisesRegex(ConversionError, 'byte limit'):
            mesh_formats.load_mesh(self.folder / 'big.3mf', limits=mesh_formats.Limits(max_entry_bytes=500))
        with self.assertRaisesRegex(ConversionError, 'triangle limit'):
            mesh_formats.load_mesh(self.folder / 'big.3mf', limits=mesh_formats.Limits(max_triangles=5))
        write_3mf(self.folder / 'locked.3mf', model(good, '<item objectid="1"/>'))
        data = bytearray((self.folder / 'locked.3mf').read_bytes())    # mark the model entry as encrypted
        at = data.find(b'PK\x01\x02')
        while at >= 0:
            length = struct.unpack_from('<H', data, at + 28)[0]
            if data[at + 46:at + 46 + length] == b'3D/3dmodel.model':
                data[at + 8] |= 0x1
            at = data.find(b'PK\x01\x02', at + 4)
        (self.folder / 'locked.3mf').write_bytes(bytes(data))
        with self.assertRaisesRegex(ConversionError, 'encrypted'):
            mesh_formats.load_mesh(self.folder / 'locked.3mf')

    def test_without_relationships_the_usual_model_is_read(self):
        vertices, faces = box()
        write_3mf(self.folder / 'norels.3mf', model(f'<object id="1">{mesh_xml(vertices, faces)}</object>',
                                                    '<item objectid="1"/>'), rels=False)
        mesh, facts = mesh_formats.load_mesh(self.folder / 'norels.3mf')
        self.assertEqual(len(mesh.faces), 12)
        self.assertTrue(facts['warnings'])


class ObjTests(Folder):
    def test_polygons_are_split_and_indices_resolved(self):
        # an L-shaped prism: two concave six-corner caps and six quads
        outline = [(0, 0), (30, 0), (30, 10), (10, 10), (10, 25), (0, 25)]
        lines = [f'v {x} {y} 0' for x, y in outline] + [f'v {x} {y} 4' for x, y in outline]
        lines.append('vt 0 0\nvn 0 0 1\no prism')
        lines.append('f ' + ' '.join(f'{i}/1/1' for i in (6, 5, 4, 3, 2, 1)))          # bottom, facing -z
        lines.append('f ' + ' '.join(f'{i}//1' for i in (7, 8, 9, 10, 11, 12)))         # top
        for i in range(6):
            j = (i + 1) % 6
            lines.append(f'f {i + 1} {j + 1} {j + 7} {i + 7}')
        lines.append('f -12 -11 -10 # a comment, then a repeated triangle is not added: skipped below')
        text = '\n'.join(lines[:-1]) + '\nl 1 2\nusemtl red\n'
        (self.folder / 'prism.obj').write_text(text, encoding='utf-8')
        mesh, facts = mesh_formats.load_mesh(self.folder / 'prism.obj')
        self.assertTrue(mesh.is_watertight)
        self.assertTrue(mesh.is_winding_consistent)
        self.assertAlmostEqual(mesh.volume, (30 * 10 + 10 * 15) * 4)
        self.assertEqual(len(mesh.faces), 4 + 4 + 12)
        self.assertEqual(facts['units'], {'from': 'option', 'note': 'OBJ has no units'})
        scaled, _ = mesh_formats.load_mesh(self.folder / 'prism.obj', scale=10.0)
        self.assertAlmostEqual(scaled.volume, (30 * 10 + 10 * 15) * 4 * 1000)

    def test_relative_indices(self):
        vertices, faces = box()
        text = ''.join(f'v {x} {y} {z}\n' for x, y, z in vertices)
        text += ''.join(f'f {a - 8} {b - 8} {c - 8}\n' for a, b, c in faces)       # -8 is the first vertex
        (self.folder / 'relative.obj').write_text(text, encoding='utf-8')
        mesh, _ = mesh_formats.load_mesh(self.folder / 'relative.obj')
        self.assertAlmostEqual(mesh.volume, 1000.0)

    def test_bad_references_are_refused(self):
        for name, text in {'zero': 'v 0 0 0\nv 1 0 0\nv 0 1 0\nf 0 1 2\n',
                           'past': 'v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 4\n',
                           'back': 'v 0 0 0\nf -1 -2 -3\n',
                           'word': 'v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 x\n',
                           'empty': 'v 0 0 0\n'}.items():
            with self.subTest(name):
                (self.folder / f'{name}.obj').write_text(text, encoding='utf-8')
                with self.assertRaises(ConversionError):
                    mesh_formats.load_mesh(self.folder / f'{name}.obj')


class PlyTests(Folder):
    def ply(self, fmt, quads=False):
        vertices, faces = box_quads() if quads else box()
        header = [f'ply', f'format {fmt} 1.0', 'comment made by the test', f'element vertex {len(vertices)}',
                  'property float x', 'property float y', 'property float z', 'property float nx',
                  'property uchar red', f'element face {len(faces)}', 'property list uchar int vertex_indices',
                  'property uchar flags', 'element camera 1', 'property float view', 'end_header']
        head = ('\n'.join(header) + '\n').encode('ascii')
        if fmt == 'ascii':
            body = ''.join(f'{x} {y} {z} 0.5 255\n' for x, y, z in vertices)
            body += ''.join(f'{len(f)} {" ".join(map(str, f))} 7\n' for f in faces) + '1.5\n'
            return head + body.encode('ascii')
        order = '<' if fmt == 'binary_little_endian' else '>'
        body = b''.join(struct.pack(order + '4fB', x, y, z, 0.5, 255) for x, y, z in vertices)
        body += b''.join(struct.pack(order + f'B{len(f)}iB', len(f), *f, 7) for f in faces)
        return head + body + struct.pack(order + 'f', 1.5)

    def test_ascii_and_both_byte_orders_give_one_mesh(self):
        reference = None
        for fmt in ('ascii', 'binary_little_endian', 'binary_big_endian'):
            for quads in (False, True):
                with self.subTest(fmt=fmt, quads=quads):
                    path = self.folder / f'{fmt}{quads}.ply'
                    path.write_bytes(self.ply(fmt, quads))
                    mesh, facts = mesh_formats.load_mesh(path)
                    self.assertAlmostEqual(mesh.volume, 1000.0, places=4)
                    self.assertEqual(len(mesh.faces), 12)
                    if reference is None:
                        reference = mesh.vertices.copy()
                    np.testing.assert_array_equal(mesh.vertices, reference)
                    self.assertEqual(facts['precision']['storage'], 'text' if fmt == 'ascii' else 'float32')

    def test_mixed_polygon_sizes(self):
        vertices, quads = box_quads()
        faces = [quads[0][:3], (quads[0][0], quads[0][2], quads[0][3])] + quads[1:]
        header = ('ply\nformat binary_little_endian 1.0\nelement vertex 8\nproperty double x\nproperty double y\n'
                  'property double z\nelement face 7\nproperty list uchar uint vertex_index\nend_header\n')
        body = b''.join(struct.pack('<3d', *v) for v in vertices)
        body += b''.join(struct.pack(f'<B{len(f)}I', len(f), *f) for f in faces)
        (self.folder / 'mixed.ply').write_bytes(header.encode('ascii') + body)
        mesh, facts = mesh_formats.load_mesh(self.folder / 'mixed.ply')
        self.assertAlmostEqual(mesh.volume, 1000.0)
        self.assertEqual(facts['precision']['storage'], 'float64')

    def test_point_clouds_and_broken_files_are_refused(self):
        cases = {'cloud': b'ply\nformat ascii 1.0\nelement vertex 1\nproperty float x\nproperty float y\n'
                          b'property float z\nend_header\n0 0 0\n',
                 'short': b'ply\nformat binary_little_endian 1.0\nelement vertex 3\nproperty float x\n'
                          b'property float y\nproperty float z\nelement face 1\n'
                          b'property list uchar int vertex_indices\nend_header\n\0\0',
                 'header': b'ply\nformat ascii 1.0\nelement vertex 1\n',
                 'not ply': b'solid nothing\n'}
        for name, data in cases.items():
            with self.subTest(name):
                (self.folder / f'{name}.ply').write_bytes(data)
                with self.assertRaises(ConversionError):
                    mesh_formats.load_mesh(self.folder / f'{name}.ply')


class AmfTests(Folder):
    def amf(self, unit='millimeter'):
        a, fa = box()
        b, fb = box(origin=(2.0, 2.0, 2.0), size=(1.0, 1.0, 1.0))
        vertices = ''.join(f'<vertex><coordinates><x>{x}</x><y>{y}</y><z>{z}</z></coordinates>'
                           f'<normal><nx>0</nx><ny>0</ny><nz>1</nz></normal></vertex>' for x, y, z in np.vstack((a, b)))
        part = ''.join(f'<triangle><v1>{p}</v1><v2>{q}</v2><v3>{r}</v3></triangle>' for p, q, r in fa)
        modifier = ''.join(f'<triangle><v1>{p}</v1><v2>{q}</v2><v3>{r}</v3></triangle>' for p, q, r in fb + 8)
        return (f'<?xml version="1.0" encoding="UTF-8"?>\n<amf unit="{unit}" version="1.1">'
                f'<object id="0"><metadata type="name">part</metadata><mesh><vertices>{vertices}</vertices>'
                f'<volume><metadata type="name">part</metadata>{part}</volume>'
                f'<volume><metadata type="slic3r.modifier">1</metadata>{modifier}</volume></mesh></object>'
                '<constellation id="1"><instance objectid="0"><deltax>100</deltax><deltay>0</deltay>'
                '<deltaz>0</deltaz><rz>90</rz></instance>'
                '<instance objectid="0"><deltax>0</deltax><deltay>0</deltay><deltaz>50</deltaz></instance>'
                '</constellation></amf>')

    def test_plain_and_zipped(self):
        (self.folder / 'plain.amf').write_text(self.amf(), encoding='utf-8')
        with zipfile.ZipFile(self.folder / 'zipped.amf', 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('zipped.amf', self.amf())
        for name in ('plain.amf', 'zipped.amf'):
            with self.subTest(name):
                mesh, facts = mesh_formats.load_mesh(self.folder / name)
                self.assertEqual(mesh_facts(mesh)['shells'], 2)
                self.assertAlmostEqual(mesh.volume, 2000.0)
                low = mesh.vertices[mesh.vertices[:, 2] < 10]             # the copy turned a quarter and moved
                high = mesh.vertices[mesh.vertices[:, 2] > 10]            # the copy lifted by 50
                np.testing.assert_allclose([low.min(axis=0), low.max(axis=0)], [(80, 0, 0), (100, 10, 5)], atol=1e-9)
                np.testing.assert_allclose([high.min(axis=0), high.max(axis=0)], [(0, 0, 50), (10, 20, 55)])
                self.assertEqual(len(facts['dropped']), 2)
                self.assertEqual(facts['zipped'], name == 'zipped.amf')

    def test_units(self):
        (self.folder / 'inch.amf').write_text(self.amf('inch'), encoding='utf-8')
        mesh, facts = mesh_formats.load_mesh(self.folder / 'inch.amf')
        self.assertAlmostEqual(mesh.volume, 2000.0 * 25.4 ** 3, delta=1e-3)
        self.assertEqual(facts['units']['to_mm'], 25.4)


class CadTests(Folder):
    def write(self, shape, name):
        from OCP.IFSelect import IFSelect_RetDone
        from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

        path = self.folder / name
        if name.endswith('.step'):
            writer = STEPControl_Writer()
            self.assertEqual(writer.Transfer(shape, STEPControl_AsIs), IFSelect_RetDone)
            self.assertEqual(writer.Write(str(path)), IFSelect_RetDone)
        else:
            from OCP.IGESControl import IGESControl_Writer

            writer = IGESControl_Writer('MM', 1)
            writer.AddShape(shape)
            writer.ComputeModel()
            self.assertTrue(writer.Write(str(path)))
        return path

    def test_faceted_solids_come_back_as_their_triangles(self):
        from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Pnt

        plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 10.0, 10.0, 10.0).Shape()
        hole = BRepPrimAPI_MakeBox(gp_Pnt(3, 3, -1), 4.0, 4.0, 12.0).Shape()
        shape = BRepAlgoAPI_Cut(plate, hole).Shape()                     # flat faces, two of them with holes
        for name in ('plate.step', 'plate.igs'):
            with self.subTest(name):
                mesh, facts = mesh_formats.load_mesh(self.write(shape, name))
                self.assertTrue(mesh.is_watertight)
                self.assertTrue(mesh.is_winding_consistent)
                self.assertAlmostEqual(mesh.volume, 1000.0 - 160.0, places=6)
                self.assertEqual(facts['cad_faces'], 10)

    def test_curved_cad_models_are_refused(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder

        path = self.write(BRepPrimAPI_MakeCylinder(5.0, 10.0).Shape(), 'round.step')
        with self.assertRaisesRegex(ConversionError, 'already a CAD model'):
            mesh_formats.load_mesh(path)


class LoaderTests(Folder):
    def test_stl_goes_through_the_engine_reader(self):
        vertices, faces = box()
        write_stl(self.folder / 'part.stl', vertices, faces)
        mesh, facts = mesh_formats.load_mesh(self.folder / 'part.stl', 2.0)
        reference, reference_facts = load_stl(self.folder / 'part.stl', 2.0)
        np.testing.assert_array_equal(mesh.vertices, reference.vertices)
        self.assertEqual(facts, reference_facts)
        self.assertEqual(mesh_formats.read(self.folder / 'part.stl').facts['precision']['storage'], 'float32')

    def test_the_direct_route_reader(self):
        vertices, faces = box()
        write_3mf(self.folder / 'part.3mf', model(f'<object id="1">{mesh_xml(vertices, faces)}</object>',
                                                  '<item objectid="1"/>', unit='centimeter'))
        mesh = mesh_formats.load_converter_mesh(self.folder / 'part.3mf', units_to_mm=1.0, max_triangles=100)
        self.assertAlmostEqual(mesh.volume, 1e6)
        with self.assertRaisesRegex(ConversionError, 'safety limit'):
            mesh_formats.load_converter_mesh(self.folder / 'part.3mf', max_triangles=10)
        flat = np.vstack((faces, [(0, 1, 1)]))
        write_3mf(self.folder / 'flat.3mf', model(f'<object id="1">{mesh_xml(vertices, flat)}</object>',
                                                  '<item objectid="1"/>'))
        with self.assertRaisesRegex(ConversionError, 'degenerate'):
            mesh_formats.load_converter_mesh(self.folder / 'flat.3mf')
        mesh, facts = mesh_formats.load_mesh(self.folder / 'flat.3mf')        # the rebuild drops it and counts it
        self.assertEqual(facts['collapsed_triangles'], 1)

    def test_names_and_dialog(self):
        self.assertEqual(mesh_formats.format_of('a/B.STP'), 'step')
        self.assertEqual(mesh_formats.format_of('part.3MF'), '3mf')
        self.assertIsNone(mesh_formats.format_of('notes.txt'))
        patterns = mesh_formats.FILE_DIALOG_TYPES[0][1].split()
        self.assertEqual(sorted(p[1:] for p in patterns), sorted(mesh_formats.SUFFIXES))
        with self.assertRaises(ConversionError):
            mesh_formats.read(self.folder / 'notes.txt')


if __name__ == '__main__':
    unittest.main()
