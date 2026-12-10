"""Generate deterministic mechanical STLs and compare the volume research modes."""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
MODES = {
    'direct': ('--method', 'direct'),
    'exact-refill': (),
    'exact-planar-merge': ('--surface', 'exact'),
    'near-planar-fit': ('--surface', 'approximate', '--angle-deg', '0.06', '--distance-mm', '0.002'),
    'occupancy': ('--method', 'occupancy'),
    'signed-distance': ('--method', 'sdf'),
}


def make_fixtures(folder):
    import cadquery as cq
    import trimesh

    def box(x=20, y=20, z=4):
        return cq.Workplane('XY').box(x, y, z)

    def plate(points, diameter, depth=None):
        return box().faces('>Z').workplane().pushPoints(points).hole(diameter, depth)

    fixtures = {}

    def cad(name, object_, probes, pitch=0.5):
        output = folder / f'{name}.stl'
        cq.exporters.export(object_, str(output), exportType='STL', tolerance=0.03, angularTolerance=0.24)
        fixtures[name] = (output, probes, pitch)

    def mesh(name, object_, probes, pitch=0.5):
        output = folder / f'{name}.stl'
        output.write_bytes(object_.export(file_type='stl'))
        fixtures[name] = (output, probes, pitch)

    cad('box', box(), [(0, 0, 0), (12, 0, 0)])
    plate_example = folder / 'one-hole.stl'
    shutil.copyfile(PROJECT / 'examples' / 'example_plate_with_hole.stl', plate_example)
    fixtures['one-hole'] = (plate_example, [(0, 0, 0), (15, 0, 0)], 0.5)
    cad('two-holes', plate([(-5, 0), (5, 0)], 5), [(-5, 0, 0), (5, 0, 0), (0, 0, 0)])
    cad('blind-hole', plate([(0, 0)], 5, depth=2.5), [(0, 0, 1), (0, 0, -1)])
    cad('sealed-void', box(20, 20, 8).cut(box(5, 5, 3)), [(0, 0, 0), (0, 0, 3)])
    cad('filleted-box', box(20, 17, 6).edges('|Z').fillet(2), [(0, 0, 0), (9.9, 8.4, 0)])
    cad('rotated-box', box(20, 14, 6).rotate((0, 0, 0), (0, 0, 1), 25), [(0, 0, 0)])
    cad('sloped-box', box(20, 14, 6).rotate((0, 0, 0), (0, 1, 0), 22), [(0, 0, 0)])
    cad('thin-wall', box(20, 20, 4).cut(box(19.1, 19.1, 8)), [(0, 0, 0), (9.8, 0, 0)], pitch=0.25)
    cad('small-hole', plate([(0, 0)], 1.2), [(0, 0, 0), (0, 5, 0)], pitch=1.0)

    # An interior vertex deviates from a planar rim by less than the benchmark's limit.
    noisy = trimesh.creation.box(extents=(20, 17, 6)).subdivide()
    center = (abs(noisy.vertices[:, 0]) < 1e-8) & (abs(noisy.vertices[:, 1]) < 1e-8) & (noisy.vertices[:, 2] > 0)
    if center.sum() != 1:
        raise RuntimeError('Could not locate the interior vertex for the noisy STL fixture.')
    noisy.vertices[center, 2] += 0.001
    mesh('noisy-near-plane', noisy, [(0, 0, 0), (0, 0, 3.01)])

    multi = trimesh.util.concatenate(
        (trimesh.creation.box(), trimesh.creation.box(transform=trimesh.transformations.translation_matrix((2, 0, 0))))
    )
    mesh('two-bodies', multi, [])
    return fixtures


