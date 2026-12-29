"""Old drive folders in the survey database: each line of a file kept once, exactly as it was, and
a drive let in only as the copy that was compared with its folder."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import PureWindowsPath
from typing import Literal, Self, get_args

from src.core.field import streams, survey_rows
from src.core.field.codec import boolean, epoch, integer, optional
from src.core.field.drive import DriveSession
from src.core.field.lines import Line
from src.core.field.source import sha256_digest
from src.core.field.streams import ALERTS, MESH_PACKETS, OBSERVATIONS, TRACK, Stream, Table
from src.core.field.survey_rows import ReadyRow
from src.core.field.surveydb import Survey, _Drive, _load, _manifest

CHECKS = ("untouched", "bytes", "parts", "manifest", "pages", "exports",
          "finished_files", "report", "map", "alerts", "evidence", "boards", "recovery")

NoteKind = Literal["missing_match", "missing_mismatch", "missing_unknown", "short", "unassigned"]
State = Literal["admitted", "refused", "returned", "retired"]

_FORMATS = ("wigle", "summary", "csv", "kml", "gpx", "geojson", "json")
_RECOVERABLE = (OBSERVATIONS, ALERTS, MESH_PACKETS, TRACK)  # All that a journal has rows of.
_position = optional(lambda value: integer(value, 1))
_digest = optional(sha256_digest)
_RUN = 256  # Few enough that a run of the longest lines still fits in memory.
_SESSION = ("id, name, origin, state, started_at, stopped_at, row_policy, app_version, manifest,"
            " last_batch, next_part, saved_at, revision")
_PART = "idx, filename, kind, rows, bytes, sha256, state, created_at"
_RECEIPT = "session, folder, state, imported_at, checked_at, files, difference, revision"
_PLACED = "at, layer, lat, lon, my, cell"


@dataclass(frozen=True)
class FileStamp:
    """One file of the folder. ``identity`` is its size, time in nanoseconds and file number."""

    name: str
    size: int
    sha256: str
    identity: tuple[int, int, int]
    lines: int
    damaged: int
    torn: bool


@dataclass(frozen=True)
class Difference:
    """Where a check found the two homes apart: positions and digests, never what a row says."""

    check: str
    file: str
    line: int | None
    expected: str | None
    found: str | None


class KeepError(ValueError):
    """The folder cannot be kept as it is, or the copy is no longer the one that was compared."""

    difference: Difference

    def __init__(self, difference: Difference) -> None:
        super().__init__("the drive folder and its copy do not agree")
        self.difference = difference


@dataclass(frozen=True)
class PartNote:
    kind: NoteKind
    part: int | None
    line: int | None = None


@dataclass(frozen=True)
class CheckResult:
    differences: tuple[Difference, ...]
    notes: tuple[PartNote, ...] = ()


@dataclass(frozen=True)
class Receipt:
    session: str
    folder: str
    state: State
    imported_at: float
    checked_at: float | None
    files: tuple[FileStamp, ...]
    differences: tuple[Difference, ...]
    notes: tuple[PartNote, ...]
    revision: int | None


class _Handle:
    def __init__(self, *_, **__) -> None:
        raise TypeError(f"a {type(self).__name__} is only made by the step before it")


@dataclass(frozen=True, init=False)
class Staged(_Handle):
    main: Survey
    store: Survey
    session: str
    files: tuple[FileStamp, ...]


@dataclass(frozen=True)
class Mark:
    revision: int
    sha256: str


@dataclass(frozen=True, init=False)
class Verified(_Handle):
    staged: Staged
    mark: Mark
    notes: tuple[PartNote, ...]

    @classmethod
    def _after_compare(cls, staged: Staged, before: Mark,
                       results: Mapping[str, CheckResult]) -> Self:
        _check_all((staged,), Staged)
        _check_all((before,), Mark)
        if set(results) != set(CHECKS) or any(
                type(result) is not CheckResult or result.differences != ()
                or name != "parts" and result.notes != () for name, result in results.items()):
            raise ValueError("each check has one result, and every one agrees")
        _check_notes(results["parts"].notes)
        made = object.__new__(cls)
        vars(made).update(staged=staged, mark=before, notes=results["parts"].notes)
        return made


def _sources() -> dict[str, Stream | Table]:
    """What an old folder has a row file for, by the file's name."""
    return {f"{entry.name}.jsonl": entry for entry in streams.declared()
            if isinstance(entry, Stream) or entry.of is None}


