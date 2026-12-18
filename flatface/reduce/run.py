"""Reduce faces further (experimental, opt-in: rebuild option reduce_faces, command line --reduce-faces).

The face-reduction work's merged pipeline, run on top of the engine's accepted result. It was measured on 27 parts
and 28 fixtures (2026-12-17/18, frozen set PIPE-1218-0801): 12 of the 27 parts got a file with fewer faces, 15,221
faces in all against the engine's 25,665, and none was worse than the engine's result. Its code is in code/, file for
file as measured (code/MANIFEST.sha256), and it runs as measured: code/feature-rebuild/batch.py takes the part, with
the one setting of setting.json, and runs
  - the feature rebuild (a sharp solid carved from the recognised surfaces, its blends rebuilt), its second pass, and
    the local splice of the engine's solid into the places it misses;
  - candidates made from the engine's solid: the lettering walls and the region loop;
  - judge.py on each candidate against the STL and the engine's result.
A candidate counts only if it is not worse than the engine's result anywhere: no STL vertex lies farther from it
than max(5 um, its distance to the engine's solid), and it misses the STL's surface nowhere the engine's solid does
not. Of those, the one with the fewest faces is the part's file if it has at most 0.9 x the engine's faces;
otherwise the engine's result stands. A stage that fails, runs out of time or is stopped for memory gives no
candidate; that is recorded, never fatal.

Each stage is a process of its own, started from the part's worker, so it is in the part's process job: Cancel and
the part's limits stop all of it at once. From source the stages run as measured (`python -I <script>`); in the
packaged app as `Demeshify.exe -I <script>` (stage.py). Memory is the machine's free commit memory: a stage starts
only with START_GUARD_GB free, a light one with LIGHT_GUARD_GB (driver.py); it waits up to START_WAIT_SECONDS for that,
then is skipped as "machine memory". It is stopped below FLOOR_GB, and its processes may commit STAGE_LIMIT_GB together.
The whole phase ends after PART_SECONDS. These limits decide only whether a stage runs, never what it computes.

This file runs in the part's worker; it imports no CAD module.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from time import monotonic, perf_counter, sleep

CODE = Path(__file__).resolve().parent / 'code'
DRIVER = CODE / 'feature-rebuild' / 'batch.py'
START = Path(__file__).with_name('driver.py')          # starts DRIVER, with the light stages' own start guard
PART_SECONDS = 18_000         # the measurement's limit for one part (timeout 18000 around batch.py)
STAGE_LIMIT_GB = 8            # batch.py --mem-gb: a stage's processes together
START_GUARD_GB = 4.5          # batch.py --min-free-gb: free commit memory a stage needs to start. The blend fit took
                              # 1.2 to 2.1 GB on every part, so from less than this it would only meet the floor
LIGHT_GUARD_GB = 3.5          # driver.py --light-free-gb: the same for the lettering walls and the judge (0.4 GB at most)
FLOOR_GB = 3                  # batch.py --floor-gb: a running stage is stopped below this
START_WAIT_SECONDS = 900      # FEATURE_START_WAIT_S: how long a stage waits for START_GUARD_GB (measured: 7200)
POLL_SECONDS = 1.0
ENGINE = '0.6.1'              # what the pipeline calls the engine's result

# the stage scripts, as the status line names them
STAGE_NAMES = {
    'bounded.py': 'carving the sharp solid', 'sharp.py': 'carving the sharp solid',
    'blendfit_par.py': 'fitting the blends', 'blendfit.py': 'fitting the blends',
    'features_auto.py': 'listing the blends', 'refillet.py': 'rebuilding the blends',
    'post.py': 'analytic faces and the first check', 'second_pass.py': 'planning the second pass',
    'consumed_retry.py': 'consumed faces', 'splice_stage.py': 'local splice',
    'letters_extrude.py': 'lettering walls', 'region_stage.py': 'region loop', 'judge.py': 'checking a candidate',
}
_CANDIDATES = {'walls': 'checking the lettering walls', 'region': 'checking the region loop'}
_STOPPED = ('timeout', 'memory', 'machine memory')


def setting():
    """The one setting every part ran with in the measurement."""
    return json.loads((Path(__file__).with_name('setting.json')).read_text(encoding='utf-8'))


def unsupported(source_path, units):
    """Why this input is not reduced in this version, or None."""
    if Path(source_path).suffix.lower() != '.stl' or units != 'mm':
        return 'this version reduces STL files in millimetres only, as measured'
    return None


def part_name(source_path):
    """The part's name in the pipeline's folder: never 'second', which batch.py keeps for its second pass, and short,
    since the pipeline's own paths repeat it (Windows paths end at 260 characters). It only labels files."""
    stem = re.sub(r'[^A-Za-z0-9_-]+', '_', Path(source_path).stem).strip('_')[:24].strip('_')
    return 'part-' + (stem or 'mesh')


