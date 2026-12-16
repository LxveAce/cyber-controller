"""Local history of Start requests, including those the server never answered."""
from __future__ import annotations

import json
import re
import secrets
import stat
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import Literal, NotRequired, TypedDict, TypeGuard

from src.core.field import files
from src.security.file_lock import advisory_lock

LIMIT = 1024
_MAX_BYTES = 192 * LIMIT
_lock = Lock()


class Full(Exception):
    """Every slot in the local history is in use."""


class Unavailable(Exception):
    """The history could not be read or saved safely."""


class Attempt(TypedDict):
    name: str
    requested_at: int


Outcome = Literal["started", "refused", "failed"]


class StartRequest(Attempt):
    request_id: NotRequired[str]
    outcome: NotRequired[Outcome | Literal["unanswered"]]


class History(TypedDict):
    requests: list[StartRequest]
    last_refusal: Attempt | None


def _valid_attempt(row: object) -> TypeGuard[dict]:
    if not isinstance(row, dict) or not {"name", "requested_at"} <= row.keys():
        return False
    name, when = row["name"], row["requested_at"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
        return False
    return (name.lower() not in {"list", "start", "stop"}
            and type(when) is int and 0 <= when <= 253_402_300_799)


def _valid_request(row: object) -> bool:
    if not _valid_attempt(row):
        return False
    if len(row) == 2:
        return True  # Earlier versions saved no outcome.
    return (row.keys() == {"name", "requested_at", "request_id", "outcome"}
            and isinstance(row["request_id"], str)
            and re.fullmatch("[0-9a-f]{32}", row["request_id"]) is not None
            and row["outcome"] in ("unanswered", "started", "refused", "failed"))


class Ledger:
    def __init__(self, path: Path):
        self._path = path

    def _load(self) -> History:
        try:
            try:
                info = self._path.lstat()
            except FileNotFoundError:
                return History(requests=[], last_refusal=None)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Unavailable
            with self._path.open("rb") as stream:
                data = stream.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES:
                raise Unavailable
            saved = json.loads(data.decode("utf-8"))
        except (OSError, ValueError, RecursionError) as error:
            raise Unavailable from error
        if isinstance(saved, list):
            saved = History(requests=saved, last_refusal=None)
        if not isinstance(saved, dict) or saved.keys() != {"requests", "last_refusal"}:
            raise Unavailable
        rows, refused = saved["requests"], saved["last_refusal"]
        if not isinstance(rows, list) or len(rows) > LIMIT or not all(map(_valid_request, rows)):
            raise Unavailable
        ids = [row["request_id"] for row in rows if "request_id" in row]
        if len(set(ids)) != len(ids):
            raise Unavailable
        if refused is not None and (
            len(rows) != LIMIT or not _valid_attempt(refused) or len(refused) != 2
        ):
            raise Unavailable
        return saved

    def _save(self, history: History) -> None:
        data = json.dumps(history, separators=(",", ":")).encode("utf-8")
        if len(data) > _MAX_BYTES:
            raise Unavailable
        try:
            files.atomic_write_private(self._path, data)
        except (OSError, ValueError) as error:
            raise Unavailable from error

    @contextmanager
    def _locked(self) -> Iterator[History]:
        # Atomic replacement changes the history file itself, so lock a stable sibling.
        lock_path = self._path.with_name(self._path.name + ".lock")
        with _lock, advisory_lock(lock_path) as held:
            if not held:
                raise Unavailable
            yield self._load()

    def snapshot(self) -> History:
        with self._locked() as history:
            return history

    def read(self) -> list[StartRequest]:
        return self.snapshot()["requests"]

    def _require_room(self, history: History, name: str) -> None:
        if len(history["requests"]) >= LIMIT:
            refused = Attempt(name=name, requested_at=int(time.time()))
            if not _valid_attempt(refused):
                raise Unavailable
            history["last_refusal"] = refused
            self._save(history)
            raise Full

    def check_room(self, name: str) -> None:
        with self._locked() as history:
            self._require_room(history, name)

    def record(self, name: str) -> str:
        """Reserve a place before sending Start. A lost reply needs no further write."""
        with self._locked() as history:
            self._require_room(history, name)
            request_id = secrets.token_hex(16)
            row = StartRequest(name=name, requested_at=int(time.time()),
                               request_id=request_id, outcome="unanswered")
            if not _valid_request(row):
                raise Unavailable
            history["requests"].append(row)
            self._save(history)
            return request_id

    def resolve(self, request_id: str, outcome: Outcome) -> None:
        with self._locked() as history:
            for row in history["requests"]:
                if row.get("request_id") == request_id and row["outcome"] == "unanswered":
                    row["outcome"] = outcome
                    self._save(history)
                    return
            raise Unavailable
