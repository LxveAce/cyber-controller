"""Inventory controls for the shared Drive recorder."""

from dataclasses import replace

from flask import abort

from . import wire_drive_live


def bind(services):
    live = wire_drive_live.bind(services)
    begin = live["drive.begin"]

    def recorder():
        drive = services.field.service("drive")
        if drive is None:
            abort(503, "Drive recording is unavailable.")
        return drive

    def available(call):
        feed = services.field.service("boards")
        connected = feed.connected() if feed else ()
        return [row["port"] for row in services.boards()
                if row["id"] in call.document.objects and not row["gated"]
                and row["port"] in connected]

    def check(call):
        state = recorder().state()
        if state["active"]:
            return dict(kind="homeDriveActive", record=state["session"]["id"],
                        state=state["state"], stored=state["counts"]["stored"])
        boards = available(call)
        board = call.request["board"] or next(iter(boards), "")
        if board not in boards:
            return dict(kind="homeDriveCheck", boards=boards, board="", ok=False,
                        reason="Choose a connected board in this Inventory.")
        result = live["drive.preflight"](replace(call, request={"board": board}))
        return dict(result, kind="homeDriveCheck", boards=boards)

    def subjects(call):
        if call.request["board"] not in available(call):
            abort(409, "Review a connected board in this Inventory.")
        return begin.subjects(call)

    def start(call):
        # Drive.start would return a concurrent caller's session. Take the locks
        # in app order and cover the final preflight as well as the start.
        with services.field.starting() as ready:
            if not ready:
                abort(503, "The app is closing.")
            with recorder()._lock:
                if call.request["board"] not in available(call):
                    abort(409, "Review the changed drive inputs.")
                return dict(begin(call), kind="homeDriveStarted", board=call.request["board"])

    def stop(call):
        drive = recorder()
        record = call.request["record"]
        with drive._lock:
            if not drive.running():
                abort(409, "No drive is running.")
            # Stop must still work if the position or upload status cannot be read.
            if record and drive._active.recorder.session.id != record:
                abort(409, "The recording changed. Review Drive again.")
            live["drive.halt"](call)
        return dict(kind="homeDriveStopped", record=record)

    check.classify = live["drive.preflight"].classify
    start.classify = begin.classify
    start.subjects = subjects
    start.review = lambda call: (
        "Record the selected board feed and available positions locally. "
        "Stop drive locally keeps the recording without uploading it."
    )
    stop.classify = lambda call: ({"STOP"}, set())
    return {"inventory.driveCheck": check, "inventory.driveStart": start,
            "inventory.driveStop": stop}
