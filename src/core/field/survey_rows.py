"""What a save of a drive is, and how one row becomes a line and the columns beside it."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, NamedTuple

from src.core.field import streams
from src.core.field.codec import Record, epoch, integer, latitude, longitude
from src.core.field.drive import DriveSession, DriveWarning
from src.core.field.source import FileKind
from src.core.field.streams import Stream, Table
from src.core.map_tiles import lonlat_to_tile_frac

MAX_BODY = 1_048_576
_LAST_NUMBER = 2**63 - 1


@dataclass(frozen=True)
class Choice:
    """A sighting an open part would keep if it closed now. ``record`` has the device's latest
    name and label, and ``heard`` is the sample as it was heard, where that differs."""

    key: str
    slot: Literal[0, 1]
    record: Record
    heard: Record | None = None


@dataclass(frozen=True)
class PartWrite:
    """What one save adds to one part. ``rows`` are final, ``kept`` are the choices that are new
    or better since the last save, and ``gone`` those that no longer stand."""

    index: int
    rows: Sequence[Record] = ()
    kept: Sequence[Choice] = ()
    gone: Sequence[tuple[str, int]] = ()
    closes: Literal["complete", "incomplete"] | None = None
    kind: FileKind = FileKind.CC_JSON
    created_at: float | None = None


@dataclass(frozen=True)
class Batch:
    """One save of one drive. None leaves a value as it is, and ``stopped_at`` is written as
    given whenever ``state`` is given. A batch whose token is the last one kept is not written
    again. One without a token is never recognised."""

    session: str
    token: str | None
    taken_at: float | None = None
    parts: Sequence[PartWrite] = ()
    rows: Mapping[Stream, Sequence[Record | dict]] = field(default_factory=dict)
    tables: Mapping[Table, Sequence[Record]] = field(default_factory=dict)
    dropped: Mapping[Table, Sequence[str | tuple[str, str] | None]] = field(default_factory=dict)
    state: str | None = None
    stopped_at: float | None = None
    counts: Mapping[str, int] | None = None
    warnings: Sequence[DriveWarning] | None = None


@dataclass(frozen=True)
class Flushed:
    """The drive as it is stored, the last row number by stream name, and how many rows of the
    batch were not kept."""

    session: DriveSession
    heads: Mapping[str, int]
    lost: int
    repeated: bool


class Columns(NamedTuple):
    """What the database repeats beside a line, so that a read is keyed."""

    key: str | None = None
    at: float | None = None
    layer: str | None = None
    lat: float | None = None
    lon: float | None = None
    my: float | None = None
    cell: int | None = None


class _Unnumbered(Mapping):
    """A row before it has its number. ``read`` tells that a declaration asked for the number, or
    for more than a mapping can say."""

    def __init__(self, row: dict, number: str):
        self._row, self._number, self.read = row, number, False

    def __getitem__(self, name):
        self.read |= name == self._number
        return self._row[name]

    def __iter__(self):
        return iter(self._row)

    def __len__(self):
        return len(self._row)

    def __repr__(self):
        return repr(dict(self))


class ReadyRow(NamedTuple):
    """A row ready to be written. ``tail`` is None where the line carries no row number, and
    ``by_number`` tells that its columns are made from that number."""

    head: str
    tail: str | None = None
    given: object = None
    columns: Columns = Columns()
    latest: tuple[tuple[Table, Columns], ...] = ()
    heard: str | None = None
    by_number: bool = False

    def line(self, number: object) -> str:
        return self.head if self.tail is None else f"{self.head}{number}{self.tail}"

    def fits(self, number: object) -> bool:
        """Whether the line may be that long. One with no number was measured when it was made."""
        return self.tail is None or len(self.line(number).encode()) <= MAX_BODY

    def can_wait(self) -> bool:
        """Whether the line has room for the number it arrived with, which it carries until its
        part closes, and for any it may get then."""
        return self.fits(_json(self.given)) and self.fits(_LAST_NUMBER)


class ReadyPart(NamedTuple):
    part: PartWrite
    rows: list[ReadyRow]
    choices: list[tuple[Choice, ReadyRow]]
    gone: list[tuple[str, int]]


class Ready(NamedTuple):
    """A batch with every line made, so that the database is held for the writing alone."""

    parts: list[ReadyPart]
    rows: list[tuple[Stream, list[ReadyRow]]]
    tables: list[tuple[Table, list[ReadyRow]]]
    dropped: list[tuple[Table, list[str]]]
    lost: int


def _json(value: object, ascii: bool = False) -> str:
    return json.dumps(value, ensure_ascii=ascii, allow_nan=False, separators=(",", ":"))


def _spread(value: int) -> int:
    """The bits of a 31-bit number with a zero bit above each."""
    value = (value | value << 16) & 0x0000FFFF0000FFFF
    value = (value | value << 8) & 0x00FF00FF00FF00FF
    value = (value | value << 4) & 0x0F0F0F0F0F0F0F0F
    value = (value | value << 2) & 0x3333333333333333
    return (value | value << 1) & 0x5555555555555555


def cell_of(lat: float, lon: float) -> int:
    """The bits of longitude and latitude interleaved, so a box is a few ranges of numbers."""
    top = 2**31 - 1
    north = min(int((lat + 90) / 180 * 2**31), top)
    east = min(int((lon + 180) / 360 * 2**31), top)
    return _spread(east) | _spread(north) << 1


def is_text(value: object) -> bool:
    """Whether the database can hold this as text. A lone surrogate has no UTF-8."""
    try:
        return isinstance(value, str) and value.encode() is not None
    except UnicodeEncodeError:
        return False


def _state_key(key: object) -> str:
    """A table's key as it is stored."""
    pair = isinstance(key, tuple) and len(key) == 2 and all(map(is_text, key))
    return _json(key if pair or key and is_text(key) else None)


