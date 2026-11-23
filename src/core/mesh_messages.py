"""Messages of a Meshtastic node: those that came in and those the person sent.

Kept in memory, per port, for as long as the app runs. Nothing is written to disk, to the
activity log or to the server's log, and no log line or exception carries a message's text.
"""

from __future__ import annotations

import math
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
    reserved: int = 0  # places held for messages that are being written to the node
    refused: set[tuple] = field(default_factory=set)  # packets a full list refused, as counted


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
        takes nothing more and drops nothing: the message is counted in ``not_kept``, once for
        a packet that comes again, as far as the last ``limit`` packets it refused."""
        to_num = event["to_num"]
        record = {
            "direction": "in", "port": event["port"],
            "from_num": event["from_num"], "from_id": event["from_id"],
            "to_num": to_num,
            "to_id": "broadcast" if to_num == mp.BROADCAST_NUM else mp.node_id_str(to_num),
            "direct": to_num != mp.BROADCAST_NUM,
            "channel": event["channel"], "text": event["text"],
            "rx_snr": _finite(event["rx_snr"]), "rx_rssi": event["rx_rssi"],
            "packet_id": event["packet_id"], "session_id": event["session_id"],
        }
        with self._lock:
            port = self._ports.setdefault(record["port"], _Port())
            packet = _packet(record)
            if _heard_before(port, packet):
                return None
            if self._full_locked(port):
                if packet not in port.refused:
                    port.not_kept += 1
                    if packet is not None and len(port.refused) < self.limit:
                        port.refused.add(packet)
                return None
            return self._append_locked(port, record)

    def messages(self, port: str) -> dict:
        """The whole list of *port*, oldest first, with how many are kept and how many were not."""
        with self._lock:
            held = self._ports.get(port, _Port())
            return {"port": port, "messages": [dict(m) for m in held.records], "limit": self.limit,
                    "kept": len(held.records), "not_kept": held.not_kept}

    def not_kept(self, port: str) -> int:
        """How many messages of *port* a full list did not keep."""
        with self._lock:
            return self._ports.get(port, _Port()).not_kept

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
            held.refused.clear()
            return removed

    def reserve(self, port: str) -> bool:
        """Hold a place on *port* for a message about to be written, so that a message arriving
        meanwhile cannot take it. Says whether the list had room. Give the place back with
        :meth:`release`, or use it with :meth:`sent`."""
        with self._lock:
            held = self._ports.setdefault(port, _Port())
            if self._full_locked(held):
                return False
            held.reserved += 1
            return True

    def release(self, port: str) -> None:
        with self._lock:
            self._ports[port].reserved -= 1

    def sent(self, port: str, **message) -> dict:
        """Keep a message that went out, in the place :meth:`reserve` held. Gives the record."""
        with self._lock:
            held = self._ports[port]
            held.reserved -= 1
            return self._append_locked(held, {"direction": "out", "port": port, **message})

    def _full_locked(self, held: _Port) -> bool:
        return len(held.records) + held.reserved >= self.limit

    def _append_locked(self, port: _Port, record: dict) -> dict:
        self._made += 1
        record = {"id": str(self._made), **record, "at": int(self._clock())}
        port.records.append(record)
        return dict(record)


def _finite(value: float | None) -> float | None:
    """A signal as the radio sent it, or ``None`` when it is not a finite number: it goes into
    answers and events that a page reads as JSON, which has no NaN and no infinity."""
    return value if value is not None and math.isfinite(value) else None


def _packet(record: dict) -> tuple | None:
    """A packet is told apart by its sender and its number within one session of the node.
    A packet number of 0 or none says nothing, so such a packet has no identity."""
    if not record["packet_id"]:
        return None
    return record["session_id"], record["from_num"], record["packet_id"]


def _heard_before(port: _Port, packet: tuple | None) -> bool:
    return packet is not None and any(
        old["direction"] == "in" and _packet(old) == packet for old in port.records)


_NOTHING_SENT = "Nothing was sent."
_WORDS = {
    "sent": "Sent to the node. The mesh does not confirm delivery.",
    "uncertain": "The app cannot tell whether the message reached the node.",
}


class MessageRefused(Exception):
    """A message was not sent. The text says why in plain words and ends by saying, once, that
    nothing went out. A reason that says so in its middle, as the gate's does, has it moved to
    the end. ``gated`` says that the board is at its Dead Man's Switch gate."""

    def __init__(self, why: str, *, gated: bool = False) -> None:
        said = why.replace(f" {_NOTHING_SENT}", "")
        stop = "" if said.endswith(".") else "."
        super().__init__(f"{said}{stop} {_NOTHING_SENT}")
        self.gated = gated


def send(dm, hub, store: MeshMessages, port: str, text: str, *,
         channel: int | None = None, to: int | None = None) -> dict:
    """Send a message as the person's own, from the node on *port*, and keep it.

    *channel* none is the node's primary channel. *to* none is everyone on the channel. Both are
    held against what the node told the app. *hub* is the app's hub, or ``None`` when it has
    none, which has no node on any port. Gives the record of the message with its ``words``.
    A write that fails in a way that does not say whether the node got the message is kept with
    the state ``uncertain``.

    Raises:
        MessageRefused: The message was not sent. Its text says why.
    """
    backend = None if hub is None else hub.mesh_backend(port)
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
    size = _utf8_size(text)
    if size is None:
        raise MessageRefused("That text holds a character that cannot be sent.")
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
        if to < mp.MIN_NODE_NUM:
            raise MessageRefused(f"Node {mp.node_id_str(to)} cannot be written to.")
    dest = mp.BROADCAST_NUM if to is None else to
    frame = StreamFramer.frame(mp.encode_text_message(text, channel=channel, dest=dest))
    if not store.reserve(port):
        raise MessageRefused(
            f"The message list of this port is full ({store.limit:,} messages). "
            "Delete messages to send more.")
    try:
        state = _write(dm, port, backend, frame)
    except BaseException:
        store.release(port)
        raise
    record = store.sent(
        port, to_num=dest, to_id="broadcast" if to is None else mp.node_id_str(to),
        direct=to is not None, channel=channel, text=text, state=state,
        session_id=backend.session_id)
    return {**record, "words": _WORDS[state]}


def _utf8_size(text: str) -> int | None:
    """The bytes of *text*, or ``None`` when it holds a character UTF-8 cannot write, such as half
    of an emoji. Gives no exception, because that would carry the text."""
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:
        return None


def _write(dm, port: str, backend, frame: bytes) -> str:
    """Write *frame* on the connection *backend* is attached to. Gives ``sent``, or ``uncertain``
    when the write failed in a way that does not say whether any of it reached the node."""
    conn = dm.get_connection(port)
    if getattr(conn, "mesh_backend", None) is not backend:
        raise MessageRefused("The connection on this port changed.")
    try:
        dm.send_bytes(port, conn, frame, origin=Origin.PERSON)
    except SendRefused as refusal:
        if dm.get_connection(port) is not conn:
            raise MessageRefused("The connection on this port changed.") from None
        raise MessageRefused(str(refusal), gated=isinstance(refusal, PortGated)) from None
    except Exception:
        return "uncertain"
    return "sent"
