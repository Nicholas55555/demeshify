"""Warm helpers for a batch: one for each part that runs at once, started before the parts that use them.

A rebuild with two processes per part builds its STL-surface solid in a helper beside the constructed
routes. Started for each part, a helper first imports the engine, which takes seconds; on a small part that
is more than the route itself takes (see rebuild_helper.py). Whatever runs a batch (the desktop app, the
benchmark script) makes a HelperPool with one slot for each part it runs at once. Each slot keeps a warm
helper; the worker of a part is given the inbox of its slot's helper (the rebuild option helper_inbox) and
hands its task there, and the helper waits for the next part when it is done.

Each helper runs in a ProcessTree of its own, so it ends with the pool's owner even if that crashes, and its
memory can be counted with the worker it serves. A helper that ends (after many parts, or when it holds more
memory after a part than it may carry into the next; it then leaves `ending` in its inbox) is started again
when its part is over or its slot is next taken; after a part ended abnormally (stopped, cancelled, over a
limit) its helper is started afresh, since it may still be working on that part.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from .process_tree import ProcessTree
from .rebuild_helper import ENDING, HANDOVER, IDLE, READY, SHUTDOWN, command, environment


class _Slot:
    def __init__(self, inbox):
        self.inbox = inbox
        self.process = None
        self.tree = None
        self.log = None
        self.taken = False
        self.starts = 0


class HelperPool:
    """Warm helpers, one per slot. `program` is the command that runs rebuild_helper, without its arguments:
    by default this interpreter or this packaged app; the benchmark script gives the packaged app it drives."""

    def __init__(self, slots, threads=0, root=None, program=None):
        self.threads = max(0, int(threads or 0))
        self.program = list(program) if program else command()
        self.environment = None if program else environment()      # a given program is a packaged app: as it is
        self.root = Path(tempfile.mkdtemp(prefix='flatface-helpers-', dir=root))
        self._lock = threading.Lock()
        self._slots = [_Slot(self.root / f'helper-{index + 1}') for index in range(max(1, int(slots)))]
        for slot in self._slots:
            slot.inbox.mkdir()
            self._start(slot)

    def _start(self, slot):
        for name in (READY, IDLE, SHUTDOWN, HANDOVER, ENDING):
            (slot.inbox / name).unlink(missing_ok=True)
        slot.log = (slot.inbox / 'helper.log').open('ab')
        slot.tree = ProcessTree()
        slot.process = subprocess.Popen([*self.program, '--serve', str(slot.inbox), str(self.threads)],
                                        env=self.environment, stdin=subprocess.DEVNULL, stdout=slot.log,
                                        stderr=subprocess.STDOUT, **ProcessTree.popen_options())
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

    def _slot(self, inbox):
        inbox = Path(inbox)
        return next(slot for slot in self._slots if slot.inbox == inbox)

    def acquire(self):
        """The inbox of a free slot's helper, for one part's worker; None when every slot is taken."""
        with self._lock:
            for slot in self._slots:
                if not slot.taken:
                    slot.taken = True
                    if self._ended(slot):
                        self._stop(slot)
                        self._start(slot)
                    return str(slot.inbox)
        return None

    def release(self, inbox, fresh=False, restart=True):
        """The part that had this slot is over. With `fresh` (it ended abnormally) its helper is started anew, or
        with `restart` False (the run is being cancelled) not until the slot is next taken."""
        with self._lock:
            slot = self._slot(inbox)
            if fresh or self._ended(slot):
                self._stop(slot)
                if restart:
                    self._start(slot)
            slot.taken = False

    @staticmethod
    def _ended(slot):
        return slot.process is None or slot.process.poll() is not None or (slot.inbox / ENDING).exists()

    def grow(self, slots):
        """Make sure the pool has at least `slots` slots, each free one with a helper (see WorkerPool.grow)."""
        with self._lock:
            while len(self._slots) < slots:
                slot = _Slot(self.root / f'helper-{len(self._slots) + 1}')
                slot.inbox.mkdir()
                self._slots.append(slot)
            for slot in self._slots:
                if not slot.taken and self._ended(slot):
                    self._stop(slot)
                    self._start(slot)

    def memory_bytes(self, inbox):
        """Resident memory of the helper serving this inbox now."""
        slot = self._slot(inbox)
        return slot.tree.memory_bytes() if slot.tree is not None else 0

    def warm(self):
        """How many helpers have imported the engine and can take a part."""
        return sum(1 for slot in self._slots if (slot.inbox / READY).exists())

    def starts(self):
        return sum(slot.starts for slot in self._slots)

    def close(self):
        """Stop every helper and remove the inboxes."""
        with self._lock:
            for slot in self._slots:
                try:
                    (slot.inbox / SHUTDOWN).touch()
                except OSError:
                    pass
                self._stop(slot)
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