def compare_job(job):
    name, mode, (source, probes, pitch), output, timeout = job
    args = [sys.executable, '-m', 'flatface.volume', str(source), '--units', 'mm',
            '--output-dir', str(output), '--timeout-seconds', str(timeout), *MODES[mode]]
    if mode in ('occupancy', 'signed-distance'):
        args += ['--pitch-mm', str(pitch)]
    for point in probes:
        args += ['--probe', *map(str, point)]
    process = subprocess.run(args, cwd=PROJECT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
    report_file = output / 'report.json'
    if not report_file.is_file():
        raise RuntimeError(f'{name}/{mode} produced no report: {process.stdout.decode(errors="replace")}')
    report = json.loads(report_file.read_text(encoding='utf-8'))
    if process.returncode not in (0, 2) or (process.returncode == 2) != (report['status'] == 'rejected'):
        raise RuntimeError(f'Unexpected return code for {name}/{mode}: {process.returncode}')

    stages = report.get('stages', {})
    comparison = stages.get('comparison', {})
    topology = comparison.get('topology', {})
    sampled = stages.get('sampled_negative_and_refill', {})
    source_data = stages.get('source', {})
    direct = stages.get('direct_planar_conversion', {})
    recovery = stages.get('negative_and_refill', {})
    contour = sampled.get('stages', {}).get('contour') or {}
    distances = comparison.get('surface_distance_mm') or contour.get('sampled_distances') or {}
    forward = distances.get('source_to_output', distances.get('source_to_contour', {}))
    reverse = distances.get('output_to_source', distances.get('contour_to_source', {}))
    step = report.get('accepted_step')
    result = {
        'fixture': name,
        'mode': mode,
        'status': report['status'],
        'input_triangles': source_data.get('input_triangles', direct.get('input_triangles')),
        'step_faces': topology.get('faces', direct.get('output_cad_faces')),
        'step_edges': topology.get('edges'),
        'step_shells': topology.get('shells'),
        'step_shell_genera': topology.get('shell_genera'),
        'step_volume_mm3': topology.get('volume_mm3', direct.get('output_volume_mm3')),
        'surface_max_mm': max(forward['max_mm'], reverse['max_mm']) if forward and reverse else None,
        'surface_p95_source_to_output_mm': forward.get('p95_mm'),
        'surface_p95_output_to_source_mm': reverse.get('p95_mm'),
        'exact_refill_faces': recovery.get('positive', {}).get('faces'),
        'sampled_contour_triangles': contour.get('triangles'),
        'sampled_contour_volume_mm3': contour.get('physical_volume_mm3'),
        'sampled_contour_raw_signed_mm3': contour.get('raw_signed_volume_mm3'),
        'sampled_occupied_cell_volume_mm3': sampled.get('stages', {}).get('recovered', {}).get('cell_volume_estimate_mm3'),
        'sampled_pitch_mm': pitch if sampled else None,
        'step_bytes': (output / step).stat().st_size if step else None,
        'worker_seconds': report.get('worker_elapsed_seconds'),
        'wall_seconds': report.get('process_elapsed_seconds'),
        'peak_working_set_bytes': report.get('worker_peak_working_set_bytes') or report.get('parent_observed_peak_bytes'),
        'note': report.get('error') or ' | '.join(report.get('rejection_reasons') or ()),
        'report': f'cases/{name}/{mode}/report.json',
    }
    print(f'{name:17} {mode:19} {result["status"]}', flush=True)
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('output_directory', type=Path, help='A new directory for fixtures, raw reports and CSV')
    cli.add_argument('--fixture', action='append', help='Only benchmark the named fixture (repeatable)')
    cli.add_argument('--mode', choices=MODES, action='append', help='Only benchmark the named mode (repeatable)')
    cli.add_argument('--jobs', type=int, choices=(1, 2), default=1, help='Concurrent cases (default: 1)')
    cli.add_argument('--timeout-seconds', type=float, default=120, help='Timeout for each worker (default: 120)')
    args = cli.parse_args()
    output = args.output_directory.resolve()
    try:
        output.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        cli.error(f'Choose a new output directory: {exc}')
    fixture_directory = output / 'fixtures'
    fixture_directory.mkdir()
    fixtures = make_fixtures(fixture_directory)
    names = list(dict.fromkeys(args.fixture or fixtures))
    missing = sorted(set(names) - fixtures.keys())
    if missing:
        cli.error(f'Unknown fixture: {", ".join(missing)}.')
    modes = list(dict.fromkeys(args.mode or MODES))
    jobs = [(name, mode, fixtures[name], output / 'cases' / name / mode, args.timeout_seconds)
            for name in names for mode in modes]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        rows = list(pool.map(compare_job, jobs))
    with (output / 'comparison.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (output / 'benchmark.json').write_text(json.dumps({
        'system': {'os': platform.platform(), 'arch': platform.machine(),
                   'cpu': platform.processor(), 'logical_processors': os.cpu_count(),
                   'python': platform.python_version(), 'concurrent_cases': args.jobs},
        'cases': rows,
    }, indent=2) + '\n', encoding='utf-8')
    print(output / 'comparison.csv')


if __name__ == '__main__':
    main()

