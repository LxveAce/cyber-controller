"""Where else one device was heard. Reads saved drives and nothing else."""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass

from src.core.field import streams

ROWS = 1_000_000
_FINISHED = ("stopped", "incomplete")


@dataclass(frozen=True)
class Seen:
    session: str
    ord: int
    at: float | None
    row: Mapping[str, object]


@dataclass(frozen=True)
class Past:
    seen: tuple[Seen, ...]
    drives: tuple[str, ...]
    unread: tuple[tuple[str, str], ...]
    damaged_rows: int


def history(store, stream: streams.Stream, key: str, *, before: float | None = None,
            limit: int = 500, rows: int = ROWS, older: float | None = None) -> Past:
    """The rows of *key* in finished drives, newest first, at most *limit*.

    A drive is read whole or not opened: its newest rows are its last. Once *limit* rows were
    found or *rows* lines were passed, every later drive is "not reached". *older* leaves out the
    drives that began after it. ``damaged_rows`` counts the lines that name the address and
    cannot be read as a row.
    """
    sessions, broken = store.catalogue()
    unread = list(broken.items())
    seen: list[Seen] = []
    drives = []
    damaged = passed = 0
    for session in sessions:
        if older is not None and session.started_at > older:
            continue
        if session.state not in _FINISHED:
            unread.append((session.id, "recording"))
        elif len(seen) >= limit or passed >= rows:
            unread.append((session.id, "not reached"))
        else:
            found: deque[Seen] = deque(maxlen=limit - len(seen))
            try:
                lines, bad = _drive(store, session.id, stream, key, before, found)
            except (OSError, ValueError):
                unread.append((session.id, "not opened now"))
                continue
            passed += lines
            damaged += bad
            seen += found
            drives.append(session.id)
    seen.sort(key=lambda one: one.at, reverse=True)
    return Past(tuple(seen), tuple(drives), tuple(unread), damaged)


def _drive(store, id, stream, key, before, found) -> tuple[int, int]:
    """Put the matches into *found*. Returns the lines passed and the damaged ones."""
    kind, _, address = key.partition(":")
    lines = store.lines_with(id, stream.name, (address.encode(), address.lower().encode()))
    damaged = 0
    while True:
        try:
            place, row = next(lines)
        except StopIteration as end:
            return end.value, damaged
        if row is not None and row.get("kind") != kind:
            continue
        try:
            at = stream.at(row) if row is not None and stream.key(row) == key else None
        except ValueError:
            row = None
        if row is None:
            damaged += 1
        elif at is not None and (before is None or at < before):
            found.append(Seen(id, place, at, row))
