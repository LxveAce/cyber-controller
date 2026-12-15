"""Mesh peers, received packets, messages and operator summaries."""

from dataclasses import dataclass

from .codec import (
    Record, boolean, checked, choice, epoch, identifier, integer, json_value,
    latitude, longitude, mapping, mesh_message_text, nonnegative, note, number,
    optional, pattern, structure, text,
)

_network = choice("meshtastic", "meshcore")
_node_id = pattern(r"[0-9A-Fa-f]{8}(?:[0-9A-Fa-f]{8})?")
_position = structure(lat=latitude, lon=longitude, time=epoch)


@dataclass(frozen=True)
class MeshPoint(Record):
    rssi: float = checked(number)
    snr: float = checked(number)
    hops: int | None = checked(optional(integer))
    lat: float | None = checked(optional(latitude))
    lon: float | None = checked(optional(longitude))
    accuracy_m: float | None = checked(optional(nonnegative))
    time_utc: float = checked(epoch)


@dataclass(frozen=True)
class MeshPeer(Record):
    network: str = checked(_network)
    node_id: str = checked(_node_id)
    public_key: str = checked(pattern(r"[0-9A-Fa-f]{64}|"))
    name: str = checked(text)
    short_name: str = checked(text)
    role: str = checked(text)
    first_seen: float = checked(epoch)
    last_seen: float = checked(epoch)
    heard: int = checked(integer)
    best: MeshPoint | None = checked(optional(MeshPoint.from_json))
    closest: MeshPoint | None = checked(optional(MeshPoint.from_json))
    furthest: MeshPoint | None = checked(optional(MeshPoint.from_json))
    reported: dict | None = checked(optional(_position))
    origin: str = checked(choice("air", "companion", "import"))
    via_mqtt: bool = checked(boolean)

    def __post_init__(self):
        if len(self.node_id) != (8 if self.network == "meshtastic" else 16):
            raise ValueError("node id does not match its network")


@dataclass(frozen=True)
class MeshPacket(Record):
    seq: int = checked(integer)
    time_utc: float = checked(epoch)
    network: str = checked(choice("meshtastic", "meshcore", "lorawan", "unknown"))
    freq_hz: int = checked(lambda v: integer(v, 1))
    sf: int = checked(lambda v: integer(v, 5, 12))
    bw_hz: int = checked(lambda v: integer(v, 1))
    rssi: float = checked(number)
    snr: float = checked(number)
    length: int = checked(integer)
    node_id: str | None = checked(optional(_node_id))
    kind: str = checked(text)
    decoded: dict = checked(mapping(json_value))
    hops: int | None = checked(optional(integer))


@dataclass(frozen=True)
class MeshMessage(Record):
    id: str = checked(identifier)
    network: str = checked(_network)
    channel: int = checked(integer)
    sender: str = checked(text)
    sender_node: str | None = checked(optional(_node_id))
    text: str = checked(mesh_message_text)
    time_utc: float = checked(epoch)
    mine: bool = checked(boolean)
    state: str = checked(choice("queued", "sending", "sent", "failed", "unknown", "heard"))
    repeats: int = checked(integer)
    detail: str = checked(note)


@dataclass(frozen=True)
class LoraOperator(Record):
    net_id: str = checked(pattern(r"[a-fA-F0-9]{6}"))
    operator: str = checked(text)
    exact: bool = checked(boolean)
    first_seen: float = checked(epoch)
    last_seen: float = checked(epoch)
    count: int = checked(integer)
    rssi_best: float = checked(number)
    confirmed: bool = checked(boolean)
