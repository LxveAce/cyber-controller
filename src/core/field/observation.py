"""Sightings and individual frame events from field sources."""

from dataclasses import dataclass, replace
from hashlib import blake2s

from . import codec
from .codec import (
    Record,
    boolean,
    checked,
    choice,
    epoch,
    hexbytes,
    identifier,
    integer,
    latitude,
    longitude,
    mac,
    mapping,
    nonnegative,
    note,
    number,
    optional,
    rssi,
    scalar,
    structure,
    text,
)
from .security import SecurityLabel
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
    def security(self) -> SecurityLabel:
        return SecurityLabel.of(self.auth)

    @classmethod
    def wifi(
        cls, *, address: str, name: str, security: SecurityLabel, channel: int | None,
        frequency_mhz: int | None, band: str, rssi: int | None, heard_at: float,
        received_at: float, source: SourceRef, name_hex: str | None = None,
        auth_raw: dict | None = None, rssi_estimated: bool = False, flags: int | None = None,
        lat: float | None = None, lon: float | None = None, alt_m: float | None = None,
        accuracy_m: float | None = None,
    ) -> "Observation":
        return cls(
            kind="wifi", address=address, address_type="", name=name, name_hex=name_hex,
            auth=security.text, auth_raw=auth_raw, channel=channel, frequency_mhz=frequency_mhz,
            band=band, rssi=rssi, rssi_estimated=rssi_estimated, flags=flags, mfgr_id=None,
            rcois="", heard_at=heard_at, received_at=received_at, lat=lat, lon=lon,
            alt_m=alt_m, accuracy_m=accuracy_m, source=source, session_id=None, seq=None,
        )

    @classmethod
    def ble(
        cls, *, address: str | None, address_type: str, name: str, rssi: int | None,
        heard_at: float, received_at: float, source: SourceRef, auth: str = "",
        name_hex: str | None = None, mfgr_id: int | None = None, flags: int | None = None,
        lat: float | None = None, lon: float | None = None, alt_m: float | None = None,
        accuracy_m: float | None = None,
    ) -> "Observation":
        return cls(
            kind="ble", address=address, address_type=address_type, name=name, name_hex=name_hex,
            auth=auth, auth_raw=None, channel=None, frequency_mhz=None, band="", rssi=rssi,
            rssi_estimated=False, flags=flags, mfgr_id=mfgr_id, rcois="", heard_at=heard_at,
            received_at=received_at, lat=lat, lon=lon, alt_m=alt_m, accuracy_m=accuracy_m,
            source=source, session_id=None, seq=None,
        )

    def placed(
        self, *, lat: float, lon: float, alt_m: float | None, accuracy_m: float | None,
    ) -> "Observation":
        return replace(self, lat=lat, lon=lon, alt_m=alt_m, accuracy_m=accuracy_m)

    def kept_as(self, *, session_id: str, seq: int) -> "Observation":
        return replace(self, session_id=session_id, seq=seq)

    @property
    def key(self) -> str:
        """Group reports by address or by Bluetooth label, never treating a label as a MAC."""
        if self.address:
            return self.address.upper()
        label = self.label or self.name
        digest = blake2s(label.encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()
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
