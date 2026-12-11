"""Where the app keeps its files, how runs are named, and how much of the computer a run may use.

Self-contained: everything the app writes lives in its own folder, next to Demeshify.exe:

    Demeshify-v0.6.0\\
        Output\\                     one folder per run, named by date, time and part
            2026-12-08 21-04-55 left magazine rear\\
                left magazine rear.step              the result
                left magazine rear.report.json       its report
                Details\\                             how it was made: checks, log, sketches
            2026-12-08 21-10-02 batch of 12\\
                summary.csv                          one line per part
                left magazine rear\\ ...             one folder per part, as above
        Logs\\                       one log per session; the newest 50 are kept
        settings.json               the last choices in the window

Only if that folder cannot be written to (a protected install location), the same layout goes under
%LOCALAPPDATA%\\Demeshify\\<version> instead. FLATFACE_DATA_ROOT overrides both (tests use it).
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

VERSION_FOLDER = 'v0.6.0'
LOGS_KEPT = 50
SETTINGS_VERSION = 1


# ------------------------------------------------------------------ folders

def app_root():
    """The folder the app runs from: the one holding Demeshify.exe, or the source tree."""
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _writable(folder):
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / '.write-test'
        probe.write_bytes(b'')
        probe.unlink()
        return True
    except OSError:
        return False


def data_root():
    """Where the app writes: its own folder if it can, else a per-user folder for this version."""
    override = os.environ.get('FLATFACE_DATA_ROOT')
    if override:
        return Path(override)
    own = app_root()
    if _writable(own):
        return own
    local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    return local / 'Demeshify' / VERSION_FOLDER


def output_root():
    return data_root() / 'Output'


def logs_root():
    return data_root() / 'Logs'


def settings_path():
    return data_root() / 'settings.json'


def stamp(when=None):
    return (when or datetime.now()).strftime('%Y-%m-%d %H-%M-%S')


_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(text, limit=80):
    """A file or folder name Windows accepts, from a part's name: no reserved characters, no trailing dot or space."""
    name = _UNSAFE.sub('_', str(text)).strip().rstrip('. ')
    name = name[:limit].rstrip('. ') or 'part'
    if name.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{n}' for n in range(1, 10)),
                                       *(f'LPT{n}' for n in range(1, 10))}:
        name = '_' + name
    return name


def part_name(source):
    """What a part is called in folder and file names: its STL name without the extension."""
    return safe_name(Path(source).stem)


def new_folder(parent, name):
    """Make parent/name, or parent/name (2) and so on if that is taken. Returns the new folder."""
    from flatface_files import filesystem_path

    parent = Path(parent)
    for number in range(1, 1000):
        candidate = parent / (name if number == 1 else f'{name} ({number})')
        try:
            filesystem_path(candidate, reserve=120).mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            continue
    raise OSError(f'Could not make a new folder for {name} in {parent}.')


def run_folder(root, sources, analyze=False, when=None):
    """The folder for one run: '<date time> <part>' for one STL, '<date time> batch of N' for several."""
    label = (part_name(sources[0]) if len(sources) == 1 else f'batch of {len(sources)}')
    if analyze:
        label = f'analysis {label}'
    return new_folder(root, f'{stamp(when)} {label}')


def new_log():
    """A new session log in Logs, keeping only the newest LOGS_KEPT."""
    folder = logs_root()
    folder.mkdir(parents=True, exist_ok=True)
    logs = sorted(folder.glob('*.log'))
    for old in logs[:max(0, len(logs) - (LOGS_KEPT - 1))]:
        try:
            old.unlink()
        except OSError:
            pass
    path = folder / f'{stamp()}.log'
    number = 2
    while path.exists():
        path = folder / f'{stamp()} ({number}).log'
        number += 1
    path.touch()
    return path


# ------------------------------------------------------------------ the computer

