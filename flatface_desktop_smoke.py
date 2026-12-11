"""Drive the real desktop window through a repeatable release smoke workflow."""

import csv
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import sys
from time import monotonic
import traceback
from unittest.mock import patch

import flatface_workspace as workspace


RESULT_NAME = 'desktop-gui-smoke.json'
REBUILD = 'Rebuild (prototype)'


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _write_result(directory, result):
    with (directory / RESULT_NAME).open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False)
        stream.write('\n')


def _write_3mf(stl, destination):
    """The STL as a one-object 3MF holding its own float32 vertices (printed in full) and triangles: the same mesh."""
    import zipfile

    import numpy as np
    import trimesh

    mesh = trimesh.load_mesh(str(stl), file_type='stl', process=False)
    vertices, inverse = np.unique(np.asarray(mesh.vertices), axis=0, return_inverse=True)
    faces = inverse.ravel()[np.asarray(mesh.faces)]
    rows = ''.join(f'<vertex x="{x!r}" y="{y!r}" z="{z!r}"/>' for x, y, z in vertices.tolist())
    triangles = ''.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in faces.tolist())
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n'
             '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
             f'<resources><object id="1" type="model"><mesh><vertices>{rows}</vertices>'
             f'<triangles>{triangles}</triangles></mesh></object></resources><build><item objectid="1"/></build></model>')
    relationships = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                     '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                     '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
                     'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    with zipfile.ZipFile(destination, 'x', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('_rels/.rels', relationships)
        archive.writestr('3D/3dmodel.model', model)


