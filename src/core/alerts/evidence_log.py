"""Local alert evidence and redacted interchange."""

import json
import shutil
import stat
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from threading import Lock
from typing import Protocol

from src.core.alerts.classify import own_label
from src.core.field.alert import Alert
from src.core.field.codec import csv_field
from src.core.field.files import LineBuffer, append_private_lines
from src.core.field.lines import Line
from src.core.field.streams import EVIDENCE
from src.core.field.survey_rows import object_of
from src.core.field.surveydb import Survey, SurveyReadOnly

_MAX_LINE = 65536
# The longest line that is read whole, with its line end.
_WHOLE = _MAX_LINE + 2
_PIECE = 65536
_MARK = 1024
_ENTRY_END = b'"session_id":null}\n'
CSV_COLUMNS = ("time_utc", "category", "label", "confidence", "transport", "key", "name",
               "vendor", "rssi_peak", "count", "first_seen", "last_seen", "evidence", "state",
               "lat", "lon")
CSV_HEAD = ",".join(CSV_COLUMNS)


def free_bytes(folder: Path) -> int:
    """The free space where *folder* is or would be made."""
    probe = Path(folder)
    while probe != probe.parent and not probe.exists():
        probe = probe.parent
    return shutil.disk_usage(probe).free


class EvidenceNotPrivate(PermissionError):
    """Other accounts may open the database's folder. The text is the sentence a page shows."""

    def __init__(self):
        super().__init__("Alert evidence cannot be saved or read until the drive folder is open to "
                         "your account only: fix its permissions, then restart Cyber Controller.")


class DriveEvidence(Protocol):
    """What a drive's evidence answers, whichever home holds the drive."""

    saved: int
    dropped: int
    errors: int
    last_error: str

    def append(self, alert: Alert) -> bool: ...

    def lines(self) -> Iterator[Line]:
        """The kept lines exactly, damaged ones included. Of one that is ``too_long`` only the
        start is given."""


def too_long(line: Line) -> bool:
    return line.raw is not None and len(line.raw) > _WHOLE


def _bounded(line: Line) -> Line:
    data = line.raw if line.text is None else line.text.encode()
    if len(data) + line.ended <= _WHOLE:
        return line
    return Line(line.ord, None, (data + b"\n")[:_WHOLE + 1], False)


