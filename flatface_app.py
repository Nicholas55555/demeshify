"""Desktop UI and command-line entry point for Demeshify."""

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import traceback
from dataclasses import asdict
from pathlib import Path

from flatface_desktop import (DEFAULT_FACE_LIMIT, DEFAULT_TRIANGLE_LIMIT, PRESETS, REBUILD_WORKFLOW,  # noqa: F401
                              UNITS)
from flatface_files import filesystem_path, output_snapshot, report_path, validate_output_paths


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')


def validate_report_path(custom_report, source, destination, force):
    protected = [source]
    if destination is not None:
        protected.append(destination)
    for path in protected:
        if custom_report.resolve() == path.resolve() or (
                custom_report.exists() and path.exists() and custom_report.samefile(path)):
            raise ValueError('The JSON report must use a separate path from the STL and STEP.')
    if custom_report.exists() and not force:
        raise ValueError(f'Report already exists: {custom_report}. Use --force to replace it.')


def write_cli_report(path, result, force):
    path.parent.mkdir(parents=True, exist_ok=True)
    staging_parent = filesystem_path(path.parent, reserve=40)
    with tempfile.TemporaryDirectory(prefix='.fff-', dir=staging_parent) as staging:
        pending = Path(staging) / 'report.json'
        write_json(pending, result)
        if force:
            os.replace(pending, path)
        elif os.name == 'nt':
            os.rename(pending, path)
        else:
            os.link(pending, path)


def verify_runtime(path):
    try:
        import math
        import tkinter

        import cadquery
        import numpy
        import OCP
        import scipy
        import trimesh

        volume = cadquery.Workplane('XY').box(2, 3, 4).val().Volume()
        if not math.isclose(volume, 24.0):
            raise RuntimeError(f'Unexpected CadQuery box volume: {volume}')
        result = {
            'python': sys.version.split()[0],
            'tcl': tkinter.Tcl().eval('info patchlevel'),
            'tk': tkinter.TkVersion,
            'cadquery': cadquery.__version__,
            'ocp': OCP.__version__,
            'trimesh': trimesh.__version__,
            'numpy': numpy.__version__,
            'scipy': scipy.__version__,
            'box_volume_mm3': volume,
        }
    except Exception as exc:
        write_cli_report(path, {'error': str(exc) or type(exc).__name__}, force=False)
        return 2
    write_cli_report(path, result, force=False)
    return 0


def cli():
    # The Windows GUI subsystem has no Python stdout/stderr. It still supports
    # argparse and process exit codes, and --report-json carries diagnostics.
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()
    parser = argparse.ArgumentParser(description='Demeshify, direct planar route: merge the flat regions of a mesh into STEP faces')
    parser.add_argument('input', nargs='?', help='Mesh input: STL, 3MF, OBJ, PLY, AMF, or a faceted STEP or IGES '
                                                 '(no input opens desktop UI)')
    parser.add_argument('output', nargs='?', help='Output STEP path')
    parser.add_argument('--analyze', action='store_true', help='Check complexity without constructing STEP')
    parser.add_argument('--angle', type=float, default=0.06, help='Max planar normal angle in degrees')
    parser.add_argument('--distance', type=float, default=0.002, help='Max vertex movement in mm')
    parser.add_argument('--max-faces', type=int, default=DEFAULT_FACE_LIMIT, help='Estimated STEP face limit')
    parser.add_argument('--max-triangles', type=int, default=DEFAULT_TRIANGLE_LIMIT, help='STL triangle limit')
    parser.add_argument('--units', choices=UNITS, default='mm',
                        help='Unit of each STL, OBJ or PLY coordinate (3MF, AMF, STEP and IGES state their own)')
    parser.add_argument('--report-json', help='Optional JSON result or error report')
    parser.add_argument('--force', action='store_true', help='Replace an existing STEP or report')
    parser.add_argument('--verify-runtime', metavar='JSON', help='Check bundled CAD libraries and write JSON')
    args = parser.parse_args()
    if args.verify_runtime:
        return verify_runtime(filesystem_path(args.verify_runtime))
    if not args.input:
        return launch_ui()

    safe_report = None
    try:
        source = filesystem_path(args.input)
        destination = None if args.analyze else filesystem_path(
            args.output or source.with_suffix('.demeshify.step'))
        if args.report_json:
            custom_report = filesystem_path(args.report_json)
            if destination is None or custom_report.resolve() != report_path(destination).resolve():
                validate_report_path(custom_report, source, destination, args.force)
                safe_report = custom_report

        from flatface import Options, convert, inspect

        options = Options(angle_deg=args.angle, plane_tolerance_mm=args.distance,
                          max_faces=args.max_faces, max_triangles=args.max_triangles,
                          units_to_mm=UNITS[args.units])
        if args.analyze:
            report = inspect(source, options)
        else:
            validate_output_paths(source, destination)
            previous = output_snapshot(destination)
            if any(previous) and not args.force:
                raise ValueError('STEP or companion report already exists. Use --force to replace it.')
            report = convert(source, destination, options, expected_outputs=previous)
        result = asdict(report)
        if safe_report is not None:
            write_cli_report(safe_report, result, args.force)
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        if safe_report is not None:
            try:
                write_cli_report(safe_report, {'error': str(exc)}, args.force)
            except OSError:
                pass
        print(f'Conversion stopped safely: {exc}', file=sys.stderr)
        return 2


