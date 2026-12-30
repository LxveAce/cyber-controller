"""What the boards hear now: one bounded table for each kind of thing, and which boards heard it.

It is filled from a mailbox of the feed. A reader is handed frozen rows, so nothing it holds
changes under it, and each table counts what its bound let go.
"""
from __future__ import annotations

import threading
from array import array
from collections import OrderedDict
from dataclasses import dataclass, replace
from enum import Enum
from itertools import islice
from typing import TypeVar

from src.core.field.security import keep_label
from src.core.observe.feed import Heard
from src.protocols.events import (
    ApSeen,
    BleReport,
    BleSeen,
    ClientSeen,
    Mac,
    ReportForm,
    Sighting,
)

__all__ = [
    "ApRow", "BleRow", "Caps", "ClientRow", "Kind", "ObservationStore", "ReportId", "ReportRow",
    "Row", "RowKey", "SeenBy", "Series", "Table",
]


class Kind(Enum):
    AP = "ap"
    CLIENT = "client"
    BLE = "ble"
    BLE_REPORT = "ble_report"


@dataclass(frozen=True, slots=True)
class ReportId:
    """All that tells one report from another: the board gave no address."""

    session: int
    seq: int


RowKey = Mac | ReportId


@dataclass(frozen=True, slots=True)
class Caps:
    aps: int = 5000
    clients: int = 8192
    ble: int = 4096
    ble_reports: int = 200
    boards_per_row: int = 8
    samples: int = 120
    samples_ble: int = 240


@dataclass(frozen=True, slots=True, kw_only=True)
class SeenBy:
    """What one port's newest session heard of a row. Whether that board is still connected is
    not known here."""

    port: str
    firmware: str
    session: int
    last: float
    count: int
    rssi: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Addressed:
    address: Mac
    rssi: int | None = None
    #: Unix seconds.
    first: float
    last: float
    count: int = 0
    #: The board that heard it last comes first.
    seen_by: tuple[SeenBy, ...] = ()
    #: How often a board went from ``seen_by`` to make room for another.
    boards_gone: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class ApRow(_Addressed):
    #: Empty for a network that hides its name. None when no board gave a whole one.
    name: str | None = None
    #: Boards gave only the start of a name.
    name_incomplete: bool = False
    channel: int | None = None
    auth: str = ""
    band: str = ""
    rogue: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ClientRow(_Addressed):
    ap: Mac | None = None
    channel: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class BleRow(_Addressed):
    address_type: str = ""
    name: str | None = None
    name_hex: str | None = None
    name_incomplete: bool = False
    label: str | None = None
    label_incomplete: bool = False
    company: int | None = None
    appearance: int | None = None
    seen_as: str = ""
    tracker: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ReportRow:
    id: ReportId
    label: str
    rssi: int
    form: ReportForm
    run: int | None
    number: int | None
    label_truncated: bool
    port: str
    firmware: str
    at: float


Row = ApRow | ClientRow | BleRow | ReportRow


@dataclass(frozen=True, slots=True)
class Table:
    rows: tuple[Row, ...]
    held: int
    cap: int
    #: Rows the bound let go, and rows a person removed, since the table was last emptied.
    dropped: int
    removed: int


@dataclass(frozen=True, slots=True)
class Series:
    """A row's signal, oldest first: when, how strong and at which port."""

    at: tuple[float, ...] = ()
    rssi: tuple[int, ...] = ()
    port: tuple[str, ...] = ()
    #: Older samples the bound let go.
    gone: int = 0


T = TypeVar("T")


def _given(said: T | None, held: T | None) -> T | None:
    return held if said is None else said


def _name(held: str | None, cut: bool, said: str | None, said_cut: bool) -> tuple[str | None, bool]:
    """The name to hold after a sighting, and whether only its start was ever given. The start
    of a name is held as none, since it would read as another name."""
    if said_cut:
        # An empty name is a whole one: the network hides it.
        return (None, True) if held is None else (held, False)
    if said or (said == "" and held is None and not cut):
        return said, False
    return held, cut


