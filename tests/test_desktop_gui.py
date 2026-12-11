"""Exercise the same desktop workflow used to verify the frozen release."""

from pathlib import Path
import tempfile
import unittest

import flatface_app
from flatface_desktop_smoke import verify_desktop_workflow


class DesktopWorkflowTest(unittest.TestCase):
    def test_desktop_saves_each_part_in_a_run_folder_of_its_own_and_works_through_a_batch(self):
        # The window offers Direct planar and Rebuild (prototype). Each run gets a folder named by date, time and part
        # under the output folder: Direct planar saves its 132-face STEP and report there, a rebuild its STEP, report
        # and Details. A rebuild is refused before the units are confirmed. Two STLs at once become a batch folder with
        # a folder per part and a summary. A running rebuild is cancelled without touching anything saved before.
        # A 3MF of the plate, chosen the same way, is rebuilt as the same seven faces.
        try:
            import tkinter as tk
        except ImportError as exc:
            self.skipTest(f'Tk unavailable: {exc}')

        fixture = Path(__file__).resolve().parents[1] / 'examples' / 'example_plate_with_hole.stl'
        with tempfile.TemporaryDirectory() as temporary:
            try:
                result = verify_desktop_workflow(flatface_app.start_ui, fixture, Path(temporary))
            except tk.TclError as exc:
                # A missing display is environmental. Errors while driving
                # actual controls are raised by the shared smoke harness.
                if 'display' not in str(exc).lower():
                    raise
                self.skipTest(f'Tk display unavailable: {exc}')
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['cases'], ['workflow_choices', 'direct_analyze', 'direct_publication', 'units_confirmation',
                                           'rebuild_analyze', 'rebuild_publication', 'warm_between_runs', 'batch_of_three',
                                           'active_worker_cancel', 'mesh_3mf'])


if __name__ == '__main__':
    unittest.main()
