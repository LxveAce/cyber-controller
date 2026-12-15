"""Field stores and bounded views of live data."""

import os
import shutil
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


def append_lines(path: Path, lines: list[str]) -> int:
    """Append one UTF-8 line per item and return the number of lines."""
    data = "".join(line.rstrip("\r\n") + "\n" for line in lines)
    append_bytes(path, data.encode("utf-8"))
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
    if os.name == "nt":
        part_path.rename(final_path)
    else:
        # POSIX rename would overwrite a competing writer's file.
        os.link(part_path, final_path)
        part_path.unlink()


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
