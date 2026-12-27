"""Choose one live receiver for both current and delayed positions."""

import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, get_args

from src.config.settings_schema import rejected_in
from src.core.field.geo import Fix, FixHistory, freshness

from . import gpsd
from .receiver_inventory import Port, identity, ports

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
        elif details.get("invalid_time") or (utc if utc is not None else fix.time_utc) < _MIN_UTC:
            state, reason = "rejected", "invalid_time"
        elif abs(fix.lat) < 0.000001 and abs(fix.lon) < 0.000001:
            state, reason = "rejected", "invalid_location"
        elif max_hdop and fix.hdop is not None and fix.hdop > max_hdop:
            state, reason = "rejected", "hdop"
        elif not math.isfinite(details.get("age", 0)) or details.get("age", 0) < 0:
            state, reason = "missing", "missing"
        elif details.get("age", 0) > 5:
            state, reason = "stale", "silent" if details["age"] > 15 else "stale"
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


Kind = Literal["GPS service", "Dedicated candidate", "Board stream", "Handheld fallback",
               "Possible handheld"]
Availability = Literal["Ambiguous", "Reserved", "Reservation unknown", "Gone",
                       "Waiting for a stream", "Receiving"]


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    kind: Kind
    availability: Availability
    reason: str
    received: float | None
    fix_time: float | None
    age: float | None
    usable: bool
    can_name: bool
    trust: Literal["Proved", "Vouched", "Choose", "Refused"] | None
    link: int | None = None
    port: Port | None = None


@dataclass(frozen=True)
class Selection:
    version: int
    mode: str
    pin: str | None
    handheld: str | None
    active: str | None
    reason: str
    previous: str | None
    changed: float | None
    sources: tuple[Source, ...]
    others: int
    at: float
    expires: float


@dataclass(frozen=True)
class _Reading:
    source: Source
    name: str
    fix: Fix | None
    details: dict
    health: dict


@dataclass(frozen=True)
class _Decision:
    selection: Selection
    selected: _Reading
    status: dict

    @property
    def fix(self):
        return self.selected.fix if self.selection.active else None


def _reading(port, pair, now, limit, *, watching=True, link=None):
    fix, details = pair
    if port is None:
        key = name = "gpsd"
        label = kind = "GPS service"
        trust = "Proved"
        if "at" in details:
            details = dict(details, age=time.monotonic() - details["at"])
        availability = "Receiving" if details else "Waiting for a stream"
    else:
        name = "nmea:" + port.port
        key = port.key
        label = port.port if port.canonical else "Invalid port"
        kind = ("Dedicated candidate" if port.hint == "dedicated" else
                "Board stream" if details or port.hint is None else "Possible handheld")
        trust = None if not details else "Proved" if details.get("air") == () else "Refused"
        availability = port.blocked or ("Gone" if not port.connected else
                                        "Receiving" if details else "Waiting for a stream")
    health = _health(fix, details, now, limit)
    if port and availability not in ("Receiving", "Waiting for a stream"):
        health.update(state="missing", reason="missing", usable=False)
        fix = None
    elif not port and not watching:
        health.update(state="missing", reason="idle", usable=False)
    age = details.get("age")
    if age is not None and (not math.isfinite(age) or age < 0):
        age = None
    source = Source(key, label, kind, availability, health["reason"],
                    details.get("received") if age is not None else None, details.get("utc"),
                    age, health["usable"], bool(port and port.bridge and port.unique),
                    trust, link, port)
    return _Reading(source, name, fix, details, health)


def _select(rows, pref, active):
    if pref and pref not in ("off", "auto"):
        return next((r for r in rows if r.name == pref), None)
    usable = [r for r in rows if r.source.usable]
    if usable:
        return min(usable, key=lambda r: (get_args(Kind).index(r.source.kind),
                                          r.source.key != active))
    # Preserve the legacy diagnostic source even when no fix can be used.
    return max(rows, key=lambda r: (r.health["detected"], r.source.reason != "silent",
                                    r.name == "gpsd", -(r.health["age_seconds"] or 0)))


def _reason(mode, active, rows):
    if mode == "off":
        return "Shared positioning off."
    if mode == "idle":
        return "No GPS consumer yet."
    if not active:
        if mode == "gpsd":
            return "Pinned GPS service unavailable. Automatic can use another receiver."
        return "No usable fix."
    if mode != "auto" or active.key == "gpsd":
        return f"Using {active.label}."
    failed = [r.source for r in rows
              if get_args(Kind).index(r.source.kind) < get_args(Kind).index(active.kind)]
    why = ", ".join(f"{s.label} ({s.availability if s.port and s.port.blocked else s.reason.replace('_', ' ')})"
                    for s in failed[:3])
    return f"{why}. Using {active.label}."


