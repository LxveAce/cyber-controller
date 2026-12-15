"""Sightings and individual frame events from field sources."""

from dataclasses import dataclass
from hashlib import blake2s

from . import codec
from .codec import (
    Record, boolean, checked, choice, epoch, hexbytes, identifier, integer,
    latitude, longitude, mac, mapping, nonnegative, note, number, optional,
    rssi, scalar, structure, text,
)
from .source import SourceRef


def _channel(value):
    return integer(value, 1, 233)


@dataclass(frozen=True)
class Observation(Record):
    kind: str = checked(choice("wifi", "ble", "bt"))
    address: str | None = checked(optional(lambda v: "" if v == "" else mac(v)))
    address_type: str = checked(choice("public", "random", ""))
    name: str = checked(text)
    name_hex: str | None = checked(optional(hexbytes))
    auth: str = checked(note)
    auth_raw: dict | None = checked(optional(structure(auth=integer, pairwise=integer, group=integer)))
    channel: int | None = checked(optional(_channel))
    frequency_mhz: int | None = checked(optional(lambda v: integer(v, 1)))
    band: str = checked(choice("2.4", "5", "6", ""))
    rssi: int | None = checked(optional(rssi))
    rssi_estimated: bool = checked(boolean)
    flags: int | None = checked(optional(integer))
    mfgr_id: int | None = checked(optional(lambda v: integer(v, 0, 65535)))
    rcois: str = checked(note)
    heard_at: float = checked(epoch)
    received_at: float = checked(epoch)
    lat: float | None = checked(optional(latitude))
    lon: float | None = checked(optional(longitude))
    alt_m: float | None = checked(optional(number))
    accuracy_m: float | None = checked(optional(nonnegative))
    source: SourceRef = checked(SourceRef.from_json)
    session_id: str | None = checked(optional(identifier))
    seq: int | None = checked(optional(integer))
    advertisement_hex: str | None = checked(codec.advertisement_hex, default=None)
    label: str | None = checked(optional(identifier), default=None)

    def __post_init__(self):
        if self.label is not None:
            identifier(self.label)
        if not self.address:
            if self.kind not in ("ble", "bt"):
                raise ValueError("Wi-Fi sightings require an address")
            if self.label is None:
                identifier(self.name)
        if self.advertisement_hex is not None:
            if self.kind not in ("ble", "bt"):
                raise ValueError("advertisements require a Bluetooth sighting")
            codec.advertisement_hex(self.advertisement_hex)
        if (self.lat is None) != (self.lon is None):
            raise ValueError("incomplete position")
        if self.lat is None and (self.alt_m is not None or self.accuracy_m is not None):
            raise ValueError("unplaced observation has altitude or accuracy")

    @property
    def key(self) -> str:
        """Group reports by address or by Bluetooth label, never treating a label as a MAC."""
        if self.address:
            return self.address.upper()
        label = self.label or self.name
        digest = blake2s(label.encode("utf-8"), digest_size=16).hexdigest()
        return f"{self.kind}:label:{digest}"


@dataclass(frozen=True)
class FrameEvent(Record):
    rule: str = checked(choice(
        "probe", "addr1", "addr2", "addr3", "drone", "pwnagotchi", "client",
        "hopping", "deauth", "clash",
    ))
    address: str = checked(mac)
    bssid: str | None = checked(optional(mac))
    channel: int | None = checked(optional(_channel))
    frequency_mhz: int | None = checked(optional(lambda v: integer(v, 1)))
    rssi: int | None = checked(optional(rssi))
    count: int = checked(integer)
    detail: dict = checked(mapping(scalar, 16))
    heard_at: float = checked(epoch)
    source: SourceRef = checked(SourceRef.from_json)
    frame_hex: str | None = checked(codec.frame_hex, default=None)

    def __post_init__(self):
        codec.frame_hex(self.frame_hex)
