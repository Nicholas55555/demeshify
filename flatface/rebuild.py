"""Rebuild an STL as a solid with true planes, cylinders, cones, spheres and tori (prototype).

    python -m flatface.rebuild part.stl --units mm --output-dir NEW_FOLDER

The STL's vertices lie on the designer's surfaces, so the surfaces are recognised first. A
solid is then built three ways, cheapest first, and each is measured against the STL:

  sections                 extrude the cross-sections along the part's main direction
  sections + local carving where that body and the STL disagree, cut a small block of stock
                           with the surfaces found there and keep the cells the STL occupies
  whole-part carving       for parts with few surfaces, cut the whole bounding block at once
  on the STL surface       when none of those matches: keep the STL's own surface, make every flat
                           region one face, and make cylinders, cones, tori and spheres true wherever
                           their outline can be drawn exactly (holes, bosses, countersinks, rounded
                           corners, slots, fillets and the blends where fillets meet)

A result counts as complete only when the STEP written from it opens again as a valid solid
and every sampled point of that reopened solid and of the STL is within the stated deviation
of the other. Anything less is kept as a diagnostic (partial.step) and is never published. Threads are
replaced by plain cylinders and listed with their nearest metric size.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import py_compile
import shutil
import sys
import tempfile
import traceback
from collections import Counter
from io import BytesIO
from pathlib import Path
from time import monotonic, perf_counter

from flatface_files import filesystem_path, output_snapshot, publish_step, validate_output_paths
from flatface_rebuild_report import NORMAL_RESULT, format_rebuild_report
from flatface_volume_runtime import (
    finalize_desktop_volume,
    peak_working_set,
    write_volume_json,
    write_volume_summary,
)
from . import ConversionError
from ._volume_runtime import run_worker

VERSION = '0.6.3'
UNIT_SCALE = {'mm': 1.0, 'in': 25.4, 'cm': 10.0, 'm': 1000.0}
DEFAULT_OPTIONS = {
    'method': 'rebuild',
    'surface': 'none',
    'max_deviation_mm': 0.1,
    'max_triangles': 150_000,
    'timeout_seconds': 600.0,
    'memory_mib': 4096,
    'workers': 2,                     # processes one rebuild may use at once: 2 runs the STL-surface route beside the rest
    'threads': 0,                     # threads per process for the kernel's own parallel work; 0 is every logical core
    'helper_min_triangles': 4_000,    # with 2 workers, the STL-surface route runs beside the rest from this many triangles:
                                      # measured on 55 parts, below it a helper process costs about a second and saves less
    'helper_inbox': None,             # the inbox of a warm helper to hand the STL-surface route to (helper_pool.py)
    'warm_helper_min_triangles': 4_000,  # ... from this many triangles: measured with warm helpers on 55 parts, a smaller
                                         # part gains nothing from its route running beside the others
}
MAX_DEVIATION_LIMIT_MM = 1.0
BASELINE_TRIANGLE_LIMIT = 60_000      # above this the Direct planar face count is not worked out
COMPLETE_FACTOR = 1.05                # sampling the two surfaces is itself good to a few percent
ON_MESH = 'on the STL surface'        # the route that keeps the STL's own facets where nothing better is proven
SPLICED = 'constructed body with STL surface spliced in'
ROUTE_ORDER = ('sections', 'sections + local carving', 'whole-part carving', SPLICED, ON_MESH)
ON_MESH_SECONDS_PER_TRIANGLE = 0.006  # measured: building on the STL surface plus its final check, per STL triangle
SPLICE_SECONDS_PER_TRIANGLE = 0.006   # measured: the splice, comparing its result, and the final check after it
GROUPING_SECONDS_PER_FACE = 0.08      # measured on 19 parts: merging smooth facet patches, at most 0.075 s per face


def _json(path, data):
    write_volume_json(path, _clean(data))


def _clean(value):
    """Plain JSON types only: numpy scalars and arrays become numbers and lists, NaN becomes null."""
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_clean(item) for item in value]
    if hasattr(value, 'tolist') and not isinstance(value, (str, bytes)):
        return _clean(value.tolist())
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return str(value)


def _positive_float(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError('Expected a finite number greater than zero.')
    return number


def _positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError('Expected an integer greater than zero.')
    return number


def parser():
    cli = argparse.ArgumentParser(prog='flatface.rebuild', description=__doc__.split('\n')[0])
    cli.add_argument('stl', type=Path,
                     help='Original mesh, read only: STL, 3MF, OBJ, PLY, AMF, or a faceted STEP or IGES')
    cli.add_argument('--units', choices=tuple(UNIT_SCALE), required=True,
                     help='Units of the coordinates of an STL, OBJ or PLY (3MF, AMF, STEP and IGES state their own)')
    cli.add_argument('--output-dir', type=Path, required=True, help='New folder for this run (report, STEP, DXF)')
    cli.add_argument('--max-deviation', type=_positive_float, default=DEFAULT_OPTIONS['max_deviation_mm'],
                     dest='max_deviation_mm',
                     help='Most the rebuilt solid may sit from the STL, in mm (default: 0.1)')
    cli.add_argument('--analyze', action='store_true', help='Recognise surfaces and threads only; build nothing')
    cli.add_argument('--step-output', type=Path, help='Also save a complete result here, with a companion report')
    cli.add_argument('--force', action='store_true', help='Replace an existing --step-output and its report')
    cli.add_argument('--max-triangles', type=_positive_int, default=DEFAULT_OPTIONS['max_triangles'],
                     help='Input triangle cap (default: 150000)')
    cli.add_argument('--timeout-seconds', type=_positive_float, default=DEFAULT_OPTIONS['timeout_seconds'],
                     help='Worker wall-clock limit (default: 600)')
    cli.add_argument('--memory-mib', type=_positive_int, default=DEFAULT_OPTIONS['memory_mib'],
                     help='Most memory the worker and its helper may use together, in MiB (default: 4096)')
    cli.add_argument('--workers', type=_positive_int, default=DEFAULT_OPTIONS['workers'],
                     help='Processes one rebuild may use at once: 1 runs every route in turn, 2 runs the STL-surface '
                          'route beside the others for an STL of 4,000 triangles or more (default: 2)')
    cli.add_argument('--helper-min-triangles', type=int, default=DEFAULT_OPTIONS['helper_min_triangles'],
                     help='With 2 workers, the fewest STL triangles for which the STL-surface route runs in a helper '
                          'process beside the others (default: 4000)')
    cli.add_argument('--helper-inbox', default=None,
                     help='With 2 workers, hand the STL-surface route to the warm helper serving this inbox folder '
                          '(one started by flatface.helper_pool); without one, or while it is busy, a helper is '
                          'started for the part as above')
    cli.add_argument('--warm-helper-min-triangles', type=int, default=DEFAULT_OPTIONS['warm_helper_min_triangles'],
                     help='The fewest STL triangles for which the route goes to the warm helper (default: 4000)')
    cli.add_argument('--threads', type=int, default=DEFAULT_OPTIONS['threads'],
                     help="Threads per process for the kernel's parallel checks; 0 uses every logical core (default: 0)")
    cli.add_argument('--merge-smooth-patches', action='store_true', default=argparse.SUPPRESS,
                     help='Experimental: make each smooth patch of facets left in an STL-surface result one fitted '
                          'face with exact borders. In Fusion these faces are fixed geometry: they cannot be offset, '
                          'and deleting a wall face can leave a wrong body (the report lists those). Big parts can '
                          'need a higher --timeout-seconds. Off by default.')
    cli.add_argument('--reduce-faces', action='store_true', default=argparse.SUPPRESS,
                     help='Experimental and slow: after a complete result, run the face-reduction pipeline on it and '
                          'keep its file when it has at most 90%% of the faces and is nowhere worse against the STL; '
                          'minutes on small parts, up to about 2.5 hours on large ones. Steps wait for 4.5 GB of free '
                          'memory (3.5 GB for the light ones) and are skipped without it. STL files in mm only. Off by '
                          'default; not with --merge-smooth-patches.')
    return cli


def _validate_options(options):
    if options.get('units') not in UNIT_SCALE:
        raise ConversionError('Choose the source STL coordinate units: mm, in, cm or m.')
    for key in ('max_triangles', 'memory_mib'):
        value = options[key]
        if type(value) is not int or value <= 0:
            raise ConversionError(f'{key.replace("_", " ").capitalize()} must be a positive whole number.')
    for key in ('max_deviation_mm', 'timeout_seconds'):
        value = options[key]
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise ConversionError(f'{key.replace("_", " ").capitalize()} must be positive and finite.')
    if options['max_deviation_mm'] > MAX_DEVIATION_LIMIT_MM:
        raise ConversionError(f'The deviation limit cannot exceed {MAX_DEVIATION_LIMIT_MM:g} mm.')
    workers, threads = options.get('workers', 1), options.get('threads', 0)
    if type(workers) is not int or not 1 <= workers <= 64:
        raise ConversionError('Workers must be a whole number from 1 to 64.')
    if type(threads) is not int or not 0 <= threads <= 1024:
        raise ConversionError('Threads must be a whole number from 0 (every core) to 1024.')
    for key in ('helper_min_triangles', 'warm_helper_min_triangles'):
        least = options.get(key, DEFAULT_OPTIONS[key])
        if type(least) is not int or not 0 <= least <= 10**9:
            raise ConversionError(f'{key.replace("_", " ").capitalize()} must be a whole number from 0 to 1,000,000,000.')
    if type(options.get('merge_smooth_patches', False)) is not bool:
        raise ConversionError('Merge smooth facet patches must be on or off (true or false).')
    if type(options.get('reduce_faces', False)) is not bool:
        raise ConversionError('Reduce faces further must be on or off (true or false).')
    if options.get('reduce_faces') and options.get('merge_smooth_patches'):
        raise ConversionError('Choose either Reduce faces further or Merge smooth facet patches, not both.')
    inbox = options.get('helper_inbox')
    if inbox is not None and (type(inbox) is not str or not Path(inbox).is_dir()):
        raise ConversionError('The helper inbox must be an existing folder.')


def _hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _public_report(data):
    return {key: value for key, value in data.items() if not key.startswith('_')}


def _measure(data, stage, operation):
    data['last_stage'] = stage
    _json(data['_report_path'], _public_report(data))
    started = perf_counter()
    try:
        return operation()
    finally:
        data['stage_performance'][stage] = {
            'elapsed_seconds': round(perf_counter() - started, 4),
            'worker_peak_working_set_bytes': peak_working_set(),
        }


def _write_artifact(data, name, path, write):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.incomplete')
    try:
        write(temporary)
        relative = path.relative_to(data['_report_path'].parent).as_posix()
        metadata = {'path': relative, 'bytes': temporary.stat().st_size, 'sha256': _hash(temporary)}
        os.replace(temporary, path)
        data['artifacts'][name] = metadata
    finally:
        temporary.unlink(missing_ok=True)


def _unchecked_step_bytes(shape, name=None):
    """The solid as STEP text, its product named after the part (converter.name_step_product)."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from .converter import name_step_product
    from .rebuild_kernel import in_place_changes

    in_place_changes[0] += 1          # the writer's shape processing works on the solid itself (seen: faces' Checked flags)
    with BytesIO() as payload:
        writer = STEPControl_Writer()
        if (writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone
                or writer.WriteStream(payload) != IFSelect_RetDone):
            raise ConversionError('OpenCascade could not export the STEP.')
        return name_step_product(payload.getvalue(), name)


