"""Bounded runtime metadata for normally returning writes.

Authentication and callback admission belong to the caller. Metadata never
contains commands, results, errors, ports, credentials or timestamps.
"""

from __future__ import annotations

import threading
from typing import Callable, TypeVar

__all__ = [
    "SessionActivityStore",
    "observe_write",
    "session_activity_response",
    "ActivityClosedError",
    "ActivityUnavailableError",
]

_ROW_LIMIT = 64
_COUNTER_LIMIT = 2_147_483_647
_SOURCES = frozenset({"http_command", "http_broadcast", "socket_command"})
_CLOSED_MESSAGE = "application is closing"
_UNAVAILABLE_MESSAGE = "session activity is unavailable"
_Result = TypeVar("_Result")


class ActivityClosedError(RuntimeError):
    """The configured runtime refused admission because it is closing."""


class ActivityUnavailableError(RuntimeError):
    """The configured runtime could not establish write admission."""


def _unavailable(reason: str) -> dict[str, object]:
    return {
        "schema": "cc.session-activity.v1",
        "scope": "runtime",
        "observations": "writer_returns_only",
        "state": "unavailable",
        "reason": reason,
        "records": [],
        "totals": None,
    }


class SessionActivityStore:
    """One runtime's bounded metadata; this identity grants no authority."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._identity = object()
        self._state = "open"
        self._healthy = True
        self._data: tuple[tuple[tuple[int, str], ...], int, int, bool] = ((), 0, 0, False)

    def _admit(self, source: object) -> tuple[object, str | None] | None:
        with self._lock:
            if self._state != "open":
                raise ActivityClosedError(_CLOSED_MESSAGE)
            if not self._healthy:
                return None
            label = source if type(source) is str and source in _SOURCES else None
            return self._identity, label

    def _record_return(self, receipt: tuple[object, str | None] | None) -> None:
        if receipt is None:
            return
        identity, source = receipt
        with self._lock:
            if identity is not self._identity or self._state != "open" or not self._healthy:
                return
            rows, recorded, dropped, saturated = self._data
            exhausted = recorded == _COUNTER_LIMIT
            if source is None or exhausted:
                self._data = (
                    rows,
                    recorded,
                    min(_COUNTER_LIMIT, dropped + 1),
                    saturated or exhausted or dropped == _COUNTER_LIMIT,
                )
                return
            sequence = recorded + 1
            next_rows = (*rows, (sequence, source))[-_ROW_LIMIT:]
            # One immutable commit cannot expose partially updated counters on interruption.
            self._data = next_rows, sequence, dropped, saturated

    def note_return(self, source: str) -> None:
        """Observe an already completed write from a post-write listener."""
        try:
            self._record_return(self._admit(source))
        except ActivityClosedError:
            return
        except Exception:
            self._healthy = False

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            if self._state == "retired":
                return _unavailable("retired")
            if self._state == "fenced":
                return _unavailable("closing")
            if not self._healthy:
                return _unavailable("observation_failed")
            rows, recorded, dropped, saturated = self._data
            return {
                "schema": "cc.session-activity.v1",
                "scope": "runtime",
                "observations": "writer_returns_only",
                "state": "available",
                "reason": None,
                "records": [
                    {"sequence": sequence, "source": source, "outcome": "returned"}
                    for sequence, source in rows
                ],
                "totals": {
                    "recorded": recorded,
                    "evicted": max(0, recorded - len(rows)),
                    "dropped": dropped,
                    "saturated": saturated,
                },
            }

    def fence(self) -> None:
        """Refuse new writes; admitted writers may finish without recording."""
        with self._lock:
            if self._state == "open":
                self._state = "fenced"

    def retire(self) -> None:
        """Purge metadata. The caller owns draining already admitted writes."""
        with self._lock:
            self._state = "retired"
            self._data = (), 0, 0, False


def observe_write(
    store: SessionActivityStore | None,
    source: str,
    writer: Callable[[str], _Result],
    command: str,
) -> _Result:
    """Invoke an admitted writer once and observe only its normal return.

    None disables observation, not caller authentication or callback admission.
    A process-control interruption can propagate after the write. Never retry
    automatically on that basis; interrupted outcome transparency is not promised.
    """
    if store is None:
        return writer(command)
    if type(store) is not SessionActivityStore:
        raise ActivityUnavailableError(_UNAVAILABLE_MESSAGE)
    try:
        receipt = store._admit(source)
    except ActivityClosedError:
        raise
    except Exception:
        raise ActivityUnavailableError(_UNAVAILABLE_MESSAGE) from None

    result = writer(command)
    try:
        store._record_return(receipt)
    except Exception:
        store._healthy = False
    return result


def session_activity_response(
    store: SessionActivityStore | None,
) -> tuple[dict[str, object], int]:
    """Build metadata only; the HTTP caller owns auth, encoding and no-store."""
    if store is None:
        return _unavailable("not_configured"), 503
    if type(store) is not SessionActivityStore:
        return _unavailable("unsupported_store"), 503
    try:
        payload = store.snapshot()
        return payload, 200 if payload["state"] == "available" else 503
    except Exception:
        return _unavailable("read_failed"), 503
