"""Project companion inventory events into the field node table."""

import time
from collections.abc import Callable
from types import SimpleNamespace

from src.core.field.codec import epoch, integer, text
from src.core.field.mesh import MeshPeer
from src.core.mesh_metrics import node_to_readings
from src.core.metrics import ReadingKind


def _peer(row: dict) -> MeshPeer:
    node = SimpleNamespace(**row)
    node.has_position = row.get("latitude") is not None and row.get("longitude") is not None
    readings = {r.kind: r for r in node_to_readings(node)}
    identity = readings[ReadingKind.DEVICE_INFO].extra
    if identity["num"] is not None:
        node_id = f'{integer(identity["num"], 0, 0xffffffff):08x}'
    else:
        node_id = text(row.get("node_id")).removeprefix("!").lower()

    last = row.get("last_heard")
    heard = time.time() if last is None else epoch(last)
    reported = None
    if fix := readings.get(ReadingKind.GPS_FIX):
        reported = {"lat": fix.extra["lat"], "lon": fix.extra["lon"], "time": heard}

    # Companion inventory has no receiver RSSI, even when it includes SNR.
    return MeshPeer.from_json({
        "network": "meshtastic", "node_id": node_id, "origin": "companion",
        "name": row.get("long_name", "")[:40], "short_name": row.get("short_name", "")[:8],
        "role": row.get("role_label", "")[:16], "public_key": "",
        "first_seen": heard, "last_seen": heard, "heard": 1,
        "best": None, "closest": None, "furthest": None,
        "reported": reported, "via_mqtt": identity["via_mqtt"],
    })


def subscribe(event_bus, on_peer: Callable[[MeshPeer], None]) -> Callable[[], None]:
    if event_bus is None:
        return lambda: None

    def receive(_topic, row):
        if not isinstance(row, dict) or row.get("is_local"):
            return
        try:
            peer = _peer(row)
        except (KeyError, TypeError, ValueError, OverflowError):
            return
        on_peer(peer)

    event_bus.subscribe("mesh.node", receive)
    return lambda: event_bus.unsubscribe("mesh.node", receive)
