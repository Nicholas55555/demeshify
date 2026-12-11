"""Run the volume-first STL workflow from the CLI or an isolated desktop worker."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sys
import traceback
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO
from pathlib import Path
from time import perf_counter

from flatface_files import filesystem_path
from flatface_volume_runtime import (
    finalize_desktop_volume,
    peak_working_set,
    write_volume_json as _json,
    write_volume_summary,
)
from . import ConversionError, Options, convert
from ._volume_runtime import run_worker


_DEFAULT_OPTIONS = {
    'method': 'exact',
    'surface': 'none',
    'margin_mm': 3.0,
    'pitch_mm': None,
    'probe': (),
    'angle_deg': None,
    'distance_mm': None,
    'max_triangles': 4000,
    'max_faces': 4000,
    'max_grid_points': 2_000_000,
    'timeout_seconds': 120.0,
    'memory_mib': 1536,
}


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


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise argparse.ArgumentTypeError('Expected a finite coordinate in mm.')
    return number


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('stl', type=Path, help='Original STL, read only')
    cli.add_argument('--units', choices=('mm', 'in'), required=True, help='Units of the STL coordinates')
    cli.add_argument('--output-dir', type=Path, required=True, help='New directory for this experiment')
    cli.add_argument('--method', choices=('exact', 'occupancy', 'sdf', 'direct'), default='exact',
                     help='Volume representation, or direct for the established planar baseline (default: exact)')
    cli.add_argument('--surface', choices=('none', 'exact', 'approximate'), default='none',
                     help='Optional processing after exact positive recovery')
    cli.add_argument('--margin-mm', type=_positive_float, default=3.0,
                     help='Enclosure clearance per side in mm (default: 3)')
    cli.add_argument('--pitch-mm', type=_positive_float, default=None,
                     help='Sampled grid spacing in mm (default for sampled methods: 0.5)')
    cli.add_argument('--probe', type=_finite_float, nargs=3, action='append', default=[],
                     metavar=('X', 'Y', 'Z'), help='Repeatable feature test point in mm')
    cli.add_argument('--angle-deg', type=_positive_float, help='Explicit near-plane normal tolerance')
    cli.add_argument('--distance-mm', type=_positive_float, help='Explicit near-plane displacement limit')
    cli.add_argument('--max-triangles', type=_positive_int, default=4000, help='Input triangle cap (default: 4000)')
    cli.add_argument('--max-faces', type=_positive_int, default=4000, help='Final STEP face cap (default: 4000)')
    cli.add_argument('--max-grid-points', type=_positive_int, default=2_000_000,
                     help='Sampled volume grid cap (default: 2000000)')
    cli.add_argument('--timeout-seconds', type=_positive_float, default=120,
                     help='Worker wall-clock limit (default: 120)')
    cli.add_argument('--memory-mib', type=_positive_int, default=1536,
                     help='Worker peak working-set watchdog on Windows and Linux (default: 1536)')
    return cli


def _validate_options(options):
    method, surface = options['method'], options['surface']
    if options.get('units') not in ('mm', 'in'):
        raise ConversionError('Choose the source STL coordinate units, mm or in.')
    if method not in ('exact', 'occupancy', 'sdf', 'direct', 'compare'):
        raise ConversionError('Choose exact, occupancy, or signed-distance volume representation.')
    if surface not in ('none', 'exact', 'approximate'):
        raise ConversionError('Choose none, exact, or approximate surface processing.')
    if method != 'exact' and surface != 'none':
        raise ConversionError('Optional surface processing requires exact solid recovery.')
    if method in ('exact', 'direct') and options['pitch_mm'] is not None:
        raise ConversionError('Grid pitch applies to occupancy and signed distance.')
    for key in ('max_triangles', 'max_faces', 'max_grid_points', 'memory_mib'):
        value = options[key]
        if type(value) is not int or value <= 0:
            raise ConversionError(f'{key.replace("_", " ").capitalize()} must be a positive integer.')
    for key in ('margin_mm', 'timeout_seconds', 'pitch_mm', 'angle_deg', 'distance_mm'):
        value = options[key]
        if value is None and key in ('pitch_mm', 'angle_deg', 'distance_mm'):
            continue
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise ConversionError(f'{key.replace("_", " ").capitalize()} must be positive and finite.')
    angle, distance = options['angle_deg'], options['distance_mm']
    if surface == 'approximate' or method == 'compare':
        if angle is None or distance is None:
            raise ConversionError('Approximate fitting requires both normal angle and maximum movement.')
        if angle > 15 or distance > 1:
            raise ConversionError('Approximation limits are 15 degrees and 1 mm.')
    elif angle is not None or distance is not None:
        raise ConversionError('Explicit fit tolerances require approximate surface processing.')
    if not isinstance(options['probe'], (list, tuple)) or any(
        not isinstance(point, (list, tuple)) or len(point) != 3
        or any(type(value) not in (int, float) or not math.isfinite(value) for value in point)
        for point in options['probe']
    ):
        raise ConversionError('Each feature probe needs three finite coordinates in millimeters.')


def _hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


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


def _public_report(data):
    return {key: value for key, value in data.items() if not key.startswith('_')}


def _write_step(data, name, shape):
    from .volume_exact import checked_step_bytes

    payload = checked_step_bytes(shape)
    path = data['_report_path'].parent / f'{name}.step'
    _write_artifact(data, name, path, lambda temporary: temporary.write_bytes(payload))
    return path.name


def _write_artifact(data, name, path, write):
    temporary = path.with_name(path.name + '.incomplete')
    try:
        write(temporary)
        metadata = {'path': path.name, 'bytes': temporary.stat().st_size, 'sha256': _hash(temporary)}
        os.replace(temporary, path)
        data['artifacts'][name] = metadata
    finally:
        temporary.unlink(missing_ok=True)


def _direct(data, source_path, options):
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    from .volume_exact import load_source
    from .volume_processing import measure_surface_error

    destination = data['_report_path'].parent / 'direct.step'
    planar = Options(units_to_mm=25.4 if options['units'] == 'in' else 1.0,
                     max_faces=options['max_faces'], max_triangles=options['max_triangles'])
    report = _measure(data, 'direct_planar_conversion', lambda: convert(source_path, destination, planar))
    data['stages']['direct_planar_conversion'] = asdict(report)
    data['artifacts']['direct'] = {
        'path': destination.name, 'bytes': destination.stat().st_size, 'sha256': _hash(destination),
    }

    def measure_direct():
        # Direct conversion already checked its STEP. Apply the research metrics
        # independently on the exact same STL and STEP for fair comparison.
        original = load_source(source_path, units=options['units'], max_triangles=options['max_triangles'])
        reader = STEPControl_Reader()
        with BytesIO(destination.read_bytes()) as payload:
            if reader.ReadStream(destination.name, payload) != IFSelect_RetDone or reader.TransferRoots() != 1:
                raise ConversionError('Could not read the direct baseline back for comparison.')
        return _compare_step(original, reader.OneShape(), options['probe'], measure_surface_error)

    data['stages']['comparison'] = _measure(data, 'comparison', measure_direct)
    return destination.name


def _compare_step(source, shape, probes, distance_measure):
    from .volume_exact import classify, shape_metrics

    return {
        'topology': shape_metrics(shape),
        'surface_distance_mm': distance_measure(source, shape),
        'test_points': [
            {'point_mm': point, 'source': classify(source.shape, point), 'result': classify(shape, point)}
            for point in probes
        ],
    }


def _exact(data, source, options):
    from .volume_exact import enclose, recover_exact
    from .volume_processing import process_surface

    if options['surface'] == 'none' and source.metrics['faces'] > options['max_faces']:
        raise ConversionError('The faceted recovery would exceed the final STEP face cap. No STEP was exported.')
    enclosure = _measure(data, 'enclosure', lambda: enclose(source, options['margin_mm']))
    data['stages']['enclosure'] = enclosure.metrics
    recovery = _measure(data, 'negative_and_refill', lambda: recover_exact(
        source, enclosure, probes=options['probe']))
    data['stages']['negative_and_refill'] = recovery.metrics

    def save_diagnostics():
        _write_step(data, 'source-faceted', source.shape)
        _write_step(data, 'negative-mold', recovery.mold)
        return _write_step(data, 'recovered', recovery.positive)

    baseline = _measure(data, 'write_exact_diagnostics', save_diagnostics)
    result = _measure(data, 'surface_processing', lambda: process_surface(
        source, recovery, mode=options['surface'], angle_deg=options['angle_deg'],
        distance_mm=options['distance_mm'], probes=options['probe'], max_faces=options['max_faces']))
    data['stages']['surface_processing'] = result.metrics
    data['stages']['comparison'] = {
        'topology': result.metrics['processed'],
        'surface_distance_mm': result.metrics['surface_error'],
        'test_points': result.metrics['probes'],
    }
    if options['surface'] == 'none':
        return baseline
    return _measure(data, 'write_result', lambda: _write_step(data, 'result', result.shape))


def _sampled(data, source, options):
    from .volume_sampled import sample_volume

    result = _measure(data, 'sampled_negative_and_refill', lambda: sample_volume(
        source, representation=options['method'], margin_mm=options['margin_mm'],
        pitch_mm=options['pitch_mm'] or 0.5, max_grid_points=options['max_grid_points'],
        test_points=options['probe']))
    data['stages']['sampled_negative_and_refill'] = result.report

    def save_diagnostics():
        fields = data['_report_path'].parent / 'volume-fields.npz'
        _write_artifact(data, 'volume-fields', fields, result.save_fields)
        if result.contour is not None:
            contour = data['_report_path'].parent / 'diagnostic-contour.stl'
            _write_artifact(data, 'diagnostic-contour', contour, result.save_contour)

    _measure(data, 'write_sampled_diagnostics', save_diagnostics)
    return result.report['status'], result.report.get('rejection_reasons', [])


def _software_versions():
    software = {'python': sys.version.split()[0]}
    for distribution, module_name in (('cadquery-ocp', 'OCP'), ('trimesh', 'trimesh'),
                                      ('numpy', 'numpy'), ('scipy', 'scipy'), ('vtk', 'vtk')):
        try:
            software[distribution] = version(distribution)
        except PackageNotFoundError:
            software[distribution] = getattr(sys.modules.get(module_name), '__version__', None)
    return software


def _preflight(data, mesh, options, analyze):
    """Screen known costs before sewing each triangle into a CAD face."""
    method, surface = options['method'], options['surface']
    triangle_count = len(mesh.faces)
    bounds = mesh.bounds
    exact_upper_bound = triangle_count if method in ('exact', 'compare') else None
    over_face_cap = method == 'exact' and surface == 'none' and triangle_count > options['max_faces']
    analysis = {
        'input_triangles': triangle_count,
        'source_bounds_mm': bounds.tolist(),
        'projected_face_upper_bound': exact_upper_bound,
        'over_face_cap': over_face_cap,
        'warnings': [],
    }
    data['stages']['analysis'] = analysis
    # A screening estimate based on the bundled CAD runtime plus per-facet
    # and per-cell allocations. Kernel scratch usage remains job-dependent.
    estimate = 320 * 1024**2 + 96 * 1024 * triangle_count
    if method in ('occupancy', 'sdf', 'compare'):
        from .volume_sampled import _grid

        pitch = options['pitch_mm'] or 0.5
        center = bounds[0] + (bounds[1] - bounds[0]) / 2
        _, _, grid = _grid(bounds, center, pitch, options['margin_mm'], options['max_grid_points'])
        estimate += grid['points'] * (40 if method in ('sdf', 'compare') else 24)
        analysis['grid'] = grid
        analysis['warnings'].append(f'Sampling may miss holes or walls less than {3 * pitch:.6g} mm across.')
        if min(bounds[1] - bounds[0]) < 3 * pitch:
            analysis['warnings'].append('The thinnest overall dimension spans fewer than three grid cells.')
    analysis['estimated_working_set_bytes'] = estimate
    analysis['warnings'].append('The memory estimate is approximate. The worker also monitors actual peak memory.')
    if over_face_cap:
        message = 'The faceted recovery would exceed the final STEP face cap.'
        analysis['warnings'].append(message)
        if not analyze:
            raise ConversionError(message + ' No STEP was exported.')
    if estimate > options['memory_mib'] * 1024**2:
        raise ConversionError('Estimated working set exceeds the memory budget before CAD construction. '
                              'Use a lower-facet STL, a coarser sampled pitch, or raise the budget.')


def _analyze(data, source, options):
    from .volume_exact import classify, enclose

    if options['method'] in ('exact', 'compare'):
        enclosure = _measure(data, 'enclosure', lambda: enclose(source, options['margin_mm']))
        data['stages']['enclosure'] = enclosure.metrics
    if options['probe']:
        data['stages']['analysis']['source_probes'] = [
            {'point_mm': point, 'source': classify(source.shape, point)}
            for point in options['probe']
        ]
    data['stages']['analysis']['warnings'].append(
        'Preflight validates the source and screens costs. Recovery, surface fitting, and STEP validation run on Build.')


def execute_volume(directory, options, *, analyze=False):
    """Run one volume experiment in the current process and persist its report."""
    from .volume_exact import load_source

    directory = filesystem_path(directory, reserve=60)
    if any(entry.name not in ('request.json', 'worker.log') for entry in directory.iterdir()):
        raise ConversionError('Choose a new diagnostics directory for this volume run.')
    options = {**_DEFAULT_OPTIONS, **options}
    source_path = filesystem_path(options['stl'])
    data = {
        'report_version': 1,
        'status': 'running',
        'source': {'path': str(source_path), 'units': options.get('units')},
        'worker_process_id': os.getpid(),
        'method': options['method'],
        'surface': options['surface'],
        'options': json.loads(json.dumps({key: value for key, value in options.items() if key != 'stl'}),
                              parse_constant=str),
        'software': _software_versions(),
        'stages': {},
        'stage_performance': {},
        'artifacts': {},
        'accepted_step': None,
        '_report_path': directory / 'report.json',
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
        data['source']['sha256'] = _measure(data, 'source_checksum', lambda: _hash(source_path))
        status, step = 'accepted', None
        if options['method'] == 'direct':
            step = _direct(data, source_path, options)
        else:
            source = _measure(data, 'validated_source', lambda: load_source(
                source_path, units=options['units'], max_triangles=options['max_triangles'],
                preflight=lambda mesh: _preflight(data, mesh, options, analyze)))
            data['stages']['source'] = source.metrics
            if analyze:
                _analyze(data, source, options)
                status = 'analysis_complete'
            elif options['method'] == 'exact':
                step = _exact(data, source, options)
            else:
                status, reasons = _sampled(data, source, options)
                data['rejection_reasons'] = reasons
        if _hash(source_path) != data['source']['sha256']:
            raise ConversionError('The source file changed during the experiment.')
        data['status'], data['accepted_step'] = status, step
    except Exception as exc:
        data['status'] = 'rejected'
        data['error'] = str(exc) or type(exc).__name__
        traceback.print_exc()
    data['worker_elapsed_seconds'] = round(perf_counter() - started, 4)
    data['worker_peak_working_set_bytes'] = peak_working_set()
    report = _public_report(data)
    _json(data['_report_path'], report)
    return report


def _worker(directory):
    options = json.loads((directory / 'request.json').read_text(encoding='utf-8'))
    report = execute_volume(directory, options)
    return 2 if report['status'] == 'rejected' else 0


def run_desktop_volume(request_path, request):
    """Execute a desktop volume job in the existing isolated app worker."""
    stage = filesystem_path(request_path.parent, reserve=80)
    source_path = filesystem_path(request['source'])
    options = {**_DEFAULT_OPTIONS, **request['volume'], 'stl': str(source_path)}
    analyze = bool(request['analyze'])
    if request.get('volume_directory'):
        directory = filesystem_path(request['volume_directory'], reserve=80)
        if not directory.is_dir() or any(directory.iterdir()):
            raise ConversionError('Choose a new empty diagnostics directory for this job.')
    else:
        directory = stage / 'volume'
        directory.mkdir()

    try:
        if options['method'] == 'compare' and not analyze:
            from .volume_compare import compare_volume

            _validate_options(options)
            _json(directory / 'request.json', {**options, 'analyze': False})
            report = compare_volume(directory, options)
        else:
            report = execute_volume(directory, options, analyze=analyze)
        if report['status'] == 'accepted':
            name = report['accepted_step']
            if name not in ('recovered.step', 'result.step'):
                raise ConversionError('The volume worker did not identify a valid accepted STEP artifact.')
            artifact = report['artifacts'][Path(name).stem]
            staged_step = stage / 'result.step'
            with (directory / name).open('rb') as original, staged_step.open('xb') as output:
                shutil.copyfileobj(original, output)
            if _hash(staged_step) != artifact['sha256'] or _hash(source_path) != report['source']['sha256']:
                raise ConversionError('The source or accepted diagnostic STEP changed before staging.')
        write_volume_summary(directory, report)
    except Exception as exc:
        traceback.print_exc()
        report = finalize_desktop_volume(directory, source_path, options,
                                         stopped_reason=str(exc) or type(exc).__name__)
    _json(stage / 'result.json', {'report': report})
    return 2 if report['status'] == 'rejected' else 0


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) == 2 and arguments[0] == '--_worker':
        return _worker(filesystem_path(arguments[1], reserve=60))
    cli = parser()
    options = cli.parse_args(arguments)
    try:
        _validate_options(vars(options))
    except ConversionError as exc:
        cli.error(str(exc))
    source = filesystem_path(options.stl)
    directory = filesystem_path(options.output_dir, reserve=60)
    if not source.is_file():
        cli.error(f'Source STL does not exist: {source}')
    from .mesh_formats import format_of

    if format_of(source) is None:
        cli.error('Choose a mesh source: STL, 3MF, OBJ, PLY, AMF, or a faceted STEP or IGES.')
    try:
        directory.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        cli.error(f'Choose a new output directory: {exc}')
    request_path = directory / 'request.json'
    data = {**vars(options), 'stl': str(source)}
    del data['output_dir']
    _json(request_path, data)
    report_path = directory / 'report.json'
    try:
        process, stop_reason = run_worker('flatface.volume', ('--_worker', directory), directory / 'worker.log',
                                          timeout=options.timeout_seconds, memory_bytes=options.memory_mib * 1024**2)
    except OSError as exc:
        process, stop_reason = {}, f'Could not start the worker: {exc}'
    if report_path.exists():
        report = json.loads(report_path.read_text(encoding='utf-8'))
    else:
        report = {'report_version': 1, 'method': options.method, 'surface': options.surface,
                  'source': {'path': str(source), 'units': options.units}, 'status': 'running'}
    if stop_reason or report['status'] == 'running' or process.get('worker_exit_code') not in (0, 2):
        report.update(status='rejected', accepted_step=None,
                      error=stop_reason or f'Worker exited before completing ({process.get("worker_exit_code")}).')
    report.update(process)
    _json(report_path, report)
    message = report.get('accepted_step') or report.get('error') or '; '.join(report.get('rejection_reasons', ()))
    print(f'{report["status"]}: {message or "Sampled volume diagnostics saved."}')
    print(f'Report: {report_path}')
    return 2 if report['status'] == 'rejected' else 0


if __name__ == '__main__':
    # Windows redirected consoles can use a legacy code page for stdout.
    # Reports keep the original Unicode paths in UTF-8.
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='backslashreplace')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(errors='backslashreplace')
    raise SystemExit(main())