def run_worker(request_path):
    """Run one GUI job in a process the desktop can terminate safely."""
    result_path = request_path.with_name('result.json')
    try:
        request = json.loads(request_path.read_text(encoding='utf-8'))
        if 'volume' in request:
            from flatface.volume import run_desktop_volume

            return run_desktop_volume(request_path, request)
        if 'rebuild' in request:
            from flatface.rebuild import run_desktop_rebuild

            return run_desktop_rebuild(request_path, request)
        from flatface import Options, convert, inspect

        options = Options(**request['options'])
        source = request['source']
        if request['analyze']:
            report = inspect(source, options, allow_over_cap=True)
        else:
            report = convert(source, request_path.with_name('result.step'), options)
        write_json(result_path, {'report': asdict(report)})
        return 0
    except Exception as exc:
        write_json(result_path, {'error': str(exc) or type(exc).__name__, 'details': traceback.format_exc()})
        return 2


def launch_worker(request_path, output):
    executable = sys.executable
    arguments = ['--_worker', str(request_path)]
    environment = None
    if not getattr(sys, 'frozen', False):
        arguments.insert(0, str(Path(__file__).resolve()))
        if os.name == 'nt' and sys.prefix != sys.base_prefix:
            # Invoke the actual interpreter so termination targets the CAD
            # worker itself, while preserving Python's venv lookup.
            executable = str(Path(sys.base_prefix) / 'python.exe')
            environment = {**os.environ, '__PYVENV_LAUNCHER__': sys.executable}
    return subprocess.Popen([executable, *arguments], stdin=subprocess.DEVNULL,
                            stdout=output, stderr=subprocess.STDOUT, env=environment,
                            start_new_session=os.name != 'nt',
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)


def start_ui(log_path=None):
    """The desktop window (flatface_desktop.py): one STL or many, each into a folder of its own."""
    from flatface_desktop import start_window

    start_window(log_path)


def launch_ui():
    log_path = None
    try:
        from flatface_workspace import new_log

        log_path = new_log()
        start_ui(log_path)
        return 0
    except Exception as exc:
        message = f'Demeshify could not launch: {exc}'
        if log_path is not None:
            with log_path.open('a', encoding='utf-8') as file:
                file.write(traceback.format_exc())
            message += f'\n\nLog: {log_path}'
        if sys.platform == 'win32':
            from ctypes import windll
            windll.user32.MessageBoxW(None, message, 'Demeshify', 0x10)
        elif sys.stderr is not None:
            print(message, file=sys.stderr)
        return 1


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--_worker' and sys.argv[2] == '--serve':
        from flatface.worker_pool import serve as serve_parts          # a warm worker (worker_pool.py)

        raise SystemExit(serve_parts(filesystem_path(sys.argv[3], reserve=60), run_worker))
    if len(sys.argv) == 3 and sys.argv[1] == '--_worker':
        raise SystemExit(run_worker(filesystem_path(sys.argv[2])))
    if len(sys.argv) >= 2 and sys.argv[1] == '--rebuild':
        # Prototype rebuild from the command line: Demeshify --rebuild part.stl --units mm --output-dir NEW
        if '--reduce-faces' in sys.argv:          # this process only watches its worker, for up to hours
            from flatface_watching import import_engine

            import_engine()
        from flatface.rebuild import main as rebuild_main

        raise SystemExit(rebuild_main(sys.argv[2:]))
    if getattr(sys, 'frozen', False):
        if len(sys.argv) >= 3 and sys.argv[1] == '-I':
            # A stage of Reduce faces further: its bundled scripts start one another as `<python> -I <script>`, and
            # here <python> is this app (flatface/reduce/stage.py runs only the bundled scripts)
            from flatface.reduce.stage import main as run_reduce_stage

            raise SystemExit(run_reduce_stage(sys.argv[1:]))
        if len(sys.argv) == 3 and sys.argv[1] == '--_rebuild-case':
            from flatface.rebuild import _worker as rebuild_worker

            raise SystemExit(rebuild_worker(filesystem_path(sys.argv[2], reserve=60)))
        if len(sys.argv) == 3 and sys.argv[1] == '--_rebuild-helper':
            from flatface.rebuild_helper import run as run_rebuild_helper

            raise SystemExit(run_rebuild_helper(filesystem_path(sys.argv[2], reserve=60)))
        if len(sys.argv) in (4, 5) and sys.argv[1] == '--_rebuild-helper' and sys.argv[2] == '--serve':
            from flatface.rebuild_helper import main as rebuild_helper_main     # a warm helper (helper_pool.py)

            raise SystemExit(rebuild_helper_main(['--serve', str(filesystem_path(sys.argv[3], reserve=60)),
                                                  *sys.argv[4:]]))
        if len(sys.argv) == 3 and sys.argv[1] == '--_volume-case':
            from flatface.volume import _worker

            raise SystemExit(_worker(filesystem_path(sys.argv[2], reserve=60)))
        if len(sys.argv) == 4 and sys.argv[1] == '--_smoke-gui':
            from flatface_desktop_smoke import run_frozen_smoke

            raise SystemExit(run_frozen_smoke(start_ui, filesystem_path(sys.argv[2]),
                                              filesystem_path(sys.argv[3])))
    raise SystemExit(cli())