def _read_step(payload):
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    with BytesIO(payload) as stream:
        reader = STEPControl_Reader()
        if reader.ReadStream('rebuild.step', stream) != IFSelect_RetDone or not reader.TransferRoots():
            raise ConversionError('OpenCascade could not reopen the STEP it wrote')
        return reader.OneShape()


def _software_versions():
    from . import native
    from .volume import _software_versions as versions

    kernels = native.kernels
    return {**versions(), 'flatface_rebuild': VERSION,
            'compiled_kernels': kernels.__version__ if kernels is not None else 'off: NumPy routes'}


def _off_count(picture, limit):
    return int((picture['stl_distance'] > limit).sum() + (picture['rebuilt_distance'] > limit).sum())


def _off_share(picture, limit):
    samples = len(picture['stl_distance']) + len(picture['rebuilt_distance'])
    return _off_count(picture, limit) / max(samples, 1)


def _reason(exc):
    return str(exc) or type(exc).__name__


def _recognise(data, source_path, options):
    """Load the STL, find its threads and simple surfaces, and record what was found."""
    from .rebuild_recognise import load_mesh, mesh_facts, recognise
    from .rebuild_sections import extrusion_axis
    from .rebuild_threads import describe, find_threads

    limit = float(options['max_deviation_mm'])
    mesh, loaded = _measure(data, 'rebuild_load', lambda: load_mesh(source_path, UNIT_SCALE[options['units']]))
    if len(mesh.faces) > options['max_triangles']:
        raise ConversionError(f'The STL has {len(mesh.faces):,} triangles, above the {options["max_triangles"]:,} '
                              'limit for this run. Raise the triangle limit to try it; large files are slow here.')
    if len(mesh.faces) < 4:
        raise ConversionError('The STL has too few triangles to enclose a volume.')
    facts = {**loaded, **mesh_facts(mesh)}
    data['stages']['source'] = facts
    if facts.get('format', 'stl') != 'stl':            # what mesh_formats read: format, units, dropped volumes
        data['source']['format'] = facts['format']
        if facts.get('units', {}).get('from') == 'file':
            data['source']['units_in_file'] = facts['units']['name']
        data['warnings'].extend(facts.pop('warnings', []))
    if not facts['closed'] or not facts['winding_consistent']:
        raise ConversionError(
            f'The STL is not one closed, consistently wound surface ({facts["open_edges"]:,} open edges, '
            f'{facts["edges_shared_by_3_or_more"]:,} edges shared by three or more triangles). '
            'The rebuild needs a closed volume to decide what is material.')
    if facts['volume_mm3'] is None or facts['volume_mm3'] <= 1e-12:
        raise ConversionError('The STL has no measurable enclosed volume.')
    if mesh.volume < 0:
        mesh.invert()

    threads = _measure(data, 'rebuild_threads', lambda: find_threads(mesh) if len(mesh.faces) >= 500 else [])
    data['stages']['recognition'] = {'threads': [describe(thread) for thread in threads]}
    if threads:                                # shown beside the stage name while the slow part runs
        data['stage_note'] = f'{len(threads)} thread{"" if len(threads) == 1 else "s"} found'
    found = _measure(data, 'rebuild_recognise', lambda: recognise(mesh, limit, threads))
    share, axis = extrusion_axis(mesh, found['regions'], found['cylinders'])
    if axis is None:
        raise ConversionError('No flat face or cylinder was found to take a main direction from.')
    kinds = Counter(surface.kind for surface in found['revolved'])
    recognition = {
        'surfaces': {'planes': len(found['planes']), 'cylinders': len(found['cylinders']) - len(found['threads']),
                     'cones': kinds['cone'], 'spheres': kinds['sphere'], 'tori': kinds['torus'],
                     'threads': len(found['threads'])},
        'area_percent': found['area_percent'],
        'threads': found['threads'],
        'extrusion_share_percent': round(100 * share, 2),
        'extrusion_axis': [round(float(x), 6) + 0.0 for x in axis],
    }
    data['stages']['recognition'] = recognition
    if len(mesh.faces) <= BASELINE_TRIANGLE_LIMIT:
        def baseline():
            from . import Options, inspect

            options_today = Options(max_triangles=10**9, units_to_mm=UNIT_SCALE[options['units']])
            return inspect(source_path, options_today, allow_over_cap=True).output_cad_faces

        try:
            recognition['direct_planar_faces'] = int(_measure(data, 'rebuild_direct_baseline', baseline))
        except Exception:                      # the baseline is a comparison, never a reason to stop
            recognition['direct_planar_faces'] = None
    unnamed = found['area_percent'].get('unnamed', 0.0)
    outlook = []
    if share >= 0.999:
        outlook.append('Every face is a cap or a wall along one direction, so the section route should rebuild this part.')
    else:
        outlook.append(f'{100 * (1 - share):.1f}% of the surface is neither cap nor wall along the main direction; '
                       'those places need local carving, which works where every surface there was recognised.')
    if unnamed > 0.5:
        outlook.append(f'{unnamed:g}% of the surface was not recognised (blends, lettering or free-form areas). '
                       'Expect a partial result there.')
    recognition['outlook'] = outlook
    return mesh, found, axis


