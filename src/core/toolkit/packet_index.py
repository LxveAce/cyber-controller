"""Persistent, paged frame index for offline capture sources."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .display_query import DisplayQuery, Scalar
from .field_registry import DispatchKey, FieldRegistry, Opaque, ProtocolNode
from .frame_model import FramePacket
from .rule_book import RuleBook


class IndexError(ValueError):
    """An index is incomplete, stale, or inconsistent with its source."""


class IndexCancelled(IndexError):
    """Index construction was cancelled before publication."""


@dataclass(frozen=True, slots=True)
class IndexRow:
    row_id: int
    section: int
    interface: int
    ordinal: int
    source_offset: int | None
    timestamp: Fraction | None
    link_type: int
    captured_length: int
    original_length: int
    colour_label: str | None
    colour: str | None


def _digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            checksum.update(chunk)
    return checksum.hexdigest()


def _fields(node: ProtocolNode | Opaque) -> dict[str, Scalar | list[Scalar]]:
    values: dict[str, Scalar | list[Scalar]] = {}

    def visit(current: ProtocolNode | Opaque) -> None:
        if isinstance(current, Opaque):
            return
        for field in current.fields:
            value = field.value.hex() if isinstance(field.value, bytes) else field.value
            name = f"{current.protocol}.{field.name}"
            previous = values.get(name)
            if previous is None:
                values[name] = value
            elif isinstance(previous, list):
                previous.append(value)
            else:
                values[name] = [previous, value]
        for child in current.children:
            visit(child)

    visit(node)
    return values


def _clock_compare(left: str, right: str) -> int:
    left_time = Fraction(left)
    right_time = Fraction(right)
    return (left_time > right_time) - (left_time < right_time)


class PacketIndex:
    """The complete index of one source revision.

    Row IDs follow input order. A page and a jump are bounded SQL reads.
    The source is hashed before and after indexing so an edited source is never
    paired with a complete index.
    """

    def __init__(self, connection: sqlite3.Connection, source: Path):
        self._db = connection
        self.source = source

    @classmethod
    def build(
        cls,
        index_path: Path,
        source: Path,
        frames: Iterable[FramePacket],
        registry: FieldRegistry,
        *,
        filters: Mapping[str, str] | None = None,
        colours: RuleBook | None = None,
        page_size: int = 256,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> PacketIndex:
        if type(page_size) is not int or not 1 <= page_size <= 4096:
            raise ValueError("page size must be between 1 and 4096")
        filters = {} if filters is None else filters
        if len(filters) > 256 or any(not name or type(name) is not str for name in filters):
            raise ValueError("filter names must be nonempty strings")
        queries = {name: DisplayQuery(expression) for name, expression in filters.items()}
        source = Path(source)
        if Path(index_path).resolve() == source.resolve():
            raise ValueError("index and source paths must differ")
        initial_digest = _digest(source)
        db = sqlite3.connect(index_path)
        db.create_collation("FRAME_TIME", _clock_compare)
        try:
            db.executescript(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                "CREATE TABLE IF NOT EXISTS rows ("
                "row_id INTEGER PRIMARY KEY, section INTEGER NOT NULL, interface INTEGER NOT NULL,"
                "ordinal INTEGER NOT NULL, source_offset INTEGER, clock TEXT, link_type INTEGER NOT NULL,"
                "captured_length INTEGER NOT NULL, original_length INTEGER NOT NULL,"
                "colour_label TEXT, colour TEXT);"
                "CREATE TABLE IF NOT EXISTS matches ("
                "name TEXT NOT NULL, row_id INTEGER NOT NULL, PRIMARY KEY (name, row_id));"
            )
            db.execute("BEGIN")
            db.execute("DELETE FROM meta")
            db.execute("DELETE FROM rows")
            db.execute("DELETE FROM matches")
            batch: list[tuple] = []
            hits: list[tuple[str, int]] = []

            def flush() -> None:
                db.executemany("INSERT INTO rows VALUES (?,?,?,?,?,?,?,?,?,?,?)", batch)
                db.executemany("INSERT INTO matches VALUES (?,?)", hits)
                batch.clear()
                hits.clear()

            for row_id, frame in enumerate(frames, 1):
                if cancelled():
                    raise IndexCancelled("indexing cancelled")
                if not isinstance(frame, FramePacket):
                    raise ValueError("source yielded a non-frame")
                fields = _fields(registry.decode(DispatchKey("link", frame.link_type), frame.captured))
                style = colours.match(fields) if colours is not None else None
                clock = frame.timestamp_ticks * frame.timestamp_scale if frame.timestamp_ticks is not None else None
                batch.append((row_id, frame.section, frame.interface, frame.ordinal,
                              frame.source_offset, str(clock) if clock is not None else None,
                              frame.link_type, frame.captured_length, frame.original_length,
                              style.label if style else None, style.colour if style else None))
                hits.extend((name, row_id) for name, query in queries.items() if query.matches(fields))
                if len(batch) == page_size:
                    flush()
            if batch:
                flush()
            if cancelled():
                raise IndexCancelled("indexing cancelled")
            if _digest(source) != initial_digest:
                raise IndexError("source changed during indexing")
            db.executemany("INSERT INTO meta VALUES (?,?)", (
                ("source_digest", initial_digest),
                ("filters", json.dumps(dict(filters), sort_keys=True)),
                ("complete", "1"),
            ))
            db.commit()
            return cls(db, source)
        except BaseException:
            db.rollback()
            db.close()
            raise

    @classmethod
    def open(cls, index_path: Path, source: Path) -> PacketIndex:
        source = Path(source)
        db = sqlite3.connect(f"file:{Path(index_path).resolve()}?mode=ro", uri=True)
        db.create_collation("FRAME_TIME", _clock_compare)
        try:
            meta = dict(db.execute("SELECT key, value FROM meta"))
            if meta.get("complete") != "1":
                raise IndexError("index is incomplete")
            if meta.get("source_digest") != _digest(source):
                raise IndexError("source digest changed")
            return cls(db, source)
        except (sqlite3.Error, OSError) as error:
            db.close()
            raise IndexError("index cannot be opened") from error
        except BaseException:
            db.close()
            raise

    def close(self) -> None:
        self._db.close()

    @property
    def filters(self) -> dict[str, str]:
        value = self._db.execute("SELECT value FROM meta WHERE key='filters'").fetchone()
        return json.loads(value[0])

    def count(self, filter_name: str | None = None) -> int:
        if filter_name is None:
            return self._db.execute("SELECT count(*) FROM rows").fetchone()[0]
        self._check_filter(filter_name)
        return self._db.execute("SELECT count(*) FROM matches WHERE name=?", (filter_name,)).fetchone()[0]

    def _check_filter(self, name: str) -> None:
        if name not in self.filters:
            raise KeyError(name)

    def page(self, offset: int = 0, *, limit: int = 256, filter_name: str | None = None,
             sort: str = "source", descending: bool = False) -> tuple[IndexRow, ...]:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 4096:
            raise ValueError("invalid page bounds")
        if sort not in ("source", "time"):
            raise ValueError("unknown sort")
        if type(descending) is not bool:
            raise ValueError("descending must be Boolean")
        join = ""
        params: list[object] = []
        if filter_name is not None:
            self._check_filter(filter_name)
            join = "JOIN matches AS m ON m.row_id=r.row_id AND m.name=?"
            params.append(filter_name)
        direction = "DESC" if descending else "ASC"
        order = (f"r.row_id {direction}" if sort == "source" else
                 f"(r.clock IS NULL) ASC, r.clock COLLATE FRAME_TIME {direction}, r.row_id ASC")
        records = self._db.execute(
            f"SELECT r.* FROM rows AS r {join} ORDER BY {order} LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return tuple(IndexRow(row[0], row[1], row[2], row[3], row[4],
                              Fraction(row[5]) if row[5] is not None else None,
                              row[6], row[7], row[8], row[9], row[10]) for row in records)

    def jump(self, row_id: int) -> IndexRow | None:
        if type(row_id) is not int or row_id < 1:
            raise ValueError("row ID must be positive")
        record = self._db.execute("SELECT * FROM rows WHERE row_id=?", (row_id,)).fetchone()
        if record is None:
            return None
        return IndexRow(record[0], record[1], record[2], record[3], record[4],
                        Fraction(record[5]) if record[5] is not None else None,
                        record[6], record[7], record[8], record[9], record[10])
