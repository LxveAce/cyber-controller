"""Observe the file this copy started from, independently of release checks."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from src import version
from src.core import self_update

_MAX_SOURCE = 64 * 1024
_REASONS = {
    "same": "The program file has not changed since this app started.",
    "settling": "The program file is changing.",
    "changed": ("The program file was replaced or rewritten after this app started. "
                "This app still runs the earlier one."),
    "missing": "The program file is no longer where it was started from.",
    "unreadable": "The program file could not be checked.",
    "unsupported": "This copy's layout is not known, so it is not watched.",
}


@dataclass(frozen=True)
class Observation:
    state: str
    observed: str
    reason: str

    @classmethod
    def at(cls, state: str, when: datetime) -> Observation:
        observed = when.astimezone(timezone.utc).isoformat(timespec="seconds")
        return cls(state, observed, _REASONS[state])


@dataclass(frozen=True)
class _Facts:
    device: int
    number: int
    size: int
    modified: int
    source: bytes | None


class InstalledChange:
    @classmethod
    def capture(cls, *, kind=None, path=None, stat=os.stat, monotonic=time.monotonic,
                wall_clock=lambda: datetime.now(timezone.utc)) -> InstalledChange:
        if kind is None:
            kind = self_update.installed_kind()
        if kind == "source":
            target = Path(path or version.__file__)
        elif kind in ("onefile", "onedir"):
            target = Path(path or self_update.current_exe())
        else:
            target = None
        return cls(kind, target, stat, monotonic, wall_clock)

    def __init__(self, kind, target, stat, monotonic, wall_clock):
        self.kind = kind
        self._target = target
        self._stat = stat
        self._monotonic = monotonic
        self._wall = wall_clock
        self._lock = threading.Lock()
        self._candidate: _Facts | None = None
        self._since = 0.0
        self._original = self._facts()

    def _facts(self) -> _Facts | str:
        if self._target is None:
            return "unsupported"
        try:
            info = self._stat(self._target)
            source = None
            if self.kind == "source":
                if info.st_size > _MAX_SOURCE:
                    return "unreadable"
                with self._target.open("rb") as stream:
                    source = stream.read(_MAX_SOURCE)
                if len(source) != info.st_size:
                    return "unreadable"
            return _Facts(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, source)
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "unreadable"

    def _state(self) -> str:
        if self._original in ("unsupported", "unreadable"):
            return self._original
        facts = self._facts()
        if isinstance(facts, str):
            self._candidate = None
            return facts
        if self._original == "missing":
            return "unreadable"
        # A checkout can restore identical version bytes in a different file.
        if facts == self._original or (facts.source is not None and facts.source == self._original.source):
            self._candidate = None
            return "same"
        now = self._monotonic()
        if facts != self._candidate:
            self._candidate = facts
            self._since = now
        return "changed" if now - self._since >= 2 else "settling"

    def sample(self) -> Observation:
        with self._lock:
            return Observation.at(self._state(), self._wall())
