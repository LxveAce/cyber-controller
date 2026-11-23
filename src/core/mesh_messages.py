"""Messages of a Meshtastic node: those that came in and those the person sent.

Kept in memory, per port, for as long as the app runs. Nothing is written to disk, to the
activity log or to the server's log, and no log line or exception carries a message's text.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from src.protocols import meshtastic_proto as mp


@dataclass
class _Port:
    records: list[dict] = field(default_factory=list)


class MeshMessages:
    """The messages of each port. Safe to call from a device's reader thread and a request's."""

    def __init__(self, limit: int = 1000, clock: Callable[[], float] = time.time) -> None:
        self.limit = limit
        self._clock = clock
        self._lock = threading.Lock()
        self._ports: dict[str, _Port] = {}
        self._made = 0

    def heard(self, event: dict) -> dict:
        """Keep the message of a ``mesh.text`` event, as the hub publishes it. Gives the record."""
        to_num = event["to_num"]
        record = {
            "direction": "in", "port": event["port"],
            "from_num": event["from_num"], "from_id": event["from_id"],
            "to_num": to_num,
            "to_id": "broadcast" if to_num == mp.BROADCAST_NUM else mp.node_id_str(to_num),
            "direct": to_num != mp.BROADCAST_NUM,
            "channel": event["channel"], "text": event["text"],
            "rx_snr": event["rx_snr"], "rx_rssi": event["rx_rssi"],
            "packet_id": event["packet_id"], "session_id": event["session_id"],
        }
        return self._keep(record)

    def _keep(self, record: dict) -> dict:
        with self._lock:
            self._made += 1
            record = {"id": str(self._made), **record, "at": int(self._clock())}
            self._ports.setdefault(record["port"], _Port()).records.append(record)
            return dict(record)
