"""One place to read a drive from, wherever it is kept.

A drive is in the survey database once it has moved there, and in its own folder until then.
"""

from __future__ import annotations

import enum
import json
import logging
from collections import defaultdict, deque
from collections.abc import Callable, Hashable, Iterator
from dataclasses import astuple, dataclass, replace
from functools import partial
from io import BytesIO
from itertools import dropwhile, islice, pairwise
from types import SimpleNamespace

from src.core import install
from src.core.field import survey_area, survey_rows
from src.core.field.codec import Page, Record, integer
from src.core.field.drive import DrivePart, DriveSession
from src.core.field.lines import Line
from src.core.field.source import FileKind
from src.core.field.streams import OBSERVATIONS, Row, Stream, Table
from src.core.field.survey_area import Area, Bounds, Point
from src.core.field.surveydb import Survey, SurveyUnavailable, open_survey
from src.core.geo import layers as folder_map

from .legacy_folder import FolderUnreadable, part_of, read_folder
from .store import SessionStore, _child, _decode_line, _session_id

log = logging.getLogger(__name__)

_PAGE = 4096

Lines = Iterator[tuple[int, Row | None]]


class FilesNotHere(RuntimeError):
    """The drive has left the folder that holds its files."""


class Home(enum.Enum):
    FOLDER = "folder"
    DATABASE = "database"


@dataclass(frozen=True, slots=True)
class Kept[R: Record]:
    """A row its record's reader accepts, with its number in the stream and all that is stored."""

    ord: int
    row: Row
    record: R


class Read[R: Record](Iterator[Kept[R]]):
    """The accepted rows among the lines. ``damaged`` counts the other lines passed so far, and
    ``next_cursor`` is the number to read on from."""

    def __init__(self, source: Stream | Table, lines: Lines, after: int, last: int | None,
                 end: Callable[[int], int] | None = None):
        self.damaged = 0
        self.next_cursor = after
        self._source = source
        self._lines = lines
        self._last = last
        self._end = end or (lambda at: at)

    def __next__(self) -> Kept[R]:
        while self.next_cursor != self._last:
            line = next(self._lines, None)
            number, row = line or (self._end(self.next_cursor), None)
            if self._last is not None and number > self._last:
                # Held rows leave a gap, and what lies behind it is for the next window.
                self.next_cursor = self._last
                break
            self.next_cursor = number
            if line is None:
                break
            if row is not None and (record := self._record(row)) is not None:
                return Kept(number, row, record)
            self.damaged += 1
        raise StopIteration

    def _record(self, row: Row) -> R | None:
        try:
            record = self._source.record.from_json(row)
            if isinstance(self._source, Table) and self._source.key(row) is None:
                return None
        except ValueError:
            return None
        return record


class Records[R: Record](Iterator[R]):
    """The records of a read alone. ``damaged`` is read after the walk."""

    def __init__(self, read: Read[R]):
        self._read = read

    @property
    def damaged(self) -> int:
        return self._read.damaged

    def __next__(self) -> R:
        return next(self._read).record


def _refuse_unread(source: Stream | Table) -> None:
    if source.record is None:
        raise ValueError(f"{source.name} has no record to read its rows as")


def _given(row: Row) -> tuple[int | None, float | None]:
    """The number a recorder gave the row, or else when it was heard."""
    number, heard = row.get("seq"), row.get("heard_at")
    if type(number) is int and number > 0:
        return number, None
    return None, heard if type(heard) in (int, float) else None


