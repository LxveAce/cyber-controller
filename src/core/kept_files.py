"""A folder of the app's own that keeps files for the person's account alone.

Backups of a board's flash are kept in one. A file in such a folder is asked for by its name,
and a name is the name of a file in that folder and nothing else: no caller hands a path in,
and no page is handed one.
"""

from __future__ import annotations

import contextlib
import errno
import math
import os
import re
import threading
import time
import uuid
from typing import NamedTuple, Optional

import psutil

#: The names Windows keeps for its devices (Microsoft, "Naming Files, Paths, and Namespaces").
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9\u00b9\u00b2\u00b3]",
                     re.IGNORECASE)
#: What the marker that holds a name ends in. No file of a kept folder ends in it, so a marker
#: is never listed, opened or deleted as one.
_MARKER = ".taken"
#: How old a marker is before it is taken for one that a program which ended left behind.
_MARKER_KEPT_SECONDS = 24 * 3600
_HOLD_NAME_LOCK = threading.Lock()
_HELD_CLAIMS: set[bytes] = set()
#: The file of a folder whose lock holds the folder's names while a save decides what a name
#: may replace and moves its file onto it. It ends in no kept file's ending and no marker's.
NAMES_LOCK = "names.lock"
#: How long a save waits for the names of a folder. A save holds them for a listing and one
#: move. The product's other lock of a shared file, ``advisory_lock``, waits about as long:
#: the system's own wait of ten tries one second apart.
NAMES_WAIT_SECONDS = 10.0
#: How often a save that found the names held asks again.
_NAMES_TRY_EVERY = 0.05
#: The same names, held against the other threads of this process.
_NAMES_IN_PROCESS = threading.Lock()
#: What Windows gives when a program has the file open (ERROR_SHARING_VIOLATION): "The process
#: cannot access the file because it is being used by another process". To put a file in the
#: place of such a one gives another code, the one of a file that may not be written.
IN_USE = 32


#: The folders this run of the app has kept to the person's account already.
_KEPT_TO_THE_ACCOUNT: set = set()


class NotDeleted(Exception):
    """A kept file was not deleted, because the system refused. What it says is for the
    person."""


class NamesBusy(Exception):
    """Another save held the names of the folder for longer than a save waits."""


class MarkNotCleared(Exception):
    """A dead holder's marker could not be removed."""

    def __init__(self, system_words: str | None):
        self.system_words = system_words
        super().__init__("A dead holder's marker could not be removed.")


def is_device_name(name: str) -> bool:
    """True for a file name that Windows can take for a device: one of its device names, by
    itself or with anything after a dot.

    On Windows 10 and before such a name is the device, in any folder and with any ending:
    ``COM3.bin`` is the serial port COM3, and to ask whether a file of that name is there is
    to open the port. Windows 11 takes a name with an ending for a file. No name of this kind
    names a kept file on any system, and none is asked of the system.
    """
    return bool(_DEVICE.fullmatch(str(name).split(".", 1)[0].rstrip(" ")))


def remove_file(path: str, name: str) -> bool:
    """Remove the file at *path*, which is called *name*. False when it is not there.

    Raises ``NotDeleted`` when the system does not let the file go. Windows refuses for as long
    as a program has the file open, and only then do the words say that it is in use and can
    be deleted later.
    """
    try:
        os.remove(path)
    except FileNotFoundError:
        return False
    except OSError as refused:
        why = (f"{name} is in use, so it was not deleted. It can be deleted when that is done."
               if getattr(refused, "winerror", None) == IN_USE else
               f"{name} was not deleted.")
        raise NotDeleted(f"{why} The system said: {refused.strerror}.") from None
    return True


def safe_name(text: str) -> str:
    """*text* as a part of a file's name: letters, digits, dash, underscore and dot stay, and
    every other sign becomes an underscore. No part made this way leads out of a folder."""
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in text)


