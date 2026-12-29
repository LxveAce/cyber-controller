"""Drive files and the map layers drawn from their rows."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import blake2s

from . import codec
from .aircraft import Aircraft
from .alert import Alert
from .codec import Record
from .geo import TrackPoint
from .mesh import MeshPacket, MeshPeer
from .observation import Observation

Row = Mapping[str, object]


def _none(row: Row) -> None:
    return None


@dataclass(frozen=True)
class Stream:
    name: str
    record: type[Record] | None
    key: Callable[[Row], str | None] = _none
    at: Callable[[Row], object] = _none
    place: Callable[[Row], object] = _none
    layers: tuple[str, ...] = ()
    layer: Callable[[Row], str | None] = _none
    label: Callable[[Row], object] = _none
    numbered: str | None = None
    selects: bool = False
    ascii: bool = False
    private: bool = False


@dataclass(frozen=True)
class Table:
    name: str
    record: type[Record] | None
    key: Callable[[Row], str | tuple[str, str] | None]
    of: Stream | None = None
    at: Callable[[Row], object] = _none
    place: Callable[[Row], object] = _none
    layers: tuple[str, ...] = ()
    layer: Callable[[Row], str | None] = _none
    label: Callable[[Row], object] = _none


def _observation_key(row: Row) -> str | None:
    # A row whose other fields the record's reader refuses still belongs to its device.
    kind, address = _radio(row), row.get("address")
    if kind is None:
        return None
    if address:
        return f"{kind}:{codec.mac(address)}"
    if kind == "wifi":
        return None
    label = row.get("label")
    name = codec.identifier(row.get("name") if label is None else label)
    digest = blake2s(name.encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()
    return f"{kind}:{kind}:label:{digest}"


def _id(row: Row) -> str | None:
    value = row.get("id")
    return value if isinstance(value, str) and value else None


def _icao(row: Row) -> str | None:
    value = row.get("icao")
    return value if isinstance(value, str) else None


def _peer_key(row: Row) -> tuple[str, str] | None:
    network, node = row.get("network"), row.get("node_id")
    if isinstance(network, str) and isinstance(node, str):
        return network, node.lower()
    return None


def _reported(row: Row) -> dict | None:
    position = row.get("reported")
    return position if isinstance(position, dict) else None


def _time(row: Row) -> object:
    return row.get("time_utc")


_RADIOS = ("wifi", "ble", "bt")


def _radio(row: Row) -> str | None:
    kind = row.get("kind")
    return kind if isinstance(kind, str) and kind in _RADIOS else None


OBSERVATIONS = Stream(
    "observations", Observation, key=_observation_key, at=lambda row: row.get("heard_at"),
    place=lambda row: row, layers=_RADIOS, layer=_radio,
    label=lambda row: row.get("name") or row.get("address"),
    # The stored sequence counts selected rows. Live arrivals have their own sequence.
    numbered="seq", selects=True,
)
ALERTS = Stream("alerts", Alert, key=_id, at=_time)
MESH_PACKETS = Stream("mesh_packets", MeshPacket, at=_time)
TRACK = Stream("track", TrackPoint, at=_time, place=lambda row: row)
EVIDENCE = Stream("evidence", None, key=_id, at=_time, ascii=True, private=True)
AIRCRAFT = Table(
    "aircraft", Aircraft, key=_icao, at=lambda row: row.get("pos_time"),
    place=lambda row: row, layers=("aircraft",),
    layer=lambda row: "aircraft" if row.get("position_valid") is True else None,
    label=lambda row: row.get("callsign") or row.get("icao"),
)
MESH_NODES = Table(
    "mesh_nodes", MeshPeer, key=_peer_key, at=lambda row: (_reported(row) or {}).get("time"),
    place=_reported, layers=("mesh",), layer=lambda row: "mesh" if _reported(row) is not None else None,
    label=lambda row: row.get("name") or row.get("node_id"),
)
_LATEST_ALERTS = Table(
    "latest_alerts", Alert, key=ALERTS.key, of=ALERTS, at=ALERTS.at,
    place=lambda row: row.get("receiver"), layers=("alert",), layer=lambda row: "alert",
    label=lambda row: row.get("label"),
)


def declared() -> tuple[Stream | Table, ...]:
    return OBSERVATIONS, ALERTS, MESH_PACKETS, TRACK, EVIDENCE, AIRCRAFT, MESH_NODES, _LATEST_ALERTS


def stream(name: str) -> Stream | Table:
    for entry in declared():
        if entry.name == name:
            return entry
    raise KeyError(name)


def snapshots() -> dict[str, Table]:
    return {entry.name: entry for entry in declared() if isinstance(entry, Table) and entry.of is None}


def layers() -> tuple[str, ...]:
    return tuple(kind for entry in declared() for kind in entry.layers)


def check() -> None:
    entries = declared()
    names = set()
    kinds = set()
    for entry in entries:
        if entry.name in names:
            raise ValueError(f"duplicate stream name: {entry.name}")
        names.add(entry.name)
        if kinds.intersection(entry.layers):
            raise ValueError(f"duplicate layer on {entry.name}")
        kinds.update(entry.layers)
        if entry.layer is not _none and not entry.layers:
            raise ValueError(f"missing layers for {entry.name}")
        if isinstance(entry, Table) and entry.of is not None:
            if not isinstance(entry.of, Stream) or not any(entry.of is s for s in entries):
                raise ValueError(f"unknown source stream for {entry.name}")


check()