def _places(rows: list[Row], start: int, lines: Lines) -> list[int]:
    """The numbers of the lines that hold a part's rows. By the parts before it, the first row is
    number ``start``."""
    waiting = defaultdict(deque)
    for at, row in enumerate(rows):
        waiting[_given(row)].append(at)
    found = {}
    last = -1
    for number, row in lines:
        if len(found) == len(rows):
            break
        if row is None:
            continue
        given = _given(row)
        same = waiting.get(given)
        while same and same[0] <= last:
            same.popleft()
        # A row without a number may repeat one of an earlier part, so it is not looked for there.
        if same and (given[0] or start + same[0] <= number) and rows[same[0]] == row:
            last = same.popleft()
            found[last] = number
    # A row whose own line was damaged has the place its neighbours leave for it.
    first = rows and _given(rows[0])[0] or start
    moved = next((number - at for at, number in found.items()), first)
    places = []
    for at in range(len(rows)):
        moved = found.get(at, at + moved) - at
        places.append(at + moved)
    if any(one >= other for one, other in pairwise([0, *places])):
        # Lines are gone and left no place, and a reader that goes on from a number needs one.
        return list(range(first, first + len(rows)))
    return places


def _joined(one: Area, other: Area, limit: int) -> Area:
    found = [area.bounds for area in (one, other) if area.bounds]
    bounds = Bounds(min(b.south for b in found), min(b.west for b in found),
                    max(b.north for b in found), max(b.east for b in found)) if found else None
    points, total = one.points + other.points, one.total + other.total
    if len(points) > limit:
        # Two homes cannot share a limit of one, so one marker stands for both.
        points = (replace(points[0], count=total),)
    return Area(points, total, total - len(points), bounds)


