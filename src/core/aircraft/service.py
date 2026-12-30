"""A viewer and a drive can listen to the same aircraft stream."""

import threading
import time
from dataclasses import dataclass, field

from src.config.settings_schema import rejected_in
from src.core import safety, stop_gate
from src.core.field import codec
from src.core.field.files import LiveRing
from src.core.stop_order import Admission

from .captures import clock_shift, gps_sample
from .feed import SOURCES, Feed
from .files import stem_time
from .tracker import AircraftTracker, range_bearing

_DETAIL = {
    "off": "Aircraft reception is off.",
    "starting": "Looking for an aircraft feed.",
    "system": "Reading a local aircraft feed.",
    "running": "Listening for aircraft.",
    "busy": "The receiver is in use.",
    "no_dongle": "No matching RTL-SDR receiver found.",
    "no_tools": "No aircraft decoder found.",
    "unavailable": "No fresh aircraft feed found.",
    "driver": "A kernel driver is using the receiver.",
    "denied": "Permission to use the receiver was denied.",
    "failed": "The aircraft decoder stopped.",
    "unconfirmed": "Could not confirm the decoder stopped. Receiver still reserved.",
}


@dataclass
class _Drive:
    session_id: str | None
    since: float
    tracker: AircraftTracker = field(default_factory=lambda: AircraftTracker(drive=True))
    shift: int | None = None

    def ready(self, position, fix):
        if self.shift is None:
            if self.session_id is not None and fix is None:
                self.since = time.time()
                return False
            status = position.status()
            # The fix was read before this status. A session waits until this read has it too.
            if self.session_id is not None and not status.get("usable"):
                self.since = time.time()
                return False
            sample = gps_sample(status)
            shift = clock_shift(*sample) if sample else 0
            if shift is None:
                return False
            self.shift = shift
            self.since += shift
        return True


def _row(plane, fix, now):
    distance = bearing = None
    if fix and plane.position_valid and now - plane.pos_time <= 60:
        distance, bearing = range_bearing(fix, plane.lat, plane.lon)
    return dict(plane.to_json(), distance_km=distance, bearing=bearing,
                age_seconds=max(0, now - plane.last_seen))


def _overtaken(what):
    return {"ok": False, "stopped": True, "reason": safety.STOPPED_FIRST.format(what)}


