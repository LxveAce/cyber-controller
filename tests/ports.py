"""Port states for tests that go through the real device manager.

The app writes to a board on its own initiative only after a probe identified it on this
connection. A test about what happens after that (a routing rule firing, a stream backend
starting) should not have to script a firmware's answer to ``help`` first.
"""
from __future__ import annotations

import threading
import time

from src.core.deadman_auth import GateWatch
from src.core.device_manager import DeviceManager, Origin, _Wire

PERSON = Origin.PERSON
AUTOMATIC = Origin.AUTOMATIC


def identified(manager: DeviceManager, port: str, conn=None) -> None:
    """Leave the connection on *port* as a successful Identify leaves it.

    A connection a test put straight into the manager has no entry for its serial port yet, so it
    gets the one ``open_connection`` would have made. Pass *conn* to prepare that entry before
    the connection is attached, for a test about what the app does the moment it appears."""
    with manager._lock:
        conn = conn if conn is not None else manager._connections[port]
        wire = manager._wires.get(port)
        if wire is None or wire.conn is not conn:
            lock = threading.RLock()
            wire = manager._wires[port] = _Wire(
                conn, GateWatch(barrier=lock), time.monotonic(), lock)
        wire.proven_at = wire.watch.gatings
