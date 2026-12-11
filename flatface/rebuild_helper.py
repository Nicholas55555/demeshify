"""Build the solid on the STL's own surface in a process of its own, beside the rest of a rebuild.

The rebuild tries its constructed routes first and falls back to the STL's own surface when none of
them matches. Run one after the other, a part that needs the fallback waits for the constructed
routes first; on the largest parts that is minutes. With more than one process allowed, the worker
hands this route to a helper as soon as the surfaces are recognised, and the two run side by side. If a
constructed route matches, the helper is stopped; otherwise its solid is used exactly as if the
worker had built it: the same inputs give the same solid, which is passed back in OpenCascade's
exact binary format.

A helper is either
  started for one part (cold): the worker starts it, it builds one solid and ends;
      python -m flatface.rebuild_helper <folder>
      Demeshify.exe --_rebuild-helper <folder>                  (the packaged app)
  or warm: started before the parts that use it by whatever runs a batch (the desktop app, the
  benchmark script; see helper_pool.py), it imports the engine once and then builds one part's solid
  after another, each handed to it through its inbox folder;
      python -m flatface.rebuild_helper --serve <inbox> <threads>
      Demeshify.exe --_rebuild-helper --serve <inbox> <threads>
  Starting a process and importing the engine takes seconds, which on a small part is more than the
  route takes; a warm helper has done it already.

The task folder: the worker writes task.pkl; the helper writes solid.bin, outcome.pkl and, last,
done.json, so the worker never reads a half-written result. The inbox: the warm helper writes
ready.json (its process id) once it has imported the engine, and keeps `idle` there while it waits;
the worker hands it a task by writing task.json, and stops that task early by writing stop-<task id>; what the
helper prints for a task goes to log-<task id>.txt there. A warm helper that will not take another part
(worker_pool.allowance: it holds too much memory after one) leaves `ending` there for its pool.
"""
from __future__ import annotations

import json
import os
import pickle
import subprocess
import sys
import traceback
import uuid
from pathlib import Path
from time import monotonic, perf_counter, sleep

TASK, SOLID, OUTCOME, DONE, LOG = 'task.pkl', 'solid.bin', 'outcome.pkl', 'done.json', 'helper.log'
READY, IDLE, HANDOVER, SHUTDOWN, ENDING = 'ready.json', 'idle', 'task.json', 'shutdown', 'ending'
MAX_TASKS = 500                       # a warm helper ends after this many parts; its pool starts a fresh one


def to_binary(shape):
    """A solid in OpenCascade's binary format, without triangles: exact, and the same bytes in any process."""
    import io

    from OCP.BinTools import BinTools, BinTools_FormatVersion

    stream = io.BytesIO()
    BinTools.Write_s(shape, stream, False, False, BinTools_FormatVersion.BinTools_FormatVersion_CURRENT)
    return stream.getvalue()


def from_binary(payload):
    import io

    from OCP.BinTools import BinTools
    from OCP.TopoDS import TopoDS_Shape

    shape = TopoDS_Shape()
    BinTools.Read_s(shape, io.BytesIO(payload))
    if shape.IsNull():
        raise RuntimeError('The solid built beside the worker could not be read back.')
    return shape


def through_binary(shape):
    """The solid as it comes back from the binary format.

    Reading it back normalises every direction again, which moves some in their last digit. A solid built
    beside the worker reaches the worker that way, so one built in the worker takes the same way too: a part
    then comes out the same, to the last digit, whichever profile built it."""
    return from_binary(to_binary(shape))


def use_threads(threads):
    """Let the kernel's own parallel work, and the compiled kernels', use at most this many threads in this process."""
    if not threads:
        return
    from OCP.OSD import OSD_ThreadPool

    from . import native

    pool = OSD_ThreadPool.DefaultPool_s()
    if pool.NbThreads() != int(threads):
        pool.Init(int(threads))
    if native.kernels is not None:
        native.kernels.set_threads(int(threads))


def _write_json(path, data):
    pending = path.with_name(path.name + '.incomplete')
    pending.write_text(json.dumps(data), encoding='utf-8')
    os.replace(pending, path)


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _work(folder):
    """Build the solid on the STL surface from task.pkl in `folder`, leave it there, and say what became of it."""
    from . import stopping

    started = perf_counter()
    status = {}
    try:
        task = pickle.loads((folder / TASK).read_bytes())
        use_threads(task.get('threads'))
        import trimesh

        from .rebuild_patches import build_on_mesh
        from .rebuild_repair import LeftAlone

        mesh = trimesh.Trimesh(vertices=task['vertices'], faces=task['faces'], process=False)
        named = {}
        try:
            from .rebuild_kernel import unchanging

            with unchanging(mesh):                    # the mesh does not change: trimesh need not check it each time
                shape, facts = build_on_mesh(mesh, task['found'], task['max_deviation'], named)
        except LeftAlone as exc:
            status = {'status': 'left_alone', 'reason': str(exc) or type(exc).__name__}
        else:
            (folder / SOLID).write_bytes(to_binary(shape))
            (folder / OUTCOME).write_bytes(pickle.dumps({'facts': facts, 'named': named},
                                                        protocol=pickle.HIGHEST_PROTOCOL))
            status = {'status': 'done'}
    except stopping.Stopped as exc:
        status = {'status': 'stopped', 'reason': str(exc)}
    except Exception as exc:
        traceback.print_exc()
        status = {'status': 'error', 'reason': str(exc) or type(exc).__name__}
    from flatface_volume_runtime import peak_working_set

    status.update(elapsed_seconds=round(perf_counter() - started, 4), peak_working_set_bytes=peak_working_set())
    return status