def _note(data, text, on=True):
    """Add or remove one note shown beside the stage name while a stage runs."""
    notes = [note for note in (data.get('stage_note') or '').split('; ') if note and note != text]
    if on:
        notes.append(text)
    if notes:
        data['stage_note'] = '; '.join(notes)
    else:
        data.pop('stage_note', None)


HELPER_NOTE = 'the STL-surface route runs beside it'


def _start_helper(data, mesh, found, options):
    """Start the STL-surface route in a process of its own, when the rebuild may use more than one.

    It then runs beside the constructed routes instead of after them. A warm helper (`helper_inbox`, see
    helper_pool.py) has nothing to start and takes the part when it is free; otherwise one is started for the
    part, and only for an STL large enough to gain from that. Either only when the route would also be started
    now in turn: with the time it needs still left."""
    from .rebuild_helper import Helper

    if int(options.get('workers', 1)) < 2:
        return None
    if data['_stop'] - monotonic() < ON_MESH_SECONDS_PER_TRIANGLE * len(mesh.faces):
        return None
    folder = data['_report_path'].parent / 'helper'
    deviation, threads = float(options['max_deviation_mm']), int(options.get('threads') or 0) or None
    busy = ''
    inbox = options.get('helper_inbox')
    if inbox and len(mesh.faces) >= int(options.get('warm_helper_min_triangles', 0)):
        try:
            memory = options.get('memory_mib')
            helper = Helper.hand_over(inbox, folder, mesh, found, deviation, threads,
                                      memory_bytes=int(memory) * 1024**2 if memory else None)
        except Exception as exc:
            traceback.print_exc()
            helper, busy = None, f'; the warm helper could not take it: {_reason(exc)}'
            shutil.rmtree(folder, ignore_errors=True)
        if helper is not None:
            helper.record = {'route': ON_MESH, 'process': 'warm', 'outcome': 'running'}
            data.setdefault('helpers', []).append(helper.record)
            _note(data, HELPER_NOTE)
            return helper
        busy = busy or '; the warm helper was busy'
    least = int(options.get('helper_min_triangles', DEFAULT_OPTIONS['helper_min_triangles']))
    if len(mesh.faces) < least:
        data.setdefault('helpers', []).append(
            {'route': ON_MESH, 'outcome': f'not started: fewer than {least:,} triangles{busy}'})
        return None
    record = {'route': ON_MESH, 'process': 'started for this part' + busy}
    data.setdefault('helpers', []).append(record)
    try:
        helper = Helper.start(folder, mesh, found, deviation, threads)
    except Exception as exc:
        traceback.print_exc()
        record['outcome'] = f'not started: {_reason(exc)}'
        return None
    record['outcome'] = 'running'
    helper.record = record
    _note(data, HELPER_NOTE)
    return helper


def _stop_helper(data, helper, outcome):
    """Stop the helper if it still runs, keep its log in the worker's, and remove its working files."""
    if helper is None or getattr(helper, 'stopped', False):
        return
    helper.stopped = True
    helper.stop()
    if helper.record.get('outcome') == 'running':
        helper.record['outcome'] = outcome
    text = helper.log_text().strip()
    if text:
        print(f'--- helper ({ON_MESH}) ---\n{text}\n--- end of helper ---', flush=True)
    shutil.rmtree(helper.folder, ignore_errors=True)
    _note(data, HELPER_NOTE, on=False)


def _grouping_note(stage):
    note = (f'Merged {stage["merged"]:,} smooth facet patch(es) into single faces (experimental): '
            f'{stage["faces_before"]:,} faces became {stage["faces_after"]:,}, {stage["new_faces"]:,} of them new fitted '
            f'faces and {stage["grown_faces"]:,} grown. In Fusion these faces are fixed geometry: offsetting one fails '
            f'and deleting some works')
    if stage.get('wall_faces_at_delete_risk'):
        note += (f', but deleting any of the {stage["wall_faces_at_delete_risk"]:,} wall face(s) listed in report.json '
                 '(stages, grouping, wall_faces) can leave a wrong body without an error')
    note += '.'
    if stage.get('fusion_split_estimate'):
        note += (f' Fusion may split about {stage["fusion_split_estimate"]:,} of them further along creases when it '
                 'opens the STEP.')
    return note


def _merge_smooth_patches(data, mesh, outcome, judged_by, limit, target, check):
    """Opt-in (--merge-smooth-patches): merge the smooth facet patches of the accepted STL-surface solid into single
    faces (flatface.grouping), then referee the merged solid exactly as the solid it came from. Returns the outcome
    to keep: the merged one when it passes the final check, else the one it was given."""
    from .grouping import GroupingTimeUp, merge_smooth_patches
    from .rebuild_kernel import compare, deviation_of

    stage = {}
    triangles, faces = len(mesh.faces), outcome['result']['faces']
    margin = max(30.0, ON_MESH_SECONDS_PER_TRIANGLE * triangles)        # the final check after it
    needed = GROUPING_SECONDS_PER_FACE * faces + margin
    left = data['_stop'] - monotonic()
    if left < needed:
        stage['left_alone'] = (f'it needs about {needed:.0f} s for a solid of {faces:,} faces and {max(left, 0):.0f} s '
                               'of the time limit were left; raise the time limit to let it run')
        data['stages']['grouping'] = stage
        return outcome
    try:
        solid = _read_step(outcome['payload'])
        merged, facts = _measure(data, 'rebuild_grouping', lambda: merge_smooth_patches(
            solid, mesh.vertices, mesh.faces, deadline=data['_stop'] - margin))
        stage.update(facts)
        if merged is not None and monotonic() > data['_stop'] - margin:
            stage['merged'] = 0                 # it ran into the time the final check needs: keep the solid from before
            raise GroupingTimeUp()
        if merged is not None:
            picture = _measure(data, 'rebuild_compare', lambda: compare(mesh, merged, judged_by, limit, target))
            attempt = _measure(data, 'rebuild_write', lambda: check((outcome['route'], merged, picture,
                                                                     deviation_of(picture))))
            if attempt['complete']:
                attempt['notes'].append(_grouping_note(stage))
                data['stages']['grouping'] = stage
                return attempt
            stage['set_aside'] = attempt['problem'] or 'it was not within the deviation limit'
    except GroupingTimeUp:
        stage['left_alone'] = 'the time limit came during the merge, so the result is the solid from before it'
    except Exception as exc:
        traceback.print_exc()
        stage['error'] = _reason(exc)
    data['stages']['grouping'] = stage
    return outcome


def _reduce_note(stage):
    """The report's line for the opt-in reduction (stages.reduce)."""
    if stage.get('kept') == 'reduced':
        engine, faces = stage.get('engine_faces') or 0, stage.get('faces') or 0
        share = f' ({100 * (faces / engine - 1):+.1f}%)' if engine else ''
        note = (f'Reduce faces further (experimental): {stage["winner"]} made {faces:,} faces from the engine\'s '
                f'{engine:,}{share}. It was checked against the STL and the engine\'s result: every STL vertex lies '
                'within 5 um of it or no farther from it than from the engine\'s solid, and it misses the STL\'s surface '
                f'nowhere the engine\'s solid does not. The engine\'s result is kept beside it as {NORMAL_RESULT}.')
        if 'splice' in str(stage.get('winner')):
            note += (' Known limitation: Fusion may fail to offset faces next to the chamfers the local splice '
                     'builds.')
    else:
        note = f'Reduce faces further (experimental) kept the engine\'s result: {stage.get("why", "no reason given")}.'
    stops = stage.get('stopped_for_time_or_memory') or {}
    if stops:
        note += ' Stopped for time or memory, so they gave no candidate: ' + '; '.join(
            f'{key} ({why})' for key, why in stops.items()) + '.'
    return note