def hardware():
    """Logical and physical processors and memory, as far as the system says."""
    logical = os.cpu_count() or 1
    physical, total_mib, free_mib = None, None, None
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [('dwLength', wintypes.DWORD), ('dwMemoryLoad', wintypes.DWORD),
                        ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                        ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                        ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                        ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            total_mib, free_mib = status.ullTotalPhys // 2**20, status.ullAvailPhys // 2**20

        class Processor(ctypes.Structure):   # SYSTEM_LOGICAL_PROCESSOR_INFORMATION, 32 bytes on x64
            _fields_ = [('ProcessorMask', ctypes.c_size_t), ('Relationship', wintypes.DWORD),
                        ('Reserved', ctypes.c_ulonglong * 2)]

        size = wintypes.DWORD(0)
        ctypes.windll.kernel32.GetLogicalProcessorInformation(None, ctypes.byref(size))
        if size.value:
            buffer = (Processor * (size.value // ctypes.sizeof(Processor)))()
            if ctypes.windll.kernel32.GetLogicalProcessorInformation(buffer, ctypes.byref(size)):
                physical = sum(1 for item in buffer if item.Relationship == 0) or None   # RelationProcessorCore
    else:
        try:
            pages, page = os.sysconf('SC_PHYS_PAGES'), os.sysconf('SC_PAGE_SIZE')
            total_mib = pages * page // 2**20
            free_mib = os.sysconf('SC_AVPHYS_PAGES') * page // 2**20
        except (ValueError, OSError, AttributeError):
            pass
    return {'logical': logical, 'physical': physical or max(1, logical // 2),
            'memory_mib': total_mib or 8192, 'free_mib': free_mib}


PROFILES = ('Light', 'Balanced', 'Maximum', 'Custom')
DEFAULT_PROFILE = 'Balanced'


def profile(name, machine=None, custom=None):
    """What a profile lets one run use on this computer.

    parts_at_once  how many STLs of a batch are worked on at the same time
    workers        processes per part: 2 builds the STL-surface solid beside the other routes (for an STL
                   of 4,000 triangles or more; smaller ones gain nothing from a second process)
    threads        threads per process for the kernel's own parallel checks
    memory_mib     memory one part may use, its helper included; a part is stopped above it
    """
    machine = machine or hardware()
    logical, physical, total = machine['logical'], machine['physical'], machine['memory_mib']
    if name == 'Light':           # leaves the computer free for other work
        values = {'parts_at_once': 1, 'workers': 1, 'threads': max(1, min(2, logical)),
                  'memory_mib': int(min(4096, max(1024, total * 0.35)))}
    elif name == 'Maximum':       # everything this computer has
        parts = 2 if physical >= 8 and total >= 24 * 1024 else 1
        values = {'parts_at_once': parts, 'workers': 2, 'threads': logical,
                  'memory_mib': int(min(24 * 1024, max(2048, total * 0.75 / parts)))}
    elif name == 'Custom':
        values = {**profile(DEFAULT_PROFILE, machine), **(custom or {})}
    else:                         # Balanced: one part at a time, as fast as one part goes
        values = {'parts_at_once': 1, 'workers': 2, 'threads': max(2, logical // 2),
                  'memory_mib': int(min(8192, max(2048, total * 0.5)))}
    values['parts_at_once'] = max(1, int(values['parts_at_once']))
    values['workers'] = max(1, min(2, int(values['workers'])))
    values['threads'] = max(1, min(logical, int(values['threads'])))
    values['memory_mib'] = max(512, int(values['memory_mib']))
    return values


def describe(name, machine=None, custom=None):
    """One line for the window: the computer, and what the profile does with it."""
    machine = machine or hardware()
    values = profile(name, machine, custom)
    computer = (f"{machine['physical']} cores, {machine['logical']} threads, "
                f"{machine['memory_mib'] / 1024:.0f} GB")
    parts = 'one part at a time' if values['parts_at_once'] == 1 else f"{values['parts_at_once']} parts at a time"
    routes = 'routes side by side' if values['workers'] > 1 else 'routes in turn'
    return (f'{computer}: {parts}, {routes}, {values["threads"]} threads, '
            f'up to {values["memory_mib"] / 1024:.1f} GB per part')


# ------------------------------------------------------------------ settings

def load_settings():
    try:
        settings = json.loads(settings_path().read_text(encoding='utf-8'))
        return settings if isinstance(settings, dict) and settings.get('version') == SETTINGS_VERSION else {}
    except (OSError, ValueError):
        return {}


def save_settings(settings):
    path = settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = path.with_name(path.name + '.incomplete')
        pending.write_text(json.dumps({**settings, 'version': SETTINGS_VERSION}, indent=2) + '\n', encoding='utf-8')
        os.replace(pending, path)
    except OSError:
        pass                     # settings are a convenience, never a reason to stop