def _check_all(values: object, kind: type) -> None:
    if type(values) is not tuple or not all(type(value) is kind for value in values):
        raise TypeError(f"expected {kind.__name__}")


def _check_files(files: tuple[FileStamp, ...]) -> None:
    _check_all(files, FileStamp)
    names = [file.name for file in files]
    if "session.json" not in names or names != sorted(set(names)):
        raise ValueError("an inventory names each file once, in order, and session.json")
    for file in files:
        # A receipt may be read on another system, so a name must stay in the folder on both.
        if ("\0" in file.name or PureWindowsPath(file.name).drive
                or {"", ".", ".."} & set(re.split(r"[/\\]", file.name))):
            raise ValueError("a file name leaves the folder")
        integer(file.size)
        sha256_digest(file.sha256)
        integer(file.damaged, 0, integer(file.lines))
        if (boolean(file.torn) and not file.damaged or file.lines and file.name not in _sources()
                or type(file.identity) is not tuple or [*map(type, file.identity)] != [int] * 3
                or file.identity[0] != file.size):
            raise ValueError("invalid file stamp")


def _check_notes(notes: tuple[PartNote, ...]) -> None:
    _check_all(notes, PartNote)
    for note in notes:
        part, line = _position(note.part), _position(note.line)
        if (note.kind not in get_args(NoteKind) or part is None and line is None
                or (part is None) != (note.kind == "unassigned")):
            raise ValueError("invalid note")


def _check_differences(differences: tuple[Difference, ...], files: int) -> None:
    _check_all(differences, Difference)
    named = {"session.json", "journal.json", "folder", "pending", *_sources(), *_FORMATS,
             *(f"file-{place}" for place in range(1, files + 1))}
    for one in differences:
        if one.check not in CHECKS or one.file not in named and not re.fullmatch(
                r"part-(0|[1-9][0-9]{0,18})", one.file):
            raise ValueError("a difference names a check, and a file by its place")
        found = _position(one.line), _digest(one.expected), _digest(one.found)
        if one.file == "pending" and found != (None, None, None):
            raise ValueError("a check that was not made found nothing")


def _check_receipt(receipt: Receipt) -> Receipt:
    DriveSession.__dataclass_fields__["id"].metadata["parse"](receipt.session)
    epoch(receipt.imported_at)
    optional(epoch)(receipt.checked_at)
    optional(integer)(receipt.revision)
    _check_files(receipt.files)
    _check_differences(receipt.differences, len(receipt.files))
    _check_notes(receipt.notes)
    refused, unchecked = receipt.state == "refused", receipt.checked_at is None
    pending = any(one.file == "pending" for one in receipt.differences)
    if (receipt.folder != receipt.session or receipt.state not in get_args(State)
            or receipt.state == "admitted" and receipt.revision is None
            or refused and (receipt.revision is not None or not unchecked)
            or unchecked and refused != bool(receipt.differences) or pending and not refused):
        raise ValueError("a receipt's state and its reasons do not agree")
    return receipt


def _json(value: object) -> str:
    # Escaped, because a file name may hold what has no UTF-8.
    return json.dumps(value, allow_nan=False, separators=(",", ":"))


def _in_use(staged: Staged) -> None:
    _check_all((staged,), Staged)
    # A closed store answers with an OSError.
    with staged.main._moment():
        pass


