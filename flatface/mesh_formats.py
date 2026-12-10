"""Mesh files other than STL as input: 3MF, OBJ, PLY, AMF and faceted STEP/IGES (prototype, not wired in yet).

`load_mesh(path, scale)` gives the engine the mesh `rebuild_recognise.load_mesh` makes of an STL: identical
coordinates welded, collapsed triangles dropped, millimetres. Several objects, build items or bodies arrive as
several shells of that one mesh, which the engine already turns into several solids, as it does for an STL that
holds several shells. `load_converter_mesh` is the counterpart of `converter._load_mesh` (the direct planar
route). `read` gives the triangles as read, with what the file says about itself (`Soup.facts`).

Every file is read as untrusted data: nothing in it is used as a file name; archive entries are read in memory
under size caps; XML that declares a DOCTYPE or entities is refused; counts are capped before arrays grow.

What each format brings:
  3MF   units from the file; build items and nested components with their transforms, also from other model
        parts (production extension, p:path); slicer modifier, negative-volume and support blocker/enforcer
        volumes dropped (PrusaSlicer Metadata/Slic3r_PE_model.config, Bambu Studio and OrcaSlicer
        Metadata/model_settings.config, Cura's per-object mesh settings); colours, materials, textures and paint
        data ignored; objects of type support, solidsupport, surface and other left out.
  OBJ   polygons triangulated (ear clipping in their own plane); no units: millimetres unless scaled.
  PLY   ASCII and binary (either byte order); the vertex and face elements; no units, as OBJ.
  AMF   plain or zipped; units from the file; constellations with their offsets and rotations; Slic3r and
        PrusaSlicer modifier volumes dropped; curved-triangle data ignored (flat triangles).
  STEP and IGES  only solids or shells made of flat faces with straight edges (what mesh converters write),
        read with OpenCascade and split into triangles at their own vertices. A file with curved faces is
        already a CAD model and is refused.

Each reader also reports how precisely the file states its coordinates (`facts['precision']`): text formats by
their digits (and whether those digits are float32 values printed again), binary formats by their float width.
"""

from __future__ import annotations

import math
import posixpath
import re
import struct
import zipfile
from array import array
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import unquote
from xml.parsers import expat

import numpy as np

from .converter import ConversionError

SUFFIXES = {'.stl': 'stl', '.3mf': '3mf', '.obj': 'obj', '.ply': 'ply', '.amf': 'amf',
            '.step': 'step', '.stp': 'step', '.iges': 'iges', '.igs': 'iges'}
NAMES = {'stl': 'STL', '3mf': '3MF', 'obj': 'OBJ', 'ply': 'PLY', 'amf': 'AMF', 'step': 'STEP', 'iges': 'IGES'}
UNITLESS = frozenset({'stl', 'obj', 'ply'})          # the units option applies; the others carry their own
# A chosen folder contributes its mesh files only: STEP and IGES files there are usually results (Demeshify's own
# direct planar output is a faceted STEP), so they are taken only when chosen one by one.
FOLDER_SUFFIXES = frozenset({'.stl', '.3mf', '.obj', '.ply', '.amf'})
FILE_DIALOG_TYPES = (
    ('Mesh files', '*.stl *.3mf *.obj *.ply *.amf *.step *.stp *.iges *.igs'),
    ('STL', '*.stl'), ('3MF', '*.3mf'), ('OBJ', '*.obj'), ('PLY', '*.ply'), ('AMF', '*.amf'),
    ('Faceted STEP or IGES', '*.step *.stp *.iges *.igs'), ('All files', '*.*'))


@dataclass(frozen=True)
class Limits:
    """Caps that keep a hostile or broken file from exhausting memory or time."""

    max_file_bytes: int = 4 * 1024 ** 3
    max_entry_bytes: int = 2 * 1024 ** 3        # one archive entry, uncompressed
    max_archive_bytes: int = 4 * 1024 ** 3      # every entry read from one archive, uncompressed
    max_entries: int = 100_000                  # entries in one archive
    max_triangles: int = 20_000_000             # read from the file, and again after instancing
    max_vertices: int = 20_000_000
    max_depth: int = 32                         # nested components or constellations
    max_polygon: int = 20_000                   # corners of one OBJ, PLY or STEP polygon
    max_line_bytes: int = 16 * 1024 ** 2        # one line of an OBJ file or a PLY header


DEFAULT_LIMITS = Limits()


@dataclass
class Soup:
    """Triangles as read: vertices in the file's units, faces as index triples with the file's winding."""

    vertices: np.ndarray                        # (n, 3) float64
    faces: np.ndarray                           # (m, 3) int64
    unit_scale: float | None                    # file unit -> mm; None for unitless formats (STL, OBJ, PLY)
    facts: dict = field(default_factory=dict)


def format_of(path):
    """'stl', '3mf', 'obj', 'ply', 'amf', 'step' or 'iges' from the file name, else None."""
    return SUFFIXES.get(Path(path).suffix.lower())


# ------------------------------------------------------------------------------------------- entry points

def read(path, *, limits=DEFAULT_LIMITS):
    """The file's triangles and facts, before welding (see Soup)."""
    path = Path(path)
    kind = format_of(path)
    if kind is None:
        raise ConversionError(f'{path.suffix or "A file without an extension"} is not a mesh format this reader '
                              'knows (STL, 3MF, OBJ, PLY, AMF, faceted STEP or IGES).')
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ConversionError(f'Cannot read the file: {exc}') from None
    if size > limits.max_file_bytes:
        raise ConversionError(f'The file is {size:,} bytes, above the {limits.max_file_bytes:,} byte limit.')
    readers = {'stl': _read_stl, '3mf': _read_3mf, 'obj': _read_obj, 'ply': _read_ply, 'amf': _read_amf,
               'step': _read_cad, 'iges': _read_cad}
    soup = readers[kind](path, kind, limits)
    if len(soup.faces) > limits.max_triangles:
        raise ConversionError(f'The file has {len(soup.faces):,} triangles, above the {limits.max_triangles:,} '
                              'limit for this run. Raise the triangle limit to try it.')
    soup.facts = {'format': kind, **soup.facts}
    return soup


def load_mesh(path, scale=1.0, *, limits=DEFAULT_LIMITS):
    """What rebuild_recognise.load_mesh gives for an STL, for any supported file: (trimesh.Trimesh, facts).

    `scale` (the units option) applies to unitless formats only; 3MF, AMF, STEP and IGES state their own units.
    An STL goes through the engine's own STL reader unchanged.
    """
    import trimesh

    if format_of(path) == 'stl':
        from .rebuild_recognise import load_mesh as load_stl

        return load_stl(path, scale)
    soup = read(path, limits=limits)
    vertices, faces, factor = _weld(soup, scale)
    collapsed = (faces[:, 0] == faces[:, 1]) | (faces[:, 1] == faces[:, 2]) | (faces[:, 0] == faces[:, 2])
    mesh = trimesh.Trimesh(vertices=vertices * factor, faces=faces[~collapsed], process=False)
    facts = {'triangles_in_file': int(len(faces)), 'collapsed_triangles': int(collapsed.sum()), **soup.facts}
    _size_warning(facts, mesh.vertices)
    return mesh, facts


def load_converter_mesh(path, units_to_mm=1.0, max_triangles=None, *, limits=DEFAULT_LIMITS):
    """What converter._load_mesh gives for an STL, for any supported file: welded, scaled, degenerates refused."""
    import trimesh

    if format_of(path) == 'stl':
        from .converter import Options, _load_mesh

        options = Options(units_to_mm=units_to_mm) if max_triangles is None else \
            Options(units_to_mm=units_to_mm, max_triangles=max_triangles)
        return _load_mesh(path, options)
    if max_triangles is not None:
        limits = replace(limits, max_triangles=min(limits.max_triangles, int(max_triangles)))
    try:
        soup = read(path, limits=limits)
    except ConversionError as exc:
        if max_triangles is not None and 'triangle limit' in str(exc):
            raise ConversionError(f'The file exceeds the safety limit of {max_triangles:,} triangles. '
                                  'Split the part or raise the limit deliberately.') from None
        raise
    vertices, faces, factor = _weld(soup, units_to_mm)
    vertices = vertices * factor
    mesh = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
    if not np.isfinite(mesh.vertices).all() or not np.isfinite(mesh.area_faces).all():
        raise ConversionError('The scaled coordinates are too large')
    if np.any(mesh.area_faces <= 0):
        raise ConversionError(f'The {NAMES[soup.facts["format"]]} file contains degenerate triangles')
    return mesh


def _weld(soup, scale):
    """Weld identical coordinates exactly as the STL readers do (only the triangles' corners count)."""
    name = NAMES[soup.facts.get('format', 'stl')]
    faces = np.asarray(soup.faces, dtype=np.int64).reshape(-1, 3)
    if not len(faces):
        raise ConversionError(f'The {name} file holds no triangles.')
    corners = np.asarray(soup.vertices, dtype=np.float64).reshape(-1, 3)[faces.ravel()]
    if not np.isfinite(corners).all():
        raise ConversionError(f'The {name} file contains non-finite vertex coordinates.')
    vertices, inverse = np.unique(corners, axis=0, return_inverse=True)
    factor = soup.unit_scale if soup.unit_scale is not None else float(scale)
    return vertices, inverse.ravel().reshape(-1, 3), factor


def _size_warning(facts, vertices):
    extent = float(np.ptp(vertices, axis=0).max()) if len(vertices) else 0.0
    if facts.get('format') in UNITLESS and 0 < extent < 1.0:
        facts.setdefault('warnings', []).append(
            f'The part is only {extent:.4g} mm across: if the file is in metres, choose metres as its units.')
    elif extent > 20_000:
        facts.setdefault('warnings', []).append(
            f'The part is {extent:,.0f} mm across: check the units.')


# ----------------------------------------------------------------------------------- numbers and digits

_NUMBER_STR = re.compile(r'\s*[+-]?(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?\s*\Z', re.ASCII)
_NUMBER_BYTES = re.compile(rb'\s*[+-]?(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?\s*\Z')


def _shown(text, length=40):
    """An untrusted token, safe to put in a message."""
    if isinstance(text, bytes):
        text = text.decode('latin-1')
    text = ''.join(ch if ch.isprintable() else '?' for ch in str(text)[:length])
    return repr(text)


