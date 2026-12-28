"""Choose one live receiver for both current and delayed positions."""

import hashlib
import json
import logging
import math
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Literal, get_args

from src.config.settings_schema import rejected_in
from src.core.field.geo import Fix, FixHistory, freshness

from . import gpsd
from .receiver_inventory import Port, Usb, identity, ports, reservation

log = logging.getLogger(__name__)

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
    receipt_age = details.get("age", 0)
    if not isinstance(receipt_age, (int, float)) or not math.isfinite(receipt_age) or receipt_age < 0:
        return dict(state="missing", reason="missing", age_seconds=None, detected=True, usable=False)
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
        elif receipt_age > 5:
            state, reason = "stale", "silent" if receipt_age > 15 else "stale"
        elif state == "fresh":
            reason = "ready"
        elif reason != "silent":
            reason = "stale"
    return {"state": state, "reason": reason, "age_seconds": age,
            "detected": bool(details), "usable": state == "fresh"}


def _snapshot(fix, details, selected):
    visible = (fix is not None and selected["state"] != "rejected"
               and selected["age_seconds"] is not None and selected["age_seconds"] <= 10)
    status = dict(selected, valid=visible, device=details.get("device"), mode=details.get("mode"),
                  satellites=details.get("satellites"), hdop=details.get("hdop"))
    if fix is not None:
        status.update(satellites=fix.satellites, hdop=fix.hdop, sure=fix.sure)
    if not visible:
        status["status"] = "stale" if selected["state"] == "stale" else "no_fix"
        return status
    status.update(status="fix", fix=fix.to_json(), latitude=fix.lat, longitude=fix.lon,
                  speed=fix.speed_mps, utc=details.get("utc") or fix.time_utc,
                  # Only a dated fix says how far off the system clock is.
                  utc_monotonic=details.get("at") if details.get("utc") else None,
                  utc_received=(details.get("received")
                                if details.get("utc") and details.get("steady") else None))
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
class Release:
    at: float
    source: str | None
    reader: Literal["No reader", "Detached", "Unconfirmed"]


@dataclass(frozen=True)
class _Choice:
    key: str
    label: str
    kind: Kind
    usb: Usb | None
    vouch: int | None

    def follows(self, port, link):
        return self.key == port.key and self.vouch is not None and self.vouch == link


@dataclass(frozen=True)
class _Config:
    address: tuple[str, int]
    limit: int

    def digest(self):
        return hashlib.sha256(json.dumps([self.address, self.limit]).encode()).hexdigest()


def _config(settings):
    gps = settings.get("gps", {})
    address = gps.get("gpsd_host", "127.0.0.1"), gps.get("gpsd_port", 2947)
    limit = gps.get("max_hdop", gps.get("gps_max_hdop", settings.get("gps_max_hdop")))
    return _Config(address, limit if limit in (2, 5, 10) else 0)


class ChoiceError(ValueError):
    def __init__(self, code="stale", message="GPS choice changed. Review again.", field=None):
        super().__init__(message)
        self.code = code
        self.field = field


CHANGED = "Receiver changed. Read GPS sources again."
BLOCKED = {
    "Reserved": "Port reserved. GPS left it alone.",
    "Reservation unknown": "Cannot verify the reservation.",
    "Ambiguous": "Cannot distinguish this receiver.",
}


def refusal(source, op):
    port = source.port
    if op == "handheld" and port and not port.unique:
        return "Cannot distinguish this USB receiver."
    if source.availability in BLOCKED:
        return BLOCKED[source.availability]
    if port is None:
        return CHANGED
    if op == "handheld":
        if not port.bridge:
            return "This is not a handheld candidate."
        if not port.connected or source.link is None:
            return "Connect this port under Serial ports first."
    elif not port.connected or source.link is None or source.availability != "Receiving":
        return "Waiting for a GPS stream. Connect this port under Serial ports."
    return ""


def target(state, op, key, expected):
    if op not in ("pin", "auto", "gpsd", "off", "handheld", "clear"):
        raise ChoiceError("invalid", "Choose a GPS operation.", "op")
    if (op in ("pin", "handheld", "clear")) != (key is not None):
        raise ChoiceError("invalid", "Check the receiver for this operation.", "key")
    source = next((s for s in state.sources if s.key == key), None)
    if key is not None:
        if source is None or (op == "clear" and key != state.handheld):
            raise ChoiceError("missing", CHANGED)
        if op != "clear" and (source.port is None or key == "gpsd"):
            raise ChoiceError("missing", CHANGED)
        if op != "clear" and (reason := refusal(source, op)):
            raise ChoiceError("conflict", reason)
    if state.version != expected:
        raise ChoiceError()
    return source