def _end_warm_helper(inbox):
    """The part's warm helper (helper_pool.py) has done its part and would hold about 1 GB through a reduction that
    can take hours, memory its stages need free. It looks for this file every second while it waits; its pool starts
    a fresh one once the part is over."""
    if inbox:
        from .rebuild_helper import SHUTDOWN

        try:
            (Path(inbox) / SHUTDOWN).touch()
        except OSError:
            pass


def _referee(source_path, options, solid, threads):
    """A reduced solid, opened from its file, through the check the engine's own result has to pass: sampled on both
    surfaces and held to the deviation the user set. Returns (what was measured, why it is refused or None).

    It is sampled on finer triangles than the engine's results (1 um instead of 10): the kernel's triangles of a large
    fitted face can lie tens of micrometres off the face itself (Hebelhalter: 78 um read, 12 um true). The kernel's
    self-check is recorded, not held against the file: what it finds are leftover edges of a few micrometres, which CAD
    programs take (two of the measured files have some and passed every edit tried in Fusion). `threads` is the part of
    the recognition compare() leaves threads out by; a reduced file may keep them as facets or as plain cylinders."""
    import numpy as np

    from .rebuild_kernel import compare, deviation_of, distance_summary, self_check
    from .rebuild_recognise import load_mesh

    limit = float(options['max_deviation_mm'])
    mesh, _ = load_mesh(source_path, UNIT_SCALE[options['units']])
    ways = [{'threaded': np.zeros(len(mesh.faces), dtype=bool), 'cylinders': []}]
    if threads['cylinders']:
        ways.append(threads)
    picture = min((compare(mesh, solid, way, 0.01) for way in ways), key=deviation_of)
    deviation, unmeasured = deviation_of(picture), picture['unmeshed_faces']
    found = self_check(solid)
    faults = Counter() if found.IsValid() else Counter(
        str(fault.GetCheckStatus()).rsplit('_', 1)[-1] for fault in found.Result())
    measured = {'max_deviation_mm': round(deviation, 4), 'deviation_limit_mm': limit,
                'surface_distance_mm': distance_summary(picture), 'faces_not_measured': unmeasured,
                'kernel_self_check': dict(faults) or 'passed'}
    if unmeasured:
        return measured, f'{unmeasured} face(s) of the reduced file could not be measured'
    if deviation > COMPLETE_FACTOR * limit:
        return measured, f'the reduced file lies up to {deviation:.4f} mm from the STL, over the {limit:g} mm limit'
    return measured, None


def _reduce_faces(data, source_path, options, threads):
    """Opt-in (--reduce-faces, experimental): the face-reduction pipeline on the accepted result (flatface/reduce).
    Its file replaces result.step only when the pipeline picks one and it passes the referee; the engine's then stays
    beside it as NORMAL_RESULT. Anything else keeps the engine's result. Either way stages.reduce says what happened."""
    from .converter import name_step_product
    from .reduce import run as reduce
    from .rebuild_kernel import face_kinds
    from .volume_exact import shape_metrics

    why = reduce.unsupported(source_path, options.get('units'))
    if why:
        stage = {'kept': 'engine', 'why': why}
        data['stages']['reduce'] = stage
        data['warnings'].append(_reduce_note(stage))
        return
    directory = data['_report_path'].parent
    _end_warm_helper(options.get('helper_inbox'))

    def note(text):
        data['stage_note'] = text
        _json(data['_report_path'], _public_report(data))

    try:
        stage, payload = _measure(data, 'reduce', lambda: reduce.run(directory, source_path, directory / 'result.step',
                                                                     note))
    except Exception as exc:
        traceback.print_exc()
        stage, payload = {'kept': 'engine', 'why': f'the phase failed: {_reason(exc)}'}, None
    if payload is not None:
        try:
            note('checking the reduced STEP')
            payload = name_step_product(payload, source_path.stem)       # as the engine names its own result
            solid = _read_step(payload)
            measured, refused = _referee(source_path, options, solid, threads)
            if refused:
                stage, payload = dict(stage, kept='engine', why=refused, referee=measured), None
        except Exception as exc:
            traceback.print_exc()
            stage, payload = dict(stage, kept='engine', why=f'its file could not be checked: {_reason(exc)}'), None
    if payload is not None:
        try:
            metrics, kinds = shape_metrics(solid), face_kinds(solid)
            engine = data['stages']['result']
            delivered = stage.get('delivered') or {}
            source_volume = engine['source_volume_mm3']
            result = {
                'route': f'reduced: {stage["winner"]}', 'faces': metrics['faces'], 'face_kinds': dict(kinds),
                'edges': metrics['edges'], 'solids': metrics['solids'], 'shell_genera': metrics['shell_genera'],
                'volume_mm3': metrics['volume_mm3'], 'source_volume_mm3': source_volume,
                'volume_change_percent': round(100 * (metrics['volume_mm3'] / source_volume - 1), 4),
                **measured,
                'stl_vertex_max_mm': delivered['stl_max'], 'result_to_stl_max_mm': delivered['to_stl_max'],
                'surface_misses': delivered.get('surface_over'),
                'step_reopened': True, 'direct_planar_faces': engine.get('direct_planar_faces'),
            }
            _write_artifact(data, 'engine-result', directory / NORMAL_RESULT,
                            lambda temporary: shutil.copyfile(directory / 'result.step', temporary))
            _write_artifact(data, 'result', directory / 'result.step', lambda temporary: temporary.write_bytes(payload))
            stage['engine_result'] = engine
            data['stages']['result'] = result
        except Exception as exc:
            traceback.print_exc()
            stage = dict(stage, kept='engine', why=f'its file could not be taken: {_reason(exc)}')
    data.pop('stage_note', None)
    data['stages']['reduce'] = stage
    data['warnings'].append(_reduce_note(stage))


