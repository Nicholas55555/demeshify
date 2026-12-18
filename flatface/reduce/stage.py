"""One stage of Reduce faces further in the packaged app: what `python -I [-B] <script> ...` does from source.

The pipeline's stages start one another, and their own workers, as `<python> -I <script.py> <arguments>`, where
<python> is the program that runs them (FEATURE_PY, batch.PY, sys.executable). In the packaged app that program is
Demeshify.exe, and flatface_app hands such a command line here, as it hands --_rebuild-helper to rebuild_helper.py:

    Demeshify.exe -I [-B] <script inside flatface/reduce/code> <arguments>
    Demeshify.exe -I -B -c <zone_fix's worker launch> <arguments>

Only scripts inside the bundled code folder run, and driver.py, which starts them; as -c code only zone_fix's own launch
of its sampling workers, whose folders must lie in the code folder too. Anything else is refused (exit 2).

The process puts itself in a job of its own that is ended with it (Windows), so a stage stopped from outside (batch.run
kills a stage at its time limit or at the memory floor) takes the workers it started with it, as the venv's launcher
does for stages run from source. The part's own job (the desktop's or the command line's ProcessTree) holds every
stage as well, so Cancel stops all of them at once.
"""
from __future__ import annotations

import ast
import os
import re
import runpy
import sys
import traceback
from pathlib import Path

CODE = Path(__file__).resolve().parent / 'code'
START = CODE.with_name('driver.py')
# zone_fix.sampled_in_workers: 'import sys; sys.path[:0] = %r; import zone_fix; zone_fix.sample_worker(...)'
_ZONE_LAUNCH = re.compile(
    r'import sys; sys\.path\[:0\] = (\[[^\]]*\]); import zone_fix; zone_fix\.sample_worker\(sys\.argv\[1\], '
    r'sys\.argv\[2\], sys\.argv\[3\], sys\.argv\[4\], sys\.argv\[5\] == "1", sys\.argv\[6\]\)')


class Refused(Exception):
    """A command line that is not one of the bundled pipeline's own."""


def inside(path, code=None):
    """Whether `path` lies in the bundled code folder (or `code`)."""
    code = CODE if code is None else Path(code).resolve()
    try:
        resolved = Path(path).resolve()
    except (OSError, ValueError):
        return False
    return resolved != code and code in resolved.parents


def parse(argv, code=None):
    """('script', path, arguments) or ('code', text, arguments) from ['-I', ['-B'], <script> | '-c' <text>, ...]."""
    args = list(argv)
    if not args or args[0] != '-I':
        raise Refused('a stage command line starts with -I')
    args.pop(0)
    if args and args[0] == '-B':
        args.pop(0)
    if not args:
        raise Refused('no script given')
    if args[0] == '-c':
        if len(args) < 2:
            raise Refused('no code after -c')
        match = _ZONE_LAUNCH.fullmatch(args[1])
        if match is None:
            raise Refused("only zone_fix's own worker launch runs as -c code")
        try:
            folders = ast.literal_eval(match.group(1))
        except (ValueError, SyntaxError):
            folders = None
        if (not isinstance(folders, list) or not folders
                or not all(isinstance(folder, str) and inside(folder, code) for folder in folders)):
            raise Refused('the worker launch names folders outside the bundled code')
        return 'code', args[1], args[2:]
    script = args[0]
    bundled = inside(script, code) or Path(script).resolve() == START
    if not script.lower().endswith('.py') or not bundled or not Path(script).is_file():
        raise Refused(f'not a script of the bundled code: {script}')
    return 'script', script, args[1:]


def _streams():
    """The packaged app is a windowed program: give the stage the output its command line gave it (its log)."""
    for fd, name in ((1, 'stdout'), (2, 'stderr')):
        if getattr(sys, name) is None:
            try:
                os.fstat(fd)
                stream = open(fd, 'w', encoding='utf-8', errors='backslashreplace', buffering=1, closefd=False)
            except OSError:
                stream = open(os.devnull, 'w', encoding='utf-8')
            setattr(sys, name, stream)


def _contain():
    """A job of its own for this process, ended with it; nothing where Windows refuses one."""
    if os.name != 'nt':
        return
    try:
        from .._volume_runtime import contain_comparison_children

        contain_comparison_children()
    except Exception:            # noqa: BLE001 - the part's own job still stops it
        pass


def main(argv):
    try:
        kind, what, arguments = parse(argv)
    except Refused as exc:
        if sys.stderr is not None:
            print(f'Demeshify: refused: {exc}', file=sys.stderr)
        return 2
    _streams()
    sys.dont_write_bytecode = True          # -B; and the app's folder may be read-only
    _contain()
    try:
        if kind == 'code':
            sys.argv = ['-c', *arguments]
            exec(compile(what, '<string>', 'exec'), {'__name__': '__main__', '__builtins__': __builtins__})
        else:
            sys.argv = [what, *arguments]
            runpy.run_path(what, run_name='__main__')
    except SystemExit:
        raise
    except BaseException:                   # as python would: the trace to the stage's log, exit 1 (no dialog)
        traceback.print_exc()
        return 1
    finally:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except Exception:    # noqa: BLE001
                pass
    return 0
