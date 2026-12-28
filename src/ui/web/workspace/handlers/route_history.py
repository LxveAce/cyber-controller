"""Read a single generation of the local Recon ring without consuming any feed."""

import hashlib
import json
import time

from flask import abort, request

from src.core.alerts.categories import load_categories
from src.core.field.alert import Alert

PAGE_SIZE = 5
STEPS = {"reconHistory.newer": -1, "reconHistory.older": 1}


def _errors(state):
    words = [f"{row['input']} was lost." for row in state["inputs"] if row["state"] == "lost"]
    for key, what in (("lost", "lost before Recon read them"), ("unread", "not readable")):
        if state[key]:
            words.append(f"Reports {what}: {state[key]}.")
    return words


def _snapshot(field):
    engine = field.service("recon")
    if engine is None:
        abort(503, "Recon is unavailable. Reopen Evidence.")
    state = engine.state()
    # The page draws these under the names it always had.
    state.update(as_of=time.time(), active=state["heard_now"], flagged_active=state["flagged_now"],
                 dropped=state["retired"], errors=_errors(state))
    labels = {item["key"]: item["label"] for item in load_categories()}
    rows = []
    for index, data in enumerate(state["history"]):
        alert = Alert.from_json(data)
        rows.append(dict(number=state["alerts"] - index, time_utc=alert.time_utc,
                         category=labels.get(alert.category, "Unknown category"),
                         confidence=alert.confidence, transport=alert.transport))
    report = dict(rows=rows, history_dropped=state["history_dropped"])
    content = json.dumps([state["log"], report], sort_keys=True, allow_nan=False)
    revision = hashlib.sha256(content.encode()).hexdigest()
    return state, report, revision


def _check_selection(call, revision):
    if call.request["record"] != revision:
        abort(409, "Recon history changed. Refresh history and try again.")


def bind(services):
    def read(call):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, "Evidence changed. Reopen the page.")
        state, report, revision = _snapshot(services.field)
        retained = len(report["rows"])
        pages = max(1, (retained + PAGE_SIZE - 1) // PAGE_SIZE)
        page = 1
        if call.command["id"] in STEPS:
            _check_selection(call, revision)
            current = call.request["page"]
            page = current + STEPS[call.command["id"]]
            if not (1 <= current <= pages and 1 <= page <= pages):
                abort(400, "Choose an available page of alerts.")
        start = (page - 1) * PAGE_SIZE
        counts = {key: state[key] for key in (
            "as_of", "running", "active", "flagged", "flagged_active", "alerts", "dropped",
            "history_dropped", "logged", "log_errors", "low_space",
        )}
        return dict(counts, kind="reconHistory", errors=state["errors"], retained=retained,
                    revision=revision, page=page, pages=pages,
                    rows=report["rows"][start:start + PAGE_SIZE])

    def selected(call):
        _, report, revision = _snapshot(services.field)
        _check_selection(call, revision)
        if not report["rows"]:
            abort(409, "There are no retained alerts to export.")
        return report

    def subjects(call):
        report = selected(call)
        return ("recon:" + call.request["record"], str(len(report["rows"])))

    def review(call):
        return (f"Download all {call.subjects[1]} retained Recon alerts as local JSON. "
                "Includes UTC times, categories, confidence, transport and retirement count. "
                "No identifiers, locations or raw evidence.")

    def export(call):
        return dict(kind="reconHistoryExport", report=selected(call),
                    revision=call.request["record"])

    read.classify = lambda call: ({"READ"}, set())
    export.subjects = subjects
    export.review = review
    return {"reconHistory.refresh": read, "reconHistory.older": read, "reconHistory.newer": read,
            "reconHistory.export": export}