def verify_desktop_workflow(start_ui, fixture, directory):
    """Invoke actual Tk callbacks and wait for the app's real worker and publisher."""
    import tkinter as tk
    from tkinter import ttk

    from flatface_rebuild_panel import RebuildPanel

    directory = Path(directory)
    fixture = Path(fixture)
    _require(not any(directory.iterdir()), 'Use a new empty directory for the desktop smoke run.')
    source = directory / 'hole plate.stl'
    batch = [directory / 'batch' / f'plate {letter}.stl' for letter in 'abc']
    data = directory / 'app data'                       # the window keeps its output, logs and settings here
    output = data / 'Output'
    log_path = directory / 'desktop.log'
    shutil.copyfile(fixture, source)
    for copy in batch:
        copy.parent.mkdir(exist_ok=True)
        shutil.copyfile(fixture, copy)
    original_hash = _sha256(source)
    chosen = [[source]]
    errors = []
    cases = []
    receipts = {}
    started = monotonic()
    earlier_root = os.environ.get('FLATFACE_DATA_ROOT')
    os.environ['FLATFACE_DATA_ROOT'] = str(data)

    window = tk.Tk()
    window.withdraw()

    def widgets(parent):
        for widget in parent.winfo_children():
            yield widget
            yield from widgets(widget)

    def button(text):
        return next(widget for widget in widgets(window)
                    if isinstance(widget, ttk.Button) and widget.cget('text') == text)

    def worker_idle(label):
        return str(button(label).cget('state')) != 'disabled'

    def runs():
        return sorted(item for item in output.iterdir() if item.is_dir()) if output.is_dir() else []

    def newest(label):
        pattern = re.compile(r'\d{4}-\d\d-\d\d \d\d-\d\d-\d\d ' + re.escape(label) + r'( \(\d+\))?')
        matching = [run for run in runs() if pattern.fullmatch(run.name)]
        _require(bool(matching), f'No run folder named for {label} in {output}.')
        return matching[-1]

    def only_new(before):
        new = [run for run in runs() if run not in before]
        _require(len(new) == 1, f'Expected one new run folder, found {[run.name for run in new]}.')
        return new[0]

    def relative(path):
        return Path(path).relative_to(directory).as_posix()

    def ready_workers():
        """The process ids of the warm workers that have loaded the engine and wait for a part."""
        pids = []
        for ready in (data / 'Temp').glob('flatface-workers-*/worker-*/ready.json'):
            try:
                pids.append(json.loads(ready.read_text(encoding='utf-8'))['pid'])
            except (OSError, ValueError, KeyError):
                pass
        return sorted(pids)

    def task():
        workflow = next(widget for widget in widgets(window)
                        if isinstance(widget, ttk.Combobox) and REBUILD in widget.cget('values'))
        _require(tuple(workflow.cget('values')) == ('Direct planar', REBUILD),
                 'The workflow list is not Direct planar and Rebuild (prototype).')
        profile = next(widget for widget in widgets(window)
                       if isinstance(widget, ttk.Combobox) and 'Balanced' in widget.cget('values'))
        _require(profile.get() == 'Balanced', 'The window did not start with the Balanced profile.')
        cases.append('workflow_choices')

        button('Browse STL…').invoke()
        button('Analyze STL').invoke()
        yield lambda: worker_idle('Analyze STL')
        _require('520 STL triangles' in log_path.read_text(encoding='utf-8', errors='replace'),
                 'Direct Analyze did not report the bundled fixture.')
        _require(not runs(), 'Direct Analyze wrote output.')
        cases.append('direct_analyze')

        button('Build STEP').invoke()
        yield lambda: worker_idle('Build STEP')
        direct_run = newest('hole plate')
        destination = direct_run / 'hole plate.step'
        _require(destination.is_file(), 'Direct Build STEP did not save hole plate.step in its run folder.')
        published_hash = _sha256(destination)
        text = destination.read_text(encoding='ascii', errors='replace')
        saved_report = _read_json(direct_run / 'hole plate.report.json')
        _require(text.count('ADVANCED_FACE') == 132 and saved_report['output_cad_faces'] == 132
                 and saved_report['output_valid'] and Path(saved_report['output_file']) == destination,
                 'Direct planar did not save the 132-face STEP and its report in the run folder.')
        _require(sorted(item.name for item in direct_run.iterdir()) == ['hole plate.report.json', 'hole plate.step'],
                 'The Direct planar run folder holds more than the STEP and its report.')
        receipts.update(step=relative(destination), step_sha256=published_hash)
        cases.append('direct_publication')

        workflow.current(workflow.cget('values').index(REBUILD))
        rebuild_panel = next(widget for widget in widgets(window) if isinstance(widget, RebuildPanel))
        _require(rebuild_panel.grid_info(), 'Rebuild mode did not show its own settings.')
        before = runs()
        button('Analyze STL').invoke()
        _require(len(errors) == 1 and 'Confirm the STL coordinate units' in errors.pop(),
                 'Rebuild proceeded without confirming units.')
        _require(runs() == before, 'The unconfirmed job wrote output.')
        cases.append('units_confirmation')

        rebuild_panel.acknowledge.invoke()
        button('Analyze STL').invoke()
        yield lambda: worker_idle('Analyze STL')
        analysed = newest('analysis hole plate')
        report = _read_json(analysed / 'Details' / 'report.json')
        surfaces = report['stages']['recognition']['surfaces']
        _require(report['status'] == 'analysis_complete' and surfaces['planes'] == 6 and surfaces['cylinders'] == 1
                 and surfaces['threads'] == 0, 'Rebuild Analyze did not find six planes and one cylinder.')
        _require(not list(analysed.rglob('*.step')), 'Rebuild Analyze wrote a STEP.')
        cases.append('rebuild_analyze')

        before = runs()
        button('Build STEP').invoke()
        yield lambda: worker_idle('Build STEP')
        rebuilt_run = only_new(before)
        rebuilt_destination = rebuilt_run / 'hole plate.step'
        rebuilt_report = _read_json(rebuilt_run / 'Details' / 'report.json')
        outcome = rebuilt_report['stages']['result']
        _require(rebuilt_report['status'] == 'accepted' and outcome['faces'] == 7
                 and outcome['face_kinds'] == {'plane': 6, 'cylinder': 1}
                 and outcome['max_deviation_mm'] <= outcome['deviation_limit_mm'],
                 'The rebuild did not produce six planes and one cylinder within the deviation limit.')
        _require(rebuilt_destination.is_file(), 'The rebuild did not save hole plate.step in its run folder.')
        rebuilt_hash = _sha256(rebuilt_destination)
        rebuilt_text = rebuilt_destination.read_text(encoding='ascii', errors='replace')
        _require(rebuilt_hash == _sha256(rebuilt_run / 'Details' / rebuilt_report['accepted_step'])
                 and rebuilt_text.count('CYLINDRICAL_SURFACE') == 1 and rebuilt_text.count('ADVANCED_FACE') == 7,
                 'The saved rebuild is not the accepted seven-face STEP with one true cylinder.')
        rebuilt_sidecar = _read_json(rebuilt_run / 'hole plate.report.json')
        _require(rebuilt_sidecar['publication'] == rebuilt_report['publication']
                 and rebuilt_sidecar['publication']['status'] == 'published'
                 and rebuilt_sidecar['publication']['sha256'] == rebuilt_hash
                 and Path(rebuilt_sidecar['diagnostics_folder']) == rebuilt_run / 'Details',
                 'The rebuilt STEP and its publication records do not agree.')
        _require((rebuilt_run / 'Details' / 'sections.dxf').is_file()
                 and (rebuilt_run / 'Details' / rebuilt_report['artifacts']['fusion-script']['path']).is_file(),
                 'The rebuild did not keep its section DXF and Fusion script in Details.')
        _require(_sha256(source) == original_hash and _sha256(destination) == published_hash,
                 'The rebuild changed the source STL or the earlier STEP.')
        _require(not errors, f'Unexpected desktop errors: {errors}')
        receipts.update(rebuilt_step=relative(rebuilt_destination), rebuilt_step_sha256=rebuilt_hash,
                        rebuild_report=relative(rebuilt_run / 'Details' / 'report.json'))
        cases.append('rebuild_publication')

        # The worker that analysed the plate stayed warm and built it in the next run.
        _require(rebuilt_report.get('worker_process_id') == report.get('worker_process_id') is not None,
                 'The analysis and the build of the plate did not run on one warm worker kept between the runs.')
        cases.append('warm_between_runs')

        chosen[0] = batch
        profile.current(profile.cget('values').index('Maximum'))
        before = runs()
        button('Browse STL…').invoke()
        _require(not rebuild_panel.confirmed.get(), 'Choosing other STLs did not ask for the units again.')
        rebuild_panel.acknowledge.invoke()
        # Choosing the STLs starts the warm workers the batch will use (Maximum: two at once, all threads).
        yield lambda: len(ready_workers()) == 2
        prepared = ready_workers()
        plain_options = rebuild_panel.options
        # The plates are small: let the warm helpers take them all the same, to run that path in the packaged app.
        with patch.object(rebuild_panel, 'options',
                          lambda *args: {**plain_options(*args), 'warm_helper_min_triangles': 0}):
            button('Build STEP').invoke()
        yield lambda: worker_idle('Build STEP')
        batch_run = only_new(before)
        _require(batch_run.name.endswith('batch of 3'), f'The batch folder is named {batch_run.name}.')
        with (batch_run / 'summary.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        _require([row['part'] for row in rows] == ['plate a', 'plate b', 'plate c']
                 and all(row['outcome'] == 'saved' and row['faces'] == '7' for row in rows),
                 f'The batch summary does not list the three parts as saved with 7 faces: {rows}')
        workers = []
        for row in rows:
            step = batch_run / row['step']
            _require(step == batch_run / row['part'] / f"{row['part']}.step" and step.is_file()
                     and step.read_text(encoding='ascii', errors='replace').count('ADVANCED_FACE') == 7,
                     f'The batch did not save {row["part"]} in its own folder.')
            report = json.loads((batch_run / row['part'] / 'Details' / 'report.json').read_text(encoding='utf-8'))
            helpers = report.get('helpers', [])
            _require([(helper.get('process'), helper.get('outcome')) for helper in helpers]
                     == [('warm', 'not needed: a constructed route matched')],
                     f'{row["part"]} did not hand its STL-surface route to a warm helper: {helpers}')
            workers.append(report.get('worker_process_id'))
        # three parts, two at once: one warm worker did two of them, and both were ready before Build was pressed
        _require(len(set(workers)) == 2, f'The parts were not done by two warm workers in turn: {workers}')
        _require(sorted(set(workers)) == prepared,
                 f'The parts were not done by the warm workers started when the STLs were chosen: {workers}, {prepared}')
        receipts.update(batch_summary=relative(batch_run / 'summary.csv'))
        cases.append('batch_of_three')

        chosen[0] = [source]
        profile.current(profile.cget('values').index('Balanced'))
        button('Browse STL…').invoke()
        rebuild_panel.acknowledge.invoke()
        before = runs()
        checkpoint = None

        def worker_ready_to_cancel():
            nonlocal checkpoint
            new = [run for run in runs() if run not in before]
            if new and (new[0] / 'Details' / 'report.json').is_file():
                try:
                    if _read_json(new[0] / 'Details' / 'report.json').get('status') == 'running':
                        checkpoint = new[0]
                except (OSError, ValueError):
                    pass                                # the worker may be replacing its checkpoint
            return checkpoint is not None or worker_idle('Build STEP')

        button('Build STEP').invoke()
        yield worker_ready_to_cancel
        _require(checkpoint is not None and str(button('Cancel').cget('state')) != 'disabled',
                 'The worker was not active when the GUI cancellation was requested.')
        button('Cancel').invoke()
        yield lambda: worker_idle('Build STEP')
        stopped = _read_json(checkpoint / 'Details' / 'report.json')
        _require(stopped['status'] == 'rejected' and stopped['accepted_step'] is None
                 and stopped['publication']['status'] == 'not_published'
                 and 'Cancelled' in stopped['error'], 'The cancelled run did not keep its rejection report.')
        _require(not (checkpoint / 'hole plate.step').exists(), 'The cancelled run saved a STEP.')
        _require(_sha256(source) == original_hash and _sha256(fixture) == original_hash,
                 'The workflow modified a source STL.')
        _require(_sha256(destination) == published_hash and _sha256(rebuilt_destination) == rebuilt_hash,
                 'The cancelled run changed an earlier STEP.')
        _require(not errors, f'Unexpected desktop errors: {errors}')
        receipts.update(cancelled_report=relative(checkpoint / 'Details' / 'report.json'), source_sha256=original_hash)
        cases.append('active_worker_cancel')

        # The same plate as a 3MF, chosen with Browse STL...: it holds the STL's own vertices, so the same solid.
        plate_3mf = directory / 'hole plate 3mf.3mf'
        _write_3mf(source, plate_3mf)
        chosen[0] = [plate_3mf]
        button('Browse STL…').invoke()
        rebuild_panel.acknowledge.invoke()
        before = runs()
        button('Build STEP').invoke()
        yield lambda: worker_idle('Build STEP')
        mesh_run = only_new(before)
        mesh_report = _read_json(mesh_run / 'Details' / 'report.json')
        mesh_outcome = mesh_report['stages'].get('result', {})
        _require(mesh_report['status'] == 'accepted' and mesh_report['source'].get('format') == '3mf'
                 and mesh_report['source'].get('units_in_file') == 'millimeter'
                 and mesh_outcome.get('faces') == 7 and mesh_outcome.get('face_kinds') == {'plane': 6, 'cylinder': 1},
                 'The 3MF of the plate was not rebuilt as six planes and one cylinder.')
        _require((mesh_run / 'hole plate 3mf.step').is_file(), 'The 3MF rebuild did not save its STEP in its run folder.')
        _require(_sha256(source) == original_hash, 'The 3MF run changed the source STL.')
        _require(not errors, f'Unexpected desktop errors: {errors}')
        receipts.update(mesh_3mf_report=relative(mesh_run / 'Details' / 'report.json'))
        cases.append('mesh_3mf')

    commands = task()
    waiting = None
    failures = []

    def drive():
        nonlocal waiting
        try:
            _require(monotonic() - started < 420, f'Desktop workflow timed out after cases {cases}.')
            if waiting is None or waiting():
                waiting = next(commands)
        except StopIteration:
            window.quit()
            return
        except Exception as exc:
            failures.append(exc)
            # Ask the real close handler to reap any worker still active.
            closer = window.protocol('WM_DELETE_WINDOW')
            if closer:
                window.after(5000, window.quit)
                window.tk.call(closer)
            else:
                window.quit()
            return
        window.after(60, drive)

    try:
        with (
            patch('tkinter.Tk', return_value=window),
            patch('tkinter.filedialog.askopenfilenames', side_effect=lambda **_options: tuple(map(str, chosen[0]))),
            patch('tkinter.filedialog.askdirectory', return_value=str(output)),
            patch('tkinter.messagebox.askyesno', return_value=True),
            patch('tkinter.messagebox.showerror', side_effect=lambda _title, message, **_args: errors.append(message)),
        ):
            window.after(0, drive)
            start_ui(log_path)
        if failures:
            raise failures[0]
    finally:
        if earlier_root is None:
            os.environ.pop('FLATFACE_DATA_ROOT', None)
        else:
            os.environ['FLATFACE_DATA_ROOT'] = earlier_root
        try:
            window.destroy()
        except tk.TclError:
            pass  # The close handler may already have destroyed it on failure.
    leftovers = list((data / 'Temp').glob('flatface-*'))
    _require(not leftovers, f'The warm workers and helpers were not cleared away with the window: {leftovers}')
    return {
        'status': 'passed', 'frozen': bool(getattr(sys, 'frozen', False)),
        'cases': cases, 'elapsed_seconds': round(monotonic() - started, 3), **receipts,
    }


def run_frozen_smoke(start_ui, fixture, directory):
    """Run the hidden release-test entry point without touching existing files."""
    directory = Path(directory)
    try:
        directory.mkdir(exist_ok=False)
    except OSError:
        return 2
    try:
        result = verify_desktop_workflow(start_ui, fixture, directory)
    except Exception as exc:
        _write_result(directory, {'status': 'failed', 'error': str(exc), 'traceback': traceback.format_exc()})
        return 2
    _write_result(directory, result)
    return 0
