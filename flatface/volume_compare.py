"""Coordinate separate workflow processes on one STL."""

from __future__ import annotations

import csv
import json
import os
from time import perf_counter

from ._volume_runtime import contain_comparison_children, peak_working_set, run_worker
from .volume import _hash, _json
from flatface_files import filesystem_path


COMPARISON_CASES = (
    ('direct', 'direct', 'none'),
    ('exact-refill', 'exact', 'none'),
    ('occupancy', 'occupancy', 'none'),
    ('signed-distance', 'sdf', 'none'),
    ('exact-merge', 'exact', 'exact'),
    ('near-planar-fit', 'exact', 'approximate'),
)


def _case_summary(path, name, report):
    stages = report.get('stages', {})
    baseline = stages.get('direct_planar_conversion', {})
    source = stages.get('source', {})
    comparison = stages.get('comparison', {})
    topology = comparison.get('topology', {})
    geometry = stages.get('surface_processing', {})
    sampled = stages.get('sampled_negative_and_refill', {})
    contour = sampled.get('stages', {}).get('contour') or {}
    distances = comparison.get('surface_distance_mm') or contour.get('sampled_distances') or {}
    forward = distances.get('source_to_output') or distances.get('source_to_contour', {})
    reverse = distances.get('output_to_source') or distances.get('contour_to_source', {})
    accepted = report.get('accepted_step')
    values = [direction['max_mm'] for direction in (forward, reverse) if 'max_mm' in direction]
    return {
        'case': name,
        'method': report['method'],
        'surface': report['surface'],
        'status': report['status'],
        'input_triangles': source.get('input_triangles', baseline.get('input_triangles')),
        'step_faces': topology.get('faces', baseline.get('output_cad_faces')),
        'step_edges': topology.get('edges'),
        'step_volume_mm3': topology.get('volume_mm3', baseline.get('output_volume_mm3')),
        'volume_change_percent': geometry.get('volume_delta_percent', baseline.get('volume_change_percent')),
        'step_bytes': (path / accepted).stat().st_size if accepted else None,
        'contour_triangles': contour.get('triangles'),
        'contour_physical_volume_mm3': contour.get('physical_volume_mm3'),
        'contour_volume_error_percent': contour.get('volume_error_percent'),
        'maximum_sampled_distance_mm': max(values, default=None),
        'source_p95_mm': forward.get('p95_mm'),
        'source_p99_mm': forward.get('p99_mm'),
        'output_p95_mm': reverse.get('p95_mm'),
        'output_p99_mm': reverse.get('p99_mm'),
        'max_vertex_move_mm': geometry.get('max_vertex_move_mm', baseline.get('max_vertex_move_mm')),
        'elapsed_seconds': report.get('process_elapsed_seconds'),
        'worker_elapsed_seconds': report.get('worker_elapsed_seconds'),
        'worker_peak_working_set_bytes': report.get('worker_peak_working_set_bytes'),
        'worker_process_id': report.get('worker_process_id'),
        'worker_exit_code': report.get('worker_exit_code'),
        'accepted_step': f'{name}/{accepted}' if accepted else None,
        'report': f'{name}/report.json',
        'message': report.get('error') or ' | '.join(report.get('rejection_reasons', ())),
    }


def _read_case_report(case, settings, process, stopped_reason):
    path = case / 'report.json'
    try:
        result = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        result = {
            'report_version': 1,
            'method': settings['method'],
            'surface': settings['surface'],
            'source': {'path': settings['stl'], 'units': settings['units']},
            'status': 'running',
            'accepted_step': None,
        }

    exit_code = process['worker_exit_code']
    expected = ('rejected',) if exit_code == 2 else ('accepted', 'diagnostics_only') if exit_code == 0 else ()
    if result.get('status') not in expected:
        stopped_reason = stopped_reason or f'The case worker exited before completing (exit {exit_code}).'
    elif result.get('worker_process_id') != process['worker_process_id']:
        stopped_reason = stopped_reason or 'The case report did not come from its launched worker process.'

    peaks = (
        result.get('worker_peak_working_set_bytes'),
        process.get('parent_observed_peak_bytes'),
    )
    result.update(process, worker_peak_working_set_bytes=max(
        (value for value in peaks if value is not None), default=None,
    ))
    budget_reason = None
    if (result['worker_peak_working_set_bytes'] is not None
            and result['worker_peak_working_set_bytes'] > settings['memory_mib'] * 1024**2):
        budget_reason = f'Worker exceeded the {settings["memory_mib"]} MiB memory watchdog.'
        stopped_reason = stopped_reason or budget_reason
    if stopped_reason:
        result.update(status='rejected', accepted_step=None, error=stopped_reason)
    _json(path, result)
    return result, budget_reason


