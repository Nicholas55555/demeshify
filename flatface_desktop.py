"""The desktop window: one STL or many, each converted into a folder of its own.

Choose one STL, several, or a folder of them. Analyze or Build works through them one after another
(or a few at a time, as the performance profile allows); each part's result goes into its own folder
under the output folder, named by date, time and part, and a batch gets a summary.csv. Every worker
runs with its helpers in one process tree that is measured and stopped as a whole.

The workers and helpers are warm: started when STLs are chosen, before the run, and kept from one part and
one run to the next (flatface/worker_pool.py, flatface/helper_pool.py), so a part does not wait for a
process to start and load the engine.
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import tempfile
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic

import flatface_workspace as workspace
from flatface_watching import import_engine
from flatface_files import (FOLDER_SUFFIXES, MESH_FILE_TYPES, MESH_SUFFIXES, filesystem_path, output_snapshot,
                            publish_step, validate_output_paths)

PRESETS = {
    'Precision — default': (0.06, 0.002),
    'Near-exact': (0.01, 0.00002),
    'Gentle approximation': (0.35, 0.01),
}
UNITS = {'mm': 1.0, 'in': 25.4, 'cm': 10.0, 'm': 1000.0}
DEFAULT_FACE_LIMIT = 4_000
DEFAULT_TRIANGLE_LIMIT = 300_000
DIRECT_WORKFLOW = 'Direct planar'
WARM_IDLE_MS = 10 * 60 * 1000             # warm workers and helpers left unused this long are stopped
REBUILD_WORKFLOW = 'Rebuild (prototype)'
TITLE = 'Demeshify 0.6.3'


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')


def show_in_desktop(path):
    path = Path(path)
    if sys.platform == 'win32':
        os.startfile(str(path))
    else:
        opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
        subprocess.Popen([opener, str(path)])


def start_worker(request_path, log_file):
    """Start a desktop worker for one job, in a process tree of its own. Returns (process, tree)."""
    import_engine()
    from flatface.process_tree import ProcessTree

    executable, environment = sys.executable, dict(os.environ)
    arguments = ['--_worker', str(request_path)]
    if not getattr(sys, 'frozen', False):
        arguments.insert(0, str(Path(__file__).resolve().with_name('flatface_app.py')))
        if os.name == 'nt' and sys.prefix != sys.base_prefix:
            # The real interpreter, so that stopping it stops the CAD work, with the venv's packages.
            executable = str(Path(sys.base_prefix) / 'python.exe')
            environment['__PYVENV_LAUNCHER__'] = sys.executable
    tree = ProcessTree()
    process = subprocess.Popen([executable, *arguments], stdin=subprocess.DEVNULL, stdout=log_file,
                               stderr=subprocess.STDOUT, env=environment, **ProcessTree.popen_options())
    try:
        tree.add(process)
    except OSError:
        process.kill()
        process.wait()
        tree.close()
        raise
    return process, tree


def find_stls(path):
    """The meshes a typed or chosen path stands for: the file itself, or every mesh file directly in a folder
    (STL, 3MF, OBJ, PLY, AMF; a folder's STEP and IGES files are usually results, so only chosen one by one).
    A part saved in several formats under one name is taken once, in the first of FOLDER_SUFFIXES' formats."""
    path = Path(path)
    if path.is_dir():
        chosen = {}
        for item in path.iterdir():
            suffix = item.suffix.lower()
            if item.is_file() and suffix in FOLDER_SUFFIXES:
                key = item.stem.lower()
                if key not in chosen or FOLDER_SUFFIXES.index(suffix) < FOLDER_SUFFIXES.index(chosen[key].suffix.lower()):
                    chosen[key] = item
        return sorted(chosen.values(), key=lambda item: item.name.lower())
    return [path]


def describe_sources(paths):
    if not paths:
        return ''
    if len(paths) == 1:
        return str(paths[0])
    folders = {str(Path(path).parent) for path in paths}
    where = f' in {folders.pop()}' if len(folders) == 1 else ''
    return f'{len(paths)} files{where}: {Path(paths[0]).name} … {Path(paths[-1]).name}'


@dataclass
class Job:
    """One part of a run: its STL, its folder and, while it runs, its worker."""
    index: int
    source: Path
    folder: Path | None                   # where its result goes; None for a Direct planar analysis
    analyze: bool
    rebuild: bool
    options: dict
    process: subprocess.Popen | None = None
    tree: object = None
    staging: tempfile.TemporaryDirectory | None = None
    destination: Path | None = None
    details: Path | None = None
    previous_outputs: tuple | None = None
    log_file: object = None
    started: float = 0.0
    stage_name: str = ''
    next_report_read: float = 0.0
    reducing: bool = False                # its worker reached the opt-in reduction: free-memory guards hold, not the limit
    stopped_reason: str | None = None
    cancelled: bool = False
    helper_inbox: str | None = None       # the warm helper this part's worker hands its STL-surface route to
    returncode: int | None = None
    warm: bool = False                    # done by a warm worker (worker_pool.py) rather than one started for it


@dataclass
class Run:
    """What Analyze or Build was asked to do: the parts, where they go, and what became of each."""
    jobs: list
    folder: Path | None
    analyze: bool
    rebuild: bool
    parts_at_once: int
    started: float
    rows: list = field(default_factory=list)
    cancelled: bool = False
    helpers: bool = False                 # its parts hand their STL-surface route to the warm helpers

    @property
    def batch(self):
        return len(self.jobs) > 1


def start_window(log_path=None, *, on_ready=None):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    from flatface_rebuild_panel import REBUILD_TIMEOUT, REBUILD_TRIANGLE_LIMIT, RebuildPanel, reduce_seconds
    from flatface_rebuild_report import REBUILD_STAGE_NAMES, format_rebuild_report
    from flatface_volume_runtime import finalize_desktop_volume, publish_desktop_volume

    saved = workspace.load_settings()
    machine = workspace.hardware()
    log_path = log_path or workspace.new_log()
    root = tk.Tk()
    root.title(TITLE)
    root.geometry('820x760')
    root.minsize(680, 660)
    root.columnconfigure(0, weight=1)
    root.rowconfigure(0, weight=1)

    direct_saved, rebuild_saved = saved.get('direct') or {}, saved.get('rebuild') or {}
    workflow = tk.StringVar(value=saved.get('workflow') if saved.get('workflow') in (DIRECT_WORKFLOW, REBUILD_WORKFLOW)
                            else DIRECT_WORKFLOW)
    source = tk.StringVar()
    output_folder = tk.StringVar(value=saved.get('output_folder') or str(workspace.output_root()))
    profile_name = tk.StringVar(value=saved.get('profile') if saved.get('profile') in workspace.PROFILES
                                else workspace.DEFAULT_PROFILE)
    custom = dict(saved.get('custom') or {})
    profile_text = tk.StringVar()
    preset = tk.StringVar(value=direct_saved.get('preset') if direct_saved.get('preset') in PRESETS
                          else 'Precision — default')
    angle = tk.StringVar(value=str(direct_saved.get('angle', '0.06')))
    distance = tk.StringVar(value=str(direct_saved.get('distance', '0.002')))
    units = tk.StringVar(value=saved.get('units') if saved.get('units') in UNITS else 'mm')
    max_faces = tk.StringVar(value=str(direct_saved.get('max_faces', DEFAULT_FACE_LIMIT)))
    max_triangles = tk.StringVar(value=str(direct_saved.get('max_triangles', DEFAULT_TRIANGLE_LIMIT)))
    status = tk.StringVar(value='Ready')
    chosen = []                                     # the STLs picked in a dialog; a typed path stands for itself
    state = {'run': None, 'active': [], 'queue': [], 'closing': False, 'blocked': None,
             'last_folder': None, 'pool': None, 'workers': None, 'warm_threads': None, 'warm_timer': None,
             'warm_soon': None}

    wrapper = ttk.Frame(root, padding=16)
    wrapper.grid(row=0, column=0, sticky='nsew')
    wrapper.columnconfigure(1, weight=1)
    ttk.Label(wrapper, text='Demeshify', font=('Segoe UI', 20, 'bold')).grid(
        row=0, column=0, columnspan=4, sticky='w')

    ttk.Label(wrapper, text='Conversion workflow').grid(row=1, column=0, sticky='w', pady=(7, 3))
    workflow_box = ttk.Combobox(wrapper, textvariable=workflow, state='readonly',
                                values=(DIRECT_WORKFLOW, REBUILD_WORKFLOW))
    workflow_box.grid(row=1, column=1, columnspan=3, sticky='ew', pady=(7, 3))

    def rebuild_active():
        return workflow.get() == REBUILD_WORKFLOW

    def choose_files():
        paths = filedialog.askopenfilenames(parent=root, title='Choose one or more mesh files',
                                            filetypes=MESH_FILE_TYPES)
        if paths:
            chosen[:] = [Path(path) for path in paths]
            source.set(describe_sources(chosen))
            warm_for_choice()

    def choose_stl_folder():
        path = filedialog.askdirectory(parent=root, title='Choose a folder of mesh files', mustexist=True)
        if path:
            found = find_stls(path)
            if not found:
                messagebox.showinfo('Demeshify', f'There is no STL, 3MF, OBJ, PLY or AMF file in {path}.',
                                    parent=root)
                return
            chosen[:] = found
            source.set(describe_sources(chosen))
            warm_for_choice()

    def choose_output():
        path = filedialog.askdirectory(parent=root, title='Choose where results go', mustexist=False)
        if path:
            output_folder.set(path)

    ttk.Label(wrapper, text='STL input').grid(row=2, column=0, sticky='w', padx=(0, 12), pady=3)
    source_entry = ttk.Entry(wrapper, textvariable=source)
    source_entry.grid(row=2, column=1, sticky='ew', pady=3)
    files_button = ttk.Button(wrapper, text='Browse STL…', command=choose_files)
    files_button.grid(row=2, column=2, padx=(9, 0), sticky='ew')
    folder_button = ttk.Button(wrapper, text='STL Folder…', command=choose_stl_folder)
    folder_button.grid(row=2, column=3, padx=(6, 0), sticky='ew')

    ttk.Label(wrapper, text='STL coordinate units').grid(row=3, column=0, sticky='w', pady=3)
    unit_box = ttk.Combobox(wrapper, textvariable=units, state='readonly', values=list(UNITS))
    unit_box.grid(row=3, column=1, sticky='ew', pady=3)

    ttk.Label(wrapper, text='Output folder').grid(row=4, column=0, sticky='w', padx=(0, 12), pady=3)
    output_entry = ttk.Entry(wrapper, textvariable=output_folder)
    output_entry.grid(row=4, column=1, sticky='ew', pady=3)
    output_button = ttk.Button(wrapper, text='Browse Output…', command=choose_output)
    output_button.grid(row=4, column=2, columnspan=2, padx=(9, 0), sticky='ew')

    ttk.Label(wrapper, text='Performance').grid(row=5, column=0, sticky='w', pady=3)
    profile_box = ttk.Combobox(wrapper, textvariable=profile_name, state='readonly', values=workspace.PROFILES)
    profile_box.grid(row=5, column=1, sticky='ew', pady=3)
    custom_button = ttk.Button(wrapper, text='Custom…', command=lambda: show_custom())
    custom_button.grid(row=5, column=2, columnspan=2, padx=(9, 0), sticky='ew')
    ttk.Label(wrapper, textvariable=profile_text, wraplength=620, foreground='#555555').grid(
        row=6, column=1, columnspan=3, sticky='w', pady=(0, 4))

    direct = ttk.Frame(wrapper)
    direct.grid(row=7, column=0, columnspan=4, sticky='ew', pady=(4, 0))
    direct.columnconfigure(1, weight=1)
    ttk.Label(direct, text='Accuracy preset').grid(row=0, column=0, sticky='w', pady=3)
    combo = ttk.Combobox(direct, textvariable=preset, state='readonly', values=list(PRESETS))
    combo.grid(row=0, column=1, sticky='ew', pady=3)

    def select_preset(_event=None):
        new_angle, new_distance = PRESETS[preset.get()]
        angle.set(str(new_angle))
        distance.set(f'{new_distance:.8f}'.rstrip('0'))

    combo.bind('<<ComboboxSelected>>', select_preset)
    direct_entries = []
    for row, title, variable in ((1, 'Normal angle (°)', angle), (2, 'Max movement (mm)', distance),
                                 (3, 'STEP face limit', max_faces), (4, 'STL triangle limit', max_triangles)):
        ttk.Label(direct, text=title).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=3)
        entry = ttk.Entry(direct, textvariable=variable)
        entry.grid(row=row, column=1, sticky='ew', pady=3)
        direct_entries.append(entry)
    ttk.Label(direct, text='STL, OBJ and PLY files are unitless: use the units in which the source was modeled. '
                           '3MF, AMF, STEP and IGES files state their units, and those are used.',
              wraplength=620).grid(row=5, column=0, columnspan=2, sticky='w', pady=(4, 6))

    rebuild_panel = RebuildPanel(wrapper)
    rebuild_panel.grid(row=7, column=0, columnspan=4, sticky='ew', pady=(4, 0))
    if rebuild_saved:
        for variable, key in ((rebuild_panel.deviation, 'max_deviation_mm'),
                              (rebuild_panel.max_triangles, 'max_triangles'), (rebuild_panel.timeout, 'timeout_seconds')):
            if rebuild_saved.get(key) is not None:
                variable.set(str(rebuild_saved[key]))
    controls = ttk.Frame(wrapper)
    controls.grid(row=8, column=0, columnspan=4, sticky='w', pady=(6, 4))
    links = ttk.Frame(wrapper)
    links.grid(row=9, column=0, columnspan=4, sticky='w', pady=(0, 6))
    ttk.Label(wrapper, textvariable=status, wraplength=640).grid(row=10, column=0, columnspan=4, sticky='w', pady=(0, 4))
    progress = ttk.Progressbar(wrapper, mode='determinate')
    progress.grid(row=11, column=0, columnspan=4, sticky='ew', pady=(0, 6))

    log_frame = ttk.Frame(wrapper)
    log_frame.grid(row=12, column=0, columnspan=4, sticky='nsew')
    log_frame.rowconfigure(0, weight=1)
    log_frame.columnconfigure(0, weight=1)
    wrapper.rowconfigure(12, weight=1)
    log = tk.Text(log_frame, height=9, wrap='word', font=('Consolas', 10), state='disabled')
    scrollbar = ttk.Scrollbar(log_frame, orient='vertical', command=log.yview)
    log.configure(yscrollcommand=scrollbar.set)
    log.grid(row=0, column=0, sticky='nsew')
    scrollbar.grid(row=0, column=1, sticky='ns')

    def append_log(message):
        log.configure(state='normal')
        log.insert('end', message)
        log.see('end')
        log.configure(state='disabled')
        try:
            with log_path.open('a', encoding='utf-8') as file:
                file.write(message)
        except OSError:
            pass

    def current_profile():
        return workspace.profile(profile_name.get(), machine, custom)

    def show_profile(*_args):
        profile_text.set(workspace.describe(profile_name.get(), machine, custom))
        save()

    def show_custom():
        values = current_profile()
        popup = tk.Toplevel(root)
        popup.title('Custom performance')
        popup.transient(root)
        panel = ttk.Frame(popup, padding=16)
        panel.grid(sticky='ew')
        panel.columnconfigure(1, weight=1)
        fields = (('Parts at once', 'parts_at_once'), ('Processes per part (1 or 2)', 'workers'),
                  ('Threads per process', 'threads'), ('Memory per part (MiB)', 'memory_mib'))
        variables = {}
        for row, (label, key) in enumerate(fields):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=4)
            variables[key] = tk.StringVar(popup, value=str(values[key]))
            ttk.Entry(panel, textvariable=variables[key], width=14).grid(row=row, column=1, sticky='w', pady=4)
        ttk.Label(panel, text=f"This computer: {machine['physical']} cores, {machine['logical']} threads, "
                              f"{machine['memory_mib']:,} MiB.", wraplength=380).grid(
            row=len(fields), column=0, columnspan=2, sticky='w', pady=(8, 4))

        def keep():
            try:
                entered = {key: int(variable.get()) for key, variable in variables.items()}
            except ValueError:
                messagebox.showerror('Demeshify', 'Each value must be a whole number.', parent=popup)
                return
            custom.clear()
            custom.update(entered)
            profile_name.set('Custom')
            show_profile()
            popup.destroy()

        ttk.Button(panel, text='Use These', command=keep).grid(row=len(fields) + 1, column=1, sticky='e')
        popup.bind('<Escape>', lambda _event: popup.destroy())
        popup.grab_set()
        popup.focus_set()

    def save(*_args):
        workspace.save_settings({
            'workflow': workflow.get(), 'units': units.get(), 'output_folder': output_folder.get().strip(),
            'profile': profile_name.get(), 'custom': custom,
            'direct': {'preset': preset.get(), 'angle': angle.get(), 'distance': distance.get(),
                       'max_faces': max_faces.get(), 'max_triangles': max_triangles.get()},
            'rebuild': {'max_deviation_mm': rebuild_panel.deviation.get(), 'max_triangles': rebuild_panel.max_triangles.get(),
                        'timeout_seconds': rebuild_panel.timeout.get()},
        })

    def busy():
        return state['run'] is not None

    def fingerprint():
        settings = rebuild_panel.settings() if rebuild_active() else (angle, distance, max_faces, max_triangles)
        return tuple(setting.get() for setting in (workflow, source, units, *settings))

    def refresh_controls(*_args):
        running = busy()
        use_rebuild = rebuild_active()
        button_state = 'disabled' if running else 'normal'
        readonly_state = 'disabled' if running else 'readonly'
        for widget in (workflow_box, unit_box, combo, profile_box):
            widget.configure(state=readonly_state)
        for widget in (source_entry, files_button, folder_button, output_entry, output_button, custom_button,
                       *direct_entries):
            widget.configure(state=button_state)
        if use_rebuild:
            direct.grid_remove()
            rebuild_panel.grid()
            rebuild_panel.refresh(running)
        else:
            rebuild_panel.grid_remove()
            direct.grid()
        analyze_btn.configure(state=button_state)
        convert_btn.configure(state='disabled' if running or state['blocked'] == fingerprint() else 'normal')
        cancel_btn.configure(state='normal' if running and not state['run'].cancelled else 'disabled')
        folder_btn.configure(state='normal' if state['last_folder'] is not None else 'disabled')

    def reset_confirmation(*_args):
        rebuild_panel.confirmed.set(False)
        refresh_controls()

    def typed_source(*_args):
        if chosen and source.get() != describe_sources(chosen):
            chosen.clear()                          # the user typed over the list: the typed path counts
        reset_confirmation()

    def fail(message, details=''):
        append_log(f'Error: {message}\n')
        if details:
            try:
                with log_path.open('a', encoding='utf-8') as file:
                    file.write(details + '\n')
            except OSError:
                pass
        status.set('Operation stopped. See the results and log for details.')
        messagebox.showerror('Demeshify', f'{message}\n\nLog: {log_path}', parent=root)

    def open_path(path):
        try:
            show_in_desktop(path)
        except OSError as exc:
            fail(f'Could not open {path}: {exc}')

    # ---------------------------------------------------------------- warm workers and helpers

    def close_warm():
        """Stop the warm workers and helpers: the window is closing, or they were left unused."""
        if state['warm_timer'] is not None:
            try:
                root.after_cancel(state['warm_timer'])
            except tk.TclError:
                pass
            state['warm_timer'] = None
        for key in ('pool', 'workers'):
            if state[key] is not None:
                state[key].close()
                state[key] = None

    def unused_for_long():
        state['warm_timer'] = None
        if state['run'] is None:
            close_warm()

    def warm_for_choice(*_args):
        """Prepare the warm processes for the STLs chosen now, a moment after the choice, the workflow or the
        profile changed (so that going through the profiles does not start processes for each)."""
        if state['warm_soon'] is not None:
            root.after_cancel(state['warm_soon'])
        state['warm_soon'] = root.after(400, warm_now)

    def warm_now():
        state['warm_soon'] = None
        if chosen:
            prepare_warm(len(chosen))

    def prepare_warm(count, analyze=False):
        """Have the warm processes a run of `count` STLs will use running before it starts: a worker for each
        part it does at once and, for a rebuild with two processes per part, a helper for each. They are started
        when STLs are chosen and kept from run to run while the profile's thread count stays the same (the
        compiled kernels take theirs once per process); a run that does more parts at once adds to them, and
        they are stopped after WARM_IDLE_MS unused, or with the window."""
        if state['run'] is not None or state['closing']:
            return
        values = current_profile()
        slots, threads = max(1, min(values['parts_at_once'], count)), values['threads']
        if state['warm_threads'] != threads:
            close_warm()
            state['warm_threads'] = threads
        helpers = rebuild_active() and values['workers'] >= 2
        if values['workers'] < 2 and state['pool'] is not None:  # a profile of one process per part: no helpers
            state['pool'].close()
            state['pool'] = None
        try:
            temporary = workspace.data_root() / 'Temp'
            temporary.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            append_log(f'Warm workers could not be started ({exc}); each part starts its own.\n')
            return
        if helpers and not analyze:
            try:
                if state['pool'] is None:
                    import_engine()                     # this window only watches: no BLAS buffers for every core
                    from flatface.helper_pool import HelperPool

                    state['pool'] = HelperPool(slots, threads, root=temporary)
                else:
                    state['pool'].grow(slots)
            except OSError as exc:                      # without them each part starts its own, as before
                append_log(f'Warm helpers could not be started ({exc}); each part starts its own.\n')
        if os.environ.get('FLATFACE_WARM_WORKERS', '').strip() != '0':
            try:
                if state['workers'] is None:
                    import_engine()
                    from flatface.worker_pool import WorkerPool

                    state['workers'] = WorkerPool(slots, root=temporary)
                else:
                    state['workers'].grow(slots)
            except OSError as exc:                      # without them each part starts a worker of its own
                append_log(f'Warm workers could not be started ({exc}); each part starts its own.\n')
        if state['warm_timer'] is not None:
            root.after_cancel(state['warm_timer'])
        state['warm_timer'] = root.after(WARM_IDLE_MS, unused_for_long)

    # ---------------------------------------------------------------- starting a run

    def sources_now():
        if chosen and source.get() == describe_sources(chosen):
            paths = list(chosen)
        elif source.get().strip():
            paths = find_stls(source.get().strip())
        else:
            raise ValueError('Choose a mesh file, several, or a folder of them.')
        if not paths:
            raise ValueError(f'There is no STL, 3MF, OBJ, PLY or AMF file in {source.get().strip()}.')
        for path in paths:
            if not Path(path).is_file():
                raise ValueError(f'Input file does not exist: {path}')
            if Path(path).suffix.lower() not in MESH_SUFFIXES:
                raise ValueError(f'Choose STL, 3MF, OBJ, PLY, AMF, or faceted STEP or IGES files only: {path}')
        return [Path(path) for path in paths]

    def start(analyze):
        if busy():
            return
        try:
            paths = sources_now()
            rebuild = rebuild_active()
            values = current_profile()
            if rebuild:
                options = {**rebuild_panel.options(units.get()), 'memory_mib': values['memory_mib'],
                           'workers': values['workers'], 'threads': values['threads']}
                higher = options['max_triangles'] > REBUILD_TRIANGLE_LIMIT or options['timeout_seconds'] > REBUILD_TIMEOUT
            else:
                options = {'angle_deg': float(angle.get()), 'plane_tolerance_mm': float(distance.get()),
                           'max_faces': int(max_faces.get()), 'max_triangles': int(max_triangles.get()),
                           'units_to_mm': UNITS[units.get()]}
                higher = (options['max_triangles'] > DEFAULT_TRIANGLE_LIMIT
                          or (not analyze and options['max_faces'] > DEFAULT_FACE_LIMIT))
            if higher and not messagebox.askyesno(
                    'Higher complexity limits',
                    'Higher limits can increase memory use and processing time. Continue?', parent=root):
                return
            folder = None
            if rebuild or not analyze:              # a Direct planar analysis writes nothing
                output = Path(output_folder.get().strip() or workspace.output_root())
                filesystem_path(output, reserve=160).mkdir(parents=True, exist_ok=True)
                folder = workspace.run_folder(output, paths, analyze)
            jobs = []
            for index, path in enumerate(paths):
                if folder is None:
                    job_folder = None
                elif len(paths) == 1:
                    job_folder = folder
                else:
                    job_folder = workspace.new_folder(folder, workspace.part_name(path))
                jobs.append(Job(index, path, job_folder, analyze, rebuild, options))
        except (OSError, ValueError) as exc:
            fail(str(exc))
            refresh_controls()
            return
        save()
        # Reduce faces further works on one part at a time, and its stages need the computer's memory free: a second
        # slot's warm worker and helper would hold about 2 GB for nothing.
        reducing = rebuild and not analyze and bool(options.get('reduce_faces'))
        if reducing and values['parts_at_once'] > 1:
            close_warm()
        prepare_warm(1 if reducing else len(jobs), analyze)      # usually already running: started when the STLs were chosen
        run = Run(jobs, folder, analyze, rebuild, 1 if reducing else current_profile()['parts_at_once'], monotonic(),
                  helpers=rebuild and not analyze and values['workers'] >= 2)
        state['run'], state['queue'], state['active'] = run, list(jobs), []
        if analyze:
            state['blocked'] = None
        state['last_folder'] = folder
        verb = 'Analyze' if analyze else 'Build'
        append_log(f'\n{verb} {len(jobs)} STL file{"s" if run.batch else ""} with {workflow.get()}'
                   + (f'  →  {folder}' if folder else '') + '\n')
        if run.batch:                                   # a batch counts its parts; one part shows it is busy
            progress.configure(mode='determinate', maximum=len(jobs), value=0)
        else:
            progress.configure(mode='indeterminate')
            progress.start(12)
        status.set('Starting…')
        refresh_controls()
        fill_slots()

    def fill_slots():
        run = state['run']
        while run is not None and not run.cancelled and state['queue'] and len(state['active']) < run.parts_at_once:
            job = state['queue'].pop(0)
            try:
                launch(job)
                state['active'].append(job)
            except (OSError, ValueError) as exc:
                record(job, 'failed', note=str(exc))
                cleanup(job)
        if run is not None and not state['active'] and (not state['queue'] or run.cancelled):
            finish_run()

    def launch(job):
        prefix = f'[{job.index + 1}/{len(state["run"].jobs)}] ' if state['run'].batch else ''
        append_log(f'{prefix}{job.source.name}\n')
        name = workspace.part_name(job.source)
        if job.folder is not None:
            staging_parent = filesystem_path(job.folder, reserve=80)
        else:
            staging_parent = workspace.data_root() / 'Temp'
            staging_parent.mkdir(parents=True, exist_ok=True)
        job.staging = tempfile.TemporaryDirectory(prefix='.working-', dir=staging_parent)
        stage = Path(job.staging.name)
        request = {'source': str(job.source), 'analyze': job.analyze}
        if job.rebuild:
            job.details = job.folder / 'Details'
            filesystem_path(job.details, reserve=100).mkdir()
            if state['pool'] is not None and state['run'].helpers:
                job.helper_inbox = state['pool'].acquire()
            request.update(rebuild={**job.options, 'helper_inbox': job.helper_inbox},
                           volume_directory=str(job.details))
            log_file = filesystem_path(job.details / 'worker.log', reserve=40)
        else:
            request['options'] = job.options
            log_file = stage / 'worker.log'
        if not job.analyze:
            job.destination = job.folder / f'{name}.step'
            validate_output_paths(job.source, job.destination)
            job.previous_outputs = output_snapshot(job.destination)
        request_path = stage / 'job.json'
        write_json(request_path, request)
        warm = state['workers'].submit(request_path, log_file) if state['workers'] is not None else None
        if warm is not None:                            # the slot's warm worker writes the part's log itself
            job.process, job.tree, job.warm = warm, warm.tree, True
        else:
            job.log_file = open(log_file, 'ab')
            job.process, job.tree = start_worker(request_path, job.log_file)
        job.started = monotonic()

    # ---------------------------------------------------------------- watching and stopping

    def stop(job, reason, cancelled=False):
        if job.stopped_reason is None:
            job.tree.terminate()
            job.stopped_reason = reason
            job.cancelled = cancelled

    def cancel():
        run = state['run']
        if run is None:
            return
        run.cancelled = True
        for job in state['queue']:
            record(job, 'cancelled', note='not started')
            cleanup(job)
        state['queue'].clear()
        for job in state['active']:
            stop(job, 'Cancelled by the user.', cancelled=True)
        status.set('Cancelling…')
        refresh_controls()

    def watch(job):
        elapsed = monotonic() - job.started
        if job.stopped_reason is not None or not job.rebuild:
            return
        limit = job.options['timeout_seconds'] + reduce_seconds(job.options)
        if elapsed > limit:
            stop(job, f'The worker exceeded the {limit:g} second limit.')
            return
        now = monotonic()
        if now >= job.next_report_read:
            job.next_report_read = now + 0.30
            try:
                checkpoint = json.loads((job.details / 'report.json').read_text(encoding='utf-8'))
                stage = checkpoint.get('last_stage', '')
                if stage:
                    job.stage_name = REBUILD_STAGE_NAMES.get(stage, stage.replace('_', ' ').capitalize())
                    if checkpoint.get('stage_note'):
                        job.stage_name += f' ({checkpoint["stage_note"]})'
                job.reducing = job.reducing or stage == 'reduce'
            except (OSError, ValueError, AttributeError):
                pass
        if job.reducing:                  # the reduction's stages keep to the machine's free memory themselves
            return
        helper = state['pool'].memory_bytes(job.helper_inbox) if job.helper_inbox and state['pool'] else 0
        if job.tree.memory_bytes() + helper > job.options['memory_mib'] * 1024**2:
            stop(job, f'The worker and its helper exceeded the {job.options["memory_mib"]:,} MiB memory limit together.')
            return

    def show_status():
        run = state['run']
        if run is None:
            return
        parts = []
        for job in state['active']:
            elapsed = monotonic() - job.started
            what = job.stage_name or ('Analyzing' if job.analyze else 'Working')
            parts.append(f'{job.source.stem}: {what}… {elapsed:.0f} s')
        done = len(run.rows)
        head = f'{done} of {len(run.jobs)} done. ' if run.batch else ''
        status.set(head + '; '.join(parts) if parts else head + 'Finishing…')

    # ---------------------------------------------------------------- finishing a part

    def record(job, outcome, report=None, note=''):
        run = state['run']
        result = (report or {}).get('stages', {}).get('result', {}) if job.rebuild else (report or {})
        faces = result.get('faces') if job.rebuild else result.get('output_cad_faces')
        kinds = ', '.join(f'{count} {kind}' for kind, count in sorted((result.get('face_kinds') or {}).items(),
                                                                       key=lambda item: -item[1]))
        run.rows.append({
            'part': job.source.stem, 'stl': str(job.source), 'outcome': outcome,
            'faces': faces if faces is not None else '', 'face_kinds': kinds,
            'route': result.get('route', '') if job.rebuild else ('Direct planar' if report else ''),
            'max_deviation_mm': result.get('max_deviation_mm', '') if job.rebuild else '',
            'seconds': round(monotonic() - job.started, 1) if job.started else '',
            'step': (os.path.relpath(job.destination, run.folder) if job.destination is not None and run.folder
                     and outcome == 'saved' else ''),
            'note': note,
        })
        if run.batch:
            progress.configure(value=len(run.rows))

    def cleanup(job):
        if job.warm and state['workers'] is not None:
            # a part that was stopped, or whose worker ended without finishing it, leaves that slot a fresh worker
            state['workers'].finished(job.process, fresh=job.stopped_reason is not None
                                      or job.returncode not in (0, 2, 3), restart=not job.cancelled)
            job.warm = False
        if job.helper_inbox is not None and state['pool'] is not None:
            # a part that ended abnormally may have left its helper working on it: that slot starts a fresh one
            state['pool'].release(job.helper_inbox, restart=not job.cancelled,
                                  fresh=job.stopped_reason is not None or job.returncode not in (0, 2, 3))
            job.helper_inbox = None
        if job.log_file is not None:
            job.log_file.close()
            job.log_file = None
        if job.tree is not None:
            job.tree.close()
        if job.staging is not None:
            worker_log = Path(job.staging.name) / 'worker.log'
            try:
                text = worker_log.read_text(encoding='utf-8', errors='replace').strip() if worker_log.exists() else ''
            except OSError:
                text = ''
            if text:
                try:
                    with log_path.open('a', encoding='utf-8') as file:
                        file.write(f'--- worker output for {job.source.name} ---\n{text}\n')
                except OSError:
                    pass
            try:
                job.staging.cleanup()
            except OSError as exc:
                append_log(f'Temporary files could not be removed: {exc}\n')
            job.staging = None

    def finish_rebuild(job, returncode):
        stage = Path(job.staging.name)
        reason = job.stopped_reason
        elapsed = monotonic() - job.started
        worker_report = None
        result_path = stage / 'result.json'
        if reason is None and result_path.is_file():
            result = json.loads(result_path.read_text(encoding='utf-8'))
            worker_report = result.get('report')
            if result.get('error'):
                reason = result['error']
            elif not worker_report or returncode not in (0, 2):
                reason = f'The rebuild worker failed (exit {returncode}).'
            elif returncode != 0 and worker_report.get('status') != 'rejected':
                reason = f'The rebuild worker did not complete successfully (exit {returncode}).'
        elif reason is None:
            reason = f'The rebuild worker closed before completing (exit {returncode}).'
        report = finalize_desktop_volume(
            job.details, job.source, job.options, stopped_reason=reason, worker_report=worker_report,
            publication_destination=job.destination,
            process_metrics={'worker_exit_code': returncode, 'process_elapsed_seconds': round(elapsed, 4),
                             'job_observed_peak_bytes': job.tree.peak_bytes or None})
        for line in format_rebuild_report(report):
            append_log('    ' + line + '\n')
        if job.cancelled:
            record(job, 'cancelled', report, 'Cancelled by the user.')
        elif reason or report['status'] == 'rejected':
            record(job, 'refused', report, reason or report.get('error', ''))
        elif report['status'] == 'analysis_complete':
            record(job, 'analysed', report)
        elif report['status'] == 'diagnostics_only':
            record(job, 'partial', report, 'Kept in Details as partial.step; not saved as a result.')
        elif report['status'] == 'accepted' and job.destination is not None:
            # Raises if the STEP could not be saved; finish() then records the part as failed.
            published = publish_desktop_volume(job.details, job.source, stage / 'result.step', job.destination,
                                               report, expected_outputs=job.previous_outputs)
            append_log(f'    Saved: {job.destination}\n')
            record(job, 'saved', report)
            if published.get('publication_warning'):
                append_log('    ' + published['publication_warning'] + '\n')
        else:
            raise RuntimeError('The rebuild worker did not provide a publishable STEP.')

    def finish_direct(job, returncode):
        stage = Path(job.staging.name)
        if job.cancelled:
            record(job, 'cancelled', note='Cancelled by the user.')
            return
        path = stage / 'result.json'
        if not path.is_file():
            raise RuntimeError(f'The CAD worker closed unexpectedly (exit {returncode}).')
        result = json.loads(path.read_text(encoding='utf-8'))
        if 'error' in result:
            append_log(f'    Refused: {result["error"]}\n')
            record(job, 'refused', note=result['error'])
            return
        if returncode != 0:
            raise RuntimeError(f'The CAD worker failed (exit {returncode}).')
        report = result['report']
        append_log(f'    {report["input_triangles"]:,} STL triangles → {report["output_cad_faces"]:,} '
                   f'{"predicted " if job.analyze else ""}STEP faces  |  {report["reduction_percent"]:.1f}% reduction\n'
                   f'    Planar regions: {report["exact_planar_regions"]:,} exact, '
                   f'{report["approximate_planar_regions"]:,} approximate  |  max vertex movement '
                   f'{report["max_vertex_move_mm"]:.8f} mm\n')
        if job.analyze:
            if report['over_face_cap'] and not state['run'].batch:
                state['blocked'] = fingerprint()
            record(job, 'analysed', report, report.get('complexity_warning') or '')
            return
        report['output_file'] = str(job.destination)
        publish_step(job.source, stage / 'result.step', job.destination, report,
                     expected_outputs=job.previous_outputs)
        append_log(f'    Solid validation: {"passed" if report["output_valid"] else "failed"}  |  volume drift '
                   f'{report["volume_change_percent"]:.6f}%\n    Saved: {job.destination}\n')
        record(job, 'saved', report)

    def finish(job, returncode):
        job.returncode = returncode
        try:
            if job.rebuild:
                finish_rebuild(job, returncode)
            else:
                finish_direct(job, returncode)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            append_log(f'    Error: {exc}\n')
            try:
                with log_path.open('a', encoding='utf-8') as file:
                    file.write(traceback.format_exc() + '\n')
            except OSError:
                pass
            record(job, 'failed', note=str(exc))
        finally:
            cleanup(job)

    def finish_run():
        run = state['run']
        state['run'] = None
        if state['closing']:
            close_warm()
        else:                                           # kept for the next run; a cancelled slot gets its process back
            prepare_warm(len(run.jobs), run.analyze)
        progress.stop()
        progress.configure(mode='determinate', maximum=max(1, len(run.jobs)), value=len(run.jobs))
        counts = {}
        for row in run.rows:
            counts[row['outcome']] = counts.get(row['outcome'], 0) + 1
        summary = ', '.join(f'{number} {outcome}' for outcome, number in counts.items())
        if run.batch and run.folder is not None:
            columns = ('part', 'outcome', 'faces', 'face_kinds', 'route', 'max_deviation_mm', 'seconds', 'step',
                       'note', 'stl')
            rows = sorted(run.rows, key=lambda row: row['part'].lower())
            try:
                with filesystem_path(run.folder / 'summary.csv', reserve=20).open('w', encoding='utf-8-sig',
                                                                                 newline='') as stream:
                    writer = csv.DictWriter(stream, fieldnames=columns)
                    writer.writeheader()
                    writer.writerows(rows)
                append_log(f'Summary: {run.folder / "summary.csv"}\n')
            except OSError as exc:
                append_log(f'The summary could not be written: {exc}\n')
        took = monotonic() - run.started
        append_log(f'Done in {took:.0f} s: {summary}.\n')
        if run.cancelled:
            status.set(f'Cancelled. {summary}.')
        elif len(run.jobs) == 1:
            outcome = run.rows[0]['outcome'] if run.rows else 'done'
            status.set({'saved': 'Result saved in its folder.', 'analysed': 'Analysis complete. Nothing was built.',
                        'partial': 'Partial rebuild kept in the Details folder. No STEP was saved.',
                        'refused': 'Refused. See the log for why.'}.get(outcome, f'{outcome.capitalize()}.'))
            if outcome == 'analysed' and not run.rebuild and state['blocked'] == fingerprint():
                status.set('Predicted faces exceed the limit. Raise the STEP face limit or adjust accuracy.')
        else:
            status.set(f'Batch done in {took:.0f} s: {summary}.')
        refresh_controls()
        if state['closing']:
            root.destroy()

    def pump():
        for job in list(state['active']):
            returncode = job.process.poll()
            if returncode is None:
                watch(job)
                continue
            state['active'].remove(job)
            finish(job, returncode)
        if state['run'] is not None:
            show_status()
            fill_slots()
        if state['closing'] and state['run'] is None:
            return
        root.after(100, pump)

    def close():
        if state['run'] is None:
            save()
            close_warm()
            root.destroy()
        elif state['run'].cancelled or messagebox.askyesno(
                'Cancel and close?', 'Cancel the current operation and close the window?', parent=root):
            state['closing'] = True
            save()
            cancel()

    def callback_exception(exc_type, exc, tb):
        fail(str(exc) or exc_type.__name__, ''.join(traceback.format_exception(exc_type, exc, tb)))

    analyze_btn = ttk.Button(controls, text='Analyze STL', command=lambda: start(True))
    analyze_btn.grid(row=0, column=0, padx=(0, 8))
    convert_btn = ttk.Button(controls, text='Build STEP', command=lambda: start(False))
    convert_btn.grid(row=0, column=1, padx=(0, 8))
    cancel_btn = ttk.Button(controls, text='Cancel', command=cancel)
    cancel_btn.grid(row=0, column=2, padx=(0, 8))
    folder_btn = ttk.Button(links, text='Open Result Folder', command=lambda: open_path(state['last_folder']))
    folder_btn.pack(side='left', padx=(0, 8))
    ttk.Button(links, text='Open Output Folder',
               command=lambda: open_path(Path(output_folder.get().strip() or workspace.output_root()))).pack(
        side='left', padx=(0, 8))
    ttk.Button(links, text='Open Log', command=lambda: open_path(log_path)).pack(side='left')

    workflow.trace_add('write', lambda *_args: (reset_confirmation(), save(), warm_for_choice()))
    source.trace_add('write', typed_source)
    units.trace_add('write', reset_confirmation)
    profile_name.trace_add('write', show_profile)
    profile_name.trace_add('write', warm_for_choice)
    for setting in (angle, distance, max_faces, max_triangles, *rebuild_panel.settings()):
        setting.trace_add('write', refresh_controls)
    root.protocol('WM_DELETE_WINDOW', close)
    root.report_callback_exception = callback_exception
    root.after(100, pump)
    show_profile()
    append_log(f'Choose one STL, several, or a folder of them. Results go to {output_folder.get()}, one folder per run.\n'
               'Direct planar merges flat regions into planar STEP faces. Rebuild (prototype) recognises planes, '
               'cylinders, cones, spheres, tori and threads, and rebuilds the part from them.\n')
    refresh_controls()
    source_entry.focus_set()
    if on_ready is not None:
        on_ready(root)
    try:
        root.mainloop()
    finally:
        close_warm()