def secure_dir(path: str) -> None:
    """Keep a folder to the person's account: 0o700 on POSIX, an owner-only NTFS ACL on Windows.

    What is kept in such a folder can hold secrets. A whole flash holds the NVS partition, with
    Wi-Fi names and passwords in it. Under the usual umask a new folder is 0755, and a second
    account on the same machine could read what is in it. Best effort: a machine where this
    cannot be done still gets its folder."""
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass  # no POSIX permissions here (Windows): the ACL below is what holds there
    try:
        from src.security.win_acl import secure_dir
        secure_dir(path)
    except Exception:
        pass


def secure_file(path: str) -> None:
    """Keep a file to the person's account: 0o600 on POSIX, an owner-only NTFS ACL on Windows.
    Without it a new file is 0644 under the usual umask. Best effort, as for the folder."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    try:
        from src.security.win_acl import restrict_to_current_user
        restrict_to_current_user(path)
    except Exception:
        pass


def _parse_holder(owner: bytes) -> tuple[int, float] | None:
    """Read either the older process mark or one claim's process mark."""
    try:
        parts = owner.decode("ascii").split(":")
        if len(parts) not in (2, 3):
            return None
        if len(parts) == 3 and not re.fullmatch(r"[0-9a-f]{32}", parts[2]):
            return None
        pid, started = int(parts[0]), float(parts[1])
        return (pid, started) if pid > 0 and math.isfinite(started) else None
    except (ValueError, UnicodeError):
        return None


def _holder_alive(owner: bytes) -> bool:
    """Whether the process that made a marker is still the same live process."""
    holder = _parse_holder(owner)
    if holder is None:
        return False
    try:
        pid, started = holder
        return psutil.Process(pid).create_time() == started
    except psutil.AccessDenied:
        return True
    except psutil.NoSuchProcess:
        return False


def _names_a_holder(owner: bytes) -> bool:
    return _parse_holder(owner) is not None


def new_owner_mark() -> bytes:
    """A live process and one claim of it, unique even among its threads."""
    return f"{os.getpid()}:{psutil.Process().create_time()}:{uuid.uuid4().hex}".encode("ascii")


def _own_ended_claim(owner: bytes) -> bool:
    """An ended claim of this process. Read only while _HOLD_NAME_LOCK is held."""
    holder = _parse_holder(owner)
    return (holder is not None and owner.count(b":") == 2
            and holder == (os.getpid(), psutil.Process().create_time())
            and owner not in _HELD_CLAIMS)


def _claim_alive(owner: bytes) -> bool:
    """Liveness of a marker, including this process's own claim. Requires the lock."""
    return not _own_ended_claim(owner) and _holder_alive(owner)


def end_name_claim(owner: bytes) -> None:
    """End a save's claim, including when another process moved its marker aside."""
    with _HOLD_NAME_LOCK:
        _HELD_CLAIMS.discard(owner)


def _retire_marker(marker: str, seen: bytes) -> bool:
    """Move a dead mark aside; retire it only if it is still the mark we read.

    The moved name ends in .taken for the old-marker sweep, but cannot be a kept file's
    name or a hold on one: it has a recovery suffix before .taken.
    """
    moved = marker + ".recover-" + uuid.uuid4().hex + _MARKER
    try:
        with open(marker, "rb") as fh:
            if fh.read(80) != seen:
                return False
    except FileNotFoundError:
        return False
    try:
        os.rename(marker, moved)
    except FileNotFoundError:
        return False
    with open(moved, "rb") as fh:
        actual = fh.read(80)
    if actual != seen:
        try:
            with open(marker, "xb") as fh:
                fh.write(actual)
        except FileExistsError:
            pass
        os.remove(moved)
        return False
    os.remove(moved)
    return True


