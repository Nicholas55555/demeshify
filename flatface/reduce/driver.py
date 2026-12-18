"""Start the pipeline's driver, code/feature-rebuild/batch.py, with a lower start guard for its light stages.

    <python> -I driver.py <batch.py's arguments> --light-free-gb 3.5

batch.py holds every stage back until --min-free-gb of free commit memory is there. The lettering walls and the judge need
0.3 to 0.4 GB, and on a part with engraved lettering they alone can decide the result, so a computer short of memory should
still run them. batch.py itself stays as measured: batch.one and pipeline.run call its run() through the module, and this
file puts a function in front of it that sets the guard for the stage about to start. The guard decides only whether a
stage starts, never what it computes.
"""
from __future__ import annotations

import os
import sys

PIPELINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'code', 'feature-rebuild')
LIGHT = ('letters_extrude.py', 'judge.py')


def script_of(cmd):
    """The script a stage's command line runs: `<python> -I [-B] <script> ...`."""
    return next((os.path.basename(word) for word in cmd[1:] if word.lower().endswith('.py')), '')


def guard_stages(batch, light_gb):
    """Give the light stages their own start guard, never a higher one than the others'. One stage runs at a time."""
    start, light = batch.run, int(light_gb * 2 ** 30)

    def run(cmd, log, timeout):
        normal = batch.MIN_FREE
        if script_of(cmd) in LIGHT:
            batch.MIN_FREE = min(normal, light)
        try:
            return start(cmd, log, timeout)
        finally:
            batch.MIN_FREE = normal

    batch.run = run


def main(args):
    at = args.index('--light-free-gb')
    light_gb = float(args[at + 1])
    sys.path.insert(0, PIPELINE)
    import batch

    guard_stages(batch, light_gb)
    sys.argv = [os.path.join(PIPELINE, 'batch.py'), *args[:at], *args[at + 2:]]
    batch.main()


if __name__ == '__main__':
    main(sys.argv[1:])
