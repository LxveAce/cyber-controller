"""The activity log: what was done with the app, one record to a line, in a chain of hashes.

Honest guarantee: the chain detects ACCIDENTAL corruption, truncation, and reordering, plus a
naive partial edit that doesn't recompute the downstream hashes. It is NOT tamper-proof against a
determined LOCAL writer — the chain is an UNKEYED, public SHA-256 over public content, so anyone
who can edit the file can recompute every following entry_hash and forge a fully-consistent chain.
Real tamper-EVIDENCE would need a keyed HMAC (a secret the writer can't read) plus an off-box
anchor of the head hash; that redesign is owner-gated (SEC-C1). So a passing verify_integrity()
means "not corrupted/truncated", not "authentic".

Nothing of the file is kept in memory. A record is appended under a lock that other processes
share, after the last hash has been read from the end of the file. So the app, a gate command in
a terminal and the gate itself, which decides before the app is built, all write one chain.

The file has a limit. At ``MAX_BYTES`` it is set aside as ``<name>.1.jsonl`` and a new one is
started, whose first record continues the chain from the last hash of the file before it. Once
``KEPT_FILES`` old files are there and the file is at its limit, the log is full: no file is
deleted, and nothing more is written. What is not written is counted in ``<name>.unwritten``,
and the action it would have recorded goes ahead. When that file cannot be written, the count is
kept in memory for the run. The first record written once there is room
again comes after one that says how many were not written, and between which times. A count is
given a mark when it begins, and the record that says it carries the mark, so that a count
whose record a run wrote before it ended, or whose file the system did not let go, is not said
again, and a count another process began since is told apart from it. Room comes
back when a person deletes the oldest older file (:meth:`AuditTrail.delete_oldest`) or clears
the log. A record whose way the system refuses, as it refuses a file that another program
holds, is counted the same way (:attr:`AuditTrail.refusal`).

A refusal that a client with no session can cause is recorded through :meth:`record_repeat`: the
first at once, and the ones that follow within a minute as a count. A flood costs a line a minute.

Versions before this one recorded a command as it was typed, password and all, and a file they
wrote is continued, not rewritten. ``<name>.since`` holds the time this version first opened the
trail, so :meth:`AuditTrail.holds_older_records` can say whether such records are still kept.
"""

from __future__ import annotations

import errno
import glob
import hashlib
import json
import logging
import os
import secrets
import sys
import threading
import time
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator, TypedDict

from src.security.file_lock import advisory_lock

log = logging.getLogger(__name__)

_GENESIS_HASH = "0" * 64  # Seed hash for the first entry
MAX_BYTES = 4 * 1024 * 1024
KEPT_FILES = 3
REPEAT_SECONDS = 60.0
#: The first record of a file that continues the chain of the file before it.
CONTINUED = "log_continued"
RESTARTED = "log_chain_restarted"
CLEARED = "log_cleared"
#: The record of a clear the system stopped part way, with how many records went before.
CLEARED_IN_PART = "log_cleared_in_part"
#: The record that says how many records a full log did not write, once it has room again.
UNWRITTEN = "log_not_written"
#: Why a record is not written while the current file ends in a line that is no record and
#: every older file place is taken: it stays so until a person makes room.
NO_PLACE = ("No older file place remains to set aside the activity log's current file, whose "
            "last line is no record. Nothing more is written to the log until its oldest older "
            "file is deleted or it is cleared with Clear on the activity card")
_TAIL_BYTES = 64 * 1024
_MAX_TEXT = 2000        # a recorded text is cut at this length: a record is a line, not a store
_MAX_REPEAT_KEYS = 256  # more sources than this share one count for each action
_MEMORY_ENTRIES = 5000  # a trail with no file keeps this many, and counts the rest


