"""Benchmark Demeshify's direct planar route on three planar rectangular solids on Windows."""

import argparse
import ctypes
import json
import os
import platform
import subprocess
import sys
import tempfile
from ctypes import wintypes
from pathlib import Path
from time import perf_counter


def export_subdivided_box(path, subdivisions):
    """Create a 40 × 25 × 8 mm STL with 12 * subdivisions**2 triangles."""
    import numpy as np
    import trimesh

    side_lengths = (40.0, 25.0, 8.0)
    coordinates = [np.linspace(0, length, subdivisions + 1) for length in side_lengths]
    grid_shape = (subdivisions + 1,) * 2
    ids = np.arange(np.prod(grid_shape)).reshape(grid_shape)
    a = ids[:-1, :-1].ravel()
    b = ids[1:, :-1].ravel()
    c = ids[1:, 1:].ravel()
    d = ids[:-1, 1:].ravel()
    triangles = np.concatenate((np.column_stack((a, b, c)), np.column_stack((a, c, d))))
    vertices = []
    faces = []

    for axis, length in enumerate(side_lengths):
        u_axis, v_axis = (axis + 1) % 3, (axis + 2) % 3
        u, v = np.meshgrid(coordinates[u_axis], coordinates[v_axis], indexing='ij')
        for lower in (True, False):
            points = np.empty((ids.size, 3))
            points[:, axis] = 0.0 if lower else length
            points[:, u_axis] = u.ravel()
            points[:, v_axis] = v.ravel()
            oriented = triangles[:, ::-1] if lower else triangles
            faces.append(oriented + len(vertices) * ids.size)
            vertices.append(points)

    mesh = trimesh.Trimesh(vertices=np.concatenate(vertices), faces=np.concatenate(faces), process=False)
    mesh.export(path)


def peak_working_set():
    """Return the lifetime peak resident memory reported by the Windows kernel."""
    class MemoryCounters(ctypes.Structure):
        _fields_ = [
            ('cb', wintypes.DWORD),
            ('PageFaultCount', wintypes.DWORD),
            ('PeakWorkingSetSize', ctypes.c_size_t),
            ('WorkingSetSize', ctypes.c_size_t),
            ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
            ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
            ('PagefileUsage', ctypes.c_size_t),
            ('PeakPagefileUsage', ctypes.c_size_t),
        ]

    get_process = ctypes.WinDLL('kernel32', use_last_error=True).GetCurrentProcess
    get_process.argtypes = ()
    get_process.restype = wintypes.HANDLE
    get_memory = ctypes.WinDLL('psapi', use_last_error=True).GetProcessMemoryInfo
    get_memory.argtypes = (wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD)
    get_memory.restype = wintypes.BOOL

    counters = MemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    if not get_memory(get_process(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.PeakWorkingSetSize


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')


def measure_phase(phase, source, result_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from flatface import convert, inspect

    if phase == 'analyze':
        report = inspect(source)
    else:
        report = convert(source, source.with_suffix('.step'))

    write_json(result_path, {
        'phase': phase,
        'stl_triangles': report.input_triangles,
        'step_faces': report.output_cad_faces,
        'operation_seconds': report.elapsed_seconds,
        'peak_working_set_bytes': peak_working_set(),
        'validated_solid': report.output_valid if phase == 'build' else None,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path, help='Output JSON path')
    parser.add_argument('--measure-phase', nargs=2, metavar=('PHASE', 'STL'), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.name != 'nt':
        parser.error('Windows is required for the working-set measurements.')
    if args.measure_phase:
        phase, source = args.measure_phase
        measure_phase(phase, Path(source), args.report)
        return

    script = Path(__file__).resolve()
    measurements = []
    with tempfile.TemporaryDirectory(prefix='flatface-benchmark-') as staging:
        staging = Path(staging)
        for subdivisions in (29, 91, 158):
            source = staging / f'box-{subdivisions}.stl'
            export_subdivided_box(source, subdivisions)
            for phase in ('analyze', 'build'):
                print(f'{phase.title()} {12 * subdivisions ** 2:,} STL triangles', flush=True)
                result_path = staging / f'{subdivisions}-{phase}.json'
                started = perf_counter()
                subprocess.run([sys.executable, str(script), str(result_path),
                                '--measure-phase', phase, str(source)], check=True)
                total_seconds = round(perf_counter() - started, 3)
                result = json.loads(result_path.read_text(encoding='utf-8'))
                if result['step_faces'] != 6 or (phase == 'build' and not result['validated_solid']):
                    raise RuntimeError(f'Unexpected geometry benchmark result: {result}')
                measurements.append({**result, 'process_seconds': total_seconds})

    args.report.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.report, {
        'fixture': '40 × 25 × 8 mm rectangular solid with regular coplanar triangulation on each face',
        'windows_version': platform.platform(),
        'architecture': platform.machine(),
        'processor': platform.processor(),
        'logical_processors': os.cpu_count(),
        'python': platform.python_version(),
        'measurements': measurements,
    })


if __name__ == '__main__':
    main()