def _build(data, mesh, found, axis, options, source_path, helper=None):
    """Try the routes in order and return (status, accepted_step).

    With a helper, the STL-surface route is already being built beside the others: it is waited for where
    it would otherwise be started, and stopped as soon as a constructed route matches."""
    from .rebuild_kernel import compare, deviation_of, distance_summary, face_kinds, self_check, stated_gaps, tessellate
    from .rebuild_ledger import surface_ledger
    from .rebuild_overlap import volume_overlap
    from .rebuild_patches import build_on_mesh, judged_without_thread_stand_ins
    from .rebuild_helper import through_binary
    from .rebuild_recognise import PLANE_DISTANCE_MM
    from .rebuild_repair import LeftAlone, carve_whole, repair, splice
    from .rebuild_kernel import in_place_changes
    from .rebuild_sections import build_body, fusion_script, write_dxf
    from .volume_exact import shape_metrics as measured_now

    measured = {}                                     # id(solid) -> (that solid, in_place_changes then, its metrics)
    check_reuse = os.environ.get('FLATFACE_CHECK_REUSE') == '1'

    def shape_metrics(shape, **options):
        """volume_exact.shape_metrics, kept for this rebuild: a solid measured again gives what it gave before.

        The metrics depend on a solid's geometry, tolerances, topology and stored triangles. Between two of its
        measurements here a solid is read, meshed with the triangles removed again (rebuild_kernel.tessellate; that
        also clears its faces' Checked flags, which the measurement does not read), and cut or fused without being
        changed (the kernel's non-destructive mode; merge_faces works on a copy). Two things may change more of a
        solid they are given, and count in rebuild_kernel.in_place_changes: the destructive fuses of fuse_and_unify's
        fallback, and the STEP writer. After either, every solid is measured again. Kept by the solid object itself,
        which stays alive while kept, so no other solid can take its place. With FLATFACE_CHECK_REUSE=1 a solid that
        would be answered from here is measured again and must give the same."""
        import copy

        known = measured.get(id(shape)) if not options else None
        reusable = known is not None and known[0] is shape and known[1] == in_place_changes[0]
        if reusable and not check_reuse:
            return copy.deepcopy(known[2])
        metrics = measured_now(shape, **options)
        if reusable and repr(known[2]) != repr(metrics):
            message = f'reused metrics differ from the ones worked out again: {known[2]!r} != {metrics!r}'
            sys.stderr.write('FLATFACE_CHECK_REUSE: ' + message[:2000] + '\n')
            raise AssertionError(message)
        if not options:
            measured[id(shape)] = (shape, in_place_changes[0], copy.deepcopy(metrics))
        return metrics

    directory = data['_report_path'].parent
    limit = float(options['max_deviation_mm'])
    accept = COMPLETE_FACTOR * limit
    deadline = data['_deadline']
    candidates = []                                   # (route, shape, picture, deviation)
    judging = {}                                      # route -> the recognition result to judge it by, if not `found`
    face_count = {}                                   # route -> faces, for choosing between the two fallbacks
    slabs, target = None, None

    # ---- sections
    try:
        body, slabs, counts, merged_levels = _measure(
            data, 'rebuild_sections', lambda: build_body(mesh, found, axis, PLANE_DISTANCE_MM))
        body_metrics = shape_metrics(body)
        picture = _measure(data, 'rebuild_compare', lambda: compare(mesh, body, found, limit))
        target = picture['stl_target']
        first = deviation_of(picture)
        data['stages']['sections'] = {'slabs': len(slabs), 'sketch_entities': dict(counts),
                                      'near_coincident_levels_merged': merged_levels,
                                      'faces': body_metrics['faces'], 'max_deviation_mm': round(first, 4)}
        candidates.append(('sections', body, picture, first))
    except Exception as exc:
        traceback.print_exc()
        data['stages']['sections'] = {'error': _reason(exc)}
        body = None

    # ---- sections + local carving
    if body is not None and first > accept:
        try:
            _write_artifact(data, 'sections-only', directory / 'sections-only.step',
                            lambda temporary: temporary.write_bytes(_unchecked_step_bytes(body, source_path.stem)))
        except Exception:
            traceback.print_exc()
        if monotonic() > deadline:
            data['stages']['repair'] = {'skipped': 'the time limit was too close'}
        else:
            notes = []
            stage = {}
            try:
                shape, notes = _measure(data, 'rebuild_repair',
                                        lambda: repair(mesh, found, body, picture, limit, deadline))
                if shape is not body:
                    shape_metrics(shape)
                    repaired = _measure(data, 'rebuild_compare', lambda: compare(mesh, shape, found, limit, target))
                    after = deviation_of(repaired)
                    stage['max_deviation_mm'] = round(after, 4)
                    if after > accept and (after > 1.5 * first or _off_count(repaired, limit) > _off_count(picture, limit)):
                        stage['undone'] = 'the repaired solid was no closer to the STL than the section body'
                    else:
                        candidates.append(('sections + local carving', shape, repaired, after))
            except Exception as exc:
                traceback.print_exc()
                stage['undone'] = _reason(exc)
            stage['outcomes'] = dict(Counter(note['outcome'].split(':')[0] for note in notes))
            stage['left_alone_because'] = dict(Counter(note['outcome'].split(': ', 1)[1] for note in notes
                                                       if note['outcome'].startswith('left alone')))
            stage['boxes'] = notes[:60]
            data['stages']['repair'] = stage

    # ---- whole-part carving
    if not any(deviation <= accept for _, _, _, deviation in candidates):
        if monotonic() > deadline:
            data['stages']['whole_carve'] = {'left_alone': 'the time limit was too close'}
        else:
            try:
                shape, facts = _measure(data, 'rebuild_whole', lambda: carve_whole(mesh, found, limit))
                shape_metrics(shape)
                whole = _measure(data, 'rebuild_compare', lambda: compare(mesh, shape, found, limit, target))
                deviation = deviation_of(whole)
                data['stages']['whole_carve'] = {**facts, 'max_deviation_mm': round(deviation, 4)}
                candidates.append(('whole-part carving', shape, whole, deviation))
            except LeftAlone as exc:
                data['stages']['whole_carve'] = {'left_alone': _reason(exc)}
            except Exception as exc:
                traceback.print_exc()
                data['stages']['whole_carve'] = {'error': _reason(exc)}

    # ---- the STL's own surface: flat regions, cylinders, cones, tori and spheres as single faces where exact, the rest facets
    if not any(deviation <= accept and not picture['unmeshed_faces'] for _, _, picture, deviation in candidates):
        built = None                                  # (solid, what build_on_mesh reported, the blends it named)
        if helper is not None:                        # already being built beside the other routes: wait for it
            waiting = perf_counter()
            outcome = _measure(data, 'rebuild_on_mesh', lambda: helper.wait(deadline))
            if outcome is None:
                helper.record['outcome'] = 'stopped at the time limit'
                data['stages']['on_mesh'] = {'left_alone': (
                    'it was still being built beside the other routes when the time limit came close; raise the '
                    'time limit to let it run')}
            elif outcome['status'] == 'done':
                data['stage_performance']['rebuild_on_mesh'] = {
                    'elapsed_seconds': outcome['elapsed_seconds'],
                    'worker_peak_working_set_bytes': outcome['peak_working_set_bytes'],
                    'beside_the_worker': True, 'waited_seconds': round(perf_counter() - waiting, 4),
                    'helper': 'warm' if helper.warm else 'started for this part'}
                try:
                    built = helper.result()
                    helper.record['outcome'] = 'used'
                except Exception as exc:
                    traceback.print_exc()
                    helper.record['outcome'] = 'its solid could not be read back'
                    data['stages']['on_mesh'] = {'error': _reason(exc)}
            else:
                helper.record['outcome'] = outcome['status']
                data['stages']['on_mesh'] = {('left_alone' if outcome['status'] == 'left_alone' else 'error'):
                                             outcome['reason']}
            _stop_helper(data, helper, helper.record['outcome'])
        else:
            needed = ON_MESH_SECONDS_PER_TRIANGLE * len(mesh.faces)
            left = data['_stop'] - monotonic()
            if monotonic() > deadline or left < needed:
                # Started too late, this route would be cut off and the partial result above lost with it.
                data['stages']['on_mesh'] = {'left_alone': (
                    f'it needs about {needed:.0f} s for this many triangles and {max(left, 0):.0f} s of the time limit '
                    'were left; raise the time limit to let it run')}
            else:
                try:
                    named = {}
                    shape, facts = _measure(data, 'rebuild_on_mesh', lambda: build_on_mesh(mesh, found, limit, named))
                    # The way a solid built beside the worker comes: so the result is the same in either case.
                    built = through_binary(shape), facts, named
                except LeftAlone as exc:
                    data['stages']['on_mesh'] = {'left_alone': _reason(exc)}
                except Exception as exc:
                    traceback.print_exc()
                    data['stages']['on_mesh'] = {'error': _reason(exc)}
        if built is not None:
            shape, facts, named = built
            try:
                with_blends = named.get('found', found)       # the blends named for this solid count as recognised surfaces
                plain = judged_without_thread_stand_ins(with_blends) if found['threads'] else with_blends
                on_mesh = _measure(data, 'rebuild_compare', lambda: compare(mesh, shape, plain, limit, target))
                deviation = deviation_of(on_mesh)
                face_count[ON_MESH] = shape_metrics(shape)['faces']
                data['stages']['on_mesh'] = {**facts, 'faces': face_count[ON_MESH], 'max_deviation_mm': round(deviation, 4)}
                candidates.append((ON_MESH, shape, on_mesh, deviation))
                judging[ON_MESH] = plain
                judging[SPLICED] = with_blends                # a spliced body carries pieces of this solid, blends included
            except Exception as exc:
                traceback.print_exc()
                data['stages']['on_mesh'] = {'error': _reason(exc)}
    elif helper is not None:                          # a constructed route matched: the STL surface is not needed
        _stop_helper(data, helper, 'not needed: a constructed route matched')

    # ---- the best constructed body, with the STL surface spliced in where it does not match
    constructed = [candidate for candidate in candidates if candidate[0] not in (ON_MESH, SPLICED)]
    surface = next((candidate for candidate in candidates if candidate[0] == ON_MESH), None)
    if constructed and surface is not None and surface[3] <= accept and monotonic() <= deadline:
        base = min(constructed, key=lambda candidate: (round(_off_share(candidate[2], limit), 5), candidate[3]))
        stage = {'base': base[0], 'base_samples_beyond_limit_percent': round(100 * _off_share(base[2], limit), 3)}
        needed = SPLICE_SECONDS_PER_TRIANGLE * len(mesh.faces)
        left = data['_stop'] - monotonic()
        try:
            if left < needed:
                # The solid on the STL surface is complete already. Splicing may give fewer faces, but not at
                # the risk of being cut off before the final check and losing that solid with it.
                raise LeftAlone(f'it and the final check need about {needed:.0f} s for this many triangles and '
                                f'{max(left, 0):.0f} s of the time limit were left; raise the time limit to let it run')
            shape, facts = _measure(data, 'rebuild_splice', lambda: splice(mesh, base[1], surface[1], base[2], limit))
            shape_metrics(shape)
            spliced = _measure(data, 'rebuild_compare', lambda: compare(mesh, shape, found, limit, target))
            deviation = deviation_of(spliced)
            stage.update(facts, max_deviation_mm=round(deviation, 4), faces=shape_metrics(shape)['faces'])
            face_count[SPLICED] = stage['faces']
            candidates.append((SPLICED, shape, spliced, deviation))
        except LeftAlone as exc:
            stage['left_alone'] = _reason(exc)
        except Exception as exc:
            traceback.print_exc()
            stage['error'] = _reason(exc)
        data['stages']['splice'] = stage

    if not candidates:
        raise ConversionError('No route produced a solid for this STL. '
                              + data['stages'].get('sections', {}).get('error', ''))
    def rank(candidate):
        if candidate[0] in (SPLICED, ON_MESH):        # of the two fallbacks, the one with fewer faces
            return (len(ROUTE_ORDER), face_count.get(candidate[0], 10**9))
        return (ROUTE_ORDER.index(candidate[0]), 0)

    complete = sorted((candidate for candidate in candidates
                       if candidate[3] <= accept and not candidate[2]['unmeshed_faces']), key=rank)
    # With nothing complete, the best partial is the one with the least of its surface beyond the
    # limit; the single worst point only breaks ties (it is often the same untouched spot in all).
    order = complete or [min(candidates, key=lambda candidate: (round(_off_share(candidate[2], limit), 5), candidate[3]))]

    # ---- check and save: the first candidate whose STEP survives being reopened is the result
    def check(candidate):
        """Write one candidate as STEP, open it again, and referee what the file holds, not what was in memory."""
        import numpy as np

        route, shape, picture, deviation = candidate
        judged_by = judging.get(route, found)
        notes = []
        metrics, kinds = shape_metrics(shape), face_kinds(shape)
        final_picture, final_deviation, problem, preserved = picture, deviation, None, None
        judged = shape                                  # the solid the area check looks at
        payload = _unchecked_step_bytes(shape, source_path.stem)
        try:
            restored = _read_step(payload)
            reopened = shape_metrics(restored)
            if not self_check(restored).IsValid():
                raise ConversionError('the reopened solid has self-intersections or edges too short for the kernel')
            # Edges that state a gap (faces drawn whole up to the straight edges of facets) leave the solid defined
            # only to within those gaps: the reader works such a face's outline out again within them.
            slack, widest = stated_gaps(shape)
            if abs(reopened['volume_mm3'] - metrics['volume_mm3']) > 1e-6 * metrics['volume_mm3'] + slack:
                # The file is what is delivered. When the reopened solid's volume is the nearer of the two to the STL's,
                # the solid in memory carried a face whose parameter domain was wrong, though valid to the kernel
                # (pikatinirail_lang from its 3MF, before rebuild_patches.mend_turns: a ring cylinder whose seam moved to
                # 45 degrees integrated as 72 instead of 159 mm2), and the reader, working the face out again from its
                # edges, got it right. The reopened solid is then judged as any other: against the STL, sample by
                # sample, below. A safety net: an accepted result never comes this way, and no known part needs it.
                source_volume = data['stages']['source']['volume_mm3']
                if not abs(reopened['volume_mm3'] - source_volume) < abs(metrics['volume_mm3'] - source_volume):
                    raise ConversionError('the volume changed when the STEP was reopened')
                notes.append(f"The solid in memory measured {metrics['volume_mm3']:.3f} mm3 and the STEP reopens at "
                             f"{reopened['volume_mm3']:.3f} mm3, nearer the STL's {source_volume:.3f}: the reopened "
                             'solid is the one judged and kept.')
            elif not np.allclose(reopened['bounds_mm'], metrics['bounds_mm'], rtol=0, atol=1e-6 + widest):
                raise ConversionError('the bounds changed when the STEP was reopened')
            final_picture = compare(mesh, restored, judged_by, limit, target)
            final_deviation = max(deviation, deviation_of(final_picture))
            preserved = all(reopened[key] == metrics[key]
                            for key in ('solids', 'shells', 'faces', 'edges', 'vertices', 'shell_genera'))
            metrics, kinds, judged = reopened, face_kinds(restored), restored
        except Exception as exc:
            if not isinstance(exc, ConversionError):
                traceback.print_exc()
            problem = _reason(exc)
        try:
            ledger = surface_ledger(mesh, judged_by, judged, limit)
        except Exception as exc:                        # a second opinion, never a reason to lose the result
            traceback.print_exc()
            ledger = {'skipped': _reason(exc)}
        try:
            overlay = volume_overlap(mesh, tessellate(judged, min(0.01, 0.1 * limit)), judged_by)
        except Exception as exc:
            traceback.print_exc()
            overlay = {'skipped': _reason(exc)}
        source_volume = data['stages']['source']['volume_mm3']
        result = {
            'route': route, 'faces': metrics['faces'], 'face_kinds': dict(kinds), 'edges': metrics['edges'],
            'solids': metrics['solids'], 'shell_genera': metrics['shell_genera'],
            'volume_mm3': metrics['volume_mm3'], 'source_volume_mm3': source_volume,
            'volume_change_percent': round(100 * (metrics['volume_mm3'] / source_volume - 1), 4),
            'max_deviation_mm': round(final_deviation, 4), 'deviation_limit_mm': limit,
            'samples_beyond_limit_percent': round(100 * float((final_picture['stl_distance'] > limit).sum())
                                                  / max(len(final_picture['stl_distance']), 1), 3),
            'surface_distance_mm': distance_summary(final_picture),
            'faces_not_measured': final_picture['unmeshed_faces'],
            'surface_area': ledger,
            'volume_overlay': overlay,
            'step_reopened': problem is None, 'step_reopen_kept_topology': preserved,
            'direct_planar_faces': data['stages']['recognition'].get('direct_planar_faces'),
        }
        unmeasured = final_picture['unmeshed_faces']
        if unmeasured:
            notes.append(f'{unmeasured} face(s) of the rebuilt solid could not be triangulated, so that '
                                    'part of its surface was not measured and the result cannot count as complete.')
        is_complete = problem is None and final_deviation <= accept and not unmeasured
        if is_complete and route not in (ON_MESH, SPLICED) and ledger.get('surfaces', 0) > ledger.get('surfaces_balanced', 0):
            gap = (ledger.get('largest_gaps') or [{}])[0]
            notes.append(
                f'Within the deviation limit, but the area check disagrees on '
                f'{ledger["surfaces"] - ledger["surfaces_balanced"]} surface(s), '
                f'{100 - ledger["balanced_area_percent"]:.3g}% of the area. Largest: {gap.get("surface", "unnamed")} has '
                f'{gap.get("rebuilt_mm2", 0):g} mm2 where the STL has {gap.get("expected_mm2", 0):g} mm2.')
        if problem is not None:
            notes.append(
                ('The solid matched the STL, but the STEP written from it did not pass its reopen check, so it is '
                 'kept as a diagnostic only: ' if deviation <= accept else
                 'partial.step did not pass its reopen check: ') + problem + '.')
        if metrics['solids'] != 1:
            notes.append(f'The rebuilt result is {metrics["solids"]} separate solids.')
        if found['threads'] and route == ON_MESH:
            notes.append('Threads are kept as facets in this result, not replaced by plain cylinders.')
        elif found['threads']:
            notes.append('Thread flanks are left out of the deviation check: they are replaced on purpose.')
        if route == SPLICED:
            stage = data['stages']['splice']
            notes.append(
                f'The constructed body ({stage["base"]}) did not match in {stage["places"]} place(s). There the '
                "STL's own surface was spliced in, so those places are faceted; the rest keeps its true faces.")
        if route == ON_MESH:
            curved = sum(count for kind, count in kinds.items() if kind != 'plane')
            facets = data['stages'].get('on_mesh', {}).get('triangle_faces')
            notes.append(
                f'No constructed body matched, so this solid keeps the STL surface: flat regions are single faces, '
                f'{curved} curved face(s) are true surfaces, and '
                + ('nothing is left as facets.' if facets == 0 else 'everything else is left as facets.'))
        return {'route': route, 'payload': payload, 'result': result, 'notes': notes, 'complete': is_complete,
                'problem': problem or ('faces that could not be measured' if unmeasured else None)}

    attempts = []
    for candidate in order:
        attempts.append(_measure(data, 'rebuild_write', lambda: check(candidate)))
        if attempts[-1]['complete']:
            break
    outcome = attempts[-1] if attempts[-1]['complete'] else attempts[0]
    route, is_complete = outcome['route'], outcome['complete']
    if options.get('merge_smooth_patches') and is_complete and route in (ON_MESH, SPLICED):
        outcome = _merge_smooth_patches(data, mesh, outcome, judging.get(route, found), limit, target, check)
        route, is_complete = outcome['route'], outcome['complete']
    data['stages']['result'] = outcome['result']
    data['warnings'].extend(outcome['notes'])
    if is_complete and len(attempts) > 1:
        data['warnings'].append('Tried first and set aside at the final check: ' + '; '.join(
            f'{attempt["route"]} ({attempt["problem"] or "not within the limit"})' for attempt in attempts[:-1]) + '.')
    name = 'result' if is_complete else 'partial'
    _write_artifact(data, name, directory / f'{name}.step', lambda temporary: temporary.write_bytes(outcome['payload']))
    if route == ON_MESH:
        built = [candidate for candidate in candidates if candidate[0] not in (ON_MESH, SPLICED, 'sections')]
        if built:                                     # keep the closest constructed body for inspection
            closest = min(built, key=lambda candidate: (round(_off_share(candidate[2], limit), 5), candidate[3]))
            try:
                _write_artifact(data, 'constructed-attempt', directory / 'constructed-attempt.step',
                                lambda temporary: temporary.write_bytes(_unchecked_step_bytes(closest[1], source_path.stem)))
                data['stages']['constructed_attempt'] = {'route': closest[0], 'max_deviation_mm': round(closest[3], 4)}
            except Exception:
                traceback.print_exc()

    if slabs and route.startswith('sections'):
        try:
            _write_artifact(data, 'sections-dxf', directory / 'sections.dxf',
                            lambda temporary: write_dxf(temporary, slabs))
        except Exception as exc:
            traceback.print_exc()
            data['warnings'].append(f'The section DXF could not be written: {_reason(exc)}')
    if slabs and route == 'sections' and is_complete:
        try:
            stem = ''.join(ch if ch.isascii() and ch.isalnum() else '_' for ch in source_path.stem).strip('_') or 'part'
            name = f'Rebuild_{stem}'[:48]
            text = fusion_script(f'Rebuild {source_path.stem}', source_path.name, VERSION, slabs, axis)

            def write_script(temporary):
                temporary.write_text(text, encoding='utf-8')
                with tempfile.TemporaryDirectory() as scratch:      # syntax check only: Fusion is not here
                    py_compile.compile(str(temporary), cfile=str(Path(scratch) / 'check.pyc'), doraise=True)

            _write_artifact(data, 'fusion-script', directory / name / f'{name}.py', write_script)
            manifest = {'autodeskProduct': 'Fusion360', 'type': 'script', 'id': f'demeshify-rebuild-{stem.lower()}'[:80],
                        'author': 'Demeshify', 'description': {'': f'Redraw {source_path.name} as sketches and extrudes.'},
                        'version': VERSION, 'runOnStartup': False, 'supportedOS': 'windows|mac'}
            (directory / name / f'{name}.manifest').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        except Exception as exc:
            traceback.print_exc()
            data['warnings'].append(f'The Fusion script could not be written: {_reason(exc)}')
    return ('accepted', 'result.step') if is_complete else ('diagnostics_only', None)