def _ap(row: ApRow, event: ApSeen) -> dict[str, object]:
    name, cut = _name(row.name, row.name_incomplete, event.name, event.name_incomplete)
    # Reading two labels takes as long as the rest of a sighting, and most repeat the last.
    auth = row.auth if event.auth == row.auth else keep_label(row.auth, event.auth)
    return dict(name=name, name_incomplete=cut, channel=_given(event.channel, row.channel),
                auth=auth, band=event.band or row.band,
                rogue=row.rogue or event.rogue)


def _client(row: ClientRow, event: ClientSeen) -> dict[str, object]:
    return dict(ap=_given(event.ap, row.ap), channel=_given(event.channel, row.channel))


def _ble(row: BleRow, event: BleSeen) -> dict[str, object]:
    name, cut = _name(row.name, row.name_incomplete, event.name, event.name_incomplete)
    label, label_cut = _name(row.label, row.label_incomplete, event.label or None,
                             event.label_incomplete)
    if event.name_incomplete:
        name_hex = None if name is None else row.name_hex
    elif name != row.name:
        name_hex = event.name_hex
    elif event.name == name and not cut:
        name_hex = event.name_hex or row.name_hex
    else:
        # Bytes that came with no name may be another name's than the one held.
        name_hex = row.name_hex
    return dict(name=name, name_incomplete=cut, name_hex=name_hex, label=label,
                label_incomplete=label_cut, address_type=event.address_type or row.address_type,
                company=_given(event.company, row.company),
                appearance=_given(event.appearance, row.appearance),
                seen_as=event.seen_as or row.seen_as, tracker=row.tracker or event.tracker)


def _seen_by(held: tuple[SeenBy, ...], heard: Heard, rssi: int | None) -> tuple[SeenBy, ...]:
    count = 1
    for each in held:
        # The feed hands over nothing of a session that has closed, so a port's other session
        # is always the newer one.
        if each.port == heard.port and each.session == heard.session:
            count, rssi = each.count + 1, _given(rssi, each.rssi)
    now = SeenBy(port=heard.port, firmware=heard.firmware, session=heard.session,
                 last=heard.wall, count=count, rssi=rssi)
    return now, *(each for each in held if each.port != heard.port)


class _Samples:
    """One row's signal in parallel arrays: as a tuple each, the samples of full tables would
    take hundreds of megabytes."""

    __slots__ = ("at", "rssi", "place", "ports", "gone")

    def __init__(self) -> None:
        self.at = array("d")
        self.rssi = array("b")
        #: Where in ``ports`` each sample's port stands.
        self.place = array("H")
        self.ports: list[str] = []
        self.gone = 0

    def add(self, heard: Heard, rssi: int, most: int) -> None:
        self.at.append(heard.wall)
        self.rssi.append(rssi)
        self.place.append(self._place(heard.port))
        if len(self.at) > most:
            del self.at[0], self.rssi[0], self.place[0]
            self.gone += 1

    def _place(self, port: str) -> int:
        if port in self.ports:
            return self.ports.index(port)
        # A place no sample points at is used again, so ports that come and go do not add up.
        for place in range(len(self.ports)):
            if place not in self.place:
                self.ports[place] = port
                return place
        self.ports.append(port)
        return len(self.ports) - 1

    def series(self) -> Series:
        return Series(tuple(self.at), tuple(self.rssi),
                      tuple(self.ports[place] for place in self.place), self.gone)


class _Held:
    """One kind's rows, the one seen longest ago first, so that a full table lets it go
    without looking for it."""

    __slots__ = ("cap", "samples", "rows", "signal", "dropped", "removed")

    def __init__(self, cap: int, samples: int = 0) -> None:
        self.cap = cap
        #: The most samples a row keeps. 0 for a kind that has none.
        self.samples = samples
        self.empty()

    def empty(self) -> None:
        self.rows: OrderedDict[RowKey, Row] = OrderedDict()
        self.signal: dict[RowKey, _Samples] = {}
        self.dropped = self.removed = 0

    def put(self, key: RowKey, row: Row) -> None:
        self.rows[key] = row
        self.rows.move_to_end(key)
        if len(self.rows) > self.cap:
            gone, _ = self.rows.popitem(last=False)
            self.signal.pop(gone, None)
            self.dropped += 1

    def counts(self) -> dict[str, int]:
        return {"held": len(self.rows), "cap": self.cap, "dropped": self.dropped,
                "removed": self.removed}


