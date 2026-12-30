"""What the flashing code downloads: where it is kept, how it arrives, and what is noted of it.

A firmware's build is fetched from its release into a folder of the app's own, for the person's
account only. No other account can make that folder first or put a file into it. What it does
as a folder of the app's own is ``kept_files``.

A download is written as it arrives and is never held whole. It has a file's name only once
every byte has come, and one that is refused or that fails leaves nothing. What is taken has
limits: one file, an archive, a member that is taken out of one, and all the store keeps.

Beside each kept download lies a record: where it came from, the SHA-256 of what arrived, and
what its release listed for it. A kept download is used again only by that record (``fits``),
because its name says nothing: a release gives the file of its next version the same one. The
functions that fetch and that decide are the flash core's (``flash_core.download_to``).
"""

from __future__ import annotations

import collections
import contextlib
import contextvars
import datetime
import errno
import functools
import hashlib
import http.client
import io
import os
import re
import secrets
import socket
import threading
import time
from typing import Callable, Deque, List, NamedTuple, Optional, Protocol, Tuple
from urllib.parse import quote, unquote

from src.core import kept_files

_STORE = kept_files.Kept("downloads", "")

MIB = 1024 * 1024
#: The largest file that is fetched by itself. It is an image, and an image is as large as the
#: flash it is for at most: the boards in the app's list have 4 to 16 MB, parts with 32 MB exist.
MOST_FILE_BYTES = 64 * MIB
#: The largest archive a member is taken out of. Meshtastic's for the ESP32-S3 holds the images
#: of every board with that chip, and has 170,272,165 bytes.
MOST_ARCHIVE_BYTES = 256 * MIB
#: The largest member that is taken out of an archive. It is an image too.
MOST_MEMBER_BYTES = 64 * MIB
#: The largest answer that is read whole: a release's list of its files.
MOST_JSON_BYTES = 4 * MIB
#: All that the store keeps, in its folders too.
MOST_KEPT_BYTES = 2048 * MIB

_PIECE_BYTES = 64 * 1024
#: What a download is called while it arrives, and its record beside it. It is no kept
#: download until it is whole and in its place.
_ARRIVING = re.compile(r"[0-9a-f]{16}\.part(\.meta)?")
#: How long what an interrupted download left is kept before the next download removes it.
_ARRIVING_KEPT_SECONDS = 3600
#: How often a download that is still arriving says how much has come.
_SAY_EVERY_SECONDS = 3
#: Per-read timeouts can't stop a host that sends a few bytes before each deadline. The minimum
#: rate still allows over four hours for a 4 MB image.
_SLOWEST_WINDOW_SECONDS = 60
_SLOWEST_BYTES = 16 * 1024
#: What the record of a kept download is called: the download's name with this after it.
_RECORD = ".meta"
_RECOVERY = ".recovery"
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_RECOVERY_LOCKS_GUARD = threading.Lock()
_RECOVERY_LOCKS: dict[str, threading.RLock] = {}
# A brief Windows sharing/access refusal may clear as a scanner releases the file.
REPLACE_RETRY_SECONDS = 0.2
_REPLACE_RETRY_STEP_SECONDS = 0.02
_RETRY_ACTIVE = contextvars.ContextVar("firmware_cache_replace_retry", default=False)


class Refused(ValueError):
    """A download was refused. What it says is for the person.

    It is a ``ValueError``, as a name that was refused has always been."""


class _BusyReplace(PermissionError):
    """A replace refused for a moment, distinguished from other disk operations."""


def _replace(origin: str, target: str) -> None:
    try:
        os.replace(origin, target)
    except PermissionError as exc:
        code = getattr(exc, "winerror", None)
        busy = code in (5, 32, 33) or code is None and exc.errno == errno.EACCES
        if busy and not os.path.isdir(target):
            raise _BusyReplace(exc.errno, exc.strerror, origin, code, target) from exc
        raise


def _busy_replace_caused(exc: BaseException) -> bool:
    while exc is not None:
        if isinstance(exc, _BusyReplace):
            return True
        exc = exc.__cause__
    return False


