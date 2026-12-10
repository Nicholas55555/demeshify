"""The tiers without the design-snap pass, drawn by a helper process beside the snapped drawing (performance
prototype; see build_on_mesh and FLATFACE_DESIGN_PARALLEL).

The helper is the engine's own STL-surface helper (rebuild_helper.py: task.pkl in, solid.bin, outcome.pkl and done.json
out) started with FLATFACE_DESIGN_SNAP=0, so it runs v0.5.16's build_on_mesh, and with FLATFACE_DESIGN_REFERENCE_LOG=1,
so its facts say what became of each tier ('_tier_log'). The solid comes back as the bytes to_binary wrote: those
bytes are passed on as they are when its solid is kept, as round 5 would have sent its own drawing through the same
format once.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# the keys build_on_mesh adds to a drawing's facts when it returns: the rest are the drawing's own (draw())
NOT_DRAWN = ('triangles_named_as_blends', 'stray_triangles_gathered', 'blend_search_failed', 'tier',
             'earlier_tiers_failed', 'design_snap', '_tier_log')


class ReferenceTierFailed(Exception):
    """The tier could not be drawn without the pass (in the helper): it fails here with the helper's reason."""


class ReferenceHelper:
    def __init__(self, helper, root):
        self.helper, self.root = helper, root
        self.usable = True
        self.outcome = None             # (shape, the drawing's facts, {tier: (what, why)})
        self.payload = None             # the solid's bytes
        self.used = None                # the tier whose drawing was handed out

    @classmethod
    def start(cls, mesh, found, max_deviation):
        from .rebuild_helper import LOG, Helper, command, environment

        root = Path(tempfile.mkdtemp(prefix='ff-reference-'))
        folder = root / 'task'
        Helper._task(folder, mesh, found, max_deviation, None)
        env = environment()
        env['FLATFACE_DESIGN_SNAP'] = '0'
        env['FLATFACE_DESIGN_REFERENCE_LOG'] = '1'
        env.pop('FLATFACE_DESIGN_SNAP_REPORT', None)
        log = (folder / LOG).open('wb')
        # started in this engine's own folder: `python -m` puts the working folder first on the import path, so a
        # process started from another folder holding a flatface package (the project's own) would import that one
        engine_root = str(Path(__file__).resolve().parents[1])
        try:
            process = subprocess.Popen(command(str(folder)), env=env, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, cwd=engine_root,
                                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        except Exception:
            log.close()
            shutil.rmtree(root, ignore_errors=True)
            raise
        return cls(Helper(folder, process, log), root)

    def _finish(self):
        from .rebuild_helper import SOLID

        if self.outcome is not None or not self.usable:
            return
        status = self.helper.wait(float('inf'))
        if status is None or status.get('status') != 'done':
            self.usable = False
            self.stop()
            return
        shape, facts, _named = self.helper.result()
        self.payload = (self.helper.folder / SOLID).read_bytes()
        log = facts.pop('_tier_log', None)
        if log is None:
            self.usable = False
            self.stop()
            return
        drawn = {key: value for key, value in facts.items() if key not in NOT_DRAWN}
        self.outcome = (shape, drawn, {int(i): (what, why) for i, what, why in log})
        self.stop()

    def drawing(self, tier):
        """(solid, facts) of `tier` drawn without the pass, as round 5's draw() returns it; None when the helper cannot
        stand in (it failed as a whole, or did not get to this tier). Raises ReferenceTierFailed when the tier failed
        there, with its reason."""
        self._finish()
        if self.outcome is None:
            return None
        shape, drawn, tiers = self.outcome
        what, why = tiers.get(tier, (None, None))
        if what == 'built':
            self.used = tier
            return shape, dict(drawn)
        if what == 'failed':
            raise ReferenceTierFailed(why)
        return None

    def here(self, draw_here):
        """the tier drawn without the pass in this process (the helper could not stand in); a failure there is the
        tier's failure in round 5, which draws it first."""
        try:
            return draw_here()
        except Exception as exc:
            raise ReferenceTierFailed(str(exc) or type(exc).__name__) from exc

    def first_failure(self, tier, exc, draw_here):
        """(the exception round 5 meets first in this tier, whether that is its drawing without the pass), for a tier
        that failed here while its drawing without the pass was left to the helper."""
        if isinstance(exc, ReferenceTierFailed):
            return exc, True
        self._finish()
        what, why = self.outcome[2].get(tier, (None, None)) if self.outcome is not None else (None, None)
        if what == 'failed':
            return ReferenceTierFailed(why), True
        if what == 'built':
            return exc, False
        try:
            draw_here()
        except Exception as first:
            return ReferenceTierFailed(str(first) or type(first).__name__), True
        return exc, False

    def kept(self, tier):
        """whether the solid kept for `tier` is the helper's (its bytes are then passed on)."""
        return self.used == tier and self.payload is not None

    def stop(self):
        if self.helper is not None:
            if self.helper.process.poll() is None:
                self.helper.process.kill()
            self.helper.process.wait()
            self.helper._log.close()
            self.helper = None
        shutil.rmtree(self.root, ignore_errors=True)