def _write_csv(directory, rows):
    destination = directory / 'comparison.csv'
    temporary = directory / 'comparison.csv.incomplete'
    try:
        with temporary.open('x', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def compare_volume(directory, options):
    """Write a comparison and all case reports under a new diagnostics directory."""
    directory = filesystem_path(directory, reserve=96)
    source = filesystem_path(options['stl'])
    report_path = directory / 'report.json'
    report = {
        'report_version': 1,
        'method': 'compare',
        'surface': 'none',
        'status': 'running',
        'source': {'path': str(source), 'units': options['units']},
        'options': {key: value for key, value in options.items() if key != 'stl'},
        'last_stage': 'source_checksum',
        'stages': {},
        'artifacts': {},
        'accepted_step': None,
        'comparison_cases': [],
        'notes': ('Each row records an independent worker process. Elapsed time includes worker startup. '
                  'The comparison memory watchdog samples the combined coordinator and active worker working sets.'),
    }
    started = perf_counter()
    _json(report_path, report)
    try:
        contain_comparison_children()
        source_hash = _hash(source)
        timeout = options['timeout_seconds']
        memory_bytes = options['memory_mib'] * 1024**2
        report['source']['sha256'] = source_hash
        rows = report['comparison_cases']
        for name, method, surface in COMPARISON_CASES:
            report['last_stage'] = f'compare_{name}'
            _json(report_path, report)
            case = directory / name
            case.mkdir()
            settings = {
                **options,
                'method': method,
                'surface': surface,
                'pitch_mm': options['pitch_mm'] if method in ('occupancy', 'sdf') else None,
                'angle_deg': options['angle_deg'] if surface == 'approximate' else None,
                'distance_mm': options['distance_mm'] if surface == 'approximate' else None,
            }
            _json(case / 'request.json', settings)

            def record_active_case(pid):
                report['active_case'] = {'name': name, 'worker_process_id': pid}
                _json(report_path, report)

            remaining = timeout - (perf_counter() - started)
            if remaining <= 0:
                raise RuntimeError(f'The comparison exceeded the {timeout:g} second time budget.')
            process, stopped_reason = run_worker(
                'flatface.volume', ('--_worker', case), case / 'worker.log',
                timeout=remaining, memory_bytes=memory_bytes,
                frozen_arguments=('--_volume-case', case), nested=True, on_start=record_active_case,
            )
            result, budget_reason = _read_case_report(case, settings, process, stopped_reason)
            stopped_reason = stopped_reason or budget_reason
            case_hash = result.get('source', {}).get('sha256')
            if (case_hash is not None and case_hash != source_hash) or _hash(source) != source_hash:
                result.update(status='rejected', accepted_step=None, error='The STL changed during comparison.')
                _json(case / 'report.json', result)
                stopped_reason = result['error']
            rows.append(_case_summary(case, name, result))
            combined_peak = process['comparison_observed_peak_working_set_bytes']
            if combined_peak is not None:
                report['comparison_observed_peak_working_set_bytes'] = max(
                    combined_peak, report.get('comparison_observed_peak_working_set_bytes', 0),
                )
            report.pop('active_case')
            _json(report_path, report)
            # This is an atomic snapshot of the completed rows. It stays useful
            # even when the desktop stops the comparison between cases.
            _write_csv(directory, rows)
            if stopped_reason:
                raise RuntimeError(stopped_reason)
            if perf_counter() - started > timeout:
                raise RuntimeError(f'The comparison exceeded the {timeout:g} second time budget.')
        report['status'] = 'diagnostics_only'
    except (OSError, RuntimeError, ValueError) as exc:
        report['status'] = 'rejected'
        report['error'] = str(exc)
    destination = directory / 'comparison.csv'
    if destination.is_file():
        report['artifacts']['comparison'] = {
            'path': destination.name, 'bytes': destination.stat().st_size, 'sha256': _hash(destination)
        }
    report['worker_elapsed_seconds'] = round(perf_counter() - started, 4)
    report['worker_peak_working_set_bytes'] = peak_working_set()
    _json(report_path, report)
    return report

