"""Keep a worker and every helper process it starts together, as one job.

A rebuild may run parts of itself in helper processes beside its worker. The memory limit is then
a limit on all of them together, and stopping the job must stop all of them. On Windows each job
gets a job object: a process started by a process in the job is in the job too, the job's memory
use is the sum of its processes', and closing or terminating the job ends every process in it.
Elsewhere the worker gets a process group of its own and the memory is that of the worker.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys

if sys.platform == 'win32':
    import ctypes
    from ctypes import wintypes

    _kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    _psapi = ctypes.WinDLL('psapi', use_last_error=True)

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ('PerProcessUserTimeLimit', ctypes.c_longlong), ('PerJobUserTimeLimit', ctypes.c_longlong),
            ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
            ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
            ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD), ('SchedulingClass', wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ('BasicLimitInformation', _BasicLimits), ('IoInfo', ctypes.c_ulonglong * 6),
            ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
            ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t),
        ]

    class _MemoryCounters(ctypes.Structure):
        _fields_ = [
            ('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),
            ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
            ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
            ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t),
        ]

    _create_job = _kernel.CreateJobObjectW
    _create_job.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _create_job.restype = wintypes.HANDLE
    _set_job = _kernel.SetInformationJobObject
    _set_job.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _set_job.restype = wintypes.BOOL
    _query_job = _kernel.QueryInformationJobObject
    _query_job.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p)
    _query_job.restype = wintypes.BOOL
    _assign = _kernel.AssignProcessToJobObject
    _assign.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _assign.restype = wintypes.BOOL
    _terminate = _kernel.TerminateJobObject
    _terminate.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _terminate.restype = wintypes.BOOL
    _close = _kernel.CloseHandle
    _close.argtypes = (wintypes.HANDLE,)
    _close.restype = wintypes.BOOL
    _open = _kernel.OpenProcess
    _open.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _open.restype = wintypes.HANDLE
    _memory = _psapi.GetProcessMemoryInfo
    _memory.argtypes = (wintypes.HANDLE, ctypes.POINTER(_MemoryCounters), wintypes.DWORD)
    _memory.restype = wintypes.BOOL
    _wait = _kernel.WaitForSingleObject
    _wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _wait.restype = wintypes.DWORD

    _EXTENDED_LIMITS = 9                     # JobObjectExtendedLimitInformation
    _PROCESS_LIST = 3                        # JobObjectBasicProcessIdList
    _KILL_ON_CLOSE = 0x2000                  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE


def _working_set(pid):
    """Current resident memory of one process, in bytes, or None."""
    if sys.platform == 'win32':
        handle = _open(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            counters = _MemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            return int(counters.WorkingSetSize) if _memory(handle, ctypes.byref(counters), counters.cb) else None
        finally:
            _close(handle)
    try:
        with open(f'/proc/{pid}/status', encoding='utf-8') as status:
            for line in status:
                if line.startswith('VmRSS:'):
                    return int(line.split()[1]) * 1024
    except OSError:
        return None
    return None


def process_alive(pid):
    """Whether the process with this id is still running."""
    if not pid:
        return False
    if sys.platform == 'win32':
        handle = _open(0x1000 | 0x00100000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE
        if not handle:
            return False
        try:
            return _wait(handle, 0) == 0x102                    # WAIT_TIMEOUT: it has not ended
        finally:
            _close(handle)
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class ProcessTree:
    """One job: a worker process and every process it starts, measured and stopped together."""

    def __init__(self):
        self._job = None
        self._process = None
        self.peak_bytes = 0
        if sys.platform == 'win32':
            job = _create_job(None, None)             # anonymous, not inherited
            if not job:
                raise ctypes.WinError(ctypes.get_last_error())
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = _KILL_ON_CLOSE
            if not _set_job(job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)):
                error = ctypes.get_last_error()
                _close(job)
                raise ctypes.WinError(error)
            self._job = job

    @staticmethod
    def popen_options():
        """Extra keyword arguments for subprocess.Popen of the worker."""
        if sys.platform == 'win32':
            return {'creationflags': subprocess.CREATE_NO_WINDOW}
        return {'start_new_session': True}

    def add(self, process):
        """Put a just-started worker in the job; its later helpers join it by themselves."""
        self._process = process
        if self._job is not None and not _assign(self._job, int(process._handle)):
            raise ctypes.WinError(ctypes.get_last_error())

    def pids(self):
        if self._job is None:
            return [self._process.pid] if self._process is not None and self._process.poll() is None else []

        class _List(ctypes.Structure):
            _fields_ = [('Assigned', wintypes.DWORD), ('Listed', wintypes.DWORD),
                        ('Ids', ctypes.c_size_t * 256)]

        listing = _List()
        if not _query_job(self._job, _PROCESS_LIST, ctypes.byref(listing), ctypes.sizeof(listing), None):
            return []
        return [int(listing.Ids[index]) for index in range(min(listing.Listed, 256))]

    def memory_bytes(self):
        """Resident memory of every process in the job now; the largest value seen is kept as peak_bytes."""
        total = sum(value for value in (_working_set(pid) for pid in self.pids()) if value)
        self.peak_bytes = max(self.peak_bytes, total)
        return total

    def terminate(self):
        """Stop every process in the job."""
        if self._job is not None:
            _terminate(self._job, 1)
        elif self._process is not None and self._process.poll() is None:
            try:
                os.killpg(self._process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def close(self):
        if self._job is not None:
            _close(self._job)                      # ends whatever is still running in it
            self._job = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