@dataclass(frozen=True)
class Front:
    """The questions a reader may ask of a drive. ``unavailable`` says why there is no database."""

    folders: SessionStore
    database: Survey | None
    unavailable: str

    def _moved(self, id: str) -> bool:
        if self.database is None:
            return False
        try:
            self.database.revision(id)
        except FileNotFoundError:
            return False
        return True

    def home(self, id: str) -> Home:
        # The database answers a value that is no text as if its disk had failed.
        _session_id(id)
        if self._moved(id):
            return Home.DATABASE
        self.folders.session_dir(id)
        return Home.FOLDER

    def session(self, id: str) -> DriveSession:
        if self.home(id) is Home.DATABASE:
            return self.database.session(id)
        return self.folders.load(id)

    def sessions(self) -> list[DriveSession]:
        return self._with_database(self._unmoved(self.folders.list()))

    def catalogue(self) -> tuple[list[DriveSession], dict[str, str]]:
        """The drives, and why each folder that could not be read was not."""
        drives, unreadable = self.folders.catalogue()
        unreadable = {id: why for id, why in unreadable.items() if not self._moved(id)}
        return self._with_database(self._unmoved(drives)), unreadable

    def _unmoved(self, drives: list[DriveSession]) -> list[DriveSession]:
        return [drive for drive in drives if not self._moved(drive.id)]

    def _with_database(self, drives: list[DriveSession]) -> list[DriveSession]:
        if self.database is None:
            return drives
        # Asked after the folders, so a drive that moves in between is seen twice and never missed.
        kept = self.database.sessions()
        ids = {drive.id for drive in kept}
        return sorted([*kept, *(drive for drive in drives if drive.id not in ids)],
                      key=lambda drive: drive.started_at, reverse=True)

    def revision(self, id: str) -> Hashable:
        """Equal to an earlier answer while nothing was saved to the drive in between."""
        if self.home(id) is Home.DATABASE:
            return self.database.revision(id)
        folder = self.folders.session_dir(id)
        stamps = []
        for name in ("session.json", "observations.jsonl"):
            try:
                info = _child(folder, name).stat()
            except FileNotFoundError:
                stamps.append(None)
            else:
                stamps.append((info.st_size, info.st_mtime_ns))
        return tuple(stamps)

    def page(self, id: str, source: Stream | Table, after: int = 0, limit: int = _PAGE) -> Page:
        if self.home(id) is Home.DATABASE:
            return self.database.page(id, source, after, limit)
        return self.folders.read(id, source.name, after, limit)

    def rows(self, id: str, source: Stream | Table, *, part: int | None = None) -> Iterator[Row]:
        if self.home(id) is Home.DATABASE:
            return self.database.rows(id, source, part=part)
        if part is None:
            return (row for _, page in self._folder_pages(id, source.name, 0, _PAGE)
                    for row in page.rows)
        return (row for _, row in self._folder_part(id, source, part, numbered=False))

    def kept(self, id: str, source: Stream | Table, after: int = 0, limit: int | None = None,
             *, part: int | None = None) -> Read:
        """The rows of the lines numbered above ``after``, up to the number ``after + limit``.
        There may be more behind it where ``next_cursor`` reached that number. Of a part, ``limit``
        lines of its own."""
        _refuse_unread(source)
        integer(after)
        if limit is not None:
            integer(limit, 1)
        end = None
        if self.home(id) is Home.DATABASE:
            lines = self._database_lines(id, source, after, limit, part)
            end = partial(self._database_end, id, source)
        elif part is None:
            lines = self._folder_lines(id, source, after, limit)
        else:
            lines = self._folder_part(id, source, part, numbered=True)
        if part is None:
            return Read(source, lines, after, None if limit is None else after + limit, end)
        behind = (line for line in lines if line[0] > after)
        return Read(source, islice(behind, limit), after, None)

    def records(self, id: str, source: Stream | Table, *, part: int | None = None) -> Records:
        _refuse_unread(source)
        if part is not None and self.home(id) is Home.FOLDER:
            # A part's own file is whole where the stream it was copied from may be damaged.
            lines = self._folder_part(id, source, part, numbered=False)
            return Records(Read(source, lines, 0, None))
        return Records(self.kept(id, source, part=part))

    def read_file(self, id: str, group: str, name: str) -> bytes:
        if self.home(id) is Home.DATABASE:
            raise FilesNotHere("This drive has moved, and its files cannot be opened yet.")
        return self.folders.read_file(id, group, name)

    def _database_lines(self, id: str, source: Stream | Table, after: int, limit: int | None,
                        part: int | None) -> Lines:
        if after and part is None and limit is not None and limit <= _PAGE:
            # Lines are only walked from the first one. A page starts where it is asked to, and
            # its rows need no numbers of their own where none is missing.
            page = self.database.page(id, source, after, limit)
            if page.next_cursor - after == len(page.rows):
                return enumerate(page.rows, after + 1)
        return ((line.ord, None if line.text is None else survey_rows.object_of(line.text))
                for line in self.database.lines(id, source, part=part) if line.ord > after)

    def _database_end(self, id: str, source: Stream | Table, at: int) -> int:
        """The last number given, which may be that of a row that is held. A row saved since the
        lines were read is left for the next question."""
        page = self.database.page(id, source, at, 1)
        return at if page.rows or page.dropped else page.next_cursor

    def _folder_pages(self, id: str, name: str, cursor: int,
                      size: int) -> Iterator[tuple[int, Page]]:
        """Each page with the cursor it was read from."""
        while True:
            page = self.folders.read(id, name, cursor, size)
            yield cursor, page
            if not page.rows or page.next_cursor <= cursor:
                return
            cursor = page.next_cursor

    def _folder_lines(self, id: str, source: Stream | Table, after: int,
                      limit: int | None) -> Lines:
        if isinstance(source, Table):
            # A save replaces the whole file, so pages of it could come from two saves.
            data = self.folders.read_snapshot(id, source.name).data
            for number, line in enumerate(BytesIO(data), 1):
                if number > after:
                    yield number, _decode_line(line)
            return
        whole = None
        size = _PAGE if limit is None else min(limit, _PAGE)
        for cursor, page in self._folder_pages(id, source.name, after, size):
            numbers = good = range(cursor + 1, page.next_cursor + 1)
            if page.dropped:
                # A page does not say which of its lines were damaged. No row is without a brace.
                whole = whole or (place + 1 for place, row in self.folders.lines_with(
                    id, source.name, (b"{",)) if row is not None)
                behind = dropwhile(lambda number, cursor=cursor: number <= cursor, whole)
                good = set(islice(behind, len(page.rows)))
            rows = iter(page.rows)
            for number in numbers:
                yield number, next(rows) if number in good else None

    def _folder_part(self, id: str, source: Stream | Table, part: int, *,
                     numbered: bool) -> Lines:
        """The lines of one part. A recorder's part has a file of its own without the numbers of
        the stream, so ``numbered`` finds each row there again."""
        integer(part)
        session = self.folders.load(id)
        found = next((one for one in session.parts if one.index == part), None)
        if found is None:
            # A folder's own list may give a part the number zero. No other drive has one.
            integer(part, 1)
        if isinstance(source, Table):
            raise ValueError("a table's rows belong to no part")
        # A part's rows are sightings, whichever stream was asked for.
        if found is None or not source.selects:
            return iter(())
        if found.kind == FileKind.WIGLE:
            return self._wigle_lines(session, part)
        rows = self.folders.part_rows(id, found)
        return self._numbered(session, found, rows) if numbered else enumerate(rows, 1)

    def _numbered(self, session: DriveSession, part: DrivePart, rows: list[Row]) -> Lines:
        start = 1 + sum(one.rows for one in session.parts if one.index < part.index)
        return zip(_places(rows, start, self._folder_lines(session.id, OBSERVATIONS, 0, None)),
                   rows)

    def _wigle_lines(self, session: DriveSession, part: int) -> Lines:
        """An imported file has no rows of its own. The import says which of the drive's are."""
        try:
            select = part_of(read_folder(self.folders.session_dir(session.id)), manifest=session)
        except FolderUnreadable as error:
            raise OSError(error.reason) from error
        for number, row in self._folder_lines(session.id, OBSERVATIONS, 0, None):
            line = Line(number, None, b"") if row is None else Line(number, json.dumps(row))
            if select(line) == part:
                yield number, row

    def area(self, box: Bounds, *, layers: frozenset[str] | None = None,
             session: str | None = None, limit: int = 2000) -> Area:
        if session is not None:
            if self.home(session) is Home.DATABASE:
                return survey_area.area(self.database, box, layers=layers, session=session,
                                        limit=limit)
            return self._folder_area(self.folders, box, layers, session, limit)
        drives = self._unmoved(self.folders.list())
        if self.database is None:
            return self._folder_area(self._only(drives), box, layers, None, limit)
        limit = min(integer(limit, 1), folder_map.MAX_POINTS)
        while drives:
            if not self.database.sessions():
                return self._folder_area(self._only(drives), box, layers, None, limit)
            half = max(1, limit // 2)
            kept = survey_area.area(self.database, box, layers=layers, limit=half)
            left = self._unmoved(drives)
            if len(left) == len(drives):
                return _joined(kept, self._folder_area(self._only(drives), box, layers, None, half),
                               limit)
            # The database may have counted a drive that moved just now, so it is asked again.
            drives = left
        return survey_area.area(self.database, box, layers=layers, limit=limit)

    def _only(self, drives: list[DriveSession]) -> SimpleNamespace:
        """The folders as the map reads them, without the drives the database holds."""
        return SimpleNamespace(list=lambda: drives, read=self.folders.read)

    @staticmethod
    def _folder_area(store, box, layers, session, limit) -> Area:
        found = folder_map.points(store, astuple(box), layers, session, limit)
        # A sighting that may still give way to a better one is in the recorder, not in a folder.
        points = tuple(Point(one["lat"], one["lon"], one["time"], one["kind"], one["session"],
                             one["count"], one["label"], settled=True) for one in found["points"])
        return Area(points, found["total"], found["merged"],
                    Bounds(*found["bounds"]) if found["bounds"] else None)

    def close(self) -> None:
        if self.database is not None:
            self.database.close()


def build(ctx) -> Front:
    folders = ctx.service("drive_store")
    if folders is None:
        raise RuntimeError("the drive folders are not available")
    try:
        return Front(folders, open_survey(install.drive_dir(), app_version=ctx.app_version), "")
    except (SurveyUnavailable, OSError) as error:
        log.warning("The drive database did not open. Drives are read from their folders.",
                    exc_info=True)
        say = error.say if isinstance(error, SurveyUnavailable) else (
            "The drive database could not be opened.")
        return Front(folders, None, say)