def vouches(source):
    return bool(source and source.port and not source.port.known
                and source.trust in (None, "Choose", "Vouched"))


def _absent(choice):
    source = Source(choice.key, choice.label, choice.kind, "Gone", "missing",
                    None, None, None, False, False, None)
    return _Reading(source, "nmea:" + choice.label, None, {}, _health(None, {}, 0, 0))


def evidence(state, source, op):
    port = source.port if source else None
    return (("version", str(state.version)), ("mode", state.mode), ("pin", state.pin or ""),
            ("handheld", state.handheld or ""), ("target", source.key if source else ""),
            ("generation", str(port.generation) if port else ""),
            ("link", str(source.link) if source else ""),
            ("eligible", "yes" if not source or op == "clear" or not refusal(source, op) else "no"),
            ("vouch", str(op in ("pin", "handheld") and vouches(source))),
            ("trust", (source.trust or "") if source else ""))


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
    release: Release | None
    others: int
    at: float
    expires: float
    saved: bool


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


def _reading(port, pair, now, limit, *, watching=True, link=None, named=False, vouched=False):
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
        label = port.label
        kind = ("Dedicated candidate" if port.hint == "dedicated" else
                "Board stream" if details or port.hint is None else "Possible handheld")
        if named:
            kind = "Handheld fallback"
        if not details:
            trust = None
        elif details.get("air") == ():
            trust = "Proved"
        elif port.known or details.get("air") is not None:
            trust = "Refused"
        else:
            trust = "Vouched" if vouched else "Choose"
            if vouched and fix:
                fix = replace(fix, sure=True)
        availability = port.blocked or ("Gone" if not port.connected else
                                        "Receiving" if details else "Waiting for a stream")
    health = _health(fix, details, now, limit)
    if port and availability not in ("Receiving", "Waiting for a stream"):
        health.update(state="missing", reason="missing", usable=False)
        fix = None
    elif not port and not watching:
        health.update(state="missing", reason="idle", usable=False)
    age = details.get("age")
    if not isinstance(age, (int, float)) or not math.isfinite(age) or age < 0:
        age = None
    source = Source(key, label, kind, availability, health["reason"],
                    details.get("received") if age is not None else None, details.get("utc"),
                    age, health["usable"], bool(port and port.bridge and port.unique
                                                and port.connected and not port.blocked and link is not None),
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
    receiver = "handheld on " + active.label if active.kind == "Handheld fallback" else active.label
    return f"{why}. Using {receiver}."


class PositionService:
    def __init__(self, tracker, load_settings, hub, manager=None):
        self._manager = manager
        self._control = threading.RLock()
        self._pin = self._handheld = self._config = self._release = self._subscription = None
        self._active = self._previous = self._changed_at = None
        self._version = 1
        self._floor = 0.0
        self._history_source = None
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

    def _capture(self):
        readings = self._tracker.readings() if self._tracker is not None else {}
        if self._manager is not None:
            devices = ports(self._manager)
            links = self._tracker.links() if self._tracker is not None else {}
        else:
            links = {name: pair[1].get("link") for name, pair in readings.items()}
            devices = tuple(Port(identity(name, 0), name, 0, None, True, None, None,
                                 name, False, False, False) for name in sorted(readings))
        return devices, readings, links

    def _refresh(self, devices, links):
        # The USB name may move. Consent to trust a connection never moves with it.
        before = self._pin, self._handheld
        if self._handheld:
            match = next((p for p in devices if p.usb == self._handheld.usb and p.unique), None)
            if match and match.key != self._handheld.key:
                self._handheld = replace(self._handheld, key=match.key, label=match.label, vouch=None)
        for attr in ("_pin", "_handheld"):
            choice = getattr(self, attr)
            if choice and choice.vouch is not None:
                port = next((p for p in devices if p.key == choice.key), None)
                if (not port or not port.connected or port.known
                        or not choice.follows(port, links.get(port.port))):
                    setattr(self, attr, replace(choice, vouch=None))
        if before != (self._pin, self._handheld):
            self._version += 1

    def _evaluate(self, captured):
        self._refresh(captured[0], captured[2])
        return self._decide(*captured)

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
            named = self._handheld and self._handheld.usb == port.usb
            pinned = self._pin and self._pin.key == port.key
            if not (named or pinned or port.hint or pair[0] or pair[1] or pref == "nmea:" + port.port):
                others += 1
                continue
            if named and not port.unique:
                port = replace(port, blocked="Ambiguous")
            vouched = any(c and c.follows(port, link) for c in (self._pin, self._handheld))
            rows.append(_reading(port, pair, now, self._max_hdop, link=link,
                                 named=named and self._handheld.key == port.key, vouched=vouched))
        for choice in (self._pin, self._handheld):
            if choice and all(r.source.key != choice.key for r in rows):
                rows.append(_absent(choice))
        rows.sort(key=lambda r: get_args(Kind).index(r.source.kind))
        if self._pin:
            chosen = next(r for r in rows if r.source.key == self._pin.key)
        else:
            chosen = _select(rows, pref, self._active)
        if chosen is None:
            name = pref[5:]
            chosen = _absent(_Choice(identity(name, 0), name, "Board stream", None, None))
            rows.append(chosen)
        active = chosen.source if running and chosen.source.usable else None
        expires = 6.0
        if active:
            expires = max(0, 5.0 - max(active.age or 0, abs(now - chosen.fix.time_utc)))
        reason = _reason(mode, active, rows)
        if mode == "pin" and not active:
            reason += " " + (BLOCKED.get(chosen.source.availability)
                             or ("Board or firmware changed. Choose again." if self._pin
                                 and not chosen.source.port else chosen.source.label + " unavailable."))
        selection = Selection(
            version=self._version, mode=mode, pin=chosen.source.key if mode == "pin" else None,
            handheld=self._handheld.key if self._handheld else None, active=active.key if active else None,
            reason=reason, previous=self._previous, changed=self._changed_at,
            sources=tuple(r.source for r in rows), release=self._release, others=others,
            at=now, expires=expires, saved=mode == "pin" and self._pin is None,
        )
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
        if self._history_source is not None:
            # A cached fix from the next receiver can predate the changeover.
            self._floor = time.time()
        self._history = FixHistory()
        self._first = self._last = self._history_source = None

    def _apply(self, decision):
        state = decision.selection
        if self._active != state.active:
            self._previous, self._active, self._changed_at = self._active, state.active, state.at
        if self._history_source:
            key, link = self._history_source
            old = next((s for s in state.sources if s.key == key), None)
            if (old is None or old.link != link or old.reason == "untrusted"
                    or (old.port and (old.port.blocked or not old.port.connected))
                    or (state.active and state.active != key)):
                self._clear_history()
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
            return self._evaluate(captured).selection

    def current(self) -> Fix | None:
        self.start()
        captured = self._capture()
        with self._lock:
            decision = self._evaluate(captured)
            self._apply(decision)
            return decision.fix

    def nearest(self, time_utc: float) -> Fix | None:
        self.start()
        captured = self._capture()
        with self._lock:
            decision = self._evaluate(captured)
            self._apply(decision)
            if decision.fix is None or time_utc < self._first:
                return None
            return self._history.nearest(time_utc)

    def status(self) -> dict:
        captured = self._capture()
        with self._lock:
            decision = self._evaluate(captured)
            if "valid" in decision.status:
                return decision.status
            return _snapshot(decision.selected.fix, decision.selected.details, decision.status)

    def _changed(self, *, subscription=None, watcher=None):
        captured = self._capture()
        with self._lock:
            if ((subscription is not None and subscription is not self._subscription)
                    or (watcher is not None and watcher is not self._watch)):
                return
            decision = self._evaluate(captured)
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
                if watch is not self._watch or watch.stop.is_set():
                    return
                self._gpsd = fix, details
            self._changed(watcher=watch)

        while not watch.stop.is_set() and watch is self._watch:
            try:
                watch.run(address, report)
            except OSError:
                log.debug("GPS service unavailable", exc_info=True)
            report(None, {})
            if watch.stop.wait(2):
                return

    def config_id(self, op: str) -> str:
        if op in ("off", "handheld", "clear"):
            return ""
        return self._settings().digest()

    def _settings(self):
        try:
            return _config(self._load_settings())
        except Exception as error:
            raise ChoiceError("unavailable", "GPS settings unavailable. Read GPS sources again.") from error

    def _detach(self, *, stop):
        watch, self._watch = self._watch, None
        unsubscribe = None
        if stop:
            unsubscribe, self._unsubscribe = self._unsubscribe, None
            self._subscription = None
            self._clear_history()
        self._gpsd = None, {}
        source = self._active if stop else "gpsd"
        return watch, unsubscribe, source or ("gpsd" if watch else None)

    def _finish(self, detached):
        if detached is None:
            return
        watch, unsubscribe, source = detached
        result = "Detached" if watch or unsubscribe else "No reader"
        if watch:
            watch.stop.set()
        for end in (unsubscribe, watch.cancel if watch else None):
            if end is not None:
                try:
                    end()
                except Exception:
                    result = "Unconfirmed"
                    log.exception("Could not confirm GPS reader shutdown")
        with self._lock:
            if result != "No reader" or self._release is None:
                self._release = Release(time.time(), source, result)
                self._version += 1

    def _activate(self, pref, config):
        old = self._pref, self._config
        self._pref, self._config, self._max_hdop = pref, config, config.limit
        if old != (pref, config):
            self._clear_history()
        watch = pref in ("auto", "gpsd")
        detached = None
        if self._watch and (not watch or old[1].address != config.address):
            detached = self._detach(stop=False)
        if self._unsubscribe is None:
            token = self._subscription = object()
            self._unsubscribe = (self._tracker.subscribe(lambda: self._changed(subscription=token))
                                 if self._tracker is not None else lambda: None)
        if watch and self._watch is None:
            self._watch = gpsd.Watch()
            threading.Thread(target=self._listen, args=(config.address, self._watch),
                             name="gpsd", daemon=True).start()
        return detached

    def _off(self):
        self._pref = "off"
        self._pin = None
        return self._detach(stop=True)

    def _control_state(self):
        return self._pref, self._config, self._pin, self._handheld

    def choose(self, op: str, key: str | None, expected: int, config_id: str, *,
               reviewed=None) -> Selection:
        with self._control:
            config = None if op in ("handheld", "clear", "off") else self._settings()
            if config_id != (config.digest() if config else ""):
                raise ChoiceError()
            captured = self._capture()
            with self._lock:
                if self._closed:
                    raise ChoiceError("conflict", "The application is closing.")
                state = self._evaluate(captured).selection
                source = target(state, op, key, expected)
                if reviewed is not None and reviewed != evidence(state, source, op):
                    raise ChoiceError("missing", CHANGED)
                old = self._control_state()
                detached = None
                if op in ("pin", "handheld"):
                    port = source.port
                    blocked = reservation(self._manager, port.canonical)
                    if blocked:
                        raise ChoiceError("conflict", BLOCKED[blocked])
                    if self._tracker.links().get(port.port) != source.link:
                        raise ChoiceError("missing", CHANGED)
                    choice = _Choice(key, source.label,
                                     "Handheld fallback" if op == "handheld" else source.kind,
                                     port.usb, source.link if vouches(source) else None)
                    if op == "handheld":
                        self._handheld = choice
                    else:
                        self._pin = choice
                        detached = self._activate("nmea:" + port.port, config)
                elif op == "clear":
                    self._handheld = None
                elif op == "off":
                    detached = self._off()
                else:
                    self._pin = None
                    detached = self._activate(op, config)
                if old != self._control_state():
                    self._version += 1
            self._finish(detached)
            self._changed()
            return self.inspect()

    def set_source(self, pref: str):
        pref = _preference(pref)
        with self._control:
            if self._closed:
                return
            config = self._settings() if pref != "off" else None
            with self._lock:
                self._pin = None
                self._version += 1
                detached = self._off() if pref == "off" else self._activate(pref, config)
            self._finish(detached)
            self._changed()

    def _configure(self, settings, pref=None):
        if pref is None and rejected_in(settings, "gps.source"):
            raise ValueError("invalid GPS source")
        source = _preference(pref or settings.get("gps", {}).get("source", "auto"))
        return source, _config(settings)

    def start(self):
        with self._control:
            if self._closed or self._unsubscribe is not None or self._pref == "off":
                return
            settings = self._load_settings()
            pref, config = self._configure(settings, self._pref)
            with self._lock:
                old = self._control_state()
                if pref == "off":
                    self._pref = pref
                else:
                    self._activate(pref, config)
                if old != self._control_state():
                    self._version += 1
            self._changed()

    def cancel_all(self):
        with self._control:
            with self._lock:
                detached = self._detach(stop=True)
                # Inventory and its request context can already be gone during shutdown.
                if self._active is not None:
                    self._previous, self._active, self._changed_at = self._active, None, time.time()
                self._last_status = None
            self._finish(detached)

    def close(self):
        with self._control:
            with self._lock:
                self._closed = True
            self.cancel_all()


def build(ctx):
    return PositionService(ctx.gps_tracker, ctx.load_settings, ctx.hub, getattr(ctx, "device_manager", None))