class _Digits:
    """How a text file writes its coordinates, from a sample of them (the first SAMPLE values)."""

    SAMPLE = 100_000

    def __init__(self):
        self.values = array('d')
        self.decimals = array('b')          # digits after the point; -1 when an exponent is written
        self.significant = array('b')
        self.unusual = 0                    # accepted by float() but not plain decimal text ('1_0', 'inf')

    def note(self, text, value):
        if len(self.values) >= self.SAMPLE:
            return
        match = (_NUMBER_BYTES if isinstance(text, bytes) else _NUMBER_STR).match(text)
        if match is None or not (match.group(1) or match.group(2)):
            self.unusual += 1
            return
        whole, fraction, exponent = match.group(1), match.group(2) or text[:0], match.group(3)
        zero = b'0' if isinstance(text, bytes) else '0'
        lead = whole.lstrip(zero)
        significant = len(lead) + len(fraction) if lead else len(fraction.lstrip(zero))
        self.values.append(value)
        self.decimals.append(-1 if exponent is not None else min(len(fraction), 100))
        self.significant.append(min(significant, 100))

    def extend(self, other):
        room = self.SAMPLE - len(self.values)
        if room > 0:
            self.values.extend(other.values[:room])
            self.decimals.extend(other.decimals[:room])
            self.significant.extend(other.significant[:room])
        self.unusual += other.unusual


def _float(text, digits, where):
    try:
        value = float(text)
    except ValueError:
        raise ConversionError(f'{where}: {_shown(text)} is not a number.') from None
    digits.note(text, value)
    return value


def _index(text, where):
    token = text.strip()
    if not (token.isascii() and token.isdigit()):
        raise ConversionError(f'{where}: {_shown(text)} is not a vertex index.')
    return int(token)


def _text_precision(digits, unit_scale, largest):
    """What the digits of a text file say about its coordinates' precision (all lengths in mm)."""
    scale = 1.0 if unit_scale is None else unit_scale
    facts = {'storage': 'text', 'values_sampled': len(digits.values)}
    if not len(digits.values):
        return facts
    values = np.frombuffer(digits.values, dtype=np.float64)
    decimals = np.frombuffer(digits.decimals, dtype=np.int8).astype(np.int64)
    significant = np.frombuffer(digits.significant, dtype=np.int8).astype(np.int64)
    fixed_point = decimals >= 0
    informative = fixed_point & (values != np.round(values))    # whole numbers may be printed short ('0')
    histogram = Counter(decimals[informative].tolist())
    facts['decimals'] = {str(k): v for k, v in histogram.most_common(6)}
    facts['exponent_notation'] = int((~fixed_point).sum())
    facts['significant_digits_max'] = int(significant.max())
    fixed = None
    if histogram:
        mode, count = histogram.most_common(1)[0]
        if count >= 0.9 * informative.sum():
            fixed = int(mode)
    facts['fixed_decimals'] = fixed
    # float32 test: could each value be a float32 (the nearest one or a neighbour) printed with the same digits
    # after the point, by one printing rule for the whole file? Rules seen: rounded or truncated, computed in double,
    # or with the scaling to whole steps done in float32 arithmetic (lib3mf's writer, as Fusion 360's 3MF export
    # shows: it prints trunc(float32(x * 1e6))). Only values whose float32 spacing spans more than three decimal
    # steps tell anything: a value printed from a double passes there about one time in four or fewer.
    shown = fixed_point & (decimals <= 9) & (values != 0)
    step = np.where(shown, 10.0 ** -np.minimum(decimals, 9), np.inf)
    f32 = values.astype(np.float32)
    spacing = np.spacing(np.abs(f32)).astype(np.float64)
    telling = shown & (spacing > 3 * step)
    from_float32, gap = False, 0.0
    if telling.any():
        power = 10.0 ** decimals[telling]
        text_units = np.rint(values[telling] * power)                       # the printed digits as an integer
        nearest = f32[telling]
        candidates = (np.nextafter(nearest, np.float32(-np.inf)), nearest, np.nextafter(nearest, np.float32(np.inf)))
        rules = {
            'rounded': lambda f: np.rint(f.astype(np.float64) * power),
            'truncated': lambda f: np.trunc(f.astype(np.float64) * power),
            'truncated in float32 arithmetic': lambda f: np.trunc((f * power.astype(np.float32)).astype(np.float64)),
            'rounded in float32 arithmetic': lambda f: np.rint((f * power.astype(np.float32)).astype(np.float64)),
        }                                                                   # on a tie the earlier rule is named
        best = None
        for rule, printed in rules.items():
            hit = np.zeros(len(text_units), dtype=bool)
            gaps = np.full(len(text_units), np.inf)
            for candidate in candidates:
                same = printed(candidate) == text_units
                hit |= same
                gaps = np.where(same, np.minimum(gaps, np.abs(candidate.astype(np.float64) - values[telling])), gaps)
            share = float(hit.mean())
            if best is None or share > best[1]:
                best = (rule, share, float(gaps[hit].max()) if hit.any() else 0.0)
        facts['float32_source'] = {'values_tested': int(telling.sum()), 'consistent_share': round(best[1], 4),
                                   'printing': best[0]}
        from_float32 = telling.sum() >= 50 and best[1] >= 0.98
        gap = best[2] * scale
    facts['printed_from_float32'] = bool(from_float32)
    in_units = largest / scale if largest else 0.0
    half_ulp32 = float(np.spacing(np.float32(in_units))) / 2 * scale if largest else 0.0
    nonzero = values != 0
    # How far the printed number may be from the value the writer meant, at the largest coordinate:
    if nonzero.any() and np.mean(values[nonzero].astype(np.float32).astype(np.float64) == values[nonzero]) >= 0.99:
        kind, resolution = 'float32 values printed in full', half_ulp32
    else:
        if fixed is not None:
            kind, resolution = f'{fixed} digits after the point', 0.5 * 10.0 ** -fixed * scale
            facts['step_mm'] = 10.0 ** -fixed * scale
        else:
            typical = int(np.median(significant[nonzero])) if nonzero.any() else 0
            power = math.floor(math.log10(in_units)) if in_units > 0 else 0
            printed = 0.5 * 10.0 ** (power - typical + 1) * scale        # half a step of the typical last digit
            sample = values[nonzero & informative][:20_000]
            # A decimal of 7 digits or fewer is always the shortest form of its float32, so the test only tells
            # something about longer numbers (float32 shortest forms run to 9 digits).
            shortest32 = typical >= 8 and sample.size and np.mean(
                [float(np.format_float_positional(np.float32(v), unique=True)) == v for v in sample]) >= 0.98
            if typical >= 15:
                kind, resolution = 'printed at double precision', float(np.spacing(in_units)) / 2 * scale
            elif shortest32:
                kind, resolution = 'float32 values in their shortest form', max(half_ulp32, printed)
            else:
                kind, resolution = f'about {typical} significant digits', printed
        if from_float32:
            # the float32 the writer held is good to half its spacing; the printing moved it up to `gap` further
            kind = f'float32 values, {kind} ({facts["float32_source"]["printing"]})'
            facts['largest_printing_gap_mm'] = gap
            resolution = max(resolution, half_ulp32 + gap)
    facts['digits'] = kind
    facts['resolution_mm'] = resolution
    facts['float32_half_spacing_at_largest_mm'] = half_ulp32
    return facts


def _binary_precision(dtype, unit_scale, largest):
    scale = 1.0 if unit_scale is None else unit_scale
    width = np.dtype(dtype)
    half = float(np.spacing(np.array(largest / scale, dtype=width))) / 2 * scale if largest else 0.0
    return {'storage': f'float{8 * width.itemsize}' if width.kind == 'f' else f'{width.name} integers',
            'resolution_mm': half}


# --------------------------------------------------------------------------------------------- triangles

def _triangulate(points, corners, notes):
    """Triangles (index triples into `points`) covering the polygon `corners`, by ear clipping in its plane."""
    corners = [c for i, c in enumerate(corners) if c != corners[i - 1]] if len(corners) > 3 else list(corners)
    n = len(corners)
    if n < 3:
        notes['polygons with fewer than three distinct corners skipped'] += 1
        return []
    if n == 3:
        return [tuple(corners)]
    p = points[corners]
    normal = np.cross(p, np.roll(p, -1, axis=0)).sum(axis=0)          # Newell's normal
    length = float(np.linalg.norm(normal))
    if length == 0.0 or not math.isfinite(length):
        notes['degenerate polygons split as fans'] += 1
        return [(corners[0], corners[i], corners[i + 1]) for i in range(1, n - 1)]
    normal /= length
    helper = np.eye(3)[int(np.argmin(np.abs(normal)))]
    u = np.cross(normal, helper)
    u /= np.linalg.norm(u)
    v = np.cross(normal, u)
    flat = np.stack(((p - p[0]) @ u, (p - p[0]) @ v), axis=1)        # counter-clockwise seen along the normal
    spread = float(np.abs((p - p[0]) @ normal).max())
    if spread > 1e-6 * max(1.0, float(np.ptp(p, axis=0).max())):
        notes['polygons not flat (split along their own plane)'] += 1
    remaining = list(range(n))
    triangles = []
    while len(remaining) > 3:
        m = len(remaining)
        found = False
        for k in range(m):
            a, b, c = remaining[k - 1], remaining[k], remaining[(k + 1) % m]
            pa, pb, pc = flat[a], flat[b], flat[c]
            cross = (pb[0] - pa[0]) * (pc[1] - pa[1]) - (pb[1] - pa[1]) * (pc[0] - pa[0])
            if cross <= 0:
                continue                                              # reflex or straight corner
            others = [i for i in remaining if i not in (a, b, c)]
            q = flat[others]
            same = (np.all(q == pa, axis=1) | np.all(q == pb, axis=1) | np.all(q == pc, axis=1))
            d1 = (pb[0] - pa[0]) * (q[:, 1] - pa[1]) - (pb[1] - pa[1]) * (q[:, 0] - pa[0])
            d2 = (pc[0] - pb[0]) * (q[:, 1] - pb[1]) - (pc[1] - pb[1]) * (q[:, 0] - pb[0])
            d3 = (pa[0] - pc[0]) * (q[:, 1] - pc[1]) - (pa[1] - pc[1]) * (q[:, 0] - pc[0])
            inside = (d1 >= 0) & (d2 >= 0) & (d3 >= 0) & ~same
            if inside.any():
                continue
            triangles.append((corners[a], corners[b], corners[c]))
            remaining.pop(k)
            found = True
            break
        if not found:
            notes['self-intersecting polygons split as fans'] += 1
            first = remaining[0]
            triangles += [(corners[first], corners[remaining[i]], corners[remaining[i + 1]])
                          for i in range(1, len(remaining) - 1)]
            return triangles
    triangles.append(tuple(corners[i] for i in remaining))
    return triangles