def execute_rebuild(directory, options, *, analyze=False):
    """Run one rebuild in the current process and persist its report."""
    # Artifacts go up to two folders deep with long names, so reserve room for them: every path
    # below then shares one form (extended or not) and stays usable on long Windows paths.
    directory = filesystem_path(directory, reserve=160)
    if any(entry.name not in ('request.json', 'worker.log') for entry in directory.iterdir()):
        raise ConversionError('Choose a new diagnostics directory for this rebuild.')
    options = {**DEFAULT_OPTIONS, **options}
    source_path = filesystem_path(options['stl'])
    data = {
        'report_version': 1,
        'status': 'running',
        'prototype': True,
        'source': {'path': str(source_path), 'units': options.get('units')},
        'worker_process_id': os.getpid(),
        'method': 'rebuild',
        'surface': 'none',
        'analyze': bool(analyze),
        'options': _clean({key: value for key, value in options.items() if key != 'stl'}),
        'software': {},
        'stages': {},
        'stage_performance': {},
        'artifacts': {},
        'warnings': [],
        'accepted_step': None,
        '_report_path': directory / 'report.json',
        '_deadline': monotonic() + 0.85 * float(options.get('timeout_seconds') or DEFAULT_OPTIONS['timeout_seconds']),
        # when the parent will stop this worker, less the time it took to start
        '_stop': monotonic() + float(options.get('timeout_seconds') or DEFAULT_OPTIONS['timeout_seconds']) - 15.0,
    }
    started = perf_counter()
    try:
        _validate_options(options)
        from .mesh_formats import format_of

        if not source_path.is_file() or format_of(source_path) is None:
            raise ConversionError('Choose an existing mesh file: STL, 3MF, OBJ, PLY, AMF, or a faceted STEP or IGES.')
        request_path = directory / 'request.json'
        if not request_path.exists():
            _json(request_path, {**options, 'analyze': analyze})
        data['software'] = _software_versions()
        from .rebuild_helper import use_threads

        use_threads(options.get('threads'))
        data['source']['sha256'] = _measure(data, 'source_checksum', lambda: _hash(source_path))
        mesh, found, axis = _recognise(data, source_path, options)
        if analyze:
            status, step = 'analysis_complete', None
        else:
            helper = _start_helper(data, mesh, found, options)
            try:
                from .rebuild_kernel import unchanging

                with unchanging(mesh):                # the mesh does not change: trimesh need not check it each time
                    status, step = _build(data, mesh, found, axis, options, source_path, helper)
            finally:
                _stop_helper(data, helper, 'stopped when the rebuild ended')
            if status == 'accepted' and options.get('reduce_faces'):
                threads = {'threaded': found['threaded'],
                           'cylinders': [cylinder for cylinder in found['cylinders'] if cylinder.thread is not None]}
                del mesh, found, helper           # the phase runs in processes of its own, for up to hours
                _reduce_faces(data, source_path, options, threads)
        if _hash(source_path) != data['source']['sha256']:
            raise ConversionError('The source file changed during the rebuild.')
        data['status'], data['accepted_step'] = status, step
    except Exception as exc:
        data['status'], data['accepted_step'] = 'rejected', None
        data['error'] = _reason(exc)
        if not isinstance(exc, ConversionError):       # a refusal explains itself; a fault needs its trace
            traceback.print_exc()
    data.pop('stage_note', None)
    data['worker_elapsed_seconds'] = round(perf_counter() - started, 4)
    data['worker_peak_working_set_bytes'] = peak_working_set()
    report = _clean(_public_report(data))
    _json(data['_report_path'], report)
    return report


