"""One gate for STOP ALL and for the starts it must reach.

A start that only asks whether STOP ALL was pressed can be told no, and begin after the press. So
it asks and begins in one hold of this gate, and STOP ALL is made known under the same gate. A
press then finds the work begun, and ends it, or the work finds the press, and does not begin.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

#: A radio or a port that hangs while it begins must not keep STOP ALL from the other boards.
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
    """Begin work in this block, unless it is given that STOP ALL came. A press waits for the end
    of the block, so nothing slow belongs in it."""
    with _gate:
        yield stopped is not None and stopped()
