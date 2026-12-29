"""Where else one device was heard. Reads saved drives and nothing else."""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from heapq import heappush, heappushpop, nlargest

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


class DriveGone(LookupError):
    """The drive to start from is no longer among the saved ones."""


def history(store, stream: streams.Stream, key: str, *, before: float | None = None,
            limit: int = 500, rows: int = ROWS, older: str | None = None) -> Past:
    """The rows of *key* in finished drives, newest first, at most *limit*.

    A drive is read whole or not opened, the one that began last first. Once *rows* lines were
    passed, or *limit* rows were found and no drive left ran on past the oldest of them, every
    later drive is "not reached". *older* is the first drive to read, in place of the newest;
    :class:`DriveGone` when it is not there now. ``damaged_rows`` counts the lines that name the address and
    cannot be read as a row.
    """
    sessions, broken = store.catalogue()
    if older is not None:
        at = next((n for n, session in enumerate(sessions) if session.id == older), None)
        if at is None:
            raise DriveGone(older)
        sessions = sessions[at:]
    # Two drives can overlap, so the one that began last need not hold the newest rows.
    ends, end = [], -math.inf
    for session in reversed(sessions):
        end = max(end, math.inf if session.stopped_at is None else session.stopped_at)
        ends.append(end)
    unread = list(broken.items())
    newest: list[tuple[float, int, int, Seen]] = []
    drives = []
    damaged = passed = 0
    for session in sessions:
        end = ends.pop()
        if session.state not in _FINISHED:
            unread.append((session.id, "recording"))
        elif passed >= rows or (len(newest) >= limit and end <= newest[-1][0]):
            unread.append((session.id, "not reached"))
        else:
            found: list[tuple[float, int, int, Seen]] = []
            try:
                lines, bad = _drive(store, session.id, stream, key, before, found, limit, len(ends))
            except (OSError, ValueError):
                unread.append((session.id, "not opened now"))
                continue
            passed += lines
            damaged += bad
            newest = nlargest(limit, newest + found)
            drives.append(session.id)
    return Past(tuple(one for *_, one in newest), tuple(drives), tuple(unread), damaged)


def _drive(store, id, stream, key, before, found, limit, order) -> tuple[int, int]:
    """Put the newest matches into the heap *found*. Returns the lines passed and the damaged
    ones."""
    kind, _, address = key.partition(":")
    lines = store.lines_with(id, stream.name, (address.encode(),))
    damaged = 0
    while True:
        try:
            place, row = next(lines)
        except StopIteration as end:
            return end.value, damaged
        if row is not None and stream.layer(row) not in (kind, None):
            continue
        try:
            if row is not None:
                # The key names the device even of a row whose other fields cannot be read.
                stream.record.from_json(dict(row))
                at = stream.at(row) if stream.key(row) == key else None
        except ValueError:
            row = None
        if row is None:
            damaged += 1
        elif at is not None and (before is None or at < before):
            keep = heappush if len(found) < limit else heappushpop
            keep(found, (at, order, place, Seen(id, place, at, row)))