def reduce_seconds(options):
    """What the opt-in reduction adds to a part's time limit: its own limit and a margin for the writing after it."""
    if not options.get('reduce_faces'):
        return 0.0
    from .reduce.run import PART_SECONDS

    return float(PART_SECONDS + 600)


class Reducing:
    """For a watchdog: whether the part's worker has reached the opt-in reduction (report.json's last_stage), from
    when on the stages' own free-memory guards hold instead of the part's memory limit. Once true, it stays true."""

    def __init__(self, report_path, every=0.5):
        self.report_path, self.every = Path(report_path), every
        self.seen, self._next = False, 0.0

    def __call__(self):
        if not self.seen and monotonic() >= self._next:
            self._next = monotonic() + self.every
            try:
                self.seen = json.loads(self.report_path.read_text(encoding='utf-8')).get('last_stage') == 'reduce'
            except (OSError, ValueError, AttributeError):
                pass
        return self.seen


def _worker(directory):
    request = json.loads((directory / 'request.json').read_text(encoding='utf-8'))
    analyze = bool(request.pop('analyze', False))
    report = execute_rebuild(directory, request, analyze=analyze)
    return 2 if report['status'] == 'rejected' else 0


def run_desktop_rebuild(request_path, request):
    """Execute a desktop rebuild job in the app's isolated worker process."""
    stage = filesystem_path(request_path.parent, reserve=80)
    source_path = filesystem_path(request['source'])
    options = {**DEFAULT_OPTIONS, **request['rebuild'], 'stl': str(source_path)}
    analyze = bool(request['analyze'])
    if request.get('volume_directory'):
        directory = filesystem_path(request['volume_directory'], reserve=80)
        if not directory.is_dir() or any(entry.name != 'worker.log' for entry in directory.iterdir()):
            raise ConversionError('Choose a new empty diagnostics directory for this job.')
    else:
        directory = stage / 'rebuild'
        directory.mkdir()

    try:
        report = execute_rebuild(directory, options, analyze=analyze)
        if report['status'] == 'accepted':
            if report['accepted_step'] != 'result.step':
                raise ConversionError('The rebuild worker did not identify its accepted STEP.')
            artifact = report['artifacts']['result']
            staged_step = stage / 'result.step'
            with (directory / 'result.step').open('rb') as original, staged_step.open('xb') as output:
                shutil.copyfileobj(original, output)
            if _hash(staged_step) != artifact['sha256'] or _hash(source_path) != report['source']['sha256']:
                raise ConversionError('The source or the accepted STEP changed before staging.')
        write_volume_summary(directory, report)
    except Exception as exc:
        traceback.print_exc()
        report = finalize_desktop_volume(directory, source_path, options, stopped_reason=_reason(exc))
    _json(stage / 'result.json', {'report': report})
    return 2 if report['status'] == 'rejected' else 0


