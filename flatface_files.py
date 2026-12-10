"""Filesystem operations shared by the converter and the desktop app."""

import hashlib
import json
import os
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

# The mesh files the app reads (flatface/mesh_formats.py reads them). Kept here as well so the window can offer them
# without importing the engine; tests/test_mesh_formats.py checks the two lists agree.
MESH_SUFFIXES = ('.stl', '.3mf', '.obj', '.ply', '.amf', '.step', '.stp', '.iges', '.igs')
FOLDER_SUFFIXES = ('.stl', '.3mf', '.obj', '.ply', '.amf')    # STEP and IGES in a folder are usually results
MESH_FILE_TYPES = [('Mesh files', '*.stl *.3mf *.obj *.ply *.amf *.step *.stp *.iges *.igs'),
                   ('STL', '*.stl'), ('3MF', '*.3mf'), ('OBJ', '*.obj'), ('PLY', '*.ply'), ('AMF', '*.amf'),
                   ('Faceted STEP or IGES', '*.step *.stp *.iges *.igs'), ('All files', '*.*')]


def filesystem_path(path, *, reserve=0):
    """Use extended Windows paths when needed, including on UNC shares."""
    full = os.path.abspath(path)
    if os.name == 'nt' and len(full) + reserve >= 248 and not full.startswith(('\\\\?\\', '\\\\.\\')):
        if full.startswith('\\\\'):
            full = '\\\\?\\UNC\\' + full[2:]
        else:
            full = '\\\\?\\' + full
    return Path(full)


def report_path(destination):
    return filesystem_path(Path(destination).with_suffix('.report.json'))


def _signature(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISDIR(info.st_mode):
        raise ValueError(f'Output path is a directory: {path}')
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f'Output path must be a regular file: {path}')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def output_snapshot(destination):
    """Identify both output paths so a caller can authorize their replacement."""
    return _signature(filesystem_path(destination)), _signature(report_path(destination))


def validate_output_paths(source, destination):
    source = filesystem_path(source)
    for output in (filesystem_path(destination), report_path(destination)):
        same_path = source == output
        if not same_path:
            try:
                same_path = source.samefile(output)
            except FileNotFoundError:
                pass
        if same_path:
            raise ValueError('The STEP and report paths must differ from the source file.')


def _move_output(staged, target, previous):
    if previous is not None:
        os.replace(staged, target)
    elif os.name == 'nt':
        os.rename(staged, target)  # Windows refuses to replace an existing path.
    else:
        os.link(staged, target)  # The enclosing staging directory is removed afterward.


@contextmanager
def _publication_lock(parent, sidecar):
    """Keep another converter from changing the same report during publication."""
    busy = 'Another conversion is publishing to this output. Try again in a moment.'
    if os.name == 'nt':
        # Delete-on-close also removes the marker after an unexpected process exit.
        key = hashlib.sha256(os.fsencode(sidecar.name.casefold())).hexdigest()[:16]
        marker = parent / f'.fff-publish-{key}'
        try:
            handle = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_TEMPORARY | os.O_RDWR, 0o600)
        except FileExistsError as exc:
            raise FileExistsError(busy) from exc
    else:
        import fcntl

        handle = os.open(parent, os.O_RDONLY)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(handle)
            if isinstance(exc, BlockingIOError):
                raise FileExistsError(busy) from exc
            raise
    try:
        yield
    finally:
        os.close(handle)


def _check_sha256(path, expected, label):
    with path.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != expected:
        raise ValueError(f'The {label} changed after validation. Rebuild the STEP and try again.')


def publish_step(source, staged_step, destination, report, *, expected_outputs=None,
                 expected_source_sha256=None, expected_step_sha256=None):
    """Publish a staged STEP and report, restoring the old report if STEP commit fails."""
    target = filesystem_path(destination)
    sidecar = report_path(destination)
    source = filesystem_path(source)
    staged_step = filesystem_path(staged_step)
    validate_output_paths(source, destination)
    if source.samefile(staged_step):
        raise ValueError('The staged STEP must differ from the source STL.')

    def confirm(path, signature):
        if _signature(path) != signature:
            raise FileExistsError(f'Output changed during conversion. Review the existing file and try again: {path}')

    parent = filesystem_path(target.parent, reserve=40)
    with _publication_lock(parent, sidecar):
        staging = Path(tempfile.mkdtemp(prefix='.fff-', dir=parent))
        keep_backup = False
        try:
            previous = output_snapshot(destination) if expected_outputs is None else expected_outputs
            confirm(target, previous[0])
            confirm(sidecar, previous[1])
            # Check regular-file status even for results without a worker digest.
            _signature(staged_step)
            payload = staged_step
            if expected_step_sha256 is not None:
                # Publish the checked copy, even if the original staging file is
                # changed after verification.
                payload = staging / 'validated.step'
                shutil.copyfile(staged_step, payload)
                _check_sha256(payload, expected_step_sha256, 'staged STEP')
            sidecar_backup = staging / 'previous-report.json'
            staged_report = staging / 'report.json'
            staged_report.write_text(
                json.dumps({**report, 'output_file': str(destination)}, indent=2), encoding='utf-8'
            )
            if previous[1] is not None:
                confirm(sidecar, previous[1])
                shutil.copy2(sidecar, sidecar_backup, follow_symlinks=False)
            if expected_source_sha256 is not None:
                _check_sha256(source, expected_source_sha256, 'source STL')
            validate_output_paths(source, destination)
            confirm(target, previous[0])
            confirm(sidecar, previous[1])
            staged_signature = _signature(staged_report)
            _move_output(staged_report, sidecar, previous[1])
            try:
                confirm(target, previous[0])
                _move_output(payload, target, previous[0])
            except BaseException as exc:
                try:
                    if _signature(sidecar) != staged_signature:
                        raise FileExistsError('The report changed during publication.')
                    if previous[1] is None:
                        sidecar.unlink()
                    else:
                        os.replace(sidecar_backup, sidecar)
                except (OSError, ValueError) as rollback_error:
                    keep_backup = previous[1] is not None
                    recovery = (f' Previous report saved at {sidecar_backup}.' if keep_backup else
                                ' Check the destination report before retrying.')
                    raise OSError(f'{exc} Could not restore the destination report. {rollback_error}{recovery}') from exc
                raise
        finally:
            if not keep_backup:
                shutil.rmtree(staging, ignore_errors=True)