def adopt(main: Survey, staging: Survey, manifest: DriveSession,
          files: tuple[FileStamp, ...]) -> Staged:
    """Begin the drive's copy in an empty store of its own, with everything but its rows."""
    _check_all((main, staging), Survey)
    _check_all((manifest,), DriveSession)
    _check_files(files)
    databases = [store.folder / "survey" / "survey.db" for store in (main, staging)]
    if staging is main or all(map(os.path.exists, databases)) and os.path.samefile(*databases):
        raise ValueError("a drive is compared outside the survey")
    staged = object.__new__(Staged)
    vars(staged).update(main=main, store=staging, session=manifest.id, files=files)
    _in_use(staged)
    refused = KeepError(Difference("manifest", "session.json", None, None, None))
    try:
        drive = DriveSession.from_json(manifest.to_json())
    except ValueError:
        raise refused from None
    ended = ("stopped",) if drive.origin == "import" else ("stopped", "incomplete")
    text = json.dumps(drive.to_json(), ensure_ascii=False)
    if drive != manifest or drive.state not in ended or not survey_rows.is_text(text):
        raise refused
    last = 0
    for part in drive.parts:
        if not last < part.index < 2**63 - 1 or part.state == "active":
            raise KeepError(Difference("parts", f"part-{part.index}", None, None, None))
        last = part.index
    with staging._write() as db:
        if db.execute(
                "SELECT 1 FROM session UNION ALL SELECT 1 FROM head UNION ALL"
                " SELECT 1 FROM removal UNION ALL SELECT 1 FROM import_receipt").fetchone():
            raise ValueError("the scratch store is not empty")
        _insert(db, "session", _SESSION, [(
            drive.id, drive.name, drive.origin, drive.state, drive.started_at, drive.stopped_at,
            drive.row_policy, drive.app_version, _manifest(drive), None, drive.next_index(), None,
            0)])
        number = _Drive(db, drive.id).n
        _insert(db, "part", f"session, {_PART}", [
            (number, *part.to_json().values()) for part in drive.parts])
        # The next part's number has a column of its own, which a drive is not read back with.
        if replace(_load(db, drive.id), next_part=None) != replace(drive, next_part=None):
            raise refused
    return staged


def _insert(db: sqlite3.Connection, table: str, columns: str, rows: Iterable[tuple]) -> None:
    places = ", ".join("?" * len(columns.split(",")))
    db.executemany(f"INSERT INTO {table} ({columns}) VALUES ({places})", rows)


def _refuse_unprotected(staged: Staged, source: Stream | Table, last: int) -> None:
    if last and isinstance(source, Stream) and source.private and not (
            staged.main.opened.private and staged.store.opened.private):
        raise PermissionError(f"{source.name} is kept only where no other account can read it")


class _Lines:
    """One old file on its way into a drive, each line under its own number."""

    def __init__(self, db: sqlite3.Connection, drive: _Drive, source: Stream | Table):
        self._db, self._drive, self._source = db, drive, source
        self._stream = drive._stream(source)
        self._latest = survey_rows.latest_tables(source) if isinstance(source, Stream) else ()
        self._run, self._part = [], None
        # An empty file has a last number too, which tells it from one that was not there.
        drive._keep_head(self._stream, 0)

    def row(self, number: int, text: str, row: dict, part: int | None = None) -> bool:
        """Keep a line that holds an object. False where a table has a row of its key."""
        columns = survey_rows.columns_of(self._source, row)
        if isinstance(self._source, Table):
            self._drive.put(self._source, [(columns, text, None)])
            return self._drive._head(self._stream) == number
        if part != self._part or len(self._run) == _RUN:
            self.settle()
        self._part = part
        self._run.append(ReadyRow(text, None, None, columns, tuple(
            (table, survey_rows.columns_of(table, row)) for table in self._latest)))
        return True

    def damage(self, number: int, raw: bytes, ended: bool) -> None:
        self.settle()
        _insert(self._db, "damaged_line", "session, stream, ord, raw, ended",
                [(self._drive.n, self._stream, number, raw, int(ended))])
        self._drive._keep_head(self._stream, number)

    def settle(self) -> None:
        if self._drive.settle(self._source, self._run, self._part):
            raise KeepError(Difference("pages", f"{self._source.name}.jsonl", None, None, None))
        self._run = []


