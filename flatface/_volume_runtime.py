"""Process isolation for the volume CLI and desktop comparisons."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

from flatface_volume_runtime import peak_working_set

from .process_tree import ProcessTree


_comparison_job = None


def contain_comparison_children():
    """Bind Windows case workers to the lifetime of their coordinator process."""
    global _comparison_job
    if os.name != 'nt' or _comparison_job is not None:
        return

    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ('PerProcessUserTimeLimit', ctypes.c_longlong),
            ('PerJobUserTimeLimit', ctypes.c_longlong),
            ('LimitFlags', wintypes.DWORD),
            ('MinimumWorkingSetSize', ctypes.c_size_t),
            ('MaximumWorkingSetSize', ctypes.c_size_t),
            ('ActiveProcessLimit', wintypes.DWORD),
            ('Affinity', ctypes.c_size_t),
            ('PriorityClass', wintypes.DWORD),
            ('SchedulingClass', wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ('BasicLimitInformation', BasicLimits),
            ('IoInfo', ctypes.c_ulonglong * 6),
            ('ProcessMemoryLimit', ctypes.c_size_t),
            ('JobMemoryLimit', ctypes.c_size_t),
            ('PeakProcessMemoryUsed', ctypes.c_size_t),
            ('PeakJobMemoryUsed', ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    create.restype = wintypes.HANDLE
    configure = kernel.SetInformationJobObject
    configure.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    configure.restype = wintypes.BOOL
    assign = kernel.AssignProcessToJobObject
    assign.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    assign.restype = wintypes.BOOL
    own_process = kernel.GetCurrentProcess
    own_process.argtypes = ()
    own_process.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL

    job = create(None, None)  # Anonymous and non-inheritable.
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (not configure(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            or not assign(job, own_process())):
        error = ctypes.get_last_error()
        close(job)
        raise OSError(f'Windows could not isolate comparison workers. {ctypes.WinError(error)}')

    # Configure the coordinator before it creates its first case. Windows
    # assigns children to this job as soon as they are created. The kernel
    # closes this non-inherited handle when the coordinator dies.
    _comparison_job = job


def run_worker(module, arguments, log, *, timeout, memory_bytes, frozen_arguments=None,
               nested=False, on_start=None, relaxed=None):
    """Run one experiment with a wall-clock timeout and memory watchdog. `relaxed()` true lifts the memory watchdog
    (the opt-in face reduction, whose stages keep to the machine's free memory instead)."""
    executable = sys.executable
    environment = None
    frozen = getattr(sys, 'frozen', False)
    if os.name == 'nt' and not frozen and sys.prefix != sys.base_prefix:
        # Windows venv redirectors otherwise leave the CAD child running after kill().
        executable = str(Path(sys.base_prefix) / 'python.exe')
        environment = {**os.environ, '__PYVENV_LAUNCHER__': sys.executable}
    if frozen and frozen_arguments is None:
        raise RuntimeError('The packaged app needs a worker entry point.')
    worker_arguments = frozen_arguments if frozen else ('-m', module, *arguments)
    own_session = os.name != 'nt' and not nested

    started = monotonic()
    observed_peak = None
    observed_total_peak = None
    reason = None
    # The worker and any helper it starts form one job: their memory counts together, and they stop together.
    tree = ProcessTree() if not nested else None
    with log.open('xb') as stream, subprocess.Popen(
        [executable, *map(str, worker_arguments)],
        env=environment, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
        start_new_session=own_session,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
    ) as process:
        try:
            if tree is not None:
                tree.add(process)
            if on_start is not None:
                on_start(process.pid)
            while process.poll() is None:
                measured = peak_working_set(process.pid)
                if measured is not None:
                    observed_peak = max(measured, observed_peak or 0)
                if tree is not None:
                    observed_total_peak = max(tree.memory_bytes(), observed_total_peak or 0)
                    if observed_total_peak > memory_bytes and not (relaxed is not None and relaxed()):
                        reason = (f'The worker and its helper exceeded the {memory_bytes // (1024 * 1024)} MiB memory '
                                  'watchdog together.')
                        break
                if nested:
                    coordinator_rss = peak_working_set(peak=False)
                    child_rss = peak_working_set(process.pid, peak=False)
                    if coordinator_rss is not None and child_rss is not None:
                        observed_total_peak = max(coordinator_rss + child_rss, observed_total_peak or 0)
                        if observed_total_peak > memory_bytes:
                            reason = f'Comparison exceeded the {memory_bytes // (1024 * 1024)} MiB memory watchdog.'
                            break
                if observed_peak is not None and observed_peak > memory_bytes and not (relaxed is not None and relaxed()):
                    reason = f'Worker exceeded the {memory_bytes // (1024 * 1024)} MiB memory watchdog.'
                    break
                if monotonic() - started > timeout:
                    reason = f'Worker exceeded the {timeout:g} second timeout.'
                    break
                sleep(0.1)
        except KeyboardInterrupt:
            reason = 'Cancelled by the user.'
        finally:
            if process.poll() is None:
                if own_session:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
            process.wait()
            if tree is not None:                       # a helper the worker could not stop itself
                tree.terminate()
                tree.close()
    return {
        'worker_exit_code': process.returncode,
        'worker_process_id': process.pid,
        'process_elapsed_seconds': round(monotonic() - started, 4),
        'parent_observed_peak_bytes': observed_peak,
        'comparison_observed_peak_working_set_bytes': observed_total_peak if nested else None,
        'job_observed_peak_bytes': observed_total_peak if not nested else None,
    }, reason


