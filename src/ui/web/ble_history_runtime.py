"""Own the selected BLE journal and expose bounded history reads."""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from src.core.ble_history_policy import (
    MODE_DISABLED,
    MODE_MEMORY,
    MODE_PERSISTENT,
    BleHistoryPolicy,
)
from src.core.ble_journal import BleJournal, Cursor, JournalLimits, JournalUnavailable

# The page budget must fit the journal's largest row.
_DEFAULT_LIMIT = 128
_MAX_LIMIT = 256
_PAGE_BYTES = 256 * 1024
_MAX_CURSOR_LEN = 128
_CURSOR_RE = re.compile(r"\A([0-9]{1,12}):([0-9a-f]{16}):([0-9]{1,18}):([01])\Z")
_LIMIT_RE = re.compile(r"\A[0-9]{1,3}\Z")

OUTCOME_OK = "ok"                     # 200 with rows
OUTCOME_DISABLED = "disabled"         # 200, empty rows, disabled status
OUTCOME_UNAVAILABLE = "unavailable"   # 503, no data
OUTCOME_BAD_REQUEST = "bad_request"   # 400, before touching the journal
OUTCOME_EXPIRED = "expired"           # 410, a cursor of an earlier run

# Status must never expose paths, raw settings or exception text.
_REASON_DISABLED = "disabled"
_REASON_PERSISTENT = "persistent_not_implemented"
_REASON_START_FAILED = "start_failed"
_REASON_UNAVAILABLE = "unavailable"
# Admission counts alone don't prove a row reached disk.
_COUNTER_KEYS = (
    "admitted", "confirmed", "invalid", "queue_full", "degraded_rejected", "closing_rejected",
    "full_rejected",
)


@dataclass(frozen=True)
class HistoryReadResult:
    """A finite read outcome; ``body`` is a JSON-safe dict for the route to serialize."""

    outcome: str
    body: dict


