"""Firmware files a person brings: where they are kept, and what is known of each.

A file comes in as the bytes of a request and is written into a folder of the app's own, for
the person's account only. It is asked for by the name it is kept under. What it is, the app
reads from the file itself each time it is asked (``firmware_file``): nothing is kept beside
a file that could come to say another thing than the file does.

Nothing of a file leaves this computer.
"""

from __future__ import annotations

import os
import secrets
import time
from contextlib import contextmanager
from typing import Callable, List, Optional

from src.core import firmware_file, kept_files

_STORE = kept_files.Kept("firmware-files")
#: The largest file that is taken. The boards in the app's list have 4 to 16 MB of flash, and
#: parts with 32 MB exist. A whole image is as large as the flash it is for at most.
MOST_BYTES = 64 * 1024 * 1024
_CHUNK_BYTES = 64 * 1024
#: The longest name a file is kept under, without its ending.
_LONGEST_NAME = 80
#: A file that is still arriving ends in this, and is no file of the store until it is whole.
_ARRIVING = ".part"
#: How long what an interrupted arrival left is kept before the next arrival removes it.
_ARRIVING_KEPT_SECONDS = 3600
#: The files this run of the app is writing as they arrive. A slow sender leaves its file
#: unchanged for long, so it is never removed as one an interrupted arrival left, however old
#: it looks.
_ARRIVING_HERE: set = set()


class NotTaken(Exception):
    """A file was not taken into the store. What it says is for the person."""


class NotWritten(Exception):
    """A file that arrived could not be written to the disk, so it was not taken into the
    store. What it says is for the person."""


#: A file was not deleted, because the system refused. What it says is for the person.
NotDeleted = kept_files.NotDeleted


def folder() -> str:
    """The folder the files are kept in: ``firmware-files`` in the app's own folder. It is made
    on first use, for the person's account only."""
    return _STORE.folder()


def path_of(name) -> Optional[str]:
    """The path of the file kept as *name*, or None when the store has none. A name is the name
    of a file in the store and nothing else (``kept_files.Kept.path_of``)."""
    return _STORE.path_of(name)


def delete(name) -> bool:
    """Remove the file kept as *name*. False when the store has no such file. Raises
    ``NotDeleted`` when the system does not let the file go, as Windows does while a flash is
    written from it."""
    return _STORE.delete(name)


def _read(path: str) -> firmware_file.FirmwareFile:
    try:
        with open(path, "rb") as file:
            return firmware_file.read(file.read(firmware_file.HEAD))
    except OSError:
        return firmware_file.FirmwareFile(firmware_file.UNKNOWN, found="a file that cannot be read")


def what_is(name) -> Optional[firmware_file.FirmwareFile]:
    """What the file kept as *name* says it is, or None when the store has no such file."""
    path = path_of(name)
    return None if path is None else _read(path)


def known() -> List[dict]:
    """Every file in the store as a page or a script is told of it, the newest first: its name,
    its size, when it arrived, and what it says it is. No path is given. A file that is
    deleted while the list is made is left out of it."""
    rows = []
    for name in os.listdir(folder()):
        path = path_of(name)
        if path is None:
            continue
        what = _read(path)
        try:
            there = os.stat(path)
        except OSError:
            continue
        rows.append({"name": name, "size": there.st_size, "arrived": int(there.st_mtime),
                     "kind": what.kind, "chip": what.chip, "project": what.project,
                     "version": what.version, "found": what.found})
    return sorted(rows, key=lambda row: (row["arrived"], row["name"]), reverse=True)


def _stem(name) -> str:
    """What a file is kept under, for the name it came with: the last part of that name, made
    safe, without one ``.bin`` at its end, and no longer than a name is let be."""
    last = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = kept_files.safe_name(last).rstrip(".")
    if stem.lower().endswith(".bin"):
        stem = stem[:-4]
    return stem.strip(".")[:_LONGEST_NAME] or "firmware"


def _remove_what_an_interrupted_arrival_left(here: str, now: float) -> None:
    """What the system refuses here is left for a later arrival."""
    try:
        names = os.listdir(here)
    except OSError:
        return
    for name in names:
        path = os.path.join(here, name)
        try:
            if (name.endswith(_ARRIVING) and path not in _ARRIVING_HERE
                    and now - os.path.getmtime(path) > _ARRIVING_KEPT_SECONDS):
                os.remove(path)
        except OSError:
            pass


@contextmanager
def _on_the_disk():
    """What the system refuses in here is a file that could not be written to the disk. The
    refusal says the system's reason, and not the path the system gave with it."""
    try:
        yield
    except OSError as refused:
        raise NotWritten("The file could not be written to the disk, so nothing of it was kept. "
                         f"The system said: {refused.strerror}.") from None


def take(name, length: int, read: Callable[[int], bytes]) -> str:
    """Write a file of *length* bytes into the store as it arrives, and give the name it is kept
    under.

    *read* gives the next bytes, as many as it is asked for at most, and nothing when there
    are no more. The file is written as it comes and is never held whole. It is a file of the
    store only once every byte has arrived: one that stops before that leaves nothing. Then a
    name is held for it, which no other arrival is given and under which no file is, and it is
    moved onto that name.

    Raises ``NotTaken``, with nothing read, for a file of no bytes and for one larger than
    ``MOST_BYTES``. Raises it for a file that stops before its end, and for a reader that
    gives what it was not asked for. Raises ``NotWritten`` when the system refuses the store's
    folder or what arrived, a full disk for example. What *read* itself raises is handed on as
    it is. In each case nothing of the file is left in the store.
    """
    if type(length) is not int or length <= 0:
        raise NotTaken("The file is empty.")
    if length > MOST_BYTES:
        raise NotTaken(f"The file has {length} bytes. The largest that is taken has "
                       f"{MOST_BYTES}, which is {MOST_BYTES // (1024 * 1024)} MB.")
    with _on_the_disk():
        here = folder()
    _remove_what_an_interrupted_arrival_left(here, time.time())
    arriving = os.path.join(here, secrets.token_hex(8) + _ARRIVING)
    _ARRIVING_HERE.add(arriving)
    try:
        with _on_the_disk():
            f = open(arriving, "wb")
        with f:
            kept_files.secure_file(arriving)
            written = 0
            while written < length:
                asked = min(_CHUNK_BYTES, length - written)
                chunk = read(asked)
                if not isinstance(chunk, (bytes, bytearray)) or len(chunk) > asked:
                    raise NotTaken("The file did not arrive as bytes.")
                if not chunk:
                    raise NotTaken(f"The file stopped arriving after {written} of {length} "
                                   "bytes.")
                with _on_the_disk():
                    f.write(chunk)
                written += len(chunk)
            # Closed here, and not by leaving the block, so that what the disk refuses of the
            # last piece is a refusal like the others.
            with _on_the_disk():
                f.close()
        with _on_the_disk():
            kept = _STORE.take_name(_stem(name))
            try:
                os.replace(arriving, kept)
            finally:
                _STORE.let_go(kept)
    except BaseException:
        try:
            os.remove(arriving)
        except OSError:
            pass
        raise
    finally:
        _ARRIVING_HERE.discard(arriving)
    return os.path.basename(kept)