def _bytes_of(line: Line) -> bytes | None:
    """The line without its end, or None for one that no file has or no store may keep."""
    if not isinstance(line, Line):
        raise TypeError("expected a line")
    # A line that carried both would be measured as one and kept as the other.
    data = line.raw if line.text is None else (
        line.text.encode() if line.raw is None and survey_rows.is_text(line.text) else None)
    whole = (type(data) is bytes and b"\n" not in data and len(data) <= survey_rows.MAX_BODY
             and type(line.ord) is int and type(line.ended) is bool and (data or line.ended))
    return data if whole else None


def keep_lines(staged: Staged, source: Stream | Table, lines: Iterable[Line], *,
               recovered: Iterable[str] = (),
               part_of: Callable[[Line], int | None] | None = None) -> None:
    """Keep one old file whole, or nothing of it: its lines under their own numbers, then the
    rows its journal still had. ``part_of`` is asked about every observation in that order."""
    _in_use(staged)
    if not any(source is entry for entry in _sources().values()):
        raise ValueError("not a declared source of an old file")
    if (part_of is None) == (source is survey_rows.selecting()):
        raise ValueError("observations, and no other rows, need their parts")
    name = f"{source.name}.jsonl"
    stamp = next((file for file in staged.files if file.name == name), None)
    last = stamp.lines if stamp else 0
    _refuse_unprotected(staged, source, last)

    def refused(check: str, line: int) -> KeepError:
        return KeepError(Difference(check, name, line, None, None))

    with staged.store._write() as db:
        drive = _Drive(db, staged.session)
        if db.execute(
                "SELECT 1 FROM head h JOIN stream s ON s.n = h.stream"
                " WHERE h.session = ? AND s.name = ?", (drive.n, source.name)).fetchone():
            raise ValueError("this file is kept already")
        indices = {part.index for part in _load(db, staged.session).parts}
        into = _Lines(db, drive, source)

        def keep(line: Line, row: dict | None) -> None:
            part = part_of(line) if part_of is not None else None
            if part is not None and (type(part) is not int or part not in indices):
                raise refused("parts", line.ord)
            if row is None:
                into.damage(line.ord, line.raw, line.ended)
            elif not into.row(line.ord, line.text, row, part):
                raise refused("pages", line.ord)

        number, size, damaged, torn, digest = 0, 0, 0, False, sha256()
        for number, line in enumerate(lines, 1):
            data = _bytes_of(line)
            row = None if data is None else survey_rows.object_of(data)
            # A whole object is raw only where the file ends inside its line.
            torn = data is not None and not line.ended
            if (data is None or line.ord != number or number > last or torn and number != last
                    or (row is None or torn) != (line.raw is not None)):
                raise refused("bytes", number)
            digest.update(data if torn else data + b"\n")
            size += len(data) + (not torn)
            damaged += line.raw is not None
            keep(line, None if torn else row)
        if number != last:
            raise refused("bytes", number + 1)
        if stamp and (size, digest.hexdigest(), damaged, torn) != (
                stamp.size, stamp.sha256, stamp.damaged, stamp.torn):
            raise KeepError(Difference("bytes", name, None, stamp.sha256, digest.hexdigest()))
        for number, text in enumerate(recovered, last + 1):
            row = survey_rows.object_of(text) if survey_rows.is_text(text) else None
            if (row is None or source not in _RECOVERABLE
                    or _bytes_of(Line(number, text)) is None):
                raise refused("recovery", number)
            keep(Line(number, text), row)
        if stamp is None and number == 0:
            raise ValueError("there is neither a file nor a recovered row")
        into.settle()
        db.execute("UPDATE session SET revision = revision + 1 WHERE n = ?", (drive.n,))


def mark(staged: Staged) -> Mark:
    """What the copy is now. Any later change to it gives another mark."""
    _in_use(staged)
    with staged.store._moment() as db:
        return _fingerprint(db, staged)


