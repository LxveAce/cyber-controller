"""Control aircraft reception without transferring ownership between listeners."""

import re
from contextlib import nullcontext
from heapq import nlargest
from uuid import uuid4
from weakref import ref

from flask import abort, current_app, request, session

from src.core.aircraft.feed import SOURCES

CHECK = "aircraft.reception"
START = "aircraft.listen"
JOIN = "aircraft.share"
CLOSE = "aircraft.detachViewer"
END = "aircraft.endDrive"


def _classify(call):
    if call.command["id"] in (CLOSE, END):
        return {"STOP"}, set()
    event = request.get_json()
    document = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    registry = current_app.view_functions["workspace.commands"]().get_json()
    if (call.document_id != document or call.document.revision != event["revision"]
            or registry.get("registry", registry)["revision"] != event["registryRevision"]):
        abort(409, "Aircraft page changed. Reopen Aircraft.")
    if call.command["id"] == START and call.request["source"] not in SOURCES:
        abort(400, "Choose an aircraft source.")
    selected = call.request.get("selected")
    if selected and not re.fullmatch("[A-F0-9]{6}", selected):
        abort(400, "Choose an aircraft from the list.")
    return {"READ"}, set()


def _point(point):
    if point is not None and point.distance_km is not None:
        return dict(lat=point.lat, lon=point.lon, km=point.distance_km, time=point.time_utc)


def _summary(plane):
    return dict(icao=plane.icao, flight=plane.callsign, messages=plane.messages,
                placements=plane.placements, strongest=plane.rssi_strongest,
                weakest=plane.rssi_weakest, nearest=_point(plane.closest),
                farthest=_point(plane.furthest), first=plane.first_seen, last=plane.last_seen)


def _retry(status):
    if status["state"] in ("unavailable", "no_dongle"):
        return 4
    if status["state"] in ("busy", "no_tools", "denied", "driver", "failed"):
        return 30 if status["drive"] else 10


def bind(services):
    feed = drive_ref = None
    mode = viewer_key = drive_key = ""

    def identify(air):
        nonlocal feed, drive_ref, viewer_key, drive_key, mode
        if feed is not air._stop:
            feed, mode, viewer_key = air._stop, "", ""
        if air._drive is None:
            drive_ref, drive_key = None, ""
        elif drive_ref is None or drive_ref() is not air._drive:
            drive_ref, drive_key = ref(air._drive), uuid4().hex
        if not air._viewer:
            viewer_key = ""
        elif not viewer_key:
            viewer_key = uuid4().hex

    def snapshot(air, selected="", saved=None):
        if air is None:
            return dict(kind="flightSource", state="off", detail="Aircraft reception is off.",
                        drive="", viewer="", contacts=[], total=0, dropped=0)
        with air._lock:
            identify(air)
            status = air.status()
            # Drive applies its own time, fix and range checks before recording a point.
            tracker = air._drive.tracker if air._drive else air._tracker
            rows = tracker.snapshot()
            latest = nlargest(400, rows, key=lambda p: (p.last_seen, p.icao))
            plane = tracker.get(selected) if selected else next(iter(latest), None)
            if plane and plane not in latest:
                latest.append(plane)
            return dict(kind="flightSource", state=status["state"], detail=status["detail"],
                        source=status["source"] if status["listening"] else "",
                        fallback=mode == "auto" and status["state"] == "running",
                        viewer=viewer_key, drive=drive_key, saved=saved,
                        waiting=status["waiting_for_fix"], recording=status["capture"]["active"],
                        retry=_retry(status) if air.running() and not air._stop.is_set() else None,
                        contacts=[p.icao for p in latest], total=len(rows), dropped=tracker.dropped,
                        summary=_summary(plane) if plane else None)

    def check(call):
        # A status read must not build the capture library and recover files.
        active = services.field._services.copy()
        data = snapshot(active.get("aircraft"), call.request["selected"])
        drive = active.get("drive")
        data["otherDrive"] = bool(drive and drive.running() and not data["drive"])
        return data

    def attach(call):
        nonlocal mode
        field = services.field
        joining = call.command["id"] == JOIN
        with field.starting() as ready:
            if not ready:
                abort(503, "The app is closing.")
            drive = field.service("drive")
            with drive._lock if drive else nullcontext():
                # A drive can subscribe to all aircraft reports, even for other inputs.
                if bool(drive and drive.running()) != joining:
                    abort(409, "Drive ownership changed. Refresh reception.")
                air = field._services.get("aircraft") if joining else field.service("aircraft")
                if air is None:
                    abort(503, "Aircraft reception unavailable.")
                with air._lock:
                    identify(air)
                    if air._viewer or air._state == "unconfirmed":
                        abort(409, "The receiver is already reserved. Refresh reception.")
                    if joining:
                        if (not drive_key or drive_key != call.request["drive"]
                                or air._drive.session_id != drive._active.recorder.session.id):
                            abort(409, "Drive changed. Refresh reception.")
                        source = air._source
                    else:
                        if air.running():
                            abort(409, "Aircraft reception is busy. Refresh reception.")
                        source = call.request["source"]
                    began = air.start_viewer(source, stopped=call.stopped)
                    if began.get("stopped"):
                        abort(409, began["reason"])
                    if not began.get("viewer"):
                        abort(409, "Aircraft reception is closing. Retry after release.")
                    if not joining:
                        identify(air)
                        mode = source
                    return snapshot(air)

    def close(call):
        air = services.field._services.get("aircraft")
        if air is None:
            abort(409, "No viewer is running.")
        with air._lock:
            identify(air)
            if not viewer_key or call.request["viewer"] != viewer_key:
                abort(409, "Viewer changed. Refresh reception.")
            if air._recording:
                abort(409, "Finish the aircraft capture before closing the viewer.")
            if air._drive:
                air.stop_viewer()
                return snapshot(air)
            # Pin the worker under the service lock. It needs that lock to finish.
            worker = air._thread
            air._stop.set()
        worker.join()
        return snapshot(air)

    def end(call):
        field = services.field
        drive = field._services.get("drive")
        air = field._services.get("aircraft")
        if not drive or not air:
            abort(409, "No aircraft drive is running.")
        with drive._lock:
            active = drive._active
            with air._lock:
                identify(air)
                if (not drive_key or call.request["drive"] != drive_key or not active
                        or active.recorder.session.id != air._drive.session_id):
                    abort(409, "Drive changed. Refresh reception.")
            # Local stop retains the recording without offering it for upload.
            drive.cancel_all()
            return snapshot(air, saved=active.recorder.session.state == "stopped")

    commands = {CHECK: check, START: attach, JOIN: attach, CLOSE: close, END: end}
    for handler in commands.values():
        handler.classify = _classify
    return commands
