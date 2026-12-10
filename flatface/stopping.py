"""Stopping the STL-surface route part-way, in a warm helper, without stopping the helper.

A warm helper builds the solid on the STL surface for one part after another. When a constructed route
matches first, the worker no longer needs that solid and leaves a stop file in the task's folder; the
route's long loops call checkpoint(), which raises Stopped once the file is there. Stopped derives from
BaseException, so the engine's own `except Exception` handlers, which fall back from one tier to the next,
let it through. Outside a warm helper nothing is watched and checkpoint() returns at once.
"""
from __future__ import annotations

from pathlib import Path
from time import monotonic

INTERVAL = 0.05                     # seconds between looks at the disk

_watched: Path | None = None
_next = 0.0


class Stopped(BaseException):
    """The task was stopped from outside: its result is no longer wanted."""


def watch(path):
    """Stop the current task when `path` appears; None watches nothing."""
    global _watched, _next
    _watched = None if path is None else Path(path)
    _next = 0.0


def checkpoint():
    global _next
    if _watched is None:
        return
    now = monotonic()
    if now < _next:
        return
    _next = now + INTERVAL
    if _watched.exists():
        raise Stopped('the task was stopped: a constructed route matched first')