def _fingerprint(db: sqlite3.Connection, staged: Staged) -> Mark:
    """A digest of all that is kept of a drive. The numbers a database gives its own rows are left
    out, so a true copy in another store has the same one."""
    drive, digest = _Drive(db, staged.session).n, sha256()

    def add(table: str, rows: Iterable[tuple]) -> None:
        for row in rows:
            digest.update(b"%b %d " % (table.encode(), len(row)))
            for cell in row:
                data = cell if type(cell) is bytes else str(cell).encode("utf-8", "surrogateescape")
                # With type and length, no two rows run together alike.
                digest.update(b"%b %d:%b" % (type(cell).__name__.encode(), len(data), data))

    session = db.execute(f"SELECT {_SESSION} FROM session WHERE n = ?", (drive,)).fetchone()
    add("file", ((_json(asdict(file)),) for file in staged.files))
    add("session", [session])
    add("part", db.execute(
        f"SELECT {_PART}, held, held_counts FROM part WHERE session = ? ORDER BY idx", (drive,)))
    add("head", db.execute(
        "SELECT s.name, s.shape, h.last_ord FROM head h JOIN stream s ON s.n = h.stream"
        " WHERE h.session = ? ORDER BY s.name", (drive,)))
    known = db.execute("SELECT name, n FROM stream ORDER BY name").fetchall()
    for table, columns, order in (
            ("event", f"ord, part, key, {_PLACED}, body, heard", "ord"),
            ("damaged_line", "ord, raw, ended", "ord"),
            # A row of another drive is none that this one may point at.
            ("state", f"key, pos, {_PLACED}, body, ref IS NULL, (SELECT s.name || ' ' || e.ord"
                      " FROM event e JOIN stream s ON s.n = e.stream"
                      " WHERE e.id = ref AND e.session = state.session)", "key")):
        for name, stream in known:
            add(f"{table} {name}", db.execute(
                f"SELECT {columns} FROM {table} WHERE session = ? AND stream = ?"
                f" ORDER BY {order}", (drive, stream)))
    return Mark(session[-1], digest.hexdigest())


def _refuse_taken(db: sqlite3.Connection, id: str) -> None:
    """Only a folder that was never tried, or was refused, may be tried."""
    if db.execute(
            "SELECT 1 FROM session WHERE id = ?1 UNION ALL"
            " SELECT 1 FROM removal WHERE session = ?1 UNION ALL"
            " SELECT 1 FROM import_receipt WHERE session = ?1"
            " AND (state <> 'refused' OR folder <> session)", (id,)).fetchone():
        raise FileExistsError("the survey has or had a drive of this id")


def _keep_receipt(db: sqlite3.Connection, receipt: Receipt) -> None:
    files = _json(dict(inventory=[asdict(file) for file in receipt.files],
                       notes=[asdict(note) for note in receipt.notes]))
    differences = [asdict(one) for one in receipt.differences]
    db.execute("DELETE FROM import_receipt WHERE session = ? AND state = 'refused'",
               (receipt.session,))
    _insert(db, "import_receipt", _RECEIPT, [(
        receipt.session, receipt.folder, receipt.state, receipt.imported_at, None, files,
        _json(differences) if differences else None, receipt.revision)])


def admit_from(main: Survey, verified: Verified) -> DriveSession:
    """Make the compared copy a drive of the survey, with its receipt. Nothing is written where
    the copy is no longer the one that was compared."""
    _check_all((verified,), Verified)
    staged, before = verified.staged, verified.mark
    if staged.main is not main:
        raise ValueError("the copy was compared for another survey")
    receipt = _check_receipt(Receipt(
        staged.session, staged.session, "admitted", time.time(), None, staged.files, (),
        verified.notes, before.revision))
    with main._write() as db:
        _refuse_taken(db, staged.session)
        with staged.store._moment() as stage:
            whole = _fingerprint(stage, staged) == before and _copy(stage, db, staged)
        if not whole or _fingerprint(db, staged) != before:
            raise KeepError(Difference("untouched", "folder", None, before.sha256, None))
        drive = _load(db, staged.session)
        _keep_receipt(db, receipt)
    return drive


