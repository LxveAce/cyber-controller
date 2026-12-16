"""Local history of Start requests, including those the server never answered."""
from __future__ import annotations

import json
import re
import stat
import time
from pathlib import Path
from threading import Lock
from typing import TypedDict

from src.core.field import files
from src.security.file_lock import advisory_lock

LIMIT = 1024
_MAX_BYTES = 128 * LIMIT
_lock = Lock()


class Full(Exception):
    """Every slot in the local history is in use."""


class Unavailable(Exception):
    """The history could not be read or saved safely."""


class StartRequest(TypedDict):
    name: str
    requested_at: int


def _valid(row: object) -> bool:
    if not isinstance(row, dict) or row.keys() != {"name", "requested_at"}:
        return False
    name, when = row["name"], row["requested_at"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
        return False
    return (name.lower() not in {"list", "start", "stop"}
            and type(when) is int and 0 <= when <= 253_402_300_799)


class Ledger:
    def __init__(self, path: Path):
        self._path = path

    def _load(self) -> list[StartRequest]:
        try:
            try:
                info = self._path.lstat()
            except FileNotFoundError:
                return []
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Unavailable
            with self._path.open("rb") as stream:
                data = stream.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES:
                raise Unavailable
            rows = json.loads(data.decode("utf-8"))
        except (OSError, ValueError, RecursionError) as error:
            raise Unavailable from error
        if not isinstance(rows, list) or len(rows) > LIMIT or not all(map(_valid, rows)):
            raise Unavailable
        return rows

    def read(self) -> list[StartRequest]:
        with _lock:
            return self._load()

    def _with_room(self) -> list[StartRequest]:
        rows = self._load()
        if len(rows) >= LIMIT:
            raise Full
        return rows

    def check_room(self) -> None:
        with _lock:
            self._with_room()

    def record(self, name: str) -> None:
        # Atomic replacement changes the history file itself, so lock a stable sibling.
        lock_path = self._path.with_name(self._path.name + ".lock")
        with _lock, advisory_lock(lock_path) as held:
            if not held:
                raise Unavailable
            rows = self._with_room()
            row = StartRequest(name=name, requested_at=int(time.time()))
            if not _valid(row):
                raise Unavailable
            rows.append(row)
            try:
                files.atomic_write_private(self._path, json.dumps(rows).encode("utf-8"))
            except (OSError, ValueError) as error:
                raise Unavailable from error