def main(argv=None):
    """Command line: run one rebuild in a watched worker process. Exit 0 complete, 3 partial, 2 refused."""
    arguments = sys.argv[1:] if argv is None else list(argv)
    if len(arguments) == 2 and arguments[0] == '--_worker':
        return _worker(filesystem_path(arguments[1], reserve=60))
    if sys.stdout is None:                     # the packaged app is a windowed program with no console
        sys.stdout = open(os.devnull, 'w', encoding='utf-8')
    if sys.stderr is None:
        sys.stderr = open(os.devnull, 'w', encoding='utf-8')
    cli = parser()
    options = vars(cli.parse_args(arguments))
    analyze = options.pop('analyze')
    step_output = options.pop('step_output')
    force = options.pop('force')
    options.update(method='rebuild', surface='none')
    try:
        _validate_options(options)
    except ConversionError as exc:
        cli.error(str(exc))
    source = filesystem_path(options.pop('stl'))
    directory = filesystem_path(options.pop('output_dir'), reserve=60)
    if not source.is_file():
        cli.error(f'Source STL does not exist: {source}')
    from .mesh_formats import format_of

    if format_of(source) is None:
        cli.error('Choose a mesh source: STL, 3MF, OBJ, PLY, AMF, or a faceted STEP or IGES.')
    destination, previous = None, None
    if step_output is not None and not analyze:
        destination = filesystem_path(step_output)
        if destination.suffix.lower() not in ('.step', '.stp'):
            cli.error('--step-output must end in .step or .stp.')
        try:
            validate_output_paths(source, destination)
            previous = output_snapshot(destination)
        except ValueError as exc:
            cli.error(str(exc))
        if any(previous) and not force:
            cli.error('The STEP output or its companion report already exists. Use --force to replace it.')
    try:
        directory.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        cli.error(f'Choose a new output folder: {exc}')
    request = {**options, 'stl': str(source), 'analyze': analyze}
    _json(directory / 'request.json', request)
    report_path = directory / 'report.json'
    try:
        process, stop_reason = run_worker(
            'flatface.rebuild', ('--_worker', directory), directory / 'worker.log',
            timeout=options['timeout_seconds'] + reduce_seconds(options), memory_bytes=options['memory_mib'] * 1024**2,
            frozen_arguments=('--_rebuild-case', directory),
            relaxed=Reducing(report_path) if options.get('reduce_faces') else None)
    except OSError as exc:
        process, stop_reason = {}, f'Could not start the worker: {exc}'
    worker_report = None
    if not stop_reason and report_path.exists() and process.get('worker_exit_code') in (0, 2):
        try:
            worker_report = json.loads(report_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            worker_report = None
    if worker_report is None and not stop_reason:
        stop_reason = f'The worker exited before completing ({process.get("worker_exit_code")}).'
    report = finalize_desktop_volume(directory, source, {**options, 'stl': str(source)}, stopped_reason=stop_reason,
                                     worker_report=worker_report, process_metrics=process,
                                     publication_destination=destination)
    if report['status'] == 'accepted' and destination is not None:
        publication = {'status': 'published', 'destination': str(destination),
                       'sha256': report['artifacts']['result']['sha256']}
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            publish_step(source, directory / 'result.step', destination,
                         {**report, 'publication': publication, 'diagnostics_folder': str(directory)},
                         expected_outputs=previous, expected_source_sha256=report['source']['sha256'],
                         expected_step_sha256=report['artifacts']['result']['sha256'])
        except (OSError, ValueError) as exc:
            publication.update(status='failed', error=str(exc))
        report['publication'] = publication
        _json(report_path, report)
        write_volume_summary(directory, report)
    for line in format_rebuild_report(report):
        print(line)
    print(f'{report["status"]}. Report: {report_path}')
    if report['status'] == 'rejected' or report.get('publication', {}).get('status') == 'failed':
        return 2
    return 3 if report['status'] == 'diagnostics_only' else 0


if __name__ == '__main__':
    # Windows redirected consoles can use a legacy code page for stdout.
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='backslashreplace')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(errors='backslashreplace')
    raise SystemExit(main())