def retry_busy_replaces(action):
    """Retry a whole fetch after its locks have unwound; never wait inside a replace."""
    @functools.wraps(action)
    def retry(*args, _replace_wait=time.sleep, _replace_clock=time.monotonic, **kwargs):
        if _RETRY_ACTIVE.get():
            return action(*args, **kwargs)
        token = _RETRY_ACTIVE.set(True)
        try:
            first_refusal = None
            while True:
                try:
                    return action(*args, **kwargs)
                except Refused as exc:
                    if not _busy_replace_caused(exc):
                        raise
                    if first_refusal is None:
                        first_refusal = exc
                        until = _replace_clock() + REPLACE_RETRY_SECONDS
                    remaining = until - _replace_clock()
                    if remaining <= 0:
                        raise first_refusal
                    _replace_wait(min(_REPLACE_RETRY_STEP_SECONDS, remaining))
        finally:
            _RETRY_ACTIVE.reset(token)
    return retry


class Said(NamedTuple):
    """What is said of a file before it is fetched: by its build, and of a member by the archive
    it is taken out of."""

    #: How many bytes the release lists for it.
    size: Optional[int] = None
    #: The release's digest of it, as the release lists it: ``sha256:`` and 64 hex signs.
    digest: str = ""
    #: When the release says the file was last put there.
    updated_at: str = ""
    chip: str = ""
    label: str = ""
    #: Of a member, the SHA-256 of its archive.
    archive: str = ""
    #: The SHA-256 a profile pins the build to, in small letters.
    pin: str = ""
    #: The firmware the build is of, by its id, the tag of its release, and the build's name.
    firmware: str = ""
    release: str = ""
    build: str = ""


class Record(NamedTuple):
    """What is noted beside a kept download: where it came from, what arrived, and what was
    said of it then."""

    address: str
    #: The SHA-256 and the length of what arrived.
    sha256: str
    size: int
    #: When it was fetched, as ``YYYYMMDD_HHMMSS`` in local time.
    fetched: str
    digest: str = ""
    updated_at: str = ""
    chip: str = ""
    label: str = ""
    archive: str = ""
    firmware: str = ""
    release: str = ""
    build: str = ""
    #: Full ZIP name, only when extraction proved the last part unique ignoring case.
    unique_member: str = ""


class Address(str):
    """The address of a build's file, which also carries what the build says of that file. It
    goes wherever an address goes."""

    said = Said()

    @classmethod
    def of(cls, build: dict) -> "Address":
        """The address of *build*'s file. A build that names its firmware is noted as that
        firmware's, of its release, by its name."""
        address = cls(build.get("url") or "")
        firmware = build.get("firmware") or ""
        address.said = Said(size=build.get("size"), digest=build.get("digest", ""),
                            updated_at=build.get("updated_at", ""),
                            chip=build.get("chip") or "", label=build.get("label") or "",
                            pin=(build.get("sha256") or "").lower(), firmware=firmware,
                            release=build.get("release") or "",
                            build=build["name"] if firmware else "")
        return address


def said_at(address: str) -> Said:
    """What the build says of the file at *address*. Of a plain address nothing is said."""
    return address.said if isinstance(address, Address) else Said()


def what_a_release_lists(asset: dict) -> dict:
    """``size``, ``digest`` and ``updated_at`` of a file as GitHub lists it in a release, each
    only where the release has it in a form that can be gone by: a size that is a whole number,
    a digest that is a SHA-256, a time that is text. A release of before June 2025 has no
    digest. They are what a build passes on of its file."""
    size, digest, updated_at = asset.get("size"), asset.get("digest"), asset.get("updated_at")
    listed: dict = {}
    if type(size) is int and size >= 0:
        listed["size"] = size
    if isinstance(digest, str) and _DIGEST.fullmatch(digest):
        listed["digest"] = digest
    if isinstance(updated_at, str) and updated_at:
        listed["updated_at"] = updated_at
    return listed


def not_a_name(name) -> str:
    return f"Nothing was written. {name!r} is not a name the app keeps a file under."


def shown(name: str) -> str:
    """*name* as a line of a download says it. A percent sign in it is written as the wide
    one, so that no line reads as how far a flash has come: the flash takes a number before a
    percent sign in any line for that (``flash_engine._percent_adapter``)."""
    return name.replace("%", "％")