def _assemble(vertices, triangles, polygons, notes, limits):
    """Triangles in file order: `polygons` holds (position in the triangle stream, corner list)."""
    tri = np.frombuffer(triangles, dtype=np.int64).reshape(-1, 3) if len(triangles) else np.zeros((0, 3), np.int64)
    if not polygons:
        return tri
    pieces, start, total = [], 0, len(tri)
    for position, corners in polygons:
        if len(corners) > limits.max_polygon:
            raise ConversionError(f'A polygon has {len(corners):,} corners, above the {limits.max_polygon:,} limit.')
        pieces.append(tri[start:position])
        made = _triangulate(vertices, corners, notes)
        total += len(made)
        if total > limits.max_triangles:
            raise ConversionError(f'The file has more than {limits.max_triangles:,} triangles, above the limit '
                                  'for this run. Raise the triangle limit to try it.')
        if made:
            pieces.append(np.asarray(made, dtype=np.int64).reshape(-1, 3))
        start = position
    pieces.append(tri[start:])
    return np.concatenate(pieces)


def _check_indices(faces, count, where):
    if len(faces) and (faces.min() < 0 or faces.max() >= count):
        raise ConversionError(f'{where}: a triangle refers to a vertex that does not exist.')


# ------------------------------------------------------------------------------------------------- XML

def _parse_xml(chunks, handler, where, *, text=False, namespaces=False):
    """Stream XML through expat into a handler. A DOCTYPE or entity declaration is refused."""
    parser = expat.ParserCreate(namespace_separator='}')
    parser.buffer_text = True

    def refuse(*_):
        raise ConversionError(f'{where} declares a DOCTYPE or entities, which a mesh file never needs; refused.')

    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.UnparsedEntityDeclHandler = refuse
    parser.ExternalEntityRefHandler = refuse
    parser.StartElementHandler = handler.start
    parser.EndElementHandler = handler.end
    if text:
        parser.CharacterDataHandler = handler.data
    if namespaces:
        parser.StartNamespaceDeclHandler = handler.namespace
    try:
        for chunk in chunks:
            parser.Parse(chunk, False)
        parser.Parse(b'', True)
    except expat.ExpatError as exc:
        raise ConversionError(f'{where} is not well-formed XML ({expat.ErrorString(exc.code)}, line {exc.lineno}).') \
            from None


def _local(name):
    return name.rpartition('}')[2]


def _namespace(name):
    return name.rpartition('}')[0]


class _Archive:
    """A ZIP read in memory: entries looked up by name, each read under the caps."""

    def __init__(self, path, what, limits):
        self.what, self.limits, self.read_bytes = what, limits, 0
        try:
            self.zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError, ValueError, EOFError) as exc:
            raise ConversionError(f'The {what} file is not a readable ZIP archive ({exc}).') from None
        infos = self.zip.infolist()
        if len(infos) > limits.max_entries:
            self.zip.close()
            raise ConversionError(f'The {what} archive has {len(infos):,} entries, above the limit.')
        self.by_name, self.by_lower = {}, {}
        for info in infos:
            name = info.filename.replace('\\', '/').lstrip('/')
            self.by_name.setdefault(name, info)
            self.by_lower.setdefault(name.lower(), info)

    def close(self):
        self.zip.close()

    def names(self):
        return list(self.by_name)

    def find(self, name):
        """The entry for a part name ('/3D/3dmodel.model' or '3D/3dmodel.model'), else None."""
        name = name.lstrip('/')
        for candidate in (name, unquote(name)):
            info = self.by_name.get(candidate) or self.by_lower.get(candidate.lower())
            if info is not None:
                return info
        return None

    def chunks(self, info):
        if info.flag_bits & 0x1:
            raise ConversionError(f'The {self.what} entry {_shown(info.filename)} is encrypted.')
        if info.file_size > self.limits.max_entry_bytes:
            raise ConversionError(f'The {self.what} entry {_shown(info.filename)} unpacks to {info.file_size:,} '
                                  f'bytes, above the {self.limits.max_entry_bytes:,} byte limit.')
        try:
            with self.zip.open(info) as stream:
                while True:
                    chunk = stream.read(1 << 20)
                    if not chunk:
                        return
                    self.read_bytes += len(chunk)
                    if self.read_bytes > self.limits.max_archive_bytes:
                        raise ConversionError(f'The {self.what} archive unpacks to more than '
                                              f'{self.limits.max_archive_bytes:,} bytes.')
                    yield chunk
        except (zipfile.BadZipFile, NotImplementedError, OSError, EOFError, RuntimeError) as exc:
            raise ConversionError(f'The {self.what} entry {_shown(info.filename)} cannot be read ({exc}).') from None


def _part_name(target, base='/'):
    """An OPC part name from a relationship or path target, resolved against the folder of `base`."""
    target = target.strip()
    if not target or '://' in target or target.startswith('\\\\') or ':' in target.split('/')[0]:
        raise ConversionError(f'The 3MF refers to {_shown(target)}, which is not a part of the package.')
    if not target.startswith('/'):
        target = posixpath.join(posixpath.dirname(base) or '/', target)
    name = posixpath.normpath(target)
    if name.startswith('//'):
        name = '/' + name.lstrip('/')
    if name in ('/', '/..') or name.startswith('/../'):
        raise ConversionError(f'The 3MF refers to {_shown(target)}, outside the package.')
    return name


# ---------------------------------------------------------------------------------------------------- 3MF

_CORE_NS = 'http://schemas.microsoft.com/3dmanufacturing/core/2015/02'
_PRODUCTION_NS = 'http://schemas.microsoft.com/3dmanufacturing/production/2015/06'
_SLICE_NS = 'http://schemas.microsoft.com/3dmanufacturing/slice/2015/07'
_BEAM_NS = 'http://schemas.microsoft.com/3dmanufacturing/beamlattice/2017/02'
_RELATIONSHIPS_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'
_MODEL_RELATIONSHIP = 'http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel'
_KNOWN_REQUIRED = {        # required extensions this reader handles or can do without
    _PRODUCTION_NS: 'production', _SLICE_NS: 'slices', _BEAM_NS: 'beam lattices',
    'http://schemas.microsoft.com/3dmanufacturing/material/2015/02': 'materials',
    'http://schemas.microsoft.com/3dmanufacturing/trianglesets/2021/07': 'triangle sets',
}
_3MF_UNITS = {'micron': 0.001, 'millimeter': 1.0, 'centimeter': 10.0, 'inch': 25.4, 'foot': 304.8,
              'meter': 1000.0}
_PARTS = frozenset({'modelpart', 'normal_part'})            # slicer volume types that are the part itself
_MODIFIERS = {'parametermodifier': 'modifier', 'modifier_part': 'modifier',
              'negativevolume': 'negative volume', 'negative_part': 'negative volume',
              'supportblocker': 'support blocker', 'support_blocker': 'support blocker',
              'supportenforcer': 'support enforcer', 'support_enforcer': 'support enforcer'}
_CURA_MODIFIERS = {'cura:infill_mesh': 'infill mesh (Cura)', 'cura:cutting_mesh': 'cutting mesh (Cura)',
                   'cura:support_mesh': 'support mesh (Cura)', 'cura:anti_overhang_mesh': 'support blocker (Cura)'}
_DROPPED_TYPES = {'support': 'support', 'solidsupport': 'solid support', 'surface': 'open surface',
                  'other': 'non-printing ("other")'}


@dataclass
class _Object3mf:
    id: int
    type: str
    name: str
    coords: array = field(default_factory=lambda: array('d'))
    tris: array = field(default_factory=lambda: array('q'))
    digits: _Digits = field(default_factory=_Digits)
    components: list = field(default_factory=list)      # (objectid, part name or None, matrix or None, flags)
    has_mesh: bool = False
    beams: bool = False
    slices: str | None = None
    lowres: bool = False
    cura: str | None = None                             # the Cura setting that makes it a modifier


def _matrix(text, where):
    """A 3MF transform as a 4x4 row-vector matrix (p' = [p 1] @ M), or None for the identity."""
    parts = text.split()
    if len(parts) != 12:
        raise ConversionError(f'{where}: a transform needs 12 numbers, not {len(parts)}.')
    values = [_float(part, _Digits(), where) for part in parts]
    if not all(math.isfinite(value) for value in values):
        raise ConversionError(f'{where}: a transform holds a non-finite number.')
    matrix = np.eye(4)
    matrix[:, :3] = np.asarray(values).reshape(4, 3)
    if np.array_equal(matrix, np.eye(4)):
        return None
    if abs(np.linalg.det(matrix[:3, :3])) < 1e-12:
        raise ConversionError(f'{where}: a transform flattens the object (its determinant is zero).')
    return matrix


