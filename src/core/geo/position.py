"""Choose one live receiver for both current and delayed positions."""

import threading
import time
from datetime import datetime, timezone

from src.config.settings_schema import rejected_in
from src.core.field.geo import Fix, FixHistory, freshness

from . import gpsd

_MIN_UTC = datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp()


def _preference(value: str) -> str:
    if value in ("auto", "gpsd", "off"):
        return value
    if not isinstance(value, str):
        raise ValueError("invalid GPS source")
    port = value.removeprefix("nmea:")
    if not port.strip() or len(port) > 59 or any(c in port for c in "\x00\r\n"):
        raise ValueError("invalid GPS port")
    return f"nmea:{port}"


def _health(fix: Fix | None, details: dict, now: float, max_hdop: float) -> dict:
    state = freshness(fix, now)
    age = details.get("age")
    reason = "finding_satellites" if details else "missing"
    if age is not None and age > 15:
        reason = "silent"
    if fix is not None:
        age = abs(now - fix.time_utc)
        utc = details.get("utc")
        if not fix.sure:
            state, reason = "rejected", "untrusted"
        elif (utc if utc is not None else fix.time_utc) < _MIN_UTC:
            state, reason = "rejected", "invalid_time"
        elif abs(fix.lat) < 0.000001 and abs(fix.lon) < 0.000001:
            state, reason = "rejected", "invalid_location"
        elif max_hdop and fix.hdop is not None and fix.hdop > max_hdop:
            state, reason = "rejected", "hdop"
        elif state == "fresh":
            reason = "ready"
        elif reason != "silent":
            reason = "stale"
    return {"state": state, "reason": reason, "age_seconds": age,
            "detected": bool(details), "usable": state == "fresh"}


def _snapshot(fix, details, selected):
    visible = (fix is not None and selected["state"] != "rejected"
               and selected["age_seconds"] <= 10)
    status = dict(selected, valid=visible, device=details.get("device"), mode=details.get("mode"),
                  satellites=details.get("satellites"), hdop=details.get("hdop"))
    if fix is not None:
        status.update(satellites=fix.satellites, hdop=fix.hdop, sure=fix.sure)
    if not visible:
        status["status"] = "stale" if selected["state"] == "stale" else "no_fix"
        return status
    status.update(status="fix", fix=fix.to_json(), latitude=fix.lat, longitude=fix.lon,
                  speed=fix.speed_mps, utc=details.get("utc") or fix.time_utc)
    if fix.source == "gpsd":
        for name in ("altMSL", "altHAE", "epx", "epy", "epv"):
            status[name] = details.get(name)
    else:
        status.update(altMSL=fix.alt_m, mode=2 if fix.quality == "2d" else 3)
    return status


class PositionService:
    def __init__(self, tracker, load_settings, hub):
        self._tracker = tracker
        self._load_settings = load_settings
        self._hub = hub
        self._lock = threading.Lock()
        self._unsubscribe = None
        self._watch = None
        self._closed = False
        self._pref = None
        self._last_status = None

    def _configure(self, settings, pref=None) -> bool:
        gps = settings.get("gps", {})
        if pref is None and rejected_in(settings, "gps.source"):
            raise ValueError("invalid GPS source")
        source = _preference(gps.get("source", "auto") if pref is None else pref)
        address = gps.get("gpsd_host", "127.0.0.1"), gps.get("gpsd_port", 2947)
        limit = gps.get("max_hdop", gps.get("gps_max_hdop", settings.get("gps_max_hdop")))
        max_hdop = limit if limit in (2, 5, 10) else 0
        if self._unsubscribe is not None and (
                source, address, max_hdop) == (self._pref, self._address, self._max_hdop):
            return False
        self._pref, self._address, self._max_hdop = source, address, max_hdop
        self._gpsd = None, {}
        self._history = FixHistory()
        self._first = self._last = None
        return True

    def _select(self, *, snapshot=False):
        pref = "off" if self._closed else self._pref
        if self._unsubscribe is None or pref == "off":
            off = pref == "off"
            return None, {"source": "off" if off else None, "preference": self._pref,
                          "state": "off" if off else "missing", "reason": "off" if off else "idle",
                          "usable": False, "valid": False, "sources": {}, "status": "no_fix"}

        readings = {"gpsd": self._gpsd}
        if self._tracker is not None:
            readings.update({f"nmea:{port}": reading
                             for port, reading in self._tracker.readings().items()})
        if pref != "auto":
            readings.setdefault(pref, (None, {}))
        now = time.time()
        health = {name: _health(fix, details, now, self._max_hdop)
                  for name, (fix, details) in readings.items()}

        def rank(name):
            h = health[name]
            return (h["usable"], h["detected"], h["reason"] != "silent", name == "gpsd",
                    -(h["age_seconds"] if h["age_seconds"] is not None else float("inf")))

        source = max(readings, key=rank) if pref == "auto" else pref
        fix, details = readings[source]
        selected = health[source]
        usable = selected["usable"]
        if usable:
            key = source, details.get("at", fix.time_utc)
            if key != self._last:
                self._history.add(fix)
                self._last = key
                if self._first is None:
                    self._first = fix.time_utc

        status = dict(selected, preference=pref, source=source, sources=health)
        if snapshot:
            status = _snapshot(fix, details, status)
        return fix if usable else None, status

    def current(self) -> Fix | None:
        self.start()
        with self._lock:
            return self._select()[0]

    def nearest(self, time_utc: float) -> Fix | None:
        self.start()
        with self._lock:
            if self._select()[0] is None or time_utc < self._first:
                return None
            return self._history.nearest(time_utc)

    def status(self) -> dict:
        with self._lock:
            return self._select(snapshot=True)[1]

    def _changed(self):
        with self._lock:
            _, status = self._select()
            change = {key: status[key] for key in ("source", "state", "reason")}
            if self._last_status == change:
                return
            self._last_status = change
        self._hub.publish("status", dict(change, service="position"))

    def _listen(self, address, watch):
        def report(fix, details):
            with self._lock:
                if watch.stop.is_set():
                    return
                self._gpsd = fix, details
            self._changed()

        while not watch.stop.is_set():
            try:
                watch.run(address, report)
            except OSError:
                pass
            report(None, {})
            if watch.stop.wait(2):
                return

    def _connect(self):
        if self._watch is not None:
            self._watch.cancel()
            self._watch = None
        if self._pref in ("auto", "gpsd"):
            self._watch = gpsd.Watch()
            threading.Thread(target=self._listen, args=(self._address, self._watch),
                             name="gpsd", daemon=True).start()

    def set_source(self, pref: str):
        with self._lock:
            if self._unsubscribe is None:
                self._pref = _preference(pref)
                return
            if not self._configure(self._load_settings(), pref):
                return
            self._connect()
        self._changed()

    def start(self):
        with self._lock:
            if self._closed or self._unsubscribe is not None:
                return
            self._configure(self._load_settings(), self._pref)
            self._unsubscribe = (self._tracker.subscribe(self._changed)
                                 if self._tracker is not None else lambda: None)
            self._connect()
        self._changed()

    def cancel_all(self):
        with self._lock:
            if self._watch is not None:
                self._watch.cancel()
                self._watch = None
            if self._unsubscribe is not None:
                self._unsubscribe()
                self._unsubscribe = None
            self._gpsd = None, {}

    def close(self):
        with self._lock:
            self._closed = True
        self.cancel_all()


def build(ctx):
    return PositionService(ctx.gps_tracker, ctx.load_settings, ctx.hub)
