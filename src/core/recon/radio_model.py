"""What a board saw over the air, as Recon keeps it: one record for each thing seen in a survey.

A sighting is not a host. An access point heard over the air has no IP address and is no scan
target. It is tied to a host only where both carry the same hardware address, and that tie is
an inference (:mod:`inventory`).

Nothing here is filled in. A field the board did not print is None or empty, never zero.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import asdict, dataclass, fields

#: The kinds of sighting. ``ble_report`` is a label the board printed for a Bluetooth
#: advertisement: a name or an address in one field, with nothing to say which. It is counted
#: and never taken for a device.
KINDS = ("ap", "station", "probe", "ble_device", "ble_report")
#: A survey keeps this many sightings, replacing the oldest as new ones arrive.
MAX_SIGHTINGS = 5000
_MAX_NAME = 256          # the longest label the parser hands on
_RSSI = (-128, 127)      # what a radio reports, in dBm
_CHANNEL = (1, 233)      # 2.4, 5 and 6 GHz
_MAC = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]{8,15}(?:\+00:00|Z)")


@dataclass
class Sighting:
    kind: str = ""
    #: The hardware address, lower case. Empty for a ``ble_report``.
    address: str = ""
    #: The network name of an access point ("" when it hides its name), the name a probe
    #: asked for, or the name or label of a Bluetooth advertisement.
    name: str = ""
    channel: int | None = None
    rssi: int | None = None          # the last one printed
    rssi_best: int | None = None
    #: For a station: the access point it was seen with, or "" when the row named none.
    ap: str = ""
    rows: int = 0                    # how many rows said this
    first_seen: str = ""             # ISO 8601 UTC, by this computer's clock
    last_seen: str = ""

    @property
    def key(self) -> tuple[str, str, str]:
        """What makes two rows the same sighting."""
        if self.kind == "station":
            return (self.kind, self.address, self.ap)
        if self.kind == "probe":
            return (self.kind, self.address, self.name)
        if self.kind == "ble_report":
            return (self.kind, "", self.name)
        return (self.kind, self.address, "")


def _address(value: object) -> str:
    """A hardware address in lower case, or "" for anything that is not one."""
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if _MAC.fullmatch(text) else ""


def _number(value: object, low: int, high: int) -> int | None:
    return value if type(value) is int and low <= value <= high else None


def _name(value: object) -> str:
    return value[:_MAX_NAME] if isinstance(value, str) else ""


def from_event(event_type: str, data: object, when: str) -> Sighting | None:
    """The sighting one parsed line of a board amounts to, or None when it is none.

    The events are those of the Marauder parser, the one firmware a survey listens through.
    *data* is the parser's own, and a board's line can carry anything, so every field is
    checked here. A row without the address its kind needs is no sighting.
    """
    if not isinstance(data, dict):
        return None
    seen = {"rows": 1, "first_seen": when, "last_seen": when}
    rssi = _number(data.get("rssi"), *_RSSI)
    channel = _number(data.get("channel"), *_CHANNEL)
    if event_type == "ap_found":
        address = _address(data.get("bssid"))
        return Sighting("ap", address, _name(data.get("ssid")), channel, rssi, rssi,
                        **seen) if address else None
    if event_type == "client_found":
        address = _address(data.get("client_mac"))
        return Sighting("station", address, ap=_address(data.get("ap_mac")),
                        **seen) if address else None
    if event_type == "probe_request":
        address = _address(data.get("mac"))
        return Sighting("probe", address, _name(data.get("ssid")), channel, rssi, rssi,
                        **seen) if address else None
    if event_type == "ble_found":
        address = _address(data.get("mac"))
        return Sighting("ble_device", address, _name(data.get("name")), None, rssi, rssi,
                        **seen) if address else None
    if event_type == "ble_observation":
        label = _name(data.get("label"))
        return Sighting("ble_report", "", label, None, rssi, rssi, **seen) if label else None
    return None


def merged(old: Sighting, new: Sighting) -> Sighting:
    """*old* with what *new*, a later sighting of the same thing, adds to it."""
    best = [value for value in (old.rssi_best, new.rssi_best) if value is not None]
    earlier, later = sorted((old, new), key=lambda seen: seen.last_seen)
    return Sighting(
        kind=old.kind, address=old.address, ap=old.ap,
        # A hidden network that later gives its name keeps the name.
        name=later.name or earlier.name,
        channel=later.channel if later.channel is not None else earlier.channel,
        rssi=later.rssi if later.rssi is not None else earlier.rssi,
        rssi_best=max(best) if best else None,
        rows=old.rows + new.rows,
        first_seen=min(seen.first_seen for seen in (old, new)),
        last_seen=later.last_seen)


class SurveyLog:
    """The sightings of one survey. It has no clock and no thread of its own: the caller says
    when a row was read, and serialises the calls."""

    def __init__(self, limit: int = MAX_SIGHTINGS) -> None:
        self._kept: dict[tuple[str, str, str], Sighting] = {}
        self._recent: OrderedDict[tuple[str, str, str], None] = OrderedDict()
        self._limit = limit
        self._dropped = 0

    @property
    def dropped(self) -> int:
        return self._dropped

    @property
    def not_kept(self) -> int:
        """Rows no longer held, as the saved survey format names this count."""
        return self._dropped

    def status(self) -> dict[str, int]:
        return {"dropped": self._dropped}

    def take(self, event_type: str, data: object, when: str) -> Sighting | None:
        """Add what one parsed line says. A known sighting becomes the newest; a new one
        replaces the one seen longest ago when the list is full."""
        new = from_event(event_type, data, when)
        if new is None:
            return None
        known = self._kept.get(new.key)
        if known is None and len(self._kept) >= self._limit:
            self._dropped += 1
            if not self._limit:
                return None
            oldest, _ = self._recent.popitem(last=False)
            self._kept.pop(oldest)
        self._kept[new.key] = new if known is None else merged(known, new)
        self._recent[new.key] = None
        self._recent.move_to_end(new.key)
        return self._kept[new.key]

    @property
    def sightings(self) -> list[Sighting]:
        """In the order each was first seen among those still held."""
        return list(self._kept.values())


def sightings_to_json(sightings: list[Sighting], not_kept: int = 0) -> dict:
    return {"format": 1, "not_kept": not_kept, "sightings": [asdict(seen) for seen in sightings]}


def _read(raw: object) -> Sighting:
    names = {item.name for item in fields(Sighting)}
    if not isinstance(raw, dict) or set(raw) != names:
        raise ValueError("A saved sighting does not have the fields of one.")
    kind = raw["kind"]
    if kind not in KINDS:
        raise ValueError("A saved sighting is of an unknown kind.")
    for key in ("address", "ap"):
        if type(raw[key]) is not str or (raw[key] and not _MAC.fullmatch(raw[key])):
            raise ValueError("A saved sighting holds something that is no hardware address.")
    if bool(raw["address"]) is (kind == "ble_report") or (raw["ap"] and kind != "station"):
        raise ValueError("A saved sighting has an address where its kind has none, or lacks one.")
    if type(raw["name"]) is not str or len(raw["name"]) > _MAX_NAME:
        raise ValueError("A saved sighting has a name that is no text, or is too long.")
    for key, (low, high) in (("channel", _CHANNEL), ("rssi", _RSSI), ("rssi_best", _RSSI)):
        if raw[key] is not None and _number(raw[key], low, high) is None:
            raise ValueError(f"A saved sighting has a {key} outside its range.")
    if _number(raw["rows"], 1, 10 ** 12) is None:
        raise ValueError("A saved sighting does not say how many rows it stands for.")
    for key in ("first_seen", "last_seen"):
        if type(raw[key]) is not str or not _TIME.fullmatch(raw[key]):
            raise ValueError("A saved sighting has a time that is no UTC time.")
    return Sighting(**raw)


def sightings_from_json(data: object) -> tuple[list[Sighting], int]:
    """The sightings of a saved survey and how many it could not keep.

    Raises:
        ValueError: the file is not one this app wrote.
    """
    if not isinstance(data, dict) or set(data) != {"format", "not_kept", "sightings"}:
        raise ValueError("The saved sightings must be a JSON object with three fields.")
    if type(data["format"]) is not int or data["format"] != 1:
        raise ValueError("This saved sightings format is not supported.")
    not_kept = _number(data["not_kept"], 0, 10 ** 12)
    if not_kept is None or not isinstance(data["sightings"], list):
        raise ValueError("The saved sightings are not a list with a count.")
    if len(data["sightings"]) > MAX_SIGHTINGS:
        raise ValueError(f"The saved survey holds more than {MAX_SIGHTINGS} sightings.")
    found = [_read(raw) for raw in data["sightings"]]
    if len({seen.key for seen in found}) != len(found):
        raise ValueError("The saved survey holds the same sighting twice.")
    return found, not_kept