class AircraftService:
    def __init__(self, owner, position, captures, ctx):
        self._owner = owner
        self._position = position
        self._captures = captures
        self._ctx = ctx
        self._lock = threading.RLock()
        self._thread = None
        self._stop = threading.Event()
        self._closed = False
        self._viewer = False
        self._drive = None
        self._state = "off"
        self._source = self._receiver = ""
        self._tracker = AircraftTracker()
        self._frames = LiveRing(20_000)
        self._recording = None
        self._capture_error = ""

    def start_viewer(self, source="auto", receiver_id="", *, stopped: Admission | None = None):
        """Listen for a page. *stopped* is the place of the request that asked: a STOP ALL since
        then refuses it, and the answer says so under ``stopped``."""
        return self._attach(True, None, source, receiver_id, stopped)

    def start(self, session_id, request):
        return self._attach(False, session_id, request.get("source"), request.get("receiver_id", ""))

    def _attach(self, viewer, session_id, source, receiver_id, stopped=None):
        with self._lock:
            if self._closed or (self._thread and self._stop.is_set()):
                return {"ok": False, "reason": "Aircraft reception is closing."}
            if (viewer and self._viewer) or (not viewer and self._drive is not None):
                return self.status()
            view = self._ctx.load_settings()
            settings = view.get("aircraft", {})
            if source is None:
                if rejected_in(view, "aircraft.source"):
                    return {"ok": False, "reason": "Unknown aircraft source."}
                source = settings.get("source", "auto")
            if source not in SOURCES:
                reason = _DETAIL["off"] if source == "off" else "Unknown aircraft source."
                return {"ok": False, "reason": reason}
            if receiver_id is None:
                receiver_id = ""
            if not isinstance(receiver_id, str) or len(receiver_id) > 64:
                return {"ok": False, "reason": "Invalid receiver."}
            worker, stop = self._thread, self._stop
            if worker is None:
                stop = threading.Event()
                feed = Feed(self._owner, self._position, settings, stop,
                            self._batch, self._set_state)
                worker = threading.Thread(target=self._run, args=(feed, source, receiver_id),
                                          name="aircraft", daemon=True)
            drive = None if viewer else _Drive(session_id, time.time() if self._thread else 0)
            with stop_gate.beginning(stopped) as late:
                if late:
                    return _overtaken("aircraft source")
                begins = self._thread is None
                self._stop, self._thread = stop, worker
                if viewer:
                    self._viewer = True
                else:
                    self._drive = drive
            if begins:
                self._tracker = AircraftTracker()
                self._frames = LiveRing(20_000)
                self._state = "starting"
                self._source, self._receiver = source, receiver_id
                worker.start()
            return self.status()

    def _run(self, feed, source, receiver_id):
        try:
            feed.run(source, receiver_id, lambda: self._drive is not None)
        except (OSError, ValueError):
            self._set_state("failed", source)
        finally:
            with self._lock:
                if self._state != "unconfirmed":
                    self._state = "off" if self._stop.is_set() else "failed"
                self._thread = None
                self._viewer = False
                self._drive = None
                self._finish_capture()

    def _set_state(self, state, source, receiver=""):
        with self._lock:
            self._state, self._source, self._receiver = state, source, receiver
            if state == "running":
                self._tracker.new_decoder()
                if self._drive:
                    self._drive.tracker.new_decoder()

    def _batch(self, source, stamp, reports, frames):
        fix = self._position.current()
        with self._lock:
            drive = self._drive
            if not self._viewer and drive is None:
                return
            ready = drive is not None and drive.ready(self._position, fix)
            for frame in frames:
                self._frames.add((stamp, frame))
            points = []
            for report in reports:
                plane = self._tracker.update(report, now=stamp, fix=fix, source=source)
                if plane and self._tracker.last_added:
                    points.append((plane.icao, plane.callsign, self._tracker.last_added))
                if drive is not None:
                    if not ready or (source == "rtl_adsb" and plane is None):
                        continue
                    plane = drive.tracker.update(report, now=stamp + drive.shift, fix=fix,
                                                 source=source, since=drive.since)
                if plane:
                    self._ctx.hub.publish("aircraft", plane)
            if self._recording:
                self._append_capture(stamp, frames, points)

    def _append_capture(self, stamp, frames, points):
        try:
            for point in points:
                self._captures.add_point(point)
            ticks = round((stamp - self._recording["frame_epoch"]) * 12_000_000)
            for frame in frames:
                self._captures.add_frame(ticks, frame)
            self._recording["points"] += len(points)
            self._recording["frames"] += len(frames)
            if not self._captures.status()["active"]:
                self._recording = None
        except (OSError, ValueError, OverflowError):
            self._finish_capture()
            self._capture_error = "Could not write the aircraft capture."

    def _finish_capture(self):
        if self._recording:
            self._recording = None
            try:
                self._captures.stop()
            except OSError:
                self._capture_error = "Could not finish the aircraft capture."

    def _capture_status(self):
        info = self._captures.status()
        counts = self._recording or {}
        return dict(info, name=info["stem"], size=info["bytes"], points=counts.get("points", 0),
                    frames=counts.get("frames", 0), reason=self._capture_error or info["reason"])

    def capture(self, on, *, stopped: Admission | None = None):
        """Record what is heard, or finish. *stopped* is as for :meth:`start_viewer`. Finishing
        never asks it."""
        with self._lock:
            if type(on) is not bool:
                return {"ok": False, "reason": "Choose whether to record."}
            if on and not self._viewer:
                return {"ok": False, "reason": "Start the aircraft viewer first."}
            if on and self._thread and self._stop.is_set():
                return {"ok": False, "reason": "Aircraft reception is closing."}
            if on and not self._recording:
                # The files take longer than STOP ALL may wait. Its stop of this feed waits for the
                # lock held here, and ends the recording too.
                with stop_gate.beginning(stopped) as late:
                    if late:
                        return _overtaken("aircraft capture")
                self._capture_error = ""
                points = [(p.icao, p.callsign, point) for p in self._tracker.snapshot()
                          for point in self._tracker.route(p.icao)]
                frames = self._frames.items()
                count = len(frames)
                try:
                    stem = self._captures.start(points, frames)
                    # The recorder keeps its offset after a lost fix. A fresh reading could differ.
                    self._recording = dict(frame_epoch=stem_time(stem) - self._captures.shift,
                                           points=len(points), frames=count)
                except (OSError, ValueError, OverflowError):
                    self._capture_error = "Could not start the aircraft capture."
            elif not on:
                self._finish_capture()
            status = self._capture_status()
            return {"ok": status["active"] == on and not self._capture_error, **status}

    def list(self, cursor=0, limit=500):
        cursor = codec.integer(cursor)
        limit = codec.integer(limit, 1, 500)
        with self._lock:
            changes = self._tracker.changes(cursor)[:limit]
            end = changes[-1][0] if changes else self._tracker.seq
            dropped = self._tracker.dropped
        now, fix = time.time(), self._position.current()
        rows = [_row(plane, fix, now) for _, plane in changes]
        rows.sort(key=lambda r: (r["distance_km"] is None, r["distance_km"],
                                 -r["last_seen"], r["icao"]))
        return codec.Page(rows, end, dropped)

    def detail(self, icao):
        with self._lock:
            plane = self._tracker.get(icao)
        if plane:
            return _row(plane, self._position.current(), time.time())
        return None

    def route(self, icao):
        with self._lock:
            points = self._tracker.route(icao)
        return [point.to_json() for point in points]

    def status(self):
        with self._lock:
            frames = self._frames.stats()
            listening = self._state in ("system", "running")
            return dict(ok=True, reason="", state=self._state, detail=_DETAIL[self._state],
                        source=self._source, receiver_id=self._receiver, listening=listening,
                        viewer=self._viewer, drive=self._drive is not None,
                        shared=self._viewer and self._drive is not None,
                        waiting_for_fix=self._drive is not None and self._drive.shift is None,
                        aircraft=len(self._tracker.snapshot()), raw=self._source == "rtl_adsb",
                        frames=frames["count"] + frames["dropped"], capture=self._capture_status())

    def _detach(self, *, viewer=False, drive=False):
        with self._lock:
            thread = self._thread
            if not thread:
                return
            if self._viewer and not viewer:
                self._drive = None
                return
            if self._drive and not drive:
                self._viewer = False
                self._finish_capture()
                return
            self._stop.set()
        if thread is not threading.current_thread():
            thread.join()

    def stop_viewer(self):
        self._detach(viewer=True)
        return self.status()

    def stop(self):
        self._detach(drive=True)
        return self.status()

    def running(self) -> bool:
        """Whether work is running now, for what STOP ALL says. Takes no lock."""
        return self._thread is not None

    def cancel_all(self):
        # A start holds the lock until its worker runs, and the worker must find the stop then.
        self._stop.set()
        self._detach(viewer=True, drive=True)

    def close(self):
        with self._lock:
            self._closed = True
        self.cancel_all()


def build(ctx):
    return AircraftService(ctx.service("receiver_owner"), ctx.service("position"),
                           ctx.service("capture_library"), ctx)
