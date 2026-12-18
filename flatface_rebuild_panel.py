"""Tk settings for the desktop prototype rebuild mode."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk

REBUILD_DEVIATION_MM = 0.1
REBUILD_DEVIATION_MAXIMUM_MM = 1.0
REBUILD_TRIANGLE_LIMIT = 150_000
REBUILD_TRIANGLE_MAXIMUM = 2_000_000
REBUILD_TIMEOUT = 600
REBUILD_MEMORY_MIB = 4096          # the default memory of a run from the command line; the window takes it from the profile
REDUCE_SECONDS = 18_000 + 600      # what Reduce faces further adds to a part's time limit: flatface/reduce/run.py's
                                   # PART_SECONDS and a margin for the writing after it (as flatface.rebuild.reduce_seconds)


def reduce_seconds(options):
    """The time the opt-in reduction adds to a part's limit (none when it is off)."""
    return float(REDUCE_SECONDS) if options.get('reduce_faces') else 0.0

HINT = ('Prototype. Rebuilds the part with true planes, cylinders, cones, spheres and tori, then measures the '
        'result against the STL. Where no true surface is proven, the facets of the STL are kept and the log says '
        'where. Threads become plain cylinders and are listed with their nearest metric size.')
MERGE_HINT = ('Off by default. Turns each smooth patch of facets left in an STL-surface result into one fitted '
              'face with exact borders. In Fusion these faces are fixed geometry: they cannot be offset, and '
              'deleting a wall face can leave a wrong body; the report lists those. Big parts can need a higher '
              'time limit (Advanced).')
REDUCE_HINT = ('Off by default and slow: minutes on small parts, up to 2.5 hours on large ones, one part at a time. '
               'Keeps a rebuilt version only if it has at most 90% of the faces and is nowhere farther from the STL. '
               'STL files in mm only. Details in README_RELEASE.txt.')


def _positive(value, name, kind=float):
    try:
        number = kind(value)
    except (ValueError, TypeError):
        number = -1
    if number <= 0 or (kind is float and not math.isfinite(number)):
        qualifier = 'whole ' if kind is int else ''
        raise ValueError(f'{name} must be a positive {qualifier}number.')
    return number


class RebuildPanel(ttk.Frame):
    """Keep the prototype's settings apart from the established workflows."""

    def __init__(self, master):
        super().__init__(master)
        self.columnconfigure(1, weight=1)
        self.deviation = tk.StringVar(self, value=str(REBUILD_DEVIATION_MM))
        self.max_triangles = tk.StringVar(self, value=str(REBUILD_TRIANGLE_LIMIT))
        self.timeout = tk.StringVar(self, value=str(REBUILD_TIMEOUT))
        self.confirmed = tk.BooleanVar(self, value=False)
        self.merge = tk.BooleanVar(self, value=False)
        self.reduce = tk.BooleanVar(self, value=False)

        ttk.Label(self, text='Max deviation from STL (mm)').grid(row=0, column=0, sticky='w', padx=(0, 12), pady=3)
        self.deviation_entry = ttk.Entry(self, textvariable=self.deviation, width=12)
        self.deviation_entry.grid(row=0, column=1, sticky='w', pady=3)
        ttk.Label(self, text=HINT, wraplength=575).grid(row=1, column=0, columnspan=2, sticky='w', pady=(4, 6))
        self.acknowledge = ttk.Checkbutton(self, text='I confirm the STL units selected above',
                                            variable=self.confirmed)
        self.acknowledge.grid(row=2, column=0, sticky='w', pady=(0, 4))
        self.advanced = ttk.Button(self, text='Rebuild limits…', command=self._show_settings)
        self.advanced.grid(row=2, column=1, sticky='e', pady=(0, 4))
        self.merge_check = ttk.Checkbutton(self, text='Merge smooth facet patches (experimental)',
                                           variable=self.merge, command=lambda: self._only_one(self.merge, self.reduce))
        self.merge_check.grid(row=3, column=0, columnspan=2, sticky='w', pady=(0, 2))
        ttk.Label(self, text=MERGE_HINT, wraplength=575).grid(row=4, column=0, columnspan=2, sticky='w', pady=(0, 4))
        self.reduce_check = ttk.Checkbutton(self, text='Reduce faces further (experimental, slow)',
                                            variable=self.reduce, command=lambda: self._only_one(self.reduce, self.merge))
        self.reduce_check.grid(row=5, column=0, columnspan=2, sticky='w', pady=(0, 2))
        ttk.Label(self, text=REDUCE_HINT, wraplength=575).grid(row=6, column=0, columnspan=2, sticky='w', pady=(0, 4))

    @staticmethod
    def _only_one(chosen, other):
        """The two experimental options exclude each other."""
        if chosen.get():
            other.set(False)

    def refresh(self, busy):
        state = 'disabled' if busy else 'normal'
        for widget in (self.deviation_entry, self.acknowledge, self.advanced, self.merge_check, self.reduce_check):
            widget.configure(state=state)

    def settings(self):
        return (self.deviation, self.max_triangles, self.timeout, self.confirmed)

    def _show_settings(self):
        popup = tk.Toplevel(self)
        popup.title('Rebuild limits')
        popup.transient(self.winfo_toplevel())
        popup.resizable(True, False)
        panel = ttk.Frame(popup, padding=16)
        panel.grid(sticky='ew')
        panel.columnconfigure(1, weight=1)
        popup.columnconfigure(0, weight=1)
        fields = (('STL triangle limit', self.max_triangles), ('Time limit per part (seconds)', self.timeout))
        for row, (label, setting) in enumerate(fields):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky='w', padx=(0, 12), pady=4)
            ttk.Entry(panel, textvariable=setting, width=24).grid(row=row, column=1, sticky='ew', pady=4)
        ttk.Label(panel, text='Large or lettered parts can take many minutes in this prototype. '
                              'A part that reaches the time limit is stopped and its diagnostics are kept. '
                              'Memory, processes and threads come from the Performance profile.',
                  wraplength=420).grid(row=len(fields), column=0, columnspan=2, sticky='w', pady=(8, 5))
        ttk.Button(panel, text='Done', command=popup.destroy).grid(row=len(fields) + 1, column=1, sticky='e')
        popup.bind('<Escape>', lambda _event: popup.destroy())
        popup.grab_set()
        popup.focus_set()

    def options(self, units):
        if units not in ('mm', 'in', 'cm', 'm') or not self.confirmed.get():
            raise ValueError('Confirm the STL coordinate units before running the rebuild.')
        deviation = _positive(self.deviation.get(), 'Max deviation')
        if deviation > REBUILD_DEVIATION_MAXIMUM_MM:
            raise ValueError(f'The deviation limit cannot exceed {REBUILD_DEVIATION_MAXIMUM_MM:g} mm.')
        max_triangles = _positive(self.max_triangles.get(), 'STL triangle limit', int)
        if not 4 <= max_triangles <= REBUILD_TRIANGLE_MAXIMUM:
            raise ValueError(f'The STL triangle limit must be between 4 and {REBUILD_TRIANGLE_MAXIMUM:,}.')
        options = {
            'method': 'rebuild',
            'surface': 'none',
            'units': units,
            'max_deviation_mm': deviation,
            'max_triangles': max_triangles,
            'timeout_seconds': _positive(self.timeout.get(), 'Time limit per part'),
            'memory_mib': REBUILD_MEMORY_MIB,
        }
        if self.merge.get():
            options['merge_smooth_patches'] = True
        if self.reduce.get():
            options['reduce_faces'] = True
        return options
