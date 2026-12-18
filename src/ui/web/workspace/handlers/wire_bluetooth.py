"""Read a selected H4 log and compare observation times without linking identities."""

import base64
import re
from bisect import bisect_left, bisect_right
from dataclasses import asdict
from datetime import UTC, datetime
from io import BytesIO
from urllib.parse import urlencode

from flask import abort, current_app

from src.core.toolkit.bt_sessions import BtObservation, BtSessions, ControllerTrace
from src.core.toolkit.hci_reader import HciReader

from ..kit.dispatch import fixed_view

MAX_BYTES = 48_000
MAX_PAGES = 16
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _report(row):
    # Persistent segments can contain well-formed JSON outside the journal schema.
    if not isinstance(row, dict):
        return None
    run, seq, signal = row.get("run_id"), row.get("seq"), row.get("rssi")
    if (not isinstance(run, str) or not re.fullmatch("[0-9a-f]{16}", run)
            or type(seq) is not int or not 0 < seq < 2**53
            or signal is not None and (type(signal) is not int or not -128 <= signal <= 127)):
        return None
    try:
        observed = datetime.fromisoformat(row.get("observed_at"))
        delta = observed - EPOCH
    except (TypeError, ValueError, OverflowError):
        return None
    ns = (delta.days * 86400 + delta.seconds) * 10**9 + delta.microseconds * 1000
    return ns, dict(run_id=run, seq=seq, observed_at=observed.isoformat(), rssi=signal)


def _history():
    query = {"limit": 256}
    rows = []
    times = []
    skipped = 0
    for _ in range(MAX_PAGES):
        response = fixed_view(current_app, "api_ble_history", "/api/ble-history",
                              query=urlencode(query))
        page = response.get_json(silent=True) or {}
        if response.status_code in (401, 403):
            abort(response.status_code)
        if response.status_code != 200:
            return {"state": "expired" if response.status_code == 410 else "unavailable",
                    "status": page.get("status"), "reason": page.get("reason"),
                    "earliest_seq": page.get("earliest_seq"), "rows": []}, None
        status = page["status"]
        if not status["available"]:
            return {"state": "disabled", "status": status, "rows": []}, None
        for row in page["rows"]:
            report = _report(row)
            if report is None:
                skipped += 1
                continue
            timestamp, safe = report
            times.append(timestamp)
            rows.append(safe)
        if not page["has_more"] or not page["cursor"] or page["cursor"] == query.get("cursor"):
            break
        query["cursor"] = page["cursor"]
    return {"state": "partial" if page["has_more"] or skipped else "available",
            "status": status, "skipped": skipped, "has_more": page["has_more"],
            "earliest_seq": page["earliest_seq"], "rows": rows}, sorted(times)


def _wire(row):
    # Absolute nanoseconds exceed the exact integer range of the desktop's JSON reader.
    return {key: str(value) if key.endswith("_ns") else value
            for key, value in asdict(row).items()}


def _interval(interval, times):
    count = None
    if times is not None:
        count = bisect_right(times, interval.end_ns) - bisect_left(times, interval.start_ns)
    return dict(_wire(interval), reports=count)


def _read(call):
    try:
        data = base64.b64decode(call.request["content"], validate=True)
    except ValueError:
        abort(400, description="Choose a binary btsnoop H4 log.")
    if not 0 < len(data) <= MAX_BYTES:
        abort(400, description="Choose a nonempty controller log up to 48,000 bytes.")
    selection = call.request["selection"]
    source = f"log-{selection}"
    try:
        events = list(HciReader(BytesIO(data), source=source).records())
        trace = ControllerTrace("H4", source, tuple(BtObservation(event) for event in events))
        timeline, = BtSessions.summarize((trace,))
    except ValueError as error:
        abort(400, description=f"Cannot read this controller log. {error}")
    history, times = _history()
    return {
        "kind": "controllerLog", "selection": selection,
        "withheld": ["addresses", "packet contents", "report labels", "source details"],
        "capture": {"events": [_wire(event) for event in events],
                    "controller": timeline.controller, "event_counts": timeline.event_counts,
                    "rssi_min_dbm": timeline.rssi_min_dbm, "rssi_max_dbm": timeline.rssi_max_dbm,
                    "gaps": [_wire(gap) for gap in timeline.gaps],
                    "intervals": [_interval(interval, times) for interval in timeline.intervals]},
        "history": history,
    }


def bind(services):
    _read.classify = lambda call: ({"READ"}, set())
    return {"ble.readControllerLog": _read}
