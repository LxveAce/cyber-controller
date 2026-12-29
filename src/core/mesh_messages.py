"""Messages of a Meshtastic node: those that came in and those the person sent.

Kept in memory, per port, for as long as the app runs. Nothing is written to disk or to the
activity log. The server's log hears only of a listener that failed, by its port and the kind of
its failure, and no log line or exception carries a message's text.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from src.core.device_manager import Origin, PortGated, SendRefused
from src.core.stop_order import Admission
from src.protocols import meshtastic_proto as mp
from src.protocols.stream_framer import StreamFramer

log = logging.getLogger(__name__)

#: How many packets whose record went are remembered, for each place in the list: a flood of
#: the list's own size cannot make an old message come back as new.
_REMEMBERED_PER_PLACE = 10


@dataclass
class _Port:
    version: int = 0
    records: list[dict] = field(default_factory=list)  # oldest first, in the order they were kept
    dropped: int = 0  # records that went to make room, since the list was last cleared
    # The newest packets whose record went, oldest first, so that a repeat is not taken for a
    # new one.
    went: dict[tuple, None] = field(default_factory=dict)


class MeshMessages:
    """The messages of each port. Safe to call from a device's reader thread and a request's.

    Anybody on the mesh can send, so a list at its limit keeps what is new and lets its oldest
    record go, by the order the records were kept, and counts what went. :attr:`on_dropped` is
    told of each record that went, with its port and its id, after the list has let go of its
    lock. It is given no count: two threads can tell in the other order, and a clear can come
    between, so only :meth:`messages` says the count. A listener that fails changes nothing of
    what was kept."""

    def __init__(self, limit: int = 1000, clock: Callable[[], float] = time.time) -> None:
        self.limit = limit
        self._clock = clock
        self._lock = threading.Lock()
        self._ports: dict[str, _Port] = {}
        self._made = 0
        self.on_dropped: Callable[[str, str], None] = lambda port, message_id: None

    def heard(self, event: dict) -> dict | None:
        """Keep the message of a ``mesh.text`` event, as the hub publishes it. Gives the record,
        or ``None`` when this packet is already kept or was dropped and is still remembered."""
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
        return self._keep(record, _packet(record))

    def retained_ports(self) -> list[str]:
        with self._lock:
            return [port for port, held in self._ports.items() if held.records or held.dropped]

    def messages(self, port: str) -> dict:
        return self.snapshot(port)[1]

    def snapshot(self, port: str) -> tuple[int, dict]:
        """The whole list of *port*, oldest first, with how many are kept and how many went to
        make room since the list was last cleared."""
        with self._lock:
            held = self._ports.get(port, _Port())
            return held.version, {
                "port": port, "messages": [dict(m) for m in held.records],
                "limit": self.limit, "kept": len(held.records), "dropped": held.dropped,
            }

    def delete(self, port: str, message_id: str) -> bool:
        """Remove one message of *port*. Says whether it was there."""
        with self._lock:
            records = self._ports.get(port, _Port()).records
            for index, record in enumerate(records):
                if record["id"] == message_id:
                    self._ports[port].version += 1
                    del records[index]
                    return True
            return False

    def clear(self, port: str, *, expected: int | None = None) -> int:
        """Remove every message of *port* and forget how many went and which. Gives the count
        removed."""
        with self._lock:
            held = self._ports.get(port)
            if held is None:
                return 0
            if expected is not None and expected != held.version:
                raise ListChanged("The list changed. Read messages again.")
            held.version += 1
            removed, held.records, held.dropped = len(held.records), [], 0
            held.went.clear()
            return removed

    def sent(self, port: str, **message) -> dict:
        """Keep a message that went out. Gives the record."""
        return self._keep({"direction": "out", "port": port, **message}, None)

    def _keep(self, record: dict, packet: tuple | None) -> dict | None:
        """Add *record* at the end of its port's list, unless *packet* was heard before. At the
        limit the oldest record goes for it."""
        with self._lock:
            held = self._ports.setdefault(record["port"], _Port())
            if _heard_before(held, packet):
                return None
            gone = held.records.pop(0) if len(held.records) >= self.limit else None
            if gone is not None:
                held.dropped += 1
                if gone["direction"] == "in" and (went := _packet(gone)) is not None:
                    held.went[went] = None
                    if len(held.went) > _REMEMBERED_PER_PLACE * self.limit:
                        del held.went[next(iter(held.went))]
            self._made += 1
            record = {"id": str(self._made), **record, "at": int(self._clock())}
            held.version += 1
            held.records.append(record)
        if gone is not None:
            try:
                self.on_dropped(record["port"], gone["id"])
            except Exception as failure:
                # A send was written before it was kept: an error now would invite a second send.
                log.warning("Telling of a message that went from the list of %s failed (%s)",
                            record["port"], type(failure).__name__)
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
    return packet is not None and (packet in port.went or any(
        old["direction"] == "in" and _packet(old) == packet for old in port.records))


_NOTHING_SENT = "Nothing was sent."
_WORDS = {
    "sent": "Sent to the node. The mesh does not confirm delivery.",
    "uncertain": "The app cannot tell whether the message reached the node.",
}


class ListChanged(Exception):
    """The local list changed after it was reviewed."""


@dataclass(frozen=True)
class ReviewedNode:
    generation: int
    session: str
    number: int
    channels: tuple[tuple[int, int, str], ...]

    @classmethod
    def capture(cls, generation, backend, node):
        return cls(generation, backend.session_id, node["my_node_num"],
                   tuple((c["index"], c["role"], c.get("name") or "")
                         for c in node["channels"] if c["role"] in (1, 2)))


class MessageRefused(Exception):
    """A message was not sent. The text says why in plain words and ends by saying, once, that
    nothing went out. A reason that says so in its middle, as the gate's does, has it moved to
    the end. ``gated`` says that the board is at its Dead Man's Switch gate. If a stop
    overtook the message, its reason already says that nothing went out."""

    def __init__(self, why: str, *, gated: bool = False, overtaken: bool = False) -> None:
        if not overtaken:
            said = why.replace(f" {_NOTHING_SENT}", "")
            stop = "" if said.endswith(".") else "."
            why = f"{said}{stop} {_NOTHING_SENT}"
        super().__init__(why)
        self.gated = gated
        self.overtaken = overtaken


def send(dm, hub, store: MeshMessages, port: str, text: str, *,
         channel: int | None = None, to: int | None = None,
         reviewed: ReviewedNode | None = None, stopped: Admission | None = None) -> dict:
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
    if reviewed is not None:
        if (not dm.selection_is_current(port, reviewed.generation)
                or ReviewedNode.capture(reviewed.generation, backend, node) != reviewed
                or not any(index == channel for index, _, _ in reviewed.channels)
                or to == mp.BROADCAST_NUM):
            raise MessageRefused("The board or channel changed. Read messages again.")
    state = _write(dm, port, backend, frame, stopped)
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


def _write(dm, port: str, backend, frame: bytes, stopped: Admission | None) -> str:
    """Write *frame* on the connection *backend* is attached to. Gives ``sent``, or ``uncertain``
    when the write failed in a way that does not say whether any of it reached the node."""
    conn = dm.get_connection(port)
    if getattr(conn, "mesh_backend", None) is not backend:
        raise MessageRefused("The connection on this port changed.")
    held = ""
    check = {}
    if stopped is not None:
        def refuse_write() -> bool:
            nonlocal held
            held = stopped.refusal(port, "message")
            return bool(held)

        check["unless"] = refuse_write
    try:
        dm.send_bytes(port, conn, frame, origin=Origin.PERSON, **check)
    except SendRefused as refusal:
        if held:
            raise MessageRefused(held, overtaken=True) from None
        if dm.get_connection(port) is not conn:
            raise MessageRefused("The connection on this port changed.") from None
        raise MessageRefused(str(refusal), gated=isinstance(refusal, PortGated)) from None
    except Exception:
        return "uncertain"
    return "sent"
