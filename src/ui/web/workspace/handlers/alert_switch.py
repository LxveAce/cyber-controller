"""Change notice delivery for the current recording without restarting its inputs."""

import hashlib
import json
from threading import local
from uuid import uuid4

from flask import abort

from src.core.alerts.drive_watch import DriveWatch
from src.core.field.hub import FieldHub

_MODES = {
    "all": "Enable local and external detector notices.",
    "local": "Enable local notices and detach external detector notices.",
    "paused": "Pause local and external detector notices.",
}


class _Delivery:
    """Route each item once on the watch's existing worker, including during shutdown."""

    def __init__(self, watch, mode):
        self.watch = watch
        self.worker = watch._worker
        existing = watch._process
        self.process = existing.process if isinstance(existing, _Delivery) else existing
        self.mode = mode
        self.revision = uuid4().hex
        self.private = local()

    def __call__(self, channel, item):
        watch = self.watch
        if (watch._worker is not self.worker or self.mode == "all"
                or self.mode == "local" and channel != "detector"):
            return self.process(channel, item)

        # Keep the same filters and single evidence writer. An unstarted grader has
        # no subscriptions, and its private feed cannot mark live notices as delivered.
        if not hasattr(self.private, "grader"):
            grader = DriveWatch(FieldHub(), dict, watch.alerts_dir)
            grader._session = watch._session
            grader._drive_settings = watch._drive_settings
            grader._evidence = watch._evidence
            # Sightings on either side of a switch can form one incident.
            grader._aps = watch._aps
            grader._adverts = watch._adverts
            grader._silenced = watch._silenced
            self.private.grader = grader
        grader = self.private.grader
        grader._settings = watch._settings
        grader._quiet_until = watch._quiet_until
        grader._process(channel, item)


def _current(watch):
    delivery = watch._process
    if isinstance(delivery, _Delivery) and delivery.worker is watch._worker:
        return delivery.mode, delivery.revision
    return ("all" if watch._settings.get("enabled", True) else "off"), ""


def _stamp(watch):
    state = [watch._session, id(watch._worker), _current(watch), watch._settings]
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def _unavailable(reason, writing):
    if writing:
        abort(409, reason)
    return dict(kind="liveNotices", reason=reason)


def bind(services):
    def run(call, *, review=False):
        field = services.field
        drive = field.service("drive")
        watch = field.service("alert_watch")
        writing = call.command["id"] == "driveNotices.apply"
        if not drive or not watch:
            return _unavailable("Drive or alert service unavailable.", writing)

        # Drive start and finish take these locks in this order.
        with drive._lock, watch._lock:
            active = drive._active
            if not active or active.stopping:
                return _unavailable("No active recording. Start a drive to change notices.", writing)
            recorder = active.recorder
            if (not watch.running() or watch._session != recorder.session.id
                    or watch._evidence is not recorder.evidence or not watch._worker.is_alive()):
                return _unavailable("The alert watch is not running for this recording.", writing)
            if writing:
                mode = call.request["mode"]
                if mode not in _MODES:
                    abort(400, "Choose a live notice mode.")
                stamp = _stamp(watch)
                if call.request["stamp"] != stamp:
                    abort(409, "The drive or watch changed. Check live notices again.")
                subjects = ("drive-notices:" + stamp, "drive:" + recorder.session.id)
                if review:
                    return subjects
                if subjects != call.subjects:
                    abort(409, "The recording changed during review.")
                if mode != _current(watch)[0]:
                    watch._process = _Delivery(watch, mode)
                    if watch._settings.get("enabled") is False:
                        watch._settings = {**watch._settings, "enabled": True}

            status = watch.status()
            counts = recorder.counters()
            return dict(kind="liveNotices", mode=_current(watch)[0], stamp=_stamp(watch),
                        recording=recorder.session.id, quiet=status["quiet"],
                        quiet_hours_until=status["quiet_hours_until"],
                        notices=counts["alerts"], observations=counts["placed"] + counts["unplaced"],
                        saved=status["evidence_saved"], missed=status["evidence_missed"],
                        dropped=status["dropped"] + counts["dropped"], errors=status["errors"])

    def apply(call):
        return run(call)

    def review(call):
        record = call.subjects[1].removeprefix("drive:")
        return (f"Drive {record}. " + _MODES[call.request["mode"]] +
                " Record matching alert evidence. Apply from the next item processed on this drive. "
                "Recording continues. Saved preferences stay unchanged.")

    apply.classify = lambda call: ({"WRITES"}, set())
    apply.subjects = lambda call: run(call, review=True)
    apply.review = review
    return {"driveNotices.read": run, "driveNotices.apply": apply}
