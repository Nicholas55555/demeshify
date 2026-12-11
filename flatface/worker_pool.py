"""Warm workers for a batch: the desktop's worker process kept running from one part to the next.

The desktop app does each part of a run in a worker process, which it can stop at any moment (Cancel, the
time and memory limits) without harm to itself. Starting that process and importing the engine takes seconds;
on a small part that is most of the time the part takes. A WorkerPool keeps one warm worker for each part that
runs at once. The app hands a part's request to its slot's worker and waits for the worker's done file instead
of its exit; the worker runs the request exactly as a worker started for it would (flatface_app.run_worker),
with everything it prints going to the part's log, and then waits for the next.

Stopping a part still stops its worker: each warm worker runs in a ProcessTree (a Windows job object) of its
own, which also ends it with the app. After a part that was stopped, or whose worker ended without finishing
it, the pool starts a fresh worker for that slot.

A warm worker carries what it holds between parts into the next part, whose memory limit counts it: after
a part it ends, and its slot starts a fresh one, when it holds more than an eighth of that part's limit beyond
what it held when it started (or MAX_IDLE_BYTES). Each part reports its own peak memory (part_peak).

Internal entry point:  python flatface_app.py --_worker --serve <inbox>
                       Demeshify.exe --_worker --serve <inbox>               (the packaged app)
The inbox holds ready.json (the worker's process id, once it has imported the engine), `idle` while it waits,
case.json (the part handed to it) and, for each part it finished, done-<case id>.json with the exit code and
whether the worker ends after it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import traceback
import uuid
from pathlib import Path
from time import monotonic, sleep

READY, IDLE, CASE, SHUTDOWN = 'ready.json', 'idle', 'case.json', 'shutdown'
MAX_CASES = 500                       # a warm worker ends after this many parts; its slot starts a fresh one
MAX_IDLE_BYTES = 3 * 1024**3          # ... or when it holds this much memory between parts
LIMIT_SHARE = 8                       # ... or more than 1/8 of the part's memory limit beyond what it held at first


def _write_json(path, data):
    pending = path.with_name(path.name + '.incomplete')
    pending.write_text(json.dumps(data), encoding='utf-8')
    os.replace(pending, path)


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def allowance(limit_bytes, ready_bytes):
    """Most memory a warm process may hold between parts: what it held once it had imported the engine plus
    an eighth of the part's memory limit, and never more than MAX_IDLE_BYTES."""
    if not limit_bytes:
        return MAX_IDLE_BYTES
    return min(MAX_IDLE_BYTES, ready_bytes + int(limit_bytes) // LIMIT_SHARE)


def _memory_limit(case):
    """The memory limit of the part, from its request (read before the part: the app may take the request's
    folder away as soon as the part is done)."""
    try:
        request = json.loads(Path(case['request']).read_text(encoding='utf-8'))
        return int(request['rebuild']['memory_mib']) * 1024**2
    except (OSError, ValueError, KeyError, TypeError):
        return None


def serve(inbox, run):
    """The warm worker: import the engine once, then run each part handed over through `inbox` with `run`
    (flatface_app.run_worker). Ends at `shutdown`, when the app is gone, after MAX_CASES parts, or when it
    holds more memory after a part than allowance() lets it carry into the next."""
    import gc

    import flatface.converter  # noqa: F401   (the warm part: what every part imports)
    import flatface.rebuild  # noqa: F401
    import flatface.rebuild_blends  # noqa: F401
    import flatface.rebuild_patches  # noqa: F401
    import flatface.rebuild_recognise  # noqa: F401
    from flatface.process_tree import _working_set, process_alive
    from flatface.rebuild_helper import _output_to
    from flatface_volume_runtime import part_peak

    inbox = Path(inbox)
    parent = os.getppid()
    ready_bytes = _working_set(os.getpid()) or 0
    _write_json(inbox / READY, {'pid': os.getpid()})
    finished = 0
    try:
        while True:
            (inbox / IDLE).touch()
            case, last_look = None, monotonic()
            while case is None:
                case = _read_json(inbox / CASE)
                if case is not None:
                    break
                if monotonic() - last_look >= 1.0:
                    last_look = monotonic()
                    if (inbox / SHUTDOWN).exists() or not process_alive(parent):
                        return 0
                sleep(0.01)
            (inbox / CASE).unlink(missing_ok=True)
            (inbox / IDLE).unlink(missing_ok=True)
            most = allowance(_memory_limit(case), ready_bytes)
            try:
                restore = _output_to(case['log'])
            except OSError:
                restore = None
            try:
                with part_peak():
                    code = run(Path(case['request']))
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
            except BaseException:
                traceback.print_exc()
                code = 1
            finally:
                if restore is not None:
                    restore()
            finished += 1
            gc.collect()
            ending = finished >= MAX_CASES or (_working_set(os.getpid()) or 0) > most
            _write_json(inbox / f"done-{case['id']}.json", {'code': code, 'ending': ending})
            if ending:                          # said before the part is over, so its slot is not handed on to it
                return 0
    finally:
        (inbox / IDLE).unlink(missing_ok=True)
        (inbox / READY).unlink(missing_ok=True)


def command(*arguments):
    """The command line of a warm worker, from source or in the packaged app."""
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--_worker', *arguments]
    executable = sys.executable
    if os.name == 'nt' and sys.prefix != sys.base_prefix:
        # The real interpreter, so that stopping it stops the CAD work, with the venv's packages.
        executable = str(Path(sys.base_prefix) / 'python.exe')
    return [executable, str(Path(__file__).resolve().parents[1] / 'flatface_app.py'), '--_worker', *arguments]


def _environment():
    environment = dict(os.environ)
    if not getattr(sys, 'frozen', False) and os.name == 'nt' and sys.prefix != sys.base_prefix:
        environment['__PYVENV_LAUNCHER__'] = sys.executable
    return environment


class _Slot:
    def __init__(self, inbox):
        self.inbox = inbox
        self.process = None
        self.tree = None
        self.log = None
        self.taken = False
        self.starts = 0


class _SlotTree:
    """What the desktop needs of a part's process tree, for a part on a warm worker: the worker's memory (its
    helpers started for the part included), and stopping it. Closing it leaves the worker to the pool."""

    def __init__(self, slot):
        self._slot = slot
        self.peak_bytes = 0

    def memory_bytes(self):
        tree = self._slot.tree
        total = tree.memory_bytes() if tree is not None else 0
        self.peak_bytes = max(self.peak_bytes, total)
        return total

    def terminate(self):
        if self._slot.tree is not None:
            self._slot.tree.terminate()

    def close(self):
        pass


class WarmJob:
    """One part on a warm worker, as the desktop's pump sees a worker process: poll() is None while it runs, then
    the exit code a worker started for the part would have had."""

    def __init__(self, slot, case_id):
        self._slot, self.case_id = slot, case_id
        self.returncode = None
        self.ending = False                     # the worker ends after this part: its slot needs a fresh one
        self.tree = _SlotTree(slot)

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        done = _read_json(self._slot.inbox / f'done-{self.case_id}.json')
        if done is not None:
            self.returncode = int(done.get('code', 1))
            self.ending = bool(done.get('ending'))
        elif self._slot.process is None or self._slot.process.poll() is not None:
            code = self._slot.process.returncode if self._slot.process is not None else None
            self.returncode = code if code not in (None, 0) else 1     # the worker ended without finishing the part
        return self.returncode


class WorkerPool:
    """Warm workers, one per slot. `program` is the command that runs a worker, without its arguments: by
    default this interpreter or this packaged app."""

    def __init__(self, slots, root=None, program=None):
        self.program = list(program) if program else command()
        self.environment = None if program else _environment()
        self.root = Path(tempfile.mkdtemp(prefix='flatface-workers-', dir=root))
        self._lock = threading.Lock()
        self._slots = [_Slot(self.root / f'worker-{index + 1}') for index in range(max(1, int(slots)))]
        for slot in self._slots:
            slot.inbox.mkdir()
            self._start(slot)

    def _start(self, slot):
        from .process_tree import ProcessTree

        for name in (READY, IDLE, SHUTDOWN, CASE):
            (slot.inbox / name).unlink(missing_ok=True)
        slot.log = (slot.inbox / 'worker.log').open('ab')         # between parts; each part has its own log
        slot.tree = ProcessTree()
        slot.process = subprocess.Popen([*self.program, '--serve', str(slot.inbox)], env=self.environment,
                                        stdin=subprocess.DEVNULL, stdout=slot.log, stderr=subprocess.STDOUT,
                                        **ProcessTree.popen_options())
        try:
            slot.tree.add(slot.process)
        except OSError:
            slot.process.kill()
            raise
        slot.starts += 1

    def _stop(self, slot):
        if slot.tree is not None:
            slot.tree.terminate()
            slot.tree.close()
            slot.tree = None
        if slot.process is not None:
            try:
                slot.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            slot.process = None
        if slot.log is not None:
            slot.log.close()
            slot.log = None

    def submit(self, request_path, log_path):
        """Hand one part's request to a free slot's worker. Returns a WarmJob, or None when every slot is taken."""
        with self._lock:
            slot = next((slot for slot in self._slots if not slot.taken), None)
            if slot is None:
                return None
            slot.taken = True
            if slot.process is None or slot.process.poll() is not None:
                self._stop(slot)
                self._start(slot)
            case_id = uuid.uuid4().hex
            _write_json(slot.inbox / CASE, {'request': str(request_path), 'log': str(log_path), 'id': case_id})
            return WarmJob(slot, case_id)

    def finished(self, job, fresh=False, restart=True):
        """The part is over. With `fresh` (it was stopped, or its worker ended without finishing it) the slot gets
        a new worker, or with `restart` False (the run is being cancelled) none until its next part."""
        with self._lock:
            slot = job._slot
            (slot.inbox / f'done-{job.case_id}.json').unlink(missing_ok=True)
            if fresh or job.ending or slot.process is None or slot.process.poll() is not None:
                self._stop(slot)
                if restart:
                    self._start(slot)
            slot.taken = False

    def grow(self, slots):
        """Make sure the pool has at least `slots` slots, each free one with a worker: a run that does more parts
        at once than the last one gets more, and a slot a cancelled part left without a worker gets one again."""
        with self._lock:
            while len(self._slots) < slots:
                slot = _Slot(self.root / f'worker-{len(self._slots) + 1}')
                slot.inbox.mkdir()
                self._slots.append(slot)
            for slot in self._slots:
                if not slot.taken and (slot.process is None or slot.process.poll() is not None):
                    self._stop(slot)
                    self._start(slot)

    def warm(self):
        return sum(1 for slot in self._slots if (slot.inbox / READY).exists())

    def starts(self):
        return sum(slot.starts for slot in self._slots)

    def close(self):
        with self._lock:
            for slot in self._slots:
                try:
                    (slot.inbox / SHUTDOWN).touch()
                except OSError:
                    pass
                self._stop(slot)
        import shutil

        shutil.rmtree(self.root, ignore_errors=True)
