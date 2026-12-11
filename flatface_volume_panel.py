"""Tk settings and result summaries for the desktop volume preview."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk

VOLUME_TRIANGLE_LIMIT = 4_000
VOLUME_FACE_LIMIT = 4_000
GRID_POINT_LIMIT = 2_000_000
GRID_POINT_MAXIMUM = 8_000_000
WORKER_TIMEOUT = 120
WORKER_MEMORY_MIB = 1536

METHODS = {'Exact BRep': 'exact', 'Voxel occupancy': 'occupancy', 'Signed distance (SDF)': 'sdf'}
SURFACES = {'Preserve facets': 'none', 'Exact coplanar merge': 'exact', 'Near-planar fit (lossy)': 'approximate'}
STAGE_NAMES = {
    'source_checksum': 'Checking the STL',
    'mesh_preflight': 'Checking STL topology and limits',
    'validated_source': 'Building and validating the faceted solid',
    'enclosure': 'Checking the padded enclosure',
    'negative_and_refill': 'Building the negative mold and recovering the solid',
    'write_exact_diagnostics': 'Saving validated stage geometry',
    'surface_processing': 'Checking surfaces and feature retention',
    'comparison': 'Measuring surface deviation',
    'write_result': 'Validating and saving the STEP',
    'sampled_negative_and_refill': 'Sampling and checking the recovered field',
    'write_sampled_diagnostics': 'Saving field and contour diagnostics',
}


def _positive(value, name, kind=float):
    try:
        number = kind(value)
    except (ValueError, TypeError):
        number = -1
    if number <= 0 or (kind is float and not math.isfinite(number)):
        qualifier = 'whole ' if kind is int else ''
        raise ValueError(f'{name} must be a positive {qualifier}number.')
    return number


def _points(text):
    if not text.strip():
        return []
    try:
        points = [[float(axis) for axis in row.split(',')] for row in text.split('|')]
    except ValueError:
        points = []
    if not points or any(len(point) != 3 or not all(map(math.isfinite, point)) for point in points):
        raise ValueError('Enter probes as X,Y,Z in millimeters. Separate points with |.')
    return points


class VolumePanel(ttk.Frame):
    """Keep experimental settings separate from the direct planar defaults."""

    def __init__(self, master):
        super().__init__(master)
        self.columnconfigure(1, weight=1)
        self.method = tk.StringVar(self, value=next(iter(METHODS)))
        self.surface = tk.StringVar(self, value=next(iter(SURFACES)))
        self.margin = tk.StringVar(self, value='3.0')
        self.pitch = tk.StringVar(self, value='0.5')
        self.angle = tk.StringVar(self, value='0.06')
        self.distance = tk.StringVar(self, value='0.002')
        self.max_triangles = tk.StringVar(self, value=str(VOLUME_TRIANGLE_LIMIT))
        self.max_faces = tk.StringVar(self, value=str(VOLUME_FACE_LIMIT))
        self.max_grid_points = tk.StringVar(self, value=str(GRID_POINT_LIMIT))
        self.timeout = tk.StringVar(self, value=str(WORKER_TIMEOUT))
        self.memory = tk.StringVar(self, value=str(WORKER_MEMORY_MIB))
        self.probes = tk.StringVar(self)
        self.confirmed = tk.BooleanVar(self, value=False)

        self.method_box = self._combo(0, 'Representation', self.method, METHODS)
        self.surface_box = self._combo(1, 'Surface processing', self.surface, SURFACES)

        size = ttk.Frame(self)
        size.grid(row=2, column=0, columnspan=2, sticky='ew', pady=3)
        ttk.Label(size, text='Enclosure margin (mm)').pack(side='left', padx=(0, 8))
        self.margin_entry = ttk.Entry(size, textvariable=self.margin, width=10)
        self.margin_entry.pack(side='left', padx=(0, 18))
        self.pitch_label = ttk.Label(size, text='Grid pitch (mm)')
        self.pitch_label.pack(side='left', padx=(0, 8))
        self.pitch_entry = ttk.Entry(size, textvariable=self.pitch, width=10)
        self.pitch_entry.pack(side='left')

        self.fit_frame = ttk.Frame(self)
        self.fit_frame.grid(row=3, column=0, columnspan=2, sticky='ew', pady=3)
        ttk.Label(self.fit_frame, text='Normal angle (°)').pack(side='left', padx=(0, 8))
        self.angle_entry = ttk.Entry(self.fit_frame, textvariable=self.angle, width=10)
        self.angle_entry.pack(side='left', padx=(0, 18))
        ttk.Label(self.fit_frame, text='Max movement (mm)').pack(side='left', padx=(0, 8))
        self.distance_entry = ttk.Entry(self.fit_frame, textvariable=self.distance, width=10)
        self.distance_entry.pack(side='left')

        self.hint = ttk.Label(self, wraplength=575)
        self.hint.grid(row=4, column=0, columnspan=2, sticky='w', pady=(4, 6))
        self.acknowledge = ttk.Checkbutton(self, text='I confirm the STL units selected above',
                                            variable=self.confirmed)
        self.acknowledge.grid(row=5, column=0, sticky='w', pady=(0, 4))
        self.advanced = ttk.Button(self, text='Limits and feature probes…', command=self._show_settings)
        self.advanced.grid(row=5, column=1, sticky='e', pady=(0, 4))

    def _combo(self, row, label, variable, values):
        ttk.Label(self, text=label).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=3)
        field = ttk.Combobox(self, textvariable=variable, state='readonly', values=tuple(values))
        field.grid(row=row, column=1, sticky='ew', pady=3)
        return field

    @property
    def sampled(self):
        return METHODS[self.method.get()] != 'exact'

    def refresh(self, busy):
        sampled = self.sampled
        approximate = not sampled and SURFACES[self.surface.get()] == 'approximate'
        if approximate:
            self.fit_frame.grid()
        else:
            self.fit_frame.grid_remove()
        # A disabled surface selector still explains which operation is unavailable.
        self.method_box.configure(state='disabled' if busy else 'readonly')
        self.surface_box.configure(state='disabled' if busy or sampled else 'readonly')
        self.pitch_entry.configure(state='disabled' if busy or not sampled else 'normal')
        self.margin_entry.configure(state='disabled' if busy else 'normal')
        self.angle_entry.configure(state='disabled' if busy else 'normal')
        self.distance_entry.configure(state='disabled' if busy else 'normal')
        self.acknowledge.configure(state='disabled' if busy else 'normal')
        self.advanced.configure(state='disabled' if busy else 'normal')
        if sampled:
            hint = ('Fields and contour diagnostics only. STEP and surface processing are unavailable here. '
                    'Features narrower than several grid cells can disappear.')
        elif approximate:
            hint = 'Lossy fit is checked against the original STL. Sharp and feature boundaries stay protected.'
        else:
            hint = 'Exact recovery preserves the STL facet count. Select Exact coplanar merge to consolidate flat faces.'
        self.hint.configure(text=hint)

    def settings(self):
        return (self.method, self.surface, self.margin, self.pitch, self.angle, self.distance,
                self.max_triangles, self.max_faces, self.max_grid_points, self.timeout, self.memory,
                self.probes, self.confirmed)

    def _show_settings(self):
        popup = tk.Toplevel(self)
        popup.title('Volume limits and feature probes')
        popup.transient(self.winfo_toplevel())
        popup.resizable(True, False)
        panel = ttk.Frame(popup, padding=16)
        panel.grid(sticky='ew')
        panel.columnconfigure(1, weight=1)
        popup.columnconfigure(0, weight=1)
        fields = (('STL triangle limit', self.max_triangles), ('STEP face limit', self.max_faces),
                  ('Grid point limit', self.max_grid_points), ('Worker time limit (seconds)', self.timeout),
                  ('Worker memory limit (MiB)', self.memory), ('Feature probes (mm)', self.probes))
        for row, (label, setting) in enumerate(fields):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=4)
            ttk.Entry(panel, textvariable=setting, width=34).grid(row=row, column=1, sticky='ew', pady=4)
        ttk.Label(panel, text='Enter X,Y,Z points inside material or voids. Separate points with |.\n'
                              'Example for the sample plate: 0,0,0 | 12,0,0',
                  wraplength=490).grid(row=len(fields), column=0, columnspan=2, sticky='w', pady=(8, 5))
        ttk.Button(panel, text='Done', command=popup.destroy).grid(row=len(fields) + 1, column=1, sticky='e')
        popup.bind('<Escape>', lambda _event: popup.destroy())
        popup.grab_set()
        popup.focus_set()

    def options(self, units, comparison=False):
        if units not in ('mm', 'in') or not self.confirmed.get():
            raise ValueError('Confirm the STL coordinate units before running volume recovery.')
        method = 'compare' if comparison else METHODS[self.method.get()]
        surface = SURFACES[self.surface.get()] if method == 'exact' else 'none'
        use_grid = method != 'exact'
        use_fit = comparison or surface == 'approximate'
        angle = _positive(self.angle.get(), 'Normal angle') if use_fit else None
        distance = _positive(self.distance.get(), 'Max movement') if use_fit else None
        if use_fit and (angle > 15 or distance > 1):
            raise ValueError('Near-planar fitting allows at most 15 degrees and 1 mm.')
        grid_limit = _positive(self.max_grid_points.get(), 'Grid point limit', int) if use_grid else GRID_POINT_LIMIT
        if grid_limit > GRID_POINT_MAXIMUM:
            raise ValueError(f'The grid point limit cannot exceed {GRID_POINT_MAXIMUM:,}.')
        max_triangles = _positive(self.max_triangles.get(), 'STL triangle limit', int)
        max_faces = _positive(self.max_faces.get(), 'STEP face limit', int)
        if max_triangles < 4:
            raise ValueError('The STL triangle limit must be at least 4.')
        return {
            'method': method,
            'surface': surface,
            'units': units,
            'margin_mm': _positive(self.margin.get(), 'Enclosure margin'),
            'pitch_mm': _positive(self.pitch.get(), 'Grid pitch') if use_grid else None,
            'angle_deg': angle,
            'distance_mm': distance,
            'max_triangles': max_triangles,
            'max_faces': max_faces,
            'max_grid_points': grid_limit,
            'timeout_seconds': _positive(self.timeout.get(), 'Worker time limit'),
            'memory_mib': _positive(self.memory.get(), 'Worker memory limit', int),
            'probe': _points(self.probes.get()),
        }


def _volume(value):
    return f'{value:,.7g} mm³'


def _sample_distances(errors):
    directions = (('Source → output', errors.get('source_to_output') or errors.get('source_to_contour')),
                  ('Output → source', errors.get('output_to_source') or errors.get('contour_to_source')))
    for label, stats in directions:
        if stats and all(field in stats for field in ('max_mm', 'p95_mm', 'p99_mm')):
            yield (f'{label} sampled distance, max {stats["max_mm"]:.6g} mm, '
                   f'p95 {stats["p95_mm"]:.6g} mm, p99 {stats["p99_mm"]:.6g} mm')


def _format_probe(probe):
    point = ', '.join(str(coord) for coord in probe.get('point_mm', ()))
    labels = (('source', 'source'), ('negative', 'mold'), ('positive', 'recovered'),
              ('recovered', 'recovered field'), ('negative_component', 'negative region'), ('contour', 'contour'))
    detail = ', '.join(f'{label} {probe[key]}' for key, label in labels if probe.get(key) is not None)
    return f'Probe ({point}) mm, {detail}'


def format_volume_report(report):
    """Summarize recorded measurements without inferring acceptance from geometry files."""
    stages = report.get('stages', {})
    source = stages.get('source', {})
    if 'input_triangles' in source:
        count = source['input_triangles']
        line = f'Source: {count:,} STL triangles'
        if 'volume_mm3' in source:
            line += f', {_volume(source["volume_mm3"])}'
        if 'shell_genera' in source:
            line += f', shell genera {source["shell_genera"]}'
        yield line
    enclosure = stages.get('enclosure', {})
    if 'minimum_clearance_mm' in enclosure:
        yield f'Enclosure minimum clearance: {enclosure["minimum_clearance_mm"]:.6g} mm'
    assessment = stages.get('analysis', {})
    if assessment:
        projected = assessment.get('projected_face_upper_bound')
        if projected is not None:
            yield f'Faceted STEP face upper bound: {projected:,}'
        estimated = assessment.get('estimated_working_set_bytes')
        if estimated is not None:
            yield f'Estimated working set: {estimated / 1024**2:,.0f} MiB'
        for warning in assessment.get('warnings', ()):
            yield str(warning)

    exact = stages.get('negative_and_refill', {})
    if exact:
        mold, positive = exact.get('negative', {}), exact.get('positive', {})
        if 'volume_mm3' in mold and 'volume_mm3' in positive:
            yield (f'Negative mold: {_volume(mold["volume_mm3"])}, {mold.get("solids", 0)} component(s)\n'
                   f'Recovered solid: {_volume(positive["volume_mm3"])}, '
                   f'{positive.get("faces", 0):,} faces, {positive.get("edges", 0):,} edges')
        if 'symmetric_difference_mm3' in exact:
            yield f'Exact refill symmetric difference: {_volume(exact["symmetric_difference_mm3"])}'
        for probe in exact.get('probes', ()):
            yield _format_probe(probe)

    processed = stages.get('surface_processing', {})
    if processed:
        final = processed.get('processed', {})
        if 'faces' in final:
            yield f'Validated solid: {final["faces"]:,} STEP faces, {final["edges"]:,} edges, {_volume(final["volume_mm3"])}'
        if 'volume_delta_percent' in processed:
            yield f'Volume difference: {processed["volume_delta_percent"]:.6g}%'
        if 'max_vertex_move_mm' in processed:
            yield f'Max vertex movement: {processed["max_vertex_move_mm"]:.6g} mm'
        yield from _sample_distances(processed.get('surface_error', {}))

    sampled = stages.get('sampled_negative_and_refill', {})
    if sampled:
        grid = sampled.get('grid', {})
        if 'pitch_mm' in grid:
            yield (f'Sampling pitch: {grid["pitch_mm"]:g} mm, '
                   f'{grid["points"]:,} samples on {grid["shape_xyz"]}')
        states = sampled.get('stages', {})
        negative = states.get('negative', {})
        if 'components' in negative:
            yield f'Negative field: {negative["components"]} component(s), {negative["sealed_cavities"]} sealed cavities'
        sampled_positive = states.get('recovered', {})
        if 'cell_volume_estimate_mm3' in sampled_positive:
            yield f'Recovered grid volume estimate: {_volume(sampled_positive["cell_volume_estimate_mm3"])}'
        contour = states.get('contour') or {}
        if 'physical_volume_mm3' in contour:
            yield (f'Diagnostic contour: {contour["triangles"]:,} triangles, '
                   f'{_volume(contour["physical_volume_mm3"])} after winding correction')
            yield from _sample_distances(contour.get('sampled_distances', {}))
        for probe in sampled.get('test_points', ()):
            yield _format_probe(probe)

    if report.get('method') == 'compare':
        for case in report.get('comparison_cases', ()):
            name = case.get('label') or case.get('case') or case.get('mode') or case.get('method') or 'Case'
            outcome = str(case.get('status', 'recorded')).replace('_', ' ')
            details = [outcome]
            if case.get('step_faces') is not None:
                details.append(f'{case["step_faces"]:,} STEP faces')
            elif case.get('contour_triangles') is not None:
                details.append(f'{case["contour_triangles"]:,} contour triangles')
            if case.get('elapsed_seconds') is not None:
                details.append(f'{case["elapsed_seconds"]:.2f} s')
            if case.get('worker_peak_working_set_bytes') is not None:
                details.append(f'{case["worker_peak_working_set_bytes"] / 1024**2:,.0f} MiB peak')
            yield f'{name}: ' + ', '.join(details)
            if case.get('status') == 'rejected' and case.get('message'):
                yield f'  {case["message"]}'
    for reason in report.get('rejection_reasons', ()):
        yield str(reason)
    if report.get('error'):
        yield str(report['error'])
    metrics = []
    elapsed = report.get('process_elapsed_seconds', report.get('worker_elapsed_seconds'))
    memory = report.get('worker_peak_working_set_bytes') or report.get('parent_observed_peak_bytes')
    if elapsed is not None:
        metrics.append(f'{elapsed:.2f} seconds')
    if memory is not None:
        metrics.append(f'{memory / 1024**2:,.0f} MiB peak working set')
    if metrics:
        yield 'Worker: ' + ', '.join(metrics)

