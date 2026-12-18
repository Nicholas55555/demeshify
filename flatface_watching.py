"""Load the engine package in a process that only starts and watches workers.

The window and the command line start the workers that do a part and watch them; they calculate nothing themselves.
Loading the package loads numpy and scipy, and each of the two brings a copy of OpenBLAS that commits a buffer for
every core as it loads: measured on a 16-core computer, about 1 GB of commit memory for a process that never uses it.
A long rebuild's stages need that memory free (flatface/reduce: a stage starts only with 4.5 GB free).

import_engine() asks OpenBLAS for one thread while the package loads, then puts the environment back as it was before
any worker starts, so every worker keeps its own setting and gives the results it always gave. Call it where the
package is first imported, in the thread that starts the workers.
"""
from __future__ import annotations

import os
import sys

KEY = 'OPENBLAS_NUM_THREADS'


def import_engine():
    """Import flatface with one BLAS thread in this process; nothing changes when numpy is loaded already."""
    if 'numpy' in sys.modules:
        import flatface  # noqa: F401
        return
    before = os.environ.get(KEY)
    os.environ[KEY] = '1'
    try:
        import flatface  # noqa: F401
    finally:
        if before is None:
            os.environ.pop(KEY, None)
        else:
            os.environ[KEY] = before