def _mb(size: int) -> int:
    """*size* in MB, rounded up, so that what is over a limit never reads as the limit."""
    return -(-size // MIB)


def _too_large(name: str, most: int, size: Optional[int] = None) -> str:
    it_is = f"is larger than {most // MIB} MB" if size is None else f"is {_mb(size)} MB"
    return (f"Nothing was written. {name} {it_is}, and the app takes a download of "
            f"{most // MIB} MB at most.")


def _over_the_whole(name: str) -> str:
    return (f"Nothing was written. The app keeps {MOST_KEPT_BYTES // (1024 * MIB)} GB of "
            f"downloads at most, and {name} would go over it. Delete kept downloads to make "
            "room.")


def _stopped_coming(name: str) -> str:
    return (f"{name} stopped coming: less than {_SLOWEST_BYTES // 1024} KB arrived in the last "
            "minute. Nothing was kept. Try again, or get the file another way.")


def _ended_early(name: str) -> str:
    return f"Nothing was written. The download of {name} ended early. Try again."


def _longer_than_listed(name: str) -> str:
    return (f"Nothing was written. The download of {name} is not the file the release lists. "
            "It is longer than the release says. Try again.")


def _not_the_file_listed(name: str) -> str:
    return (f"Nothing was written. The download of {name} is not the file the release lists. "
            "Its SHA-256 differs. Try again.")


def _not_kept(name: str, reason: str) -> str:
    return (f"Nothing was written. {name} could not be kept on this computer. The system "
            f"said: {reason}.")


def _in_use(name: str, reason: str) -> str:
    return (f"Nothing was written. {name} is in use. Try again when that is done. The system "
            f"said: {reason}.")


def not_copied(name: str, reason: str) -> str:
    """The words for a file that a flash could not take its own copy of."""
    return (f"Nothing was written. {name} could not be copied for this flash. The system said: "
            f"{reason}.")


def not_read(name: str, reason: str) -> str:
    """The words for a file kept on this computer that its disk does not give: one that is gone,
    that another program holds, or that cannot be opened or unpacked."""
    return (f"Nothing was written. {name} kept on this computer could not be read. The system "
            f"said: {reason}.")


def folder() -> str:
    """The folder downloads are kept in: ``downloads`` in the app's own folder. It is made on
    first use, for the person's account only."""
    return _STORE.folder()


def keeps_records(folder_: str) -> bool:
    """Whether a record lies beside each download in *folder_*: it does in the store, and in no
    other folder. Another folder is one that a tool is handed whole, as the bundle a Realtek
    board is flashed from, and it gets no file that the tool does not know."""
    return _as_written(folder_) == _as_written(folder())


def _as_written(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _write_record(path: str, record: Record) -> None:
    """Write *record* beside the download at *path*, as lines of ``key=value``, for the
    person's account only. What it says of a thing stays in that thing's line."""
    # Whitespace in a ZIP name is significant, including repeated spaces.
    fields = record._asdict()
    fields["unique_member"] = quote(record.unique_member)
    lines = [f"{key}={' '.join(str(value).split())}"
             for key, value in fields.items() if value != ""]
    with open(path + _RECORD, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    kept_files.secure_file(path + _RECORD)


def _recovery_lock(path: str) -> threading.RLock:
    key = _as_written(path)
    with _RECOVERY_LOCKS_GUARD:
        if key not in _RECOVERY_LOCKS:
            _RECOVERY_LOCKS[key] = threading.RLock()
        return _RECOVERY_LOCKS[key]


def _recovery_path(path: str) -> str:
    parent = os.path.dirname(path)
    recovery_dir = os.path.join(parent, _RECOVERY)
    if os.path.lexists(recovery_dir):
        if (not os.path.isdir(recovery_dir)
                or os.path.realpath(recovery_dir) != os.path.join(os.path.realpath(parent),
                                                                   _RECOVERY)):
            raise Refused(f"{os.path.basename(path)} cannot use its recovery folder. This "
                          "download cannot be used yet.")
    return os.path.join(recovery_dir, os.path.basename(path))


def _read_record(path: str) -> Optional[Record]:
    try:
        with open(path + _RECORD, encoding="utf-8") as f:
            noted = dict(line.rstrip("\r\n").split("=", 1) for line in f if "=" in line)
        if "unique_member" in noted:
            noted["unique_member"] = unquote(noted["unique_member"], errors="strict")
        return Record(noted["address"], noted["sha256"], int(noted["size"]), noted["fetched"],
                      *(noted.get(key, "") for key in Record._fields[4:]))
    except (OSError, KeyError, ValueError):
        return None


def _matches_record(path: str, record: Record) -> bool:
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            for piece in iter(lambda: f.read(_PIECE_BYTES), b""):
                digest.update(piece)
        return os.path.getsize(path) == record.size and digest.hexdigest() == record.sha256
    except OSError:
        return False


def _remove_empty_recovery_dir(aside: str) -> None:
    with contextlib.suppress(OSError):
        os.rmdir(os.path.dirname(aside))


def _reconcile(path: str) -> None:
    aside = _recovery_path(path)
    if not os.path.exists(aside):
        return
    name = os.path.basename(path)
    record = _read_record(path)
    if record is None:
        raise Refused(f"{name} has an older copy saved for recovery, but its record cannot be "
                      "read. This download cannot be used yet.")
    if _matches_record(path, record):
        with contextlib.suppress(OSError):
            os.remove(aside)
        _remove_empty_recovery_dir(aside)
        return
    if not _matches_record(aside, record):
        raise Refused(f"{name} has an older copy saved for recovery, but it does not match "
                      "its record. This download cannot be used yet.")
    try:
        _replace(aside, path)
    except OSError as exc:
        raise Refused(f"{name} has an older copy saved for recovery. The system will not "
                      "restore it yet, so this download cannot be used.") from exc
    _remove_empty_recovery_dir(aside)


@retry_busy_replaces
def record_of(path: str) -> Optional[Record]:
    """The record beside the download at *path*, or None when there is none that says what
    arrived: its address, its SHA-256, its length and when."""
    with _recovery_lock(path):
        _reconcile(path)
        return _read_record(path)


def fits(record: Record, address: str, said: Said, this_run: bool) -> bool:
    """Whether the kept download that *record* speaks of is the one asked for now, at *address*
    and with what is *said* of it. The file itself still has to be its record's.

    - A member is its archive's: the record names the SHA-256 of the archive that is there.
    - A pinned build is its pin's: what arrived has the pin's SHA-256, wherever it came from.
    - A build of a release came from the build's address and has the digest the release lists.
      Where the release gives no digest, it has the size and the time of the last change that
      the release lists, both.
    - A download nothing of this is said of is *this_run*'s: this run of the app fetched it
      from this address, or held it against its release already.
    """
    if said.archive:
        return record.archive == said.archive
    if said.pin:
        return record.sha256 == said.pin
    if record.address != address:
        return False
    if said.digest:
        return record.digest == said.digest
    if said.size is not None and said.updated_at:
        return (record.size, record.updated_at) == (said.size, said.updated_at)
    return this_run


def kept_for(record: Record, address: str, said: Said) -> bool:
    """Whether the kept download that *record* speaks of is the one asked for at *address*,
    with what is *said* of it, where GitHub cannot be asked and nothing is fetched. The file
    itself still has to be its record's.

    - A pinned file is its pin's.
    - A member asked for out of an archive by that archive's SHA-256, as the boot files of a
      kept app are, came out of that archive, wherever it was fetched from.
    - The file of a build, or a member taken out for one, names the same firmware and build. It
      may be of an earlier release, and its record says which.
    - Any other file, a boot file of a firmware's tree or a member asked for by the archive's
      address, came from that address.
    """
    if said.pin:
        return record.sha256 == said.pin
    if said.archive:
        return record.archive == said.archive
    if said.build:
        return (record.firmware, record.build) == (said.firmware, said.build)
    return record.address == address


def kept_as(name) -> Optional[Record]:
    """The record of the download kept as *name*, or None when the store keeps no download of
    that name. A download is a file directly in the store's folder that has a record beside it:
    a record, what is still arriving and a folder of a bundle are none."""
    path = _STORE.path_of(name)
    if path is None or _ARRIVING.fullmatch(str(name)):
        return None
    return record_of(path)


def listed_as(name) -> Optional[str]:
    """The name the store lists the kept download that *name* opens under, or None where it
    opens none. A volume that ignores case opens a file by its name in other letters, and the
    system does not say so on every such volume (macOS, exFAT on Linux), so the file is found
    by what it is: what holds a kept file holds it by this name."""
    if kept_as(name) is None:
        return None
    names = os.listdir(folder())
    if name in names:
        return name
    asked = os.path.join(folder(), name)
    for listed in names:
        try:
            if os.path.samefile(os.path.join(folder(), listed), asked):
                return listed
        except OSError:
            pass  # a file that went while the folder was read is none of these
    return None


def kept() -> List[Tuple[str, Record]]:
    """Every download that is kept in the store, by its name, with its record."""
    return [(name, record) for name in os.listdir(folder())
            if (record := kept_as(name)) is not None]


def kept_and_waiting() -> Tuple[List[Tuple[str, Record]], dict[str, str]]:
    """Kept downloads that can be listed and why each stranded name cannot be used yet.

    A missing named file is checked in the internal recovery folder first, so a verified older
    copy can be restored before the ordinary kept-file scan. A refusal of one name does not
    hide the others.
    """
    root = folder()
    recovery_dir = os.path.join(root, _RECOVERY)
    waiting: dict[str, str] = {}
    if (os.path.isdir(recovery_dir)
            and os.path.realpath(recovery_dir) == os.path.join(os.path.realpath(root), _RECOVERY)):
        for name in os.listdir(recovery_dir):
            if ":" in name or kept_files.is_device_name(name):
                continue
            path = os.path.join(root, name)
            if not os.path.isfile(path):
                try:
                    record_of(path)
                except Refused as why:
                    waiting[name] = str(why)
    rows = []
    for name in os.listdir(root):
        try:
            record = kept_as(name)
        except Refused as why:
            waiting[name] = str(why)
        else:
            if record is not None:
                rows.append((name, record))
    return rows, waiting


def delete(name) -> bool:
    """Remove the download kept as *name* and its record. False when the store keeps no
    download of that name. Raises ``kept_files.NotDeleted`` when the system does not let the
    file go, as Windows does while a tool writes it to a board, and then nothing is removed."""
    if kept_as(name) is None:
        return False
    return _STORE.delete(name, _RECORD)


def kept_on(record: Record) -> Optional[datetime.datetime]:
    """When the download that *record* speaks of was kept, as this computer's clock showed it,
    or None where the record does not say it in the way it is written."""
    try:
        return datetime.datetime.strptime(record.fetched, "%Y%m%d_%H%M%S")
    except ValueError:
        return None


class NotKept(Exception):
    """No kept download is the one asked for, where nothing is fetched: none is kept that fits
    (``kept_for``), or the one that fits has *changed*: its bytes are not its record's."""

    def __init__(self, name: str, changed: bool = False) -> None:
        super().__init__(name, changed)
        self.name, self.changed = name, changed


def _on_disk(name: str, do: Callable, *what):
    """Do one thing to the disk for the download called *name*. What the system does not let
    be done is refused with its reason, and with no path. It is said to be in use only where
    the system's code says that a program has the file open: Windows does not move such a
    file, and a tool that writes a kept download to a board has it open while it runs."""
    try:
        return do(*what)
    except OSError as exc:
        in_use = getattr(exc, "winerror", None) == kept_files.IN_USE
        raise Refused((_in_use if in_use else _not_kept)(name, exc.strerror)) from exc


def _files_under(root: str):
    """The path of every file under *root*, in its folders too."""
    for folder_, _folders, names in os.walk(root):
        for name in names:
            yield os.path.join(folder_, name)


def _kept_bytes(root: str, but: Tuple[str, ...]) -> int:
    """How many bytes the files under *root* have together, in its folders too, without those
    at a path in *but*: the one whose place a new download takes, and that download itself."""
    left_out, total = {_as_written(path) for path in but}, 0
    for path in _files_under(root):
        try:
            if _as_written(path) not in left_out:
                total += os.path.getsize(path)
        except OSError:
            pass  # it went away while the folder was read
    return total


def _room(*but: str) -> int:
    """How many bytes the store still has room for: what ``MOST_KEPT_BYTES`` leaves of all that
    is kept under its folder, the files at *but* left out. A store that is over its limit
    already has no room, and not less than none, so that a download of nothing is taken
    whether it is listed so or only turns out so."""
    return max(MOST_KEPT_BYTES - _kept_bytes(folder(), but), 0)


def _remove_what_an_interrupted_download_left(root: str, now: float) -> None:
    for path in _files_under(root):
        try:
            if (_ARRIVING.fullmatch(os.path.basename(path))
                    and now - os.path.getmtime(path) > _ARRIVING_KEPT_SECONDS):
                os.remove(path)
        except OSError:
            pass


def _taken_for_another(name: str, recorded: bool) -> bool:
    """Whether a download called *name* would be taken for another file. Windows reads a name
    without the dots and blanks it ends in, so ``fw.bin.`` would lie where ``fw.bin`` lies. A
    name of the shape an arriving download has would be removed as one by the clean-up. And
    where records are kept, a name that ends as a record does would lie where the record of
    another download lies, and that record over it."""
    return (name.rstrip(". ") != name or _ARRIVING.fullmatch(name) is not None
            or name == _RECOVERY
            or recorded and name.lower().endswith(_RECORD))


def _held_to_the_limits(name: str, size: int, most: int, room: int) -> None:
    """Refuse a download that is known to have *size* bytes when that is more than one download
    may have, or more than the store still has room for."""
    if size > most:
        raise Refused(_too_large(name, most, size))
    if size > room:
        raise Refused(_over_the_whole(name))


def _declared_length(headers) -> Optional[int]:
    """The length an answer declares for its body, or None when it declares none."""
    declared = headers.get("Content-Length") or ""
    return int(declared) if declared.isascii() and declared.isdigit() else None


class Cancelled(BaseException):
    """Leave the flash without entering a release or download retry on Exception."""


class _Stop(Protocol):
    def is_set(self) -> bool: ...


_STOP: contextvars.ContextVar[Optional[_Stop]] = contextvars.ContextVar(
    "download_stop", default=None)
_READ_WAIT_SECONDS = 0.25


@contextlib.contextmanager
def for_work(stop: _Stop):
    token = _STOP.set(stop)
    try:
        yield
    finally:
        _STOP.reset(token)


def _check_stop() -> None:
    stop = _STOP.get()
    if stop is not None and stop.is_set():
        raise Cancelled


check_stop = _check_stop


@contextlib.contextmanager
def _answer(source: Callable):
    _check_stop()
    with source() as answer:
        raw = None
        if _STOP.get() is not None and isinstance(answer, http.client.HTTPResponse):
            raw = getattr(answer.fp, "raw", None)
        if not isinstance(raw, socket.SocketIO):
            yield answer
            return
        # A timeout through SocketIO poisons its buffered reader. Keep short waits below
        # that buffer so even a partial HTTP chunk header survives a wait.
        sock = raw._sock
        timeout = sock.gettimeout()

        def receive(buffer):
            deadline = None if timeout is None else time.monotonic() + timeout
            while True:
                _check_stop()
                try:
                    return sock.recv_into(buffer)
                except TimeoutError:
                    if deadline is not None and time.monotonic() >= deadline:
                        raise

        if timeout is None or timeout > _READ_WAIT_SECONDS:
            sock.settimeout(_READ_WAIT_SECONDS)
        raw.readinto = receive
        try:
            yield answer
        finally:
            del raw.readinto
            if not raw.closed:
                sock.settimeout(timeout)


class _Pace:
    """The bytes that came in the last ``_SLOWEST_WINDOW_SECONDS``, counted by whole second so
    that what is kept stays small however many pieces come."""

    def __init__(self, now: float) -> None:
        self._began = now
        self._seconds: Deque[List[int]] = collections.deque()
        self._lately = 0

    def took(self, now: float, size: int) -> None:
        second = int(now)
        if self._seconds and self._seconds[-1][0] == second:
            self._seconds[-1][1] += size
        else:
            self._seconds.append([second, size])
        self._lately += size
        while self._seconds[0][0] <= second - _SLOWEST_WINDOW_SECONDS:
            self._lately -= self._seconds.popleft()[1]

    def too_slow(self, now: float) -> bool:
        return now - self._began >= _SLOWEST_WINDOW_SECONDS and self._lately < _SLOWEST_BYTES


def _arrive(answer, out, name: str, listed: Optional[int], most: int, room: int,
            on_line: Callable[[str], None]) -> Tuple[int, str]:
    """Write the body of *answer* into *out* as it comes, and give its length and its SHA-256.

    The body is held against the *listed* length, and where none is listed against the length
    the answer declares for itself: a read in pieces does not say that a body ended before its
    declared end (``http.client``). It has to be exactly that long. With neither it may have
    *most* bytes and what the store has *room* for. The bytes that were really read are
    counted in every case, and no more than one byte over what is allowed is read.
    """
    expected = listed
    if expected is None:
        expected = _declared_length(answer.headers)
        if expected is not None:
            _held_to_the_limits(name, expected, most, room)
    # With no space left, a one-byte read distinguishes an empty body from an overflow.
    allowed = min(most, room) if expected is None else expected
    digest, come, told = hashlib.sha256(), 0, time.monotonic()
    pace = _Pace(told)
    read = answer.read
    if _STOP.get() is not None and isinstance(answer, http.client.HTTPResponse):
        read = answer.read1
    while True:
        _check_stop()
        try:
            piece = read(min(_PIECE_BYTES, allowed - come + 1))
        except Exception:
            _check_stop()
            raise
        _check_stop()
        if not piece:
            break
        come += len(piece)
        if come > allowed:
            if expected is not None:
                raise Refused(_longer_than_listed(name))
            raise Refused(_too_large(name, most) if most <= room else _over_the_whole(name))
        _on_disk(name, out.write, piece)
        digest.update(piece)
        now = time.monotonic()
        pace.took(now, len(piece))
        if come != expected and pace.too_slow(now):
            raise Refused(_stopped_coming(name))
        if now - told >= _SAY_EVERY_SECONDS:
            told = now
            of = "so far" if expected is None else f"of {_mb(expected)} MB"
            on_line(f"[arriving] {shown(name)}: {come // MIB} MB {of}")
    if expected is not None and come != expected:
        raise Refused(_ended_early(name))
    return come, digest.hexdigest()


def read_into(source: Callable, out, name: str, most: int,
              on_line: Callable[[str], None]) -> Tuple[int, str]:
    """Write what *source* opens into *out*, a file the caller owns, as it arrives, and give
    its length and its SHA-256. Nothing is kept in the store and no record is written.

    It may have *most* bytes, and the length it declares; more is refused (``Refused``), and
    no more than one byte over is read. A download that slows below the least pace is refused
    too. Every few seconds *on_line* is told how much has come, under *name*. For work bound
    by ``for_work``, a stop is heard before and after each piece, and a read the server leaves
    waiting is cut within ``_READ_WAIT_SECONDS`` (``_answer``); it leaves by ``Cancelled``."""
    with _answer(source) as answer:
        arrived = _arrive(answer, out, name, None, most, most, on_line)
    _check_stop()
    return arrived


def whole(source: Callable, name: str, most: int) -> bytes:
    """A small answer, whole: what *source* opens, when it has *most* bytes at most. A larger
    one is refused, and no more than one byte over *most* is read of it."""
    out = io.BytesIO()
    read_into(source, out, name, most, lambda _line: None)
    return out.getvalue()


def keep(source: Callable, path: str, address: str, said: Said, most: int,
         on_line: Callable[[str], None], *, image_root: str | None = None,
         unique_member: str = "") -> Record:
    """Write what *source* opens to *path* as it arrives, and give the record of it.

    *source* opens what is read: an answer of the network, or a member of an archive. It is
    opened only when the size that *said* lists is within the limits, so a download that is
    listed as too large costs no request. The limits are *most* bytes for this download, and
    ``MOST_KEPT_BYTES`` for all the store keeps, the file whose place it takes left out.
    A drive image or companion in a child of ``image_root`` has a record too, but only
    the per-file limit applies there.

    The bytes go into a file of another name in the same folder, for the person's account
    only. In the store its record is written beside it under that name: *address*, what
    arrived, and what was *said*. Once every byte has come, the file and its record get their
    names and take the places of the file that has the name already and of its record
    (``_put_in_place``). A download that is refused or fails before replacement removes its
    incoming file where the system permits, and the file kept before stays with its record. If
    replacement and rollback both fail, the older file remains in the recovery folder and its
    name cannot be used until it is restored. An interrupted incoming file older than an hour
    is removed first, before the room is counted.

    Raises ``Refused`` for a download over a limit, for one that is not as long as it was
    listed or declared, for one that has not the digest the release lists for it or the
    SHA-256 its profile pins, and for what the disk does not let be done. What the network
    raises goes on as it is.
    """
    folder_, name = os.path.split(path)
    if image_root is None:
        recorded = keeps_records(folder_)
    else:
        parent = os.path.dirname(os.path.abspath(folder_))
        if (not name or _as_written(parent) != _as_written(image_root)
                or _as_written(os.path.dirname(os.path.realpath(folder_)))
                != _as_written(os.path.realpath(image_root))
                or os.path.islink(folder_) or os.path.isjunction(folder_)
                or not os.path.isdir(folder_)):
            raise Refused(not_a_name(name))
        recorded = True
    if _taken_for_another(name, recorded):
        raise Refused(not_a_name(name))
    with _recovery_lock(path):
        _reconcile(path)
    _remove_what_an_interrupted_download_left(
        folder() if image_root is None else image_root, time.time())
    room = _room(path) if image_root is None else most
    if said.size is not None:
        _held_to_the_limits(name, said.size, most, room)
    arriving = _arriving_in(folder_)
    try:
        with _answer(source) as answer:
            out = _on_disk(name, open, arriving, "wb")
            try:
                kept_files.secure_file(arriving)
                size, sha256 = _arrive(answer, out, name, said.size, most, room, on_line)
            except BaseException:
                # Closing can flush buffered data and fail again on a full disk. Preserve the
                # original download error.
                with contextlib.suppress(OSError):
                    out.close()
                raise
            _on_disk(name, out.close)
        if said.digest and said.digest != "sha256:" + sha256 or said.pin and said.pin != sha256:
            raise Refused(_not_the_file_listed(name))
        # Other downloads may have used space since the last count. Include both completed and
        # in-progress files.
        if image_root is None and size > _room(path, arriving):
            raise Refused(_over_the_whole(name))
        record = Record(str(address), sha256, size, time.strftime("%Y%m%d_%H%M%S"),
                        said.digest, said.updated_at, said.chip, said.label, said.archive,
                        said.firmware, said.release, said.build, unique_member)
        if recorded:
            _on_disk(name, _write_record, arriving, record)
        _check_stop()
        _on_disk(name, _put_in_place, arriving, path, recorded)
    except BaseException:
        for left in (arriving, arriving + _RECORD):
            with contextlib.suppress(OSError):
                os.remove(left)
        raise
    return record


def _arriving_in(folder_: str) -> str:
    """A name in *folder_* for a file that is not in its place yet."""
    return os.path.join(folder_, secrets.token_hex(8) + ".part")


def _put_in_place(arriving: str, path: str, recorded: bool) -> None:
    """Give the download at *arriving* the name *path*, and where records are kept its record
    the name of *path*'s record. An older file is moved into the recovery folder first. A
    failed install puts it back; if that move also fails, the older bytes remain recoverable
    beside the old record, and the name is refused until restoration."""
    with _recovery_lock(path):
        _reconcile(path)
        had = os.path.isfile(path)
        aside = _recovery_path(path)
        if had:
            recovery_dir = os.path.dirname(aside)
            os.makedirs(recovery_dir, exist_ok=True)
            kept_files.secure_dir(recovery_dir)
            try:
                _replace(path, aside)
            except BaseException:
                _remove_empty_recovery_dir(aside)
                raise
        try:
            _replace(arriving, path)
            if recorded:
                _replace(arriving + _RECORD, path + _RECORD)
        except BaseException:
            if had:
                try:
                    _replace(aside, path)
                except OSError as exc:
                    raise Refused(f"{os.path.basename(path)} could not be replaced. The older "
                                  "copy is saved for recovery. This download cannot be used "
                                  "yet.") from exc
                _remove_empty_recovery_dir(aside)
            else:
                with contextlib.suppress(OSError):
                    os.remove(path)
            raise
        if had:
            with contextlib.suppress(OSError):
                os.remove(aside)
            _remove_empty_recovery_dir(aside)