class PositionService:
    def __init__(self, tracker, load_settings, hub, manager=None):
        self._manager = manager
        self._active = self._previous = self._changed_at = None
        self._version = 1
        self._floor = 0.0
        self._max_hdop = 0
        self._gpsd = None, {}
        self._clear_history()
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
        self._clear_history()
        return True

    def _capture(self):
        devices = ports(self._manager) if self._manager is not None else None
        readings = self._tracker.readings() if self._tracker is not None else {}
        links = self._tracker.links() if self._tracker is not None else {}
        if devices is None:
            devices = tuple(Port(identity(name, 0), name, 0, None, True, None, None,
                                 name, False, False, False) for name in sorted(readings))
        return devices, readings, links

    def _decide(self, devices, readings, links):
        now = time.time()
        pref = "off" if self._closed else self._pref
        running = self._unsubscribe is not None and pref != "off"
        mode = "pin" if pref and pref.startswith("nmea:") else pref or "idle"
        rows = [_reading(None, self._gpsd, now, self._max_hdop, watching=self._watch is not None)]
        others = 0
        for port in devices:
            pair = readings.get(port.port, (None, {}))
            link = links.get(port.port)
            if pair[1].get("link") != link:
                pair = None, {}
            if not (port.hint or pair[1] or pref == "nmea:" + port.port):
                others += 1
                continue
            rows.append(_reading(port, pair, now, self._max_hdop, link=link))
        rows.sort(key=lambda r: get_args(Kind).index(r.source.kind))
        chosen = _select(rows, pref, self._active)
        if chosen is None:
            name = pref[5:]
            missing = Port(identity(name, 0), name, 0, None, False, None, None,
                           name, False, False, False)
            chosen = _reading(missing, (None, {}), now, self._max_hdop)
            rows.append(chosen)
        active = chosen.source if running and chosen.source.usable else None
        expires = 6.0
        if active:
            expires = max(0, 5.0 - max(active.age or 0, abs(now - chosen.fix.time_utc)))
        selection = Selection(self._version, mode, chosen.source.key if mode == "pin" else None,
                              None, active.key if active else None, _reason(mode, active, rows),
                              self._previous, self._changed_at, tuple(r.source for r in rows),
                              others, now, expires)
        if running:
            status = dict(chosen.health, preference=pref, source=chosen.name,
                          sources={r.name: r.health for r in rows})
        else:
            off = pref == "off"
            status = dict(source="off" if off else None, preference=self._pref,
                          state="off" if off else "missing", reason="off" if off else "idle",
                          usable=False, valid=False, sources={}, status="no_fix")
        return _Decision(selection, chosen, status)

    def _clear_history(self):
        self._history = FixHistory()
        self._first = self._last = self._history_source = None

    def _apply(self, decision):
        state = decision.selection
        if self._active != state.active:
            self._previous, self._active, self._changed_at = self._active, state.active, state.at
        if self._history_source:
            key, link = self._history_source
            old = next((s for s in state.sources if s.key == key), None)
            if (old is None or old.link != link or (old.port and (old.port.blocked or not old.port.connected))
                    or state.active and state.active != key):
                self._clear_history()
                self._floor = state.at
        fix = decision.fix
        if fix:
            row = decision.selected
            self._history_source = state.active, row.source.link
            key = state.active, row.details.get("at", fix.time_utc)
            if key != self._last:
                self._history.add(fix)
                self._last = key
                if self._first is None:
                    self._first = max(self._floor, fix.time_utc)

    def inspect(self) -> Selection:
        captured = self._capture()
        with self._lock:
            return self._decide(*captured).selection

    def current(self) -> Fix | None:
        self.start()
        captured = self._capture()
        with self._lock:
            decision = self._decide(*captured)
            self._apply(decision)
            return decision.fix

    def nearest(self, time_utc: float) -> Fix | None:
        self.start()
        captured = self._capture()
        with self._lock:
            decision = self._decide(*captured)
            self._apply(decision)
            if decision.fix is None or time_utc < self._first:
                return None
            return self._history.nearest(time_utc)

    def status(self) -> dict:
        captured = self._capture()
        with self._lock:
            decision = self._decide(*captured)
            if "valid" in decision.status:
                return decision.status
            return _snapshot(decision.selected.fix, decision.selected.details, decision.status)

    def _changed(self):
        captured = self._capture()
        with self._lock:
            decision = self._decide(*captured)
            self._apply(decision)
            status = decision.status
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
    return PositionService(ctx.gps_tracker, ctx.load_settings, ctx.hub, getattr(ctx, "device_manager", None))