class _CountedLog:
    """Keeps a row or counts why it did not."""

    def __init__(self, folder: Path):
        self._folder = folder
        self.errors = 0
        self.dropped = 0
        self.saved = 0
        self.last_error = ""

    def append(self, alert: Alert) -> bool:
        written = self._write(alert.to_json())
        self.saved += written
        return written

    def _write(self, row: dict) -> bool:
        try:
            self._ready()
            if free_bytes(self._folder) < 32 * 1024 * 1024:
                self.dropped += 1
                return False
            line = json.dumps(row, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            if len(line) > _MAX_LINE:
                raise ValueError("evidence line too large")
            self._keep(row, line)
            return True
        except (OSError, SurveyReadOnly, TypeError, ValueError) as error:
            self.errors += 1
            # The text of an OSError names the file, and its strerror does not.
            named = isinstance(error, OSError) and not isinstance(error, EvidenceNotPrivate)
            words = error.strerror if named else str(error)
            self.last_error = words or "The log could not be written."
            return False

    def _ready(self) -> None:
        """Raises where no row could be kept, however much room there is."""

    def _keep(self, row: dict, line: str) -> None:
        raise NotImplementedError


class DatabaseEvidence(_CountedLog):
    """The evidence of a drive that the survey database holds."""

    def __init__(self, database: Survey, session_id: str):
        super().__init__(database.folder)
        self._database = database
        self._session = session_id

    def _ready(self) -> None:
        if not self._database.opened.private:
            raise EvidenceNotPrivate

    def _keep(self, row: dict, line: str) -> None:
        if not self._database.append(self._session, EVIDENCE, [row]):
            raise ValueError("The database could not hold the row.")

    def lines(self) -> Iterator[Line]:
        self._ready()
        return map(_bounded, self._database.lines(self._session, EVIDENCE))


# Windows refuses the writer while a reader has the file open, and the other way round. The app's
# own threads take turns, so that neither costs the other a row.
_turn = Lock()


class EvidenceLog(_CountedLog):
    def __init__(self, path: Path):
        self.path = Path(path)
        super().__init__(self.path.parent)

    def _size(self) -> int:
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return 0
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("expected a private evidence file")
        return info.st_size

    def _piece(self, offset: int, length: int) -> bytes:
        # The file is not held open while a reader pauses between rows.
        with _turn, self.path.open("rb") as stream:
            stream.seek(offset)
            return stream.read(length)

    def lines(self) -> Iterator[Line]:
        with _turn:
            size = self._size()
        number, rest = 0, b""
        for offset in range(0, size, _PIECE):
            *whole, rest = (rest + self._piece(offset, min(_PIECE, size - offset))).split(b"\n")
            for number, data in enumerate(whole, number + 1):
                text = None if object_of(data) is None else data.decode()
                yield _bounded(Line(number, text, data if text is None else None))
            # A line that is too long is not gathered any further.
            rest = rest[:_WHOLE + 1]
        if rest:
            yield _bounded(Line(number + 1, None, rest, False))

    def entries(self) -> Iterator[Alert]:
        """Read complete records in append order, including after an interrupted write."""
        size = self._size()
        lines = LineBuffer(_MAX_LINE)
        for offset in range(0, size, _PIECE):
            for line in lines.feed(self._piece(offset, min(_PIECE, size - offset))):
                try:
                    yield Alert.from_json(json.loads(line))
                except (ValueError, RecursionError):
                    continue

    def _back(self, end: int | None) -> Iterator[tuple[int, bytes]]:
        """Each whole line before *end*, the last one first, with the offset it starts at."""
        at = self._size() if end is None else end
        rest = None  # the end of a line whose start is not read yet, None before any line end
        skipping = False
        while at:
            length = min(_PIECE, at)
            at -= length
            piece = self._piece(at, length)
            cut = len(piece)
            while True:
                newline = piece.rfind(b"\n", 0, cut)
                part = piece[newline + 1:cut]
                if rest is not None and len(part) + len(rest) > _MAX_LINE + 1:
                    skipping, rest = True, b""
                if newline == -1:
                    if rest is not None and not skipping:
                        rest = part + rest
                    break
                if rest is not None and not skipping:
                    yield at + newline + 1, part + rest
                rest, skipping, cut = b"", False, newline
        if rest is not None and not skipping:
            yield 0, rest

    def tail(self, end: int | None, rows: int) -> tuple[list[Alert], int | None]:
        """Up to *rows* entries before the byte offset *end*, newest first, and the offset the
        older ones end at, or None when there are none. The file only grows, so an offset stays
        true and no entry is given twice or missed when lines arrive between two calls."""
        found: list[Alert] = []
        oldest = None
        for start, line in self._back(end):
            try:
                alert = Alert.from_json(json.loads(line))
            except (ValueError, RecursionError):
                continue
            if len(found) == rows:
                return found, oldest
            found.append(alert)
            oldest = start
        return found, None

    def count(self, end: int | None = None) -> int:
        """How many entries stand before *end* in a log whose entries name no drive session.
        Every such entry ends alike, which a mark or a torn line does not."""
        size = self._size() if end is None else end
        total = 0
        kept = b""
        for offset in range(0, size, _PIECE):
            data = kept + self._piece(offset, min(_PIECE, size - offset))
            total += data.count(_ENTRY_END)
            kept = data[-(len(_ENTRY_END) - 1):]
        return total

    def line_starts(self, offset: int) -> bool:
        """Whether a line starts at *offset*, for an offset that came back from a page."""
        if not 0 < offset <= self._size():
            return False
        return self._piece(offset - 1, 1) == b"\n"

    def marks(self) -> tuple[dict | None, dict | None]:
        """The marks of a survey's start and end, each None when it was not written."""
        size = self._size()
        if not size:
            return None, None
        # A mark is short, so a longer line at either end is an entry.
        first = self._piece(0, min(_MARK, size)).split(b"\n", 1)
        last = self._piece(max(0, size - _MARK), _MARK).split(b"\n")
        whole = len(last) > 1 and not last[-1]
        return (_mark(first[0] if len(first) == 2 else b"", "start"),
                _mark(last[-2] if whole else b"", "end"))

    def mark(self, name: str, **facts) -> bool:
        """Write a line that is no alert, so that `entries` passes over it."""
        return self._write({"mark": name, **facts})

    def _keep(self, row: dict, line: str) -> None:
        size = self._size()
        if size and self._piece(size - 1, 1) != b"\n":
            line = "\n" + line
        with _turn:
            append_private_lines(self.path, [line])


def _mark(line: bytes, name: str) -> dict | None:
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return row if isinstance(row, dict) and row.get("mark") == name else None


def redacted(alert: Alert) -> Alert:
    """What is kept, saved or shown of an alert when addresses were not asked for."""
    return replace(alert, key="redacted", label=own_label(alert), name="", sources=(), receiver=None,
                   evidence=("redacted",), vendor="")


def read_jsonl(text: str) -> list[Alert]:
    if len(text) > 32 * 1024 * 1024:
        raise ValueError("evidence file too large")
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if len(line) > _MAX_LINE:
            raise ValueError("evidence line too large")
        rows.append(Alert.from_json(json.loads(line)))
    return rows


def export_line(alert: Alert, *, csv: bool = False, addresses: bool = False) -> str:
    """One entry of a saved file, without its line end."""
    row = (alert if addresses else redacted(alert)).to_json()
    if not csv:
        return json.dumps(row, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    row.update(row["receiver"] or {"lat": "", "lon": ""}, evidence=" | ".join(row["evidence"]))
    # The guard against formulas would turn a negative number into text.
    return ",".join(str(cell) if isinstance(cell, (int, float)) else csv_field(cell)
                    for cell in map(row.get, CSV_COLUMNS))


def export_redacted(rows: list[Alert], keep_addresses: bool = False) -> str:
    return "".join(export_line(alert, addresses=keep_addresses) + "\n" for alert in rows)
