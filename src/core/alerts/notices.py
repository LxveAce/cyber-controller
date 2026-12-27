"""Public notice data and the in-memory history of recorder and workspace events."""

import logging
import time
from dataclasses import dataclass, replace
from threading import Lock
from typing import Literal
from uuid import uuid4

Severity = Literal["urgent", "warning", "notice"]
State = Literal["new", "shown", "silenced", "dismissed", "acknowledged", "cleared", "ended"]
KINDS: dict[str, Severity] = {
    "save_failed": "urgent", "battery_failed": "urgent", "evidence_failed": "urgent",
    "start_failed": "urgent", "stop_all": "urgent", "board_lost": "urgent",
    "storage": "warning", "fix_lost": "warning", "battery_saved": "warning",
    "detection": "notice", "flood": "notice", "stop": "notice",
}


@dataclass(frozen=True)
class Notice:
    id: str
    kind: str
    severity: Severity
    state: State
    message: str
    category: str | None
    confidence: str | None
    priority: int
    sources: tuple[str, ...]
    first: float
    last: float
    at: float
    count: int
    peak: float | None


@dataclass(frozen=True)
class Total:
    category: str
    notices: int
    held: int
    reports: int


@dataclass(frozen=True)
class Tally:
    phase: Literal["live", "finishing", "ended", "incomplete", "discarded"]
    started: float
    ended: float | None
    rows: tuple[Total, ...]
    evicted: int
    dropped: int
    delayed: int
    missed: int
    errors: int


@dataclass(frozen=True)
class WatchNotices:
    rows: tuple[Notice, ...] = ()
    current: Tally | None = None
    previous: Tally | None = None
    temporary: bool = False
    scheduled_until: str | None = None
    temporary_until: float = 0


def tell(book, method, *args, **kwargs) -> None:
    if book is None:
        return
    try:
        getattr(book, method)(*args, **kwargs)
    except Exception:
        logging.getLogger(__name__).exception("Could not record notice via %s", method)


class NoticeBook:
    def __init__(self, *, clock=time.time):
        self._clock = clock
        self._lock = Lock()
        self._rows: dict[str, Notice] = {}
        self._ports: dict[str, str] = {}
        self._lost = 0

    def rows(self) -> tuple[tuple[Notice, ...], int]:
        with self._lock:
            return tuple(self._rows.values()), self._lost

    def _put(self, row):
        if row.id not in self._rows and len(self._rows) == 64:
            def rank(item):
                if item.state in ("cleared", "ended"):
                    return 0
                return 1 if item.state == "acknowledged" else 2

            oldest = min(self._rows.values(), key=rank)
            self._rows.pop(oldest.id)
            self._ports.pop(oldest.id, None)
            self._lost += 1
        self._rows[row.id] = row

    def _event(self, kind, message, source, now):
        row = Notice(uuid4().hex, kind, KINDS[kind], "ended" if kind == "stop" else "new",
                     message, None, None, 0, (source,), now, now, now, 1, None)
        self._put(row)
        return row.id

    def event(self, kind, label=""):
        message = {
            "stop_all": "STOP ALL requested. Check Stop results. A write does not confirm a stop.",
            "stop": f"Stop requested · {label}. Check its result.",
            "start_failed": "Cannot start the recording.",
        }[kind]
        now = self._clock()
        with self._lock:
            if kind == "stop_all":
                for row in self._rows.values():
                    if row.kind == kind and row.state == "new":
                        self._rows[row.id] = replace(row, state="ended", last=now)
            self._event(kind, message, "Recorder" if kind == "start_failed" else "Workspace", now)

    def board(self, port, *, here):
        now = self._clock()
        with self._lock:
            if here:
                for key, lost in tuple(self._ports.items()):
                    if port == lost:
                        self._rows[key] = replace(self._rows[key], state="cleared", last=now)
                        self._ports.pop(key)
            else:
                key = self._event("board_lost", "Board disconnected. Check Devices.", "Devices", now)
                self._ports[key] = port

    def warning(self, id, kind, message, *, first, at, state):
        now = self._clock()
        with self._lock:
            old = self._rows.get(id)
            last = at if old is None and state == "new" else now
            if old and old.state == state and old.message == message:
                last = old.last
            self._put(Notice(id, kind, KINDS[kind], state, message, None, None, 0,
                             ("Recorder",), first, last, at, 1, None))