class _ModelHandler:
    """One 3MF model part (3D/3dmodel.model, or another part reached through p:path)."""

    VERTEX, TRIANGLE = _CORE_NS + '}vertex', _CORE_NS + '}triangle'

    def __init__(self, name, limits, counts):
        self.name, self.limits, self.counts = name, limits, counts
        self.unit, self.required, self.prefixes = 'millimeter', [], {}
        self.objects, self.items, self.metadata = {}, [], {}
        self.notes = Counter()
        self.current = None
        self.where = name.lstrip('/')
        self.in_vertices = self.in_triangles = self.in_components = self.in_build = False
        self.meta_name, self.meta_owner, self.meta_text = None, None, []
        self.depth = 0
        self.model_seen = False

    def namespace(self, prefix, uri):
        self.prefixes.setdefault(prefix or '', uri)

    def start(self, name, attrs):
        if name == self.VERTEX or name == 'vertex':
            if self.in_vertices:
                obj = self.current
                if len(obj.coords) >= 3 * self.limits.max_vertices:
                    raise ConversionError(f'The 3MF has more than {self.limits.max_vertices:,} vertices in one object.')
                try:
                    x, y, z = attrs['x'], attrs['y'], attrs['z']
                except KeyError:
                    raise ConversionError(f'{self.where}: a vertex lacks a coordinate.') from None
                digits, where = obj.digits, self.where
                obj.coords.append(_float(x, digits, where))
                obj.coords.append(_float(y, digits, where))
                obj.coords.append(_float(z, digits, where))
            return
        if name == self.TRIANGLE or name == 'triangle':
            if self.in_triangles:
                self.counts['triangles'] += 1
                if self.counts['triangles'] > self.limits.max_triangles:
                    raise ConversionError(f'The 3MF has more than {self.limits.max_triangles:,} triangles, above '
                                          'the limit for this run. Raise the triangle limit to try it.')
                try:
                    v1, v2, v3 = attrs['v1'], attrs['v2'], attrs['v3']
                except KeyError:
                    raise ConversionError(f'{self.where}: a triangle lacks a vertex index.') from None
                tris = self.current.tris
                tris.append(_index(v1, self.where))
                tris.append(_index(v2, self.where))
                tris.append(_index(v3, self.where))
                if len(attrs) > 3:
                    self.notes['colour, material or paint data ignored'] += 1
            return
        self.depth += 1
        if self.depth > 64:
            raise ConversionError(f'{self.where}: elements nest too deeply.')
        uri, local = _namespace(name), _local(name)
        if self.meta_name is not None:
            return
        if uri not in (_CORE_NS, ''):
            if self.current is not None:
                if uri == _BEAM_NS and local == 'beamlattice':
                    self.current.beams = True
                elif local in ('displacementmesh', 'volumedata', 'levelset', 'booleanshape'):
                    self.notes[f'{local} (an extension this reader does not handle)'] += 1
            return
        if local == 'model':
            if self.model_seen:
                raise ConversionError(f'{self.where}: more than one model element.')
            self.model_seen = True
            self.unit = attrs.get('unit', 'millimeter').strip() or 'millimeter'
            self.required = attrs.get('requiredextensions', '').split()
        elif local == 'object':
            ident = _index(attrs.get('id', ''), self.where)
            if ident in self.objects:
                raise ConversionError(f'{self.where}: two objects share the id {ident}.')
            self.current = _Object3mf(ident, attrs.get('type', 'model').strip() or 'model',
                                      _clean_name(attrs.get('name', '')))
            self.current.slices = attrs.get(_SLICE_NS + '}slicestackid')
            self.current.lowres = attrs.get(_SLICE_NS + '}meshresolution', 'fullres').strip() == 'lowres'
            if 'pid' in attrs or 'pindex' in attrs:
                self.notes['colour, material or paint data ignored'] += 1
            self.objects[ident] = self.current
        elif local == 'mesh' and self.current is not None:
            self.current.has_mesh = True
        elif local == 'vertices' and self.current is not None:
            self.in_vertices = True
        elif local == 'triangles' and self.current is not None:
            self.in_triangles = True
        elif local == 'components' and self.current is not None:
            self.in_components = True
        elif local == 'component' and self.in_components:
            path = attrs.get(_PRODUCTION_NS + '}path')
            self.current.components.append((_index(attrs.get('objectid', ''), self.where),
                                            _part_name(path, self.name) if path else None,
                                            _matrix(attrs['transform'], self.where) if 'transform' in attrs else None))
        elif local == 'build':
            self.in_build = True
        elif local == 'item' and self.in_build:
            path = attrs.get(_PRODUCTION_NS + '}path')
            self.items.append((_index(attrs.get('objectid', ''), self.where),
                               _part_name(path, self.name) if path else None,
                               _matrix(attrs['transform'], self.where) if 'transform' in attrs else None))
        elif local == 'metadata':
            self.meta_name = attrs.get('name', '').strip()
            self.meta_owner = self.current if self.current is not None else self
            self.meta_text = []
            self.meta_depth = self.depth
        elif local in ('colorgroup', 'texture2dgroup', 'basematerials', 'compositematerials', 'multiproperties'):
            self.notes['colour, material or paint data ignored'] += 1

    def end(self, name):
        if name == self.VERTEX or name == 'vertex' or name == self.TRIANGLE or name == 'triangle':
            return
        if self.meta_name is not None and self.depth == self.meta_depth:
            text = ''.join(self.meta_text).strip()
            owner = self.meta_owner
            if isinstance(owner, _Object3mf):
                key = self.meta_name.lower()
                if key in _CURA_MODIFIERS and text.lower() in ('true', '1', 'yes'):
                    owner.cura = _CURA_MODIFIERS[key]
            elif self.meta_name and len(self.metadata) < 50:
                self.metadata[self.meta_name[:80]] = text[:200]
            self.meta_name = None
        self.depth -= 1
        if _namespace(name) not in (_CORE_NS, ''):
            return
        local = _local(name)
        if local == 'object':
            self.current = None
        elif local == 'vertices':
            self.in_vertices = False
        elif local == 'triangles':
            self.in_triangles = False
        elif local == 'components':
            self.in_components = False
        elif local == 'build':
            self.in_build = False

    def data(self, text):
        if self.meta_name is not None and sum(map(len, self.meta_text)) < 4096:
            self.meta_text.append(text)


class _ConfigHandler:
    """PrusaSlicer's Slic3r_PE_model.config and Bambu Studio / OrcaSlicer's model_settings.config.

    PrusaSlicer:   <object id="N"> <volume firstid="a" lastid="b"> <metadata key="volume_type" value="..."/>
                   (triangles a..b of object N's mesh; older files say key="modifier" value="1")
    Bambu / Orca:  <object id="N"> <part id="P" subtype="normal_part|modifier_part|negative_part|...">
                   (component P of the root object N, its mesh in a 3D/Objects/ part)
    """

    def __init__(self):
        self.ranges, self.parts = {}, {}
        self.object = self.volume = self.part = None
        self.depth = 0

    def start(self, name, attrs):
        self.depth += 1
        if self.depth > 64:
            raise ConversionError('A slicer settings file nests too deeply.')
        local = _local(name)
        if local == 'object' and self.depth == 2:
            try:
                self.object = int(attrs.get('id', '').strip())
            except ValueError:
                self.object = None
        elif local == 'volume' and self.object is not None:
            try:
                first, last = int(attrs.get('firstid', '')), int(attrs.get('lastid', ''))
            except ValueError:
                first = last = None
            self.volume = {'first': first, 'last': last, 'type': None, 'modifier': False, 'name': ''}
        elif local == 'part' and self.object is not None:
            try:
                ident = int(attrs.get('id', '').strip())
            except ValueError:
                ident = None
            self.part = {'id': ident, 'type': attrs.get('subtype', '').strip().lower() or None, 'name': ''}
        elif local == 'metadata':
            key, value = attrs.get('key', ''), attrs.get('value', '')
            target = self.volume if self.volume is not None else self.part
            if target is not None:
                if key == 'volume_type':
                    target['type'] = value.strip().lower()
                elif key == 'modifier':
                    target['modifier'] = value.strip() == '1'
                elif key == 'name':
                    target['name'] = _clean_name(value)

    def end(self, name):
        local = _local(name)
        if local == 'volume' and self.volume is not None:
            volume = self.volume
            kind = volume['type'] or ('parametermodifier' if volume['modifier'] else 'modelpart')
            self.ranges.setdefault(self.object, []).append((volume['first'], volume['last'], kind, volume['name']))
            self.volume = None
        elif local == 'part' and self.part is not None:
            if self.part['id'] is not None:
                self.parts.setdefault(self.object, {})[self.part['id']] = (self.part['type'] or 'normal_part',
                                                                            self.part['name'])
            self.part = None
        elif local == 'object' and self.depth == 2:
            self.object = None
        self.depth -= 1


class _RelsHandler:
    def __init__(self):
        self.targets = []

    def start(self, name, attrs):
        if _local(name) == 'Relationship' and attrs.get('Type', '').strip() == _MODEL_RELATIONSHIP:
            self.targets.append(attrs.get('Target', ''))

    def end(self, name):
        pass


def _clean_name(text):
    return ''.join(ch if ch.isprintable() else ' ' for ch in str(text)[:120]).strip()


def _read_3mf(path, kind, limits):
    archive = _Archive(path, '3MF', limits)
    try:
        return _read_3mf_archive(archive, limits)
    finally:
        archive.close()


