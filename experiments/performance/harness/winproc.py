"""Windows process accounting for the performance harness (ctypes only, no third-party modules).

- Job objects: every process started inside a job (and every process those start) is counted, also after it ends:
  total user and kernel CPU time, number of processes, and the peak committed memory of any one process and of the
  whole job (JobObjectBasicAccountingInformation / JobObjectExtendedLimitInformation).
- Per-process memory and CPU of one live process (GetProcessMemoryInfo, GetProcessTimes).

Times are seconds, memory bytes. QueryPerformanceCounter (Python's time.perf_counter on Windows) is one clock for every
process on the machine, so timestamps written by different processes can be merged.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
psapi = ctypes.WinDLL('psapi', use_last_error=True)


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ('ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
                                                  'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]


class BASIC_LIMITS(ctypes.Structure):
    _fields_ = [('PerProcessUserTimeLimit', ctypes.c_longlong), ('PerJobUserTimeLimit', ctypes.c_longlong),
                ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD), ('SchedulingClass', wintypes.DWORD)]


class EXTENDED_LIMITS(ctypes.Structure):
    _fields_ = [('BasicLimitInformation', BASIC_LIMITS), ('IoInfo', IO_COUNTERS),
                ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]


class BASIC_ACCOUNTING(ctypes.Structure):
    _fields_ = [('TotalUserTime', ctypes.c_longlong), ('TotalKernelTime', ctypes.c_longlong),
                ('ThisPeriodTotalUserTime', ctypes.c_longlong), ('ThisPeriodTotalKernelTime', ctypes.c_longlong),
                ('TotalPageFaultCount', wintypes.DWORD), ('TotalProcesses', wintypes.DWORD),
                ('ActiveProcesses', wintypes.DWORD), ('TotalTerminatedProcesses', wintypes.DWORD)]


class MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),
                ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
                ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t)]


class FILETIME(ctypes.Structure):
    _fields_ = [('lo', wintypes.DWORD), ('hi', wintypes.DWORD)]


kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
kernel32.CreateJobObjectW.restype = wintypes.HANDLE
kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
kernel32.SetInformationJobObject.restype = wintypes.BOOL
kernel32.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.c_void_p)
kernel32.QueryInformationJobObject.restype = wintypes.BOOL
kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME),
                                     ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME))
kernel32.GetProcessTimes.restype = wintypes.BOOL
psapi.GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(MEMORY_COUNTERS), wintypes.DWORD)
psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

JOB_BASIC_ACCOUNTING = 1
JOB_PROCESS_LIST = 3
JOB_EXTENDED_LIMITS = 9
KILL_ON_JOB_CLOSE = 0x2000
QUERY_LIMITED = 0x1000            # PROCESS_QUERY_LIMITED_INFORMATION


def _ft(ft):
    return ((ft.hi << 32) | ft.lo) / 1e7


class Job:
    """A job object that holds this process (when `enter`) and everything started afterwards."""

    def __init__(self, kill_on_close=True):
        self.handle = kernel32.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if kill_on_close:
            limits = EXTENDED_LIMITS()
            limits.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
            if not kernel32.SetInformationJobObject(self.handle, JOB_EXTENDED_LIMITS, ctypes.byref(limits),
                                                    ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())

    def enter(self):
        """put this process in the job (nested jobs: Windows 8 and later), so its children are in it too."""
        if not kernel32.AssignProcessToJobObject(self.handle, kernel32.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())

    def add(self, process_handle):
        if not kernel32.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(process_handle))):
            raise ctypes.WinError(ctypes.get_last_error())

    def accounting(self):
        a = BASIC_ACCOUNTING()
        if not kernel32.QueryInformationJobObject(self.handle, JOB_BASIC_ACCOUNTING, ctypes.byref(a),
                                                  ctypes.sizeof(a), None):
            raise ctypes.WinError(ctypes.get_last_error())
        e = EXTENDED_LIMITS()
        if not kernel32.QueryInformationJobObject(self.handle, JOB_EXTENDED_LIMITS, ctypes.byref(e),
                                                  ctypes.sizeof(e), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return {'cpu_user_s': a.TotalUserTime / 1e7, 'cpu_kernel_s': a.TotalKernelTime / 1e7,
                'processes': int(a.TotalProcesses), 'active': int(a.ActiveProcesses),
                'peak_process_commit_bytes': int(e.PeakProcessMemoryUsed),
                'peak_job_commit_bytes': int(e.PeakJobMemoryUsed)}

    def pids(self):
        class Listing(ctypes.Structure):
            _fields_ = [('Assigned', wintypes.DWORD), ('Listed', wintypes.DWORD), ('Ids', ctypes.c_size_t * 1024)]
        listing = Listing()
        if not kernel32.QueryInformationJobObject(self.handle, JOB_PROCESS_LIST, ctypes.byref(listing),
                                                  ctypes.sizeof(listing), None):
            return []
        return [int(listing.Ids[i]) for i in range(min(listing.Listed, 1024))]

    def close(self):
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None


def process_facts(pid):
    """(working set, peak working set, committed, peak committed, user cpu s, kernel cpu s) of a live process, or
    None."""
    h = kernel32.OpenProcess(QUERY_LIMITED, False, int(pid))
    if not h:
        return None
    try:
        c = MEMORY_COUNTERS()
        c.cb = ctypes.sizeof(c)
        if not psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb):
            return None
        t = [FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
            return None
        return (int(c.WorkingSetSize), int(c.PeakWorkingSetSize), int(c.PagefileUsage), int(c.PeakPagefileUsage),
                _ft(t[3]), _ft(t[2]))
    finally:
        kernel32.CloseHandle(h)


def own_facts():
    import os
    return process_facts(os.getpid())