def _copy(stage: sqlite3.Connection, db: sqlite3.Connection, staged: Staged) -> bool:
    """Write the staged drive again under this database's own numbers, with all that repeats a
    line worked out from it again. False where the copy holds what a mark does not tell."""
    number = _Drive(stage, staged.session).n
    if stage.execute(
            "SELECT 1 FROM session WHERE n <> ? UNION ALL SELECT 1 FROM candidate UNION ALL"
            " SELECT 1 FROM part WHERE held = 1 UNION ALL SELECT 1 FROM removal UNION ALL"
            " SELECT 1 FROM import_receipt", (number,)).fetchone():
        return False
    heads = {name: (stream, last) for name, stream, last in stage.execute(
        "SELECT s.name, s.n, h.last_ord FROM head h JOIN stream s ON s.n = h.stream")}
    sources = [source for source in _sources().values() if source.name in heads]
    for source in sources:
        _refuse_unprotected(staged, source, heads[source.name][1])
    _insert(db, "session", _SESSION, stage.execute(f"SELECT {_SESSION} FROM session"))
    drive = _Drive(db, staged.session)
    _insert(db, "part", f"session, {_PART}", (
        (drive.n, *part) for part in stage.execute(f"SELECT {_PART} FROM part")))
    for source in sources:
        into = _Lines(db, drive, source)
        for place, (ord, part, text, raw, ended) in enumerate(stage.execute(
                "SELECT ord, part, body, NULL, 1 FROM event WHERE session = ?1 AND stream = ?2"
                " UNION ALL SELECT pos, NULL, body, NULL, 1 FROM state"
                " WHERE session = ?1 AND stream = ?2"
                " UNION ALL SELECT ord, NULL, NULL, raw, ended FROM damaged_line"
                " WHERE session = ?1 AND stream = ?2 ORDER BY 1",
                (number, heads[source.name][0])), 1):
            # The store itself lets an object and a damaged line share a number.
            if ord != place:
                return False
            row = survey_rows.object_of(text) if survey_rows.is_text(text) else None
            if raw is not None:
                into.damage(ord, raw, ended)
            elif row is None or not into.row(ord, text, row, part):
                return False
        into.settle()
    return True


def refuse(main: Survey, id: str, files: tuple[FileStamp, ...],
           differences: tuple[Difference, ...], *, notes: tuple[PartNote, ...] = ()) -> Receipt:
    """Record why a folder stays where it is, in place of what an earlier try found."""
    receipt = _check_receipt(Receipt(
        id, id, "refused", time.time(), None, files, differences, notes, None))
    with main._write() as db:
        _refuse_taken(db, id)
        _keep_receipt(db, receipt)
    return receipt


def receipt_ids(store: Survey) -> tuple[str, ...]:
    with store._moment() as db:
        return tuple(id for id, in db.execute(
            "SELECT session FROM import_receipt ORDER BY session"))


def receipt(store: Survey, id: str) -> Receipt | None:
    """What came of a folder, or None where it was never tried."""
    _check_all((id,), str)
    with store._moment() as db:
        row = db.execute(
            f"SELECT {_RECEIPT} FROM import_receipt WHERE session = ?", (id,)).fetchone()
    if row is None:
        return None
    *first, files, differences, revision = row
    try:
        kept, found = json.loads(files), json.loads("[]" if differences is None else differences)
        return _check_receipt(Receipt(
            *first,
            tuple(FileStamp(**{**file, "identity": tuple(file["identity"])})
                  for file in kept["inventory"]),
            # Joined to a list, because an object would pass for an empty one.
            tuple(Difference(**one) for one in [] + found),
            tuple(PartNote(**note) for note in [] + kept["notes"]), revision))
    except (KeyError, TypeError, ValueError, RecursionError):
        # The parser's own words would quote the receipt.
        raise OSError("A receipt in the survey database cannot be read.") from None