def _copies_of(path: Path) -> list[Path]:
    """The temporary copies of *path* that writes of it made and left: the system kept them, or
    the run ended."""
    return sorted(path.parent.glob(glob.escape(path.name) + ".tmp.*"))


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write *data* to *path* atomically (temp sibling -> fsync -> os.replace), so a crash mid-write
    can never truncate/lose the durable chain (the discipline the sibling secret files use). O_CREAT
    0o600 keeps the temp owner-only; it is removed on any failure, and the existing file is left
    untouched until the atomic replace. Copies that earlier writes left are removed first, as far
    as the system lets them go: a copy of the log holds its records. It is called under the lock
    that other processes share, so no copy is one being written."""
    for left in _copies_of(path):
        try:
            left.unlink()
        except OSError:
            log.warning("A copy that an earlier write left could not be removed: %s", left.name)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0),
                     0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@dataclass
class AuditEntry:
    """A single audit-trail record.

    Attributes:
        timestamp: ISO-8601 UTC timestamp.
        action: Action category (e.g. 'flash', 'connect', 'mission_start').
        details: Arbitrary payload dict.
        prev_hash: SHA-256 hex digest of the previous entry.
        entry_hash: SHA-256 hex digest of this entry (computed at creation).
    """

    timestamp: str
    action: str
    details: dict[str, Any]
    prev_hash: str
    entry_hash: str = ""

    def __post_init__(self) -> None:
        if not self.entry_hash:
            self.entry_hash = self._compute_hash()

    def _compute_hash(self) -> str:
        """SHA-256 over the canonical content of this entry."""
        canonical = json.dumps(
            {
                "timestamp": self.timestamp,
                "action": self.action,
                "details": self.details,
                "prev_hash": self.prev_hash,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def verify(self) -> bool:
        """Return True if the stored hash matches a fresh computation."""
        return self.entry_hash == self._compute_hash()


@dataclass(frozen=True)
class Unread:
    """A whole line of JSON that is no record this version can read, as a record a later version
    wrote with a field this one does not know. It is kept as it is, and it is a link of the
    chain as every record is, by the two hashes it carries as text: ``prev_hash``, the hash of
    the record before it, and ``entry_hash``, which the record after it continues from.
    ``checked`` says whether ``entry_hash`` is the hash this version computes over the fields it
    hashes. Where it is not, or a field is missing, a later way of hashing cannot be told from a
    change, and the record could not be checked."""

    action: Any
    prev_hash: str
    entry_hash: str
    checked: bool


def _json(line: bytes) -> Any:
    """What the JSON on a line of the log holds.

    Raises:
        ValueError: the line is not JSON, or is nested deeper than the parser goes, which it
            says with RecursionError. Bytes that are not text say UnicodeDecodeError, which is a
            ValueError.
    """
    try:
        return json.loads(line)
    except RecursionError:
        raise ValueError("a line nested too deep") from None


def _read(line: bytes) -> AuditEntry | Unread:
    """The record on this line, or what the records around it need of a record this version
    cannot read.

    Raises:
        ValueError: the line is no record of any version: it is not JSON, or it does not carry
            both hashes as nonempty text. Such a final line is kept, and the next append starts
            a named segment in a new file. The full chain check still reports the broken line.
    """
    row = _json(line)
    if (type(row) is not dict or type(row.get("prev_hash")) is not str
            or not row["prev_hash"] or type(row.get("entry_hash")) is not str
            or not row["entry_hash"]):
        raise ValueError("a line that is no record")
    try:
        return AuditEntry(**row)
    except TypeError:
        pass
    try:
        hashed = AuditEntry(row["timestamp"], row["action"], row["details"], row["prev_hash"])
    except KeyError:
        hashed = None
    return Unread(row.get("action"), row["prev_hash"], row["entry_hash"],
                  hashed is not None and hashed.entry_hash == row["entry_hash"])


def _last_object_begins(line: bytes) -> int:
    """Where the object that *line* ends in begins, or -1 when it ends in none. Read from the
    end in one pass, with the strings of the object left out, so that no start has to be tried
    to find it: a line of ``{`` is not read once for each."""
    end = len(line.rstrip(b" \t\r\n"))
    if not end or line[end - 1] != ord("}"):
        return -1
    depth, in_string, at = 0, False, end
    while at:
        at -= 1
        byte = line[at]
        if byte == ord('"'):
            before = at
            while before and line[before - 1] == ord("\\"):
                before -= 1
            in_string ^= (at - before) % 2 == 0
        elif in_string:
            continue
        elif byte in b"}]":
            depth += 1
        elif byte in b"{[":
            depth -= 1
            if not depth:
                return at if byte == ord("{") else -1
    return -1


def _closed_container(line: bytes) -> bool:
    """Conservatively keep a balanced container too deep for the JSON decoder."""
    data = line.strip()
    if not data or data[0] not in (ord("["), ord("{")):
        return False
    stack: list[int] = []
    quoted = escaped = False
    for char in data:
        if quoted:
            if escaped:
                escaped = False
            elif char == ord("\\"):
                escaped = True
            elif char == ord('"'):
                quoted = False
        elif char == ord('"'):
            quoted = True
        elif char == ord("["):
            stack.append(ord("]"))
        elif char == ord("{"):
            stack.append(ord("}"))
        elif char in (ord("]"), ord("}")):
            if not stack or stack.pop() != char:
                return False
        elif not stack and char not in b" \t\r\n":
            return False
    return not stack and not quoted and data[-1] in (ord("]"), ord("}"))


def _holds_a_whole(line: bytes) -> bool:
    """Whether *line* is whole JSON, or ends in a whole object that a write ran on to the start
    of a record a crash tore. What a crash leaves of a record is neither: a record is an object,
    and a cut takes off its end. It is read twice at most: whole, and from the start of the
    object it ends in."""
    for at in sorted({0, _last_object_begins(line)} - {-1}):
        try:
            _json(line[at:])
            return True
        except ValueError as unreadable:
            if str(unreadable) == "a line nested too deep" and _closed_container(line[at:]):
                return True
    return False


def _padding(data: bytes) -> slice | None:
    """Where the last run of NUL bytes in *data* lies when it follows a whole record on its line
    (:func:`_holds_a_whole`): what a file system leaves where a power cut came before the last
    bytes of a record were on the disk. None when there is none, or it follows anything else.
    Whatever follows the run is no padding."""
    end = data.rfind(b"\0") + 1
    if not end:
        return None
    start = end - 1
    while start and data[start - 1] == 0:
        start -= 1
    line = data.rfind(b"\n", 0, start) + 1
    return slice(start, end) if _holds_a_whole(data[line:start]) else None


def _tally(lines) -> tuple[int, int]:
    """How many of *lines* are records this version cannot read, and how many of those it could
    not check."""
    unread = unchecked = 0
    for line in lines:
        try:
            read = _read(line)
        except ValueError:
            continue
        if type(read) is Unread:
            unread, unchecked = unread + 1, unchecked + (not read.checked)
    return unread, unchecked


def _entry(line: bytes) -> AuditEntry:
    """The record on this line.

    Raises:
        ValueError: the line is no record this version can read.
    """
    read = _read(line)
    if type(read) is Unread:
        raise ValueError("a record this version cannot read")
    return read


def _fit(details: dict[str, Any]) -> dict[str, Any]:
    """*details* as a record holds them: a long text cut, and a value JSON cannot hold left out
    and named in ``left_out``, so that the record is written all the same."""
    fitted, left_out = {}, []
    for name, value in details.items():
        try:
            json.dumps(value, sort_keys=True)
        except (TypeError, ValueError):
            left_out.append(name)
            continue
        fitted[name] = (value[:_MAX_TEXT] + " [cut]" if type(value) is str
                        and len(value) > _MAX_TEXT else value)
    return {**fitted, "left_out": left_out} if left_out else fitted


#: What a full log counted and did not write: how many records, the times of the first and of
#: the last of them, and the mark the count was given when it began. It is also the details of
#: the record that says so once there is room, which carries the mark, so that a count whose
#: record stands in the log is known by it. Records and times are None in a count that is not
#: known, and the mark is None in a count an older version kept.
NotWritten = TypedDict("NotWritten", {"records": int | None, "from": str | None,
                                      "to": str | None, "mark": str | None})
#: The count when an earlier count could not be read: records were not written, and how many is
#: not known. One more record not written leaves it so.
UNKNOWN: NotWritten = {"records": None, "from": None, "to": None, "mark": None}


def _count_in(data: bytes) -> NotWritten | None:
    """The count kept in *data*, or None when it holds none."""
    try:
        counted = _json(data)
    except ValueError:
        return None
    if type(counted) is not dict:
        return None
    records, mark = counted.get("records", 0), counted.get("mark")
    if mark is not None and type(mark) is not str:
        return None
    if records is None and counted.get("from") is None and counted.get("to") is None:
        return {**UNKNOWN, "mark": mark}
    if (type(records) is not int or records < 1 or type(counted.get("from")) is not str
            or type(counted.get("to")) is not str):
        return None
    return {"records": records, "from": counted["from"], "to": counted["to"], "mark": mark}


def _one_more(counted: NotWritten | None, at: str) -> NotWritten:
    """The count with one more record, not written at *at*. A count begins with a mark of its
    own, and one an older version kept is given one."""
    if counted is None:
        return {"records": 1, "from": at, "to": at, "mark": secrets.token_hex(8)}
    mark = counted["mark"] or secrets.token_hex(8)
    if counted["records"] is None:
        return {**UNKNOWN, "mark": mark}
    return {"records": counted["records"] + 1, "from": counted["from"], "to": at, "mark": mark}


def _together(disk: NotWritten | None, pending: NotWritten | None) -> NotWritten | None:
    """The shared count and this process's count that has not reached its file."""
    if disk is None or pending is None:
        return disk or pending
    mark = disk["mark"] or pending["mark"]
    if disk["records"] is None or pending["records"] is None:
        return {**UNKNOWN, "mark": mark}
    return {"records": disk["records"] + pending["records"],
            "from": min(disk["from"], pending["from"]),
            "to": max(disk["to"], pending["to"]), "mark": mark}


def _says(line: bytes, mark: str) -> bool:
    """Whether *line* is the record of the count *mark*."""
    if mark.encode("utf-8") not in line:
        return False
    try:
        entry = _entry(line)
    except ValueError:
        return False
    return (entry.action == UNWRITTEN and type(entry.details) is dict
            and entry.details.get("mark") == mark)


#: What the system gives when it refuses a call because another program holds the file: on
#: Windows its own numbers for a sharing and for a lock violation, elsewhere the errno a sharing
#: violation becomes. An open, a read or a write on Windows goes through the C runtime, which
#: gives no number of Windows's: what it refuses is not known to be held.
_HELD_ON_WINDOWS = (32, 33)


def _a_hold(refused: OSError) -> bool:
    """Whether the system refused because another program holds the file."""
    if sys.platform == "win32":
        return refused.winerror in _HELD_ON_WINDOWS
    return refused.errno == errno.EBUSY


@dataclass(frozen=True)
class Refusal:
    """Why the last record the log tried was not written: whether another program held a file
    of the log, and what was said, by the system or, when *ours*, by the app itself."""

    held: bool
    said: str
    ours: bool = False


class OwnRefusal(OSError):
    """The app refuses a record, not the system. Its text is the app's own."""


class NoPlace(OwnRefusal):
    """No older file place remains to set aside a current file whose last line is no record."""


#: A file of the log: its name, its size, the times of its first and of its last record, and the
#: hash of its first record, which names the file a person saw when they ask for its delete. Each
#: is None when it holds no record.
LogFile = TypedDict("LogFile", {"name": str, "bytes": int, "from": str | None, "to": str | None,
                                "first": str | None})


def _first_record(lines) -> AuditEntry | None:
    """The first record among *lines*."""
    for line in lines:
        try:
            return _entry(line)
        except ValueError:
            continue
    return None


class NoSuchFile(LookupError):
    """No file of the activity log has the name that was given."""


class TheCurrentFile(ValueError):
    """The file the activity log is writing now is removed only by a clear."""


class NotTheOldest(ValueError):
    """Only the oldest older file of the activity log is deleted by itself. *oldest* names it."""

    def __init__(self, oldest: str) -> None:
        super().__init__(oldest)
        self.oldest = oldest


class NoLongerTheOldest(ValueError):
    """The oldest file begins with another record than the one the person saw: that file was
    deleted, and the next one took its name."""


class NotCleared(Exception):
    """The log was not cleared and nothing of it was removed: the system did not let its count of
    what a full log did not write go. The text is what the system said."""


class NotRecorded(Exception):
    """The log was cleared only in part, and the record that says so could not be written. The
    text is what the system said when it kept a file of the log."""


class LogBusy(Exception):
    """Another program holds the shared lock, so no destructive action began."""


@dataclass(frozen=True)
class ChangeOutcome:
    """How many records went, and whether the action's own record reached the log."""

    removed: int
    recorded: str
    lines: int | None = None


def _lines_from_the_end(path: Path) -> Iterator[bytes]:
    """The lines of the file that are not empty, last first, read in pieces from its end. A long
    file is not read whole for its last line or its last page."""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        at, rest = fh.tell(), b""
        while at > 0:
            step = min(_TAIL_BYTES, at)
            at -= step
            fh.seek(at)
            # The first piece of what was read began before this point, or is the file's first.
            rest, *whole = (fh.read(step) + rest).split(b"\n")
            for line in reversed(whole):
                if line.strip():
                    yield line
        if rest.strip():
            yield rest


class AuditTrail:
    """Append-only (by API), hash-chained activity log.

    Every entry includes the SHA-256 of the previous entry, forming an integrity chain. A broken
    link (via :meth:`verify_integrity`) reliably flags ACCIDENTAL corruption, truncation,
    reordering, or a naive edit that didn't recompute the downstream hashes. It does NOT prove
    authenticity: the chain is UNKEYED, so a local writer with the code can edit an entry and
    recompute every subsequent entry_hash into a consistent chain (see the module docstring — a
    keyed HMAC + off-box anchor is the owner-gated fix). A passing verify_integrity() means "not
    accidentally corrupted/truncated", not "not tampered with".

    With ``persist_path`` every :meth:`record` is appended to an owner-only JSONL file and flushed
    as it happens, so the records are not lost on a crash. Without it the trail is a short list in
    memory, for a tool or a test that wants no file. A failure to write is logged, never raised:
    recording must never break the app.
    """

    def __init__(self, persist_path: str | Path | None = None, *, max_bytes: int = MAX_BYTES,
                 kept_files: int = KEPT_FILES) -> None:
        # One trail is shared by the threads of the web app, so an append is one step under this
        # lock, inside the lock that other processes share.
        self._lock = threading.RLock()
        self._persist_path: Path | None = Path(persist_path) if persist_path else None
        self._max_bytes, self._kept_files = max_bytes, kept_files
        self._memory: list[AuditEntry] = []
        # The count of a trail in memory, or this process's part when its count file refused it.
        self._unwritten: NotWritten | None = None
        self._not_on_disk: str | None = None     # what the system said when it could not
        # What the count's file held when its count was written to the log and the system did
        # not let the file go: while it holds that, it is not written again.
        self._said: NotWritten | None = None
        # A count's mark that no record carried while the current file had this id and size.
        self._unsaid: tuple[str, int, int] | None = None
        self._refusal: Refusal | None = None
        self._unconfirmed: str | None = None
        self._last_recorded = "not_written"
        # By the name of each file: its id, size and time when it was read, and how many records
        # this version cannot read, and could not check, it held then.
        self._tallied: dict[str, tuple[tuple[int, int, int], int, int]] = {}
        self._repeats: dict[tuple[str, str], list] = {}
        if self._persist_path is not None:
            self._init_persistence()

    # ── the files ────────────────────────────────────────────────────

    @staticmethod
    def _harden_perms(path: Path) -> None:
        """POSIX 0600 for the owner-only promise (a no-op on Windows, where the ACL does it).

        Without it the file, which holds sign-in names and every recorded command, is made
        world-readable under the usual umask and any second local account can read it."""
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass  # best-effort on platforms without POSIX perms (Windows)

    def _older(self, number: int) -> Path:
        path = self._persist_path
        assert path is not None
        return path.with_name(f"{path.stem}.{number}{path.suffix}")

    @property
    def path(self) -> Path | None:
        """The file records are appended to. None for a trail that is kept in memory."""
        return self._persist_path

    @property
    def limit_bytes(self) -> int:
        """The most the trail's files take on disk, give or take a record."""
        return self._max_bytes * (self._kept_files + 1)

    def _since_path(self) -> Path:
        assert self._persist_path is not None
        return self._persist_path.with_name(self._persist_path.name + ".since")

    def holds_older_records(self) -> bool:
        """Whether the oldest kept record was written before this version first opened the
        trail. Such a record may hold a password that was typed in a command. False when that
        cannot be told."""
        if self._persist_path is None:
            return False
        try:
            since = datetime.fromisoformat(self._since_path().read_text(encoding="utf-8").strip())
            with self._lock:
                lines = self._lines()
                first = next(lines, None)
                lines.close()   # the file is not left open: it may be set aside next
            return first is not None and datetime.fromisoformat(_entry(first).timestamp) < since
        except (OSError, ValueError, TypeError):
            return False

    def files(self) -> list[Path]:
        """The trail's files that exist, oldest first."""
        if self._persist_path is None:
            return []
        older = [self._older(number) for number in range(self._kept_files, 0, -1)]
        return [path for path in (*older, self._persist_path) if path.exists()]

    def copies(self) -> list[str]:
        """The names of the temporary copies of the current file that a mend left, which hold
        the log's records. The next mend and a clear remove them, as far as the system lets
        them go."""
        if self._persist_path is None:
            return []
        return [copy.name for copy in _copies_of(self._persist_path)]

    def size(self) -> int:
        """Bytes on disk, over all the files."""
        total = 0
        for path in self.files():
            try:
                total += path.stat().st_size
            except OSError:
                pass
        return total

    def _locked(self):
        assert self._persist_path is not None
        return advisory_lock(self._persist_path.with_name(self._persist_path.name + ".lock"))

    def _init_persistence(self) -> None:
        """Make the file if it is not there, owner-only, and give a last record its lost line end
        under the lock that other processes share (:meth:`_mend_torn_tail`). Without that lock
        the file is left as it is, for the first record to look at (:meth:`_end_the_last_line`).
        The file is not read: a long trail must not make the start slow."""
        path = self._persist_path
        assert path is not None
        try:
            from src.security.win_acl import restrict_to_current_user, secure_dir

            secure_dir(path.parent)
            with self._lock, self._locked() as held:
                since = self._since_path()
                if not since.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    since.write_text(self._now(), encoding="utf-8")
                if not path.exists():
                    path.touch()
                elif held:
                    self._mend_torn_tail(path)
            self._harden_perms(path)        # POSIX 0600 (also fixes a legacy 0644 file)
            restrict_to_current_user(path)  # Windows owner-only NTFS ACL
        except Exception:
            # Never let a persistence problem prevent the app from running.
            log.exception("Audit persistence init failed for %s; continuing in-memory only", path)
            self._persist_path = None

    def _mend_torn_tail(self, path: Path) -> None:
        """Take off the NUL bytes that follow a whole record (:func:`_padding`), and give a last
        line that holds a whole record (:func:`_holds_a_whole`) back its line end when that alone
        was lost. No other byte is taken off: a blank or a line end after the NUL bytes stays. A
        last line that holds no whole record, as what a crash leaves of an append, text, or NUL
        bytes alone, is kept byte for byte, and the next record sets the file aside as it is and
        names the break (:meth:`_append`).

        It runs at the start and before every record, so one read of the file's last piece is
        all it costs when that piece ends in a line end and holds no NUL byte, as every record
        leaves it. Otherwise the file is read whole, and a mend is written atomically (temp ->
        fsync -> replace), never in place: a second crash in the middle of the mending must not
        cost the records before it."""
        with open(path, "rb") as fh:
            fh.seek(max(0, fh.seek(0, os.SEEK_END) - _TAIL_BYTES))
            end = fh.read()
        if end.endswith(b"\n") and b"\0" not in end:
            return
        data = path.read_bytes()
        nuls = _padding(data)
        kept = data if nuls is None else data[:nuls.start] + data[nuls.stop:]
        cut = kept.rfind(b"\n") + 1
        if cut < len(kept) and _holds_a_whole(kept[cut:]):
            kept += b"\n"
        if kept == data:
            return
        if nuls is not None:
            log.warning("%d NUL bytes after the last record of %s were taken off",
                        nuls.stop - nuls.start, path.name)
        _atomic_write_bytes(path, kept)
        self._harden_perms(path)  # re-assert 0600 after rewriting the chain

    def _end_the_last_line(self, held: bool) -> None:
        """Before a record is appended, mend the current file as a start does
        (:meth:`_mend_torn_tail`): take off the NUL bytes after a whole record, which a power
        cut can leave while the log is open too, and give a record that lost only its line end
        that back, so that no record is joined to it. A last line that is no record is left as
        it is: the next record names a restart in a new file (:meth:`_append`). The mend runs
        only under the lock that other processes share (*held*): between its read and its
        replace, a record another process appended would be lost. Without it the file is not
        rewritten: a line end is appended after a record that lost it alone, and after a line
        that is no record nothing is written, so the next record is counted until the lock is
        taken."""
        path = self._persist_path
        assert path is not None
        if not (path.exists() and path.stat().st_size):
            return
        if held:
            self._mend_torn_tail(path)
            return
        with open(path, "rb") as fh:
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) == b"\n":
                return
        with closing(_lines_from_the_end(path)) as lines:
            last = next(lines, None)
        if last is None:
            return
        try:
            _read(last)
        except ValueError:
            return
        with open(path, "ab") as fh:
            fh.write(b"\n")

    def _head(self) -> tuple[str | None, bool]:
        """The hash the next record continues from: the last record's, in this file or in the
        one set aside before it, and whether it is that one's. The next record is then the first
        of this file. A last record this version cannot read is the last record all the same
        (:class:`Unread`). None says the last line is no record, whatever it holds; the caller
        must name a restart before another record is written. A file the system does not let be
        read raises: the next record must not continue the chain from another one."""
        assert self._persist_path is not None
        for path in (self._persist_path, self._older(1)):
            try:
                line = next(_lines_from_the_end(path), None) if path.exists() else None
                if line is not None:
                    return _read(line).entry_hash, path != self._persist_path
            except ValueError:
                log.warning("The last record of %s could not be read", path)
                return None, path != self._persist_path
        return _GENESIS_HASH, False

    def _continue(self, last: str) -> str:
        """Write the first record of the current file, which says that the log goes on from
        the file before it, whose last record is *last*. Gives its hash."""
        entry = AuditEntry(self._now(), CONTINUED, {"file_before": self._older(1).name}, last)
        self._write(self._persist_path, entry)
        return entry.entry_hash

    def _name_restart(self) -> None:
        entry = AuditEntry(self._now(), RESTARTED, {
            "file_before": self._older(1).name,
            "reason": "The previous file ends in a line with no usable record hash. "
                      "This segment cannot be linked to it.",
        }, _GENESIS_HASH)
        self._write(self._persist_path, entry)

    def _room(self, *, restart: bool = False) -> bool:
        """Whether the log takes another record. At the limit each file up to the lowest empty
        place moves one place along, the file becomes ``.1``, and the new file's first record
        continues the chain. A restart moves a damaged current file even below the size limit
        and names the break in the new file. When every place is taken nothing is moved. A run
        that ended between two moves left an empty place among taken ones, and the moves below
        it are made here. When the system will not let a file be moved, because another program
        holds it, or the new file's first record cannot be written, what was moved is moved
        back, so that every file stands where it stood, and what the system raised goes on to
        the caller. The size of the file is read once, and a refusal to read it goes on too: a
        file whose size is not known is not set aside, which could move a file over the oldest.
        A trail in memory is full at ``_MEMORY_ENTRIES``."""
        path = self._persist_path
        if path is None:
            return not self.full
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return True     # removed by hand, or cleared: a new file is started
        if size < self._max_bytes and not restart:
            return True
        empty = self._empty_place()
        if empty is None:
            return False
        last, _first = self._head()
        if last is None and not restart:
            return True
        places = [path, *(self._older(number) for number in range(1, empty + 1))]
        moved = []
        try:
            for source, target in reversed(list(zip(places, places[1:]))):
                os.replace(source, target)
                moved.append((source, target))
            if restart:
                self._name_restart()
            else:
                assert last is not None
                self._continue(last)
        except OSError:
            for source, target in reversed(moved):
                os.replace(target, source)
            raise
        return True

    @property
    def full(self) -> bool:
        """Whether the size limit leaves no older file place for the next record."""
        with self._lock:
            path = self._persist_path
            if path is None:
                return len(self._memory) >= _MEMORY_ENTRIES
            try:
                size = path.stat().st_size
            except OSError:
                return False    # gone, or set aside by another process: the next file is new
            return size >= self._max_bytes and self._empty_place() is None

    def _empty_place(self) -> int | None:
        """The lowest place of an older file that holds none, or None when each holds one."""
        return next((number for number in range(1, self._kept_files + 1)
                     if not self._older(number).exists()), None)

    @property
    def refusal(self) -> Refusal | None:
        """Why the system, or the app itself, did not let the last record be written, or None
        when that record was written or counted because the log was full. It is said of that
        record: whether it holds now is known only once the next record is tried."""
        with self._lock:
            return self._refusal

    def stopped(self) -> Refusal | None:
        """The app's own refusal of the next record (:class:`NoPlace`) when the files show it:
        the current file ends in a line that is no record, and every older file place is taken,
        so that nothing is written until a person makes room. None when they show no such stop.
        A log that is :attr:`full` as well counts its records as full. It is read from the
        files, so it is known after a restart too, when :attr:`refusal` is not."""
        if self._persist_path is None:
            return None
        with self._lock:
            try:
                last, first = self._head()
            except OSError:
                return None
            if last is None and not first and self._empty_place() is None:
                return Refusal(False, NO_PLACE, ours=True)
            return None

    def described_files(self) -> list[LogFile]:
        """Each file of the log, oldest first, with its size, the times of its first and of its
        last record and the hash of its first. They are read from the file's two ends, and the
        file is closed again: one left open cannot be set aside on Windows."""
        found: list[LogFile] = []
        with self._lock:
            for path in self.files():
                try:
                    with open(path, "rb") as lines:
                        first = _first_record(lines)
                    with closing(_lines_from_the_end(path)) as lines:
                        last = _first_record(lines)
                    found.append({"name": path.name, "bytes": path.stat().st_size,
                                  "from": None if first is None else first.timestamp,
                                  "to": None if last is None else last.timestamp,
                                  "first": None if first is None else first.entry_hash})
                except OSError:
                    continue    # cleared or set aside by another process meanwhile
        return found

    def _unwritten_path(self) -> Path:
        assert self._persist_path is not None
        return self._persist_path.with_name(self._persist_path.name + ".unwritten")

    def not_written(self) -> NotWritten | None:
        """What the log counted and did not write. None when it counted nothing, or when the
        record of what the count's file holds stands in the log already, and :data:`UNKNOWN`
        when its count is there and cannot be read. A memory-only part is added to the shared
        count; only a writer under the shared lock saves that sum."""
        with self._lock:
            if self._persist_path is None:
                return self._unwritten
            counted = self._kept()
            if counted is None or counted == self._said:
                counted = None
            elif counted["mark"] is not None and self._stands(counted["mark"]):
                counted = None
            return _together(counted, self._unwritten)

    def _kept(self) -> NotWritten | None:
        """What the count's file holds: None when it is not there, :data:`UNKNOWN` when it
        cannot be read."""
        path = self._unwritten_path()
        try:
            with open(path, "rb") as fh:
                counted = _count_in(fh.read())
        except FileNotFoundError:
            return None
        except OSError:
            counted = None
        if counted is None:
            log.warning("The count of records not written could not be read")
            log.debug("The count of records not written is in %s", path)
            # A folder where the file should be holds no count (see _drop_count).
            return None if os.path.isdir(path) else UNKNOWN
        return counted

    def _stands(self, mark: str) -> bool:
        """Whether a record in the log says the count *mark*: a run that ended, or a process
        that the system did not let remove the count's file, wrote it and left the file. A file
        that cannot be read is taken to hold none, so that such a count is said twice and not
        lost. The record of a count is appended to the current file, so a look that found none
        is not made again while that file is as it was: a full log would be read whole at every
        record."""
        try:
            current = self._persist_path.stat()
            looked = (mark, current.st_ino, current.st_size)
        except OSError:
            looked = None
        if looked is not None and looked == self._unsaid:
            return False
        try:
            for path in reversed(self.files()):
                with closing(_lines_from_the_end(path)) as lines:
                    if any(_says(line, mark) for line in lines):
                        return True
        except OSError:
            return False
        self._unsaid = looked
        return False

    def count_not_on_disk(self) -> str | None:
        """What the system said when the count could not be written to its file, while it is
        kept in memory for this run instead. None when it is not."""
        return self._not_on_disk

    def _keep_count(self, counted: NotWritten, pending: NotWritten | None = None) -> None:
        """Keep *counted* in its file, or its local *pending* part in memory on refusal."""
        if self._persist_path is None:
            self._unwritten = counted
            return
        try:
            # Replaced whole, so a crash leaves the count before or after, never half of it. A
            # new file in the log's folder is the account's alone, as the folder is.
            _atomic_write_bytes(self._unwritten_path(), json.dumps(counted).encode("utf-8"))
        except OSError as failed:
            self._unwritten, self._not_on_disk = pending or counted, failed.strerror
            return
        self._unwritten = self._not_on_disk = self._said = None

    def _drop_count(self) -> None:
        """Let the count go, from its file and from memory. A folder where the file should be
        holds no count, and is left as it is."""
        if self._persist_path is not None and not self._unwritten_path().is_dir():
            self._unwritten_path().unlink(missing_ok=True)
        self._unwritten = self._not_on_disk = self._said = None

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _write(self, path: Path, entry: AuditEntry) -> None:
        """Append the line of *entry*. Once the line is handed to the system it stands in the
        file for every reader, so a refusal to put it on the disk after that is not raised: the
        record is written, and must not be counted too. It is said (:attr:`unconfirmed`) until
        the system confirms a later record."""
        line = json.dumps(asdict(entry), separators=(",", ":")).encode("utf-8") + b"\n"
        # O_CREAT with 0o600 so a file made here is owner-only from its first byte on POSIX.
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0),
                     0o600)
        try:
            while line:
                line = line[os.write(fd, line):]
            try:
                os.fsync(fd)  # shrink the torn-write window on a crash/power-loss
            except OSError as unsure:
                log.warning("A record of the activity log was written, and the system did not "
                            "say that it is on the disk: %s", unsure.strerror)
                self._unconfirmed = unsure.strerror
            else:
                self._unconfirmed = None
        finally:
            os.close(fd)

    @property
    def unconfirmed(self) -> str | None:
        """What the system said when it did not confirm that the last record written is on the
        disk. None once it confirms a later one."""
        with self._lock:
            return self._unconfirmed

    # ── recording ────────────────────────────────────────────────────

    def record(self, action: str, details: dict[str, Any] | None = None) -> AuditEntry:
        """Append a record and return it. A record that is not written, because the log is full
        or because the system refused a call on its way, is counted, and given back all the
        same."""
        details = _fit(details or {})
        with self._lock:
            self._refusal = None
            if self._persist_path is None:
                return self._put(action, details)
            try:
                with self._locked() as held:
                    try:
                        self._end_the_last_line(held)
                        return self._put(action, details, held)
                    except OSError as refused:
                        # Each call before the refused one left the files as they were, or
                        # made a whole change of them: this record stands in none.
                        self._refusal = Refusal(
                            (not held and refused.errno == errno.EBUSY) or _a_hold(refused),
                            refused.strerror, isinstance(refused, OwnRefusal))
                        return self._count(action, details, self.not_written())
            except Exception:
                log.exception("Failed to append audit entry to %s", self._persist_path)
                self._last_recorded = "not_written"
                return AuditEntry(self._now(), action, details, _GENESIS_HASH)

    def _put(self, action: str, details: dict[str, Any], held: bool = False) -> AuditEntry:
        """Append a record when there is room, after the record of the count of those that were
        not written. The count is let go only once that record stands, so a refusal of that
        record leaves the count as it was. Count this one when there is no room."""
        if not self._room():
            return self._count(action, details, self.not_written())
        counted = self.not_written()
        if counted is not None:
            self._append(UNWRITTEN, dict(counted), held)
        try:
            self._drop_count()
        except OSError:
            # The count stands in the log: while its file cannot go, what the file holds now,
            # which that record took in, is not written again.
            self._unwritten = self._not_on_disk = None
            self._said = self._kept()
        return self._append(action, details, held)

    def _count(self, action: str, details: dict[str, Any], counted: NotWritten | None
               ) -> AuditEntry:
        """Count a record that is not written, and give it back outside the chain."""
        at = self._now()
        pending = (_one_more(self._unwritten, at) if self._persist_path is not None else None)
        self._keep_count(_one_more(counted, at), pending)
        self._last_recorded = "not_written"
        return AuditEntry(at, action, details, _GENESIS_HASH)

    def _append(self, action: str, details: dict[str, Any], held: bool = True) -> AuditEntry:
        if self._persist_path is None:
            entry = AuditEntry(self._now(), action, details,
                               self._memory[-1].entry_hash if self._memory else _GENESIS_HASH)
            self._memory.append(entry)
        else:
            last, first = self._head()
            if last is None:
                if not held:
                    raise OwnRefusal(errno.EBUSY, "The activity log lock is held")
                if first:
                    self._name_restart()
                elif not self._room(restart=True):
                    raise NoPlace(errno.ENOSPC, NO_PLACE)
                last, first = self._head()
                assert last is not None
            if first:   # a run that ended, a torn line or a hand left this file empty
                last = self._continue(last)
            entry = AuditEntry(self._now(), action, details, last)
            self._write(self._persist_path, entry)
        self._last_recorded = "unconfirmed" if self._unconfirmed is not None else "written"
        return entry

    def record_repeat(self, action: str, details: dict[str, Any] | None = None, *,
                      source: str = "") -> AuditEntry | None:
        """Record something a client with no session can cause as often as it likes.

        The first from *source* is written at once. The ones that follow within
        ``REPEAT_SECONDS`` are counted. The count goes out with the next one from that source
        that is written (``repeats``), or in a record of its own once the minute is over and
        anything else is recorded this way, or at :meth:`flush`. None when this one was only
        counted.
        """
        now = time.monotonic()
        with self._lock:
            key = (action, source)
            self._settle(now - REPEAT_SECONDS, keep=key)
            if key not in self._repeats and len(self._repeats) >= _MAX_REPEAT_KEYS:
                key = (action, "")      # a flood from many addresses shares one count
            seen = self._repeats.get(key)
            if seen is not None and now - seen[0] < REPEAT_SECONDS:
                seen[1] += 1
                return None
            counted = seen[1] if seen is not None else 0
            self._repeats[key] = [now, 0]
            return self.record(action, {**(details or {}), **({"repeats": counted} if counted
                                                             else {})})

    def _settle(self, before: float, keep: tuple[str, str] | None = None) -> None:
        """Write, and forget, the counts of the sources whose minute began before *before*. A
        source that went quiet must not hold a place for good: when the places are all taken,
        new sources share one count."""
        for key in [key for key, (since, _counted) in self._repeats.items()
                    if since < before and key != keep]:
            (action, source), (_since, counted) = key, self._repeats.pop(key)
            if counted:
                self.record(action, {"repeats": counted, "source": source, "summary": True})

    def flush(self) -> None:
        """Write the counts that :meth:`record_repeat` still holds. Called when the app closes."""
        with self._lock:
            self._settle(float("inf"))

    # ── reading ──────────────────────────────────────────────────────

    def _lines(self) -> Iterator[bytes]:
        for path in self.files():
            with open(path, "rb") as fh:
                for line in fh:
                    if line.strip():
                        yield line

    @property
    def entries(self) -> list[AuditEntry]:
        """Every record that can be read, oldest first. A line that is not a record is left out
        here and is what :meth:`verify_integrity` reports."""
        with self._lock:
            if self._persist_path is None:
                return list(self._memory)
            found = []
            for line in self._lines():
                try:
                    found.append(_entry(line))
                except ValueError:
                    continue
            return found

    @property
    def length(self) -> int:
        with self._lock:
            if self._persist_path is None:
                return len(self._memory)
            return sum(1 for _ in self._lines())

    def _tallies(self) -> tuple[int, int]:
        """How many records of the log this version cannot read, and how many of those it could
        not check. Each is kept as it is. A file is read through only when its id, size or time
        is not what it was when it was last counted: a record that any process appends, a mend
        and a move of the files each change one of them, so a request that finds the log as it
        was reads none. The app's log is told when the count changes."""
        with self._lock:
            said = sum(found[1] for found in self._tallied.values())
            tallied: dict[str, tuple[tuple[int, int, int], int, int]] = {}
            for path in self.files():
                try:
                    seen = path.stat()
                    known = (seen.st_ino, seen.st_size, seen.st_mtime_ns)
                    found = self._tallied.get(path.name)
                    if found is None or found[0] != known:
                        with open(path, "rb") as fh:
                            found = (known, *_tally(fh))
                except OSError:
                    continue    # cleared or set aside by another process meanwhile
                tallied[path.name] = found
            self._tallied = tallied
            unread = sum(found[1] for found in tallied.values())
            if unread and unread != said:
                log.warning("The activity log holds %d records that this version of the app "
                            "cannot read. They are kept as they are.", unread)
            return unread, sum(found[2] for found in tallied.values())

    def unread(self) -> int:
        """How many records of the log this version cannot read (:class:`Unread`), as records a
        later version wrote."""
        return self._tallies()[0]

    def unchecked(self) -> int:
        """How many of the records this version cannot read it could not check either: their
        hash is not the one this version computes over their fields, or a field is missing. A
        later way of hashing cannot be told from a change. :meth:`verify_integrity` checks
        their links and does not call the chain broken for this alone, so a chain it finds
        whole while this is above 0 is whole in its links, and these records could not be
        checked."""
        return self._tallies()[1]

    def tail(self, count: int = 10) -> list[AuditEntry]:
        """The last *count* records that can be read, oldest first. They are read from the end
        of the files, so a long trail costs no more than a short one."""
        if count <= 0:
            return []
        with self._lock:
            if self._persist_path is None:
                return list(self._memory)[-count:]
            found: list[AuditEntry] = []
            for path in reversed(self.files()):
                try:
                    for line in _lines_from_the_end(path):
                        try:
                            found.append(_entry(line))
                        except ValueError:
                            continue
                        if len(found) == count:
                            return found[::-1]
                except OSError:
                    continue    # cleared or set aside by another process meanwhile
            return found[::-1]

    def verify_integrity(self) -> tuple[bool, int]:
        """Walk the chain over every kept file and check each link.

        A False result reliably flags a broken chain (accidental corruption, truncation,
        reordering, or a naive edit that didn't recompute downstream hashes). A True result does
        NOT prove authenticity — the chain is unkeyed, so a local writer with the code could have
        recomputed it into a consistent chain (see the module docstring for the owner-gated
        keyed-HMAC redesign).

        The oldest kept file may begin with a record that continues a file since deleted. That
        record is taken as the start: what came before it cannot be checked any more.

        A record this version cannot read (:class:`Unread`, counted by :meth:`unread`) is a link
        of the chain as any record is: it carries the hash of the record before it, or the chain
        is broken there, and the record after it goes on from the hash it carries. A line of
        JSON that carries no hashes is no record of any version, and the chain is broken at it.
        The hash of such a record is checked where it is the one this version computes over its
        fields. Where it is not, the chain is not called broken for that alone: True then says
        that the links hold, and :meth:`unchecked` says how many records written by another
        version could not be checked.

        Returns:
            (is_valid, first_bad_index) — if valid, index is -1.
        """
        with self._lock:
            records: Iterator[AuditEntry | Unread | None]
            if self._persist_path is None:
                records = iter(list(self._memory))
            else:
                def read() -> Iterator[AuditEntry | Unread | None]:
                    for line in self._lines():
                        try:
                            yield _read(line)
                        except ValueError:
                            yield None
                records = read()
            expected_prev: str | None = _GENESIS_HASH
            for idx, entry in enumerate(records):
                if entry is None:
                    log.warning("Audit chain broken at index %d (the line is not a record)", idx)
                    return False, idx
                if idx == 0 and entry.action == CONTINUED:
                    expected_prev = entry.prev_hash
                if entry.prev_hash != expected_prev:
                    log.warning("Audit chain broken at index %d (prev_hash mismatch)", idx)
                    return False, idx
                if type(entry) is AuditEntry and not entry.verify():
                    log.warning("Audit chain broken at index %d (self-hash mismatch)", idx)
                    return False, idx
                expected_prev = entry.entry_hash
            return True, -1

    def delete_oldest(self, name: str, first: str | None) -> ChangeOutcome:
        """Delete the older file called *name* whose first record has the hash *first*, and give
        what it held as the record of the delete says it: the lines that are ``records``, and
        when some lines are no record, or none is, its ``lines`` too. *first* is None for a file
        with no record that can be read.
        Only the oldest is deleted, so that the chain of the files that are left still checks
        from their first record on. A record that names it is written afterwards, and may set
        the next file aside under the same name: *first* is what tells the two apart.

        Raises:
            NoSuchFile: no file of the log has that name.
            TheCurrentFile: it is the file the log is writing now, which only a clear removes.
            NotTheOldest: an older file than this one is there.
            NoLongerTheOldest: the oldest file does not begin with *first*.
            OSError: the system did not let the file go. It is kept.
        """
        if self._persist_path is None:
            raise NoSuchFile(name)
        with self._lock:
            with self._locked() as locked:
                if not locked:
                    raise LogBusy("Another program holds the activity log.")
                files = self.files()
                if name not in [file.name for file in files]:
                    raise NoSuchFile(name)
                if name == self._persist_path.name:
                    raise TheCurrentFile(name)
                if name != files[0].name:
                    raise NotTheOldest(files[0].name)
                with open(files[0], "rb") as fh:
                    seen = _first_record(fh)
                    fh.seek(0)
                    lines = records = 0
                    for line in fh:
                        if line.strip():
                            lines += 1
                            records += _first_record([line]) is not None
                if (None if seen is None else seen.entry_hash) != first:
                    raise NoLongerTheOldest(name)
                files[0].unlink()
            held = ({"records": records} if seen is not None and records == lines
                    else {"records": records, "lines": lines})
            self.record("activity_log_file_deleted", {"name": name, **held})
            return ChangeOutcome(records, self._last_recorded, held.get("lines"))

    def clear(self) -> ChangeOutcome:
        """Delete every record and report its removal and recording. One record is left,
        which says that the log was cleared and how many records went. The count of what a full
        log did not write goes with the files, and stays when the system stops the clear before
        any file went. A trail in memory keeps it, and writes it before that record.

        Raises:
            NotCleared: the count could not be let go, so nothing was removed.
            NotRecorded: the clear stopped part way, and its record could not be written.
            OSError: the system did not let a file of the log go, and the clear stopped there.
                A record says how many records the files removed before it held, and the
                chain checks from the file that was kept.
        """
        with self._lock:
            if self._persist_path is None:
                gone = len(self._memory)
                self._memory.clear()
            else:
                gone, removed_any = 0, False
                with self._locked() as held:
                    if not held:
                        raise LogBusy("Another program holds the activity log.")
                    counted = self.not_written()
                    try:
                        self._drop_count()
                    except OSError as held:
                        raise NotCleared(held.strerror) from held
                    for path in self.files():
                        try:
                            with open(path, "rb") as fh:
                                lines = sum(1 for line in fh if line.strip())
                            if path == self._persist_path:
                                _atomic_write_bytes(path, b"")
                                self._harden_perms(path)
                            else:
                                path.unlink(missing_ok=True)
                        except FileNotFoundError:
                            continue    # gone since the files were listed
                        except OSError as stopped:
                            # The count goes with the files, and none went.
                            if not removed_any and counted is not None:
                                self._keep_count(counted)
                            # Appended to the current file as it stands, which may pass its
                            # size by this record: making room would move the file the system
                            # holds, and that would stop the record too. A torn last line is
                            # looked at first, as for every record.
                            try:
                                self._end_the_last_line(held)
                                self._append(CLEARED_IN_PART, {"records_removed": gone})
                            except OSError:
                                raise NotRecorded(stopped.strerror) from stopped
                            raise
                        gone, removed_any = gone + lines, True
            self._repeats.clear()
            self.record(CLEARED, {"records_removed": gone})
            log.info("Audit trail cleared (%d records)", gone)
            return ChangeOutcome(gone, self._last_recorded)


def default_path() -> Path:
    """Where the app keeps its activity log."""
    return Path.home() / ".cyber-controller" / "audit-trail.jsonl"


@lru_cache(maxsize=1)
def _trail_at(path: Path) -> AuditTrail:
    return AuditTrail(path)


def app_trail() -> AuditTrail:
    """The app's own activity log. There is one object for it in a process, so the counts of
    :meth:`AuditTrail.record_repeat` are kept in one place."""
    return _trail_at(default_path())


def note(action: str, details: dict[str, Any] | None = None, *,
         counted_for: str | None = None) -> None:
    """Record in the app's activity log from wherever this is called: the app, the access gate
    before the app is built, a gate command in a terminal. Never raises.

    *counted_for* names the source of something that can be caused as often as one likes. It
    is then counted as :meth:`AuditTrail.record_repeat` counts.
    """
    try:
        if counted_for is None:
            app_trail().record(action, details)
        else:
            app_trail().record_repeat(action, details, source=counted_for)
    except Exception:
        log.exception("The activity log could not be written")