def _asked(ask: Callable, value: object) -> object:
    try:
        return ask(value)
    except Exception:
        # A declaration is another module's code, and what it cannot say is an empty column.
        if isinstance(value, _Unnumbered):
            value.read = True
        return None


def columns_of(entry: Stream | Table, row: Mapping, number: int | None = None) -> Columns:
    """The columns a declaration gives for a line that was read back. A row without a key stands
    under its own number in a table of a stream's last rows, and takes the one place such rows
    share in any other."""
    key = _asked(entry.key, row)
    if isinstance(entry, Table):
        key = _state_key(key)
        if key == "null" and entry.of is not None:
            key = None if number is None else str(number)
    elif not key or not is_text(key):
        key = None
    layer = _asked(entry.layer, row)
    if layer not in entry.layers:
        layer = None
    time = _asked(entry.at, row)
    at = _asked(epoch, time)
    place = _asked(entry.place, row)
    # The map draws no marker whose time is there and wrong.
    if isinstance(place, Mapping) and (time is None or at is not None):
        lat, lon = _asked(latitude, place.get("lat")), _asked(longitude, place.get("lon"))
        if lat is not None and lon is not None:
            my = lonlat_to_tile_frac(lat, lon, 0)[1]
            return Columns(key, at, layer, lat, lon, my, cell_of(lat, lon))
    return Columns(key, at, layer)


def latest_tables(stream: Stream) -> list[Table]:
    """The tables that hold the last row of each key of this stream."""
    return [entry for entry in streams.declared()
            if isinstance(entry, Table) and entry.of == stream]


def object_of(line: str | bytes) -> dict | None:
    """The object a line holds, or None where it does not hold one."""
    try:
        row = json.loads(line.decode() if isinstance(line, bytes) else line)
    except (ValueError, RecursionError):
        return None
    return row if isinstance(row, dict) else None


def _around(row: dict, number: str, ascii: bool) -> tuple[str, str]:
    """The line's text before and after the value of its number, which goes last where the row
    has none."""
    names = list(row)
    at = names.index(number) if number in row else len(names)
    before = _json({name: row[name] for name in names[:at]}, ascii)[1:-1]
    after = _json({name: row[name] for name in names[at + 1:]}, ascii)[1:]
    return (f"{{{before}{',' if before else ''}{_json(number)}:",
            after if after == "}" else f",{after}")


