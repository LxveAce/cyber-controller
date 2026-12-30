"""Field alerts shared by detectors and the alert gate."""

from dataclasses import dataclass

from .codec import (
    Record,
    checked,
    choice,
    epoch,
    identifier,
    integer,
    latitude,
    longitude,
    note,
    number,
    optional,
    sequence,
    structure,
    text,
)
from .source import SourceRef

#: Transports whose key names the input that reported, never a device.
INPUT_KEYED = frozenset(("dragon", "drone-mesh"))


@dataclass(frozen=True)
class Alert(Record):
    id: str = checked(identifier)
    time_utc: float = checked(epoch)
    category: str = checked(identifier)
    label: str = checked(text)
    confidence: str = checked(choice("none", "low", "medium", "high"))
    evidence: tuple[str, ...] = checked(sequence(note))
    transport: str = checked(choice("wifi", "ble", "bt", "lora", "aircraft", "mesh", *INPUT_KEYED))
    key: str = checked(identifier)
    name: str = checked(text)
    vendor: str = checked(text)
    rssi_peak: float | None = checked(optional(number))
    count: int = checked(integer)
    first_seen: float = checked(epoch)
    last_seen: float = checked(epoch)
    sources: tuple[SourceRef, ...] = checked(sequence(SourceRef.from_json))
    receiver: dict | None = checked(optional(structure(lat=latitude, lon=longitude)))
    priority: int = checked(integer)
    state: str = checked(choice("new", "shown", "dismissed", "silenced"))
    incident: str = checked(choice("eviltwin", "deauth", "burst", ""))
    session_id: str | None = checked(optional(identifier))