def run(folder):
    """A helper started for one part: build its solid and end."""
    folder = Path(folder)
    status = _work(folder)
    _write_json(folder / DONE, status)
    return 0 if status['status'] == 'done' else 2


def _output_to(path):
    """Send everything this process prints, Python's and the kernel's, to `path`; returns how to undo that."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.flush()
    saved = os.dup(1), os.dup(2)
    log = open(path, 'ab')
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)

    def restore():
        for stream in (sys.stdout, sys.stderr):
            if stream is not None:
                stream.flush()
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        os.close(saved[0])
        os.close(saved[1])
        log.close()
    return restore


def serve(inbox, threads=None):
    """A warm helper: import the engine once, then build the solid for each part handed over through `inbox`.

    Ends when the inbox holds `shutdown`, when the process that started it is gone, after MAX_TASKS parts, or
    when it holds more memory after a part than worker_pool.allowance() lets it carry into the next, so that a
    long batch does not carry one process's memory to its end.
    """
    import gc

    from flatface.process_tree import process_alive
    from flatface_volume_runtime import part_peak, peak_working_set  # noqa: F401  (imported now, as every task needs it)

    from . import rebuild_blends, rebuild_patches, rebuild_repair, stopping  # noqa: F401  (the warm part)
    from .process_tree import _working_set
    from .worker_pool import allowance

    inbox = Path(inbox)
    use_threads(threads)
    parent = os.getppid()
    ready_bytes = _working_set(os.getpid()) or 0
    _write_json(inbox / READY, {'pid': os.getpid(), 'threads': threads})
    done = 0
    try:
        while done < MAX_TASKS:
            (inbox / IDLE).touch()
            handed, last_look = None, monotonic()
            while handed is None:
                handed = _read_json(inbox / HANDOVER)
                if handed is not None:
                    break
                if monotonic() - last_look >= 1.0:
                    last_look = monotonic()
                    if (inbox / SHUTDOWN).exists() or not process_alive(parent):
                        return 0
                sleep(0.02)
            (inbox / HANDOVER).unlink(missing_ok=True)
            (inbox / IDLE).unlink(missing_ok=True)
            folder, task_id = Path(handed['folder']), handed['id']
            most = allowance(handed.get('memory_bytes'), ready_bytes)
            stop = inbox / f'stop-{task_id}'
            stopping.watch(stop)
            try:
                restore = _output_to(inbox / f'log-{task_id}.txt')    # not in the task's folder, which the worker
            except OSError:                                         # may take away while this still writes to it
                restore = None
            try:
                with part_peak():
                    status = _work(folder)
            finally:
                stopping.watch(None)
                if restore is not None:
                    restore()
            try:
                _write_json(folder / DONE, status)
            except OSError:                       # the worker gave the task up and took its folder away
                pass
            for leftover in inbox.glob('stop-*'):
                leftover.unlink(missing_ok=True)
            done += 1
            gc.collect()
            if done >= MAX_TASKS or (_working_set(os.getpid()) or 0) > most:
                (inbox / ENDING).touch()          # its pool starts a fresh helper instead of handing it a part
                return 0
    finally:
        (inbox / IDLE).unlink(missing_ok=True)
        (inbox / READY).unlink(missing_ok=True)


class Helper:
    """Worker side: the helper building one part's solid, and the folder it works in."""

    def __init__(self, folder, process=None, log=None, *, inbox=None, pid=None, task_id=None):
        self.folder, self.process, self._log = folder, process, log
        self.inbox, self.pid, self.task_id = inbox, pid, task_id

    @property
    def warm(self):
        return self.inbox is not None

    @staticmethod
    def _task(folder, mesh, found, max_deviation, threads):
        import numpy as np

        folder.mkdir(parents=True)
        task = {'vertices': np.array(mesh.vertices, dtype=float), 'faces': np.array(mesh.faces),
                'found': found, 'max_deviation': float(max_deviation), 'threads': threads}
        (folder / TASK).write_bytes(pickle.dumps(task, protocol=pickle.HIGHEST_PROTOCOL))

    @classmethod
    def start(cls, folder, mesh, found, max_deviation, threads=None):
        """Start a helper process for this part alone."""
        folder = Path(folder)
        cls._task(folder, mesh, found, max_deviation, threads)
        log = (folder / LOG).open('wb')
        try:
            process = subprocess.Popen(command(str(folder)), env=environment(), stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT,
                                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        except Exception:
            log.close()
            raise
        return cls(folder, process, log)

    @staticmethod
    def idle(inbox):
        """The process id of the warm helper serving `inbox` if it is waiting for a part now, else None."""
        from .process_tree import process_alive

        inbox = Path(inbox)
        ready = _read_json(inbox / READY)
        if (ready is None or not (inbox / IDLE).exists() or (inbox / HANDOVER).exists()
                or not process_alive(ready.get('pid'))):
            return None
        return ready['pid']

    @classmethod
    def hand_over(cls, inbox, folder, mesh, found, max_deviation, threads=None, wait=2.0, memory_bytes=None):
        """Give this part to the warm helper serving `inbox`, waiting up to `wait` seconds for it to be free.
        `memory_bytes` is the part's memory limit, which decides how much the helper may keep after it.
        Returns the Helper, or None when it is busy, still starting, or gone."""
        inbox, folder = Path(inbox), Path(folder)
        until = monotonic() + wait
        pid = cls.idle(inbox)
        while pid is None:
            if monotonic() >= until:
                return None
            sleep(0.02)
            pid = cls.idle(inbox)
        cls._task(folder, mesh, found, max_deviation, threads)
        task_id = uuid.uuid4().hex
        _write_json(inbox / HANDOVER, {'folder': str(folder), 'id': task_id, 'memory_bytes': memory_bytes})
        return cls(folder, inbox=inbox, pid=pid, task_id=task_id)

    def finished(self):
        if (self.folder / DONE).exists():
            return True
        if self.warm:
            from .process_tree import process_alive

            return not process_alive(self.pid)
        return self.process.poll() is not None

    def wait(self, until):
        """Wait for the result up to the monotonic time `until`. Returns the status, or None if out of time."""
        while not self.finished():
            if monotonic() >= until:
                return None
            sleep(0.05)
        if not self.warm:
            self.process.wait()
            self._log.close()
        status = _read_json(self.folder / DONE)
        if status is None:
            code = 'warm helper' if self.warm else self.process.returncode
            return {'status': 'error', 'reason': f'the helper process ended without a result ({code})'}
        return status

    def result(self):
        """The solid and what build_on_mesh reported, once wait() said done."""
        shape = from_binary((self.folder / SOLID).read_bytes())
        outcome = pickle.loads((self.folder / OUTCOME).read_bytes())
        return shape, outcome['facts'], outcome['named']

    def stop(self):
        """Stop the work on this part: a helper started for it ends; a warm helper drops it and waits for the next."""
        if self.warm:
            if not (self.folder / DONE).exists():
                try:
                    (self.inbox / f'stop-{self.task_id}').touch()
                except OSError:
                    pass
                until = monotonic() + 2.0                # let it reach a stopping point before the folder goes
                while not self.finished() and monotonic() < until:
                    sleep(0.02)
            return
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        self._log.close()

    def log_text(self):
        path = self.inbox / f'log-{self.task_id}.txt' if self.warm else self.folder / LOG
        try:
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            return ''
        if self.warm:
            try:
                path.unlink()
            except OSError:                              # still open in the helper: its pool clears the inbox
                pass
        return text


def command(*arguments):
    """The command line that runs this module with `arguments`, from source or in the packaged app."""
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--_rebuild-helper', *arguments]
    executable = sys.executable
    if os.name == 'nt' and sys.prefix != sys.base_prefix:
        # As for the worker: start the real interpreter, so that stopping it stops the work.
        executable = str(Path(sys.base_prefix) / 'python.exe')
    return [executable, '-m', 'flatface.rebuild_helper', *arguments]


def environment():
    environment = dict(os.environ)
    if not getattr(sys, 'frozen', False):
        root = str(Path(__file__).resolve().parents[1])
        environment['PYTHONPATH'] = root + os.pathsep + environment.get('PYTHONPATH', '')
        if os.name == 'nt' and sys.prefix != sys.base_prefix:
            environment['__PYVENV_LAUNCHER__'] = sys.executable
    return environment


def main(arguments):
    if len(arguments) in (2, 3) and arguments[0] == '--serve':
        threads = int(arguments[2]) if len(arguments) == 3 and int(arguments[2]) > 0 else None
        return serve(arguments[1], threads)
    if len(arguments) == 1:
        return run(arguments[0])
    raise SystemExit('usage: rebuild_helper <folder> | --serve <inbox> [threads]')


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
