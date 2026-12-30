"""Compare supplied builds alongside a local, log-free diagnostics preview."""

import re
from datetime import datetime, timedelta

from flask import abort, current_app, request

from src.core.observe.feed import EventFeed
from src.core.toolkit import fleet_drift

from ..kit.web_context import Service

_MAX_AGE = timedelta(hours=24)
_CHANGED = "The inventory changed. Reopen Diagnostics to refresh it."


def _builds(main, radio):
    return tuple(fleet_drift.BuildSnapshot(processor, revision=value)
                 for processor, value in (("main", main), ("radio", radio)) if value != "-")


def _snapshots(data):
    expected = {}
    observed = []
    for number, line in enumerate(data["expected"].splitlines(), 1):
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) != 4:
            abort(400, description=f"Expected line {number} needs four fields.")
        alias, role, main, radio = fields
        if alias == "-" or alias in expected or role == "-":
            abort(400, description=f"Give expected line {number} a unique alias and a role.")
        expected[alias] = fleet_drift.ExpectedBoard(alias, role, _builds(main, radio))

    for number, line in enumerate(data["observed"].splitlines(), 1):
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) != 6:
            abort(400, description=f"Observed line {number} needs six fields.")
        alias, role, main, radio, stamp, identity = fields
        if alias not in expected or identity not in ("verified", "unverified"):
            abort(400, description=f"Check the alias and identity on observed line {number}.")
        try:
            captured = datetime.fromisoformat(stamp)
            if captured.tzinfo is None:
                raise ValueError
        except ValueError:
            abort(400, description=f"Use a date and time with a zone on observed line {number}.")
        # Each supplied line is a separate report. Never merge ambiguous observations.
        observed.append(fleet_drift.ObservedBoard(
            str(number), alias, captured, None if role == "-" else role,
            _builds(main, radio), identity_verified=identity == "verified",
        ))
    return tuple(expected.values()), tuple(observed)


def _difference(change):
    expected, observed = change.expected, change.observed
    if change.field == "role" or not all(
        re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,2}", value)
        for value in (expected, observed)
    ):
        expected = observed = "[withheld]"
    return dict(field=change.field, expected=expected, observed=observed)


def _board(row):
    age = row.observed_age
    return dict(state=row.state, age_seconds=age.total_seconds() if age is not None else None,
                differences=[_difference(change) for change in row.differences],
                unknown_fields=row.unknown_fields)


def _feed():
    hub = current_app.config.get("cc_hub")
    if hub is None:
        return None
    try:
        states = hub.feed.handlers()
    except Exception:
        return None
    handlers = [dict(
        name=state.name, queue=state.queue,
        at_close=state.at_close.value if state.at_close is not None else None,
        raw=state.raw, waiting=state.waiting, waiting_bytes=state.waiting_bytes,
        dropped=state.dropped, raw_dropped=state.raw_dropped, late=state.late, lost=state.lost,
        calls=state.calls, failed=state.failed, in_flight=state.in_flight,
        slowest_ms=state.slowest_ms,
    ) for state in states]
    return dict(mailbox_bytes=EventFeed.MAILBOX_BYTES, handlers=handlers)


def bind(services):
    def classify(call):
        # A summary describes the inventory at the revision the reader selected.
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description=_CHANGED)
        return {"READ"}, set()

    def summary(call):
        expected, observed = _snapshots(call.request)
        reports = services.get(Service("cc_problem_reports", "diagnostics service"))
        made = reports.build("", "none")
        report = dict(text=made.text, size=made.size, sha256=made.sha256,
                      made_at=made.made_at.strftime("%Y-%m-%dT%H:%M:%SZ"), removed=made.removed)
        rows = fleet_drift.compare_fleet(
            expected, observed, as_of=made.made_at.replace(microsecond=0), max_age=_MAX_AGE,
        )
        if services.document(call.user, "diagnostics", {}) != call.document:
            abort(409, description=_CHANGED)
        feed = _feed()
        return dict(report=report,
                    feed=feed,
                    fleet=dict(boards=[_board(row) for row in rows]))

    summary.classify = classify
    return {"diagnostics.summary": summary}