def _sweep_markers_locked(folder: str, now: float) -> None:
    """Retire old markers and this process's ended claims, at any age."""
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        marker = os.path.join(folder, name)
        try:
            if not name.endswith(_MARKER):
                continue
            with open(marker, "rb") as held:
                seen = held.read(80)
            if (not _own_ended_claim(seen)
                    and now - os.path.getmtime(marker) <= _MARKER_KEPT_SECONDS):
                continue
            if not _claim_alive(seen):
                _retire_marker(marker, seen)
        except OSError:
            pass


def _remove_old_markers(folder: str, now: float) -> None:
    """Sweep markers while guarding this process's live-claim set."""
    with _HOLD_NAME_LOCK:
        _sweep_markers_locked(folder, now)


def _lock_once(fd: int) -> bool | None:
    """Lock the first byte of *fd* without waiting: True when it is locked now, False when
    another handle holds it, None when the system gives no such lock here."""
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:
        return None
    except OSError as refused:
        return False if refused.errno in (errno.EACCES, errno.EAGAIN) else None
    return True


def _unlock(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def names_locked(folder: str, *, clock=time.monotonic, sleep=time.sleep):
    """Hold the names of *folder* for the body, against threads of this process and against
    other copies of the app. While another save holds them this waits, and raises
    ``NamesBusy`` once *clock* has passed ``NAMES_WAIT_SECONDS``.

    The lock is the system's, on ``NAMES_LOCK`` in the folder, and the system lets it go when
    its process ends, however it ends. The file is never removed: a lock on a file that is
    removed and made again would be a lock on two files. Where the system gives no such lock
    (no call for it, a lock file that cannot be made, a refusal that is not "held"), the body
    runs under the lock of this process alone, as a save did before the folder had a lock.
    Markers that a stopped program left a day ago go first, as when a name is taken.
    """
    _remove_old_markers(folder, time.time())
    try:
        fd = os.open(os.path.join(folder, NAMES_LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        fd = None
    try:
        end = clock() + NAMES_WAIT_SECONDS
        while True:
            if _NAMES_IN_PROCESS.acquire(blocking=False):
                try:
                    held = None if fd is None else _lock_once(fd)
                    if held is not False:
                        try:
                            yield
                        finally:
                            if held:
                                with contextlib.suppress(OSError):
                                    _unlock(fd)
                        return
                finally:
                    _NAMES_IN_PROCESS.release()
            if clock() >= end:
                raise NamesBusy()
            sleep(_NAMES_TRY_EVERY)
    finally:
        if fd is not None:
            os.close(fd)


class Kept(NamedTuple):
    """One such folder: its name inside the app's own folder, and what the name of a file in
    it ends in."""

    name: str
    ending: str = ".bin"

    def folder(self) -> str:
        """The folder's path. It is made on first use, for the person's account only.

        Keeping a path to one account starts a program on Windows, and this is asked with
        every name that is looked up. So it is done when this run of the app first asks for
        the folder, and again whenever the folder has to be made."""
        d = os.path.join(os.path.expanduser("~"), ".cyber-controller", self.name)
        if d not in _KEPT_TO_THE_ACCOUNT or not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
            secure_dir(d)
            _KEPT_TO_THE_ACCOUNT.add(d)
        return d

    def take_name(self, stem: str) -> str:
        """Hold a name in the folder for a new file named for *stem*, and give that file's path.

        The name is held by a marker beside the file, made in the way that fails when the
        marker is there. A name is free when neither its file nor its marker is there, so it is
        given once, also to two that ask at the same moment. A name that is not free gets a
        number after it, and one that a device has gets an underscore before it.

        Nothing is made under the name itself, so until the one who asked puts its file there
        the folder has no file of that name to list, open or delete. ``let_go`` removes the
        marker once the file is in place or the work failed. A marker left by a stopped program
        is removed after a day; a live holder keeps its name however long it writes.
        """
        if is_device_name(stem):
            stem = "_" + stem
        folder = self.folder()
        _remove_old_markers(folder, time.time())
        count, path = 1, os.path.join(folder, stem + self.ending)
        while True:
            try:
                with open(path + _MARKER, "xb") as fh:
                    fh.write(f"{os.getpid()}:{psutil.Process().create_time()}".encode("ascii"))
            except FileExistsError:
                pass
            else:
                # The file is looked for once the marker is made: one that another taker put in
                # place a moment before it let go of the name is seen then.
                if not os.path.lexists(path):
                    return path
                os.remove(path + _MARKER)
            count += 1
            path = os.path.join(folder, f"{stem}_{count}{self.ending}")

    def hold_name(self, stem: str, *, owner: bytes | None = None) -> str:
        """Hold the exact name for *stem*, including when its file is already there.

        Another holder gets FileExistsError instead of waiting or choosing a numbered name.
        The caller lets go of the returned path after its move or refusal.
        """
        with _HOLD_NAME_LOCK:
            if is_device_name(stem):
                stem = "_" + stem
            folder = self.folder()
            _sweep_markers_locked(folder, time.time())
            path = os.path.join(folder, stem + self.ending)
            marker = path + _MARKER
            claim_owner = owner if owner is not None else new_owner_mark()

            def claim():
                with open(marker, "xb") as fh:
                    fh.write(claim_owner)
                _HELD_CLAIMS.add(claim_owner)

            try:
                claim()
            except FileExistsError:
                try:
                    with open(marker, "rb") as fh:
                        earlier = fh.read(80)
                except FileNotFoundError:
                    claim()
                    return path
                except OSError as refused:
                    raise MarkNotCleared(refused.strerror) from None
                if _names_a_holder(earlier):
                    if _claim_alive(earlier):
                        raise
                else:
                    try:
                        young = time.time() - os.path.getmtime(marker) <= _MARKER_KEPT_SECONDS
                    except FileNotFoundError:
                        claim()
                        return path
                    except OSError as refused:
                        raise MarkNotCleared(refused.strerror) from None
                    if young:
                        raise
                try:
                    retired = _retire_marker(marker, earlier)
                except OSError as refused:
                    raise MarkNotCleared(refused.strerror) from None
                if not retired and os.path.lexists(marker):
                    raise FileExistsError(marker)
                claim()
            return path

    def holds_name(self, path: str, owner: bytes) -> bool:
        """Whether this claim still owns the marker before it moves a file."""
        try:
            with open(path + _MARKER, "rb") as fh:
                return fh.read(len(owner) + 1) == owner
        except OSError:
            return False

    def let_go(self, path: str) -> None:
        """Let go of the name *path* was held for, by removing its marker. A marker the system
        does not let go of stays, and a later taker removes it once it is a day old."""
        try:
            os.remove(path + _MARKER)
        except OSError:
            pass

    def path_of(self, name) -> Optional[str]:
        """The path of the file called *name* in the folder, or None when it has none.

        A name is the name of a file in the folder and nothing else. One with a folder or a
        drive in it, one that does not end as the folder's files do, a folder and a link name
        no file. Neither does a name a device has, nor one with a colon in it, which on
        Windows names a stream of another file. For those two the system is not asked.
        """
        name = str(name)
        if not name.endswith(self.ending) or name != os.path.basename(name):
            return None
        if ":" in name or is_device_name(name):
            return None
        path = os.path.join(self.folder(), name)
        return path if os.path.isfile(path) and not os.path.islink(path) else None

    def delete(self, name, *beside: str) -> bool:
        """Remove the file called *name*, and with it the files that lie beside it under its
        own name with each of *beside* after it. False when the folder has no such file.

        Raises ``NotDeleted`` when the system does not let the file go, and then nothing is
        removed. Windows refuses for as long as a program has the file open, and esptool
        keeps a file open until it has written it to a board. Only then do the words say that
        it is in use and can be deleted later.
        """
        path = self.path_of(name)
        if path is None or not remove_file(path, name):
            return False
        for ending in beside:
            try:
                os.remove(path + ending)
            except OSError:
                pass
        return True
