"""Messages of a Meshtastic node: those that came in and those the person sent.

Kept in memory, per port, for as long as the app runs. Nothing is written to disk, to the
activity log or to the server's log, and no log line or exception carries a message's text.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from src.core.device_manager import Origin, PortGated, SendRefused
from src.protocols import meshtastic_proto as mp
from src.protocols.stream_framer import StreamFramer


@dataclass
class _Port:
    records: list[dict] = field(default_factory=list)
    not_kept: int = 0


class MeshMessages:
    """The messages of each port. Safe to call from a device's reader thread and a request's."""

    def __init__(self, limit: int = 1000, clock: Callable[[], float] = time.time) -> None:
        self.limit = limit
        self._clock = clock
        self._lock = threading.Lock()
        self._ports: dict[str, _Port] = {}
        self._made = 0

    def heard(self, event: dict) -> dict | None:
        """Keep the message of a ``mesh.text`` event, as the hub publishes it. Gives the record,
        or ``None`` when this packet is already kept or the list of the port is full. A full list
        takes nothing more and drops nothing: the message is counted in ``not_kept``."""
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
        with self._lock:
            port = self._ports.setdefault(record["port"], _Port())
            if _heard_before(port, record):
                return None
            if len(port.records) >= self.limit:
                port.not_kept += 1
                return None
            return self._append_locked(port, record)

    def messages(self, port: str) -> dict:
        """The whole list of *port*, oldest first, with how many are kept and how many were not."""
        with self._lock:
            held = self._ports.get(port, _Port())
            return {"port": port, "messages": [dict(m) for m in held.records], "limit": self.limit,
                    "kept": len(held.records), "not_kept": held.not_kept}

    def delete(self, port: str, message_id: str) -> bool:
        """Remove one message of *port*. Says whether it was there."""
        with self._lock:
            records = self._ports.get(port, _Port()).records
            for index, record in enumerate(records):
                if record["id"] == message_id:
                    del records[index]
                    return True
            return False

    def clear(self, port: str) -> int:
        """Remove every message of *port* and forget how many were not kept. Gives the count
        removed."""
        with self._lock:
            held = self._ports.get(port)
            if held is None:
                return 0
            removed, held.records, held.not_kept = len(held.records), [], 0
            return removed

    def _append_locked(self, port: _Port, record: dict) -> dict:
        self._made += 1
        record = {"id": str(self._made), **record, "at": int(self._clock())}
        port.records.append(record)
        return dict(record)


def _heard_before(port: _Port, record: dict) -> bool:
    """A packet is told apart by its sender and its number within one session of the node.
    A packet number of 0 or none says nothing, so it never matches."""
    if not record["packet_id"]:
        return False
    same = ("session_id", "from_num", "packet_id")
    return any(old["direction"] == "in" and all(old[key] == record[key] for key in same)
               for old in port.records)


_NOTHING_SENT = "Nothing was sent."


class MessageRefused(Exception):
    """A message was not sent. The text says why in plain words and ends by saying that nothing
    went out."""

    def __init__(self, why: str) -> None:
        super().__init__(why if why.endswith(_NOTHING_SENT) else f"{why} {_NOTHING_SENT}")


def send(dm, hub, store: MeshMessages, port: str, text: str, *,
         channel: int | None = None, to: int | None = None) -> None:
    """Send a message from *port* after checking it against what the node told the app."""
    backend = hub.mesh_backend(port)
    if backend is None:
        raise MessageRefused("This port has no Meshtastic node that the app has identified.")
    node = backend.snapshot()
    status = node["config_status"]
    if status["resync_required"]:
        raise MessageRefused(
            "The app lost part of what the node sent. Disconnect the node and connect it again.")
    if status["state"] != "ready" or not status["inventory_confirmed"]:
        raise MessageRefused("The node is still sending its settings and its node list.")
    if not text.strip():
        raise MessageRefused("Type a message first.")
    size = len(text.encode("utf-8"))
    if size > mp.MAX_TEXT_BYTES:
        raise MessageRefused(
            f"A message holds at most {mp.MAX_TEXT_BYTES} bytes. This one has {size}.")
    if channel is None:
        channel = next((row["index"] for row in node["channels"] if row["role"] == 1), 0)
    if channel not in {row["index"] for row in node["channels"] if row["role"] != 0}:
        raise MessageRefused(f"Channel {channel} is not set up on this node.")
    if to is not None:
        if to == node["my_node_num"]:
            raise MessageRefused("That is this node's own number.")
        if to not in {row["num"] for row in node["nodes"]}:
            raise MessageRefused(f"Node {mp.node_id_str(to)} is not in this node's list.")
    held = store.messages(port)
    if held["kept"] >= held["limit"]:
        raise MessageRefused(
            f"The message list of this port is full ({held['limit']:,} messages). "
            "Delete messages to send more.")
    frame = StreamFramer.frame(mp.encode_text_message(
        text, channel=channel, dest=mp.BROADCAST_NUM if to is None else to))
    conn = dm.get_connection(port)
    if conn is None or getattr(conn, "mesh_backend", None) is not backend:
        raise MessageRefused("The connection on this port changed.")
    try:
        dm.send_bytes(port, conn, frame, origin=Origin.PERSON)
    except PortGated:
        raise MessageRefused("The board is waiting at its Dead Man's Switch prompt.") from None
    except SendRefused as refusal:
        if dm.get_connection(port) is not conn:
            raise MessageRefused("The connection on this port changed.") from None
        raise MessageRefused(str(refusal)) from None