class BleHistoryRuntime:
    """Own one journal for the web runtime lifetime."""

    def __init__(self, decision: BleHistoryPolicy, persist_path: Optional[str] = None):
        self._decision = decision
        self._persist_path = persist_path
        self._journal: Optional[BleJournal] = None
        self._started = False
        self._start_failed = False
        self._run_id: Optional[str] = None
        self._limit = 0
        # A clear starts a new run. Hold it off until the rows, cursor and status agree.
        self._hold = threading.Lock()

    def start(self) -> None:
        """Start an explicitly selected journal before the sink becomes available."""
        if self._decision.selected not in (MODE_MEMORY, MODE_PERSISTENT):
            return
        limits = JournalLimits()
        self._limit = (limits.max_mem_rows if self._decision.selected == MODE_MEMORY
                       else limits.max_data_segments)
        if self._decision.selected == MODE_PERSISTENT and self._persist_path is None:
            return
        journal = BleJournal(
            persist_path=self._persist_path if self._decision.selected == MODE_PERSISTENT else None,
            limits=limits)
        self._journal = journal   # Keep ownership even if start() fails.
        try:
            journal.start()
        except Exception:   # noqa: BLE001 -- ordinary start failure is owned + reported, not raised
            self._start_failed = True
            return
        self._run_id = journal.counters().get("run_id")
        self._started = True

    @property
    def sink(self) -> Optional[BleJournal]:
        """The started journal for the ingestor, if available."""
        return self._journal if self._started else None

    def clear(self) -> int:
        """Empty the memory history for a person who asked for it, and follow the new run it begins.
        Gives the number of rows removed. Nothing in the app calls this on its own."""
        if self._journal is None or not self._started or self._decision.selected != MODE_MEMORY:
            raise ValueError("There is no BLE history to clear.")
        with self._hold:
            removed = self._journal.clear()
            self._run_id = self._journal.counters()["run_id"]
        return removed

    def close(self, timeout: float = 5.0):
        """Close the journal via the core's bounded close."""
        if self._journal is None:
            return None
        return self._journal.close(timeout)

    def segments(self) -> list[dict]:
        if self._decision.selected != MODE_PERSISTENT or self._journal is None:
            return []
        with self._hold:
            entries = self._journal._list_segments_checked()
            active = self._journal._active_path
            return [{"name": Path(path).name, "active": path == active}
                    for _, _, path in entries]

    def delete_segment(self, name: str) -> bool:
        if self._decision.selected != MODE_PERSISTENT or self._journal is None:
            raise JournalUnavailable("Persistent history is unavailable.")
        if type(name) is not str or not re.fullmatch(r"ble-[0-9]{9}-[0-9a-f]{16}\.jsonl", name):
            raise ValueError("Invalid segment name.")
        with self._hold:
            return self._journal.delete_segment(name)

    def _status_metadata(self) -> dict:
        """Use cached fields only for rejected, unavailable, disabled and failed-start responses.
        Even a locked or failing counters() must never hold up query validation or its JSON
        reply.
        """
        requested = self._decision.requested
        if self._started:
            effective = self._decision.selected
            storage, available, reason = effective, True, None
        elif self._start_failed:
            effective, storage, available, reason = self._decision.selected, "none", False, _REASON_START_FAILED
        elif self._decision.selected == MODE_DISABLED:
            effective, storage, available, reason = MODE_DISABLED, "none", False, _REASON_DISABLED
        elif self._decision.selected == MODE_PERSISTENT:
            effective, storage, available, reason = (
                MODE_PERSISTENT, "none", False, _REASON_PERSISTENT)
        else:
            effective, storage, available = None, "none", False
            reason = self._decision.reason or _REASON_UNAVAILABLE
        status: dict[str, Any] = {
            "requested_mode": requested, "effective_mode": effective, "storage": storage,
            "available": available, "reason": reason,
            "durable": available and effective == MODE_PERSISTENT,
            "policy_lifetime": "restart", "run_id": self._run_id,
            "capacity": self._limit,
            "retention": "manual_segment_delete" if effective == MODE_PERSISTENT else "until_clear_or_restart",
        }
        return status

    def status(self) -> dict:
        """Include bounded live counters and the full flag with the metadata on successful reads.
        Rejections use _status_metadata() to avoid touching the journal.
        """
        status = self._status_metadata()
        if self._started and self._journal is not None:
            counts = self._journal.counters()
            status["counters"] = {k: counts.get(k, 0) for k in _COUNTER_KEYS}
            status["full"] = counts["full"]
            status["kept"] = counts["mem_rows"] if self._decision.selected == MODE_MEMORY else None
            status["limit"] = self._limit
            if counts["full"] and self._decision.selected == MODE_MEMORY:
                status["reason"] = (
                    f"The BLE history is full: it keeps {self._limit:,} reports this run. "
                    "Later reports are not kept.")
        return status

    def read_page(
        self, *, cursor: Optional[str] = None, limit: Optional[str] = None,
    ) -> HistoryReadResult:
        """Validate raw cursor and limit strings (or None) before any journal access, then read one
        bounded page.
        """
        if not self._started:
            if self._decision.selected == MODE_DISABLED and not self._start_failed:
                body = {"status": self._status_metadata(), "rows": [], "cursor": None,
                        "has_more": False, "earliest_seq": None}
                return HistoryReadResult(OUTCOME_DISABLED, body)
            return HistoryReadResult(OUTCOME_UNAVAILABLE, {"status": self._status_metadata()})
        journal = self._journal
        if journal is None:
            return HistoryReadResult(OUTCOME_UNAVAILABLE, {"status": self._status_metadata()})

        if limit is None:
            max_rows = _DEFAULT_LIMIT
        elif _LIMIT_RE.fullmatch(limit):
            value = int(limit)
            if 1 <= value <= _MAX_LIMIT:
                max_rows = value
            else:
                return self._bad_request("limit_out_of_range")
        else:
            return self._bad_request("limit_malformed")

        # Check the wire format here to keep Cursor.parse errors out of the response.
        asked: Optional[Cursor] = None
        if cursor is not None:
            if len(cursor) > _MAX_CURSOR_LEN:
                return self._bad_request("cursor_too_long")
            match = _CURSOR_RE.fullmatch(cursor)
            if match is None:
                return self._bad_request("cursor_malformed")
            ordering, identity, offset, discarding = match.groups()
            if self._decision.selected == MODE_MEMORY and (ordering != "0" or discarding != "0"):
                return self._bad_request("cursor_malformed")
            asked = Cursor(int(ordering), identity, int(offset), discarding == "1")

        with self._hold:
            parsed: Optional[Cursor] = None
            if asked is not None and self._decision.selected == MODE_MEMORY:
                if asked.seg_id != self._run_id:
                    return self._expired()
                if asked.offset > max(0, journal.counters()["confirmed_seq"]):
                    return self._bad_request("cursor_future_offset")
            parsed = asked

            page = journal.read(parsed, max_rows=max_rows, max_bytes=_PAGE_BYTES)
            if page.expired:
                return self._expired(earliest_seq=page.earliest_seq)
            if page.budget_too_small:
                return HistoryReadResult(
                    OUTCOME_UNAVAILABLE,
                    {"status": self._status_metadata(), "reason": "page_budget_too_small"})

            # Using a live count here could skip rows that arrived during the read.
            # Resume in the same run after the last row this page returned.
            if self._decision.selected == MODE_PERSISTENT:
                resume = page.next_cursor.token() if page.next_cursor is not None else cursor
            elif page.rows:
                resume = f"0:{page.rows[-1]['run_id']}:{page.rows[-1]['seq']}:0"
            elif cursor is not None:
                resume = cursor
            else:
                resume = f"0:{self._run_id}:0:0"
            body = {"status": self.status(), "rows": page.rows, "cursor": resume,
                    "has_more": page.next_cursor is not None, "earliest_seq": page.earliest_seq}
        return HistoryReadResult(OUTCOME_OK, body)

    def _bad_request(self, reason: str) -> HistoryReadResult:
        # Even a locked journal mustn't delay a syntax error.
        return HistoryReadResult(
            OUTCOME_BAD_REQUEST, {"status": self._status_metadata(), "reason": reason})

    def _expired(self, earliest_seq: Optional[int] = None) -> HistoryReadResult:
        return HistoryReadResult(
            OUTCOME_EXPIRED,
            {"status": self._status_metadata(), "reason": "cursor_expired",
             "earliest_seq": earliest_seq})