def program():
    """What runs a stage: this interpreter from source (the venv's python.exe when the worker came from a venv, as
    the measurement ran), the packaged app itself when frozen (stage.py)."""
    return sys.executable


def engine_root():
    """The folder that holds flatface/, for the stages that use the engine (the grouping pass)."""
    if getattr(sys, 'frozen', False):
        return str(getattr(sys, '_MEIPASS', Path(sys.executable).parent))
    return str(Path(__file__).resolve().parents[2])


def environment(folder):
    environment = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith(('FEATURE_', 'PERF_')) and key != '__PYVENV_LAUNCHER__'}
    environment.update(
        OPENBLAS_NUM_THREADS='1', PYTHONDONTWRITEBYTECODE='1', FEATURE_PY=program(), FEATURE_ROOT=str(folder),
        FEATURE_CORNERS=str(CODE / 'carve-corners'), FEATURE_PATCHFIT=str(CODE / 'patchfit'),
        FEATURE_REGION=str(CODE / 'region'), FEATURE_WALLS=str(CODE / 'walls'), FEATURE_ENGINE_ROOT=engine_root(),
        FEATURE_START_WAIT_S=str(START_WAIT_SECONDS),
        FEATURE_CHECK_CACHE=str(Path(folder) / 'check-cache'))     # else beside the code: its entries are keyed by
    return environment                                             # the files' hashes, so any folder gives the same


def _keep_memory_log(folder, code=None):
    """batch.py notes waits for memory, stages stopped at the floor and allocation errors beside its own code: the
    part's folder keeps the notes, the code folder stays as it was shipped."""
    log = (CODE if code is None else Path(code)) / 'feature-rebuild' / 'memory-floor.log'
    try:
        notes = log.read_text(encoding='utf-8', errors='replace')
        with open(Path(folder) / 'memory-floor.log', 'a', encoding='utf-8') as kept:
            kept.write(notes)
        log.unlink()
    except OSError:                       # none, or a read-only folder where batch.py could not write it either
        pass


def command(parts_list, out, name):
    return [program(), '-I', str(START), str(parts_list), str(out), '--jobs', '1', '--mem-gb', str(STAGE_LIMIT_GB),
            '--min-free-gb', str(START_GUARD_GB), '--light-free-gb', str(LIGHT_GUARD_GB), '--floor-gb', str(FLOOR_GB),
            '--only', name]


class _Progress:
    """The stage running now, from the newest command line in the part's logs (its own and its second pass's)."""

    def __init__(self, part_dir):
        self.logs = [part_dir / 'log.txt', part_dir / 'second' / 'log.txt']
        self.read = {}
        self.latest = {}
        self.seen = 0                     # lines seen so far: the newest command line is the last one seen

    def _scan(self, log):
        try:
            with open(log, 'rb') as stream:
                stream.seek(self.read.get(log, 0))
                chunk = stream.read()
        except OSError:
            return
        end = chunk.rfind(b'\n')
        if end < 0:
            return
        self.read[log] = self.read.get(log, 0) + end + 1
        for raw in chunk[:end].decode('utf-8', 'replace').splitlines():
            if raw.startswith('$ '):
                self.seen += 1
                self.latest[log] = [_label(raw[2:]), False, self.seen]
            elif raw.startswith('[waiting for') and log in self.latest:
                self.latest[log][1] = True
            elif raw.startswith('[exit') and log in self.latest:
                self.latest[log][1] = False

    def now(self):
        for log in self.logs:
            self._scan(log)
        if not self.latest:
            return 'starting'
        label, waiting, _ = max(self.latest.values(), key=lambda item: item[2])
        return label + (' (waiting for free memory)' if waiting else '')


def _label(command_line):
    """The status line's name for a stage, from its command line as batch.run logs it (unquoted)."""
    text = command_line.replace('\\', '/')
    script = next((word for word in text.split() if word.lower().endswith('.py')), '')
    name = script.rsplit('/', 1)[-1]
    if name == 'judge.py':
        for folder, label in _CANDIDATES.items():
            if f'/{folder}/judge.json' in text:
                return label
        return 'checking the feature rebuild'
    return STAGE_NAMES.get(name, name or 'working')


