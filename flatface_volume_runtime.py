"""Lightweight runtime checks and report publication for the volume worker."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from time import sleep

from flatface_files import filesystem_path, publish_step


def peak_working_set(pid=None, *, peak=True):
    """Return peak or current process resident memory in bytes, when available.

    While this process does a part inside part_peak() (a warm worker or helper), its peak is that part's own."""
    if pid is None and peak and _part is not None:
        return _part.peak()
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes

        class MemoryCounters(ctypes.Structure):
            _fields_ = [
                ('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),
                ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
                ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        open_process = kernel.OpenProcess
        open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        open_process.restype = wintypes.HANDLE
        close_handle = kernel.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        get_memory = ctypes.WinDLL('psapi', use_last_error=True).GetProcessMemoryInfo
        get_memory.argtypes = (wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD)
        get_memory.restype = wintypes.BOOL
        handle = open_process(0x1000, False, pid or os.getpid())  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            counters = MemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            if get_memory(handle, ctypes.byref(counters), counters.cb):
                return int(counters.PeakWorkingSetSize if peak else counters.WorkingSetSize)
            return None
        finally:
            close_handle(handle)

    if pid is None and peak:
        import resource

        maximum = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(maximum if sys.platform == 'darwin' else maximum * 1024)

    if sys.platform.startswith('linux'):
        field = 'VmHWM:' if peak else 'VmRSS:'
        try:
            with Path(f'/proc/{pid or os.getpid()}/status').open(encoding='utf-8') as status:
                for line in status:
                    if line.startswith(field):
                        return int(line.split()[1]) * 1024
        except OSError:
            return None
    return None


_part = None


class PartPeak:
    """The peak working set of one part, in a process that does one part after another (a warm worker or helper).

    Windows keeps one peak per process for its whole life, so after a large part every later part would report
    that part's peak. A part's own peak is the process's peak if the part raised it, which is exact; otherwise
    it is the highest working set seen during the part, sampled every INTERVAL seconds and when asked.
    `measure(peak)` gives the process's peak or current working set (by default this process's).
    """

    INTERVAL = 0.05

    def __init__(self, measure=None):
        self._measure = measure or (lambda peak: peak_working_set(os.getpid(), peak=peak))
        self._before = self._measure(True) or 0
        self._sampled = 0
        self._lock = threading.Lock()
        self._seen(self._measure(False))
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, name='part peak', daemon=True)
        self._thread.start()

    def _seen(self, now):
        if now:
            with self._lock:
                self._sampled = max(self._sampled, now)

    def _sample(self):
        while not self._stop.wait(self.INTERVAL):
            self._seen(self._measure(False))

    def peak(self):
        lifetime = self._measure(True)
        if lifetime is not None and lifetime > self._before:
            return lifetime
        self._seen(self._measure(False))
        return self._sampled or lifetime

    def close(self):
        self._stop.set()
        self._thread.join()


@contextmanager
def part_peak(measure=None):
    """Measure what runs inside on its own: peak_working_set() reports its peak (PartPeak), not the process's."""
    global _part
    part = PartPeak(measure)
    _part = part
    try:
        yield part
    finally:
        _part = None
        part.close()



def _write_volume_text(path, text):
    path = filesystem_path(path)
    parent = filesystem_path(path.parent, reserve=40)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=parent,
                                         prefix='.fff-', suffix='.incomplete', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        for attempt in range(6):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                # A desktop progress poll can briefly hold the previous report open.
                sleep(0.03)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_volume_json(path, data):
    _write_volume_text(path, json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + '\n')


def write_volume_summary(directory, report):
    """Make the validation report readable without JSON tooling."""
    if report.get('method') == 'rebuild':
        from flatface_rebuild_report import rebuild_summary_lines

        _write_volume_text(directory / 'validation.txt', '\n'.join(rebuild_summary_lines(report)) + '\n')
        return
    source = report.get('source', {})
    stages = report.get('stages', {})
    reference = stages.get('source', {})
    recovery = stages.get('negative_and_refill', {})
    topology = stages.get('comparison', {}).get('topology', {})
    sampled = stages.get('sampled_negative_and_refill', {})
    lines = [
        'Demeshify volume-first validation',
        '',
        f'Outcome  {report.get("status", "")}',
        f'Source  {source.get("path", "")}',
        f'Source units  {source.get("units", "")}',
        f'Method  {report.get("method", "")}',
        f'Surface processing  {report.get("surface", "")}',
    ]
    labels = (
        (source, 'sha256', 'Source SHA-256'),
        (reference, 'input_triangles', 'Input triangles'),
        (reference, 'bounds_mm', 'Source bounds in mm'),
        (reference, 'volume_mm3', 'Source volume in mm³'),
        (reference, 'shells', 'Source shells'),
        (reference, 'sealed_cavities', 'Source sealed cavities'),
        (recovery.get('negative', {}), 'solids', 'Negative mold solids'),
        (recovery.get('negative', {}), 'volume_mm3', 'Negative mold volume in mm³'),
        (recovery.get('positive', {}), 'volume_mm3', 'Recovered volume in mm³'),
        (recovery.get('positive', {}), 'faces', 'Recovered faceted faces'),
        (topology, 'faces', 'Processed faces'),
        (topology, 'edges', 'Processed edges'),
        (topology, 'valid', 'Processed solid valid'),
        (topology, 'shell_genera', 'Processed shell genera'),
        (stages.get('surface_processing', {}), 'max_vertex_move_mm', 'Maximum vertex movement in mm'),
        (stages.get('surface_processing', {}), 'volume_delta_percent', 'Volume change in percent'),
        (sampled.get('grid', {}), 'pitch_mm', 'Grid pitch in mm'),
        (sampled.get('grid', {}), 'points', 'Sample count'),
        (report, 'worker_elapsed_seconds', 'Worker seconds'),
        (report, 'worker_peak_working_set_bytes', 'Worker peak working set in bytes'),
        (report, 'accepted_step', 'Accepted STEP artifact'),
    )
    for values, key, label in labels:
        if values.get(key) is not None:
            lines.append(f'{label}  {values[key]}')
    for direction, metrics in stages.get('comparison', {}).get('surface_distance_mm', {}).items():
        if isinstance(metrics, dict) and 'max_mm' in metrics:
            lines.append(f'Sampled {direction.replace("_", " ")} distance in mm  '
                         f'max {metrics["max_mm"]:.8g}, p95 {metrics["p95_mm"]:.8g}, '
                         f'p99 {metrics["p99_mm"]:.8g}')
    analysis = stages.get('analysis', {})
    lines.extend(analysis.get('warnings', ()))
    lines.extend(report.get('rejection_reasons', ()))
    if report.get('error'):
        lines.append(f'Error  {report["error"]}')
    if report.get('publication'):
        publication = report['publication']
        lines.append(f'STEP publication  {publication["status"]}')
        lines.append(f'STEP destination  {publication["destination"]}')
        if publication.get('error'):
            lines.append(f'STEP publication error  {publication["error"]}')
    if report.get('artifacts'):
        lines += ['', 'Artifacts']
        for entry in report['artifacts'].values():
            lines.append(f'  {entry["path"]}  SHA-256 {entry.get("sha256", "unavailable")}')
    lines += ['', 'See report.json for the stage timings, validation details, and probe results.']
    _write_volume_text(directory / 'validation.txt', '\n'.join(lines) + '\n')


def _write_desktop_report(directory, report):
    write_volume_json(directory / 'report.json', report)
    write_volume_summary(directory, report)


def finalize_desktop_volume(directory, source, options, *, stopped_reason=None, process_metrics=None,
                            worker_report=None, publication_destination=None):
    """Persist the final desktop outcome after its worker has stopped."""
    directory = filesystem_path(directory, reserve=60)
    if worker_report is not None:
        report = dict(worker_report)
    else:
        try:
            report = json.loads((directory / 'report.json').read_text(encoding='utf-8'))
        except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
            report = {}
        if not isinstance(report, dict) or 'status' not in report:
            report = {
                'report_version': 1,
                'status': 'running',
                'method': options.get('method'),
                'surface': options.get('surface'),
                'source': {'path': str(source), 'units': options.get('units')},
                'options': options,
                'accepted_step': None,
            }
    if stopped_reason or report.get('status') == 'running':
        report.update(status='rejected', accepted_step=None,
                      error=stopped_reason or 'The worker exited before completing.')
    if process_metrics:
        report.update(process_metrics)
    if publication_destination is not None:
        report['publication'] = {'status': 'pending' if report.get('status') == 'accepted' else 'not_published',
                                 'destination': str(publication_destination)}
    _write_desktop_report(directory, report)
    return report


def publish_desktop_volume(directory, source, staged_step, destination, report, *, expected_outputs):
    """Publish the checked worker STEP and record the independent save outcome."""
    directory = filesystem_path(directory, reserve=60)
    report = dict(report)
    publication = {'status': 'published', 'destination': str(destination)}
    report['publication'] = publication
    try:
        name = report.get('accepted_step')
        if report.get('status') != 'accepted' or name not in ('recovered.step', 'result.step'):
            raise ValueError('The worker did not validate a STEP for publication.')
        artifact = report.get('artifacts', {}).get(Path(name).stem, {})
        step_hash = artifact.get('sha256')
        source_hash = report.get('source', {}).get('sha256')
        if artifact.get('path') != name or not step_hash or not source_hash:
            raise ValueError('The worker did not report checksums for the source and validated STEP.')
        publication['sha256'] = step_hash
        sidecar = {**report, 'diagnostics_folder': str(directory)}
        publish_step(source, staged_step, destination, sidecar, expected_outputs=expected_outputs,
                     expected_source_sha256=source_hash, expected_step_sha256=step_hash)
    except (OSError, ValueError) as error:
        publication.update(status='failed', error=str(error))
        try:
            _write_desktop_report(directory, report)
        except OSError as recording_error:
            raise OSError(f'{error} The diagnostic report could not record this save failure: {recording_error}') from error
        raise
    try:
        _write_desktop_report(directory, report)
    except OSError as error:
        report['publication_warning'] = f'The STEP and sidecar were saved. Diagnostic report update failed: {error}'
    return report