def _read_3mf_archive(archive, limits):
    warnings, notes = [], Counter()
    rels = archive.find('_rels/.rels')
    root = None
    if rels is not None:
        handler = _RelsHandler()
        _parse_xml(archive.chunks(rels), handler, 'The 3MF relationships (_rels/.rels)')
        if len(handler.targets) > 1:
            warnings.append('The package names more than one start model; the first is read.')
        if handler.targets:
            root = _part_name(handler.targets[0])
    if root is None or archive.find(root) is None:
        models = [name for name in archive.names() if name.lower().endswith('.model')]
        fallback = archive.find('3D/3dmodel.model')
        if fallback is not None:
            root = '/' + fallback.filename.replace('\\', '/').lstrip('/')
        elif len(models) == 1:
            root = '/' + models[0]
        else:
            raise ConversionError('The 3MF names no model to read (no 3D model relationship, no 3D/3dmodel.model).')
        warnings.append('The package relationships do not name the model; 3D/3dmodel.model was read.')

    counts = Counter()
    parts = {}

    def load_part(name):
        if name not in parts:
            info = archive.find(name)
            if info is None:
                raise ConversionError(f'The 3MF refers to the model part {_shown(name)}, which is not in the package.')
            if len(parts) >= 10_000:
                raise ConversionError('The 3MF has too many model parts.')
            handler = _ModelHandler(name, limits, counts)
            _parse_xml(archive.chunks(info), handler, f'The 3MF part {_shown(name.lstrip("/"))}',
                       text=True, namespaces=True)
            if not handler.model_seen:
                raise ConversionError(f'The 3MF part {_shown(name)} holds no model element.')
            parts[name] = handler
        return parts[name]

    model = load_part(root)
    unit = model.unit
    if unit not in _3MF_UNITS:
        raise ConversionError(f'The 3MF states the unit {_shown(unit)}, which is not a 3MF unit.')
    for prefix in model.required:
        uri = model.prefixes.get(prefix)
        if uri is None:
            raise ConversionError(f'The 3MF requires the extension {_shown(prefix)} without declaring it.')
        if uri not in _KNOWN_REQUIRED:
            raise ConversionError(f'The 3MF requires the extension {_shown(uri, 120)}, which this reader cannot read.')

    config = _ConfigHandler()
    config_names = []
    for config_name in ('Metadata/Slic3r_PE_model.config', 'Metadata/model_settings.config'):
        info = archive.find(config_name)
        if info is not None:
            try:
                _parse_xml(archive.chunks(info), config, config_name)
                config_names.append(config_name)
            except ConversionError as exc:
                warnings.append(f'{config_name} could not be read ({exc}); slicer modifiers, if any, were kept.')

    if not model.items:
        raise ConversionError('The 3MF build is empty: it places no object.')

    dropped, instances = [], []
    seen_objects = {}

    def note_drop(obj, why, triangles):
        dropped.append({'name': obj.name, 'object': obj.id, 'why': why, 'triangles': int(triangles)})

    def walk(part, ident, matrix, depth, trail):
        if depth > limits.max_depth:
            raise ConversionError('The 3MF nests components too deeply.')
        key = (part.name, ident)
        if key in trail:
            raise ConversionError('The 3MF components refer to themselves in a loop.')
        obj = part.objects.get(ident)
        if obj is None:
            raise ConversionError(f'The 3MF refers to object {ident}, which {_shown(part.name)} does not hold.')
        if obj.has_mesh and obj.components:
            raise ConversionError(f'The 3MF object {ident} holds both a mesh and components.')
        if obj.cura:
            note_drop(obj, obj.cura, len(obj.tris) // 3)
            return
        if obj.components:
            settings = config.parts.get(ident, {}) if part is model else {}
            for child, child_path, child_matrix in obj.components:
                kind = settings.get(child)
                if kind is not None and kind[0] not in _PARTS:
                    label = _MODIFIERS.get(kind[0])
                    if label is None:
                        warnings.append(f'Slicer part type {_shown(kind[0])} not recognised: kept as part.')
                    else:
                        child_object = load_part(child_path).objects.get(child) if child_path else \
                            part.objects.get(child)
                        triangles = len(child_object.tris) // 3 if child_object is not None else 0
                        dropped.append({'name': kind[1], 'object': child, 'why': f'{label} (slicer setting)',
                                        'triangles': int(triangles)})
                        continue
                if child_path is not None and part is not model:
                    notes['components outside the root model refer to other parts (accepted)'] += 1
                target = load_part(child_path) if child_path else part
                walk(target, child, _compose(child_matrix, matrix), depth + 1, trail | {key})
            return
        if obj.type in _DROPPED_TYPES:
            note_drop(obj, f'object type {_DROPPED_TYPES[obj.type]}', len(obj.tris) // 3)
            return
        if obj.type != 'model':
            raise ConversionError(f'The 3MF object {ident} has the unknown type {_shown(obj.type)}.')
        if obj.beams:
            raise ConversionError(f'The 3MF object {_shown(obj.name or ident)} is a beam lattice, which this reader '
                                  'does not turn into triangles.')
        if obj.slices and (obj.lowres or not len(obj.tris)):
            raise ConversionError(f'The 3MF object {_shown(obj.name or ident)} is described by slices; its mesh is '
                                  'missing or only a low-resolution stand-in.')
        if not len(obj.tris):
            notes['objects without triangles skipped'] += 1
            return
        instances.append((part, obj, matrix))
        seen_objects[(part.name, ident)] = obj

    for ident, path_name, matrix in model.items:
        walk(load_part(path_name) if path_name else model, ident, matrix, 0, frozenset())

    for name, part in parts.items():
        if part.unit != unit:
            warnings.append(f'The model part {_shown(name)} states the unit {_shown(part.unit)}; '
                            f'the root model\'s {unit} was used for all parts.')
        notes.update(part.notes)

    kept_masks = {}
    for (part_name, ident), obj in seen_objects.items():
        ranges = config.ranges.get(ident) if parts[part_name] is model else None
        if not ranges:
            continue
        count = len(obj.tris) // 3
        valid = all(first is not None and last is not None and 0 <= first <= last < count
                    for first, last, _, _ in ranges)
        if not valid:
            warnings.append(f'The slicer volumes of object {_shown(obj.name or ident)} do not fit its mesh; '
                            'modifiers, if any, were kept.')
            continue
        mask = np.ones(count, dtype=bool)
        for first, last, kind, name in ranges:
            if kind in _PARTS:
                continue
            label = _MODIFIERS.get(kind)
            if label is None:
                warnings.append(f'Slicer volume type {_shown(kind)} not recognised: kept as part.')
                continue
            mask[first:last + 1] = False
            dropped.append({'name': name or obj.name, 'object': ident, 'why': f'{label} (slicer setting)',
                            'triangles': last - first + 1})
        kept_masks[(part_name, ident)] = mask

    total = 0
    vertices, faces, offset, mirrored = [], [], 0, 0
    bodies = Counter()
    for part, obj, matrix in instances:
        tris = np.frombuffer(obj.tris, dtype=np.int64).reshape(-1, 3)
        mask = kept_masks.get((part.name, obj.id))
        if mask is not None:
            tris = tris[mask]
        if not len(tris):
            continue
        points = np.frombuffer(obj.coords, dtype=np.float64).reshape(-1, 3)
        _check_indices(tris, len(points), f'3MF object {_shown(obj.name or obj.id)}')
        total += len(tris)
        if total > limits.max_triangles:
            raise ConversionError(f'The 3MF places more than {limits.max_triangles:,} triangles, above the limit '
                                  'for this run. Raise the triangle limit to try it.')
        if matrix is not None:
            points = points @ matrix[:3, :3] + matrix[3, :3]
            if np.linalg.det(matrix[:3, :3]) < 0:
                tris = tris[:, ::-1]
                mirrored += 1
        vertices.append(points)
        faces.append(tris + offset)
        offset += len(points)
        bodies[(part.name, obj.id)] += 1
    if not faces:
        raise ConversionError('The 3MF places no printable triangles (every object was a modifier, support or empty).')

    digits = _Digits()
    for obj in seen_objects.values():
        digits.extend(obj.digits)
    vertices = np.concatenate(vertices)
    faces = np.concatenate(faces)
    scale = _3MF_UNITS[unit]
    largest = float(np.abs(vertices).max()) * scale if len(vertices) else 0.0
    objects = []
    for (part_name, ident), obj in list(seen_objects.items())[:100]:
        objects.append({'name': obj.name, 'object': ident, 'triangles': len(obj.tris) // 3,
                        'placed': bodies[(part_name, ident)]})
    facts = {
        'units': {'from': 'file', 'name': unit, 'to_mm': scale},
        'producer': model.metadata.get('Application') or model.metadata.get('application'),
        'model_parts': sorted(name.lstrip('/')[:120] for name in parts)[:20],
        'slicer_settings': config_names,
        'build_items': len(model.items),
        'placed_objects': int(sum(bodies.values())),
        'objects': objects,
        'dropped': dropped[:100],
        'precision': _text_precision(digits, scale, largest),
    }
    if mirrored:
        notes['mirrored placements (winding reversed to keep the outside out)'] += mirrored
    if notes:
        facts['ignored'] = {key: int(value) for key, value in sorted(notes.items())}
    if warnings:
        facts['warnings'] = warnings[:50]
    return Soup(vertices, faces, scale, facts)


def _compose(inner, outer):
    if inner is None:
        return outer
    if outer is None:
        return inner
    return inner @ outer


# ---------------------------------------------------------------------------------------------------- OBJ

_OBJ_FREEFORM = {b'cstype', b'curv', b'curv2', b'surf', b'parm', b'trim', b'hole', b'scrv', b'sp', b'end', b'con',
                 b'bmat', b'step', b'deg', b'ctech', b'stech'}
_OBJ_IGNORED = {b'vt', b'vn', b'vp', b's', b'usemtl', b'mtllib', b'maplib', b'usemap', b'lod', b'shadow_obj',
                b'trace_obj', b'bevel', b'c_interp', b'd_interp', b'mg', b'call', b'csh'}


def _lines(stream, limits, what):
    """Lines of a text file, a trailing backslash joining a line to the next; each line capped in length."""
    pending = b''
    while True:
        line = stream.readline(limits.max_line_bytes + 1)
        if not line:
            if pending:
                yield pending
            return
        if len(line) > limits.max_line_bytes:
            raise ConversionError(f'The {what} file has a line longer than {limits.max_line_bytes:,} bytes.')
        line = line.rstrip(b'\r\n')
        if line.endswith(b'\\'):
            pending += line[:-1] + b' '
            if len(pending) > limits.max_line_bytes:
                raise ConversionError(f'The {what} file has a line longer than {limits.max_line_bytes:,} bytes.')
            continue
        yield pending + line
        pending = b''


def _read_obj(path, kind, limits):
    coords, triangles, polygons = array('d'), array('q'), []
    digits, notes, groups = _Digits(), Counter(), Counter()
    count = 0
    group = None
    where = 'OBJ'
    with path.open('rb') as stream:
        for number, line in enumerate(_lines(stream, limits, 'OBJ'), 1):
            if b'#' in line:
                line = line.split(b'#', 1)[0]
            parts = line.split()
            if not parts:
                continue
            key = parts[0]
            if key == b'v':
                if len(parts) < 4:
                    raise ConversionError(f'OBJ line {number}: a vertex needs three coordinates.')
                if count >= limits.max_vertices:
                    raise ConversionError(f'The OBJ has more than {limits.max_vertices:,} vertices.')
                coords.append(_float(parts[1], digits, f'OBJ line {number}'))
                coords.append(_float(parts[2], digits, f'OBJ line {number}'))
                coords.append(_float(parts[3], digits, f'OBJ line {number}'))
                count += 1
                if len(parts) >= 7:
                    notes['vertex colours ignored'] += 1
            elif key == b'f' or key == b'fo':
                corners = []
                for token in parts[1:]:
                    head = token.split(b'/', 1)[0]
                    try:
                        value = int(head)
                    except ValueError:
                        raise ConversionError(f'OBJ line {number}: {_shown(token)} is not a vertex reference.') \
                            from None
                    if not head.lstrip(b'+-').isdigit():
                        raise ConversionError(f'OBJ line {number}: {_shown(token)} is not a vertex reference.')
                    if value > 0:
                        corners.append(value - 1)
                    elif value < 0:
                        if -value > count:
                            raise ConversionError(f'OBJ line {number}: the face refers back past the first vertex.')
                        corners.append(count + value)
                    else:
                        raise ConversionError(f'OBJ line {number}: vertex index 0 does not exist (OBJ counts from 1).')
                if len(corners) < 3:
                    notes['faces with fewer than three corners skipped'] += 1
                    continue
                if group is not None:
                    groups[group] += 1
                if len(corners) == 3:
                    triangles.extend(corners)
                    if len(triangles) > 3 * limits.max_triangles:
                        raise ConversionError(f'The OBJ has more than {limits.max_triangles:,} triangles, above '
                                              'the limit for this run. Raise the triangle limit to try it.')
                else:
                    if len(corners) > limits.max_polygon:
                        raise ConversionError(f'OBJ line {number}: a polygon has {len(corners):,} corners, above '
                                              f'the {limits.max_polygon:,} limit.')
                    polygons.append((len(triangles) // 3, corners))
                    notes[f'{"quads" if len(corners) == 4 else "polygons of 5 or more corners"} split into triangles'] += 1
            elif key in (b'o', b'g'):
                group = _clean_name(b' '.join(parts[1:]).decode('utf-8', 'replace'))[:60] or None
            elif key in _OBJ_FREEFORM:
                notes['free-form curves and surfaces ignored'] += 1
            elif key in (b'l', b'p'):
                notes['points and lines ignored'] += 1
            elif key in _OBJ_IGNORED:
                if key in (b'mtllib', b'usemtl', b'usemap', b'maplib'):
                    notes['materials ignored (no other file is opened)'] += 1
            else:
                notes['unknown statements ignored'] += 1
    vertices = np.frombuffer(coords, dtype=np.float64).reshape(-1, 3) if count else np.zeros((0, 3))
    for _, corners in polygons:
        if max(corners) >= count:
            raise ConversionError('OBJ: a face refers to a vertex that does not exist.')
    faces = _assemble(vertices, triangles, polygons, notes, limits)
    _check_indices(faces, count, where)
    if not len(faces):
        raise ConversionError('The OBJ holds no faces (only points, lines or free-form geometry).')
    largest = float(np.abs(vertices).max()) if count else 0.0
    facts = {'units': {'from': 'option', 'note': 'OBJ has no units'},
             'precision': _text_precision(digits, None, largest)}
    if groups:
        facts['groups'] = dict(groups.most_common(50))
    if notes:
        facts['ignored'] = {key: int(value) for key, value in sorted(notes.items())}
    return Soup(vertices, faces, None, facts)


# ---------------------------------------------------------------------------------------------------- PLY

_PLY_TYPES = {'char': 'i1', 'int8': 'i1', 'uchar': 'u1', 'uint8': 'u1', 'short': 'i2', 'int16': 'i2',
              'ushort': 'u2', 'uint16': 'u2', 'int': 'i4', 'int32': 'i4', 'uint': 'u4', 'uint32': 'u4',
              'float': 'f4', 'float32': 'f4', 'double': 'f8', 'float64': 'f8'}


def _ply_header(stream, limits):
    first = stream.readline(16)
    if first.rstrip(b'\r\n') != b'ply':
        raise ConversionError('The file does not start with "ply": not a PLY file.')
    fmt, elements, comments = None, [], []
    size = len(first)
    while True:
        line = stream.readline(limits.max_line_bytes + 1)
        size += len(line)
        if not line or size > limits.max_line_bytes:
            raise ConversionError('The PLY header does not end (no end_header line).')
        try:
            words = line.decode('ascii').split()
        except UnicodeDecodeError:
            raise ConversionError('The PLY header holds characters that are not ASCII.') from None
        if not words:
            continue
        if words[0] == 'end_header':
            break
        if words[0] in ('comment', 'obj_info'):
            if len(comments) < 20:
                comments.append(_clean_name(' '.join(words[1:]))[:100])
            continue
        if words[0] == 'format':
            if len(words) != 3 or words[1] not in ('ascii', 'binary_little_endian', 'binary_big_endian'):
                raise ConversionError(f'The PLY format {_shown(" ".join(words[1:]))} is not known.')
            fmt = words[1]
        elif words[0] == 'element':
            if len(words) != 3 or not words[2].isdigit():
                raise ConversionError('A PLY element line is malformed.')
            elements.append({'name': words[1], 'count': int(words[2]), 'properties': []})
        elif words[0] == 'property':
            if not elements:
                raise ConversionError('A PLY property comes before any element.')
            if len(words) == 5 and words[1] == 'list':
                if words[2] not in _PLY_TYPES or words[3] not in _PLY_TYPES:
                    raise ConversionError('A PLY list property has an unknown type.')
                elements[-1]['properties'].append((words[4], _PLY_TYPES[words[2]], _PLY_TYPES[words[3]]))
            elif len(words) == 3 and words[1] in _PLY_TYPES:
                elements[-1]['properties'].append((words[2], _PLY_TYPES[words[1]], None))
            else:
                raise ConversionError(f'The PLY property {_shown(" ".join(words[1:]))} is malformed.')
        else:
            raise ConversionError(f'The PLY header line {_shown(words[0])} is not known.')
    if fmt is None:
        raise ConversionError('The PLY header names no format.')
    return fmt, elements, comments


def _read_ply(path, kind, limits):
    with path.open('rb') as stream:
        fmt, elements, comments = _ply_header(stream, limits)
        body = stream.read()
    vertex = next((e for e in elements if e['name'] == 'vertex'), None)
    face = next((e for e in elements if e['name'] == 'face'), None)
    if vertex is None:
        raise ConversionError('The PLY has no vertex element.')
    if face is None or face['count'] == 0:
        if any(e['name'] == 'tristrips' for e in elements):
            raise ConversionError('The PLY stores triangle strips, which this reader does not read.')
        raise ConversionError('The PLY has no faces: it is a point cloud, which needs surface reconstruction first.')
    names = [p[0] for p in vertex['properties']]
    if not all(axis in names for axis in 'xyz'):
        raise ConversionError('The PLY vertices lack x, y or z.')
    if vertex['count'] > limits.max_vertices:
        raise ConversionError(f'The PLY has {vertex["count"]:,} vertices, above the limit.')
    if face['count'] > limits.max_triangles:
        raise ConversionError(f'The PLY has {face["count"]:,} faces, above the {limits.max_triangles:,} limit for '
                              'this run. Raise the triangle limit to try it.')
    lists = [p for p in face['properties'] if p[2] is not None]
    index_list = next((p for p in lists if p[0] in ('vertex_indices', 'vertex_index')), None)
    if index_list is None:
        raise ConversionError('The PLY faces have no vertex_indices list.')
    notes, digits = Counter(), _Digits()
    if fmt == 'ascii':
        vertices, polygons, coordinate_type = _ply_ascii(body, elements, vertex, face, index_list, digits, notes)
    else:
        order = '<' if fmt == 'binary_little_endian' else '>'
        vertices, polygons, coordinate_type = _ply_binary(body, order, elements, vertex, face, index_list, notes)
    count = len(vertices)
    if isinstance(polygons, np.ndarray) and polygons.ndim == 2 and polygons.shape[1] == 3:
        faces = polygons.astype(np.int64)                         # every face a triangle, read in one go
    else:
        triangles, longer = array('q'), []
        for corners in polygons:
            if len(corners) == 3:
                triangles.extend(int(c) for c in corners)
            elif len(corners) > 3:
                longer.append((len(triangles) // 3, [int(c) for c in corners]))
            else:
                notes['faces with fewer than three corners skipped'] += 1
        if longer:
            notes['polygons split into triangles'] += len(longer)
            for _, corners in longer:
                if max(corners) >= count or min(corners) < 0:
                    raise ConversionError('PLY: a face refers to a vertex that does not exist.')
        faces = _assemble(vertices, triangles, longer, notes, limits)
    _check_indices(faces, count, 'PLY')
    largest = float(np.abs(vertices).max()) if count else 0.0
    precision = _text_precision(digits, None, largest) if fmt == 'ascii' else \
        _binary_precision(coordinate_type, None, largest)
    facts = {'units': {'from': 'option', 'note': 'PLY has no units'}, 'ply_format': fmt,
             'precision': precision}
    others = sorted({p[0] for p in vertex['properties']} - set('xyz'))
    if others:
        notes[f'vertex properties ignored: {", ".join(others[:8])}'] += 1
    extra = [e['name'] for e in elements if e is not vertex and e is not face]
    if extra:
        notes[f'elements ignored: {", ".join(name[:20] for name in extra[:8])}'] += 1
    if comments:
        facts['comments'] = comments
    if notes:
        facts['ignored'] = {key: int(value) for key, value in sorted(notes.items())}
    return Soup(vertices, faces, None, facts)


def _ply_ascii(body, elements, vertex, face, index_list, digits, notes):
    tokens = iter(body.split())
    vertices, polygons = None, []

    def take(where):
        try:
            return next(tokens)
        except StopIteration:
            raise ConversionError(f'The PLY ends inside {where}.') from None

    for element in elements:
        if element is vertex:
            order = [p[0] for p in element['properties']]
            xyz = [order.index(axis) for axis in 'xyz']
            values = np.empty((element['count'], 3))
            for row in range(element['count']):
                record = []
                for name, kind, item in element['properties']:
                    if item is None:
                        record.append(take('the vertices'))
                    else:
                        record.extend(take('the vertices') for _ in range(_ply_count(take('the vertices'))))
                for column, position in enumerate(xyz):
                    values[row, column] = _float(record[position], digits, 'PLY vertex')
            vertices = values
        else:
            for row in range(element['count']):
                for name, kind, item in element['properties']:
                    if item is None:
                        take(f'the {element["name"]} element')
                        continue
                    n = _ply_count(take(f'the {element["name"]} element'))
                    items = [take(f'the {element["name"]} element') for _ in range(n)]
                    if element is face and name == index_list[0]:
                        polygons.append([_ply_int(token) for token in items])
    return vertices, polygons, 'f8'


def _ply_count(token):
    try:
        value = int(token)
    except ValueError:
        raise ConversionError(f'PLY: {_shown(token)} is not a list length.') from None
    if value < 0 or value > 1_000_000:
        raise ConversionError(f'PLY: a list of {value:,} items is out of range.')
    return value


def _ply_int(token):
    try:
        return int(token)
    except ValueError:
        raise ConversionError(f'PLY: {_shown(token)} is not a vertex index.') from None


def _ply_binary(body, order, elements, vertex, face, index_list, notes):
    offset, vertices, polygons, coordinate_type = 0, None, [], 'f4'
    for element in elements:
        props = element['properties']
        count = element['count']
        if all(item is None for _, _, item in props):
            dtype = np.dtype([(f'p{i}', order + kind) for i, (_, kind, _) in enumerate(props)])
            need = dtype.itemsize * count
            if offset + need > len(body):
                raise ConversionError(f'The PLY ends inside its {element["name"]} element.')
            table = np.frombuffer(body, dtype=dtype, count=count, offset=offset)
            offset += need
            if element is vertex:
                names = [p[0] for p in props]
                columns = [f'p{names.index(axis)}' for axis in 'xyz']
                vertices = np.stack([table[column].astype(np.float64) for column in columns], axis=1)
                coordinate_type = props[names.index('x')][1]
            continue
        offset, records = _ply_records(body, offset, order, props, count, element['name'])
        if element is face:
            position = [p[0] for p in props].index(index_list[0])
            polygons = records[position]
        if element is vertex:
            raise ConversionError('The PLY vertices hold list properties, which this reader does not read.')
    if vertices is None:
        raise ConversionError('The PLY vertex element could not be read.')
    if offset < len(body):
        notes['bytes after the last element ignored'] += 1
    return vertices, polygons, coordinate_type


def _ply_records(body, offset, order, props, count, name):
    """Records of an element with list properties: columns as lists (lists as arrays). Fast when every list in
    the element has the length of the first record's (the usual all-triangles case)."""
    def size(kind):
        return np.dtype(kind).itemsize

    lengths, cursor = [], offset
    for _, kind, item in props:                                    # the first record decides the guess
        if item is None:
            cursor += size(kind)
            lengths.append(None)
        else:
            if cursor + size(kind) > len(body):
                raise ConversionError(f'The PLY ends inside its {name} element.')
            n = int(np.frombuffer(body, dtype=order + kind, count=1, offset=cursor)[0])
            if n < 0 or n > 1_000_000:
                raise ConversionError(f'The PLY {name} element has a list of {n:,} items.')
            lengths.append(n)
            cursor += size(kind) + n * size(item)
    fields = []
    for i, ((_, kind, item), n) in enumerate(zip(props, lengths)):
        if item is None:
            fields.append((f'p{i}', order + kind))
        else:
            fields.append((f'n{i}', order + kind))
            if n:
                fields.append((f'p{i}', order + item, (n,)))
    dtype = np.dtype(fields)
    if count and offset + dtype.itemsize * count <= len(body):
        table = np.frombuffer(body, dtype=dtype, count=count, offset=offset)
        uniform = all(n is None or np.all(table[f'n{i}'] == n) for i, n in enumerate(lengths))
        if uniform:
            columns = []
            for i, n in enumerate(lengths):
                if n is None:
                    columns.append(table[f'p{i}'])
                else:
                    columns.append(table[f'p{i}'].astype(np.int64) if n else np.zeros((count, 0), np.int64))
            return offset + dtype.itemsize * count, columns
    columns = [[] for _ in props]                                  # mixed lengths: record by record
    for _ in range(count):
        for i, (_, kind, item) in enumerate(props):
            width = size(kind)
            if offset + width > len(body):
                raise ConversionError(f'The PLY ends inside its {name} element.')
            value = np.frombuffer(body, dtype=order + kind, count=1, offset=offset)[0]
            offset += width
            if item is None:
                columns[i].append(value)
                continue
            n = int(value)
            if n < 0 or n > 1_000_000:
                raise ConversionError(f'The PLY {name} element has a list of {n:,} items.')
            need = n * size(item)
            if offset + need > len(body):
                raise ConversionError(f'The PLY ends inside its {name} element.')
            columns[i].append(np.frombuffer(body, dtype=order + item, count=n, offset=offset).astype(np.int64))
            offset += need
    return offset, columns


# ---------------------------------------------------------------------------------------------------- AMF

_AMF_UNITS = {'millimeter': 1.0, 'millimetre': 1.0, 'inch': 25.4, 'feet': 304.8, 'foot': 304.8, 'meter': 1000.0,
              'metre': 1000.0, 'micrometer': 0.001, 'micron': 0.001}
_AMF_LEAVES = frozenset({'x', 'y', 'z', 'v1', 'v2', 'v3', 'deltax', 'deltay', 'deltaz', 'rx', 'ry', 'rz', 'scale',
                         'scalex', 'scaley', 'scalez', 'mirrorx', 'mirrory', 'mirrorz', 'metadata'})


class _AmfHandler:
    def __init__(self, limits):
        self.limits = limits
        self.unit, self.objects, self.constellations = 'millimeter', {}, {}
        self.object = self.volume = self.instance = self.constellation = None
        self.vertex, self.triangle, self.text, self.leaf, self.meta = None, None, [], None, None
        self.digits, self.notes = _Digits(), Counter()
        self.triangles = 0
        self.depth = 0
        self.seen_root = False
        self.in_coordinates = False

    def start(self, name, attrs):
        self.depth += 1
        if self.depth > 64:
            raise ConversionError('The AMF nests elements too deeply.')
        local = _local(name)
        if local in _AMF_LEAVES:
            self.leaf, self.text = local, []
            if local == 'metadata':
                self.meta = attrs.get('type', '').strip().lower()
            return
        if local == 'amf':
            self.seen_root = True
            self.unit = (attrs.get('unit') or 'millimeter').strip().lower()
        elif local == 'object':
            ident = attrs.get('id', '').strip()
            if ident in self.objects or ident in self.constellations:
                raise ConversionError(f'The AMF has two objects with the id {_shown(ident)}.')
            self.object = {'id': ident, 'name': '', 'coords': array('d'), 'volumes': []}
            self.objects[ident] = self.object
        elif local == 'vertex' and self.object is not None:
            self.vertex = {}
        elif local == 'coordinates' and self.vertex is not None:
            self.in_coordinates = True
        elif local == 'volume' and self.object is not None:
            self.volume = {'tris': array('q'), 'meta': {}}
            self.object['volumes'].append(self.volume)
        elif local == 'triangle' and self.volume is not None:
            self.triangle = {}
        elif local == 'constellation':
            ident = attrs.get('id', '').strip()
            if ident in self.objects or ident in self.constellations:
                raise ConversionError(f'The AMF has two objects with the id {_shown(ident)}.')
            self.constellation = []
            self.constellations[ident] = self.constellation
        elif local == 'instance' and self.constellation is not None:
            self.instance = {'objectid': attrs.get('objectid', '').strip()}
        elif local in ('edge', 'normal'):
            self.notes['curved-triangle data ignored (flat triangles used)'] += 1
        elif local in ('material', 'color', 'texture', 'texmap', 'composite'):
            self.notes['materials, colours and textures ignored'] += 1

    def data(self, text):
        if self.leaf is not None and sum(map(len, self.text)) < 4096:
            self.text.append(text)

    def end(self, name):
        local = _local(name)
        self.depth -= 1
        if local in _AMF_LEAVES and self.leaf == local:
            text = ''.join(self.text).strip()
            self.leaf = None
            if local in ('x', 'y', 'z') and self.vertex is not None and self.in_coordinates:
                self.vertex[local] = _float(text, self.digits, 'AMF vertex')
            elif local in ('v1', 'v2', 'v3') and self.triangle is not None:
                self.triangle[local] = _index(text, 'AMF triangle')
            elif self.instance is not None and local != 'metadata':
                self.instance[local] = _float(text, _Digits(), 'AMF instance')
            elif local == 'metadata':
                if self.volume is not None:
                    self.volume['meta'][self.meta] = text[:200]
                elif self.object is not None and self.meta == 'name':
                    self.object['name'] = _clean_name(text)
            return
        if local == 'coordinates':
            self.in_coordinates = False
        elif local == 'vertex' and self.vertex is not None:
            if len(self.vertex) != 3:
                raise ConversionError('An AMF vertex lacks a coordinate.')
            coords = self.object['coords']
            if len(coords) >= 3 * self.limits.max_vertices:
                raise ConversionError(f'The AMF has more than {self.limits.max_vertices:,} vertices in one object.')
            coords.extend((self.vertex['x'], self.vertex['y'], self.vertex['z']))
            self.vertex = None
        elif local == 'triangle' and self.triangle is not None:
            if len(self.triangle) != 3:
                raise ConversionError('An AMF triangle lacks a vertex index.')
            self.triangles += 1
            if self.triangles > self.limits.max_triangles:
                raise ConversionError(f'The AMF has more than {self.limits.max_triangles:,} triangles, above the '
                                      'limit for this run. Raise the triangle limit to try it.')
            self.volume['tris'].extend((self.triangle['v1'], self.triangle['v2'], self.triangle['v3']))
            self.triangle = None
        elif local == 'volume':
            self.volume = None
        elif local == 'object':
            self.object = None
        elif local == 'instance' and self.instance is not None:
            self.constellation.append(self.instance)
            self.instance = None
        elif local == 'constellation':
            self.constellation = None


def _amf_matrix(instance):
    """An AMF instance placement as a 4x4 row-vector matrix: mirror, scale, rotate x then y then z, translate."""
    def value(key, default=0.0):
        return float(instance.get(key, default))

    ax, ay, az = (math.radians(value(key)) for key in ('rx', 'ry', 'rz'))
    rx = np.array([[1, 0, 0], [0, math.cos(ax), -math.sin(ax)], [0, math.sin(ax), math.cos(ax)]])
    ry = np.array([[math.cos(ay), 0, math.sin(ay)], [0, 1, 0], [-math.sin(ay), 0, math.cos(ay)]])
    rz = np.array([[math.cos(az), -math.sin(az), 0], [math.sin(az), math.cos(az), 0], [0, 0, 1]])
    uniform = value('scale', 1.0)
    scale = np.diag([value('scalex', uniform), value('scaley', uniform), value('scalez', uniform)])
    mirror = np.diag([(-1.0 if value(f'mirror{axis}', 1.0) < 0 else 1.0) for axis in 'xyz'])   # Slic3r: -1 mirrors
    linear = rz @ ry @ rx @ scale @ mirror                       # column-vector form
    matrix = np.eye(4)
    matrix[:3, :3] = linear.T                                    # row-vector form, as for 3MF
    matrix[3, :3] = (value('deltax'), value('deltay'), value('deltaz'))
    if not np.isfinite(matrix).all():
        raise ConversionError('An AMF instance holds a non-finite number.')
    if abs(np.linalg.det(matrix[:3, :3])) < 1e-12:
        raise ConversionError('An AMF instance flattens its object (scale zero).')
    return None if np.array_equal(matrix, np.eye(4)) else matrix


def _read_amf(path, kind, limits):
    with path.open('rb') as stream:
        magic = stream.read(4)
    handler = _AmfHandler(limits)
    if magic == b'PK\x03\x04':
        archive = _Archive(path, 'AMF', limits)
        try:
            entries = [name for name in archive.names() if not name.endswith('/')]
            chosen = [name for name in entries if name.lower().endswith('.amf')] or entries
            if len(chosen) != 1:
                raise ConversionError('The zipped AMF should hold exactly one AMF document.')
            _parse_xml(archive.chunks(archive.find(chosen[0])), handler, 'The AMF document', text=True)
        finally:
            archive.close()
        compressed = True
    else:
        def chunks():
            with path.open('rb') as stream:
                while True:
                    chunk = stream.read(1 << 20)
                    if not chunk:
                        return
                    yield chunk

        _parse_xml(chunks(), handler, 'The AMF document', text=True)
        compressed = False
    if not handler.seen_root:
        raise ConversionError('The file holds no amf element: not an AMF document.')
    if handler.unit not in _AMF_UNITS:
        raise ConversionError(f'The AMF states the unit {_shown(handler.unit)}, which is not an AMF unit.')
    scale = _AMF_UNITS[handler.unit]
    dropped, placements, warnings = [], [], []

    referenced = {instance['objectid'] for members in handler.constellations.values() for instance in members}

    def expand(ident, matrix, depth, trail):
        if depth > limits.max_depth:
            raise ConversionError('The AMF nests constellations too deeply.')
        if ident in trail:
            raise ConversionError('The AMF constellations refer to themselves in a loop.')
        if ident in handler.constellations:
            for instance in handler.constellations[ident]:
                expand(instance['objectid'], _compose(_amf_matrix(instance), matrix), depth + 1, trail | {ident})
        elif ident in handler.objects:
            placements.append((handler.objects[ident], matrix))
        else:
            raise ConversionError(f'An AMF constellation refers to {_shown(ident)}, which does not exist.')

    roots = [ident for ident in handler.constellations if ident not in referenced]
    for ident in roots:
        expand(ident, None, 0, frozenset())
    loose = [obj for ident, obj in handler.objects.items() if ident not in referenced]
    if handler.constellations and loose:
        warnings.append(f'{len(loose)} object(s) are in no constellation; placed where they are defined.')
    placements += [(obj, None) for obj in loose]
    if handler.constellations and not roots:
        raise ConversionError('The AMF constellations refer to one another in a loop.')

    vertices, faces, offset, total = [], [], 0, 0
    for obj, matrix in placements:
        points = np.frombuffer(obj['coords'], dtype=np.float64).reshape(-1, 3)
        for volume in obj['volumes']:
            meta = volume['meta']
            kind = (meta.get('slic3r.volume_type') or '').strip().lower()
            if not kind and meta.get('slic3r.modifier', '').strip() == '1':
                kind = 'parametermodifier'
            tris = np.frombuffer(volume['tris'], dtype=np.int64).reshape(-1, 3)
            if kind and kind not in _PARTS:
                label = _MODIFIERS.get(kind)
                if label is not None:
                    dropped.append({'name': _clean_name(meta.get('name', '')) or obj['name'], 'object': obj['id'],
                                    'why': f'{label} (slicer setting)', 'triangles': int(len(tris))})
                    continue
                warnings.append(f'Slicer volume type {_shown(kind)} not recognised: kept as part.')
            if not len(tris):
                continue
            _check_indices(tris, len(points), f'AMF object {_shown(obj["id"])}')
            total += len(tris)
            if total > limits.max_triangles:
                raise ConversionError(f'The AMF places more than {limits.max_triangles:,} triangles, above the '
                                      'limit for this run. Raise the triangle limit to try it.')
            placed = points
            if matrix is not None:
                placed = points @ matrix[:3, :3] + matrix[3, :3]
                if np.linalg.det(matrix[:3, :3]) < 0:
                    tris = tris[:, ::-1]
            vertices.append(placed)
            faces.append(tris + offset)
            offset += len(placed)
    if not faces:
        raise ConversionError('The AMF places no printable triangles.')
    vertices = np.concatenate(vertices)
    largest = float(np.abs(vertices).max()) * scale
    facts = {'units': {'from': 'file', 'name': handler.unit, 'to_mm': scale}, 'zipped': compressed,
             'objects': [{'name': obj['name'], 'object': ident, 'volumes': len(obj['volumes'])}
                         for ident, obj in list(handler.objects.items())[:100]],
             'placed_objects': len(placements), 'dropped': dropped[:100],
             'precision': _text_precision(handler.digits, scale, largest)}
    if handler.notes:
        facts['ignored'] = {key: int(value) for key, value in sorted(handler.notes.items())}
    if warnings:
        facts['warnings'] = warnings[:50]
    return Soup(vertices, np.concatenate(faces), scale, facts)


# -------------------------------------------------------------------------------------- faceted STEP / IGES

_STEP_POINT = re.compile(rb'CARTESIAN_POINT\s*\(\s*\'[^\']*\'\s*,\s*\(([^)]*)\)\s*\)', re.IGNORECASE)


def _read_cad(path, kind, limits):
    """Faces of a faceted STEP or IGES as triangles at the file's own vertices (OpenCascade reads the file)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.GeomAbs import GeomAbs_Line, GeomAbs_Plane
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Interface import Interface_Static
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID, TopAbs_VERTEX, \
        TopAbs_WIRE
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    name = NAMES[kind]
    Interface_Static.SetCVal_s('xstep.cascade.unit', 'MM')
    if kind == 'step':
        from OCP.STEPControl import STEPControl_Reader
        reader = STEPControl_Reader()
    else:
        from OCP.IGESControl import IGESControl_Reader
        reader = IGESControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise ConversionError(f'OpenCascade could not read the {name} file.')
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape is None or shape.IsNull():
        raise ConversionError(f'The {name} file holds no shape.')

    def items(of, kind_):
        explorer = TopExp_Explorer(of, kind_)
        while explorer.More():
            yield explorer.Current()
            explorer.Next()

    vertex_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_VERTEX, vertex_map)
    count = vertex_map.Extent()
    if count > limits.max_vertices:
        raise ConversionError(f'The {name} file has {count:,} vertices, above the limit.')
    points = np.empty((count, 3))
    for i in range(1, count + 1):
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(vertex_map.FindKey(i)))
        points[i - 1] = (p.X(), p.Y(), p.Z())
    faces = list(items(shape, TopAbs_FACE))
    if not faces:
        raise ConversionError(f'The {name} file holds no faces.')
    if len(faces) > limits.max_triangles:
        raise ConversionError(f'The {name} file has {len(faces):,} faces, above the limit for this run.')
    curved = sum(1 for face in faces if BRepAdaptor_Surface(TopoDS.Face_s(face)).GetType() != GeomAbs_Plane)
    bent = 0
    for face in faces:
        for edge in items(face, TopAbs_EDGE):
            if BRepAdaptor_Curve(TopoDS.Edge_s(edge)).GetType() != GeomAbs_Line:
                bent += 1
                break
    if curved or bent:
        raise ConversionError(f'The {name} file has {max(curved, bent):,} of {len(faces):,} faces that are not flat '
                              'polygons: it is already a CAD model (Demeshify reads faceted STEP and IGES only).')
    from scipy.spatial import cKDTree
    tree = cKDTree(points)
    triangles, notes = [], Counter()
    for face in faces:
        face = TopoDS.Face_s(face)
        surface = BRepAdaptor_Surface(face)
        direction = surface.Plane().Axis().Direction()
        normal = np.array((direction.X(), direction.Y(), direction.Z()))
        if face.Orientation() == TopAbs_REVERSED:
            normal = -normal
        wires = list(items(face, TopAbs_WIRE))
        corners = []
        if len(wires) == 1:
            explorer = BRepTools_WireExplorer(TopoDS.Wire_s(wires[0]), face)
            while explorer.More():
                corners.append(vertex_map.FindIndex(explorer.CurrentVertex()) - 1)
                explorer.Next()
        if len(wires) == 1 and len(corners) >= 3 and min(corners) >= 0:
            if len(corners) > limits.max_polygon:
                raise ConversionError(f'A {name} face has {len(corners):,} corners, above the limit.')
            made = _triangulate(points, corners, notes)
        else:                                                     # holes: OpenCascade's mesher, nodes snapped
            notes['faces with holes split by OpenCascade'] += 1
            BRepMesh_IncrementalMesh(face, 1e-3, False, 0.5, False)
            location = TopLoc_Location()
            poly = BRep_Tool.Triangulation_s(face, location)
            if poly is None:
                raise ConversionError(f'OpenCascade could not split a {name} face into triangles.')
            transform = location.Transformation()
            nodes = np.array([(q.X(), q.Y(), q.Z()) for q in
                              (poly.Node(i).Transformed(transform) for i in range(1, poly.NbNodes() + 1))])
            gap, nearest = tree.query(nodes)
            if gap.max() > 1e-9 * max(1.0, float(np.abs(points).max())):
                raise ConversionError(f'OpenCascade added points inside a {name} face; it is not a plain polygon.')
            made = [tuple(int(nearest[k - 1]) for k in poly.Triangle(i).Get()) for i in range(1, poly.NbTriangles() + 1)]
        for a, b, c in made:
            cross = np.cross(points[b] - points[a], points[c] - points[a])
            triangles.append((a, c, b) if cross @ normal < 0 else (a, b, c))
    faces_array = np.asarray(triangles, dtype=np.int64).reshape(-1, 3)
    solids = sum(1 for _ in items(shape, TopAbs_SOLID))
    shells = sum(1 for _ in items(shape, TopAbs_SHELL))
    largest = float(np.abs(points).max()) if count else 0.0
    if kind == 'step':
        digits = _Digits()
        text = path.read_bytes()
        for match in _STEP_POINT.finditer(text):
            for token in match.group(1).split(b','):
                try:
                    digits.note(token.strip(), float(token))
                except ValueError:
                    pass
            if len(digits.values) >= _Digits.SAMPLE:
                break
        precision = _text_precision(digits, 1.0, largest)
    else:
        precision = {'storage': 'text (IGES)'}
    facts = {'units': {'from': 'file', 'name': 'converted to mm by OpenCascade', 'to_mm': 1.0},
             'cad_faces': len(faces), 'solids': solids, 'shells': shells, 'precision': precision}
    if notes:
        facts['ignored'] = {key: int(value) for key, value in sorted(notes.items())}
    return Soup(points, faces_array, 1.0, facts)


# ---------------------------------------------------------------------------------------------------- STL

def _read_stl(path, kind, limits):
    """An STL as the engine's reader takes it (trimesh), with the precision facts the other formats give."""
    import trimesh

    with path.open('rb') as stream:
        header = stream.read(84)
        binary = len(header) == 84 and stream.seek(0, 2) == 84 + 50 * int.from_bytes(header[80:84], 'little')
        stream.seek(0)
        try:
            raw = trimesh.load_mesh(stream, file_type='stl', process=False)
        except (ValueError, IndexError, TypeError) as exc:
            raise ConversionError('File does not contain a usable STL triangle mesh') from exc
    if not isinstance(raw, trimesh.Trimesh) or raw.is_empty:
        raise ConversionError('File does not contain a usable STL triangle mesh')
    vertices = np.asarray(raw.vertices, dtype=np.float64)
    largest = float(np.abs(vertices).max()) if len(vertices) else 0.0
    if binary:
        precision = _binary_precision('f4', None, largest)
    else:
        digits = _Digits()
        with path.open('rb') as stream:
            for line in _lines(stream, limits, 'STL'):
                words = line.split()
                if len(words) == 4 and words[0].lower() == b'vertex':
                    for token in words[1:]:
                        try:
                            digits.note(token, float(token))
                        except ValueError:
                            pass
                if len(digits.values) >= _Digits.SAMPLE:
                    break
        precision = _text_precision(digits, None, largest)
    return Soup(vertices, np.asarray(raw.faces, dtype=np.int64), None,
                {'units': {'from': 'option', 'note': 'STL has no units'}, 'stl_format': 'binary' if binary else 'ascii',
                 'precision': precision})
