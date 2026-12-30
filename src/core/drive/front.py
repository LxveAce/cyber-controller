"""One place to read a drive from, wherever it is kept.

A drive is in the survey database once it has moved there, and in its own folder until then.
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Hashable, Iterator
from dataclasses import astuple, dataclass, replace
from itertools import repeat
from types import SimpleNamespace

from src.core import install
from src.core.field import survey_area, survey_rows
from src.core.field.codec import Page, Record, integer
from src.core.field.drive import DriveSession
from src.core.field.streams import Row, Stream, Table
from src.core.field.survey_area import Area, Bounds, Point
from src.core.field.surveydb import Survey, SurveyUnavailable, open_survey
from src.core.geo import layers as folder_map

from .store import SessionStore, _child, _session_id

log = logging.getLogger(__name__)

_PAGE = 4096


class Home(enum.Enum):
    FOLDER = "folder"
    DATABASE = "database"


class Records[R: Record](Iterator[R]):
    """The rows a record's reader accepts. ``damaged`` counts the others, so it is read after the
    walk."""

    def __init__(self, record: type[R], rows: Iterator[Row | None]):
        self.damaged = 0
        self._record = record
        self._rows = rows

    def __next__(self) -> R:
        for row in self._rows:
            if row is not None:
                try:
                    return self._record.from_json(row)
                except ValueError:
                    pass
            self.damaged += 1
        raise StopIteration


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
        return (row for row in self._folder_rows(id, source, part) if row is not None)

    def records(self, id: str, stream: Stream, *, part: int | None = None) -> Records:
        if stream.record is None:
            raise ValueError(f"{stream.name} has no record to read its rows as")
        if self.home(id) is Home.DATABASE:
            lines = self.database.lines(id, stream, part=part)
            rows = (None if line.text is None else survey_rows.object_of(line.text)
                    for line in lines)
        else:
            rows = self._folder_rows(id, stream, part)
        return Records(stream.record, rows)

    def _folder_rows(self, id: str, source: Stream | Table,
                     part: int | None) -> Iterator[Row | None]:
        """Each row, and None for each line that is not one."""
        if part is None:
            return self._folder_pages(id, source.name)
        integer(part, 1)
        if isinstance(source, Table):
            raise ValueError("a table's rows belong to no part")
        found = [one for one in self.folders.load(id).parts if one.index == part]
        # A part's file holds sightings, whichever stream was asked for.
        return iter(self.folders.part_rows(id, found[0]) if found and source.selects else ())

    def _folder_pages(self, id: str, name: str) -> Iterator[Row | None]:
        cursor = 0
        while True:
            page = self.folders.read(id, name, cursor, _PAGE)
            yield from page.rows
            yield from repeat(None, page.dropped)
            if not page.rows or page.next_cursor <= cursor:
                return
            cursor = page.next_cursor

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