def _encoded(entry: Stream | Table, record: Record | dict) -> tuple[ReadyRow, dict]:
    """The line of a row, and the row as that line reads under the number 1. Raises where it
    cannot be a line."""
    row = record.to_json() if isinstance(record, Record) else record
    if not isinstance(row, dict):
        raise ValueError("a row is not an object")
    ascii = isinstance(entry, Stream) and entry.ascii
    number = entry.numbered if isinstance(entry, Stream) else None
    if number is None:
        kept = ReadyRow(_json(row, ascii))
    else:
        kept = ReadyRow(*_around(row, number, ascii), row.get(number))
        _json(kept.given).encode()
    if len(kept.line(1).encode()) > MAX_BODY:
        raise ValueError("a row is too long")
    return kept, json.loads(kept.line(1))


def _placed(entry: Stream | Table, kept: ReadyRow, row: Mapping) -> ReadyRow:
    latest = latest_tables(entry) if isinstance(entry, Stream) else ()
    return kept._replace(columns=columns_of(entry, row),
                         latest=tuple((table, columns_of(table, row)) for table in latest))


def under(entry: Stream | Table, kept: ReadyRow, number: object) -> ReadyRow:
    """The row with the columns it has under this number."""
    return _placed(entry, kept, json.loads(kept.line(number))) if kept.by_number else kept


def kept_of(entry: Stream | Table, record: Record | dict, heard: Record | None = None,
            ) -> ReadyRow | None:
    """The row ready to be written, or None where it cannot be a line."""
    try:
        kept, row = _encoded(entry, record)
        words = None
        if heard is not None:
            _, sample = _encoded(entry, heard)
            # Equal numbers can be written differently, and repr tells them apart.
            words = {name: value for name, value in sample.items()
                     if repr(value) != repr(row.get(name))}
    except Exception:
        # One row that cannot be written costs that row alone. The caller counts it.
        return None
    kept = kept._replace(heard=_json(words, entry.ascii) if words else None)
    if kept.tail is None:
        return _placed(entry, kept, row)
    seen = _Unnumbered(row, entry.numbered)
    kept = _placed(entry, kept, seen)._replace(by_number=seen.read)
    return under(entry, kept, _json(kept.given))


def sealed(stream: Stream, line: bytes, heard: str | None) -> ReadyRow:
    """A choice as it is kept for good. A line that something else spoiled is kept as it is, so
    that it holds back no other row."""
    row = object_of(line)
    kept = None if row is None else kept_of(stream, row)
    return (kept or ReadyRow(line.decode(errors="replace")))._replace(heard=heard)


def choice_line(kept: ReadyRow) -> str:
    """A choice's line, with the number it arrived under."""
    return kept.line(_json(kept.given))


def rank_of(given: object) -> int:
    """The order of arrival, which settles equal times, as near as the database can hold it."""
    return max(-2**63, min(given, _LAST_NUMBER)) if type(given) is int else 0


def _checked_rows(entry: Stream | Table, rows: Sequence) -> None:
    for row in rows:
        if type(row) is not dict if entry.record is None else not isinstance(row, entry.record):
            wanted = "dict" if entry.record is None else entry.record.__name__
            raise TypeError(f"a row of {entry.name} is a {type(row).__name__}, not a {wanted}")


def check_stream(stream: Stream) -> None:
    if not isinstance(stream, Stream) or stream not in streams.declared():
        raise ValueError("not a declared stream")


def _check_table(table: Table) -> None:
    if not isinstance(table, Table) or table not in streams.declared():
        raise ValueError("not a declared table")
    if table.of is not None:
        raise ValueError(f"{table.name} is kept from the rows of {table.of.name}")


