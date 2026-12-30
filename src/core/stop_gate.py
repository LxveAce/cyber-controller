"""One gate for STOP ALL and for the starts it must reach.

A start that only asks whether STOP ALL was pressed can be told no, and begin after the press. So
it asks and begins in one hold of this gate, and STOP ALL is made known under the same gate. A
press then finds the work begun, and ends it, or the work finds the press, and does not begin.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

# A fallback for an unexpected stall. No known hold needs this long.
WAIT_SECONDS = 1.0

_gate = threading.RLock()


@contextmanager
def pressing() -> Iterator[None]:
    """Make STOP ALL known in this block."""
    held = _gate.acquire(timeout=WAIT_SECONDS)
    try:
        yield
    finally:
        if held:
            _gate.release()


@contextmanager
def beginning(stopped: Callable[[], bool] | None) -> Iterator[bool]:
    """Take this gate last. Check for STOP ALL and, if admitted, make only the assignments
    that let running() see the work. Release the gate before anything that can wait."""
    with _gate:
        yield stopped is not None and stopped()