#: The kind of each class that has an address, its row, and how a sighting changes one.
_ADDRESSED = {ApSeen: (Kind.AP, ApRow, _ap), ClientSeen: (Kind.CLIENT, ClientRow, _client),
              BleSeen: (Kind.BLE, BleRow, _ble)}


class ObservationStore:
    """What every board hears, whichever port it is on. Times are the wall clock's, and "last"
    is the order the sightings came in, which a clock that is set back does not change."""

    TAKES = (ApSeen, ClientSeen, BleSeen, BleReport)

    def __init__(self, caps: Caps = Caps()) -> None:
        self._boards = caps.boards_per_row
        self._lock = threading.Lock()
        self._tables = {
            Kind.AP: _Held(caps.aps, caps.samples),
            Kind.CLIENT: _Held(caps.clients),
            Kind.BLE: _Held(caps.ble, caps.samples_ble),
            Kind.BLE_REPORT: _Held(caps.ble_reports),
        }

    def take(self, event: Sighting, heard: Heard) -> None:
        """Add one sighting. It is a handler for the feed.

        Raises:
            TypeError: The record is of a class outside ``TAKES``.
        """
        if type(event) not in self.TAKES:
            raise TypeError(f"the live store does not take a {type(event).__name__}")
        with self._lock:
            if type(event) is BleReport:
                self._report(event, heard)
            else:
                self._addressed(event, heard)

    def _report(self, event: BleReport, heard: Heard) -> None:
        key = ReportId(heard.session, heard.seq)
        self._tables[Kind.BLE_REPORT].put(key, ReportRow(
            id=key, label=event.label, rssi=event.rssi, form=event.form, run=event.run,
            number=event.number, label_truncated=event.label_truncated, port=heard.port,
            firmware=heard.firmware, at=heard.wall))

    def _addressed(self, event: ApSeen | ClientSeen | BleSeen, heard: Heard) -> None:
        kind, new, changes = _ADDRESSED[type(event)]
        table, key = self._tables[kind], event.address
        row = table.rows.get(key) or new(address=key, first=heard.wall, last=heard.wall)
        seen_by = _seen_by(row.seen_by, heard, event.rssi)
        table.put(key, replace(
            row, rssi=_given(event.rssi, row.rssi), last=heard.wall, count=row.count + 1,
            seen_by=seen_by[:self._boards],
            boards_gone=row.boards_gone + (len(seen_by) > self._boards), **changes(row, event)))
        if table.samples and event.rssi is not None:
            table.signal.setdefault(key, _Samples()).add(heard, event.rssi, table.samples)

    def table(self, kind: Kind, offset: int = 0, limit: int = 200) -> Table:
        """At most *limit* rows from *offset* on, the one seen last first."""
        with self._lock:
            table = self._tables[kind]
            rows = tuple(islice(reversed(table.rows.values()), offset, offset + limit))
            return Table(rows, **table.counts())

    def row(self, kind: Kind, key: RowKey) -> Row | None:
        with self._lock:
            return self._tables[kind].rows.get(key)

    def signal(self, kind: Kind, key: RowKey) -> Series:
        """The signal of an access point or a Bluetooth device. Empty for every other row, and
        for one that is not held."""
        with self._lock:
            samples = self._tables[kind].signal.get(key)
            return Series() if samples is None else samples.series()

    def forget(self, kind: Kind, key: RowKey | None = None) -> int:
        """Remove one row, or with no *key* empty the table and start its counts again. Gives
        how many rows went."""
        with self._lock:
            table = self._tables[kind]
            if key is None:
                went = len(table.rows)
                table.empty()
                return went
            if table.rows.pop(key, None) is None:
                return 0
            table.signal.pop(key, None)
            table.removed += 1
            return 1