def _check_slot(key: str, slot: int) -> None:
    if not isinstance(key, str) or not key or type(slot) is not int or slot not in (0, 1):
        raise ValueError("a choice needs a key and slot 0 or 1")


def _dropped_keys(keys: Sequence) -> list[str]:
    found = []
    for key in keys:
        ends = key if isinstance(key, tuple) and len(key) == 2 else (key,)
        if key is not None and not all(isinstance(end, str) for end in ends):
            raise ValueError("not a table's key")
        # No row is kept under a key that is not text.
        if key is None or all(map(is_text, ends)):
            found.append(_state_key(key))
    return found


def _ready_part(stream: Stream, part: PartWrite) -> tuple[ReadyPart, int]:
    integer(part.index, 1)
    FileKind(part.kind)
    if part.closes not in (None, "complete", "incomplete"):
        raise ValueError("a part closes complete or incomplete")
    if part.created_at is not None:
        epoch(part.created_at)
    for key, slot in [(choice.key, choice.slot) for choice in part.kept] + list(part.gone):
        _check_slot(key, slot)
    _checked_rows(stream, [choice.record for choice in part.kept])
    _checked_rows(stream, [choice.heard for choice in part.kept if choice.heard is not None])
    rows = ready_rows(stream, part.rows)
    choices = [(choice, kept) for choice in part.kept if is_text(choice.key)
               and (kept := kept_of(stream, choice.record, choice.heard)) is not None]
    lost = len(part.rows) - len(rows) + len(part.kept) - len(choices)
    # Without a time a choice has no place in the order a part closes in.
    rows += [kept for _, kept in choices if kept.columns.at is None]
    choices = [(choice, kept) for choice, kept in choices if kept.columns.at is not None]
    return ReadyPart(part, rows, choices, [end for end in part.gone if is_text(end[0])]), lost


def _joined(parts: Sequence[ReadyPart]) -> list[ReadyPart]:
    """The writes of one part as one write, up to the one that closes it. Whether a choice must
    wait is known only from the last of them."""
    found: list[ReadyPart] = []
    for new in parts:
        last = found[-1] if found else None
        if last is None or last.part.index != new.part.index or last.part.closes:
            found.append(new)
            continue
        gone = set(new.gone)
        kept = [one for one in last.choices if (one[0].key, one[0].slot) not in gone]
        found[-1] = ReadyPart(replace(last.part, closes=new.part.closes), last.rows + new.rows,
                              kept + new.choices, last.gone + new.gone)
    return found


def ready_rows(entry: Stream | Table, rows: Sequence[Record | dict]) -> list[ReadyRow]:
    """The rows that can be a line. Raises TypeError for one the declaration does not name."""
    _checked_rows(entry, rows)
    return [kept for row in rows if (kept := kept_of(entry, row)) is not None]


def selecting() -> Stream:
    """The stream whose rows belong to parts."""
    return next(entry for entry in streams.declared()
                if isinstance(entry, Stream) and entry.selects)


def ready(batch: Batch) -> Ready:
    """Make every line of a batch. Raises for what is the caller's fault."""
    if batch.taken_at is not None:
        epoch(batch.taken_at)
    # One that reads back as another value would let a batch sent again be written twice.
    if batch.token is not None and not is_text(batch.token):
        raise ValueError("a token is text")
    for stream in batch.rows:
        check_stream(stream)
    for table in (*batch.tables, *batch.dropped):
        _check_table(table)
    made = [_ready_part(selecting(), part) for part in batch.parts]
    rows = [(stream, ready_rows(stream, given)) for stream, given in batch.rows.items()]
    tables = [(table, ready_rows(table, given)) for table, given in batch.tables.items()]
    dropped = [(table, _dropped_keys(keys)) for table, keys in batch.dropped.items()]
    lost = sum(count for _, count in made)
    for given, kept in ((batch.rows, rows), (batch.tables, tables)):
        lost += sum(map(len, given.values())) - sum(len(some) for _, some in kept)
    return Ready(_joined([part for part, _ in made]), rows, tables, dropped, lost)
