"""Read a bounded, location-free view of the selected recording."""

import time

from flask import abort, session

from src.core.drive.recorder import DriveRecorder
from src.core.redaction import Known, redact

_CHOICES = {
    "family": ("all", "wifi", "ble", "bt"),
    "storage": ("silent", "low", "high"),
    "position": ("silent", "low", "high"),
    "preview": ("", "storage", "position"),
}


def _inputs(field, drive, board):
    feed = field.service("boards")
    watch = field.service("alert_watch")
    check = drive.preflight({"sources": ["boards"]})
    issues = [redact(reason, Known()).text for reason in check["reasons"]]
    if not feed or board not in feed.connected() or not field.device_manager.stop_selection(board):
        issues.append("Connect a board with an observation feed.")
    if field.load_settings().get("uploads", {}).get("auto_upload") is True:
        issues.append("Turn off automatic uploads to record locally.")

    def availability(source):
        if source is None:
            return "unavailable"
        if not hasattr(source, "running"):
            return "unknown"
        return "busy" if source.running() else "free"

    inputs = dict(boards=availability(feed), alerts=availability(watch))
    if inputs["alerts"] == "busy":
        issues.append("The alert watcher is already running.")
    return dict(issues=issues, inputs=inputs)


def _position(field, gps):
    fix = gps.get("fix") or {}
    source = gps.get("source") or ""
    result = {key: gps.get(key) for key in
              ("usable", "age_seconds", "reason", "hdop", "satellites", "sure")}
    result.update(source=source, quality=fix.get("quality"), input=None, receipt=None)
    # Position status falls back to host time for undated sentences. Only a
    # dated reading from the same receiver can establish a clock correction.
    if source.startswith("nmea:") and field.gps_tracker is not None:
        reading = field.gps_tracker.readings().get(source.removeprefix("nmea:"))
        if reading and reading[0] and reading[0].sure:
            sample, details = reading
            result["receipt"] = sample.time_utc
            if details.get("utc") == gps.get("utc") and gps.get("usable"):
                result["input"] = details["utc"]
    return result


def _window(recorder, family, total):
    # On resume the live cursor starts over. The recorder clamps a session
    # count past the live tail to that tail, without paging through old rows.
    end = min(total, recorder.recent(total, 1).next_cursor)
    evicted = recorder.recent(0, 1).dropped
    window = max(0, end - evicted)
    entries = []
    while end > evicted and len(entries) < 24:
        size = min(end - evicted, 24 if family == "all" else 500)
        end -= size
        page = recorder.recent(end, size)
        # Eviction during the read can push the page into a newer one already visited.
        for row in reversed(page.rows[:max(0, size - page.dropped)]):
            if family != "all" and row["kind"] != family:
                continue
            entries.append(dict(seq=row["seq"], source=row["source"]["id"], family=row["kind"],
                                heard=row["heard_at"], received=row["received_at"],
                                placed=row["lat"] is not None))
            if len(entries) == 24:
                break
    return dict(rows=entries, evicted=evicted, window=window)


def _live(field, state, family):
    session_id = state["session"]["id"]
    recorder = DriveRecorder.active(field.service("drive_store"), session_id)
    if recorder is None:
        abort(409, "Recording changed. Refresh Drive.")
    counts = state["counts"]
    total = counts["placed"] + counts["unplaced"]
    feed = field.service("boards")
    status = feed.status() if feed else {}
    ports = status.get("ports")
    sources = []
    for board in state["boards"]:
        single = (status.get("session_id") == session_id and ports == (board["port"],))
        sources.append(dict(port=board["port"], gap=board["silent_s"],
                            skipped=status["dropped"] if single else None))
    snapshot = recorder.warning_snapshot()
    warnings = [
        dict(code=item["code"], text=redact(item["text"], Known()).text,
             occurrence=item["occurrence"], since=item["since"],
             acknowledged=item["acknowledged"])
        for item in snapshot["warnings"] if item["code"] in ("storage", "position")
    ]
    observed = time.time()
    return dict(state=state["state"], observed=observed,
                elapsed=max(0, int(observed - state["session"]["started_at"])),
                gps=_position(field, state["position"]), counts=counts, sources=sources,
                warnings=warnings, recovery=snapshot["recovery"],
                total=total, **_window(recorder, family, total))


def bind(services):
    def recent(call):
        request = call.request
        if any(request[key] not in values for key, values in _CHOICES.items()):
            abort(400, "Choose a listed radio family, sound or preview.")
        field = services.field
        drive = field.service("drive")
        if drive is None:
            abort(503, "Drive recording is unavailable.")
        record = request["record"]
        state = drive.state()
        if record:
            if (record not in call.document.objects or state["state"] == "stopping"
                    or (state["session"] or {}).get("id") != record):
                abort(409, "Recording changed. Refresh Drive.")
            view = _live(field, state, request["family"])
        else:
            if state["active"] or "run" in session["workspace"][call.document_id][2]:
                abort(409, "Open the current Drive page and refresh.")
            view = _inputs(field, drive, request["board"])
        if ((drive.state()["session"] or {}).get("id") or "") != record:
            abort(409, "Recording changed. Refresh Drive.")
        return dict(kind="recentObservations", record=record,
                    **{key: request[key] for key in _CHOICES}, **view)

    recent.classify = lambda call: ({"READ"}, set())
    return {"drive.recent": recent}
