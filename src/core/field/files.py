"""Field stores and bounded views of live data."""

import errno
import os
import secrets
import shutil
import stat
from collections import OrderedDict, deque
from collections.abc import Callable, Hashable
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import NamedTuple

try:
    from .codec import Page
except ModuleNotFoundError as exc:
    if exc.name != f"{__package__}.codec":
        raise

    class Page(NamedTuple):
        rows: list[dict]
        next_cursor: int
        dropped: int


_WINDOWS = os.name == "nt"


def sync_folder(folder: Path) -> bool:
    if _WINDOWS:
        return False
    fd = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno in (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
            return False
        raise
    finally:
        os.close(fd)
    return True


def atomic_write(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temp:
            temp.writelines((data,))
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    except BaseException:
        Path(temp.name).unlink(missing_ok=True)
        raise


def atomic_write_private(path: Path, data: bytes) -> None:
    """Publish a synced, owner-only file without exposing the contents during the write."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.parent / f".{secrets.token_hex(16)}.tmp"
    fd = _open_private_append(temp, exclusive=True)
    try:
        _write_private(fd, data)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _line_bytes(lines: list[str]) -> bytes:
    return "".join(line.rstrip("\r\n") + "\n" for line in lines).encode("utf-8")


def append_lines(path: Path, lines: list[str]) -> int:
    """Append one UTF-8 line per item and return the number of lines."""
    append_bytes(path, _line_bytes(lines))
    return len(lines)


def _open_private_append(path: Path, *, exclusive: bool = False) -> int:
    if os.name != "nt":
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        if exclusive:
            flags |= os.O_EXCL
        return os.open(path, flags, 0o600)

    import _winapi
    import msvcrt

    # Windows ignores the Unix permission bits. Exclude other opens until the
    # handle has an owner-only ACL, including when reopening an older log.
    write_dac = 0x40000
    create_new = 1
    open_always = 4
    open_reparse_point = 0x00200000
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_WRITE | write_dac, 0, 0,
                                create_new if exclusive else open_always, open_reparse_point, 0)
    try:
        return msvcrt.open_osfhandle(handle, os.O_APPEND | os.O_BINARY)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise


def _restrict_to_owner(fd: int) -> None:
    if os.name != "nt":
        os.fchmod(fd, 0o600)
        return

    import ctypes
    import msvcrt

    security = ctypes.WinDLL("advapi32", use_last_error=True)
    descriptor = ctypes.c_void_p()
    if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "D:P(A;;FA;;;OW)", 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        protected_dacl = 0x80000004
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))
        if not security.SetKernelObjectSecurity(handle, protected_dacl, descriptor):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        ctypes.windll.kernel32.LocalFree(descriptor)


def _write_private(fd: int, data: bytes) -> None:
    with os.fdopen(fd, "ab") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("private storage requires a regular file with a single link")
        _restrict_to_owner(fd)
        stream.writelines((data,))
        stream.flush()
        os.fsync(fd)


def append_private_lines(path: Path, lines: list[str]) -> int:
    """Append UTF-8 evidence lines and return their count only after syncing the file."""
    data = _line_bytes(lines)
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_private(_open_private_append(path), data)
    return len(lines)


def append_bytes(path: Path, data: bytes) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as stream:
        stream.writelines((data,))
    return len(data)


def write_at(path: Path, offset: int, data: bytes) -> None:
    if offset < 0:
        raise ValueError("negative file offset")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "r+b") as stream:
        stream.seek(offset)
        stream.writelines((data,))


def promote(part_path: Path, final_path: Path) -> None:
    """Publish a finished file without a check-then-rename race."""
    part_path = Path(part_path)
    if part_path.suffix != ".part":
        raise ValueError("expected a .part file")
    move_new(part_path, final_path)


def move_new(source: Path, dest: Path) -> None:
    """Move a file to a name nothing holds. Never replaces."""
    if os.name == "nt":
        source.rename(dest)
    else:
        # POSIX rename would overwrite a competing writer's file.
        os.link(source, dest)
        source.unlink()


def remove_tree(path: Path, *, reason: str) -> None:
    if not reason or not reason.strip():
        raise ValueError("removal needs a reason")
    shutil.rmtree(path)


def remove_file(path: Path, *, reason: str) -> None:
    if not reason or not reason.strip():
        raise ValueError("removal needs a reason")
    Path(path).unlink()


class LiveRing:
    """A cursor counts all items added, including those no longer in the ring."""

    def __init__(self, limit: int):
        if limit < 1:
            raise ValueError("ring limit must be positive")
        self._limit = limit
        self._items = deque()
        self._lock = Lock()
        self.dropped = 0

    def add(self, item) -> None:
        with self._lock:
            if len(self._items) == self._limit:
                self._items.popleft()
                self.dropped += 1
            self._items.append(item)

    def items(self) -> list:
        with self._lock:
            return list(self._items)

    def since(self, cursor: int) -> Page:
        with self._lock:
            end = self.dropped + len(self._items)
            cursor = max(0, min(cursor, end))
            start = max(0, cursor - self.dropped)
            rows = list(islice(self._items, start, None))
            return Page(rows=rows, next_cursor=end, dropped=max(0, self.dropped - cursor))

    def stats(self) -> dict:
        with self._lock:
            return {"count": len(self._items), "dropped": self.dropped}


class BoundedTable:
    """Retire the lowest-ranked existing row when admitting a new key at capacity."""

    def __init__(self, limit: int, retire_first: Callable[[dict], tuple]):
        if limit < 1:
            raise ValueError("table limit must be positive")
        self._limit = limit
        self._retire_first = retire_first
        self._rows: OrderedDict[Hashable, dict] = OrderedDict()
        self._lock = Lock()
        self.retired = 0

    def put(self, key: Hashable, row: dict) -> None:
        with self._lock:
            if key not in self._rows and len(self._rows) == self._limit:
                first = min(self._rows, key=lambda k: self._retire_first(self._rows[k]))
                self._rows.move_to_end(first, last=False)
                self._rows.popitem(last=False)
                self.retired += 1
            self._rows[key] = row

    def get(self, key: Hashable) -> dict | None:
        with self._lock:
            return self._rows.get(key)

    def rows(self) -> list[dict]:
        with self._lock:
            return list(self._rows.values())

    def stats(self) -> dict:
        with self._lock:
            return {"count": len(self._rows), "dropped": self.retired}


class LineBuffer:
    """Read LF or CRLF lines, discarding an overlong line through its next LF."""

    def __init__(self, max_line: int):
        if max_line < 1:
            raise ValueError("line limit must be positive")
        self._limit = max_line
        self._pending = bytearray()
        self._skipping = False
        self.dropped = 0

    def feed(self, data: bytes) -> list[str]:
        lines = []
        start = 0
        while start < len(data):
            newline = data.find(b"\n", start)
            end = len(data) if newline == -1 else newline
            if not self._skipping:
                # Allow one extra byte for a CR split from the following LF.
                room = self._limit + 1 - len(self._pending)
                self._pending.extend(data[start:min(end, start + room)])
                extra = len(self._pending) > self._limit and not self._pending.endswith(b"\r")
                if end - start > room or extra:
                    self.dropped += 1
                    self._skipping = True
                elif newline != -1:
                    lines.append(self._pending.removesuffix(b"\r").decode("utf-8", "replace"))
            if newline == -1:
                break
            del self._pending[:]
            self._skipping = False
            start = newline + 1
        return lines
