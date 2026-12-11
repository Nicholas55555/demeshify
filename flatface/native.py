"""The compiled kernels in flatface/_native, built from native/ with Rust, when they are there.

`kernels` is that module, or None when it is missing (a source checkout without a build of native/) or when the
environment variable FLATFACE_NATIVE is 0. Every caller keeps its NumPy route and takes it then, and where a kernel
declines a case by returning None. Callers read `native.kernels` at the time of the call, so `use_kernels` can
switch the kernels off and on within one process, to compare the two routes.
"""
import os

try:
    from . import _native
except ImportError:
    _native = None

kernels = None if os.environ.get('FLATFACE_NATIVE', '').strip() == '0' else _native


def use_kernels(on=True):
    """Switch the kernels on or off in this process; returns whether they are on."""
    global kernels
    kernels = _native if on else None
    return kernels is not None


def triple(vector):
    """Three floats, as the kernels take a point or a direction."""
    return float(vector[0]), float(vector[1]), float(vector[2])