def _stops(row):
    """The stages stopped for time or memory: {stage: why}."""
    out = {}

    def scan(stages, prefix=''):
        for key, stage in (stages or {}).items():
            code = str((stage or {}).get('exit'))
            if code.startswith(_STOPPED) or 'allocation error' in code:
                out[prefix + key] = code
    scan(row.get('stages'))
    scan((row.get('second') or {}).get('stages'), 'second pass: ')
    return out


def run(directory, source_path, engine_step, note=None, part_seconds=PART_SECONDS):
    """Run the pipeline for one part in <directory>/reduce; `engine_step` is the engine's accepted STEP. `note(text)`
    is told the stage running now. Returns (record, delivered STEP bytes or None)."""
    from ..process_tree import ProcessTree

    started = perf_counter()
    folder = Path(directory) / 'reduce'
    folder.mkdir()
    name = part_name(source_path)
    parts_list = folder / 'parts.json'
    parts_list.write_text(json.dumps([{'name': name, 'stl': str(source_path), 'v516': str(engine_step),
                                       'config': setting()}], indent=1), encoding='utf-8')
    out = folder / 'run'
    part_dir = out / name
    record = {'folder': f'reduce/run/{name}', 'part_seconds_limit': part_seconds,
              'memory_guards_gb': {'start': START_GUARD_GB, 'light_start': LIGHT_GUARD_GB, 'floor': FLOOR_GB,
                                   'stage': STAGE_LIMIT_GB},
              'start_wait_seconds': START_WAIT_SECONDS}
    stopped = None
    with open(folder / 'driver.log', 'ab') as log:
        tree = ProcessTree()
        try:
            process = subprocess.Popen(command(parts_list, out, name), cwd=str(folder), env=environment(folder),
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                       **ProcessTree.popen_options())
            try:
                tree.add(process)
            except OSError:
                process.kill()
                raise
            progress, shown, begun = _Progress(part_dir), None, monotonic()
            while process.poll() is None:
                if monotonic() - begun > part_seconds:
                    stopped = f'the {part_seconds:g} s limit for the whole phase'
                    tree.terminate()
                    break
                now = progress.now()
                if note is not None and now != shown:
                    note(now)
                    shown = now
                sleep(POLL_SECONDS)
            process.wait()
            record['driver_exit'] = process.returncode
            record['peak_bytes'] = tree.peak_bytes
        finally:
            tree.terminate()                  # nothing of the phase outlives it
            tree.close()
            _keep_memory_log(folder)
    record['seconds'] = round(perf_counter() - started, 1)
    row_path = part_dir / 'row.json'
    if stopped:
        record['kept'] = 'engine'
        record['why'] = f'the phase was stopped at {stopped}'
        return record, None
    try:
        row = json.loads(row_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        record['kept'] = 'engine'
        record['why'] = f'the pipeline ended without a result (exit {record.get("driver_exit")}); see {record["folder"]}'
        return record, None
    pipe = row.get('pipeline') or {}
    record.update(
        route=row.get('route'), engine_faces=pipe.get('ref_faces'), rule=pipe.get('rule'),
        threshold=pipe.get('threshold'), winner=pipe.get('winner'), faces=pipe.get('faces'),
        winner_at_0=pipe.get('winner_at_0'), delivered=pipe.get('delivered'), route_seconds=pipe.get('seconds'),
        stages={key: stage for key, stage in (row.get('stages') or {}).items()},
        candidates=[{key: candidate.get(key) for key in ('route', 'faces', 'verdicts', 'why', 'route_why')
                     if key in candidate} for candidate in pipe.get('candidates') or []],
        stopped_for_time_or_memory=_stops(row))
    final = part_dir / f'{name}.step'
    if not pipe or pipe.get('winner') in (None, ENGINE) or not final.is_file():
        record['kept'] = 'engine'
        record['why'] = _why_engine(pipe)
        return record, None
    record['kept'] = 'reduced'
    return record, final.read_bytes()


def _why_engine(pipe):
    if not pipe:
        return 'the pipeline gave no choice'
    passing = [candidate for candidate in pipe.get('candidates') or []
               if (candidate.get('verdicts') or {}).get(pipe.get('rule') or 'not_worse') and candidate.get('faces')]
    if not passing:
        return 'no candidate passed the checks'
    best = min(passing, key=lambda candidate: candidate['faces'])
    return (f'the best candidate ({best["route"]}, {best["faces"]:,} faces) does not have at most '
            f'{pipe.get("threshold", 0.9):g} x the engine\'s {pipe.get("ref_faces") or 0:,} faces')
