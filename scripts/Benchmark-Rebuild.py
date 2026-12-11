"""Run the prototype rebuild over STL files or folders and tabulate what came out.

    python scripts/Benchmark-Rebuild.py <stl or folder> ... --output NEW_FOLDER [--jobs 4]
    python scripts/Benchmark-Rebuild.py <stl or folder> ... --output NEW_FOLDER --exe path/to/Demeshify.exe
    python scripts/Benchmark-Rebuild.py <stl or folder> ... --output NEW_FOLDER --jobs 2 --warm-helpers

With --warm-helpers the script keeps one warm helper per job (flatface/helper_pool.py), as the desktop app
does for a batch, and each rebuild hands its STL-surface route to the helper of its job's slot.
--worker-mode cold or warm runs each file as the desktop app runs a part: its request goes to a worker
process started for the file (cold), or to one of the warm workers kept for the jobs (warm,
flatface/worker_pool.py). The time recorded is then the wall time from handing the file over to its end.

Each STL gets its own run folder under the output folder (report, STEP, DXF, log). The
table and summary.csv record, per file: outcome, route, face counts, largest distance from
the STL, threads found and time. Source STLs are only read.
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
OUTCOMES = {'accepted': 'complete', 'diagnostics_only': 'partial', 'analysis_complete': 'analysed',
            'rejected': 'refused'}


def collect(inputs, suffixes=('.stl',)):
    """Files named, and in a folder those with the given suffixes (STL only by default, so a benchmark over the
    usual folders keeps its 55 files even where a folder also holds 3MF copies of its parts)."""
    files = []
    for entry in map(Path, inputs):
        if entry.is_dir():
            files += sorted(path for path in entry.rglob('*') if path.suffix.lower() in suffixes)
        else:
            files.append(entry)
    return files


def run_one(index, source, arguments, pool=None):
    name = ''.join(ch if ch.isalnum() or ch in '-_.' else '_' for ch in source.stem)[:40]
    folder = arguments.output / f'{index:03d}-{name}'
    launcher = [str(arguments.exe), '--rebuild'] if arguments.exe else [sys.executable, '-m', 'flatface.rebuild']
    command = [*launcher, str(source), '--units', arguments.units,
               '--output-dir', str(folder), '--max-deviation', str(arguments.max_deviation),
               '--max-triangles', str(arguments.max_triangles), '--timeout-seconds', str(arguments.timeout_seconds),
               '--memory-mib', str(arguments.memory_mib)]
    if arguments.workers is not None:
        command += ['--workers', str(arguments.workers)]
    if arguments.threads is not None:
        command += ['--threads', str(arguments.threads)]
    if arguments.helper_min_triangles is not None:
        command += ['--helper-min-triangles', str(arguments.helper_min_triangles)]
    if arguments.warm_helper_min_triangles is not None:
        command += ['--warm-helper-min-triangles', str(arguments.warm_helper_min_triangles)]
    if arguments.analyze:
        command.append('--analyze')
    inbox = pool.acquire() if pool is not None else None
    if inbox is not None:
        command += ['--helper-inbox', inbox]
    try:
        process = subprocess.run(command, cwd=PROJECT, capture_output=True, text=True, errors='replace')
    except BaseException:
        if inbox is not None:
            pool.release(inbox, fresh=True)
        raise
    if inbox is not None:                       # after an abnormal end the helper may still be on that part
        pool.release(inbox, fresh=process.returncode not in (0, 2, 3))
    row = {'file': source.name, 'folder': folder.name, 'exit_code': process.returncode}
    try:
        report = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {**row, 'outcome': 'no report', 'note': (process.stderr or process.stdout)[-300:]}
    return row_from_report(row, report)


def rebuild_options(arguments, inbox=None):
    options = {'units': arguments.units, 'max_deviation_mm': arguments.max_deviation,
               'max_triangles': arguments.max_triangles, 'timeout_seconds': arguments.timeout_seconds,
               'memory_mib': arguments.memory_mib}
    for key in ('workers', 'threads', 'helper_min_triangles', 'warm_helper_min_triangles'):
        if getattr(arguments, key) is not None:
            options[key] = getattr(arguments, key)
    if inbox is not None:
        options['helper_inbox'] = inbox
    return options


def run_desktop(index, source, arguments, workers=None, helpers=None):
    """One file as the desktop app does a part: its request on a worker started for it, or on a warm worker."""
    sys.path.insert(0, str(PROJECT))
    from flatface.process_tree import ProcessTree

    name = ''.join(ch if ch.isalnum() or ch in '-_.' else '_' for ch in source.stem)[:40]
    folder = arguments.output / f'{index:03d}-{name}'
    stage = arguments.output / '.staging' / f'{index:03d}'
    folder.mkdir()
    stage.mkdir(parents=True)
    inbox = helpers.acquire() if helpers is not None else None
    request = {'source': str(source), 'analyze': False, 'rebuild': rebuild_options(arguments, inbox),
               'volume_directory': str(folder)}
    request_path = stage / 'job.json'
    request_path.write_text(json.dumps(request), encoding='utf-8')
    log_path = folder / 'worker.log'
    started = time.perf_counter()
    stopped, log, own_tree = None, None, None
    try:
        if workers is not None:
            job = workers.submit(request_path, log_path)
            tree = job.tree
        else:
            if arguments.exe:
                command = [str(arguments.exe), '--_worker', str(request_path)]
            else:
                command = [sys.executable, str(PROJECT / 'flatface_app.py'), '--_worker', str(request_path)]
            log = log_path.open('ab')
            own_tree = tree = ProcessTree()
            job = subprocess.Popen(command, cwd=PROJECT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                   **ProcessTree.popen_options())
            tree.add(job)
        limit = arguments.memory_mib * 1024**2
        while job.poll() is None:
            helper = helpers.memory_bytes(inbox) if inbox is not None else 0
            if time.perf_counter() - started > arguments.timeout_seconds:
                stopped = 'over the time limit'
            elif tree.memory_bytes() + helper > limit:
                stopped = 'over the memory limit'
            if stopped:
                tree.terminate()
                job.poll()
                break
            time.sleep(0.05)
        elapsed = time.perf_counter() - started
        returncode = job.poll()
    finally:
        if log is not None:
            log.close()
        if own_tree is not None:
            own_tree.close()
        if workers is not None:
            workers.finished(job, fresh=stopped is not None or job.poll() not in (0, 2, 3))
        if inbox is not None:
            helpers.release(inbox, fresh=stopped is not None)
    row = {'file': source.name, 'folder': folder.name, 'exit_code': returncode}
    try:
        report = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {**row, 'outcome': 'no report', 'note': stopped or 'no report.json'}
    row = row_from_report(row, report)
    row.update(seconds=round(elapsed, 3), note=stopped or row.get('note'))
    return row


def row_from_report(row, report):
    stages = report.get('stages', {})
    recognition, result = stages.get('recognition', {}), stages.get('result', {})
    threads = Counter(thread['designation'] for thread in recognition.get('threads', []))
    row.update(
        outcome=OUTCOMES.get(report.get('status'), report.get('status')),
        triangles=stages.get('source', {}).get('triangles'),
        direct_planar_faces=result.get('direct_planar_faces', recognition.get('direct_planar_faces')),
        route=result.get('route'), faces=result.get('faces'), face_kinds=result.get('face_kinds'),
        max_deviation_mm=result.get('max_deviation_mm'),
        sections_only_deviation_mm=stages.get('sections', {}).get('max_deviation_mm'),
        samples_beyond_limit_percent=result.get('samples_beyond_limit_percent'),
        volume_change_percent=result.get('volume_change_percent'),
        area_change_percent=(result.get('surface_area') or {}).get('total_area_change_percent'),
        area_balanced_percent=(result.get('surface_area') or {}).get('balanced_area_percent'),
        area_on_no_surface_percent=(result.get('surface_area') or {}).get('rebuilt_area_on_no_recognised_surface_percent'),
        levels_merged=stages.get('sections', {}).get('near_coincident_levels_merged'),
        surfaces=recognition.get('surfaces'), area_percent=recognition.get('area_percent'),
        extrusion_share_percent=recognition.get('extrusion_share_percent'),
        repairs=stages.get('repair', {}).get('outcomes'),
        left_alone_because=stages.get('repair', {}).get('left_alone_because'),
        whole_carve=stages.get('whole_carve', {}).get('left_alone') or stages.get('whole_carve', {}).get('error')
        or ('tried' if stages.get('whole_carve') else None),
        threads=', '.join(f'{count} x {name}' for name, count in sorted(threads.items())) or None,
        seconds=report.get('process_elapsed_seconds', report.get('worker_elapsed_seconds')),
        peak_mib=round((report.get('worker_peak_working_set_bytes') or report.get('parent_observed_peak_bytes') or 0)
                       / 1024**2),
        last_stage=report.get('last_stage'), note=report.get('error'),
        helper='; '.join(f"{item.get('process', '')}: {item.get('outcome', '')}".strip(': ')
                         for item in report.get('helpers', [])) or None,
    )
    return row


def main():
    cli = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    cli.add_argument('inputs', nargs='+', help='Mesh files (STL, 3MF, OBJ, PLY, AMF, faceted STEP or IGES) or folders')
    cli.add_argument('--formats', default='stl',
                     help='Comma-separated suffixes taken from folders (default: stl), e.g. stl,3mf')
    cli.add_argument('--output', type=Path, required=True, help='New folder for the run folders and summary.csv')
    cli.add_argument('--units', default='mm', choices=('mm', 'in', 'cm', 'm'))
    cli.add_argument('--max-deviation', type=float, default=0.1)
    cli.add_argument('--max-triangles', type=int, default=150_000)
    cli.add_argument('--timeout-seconds', type=float, default=600)
    cli.add_argument('--memory-mib', type=int, default=4096)
    cli.add_argument('--jobs', type=int, default=1, help='Files to run at once (default: 1)')
    cli.add_argument('--workers', type=int, help="Processes per file, passed to the rebuild (default: the rebuild's own)")
    cli.add_argument('--threads', type=int, help="Kernel threads per process, passed to the rebuild (default: the rebuild's own)")
    cli.add_argument('--helper-min-triangles', type=int,
                     help="Fewest triangles for a helper process, passed to the rebuild (default: the rebuild's own)")
    cli.add_argument('--warm-helpers', action='store_true',
                     help='Keep one warm helper per job and hand each rebuild to it (flatface/helper_pool.py)')
    cli.add_argument('--warm-helper-min-triangles', type=int,
                     help="Fewest triangles for the warm helper, passed to the rebuild (default: the rebuild's own)")
    cli.add_argument('--worker-mode', choices=('cli', 'cold', 'warm'), default='cli',
                     help='cli: the rebuild command line per file (default); cold: the desktop request on a worker '
                          'started for each file; warm: the desktop request on warm workers, one per job')
    cli.add_argument('--analyze', action='store_true', help='Recognise only; build nothing')
    cli.add_argument('--exe', type=Path, help='Run a packaged Demeshify.exe instead of this source tree')
    arguments = cli.parse_args()
    arguments.output = arguments.output.resolve()
    if arguments.exe is not None:
        arguments.exe = arguments.exe.resolve()
        if not arguments.exe.is_file():
            cli.error(f'Packaged application not found: {arguments.exe}')
    arguments.output.mkdir(parents=True, exist_ok=False)
    files = collect(arguments.inputs, tuple('.' + item.strip().lower().lstrip('.')
                                            for item in arguments.formats.split(',') if item.strip()))
    if not files:
        cli.error('No mesh files found.')

    def announce(row):
        kinds = row.get('face_kinds') or {}
        made = ', '.join(f'{count} {kind}' for kind, count in sorted(kinds.items(), key=lambda item: -item[1]))
        print(f"{row['file'][:32]:32} {row['outcome']:9} tris={row.get('triangles') or '-':>7} "
              f"direct={row.get('direct_planar_faces') or '-':>6} faces={row.get('faces') or '-':>5} ({made}) "
              f"route={row.get('route') or '-'} dev={row.get('max_deviation_mm')} "
              f"sections-only={row.get('sections_only_deviation_mm')} repairs={row.get('repairs') or ''} "
              f"area={row.get('area_change_percent')}% balanced={row.get('area_balanced_percent')}% "
              f"stray={row.get('area_on_no_surface_percent')}% "
              f"{('threads: ' + row['threads']) if row.get('threads') else ''} t={row.get('seconds')}s "
              f"{row.get('note') or ''}", flush=True)
        return row

    helpers = workers = None
    if arguments.warm_helpers or arguments.worker_mode != 'cli':
        sys.path.insert(0, str(PROJECT))
    if arguments.warm_helpers:
        from flatface.helper_pool import HelperPool

        program = [str(arguments.exe), '--_rebuild-helper'] if arguments.exe else None
        helpers = HelperPool(max(1, arguments.jobs), arguments.threads or 0, program=program)
    if arguments.worker_mode == 'warm':
        from flatface.worker_pool import WorkerPool

        workers = WorkerPool(max(1, arguments.jobs), program=[str(arguments.exe), '--_worker'] if arguments.exe else None)
    if arguments.worker_mode == 'cli':
        run = lambda item: announce(run_one(item[0], item[1], arguments, helpers))  # noqa: E731
    else:
        run = lambda item: announce(run_desktop(item[0], item[1], arguments, workers, helpers))  # noqa: E731
    began = time.perf_counter()
    try:
        with ThreadPoolExecutor(max(1, arguments.jobs)) as pool:
            rows = list(pool.map(run, enumerate(files, 1)))
    finally:
        if helpers is not None:
            print(f'warm helpers started {helpers.starts()} times for {max(1, arguments.jobs)} slots')
            helpers.close()
        if workers is not None:
            print(f'warm workers started {workers.starts()} times for {max(1, arguments.jobs)} slots')
            workers.close()
    print(f'wall clock {time.perf_counter() - began:.1f} s')
    tally = Counter(row['outcome'] for row in rows)
    print(f"\n{len(rows)} files: " + ', '.join(f'{count} {outcome}' for outcome, count in tally.items()))
    columns = ['file', 'outcome', 'triangles', 'direct_planar_faces', 'faces', 'face_kinds', 'route', 'max_deviation_mm',
               'sections_only_deviation_mm', 'samples_beyond_limit_percent', 'volume_change_percent',
               'area_change_percent', 'area_balanced_percent', 'area_on_no_surface_percent', 'levels_merged', 'surfaces',
               'area_percent', 'extrusion_share_percent', 'repairs', 'left_alone_because', 'whole_carve', 'threads',
               'seconds', 'peak_mib', 'last_stage', 'helper', 'note', 'folder', 'exit_code']
    with (arguments.output / 'summary.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    print(arguments.output / 'summary.csv')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
