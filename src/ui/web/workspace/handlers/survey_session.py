"""Local, receive-only surveys over the app's existing report streams."""

import json
from dataclasses import replace
from hashlib import blake2s, sha256
from secrets import token_bytes, token_hex
from threading import Lock, RLock
from types import SimpleNamespace

from flask import abort

from src.core.alerts.categories import load_categories
from src.core.alerts.evidence_log import EvidenceLog
from src.core.alerts.quiet_hours import audio_muted
from src.core.alerts.recon import _DEFAULT_CATEGORIES, _RECON_CATEGORIES
from src.core.drive.recorder import DriveRecorder
from src.protocols.dragon_detector import NAME, DragonDetectorProtocol
from src.ui.web import gate_api


DISTINCT_LIMIT = 10_000


class _SurveyLog(EvidenceLog):
    def append(self, alert):
        return super().append(replace(alert, key="redacted", name="", sources=(),
                                      receiver=None, evidence=("redacted",), vendor=""))


class _Reports:
    """One Recon source. The survey owns the board observer, never the detector link."""

    def __init__(self, field, boards, detectors):
        self.field = field
        self.boards = boards
        self.detectors = detectors
        self.feed = field.service("boards") if boards else None
        self.record = "survey_" + token_hex(12)
        self.guard = Lock()
        self.salt = token_bytes(32)
        self.seen = set()
        self.total = 0
        self.limited = False
        self.received = 0
        self.released = False

    def start(self, session_id, request):
        if not self.feed:
            return {"ok": True}
        with self.feed._lock:
            if self.feed.running():
                return {"ok": False}
            result = self.feed.start(self.record, {"ports": list(self.boards)})
            if not result.get("running") or result.get("session_id") != self.record:
                return {"ok": False}
            if tuple(result["ports"]) != self.boards:
                self.feed.stop()
                return {"ok": False}
            return result

    def count(self, kind, item):
        if not item.address:
            return
        identity = (kind, getattr(item, "address_type", ""), item.address.upper())
        digest = blake2s(json.dumps(identity).encode(), key=self.salt, digest_size=16).digest()
        if self.total < DISTINCT_LIMIT:
            self.seen.add(digest)
            self.total = len(self.seen)
        elif digest not in self.seen:
            self.limited = True

    def subscribe(self, channel, offer):
        def accept(item):
            with self.guard:
                if self.released:
                    return
                if channel == "detector":
                    if not any(ref.family == "dragon" and ref.id in self.detectors
                               for ref in item.sources):
                        return
                    # The link's key identifies a detector/category pair, not a device.
                    self.received += 1
                elif item.source.family != "board" or item.source.id not in self.boards:
                    return
                elif channel == "observation" and item.session_id != self.record:
                    return
                else:
                    self.count(item.kind if channel == "observation" else "wifi", item)
            offer(item)

        return self.field.hub.subscribe(channel, accept)

    def stop(self):
        if self.feed:
            with self.feed._lock:
                if self.feed.status()["session_id"] == self.record and self.feed.stop()["running"]:
                    return
        with self.guard:
            self.released = True
            self.seen.clear()
            self.salt = b""

    def begin(self, engine, settings):
        # Recon passes the entire start request to each source. BoardSource accepts
        # only ports. Scope that adaptation and the input filter to this locked start.
        def service(name):
            return self if name == "boards" else self.field.service(name)

        original = engine._ctx
        engine._ctx = SimpleNamespace(hub=self, service=service, load_settings=lambda: settings)
        try:
            result = engine.start({"sources": ["boards"]})
        finally:
            engine._ctx = original
        if not result.get("running"):
            abort(409, "Survey could not start. Check the report inputs again.")
        path = engine._log.path.with_name(self.record + ".jsonl")
        engine._log = _SurveyLog(path)
        self.log = engine._log


def _policy(field, settings):
    prefs = settings.get("alerts", {})
    categories = prefs.get("recon_categories")
    chosen = (set(categories) & _RECON_CATEGORIES if isinstance(categories, list)
              else _DEFAULT_CATEGORIES)
    watch = field.service("alert_watch")
    quiet = audio_muted(watch)
    volume = prefs.get("volume", "medium")
    return dict(categories=[c["label"] for c in load_categories() if c["key"] in chosen],
                display=prefs.get("recon_display_min", "low"),
                notice=prefs.get("recon_alert_min", "medium"),
                tones=bool(prefs.get("tones", True) and prefs.get("survey_audio", False)
                           and volume != "off" and not quiet),
                volume=volume, muted=len(prefs.get("mute", [])))


def _inputs(field, engine, drive, settings):
    feed = field.service("boards")
    connected = [dev for dev in field.device_manager.list_connected() if dev.firmware == NAME]
    ports = set(feed.connected()) if feed else set()
    boards = tuple(sorted(ports.difference(dev.port for dev in connected)))
    link = field.service("dragon")
    history = link.status() if link else {}
    detectors = tuple(sorted(dev.port for dev in connected if link and field.ingestor and
                             isinstance(field.ingestor.parser_for(dev.port), DragonDetectorProtocol)))
    versions = history.get("versions", {})
    state = drive.state()
    record = state["session"]["id"] if state["active"] else ""
    position = state["position"]
    source = feed.status() if feed else {}
    reason = ""
    if engine.running() or engine._owned or (engine._worker and engine._worker.is_alive()):
        reason = "A survey is running or stopping."
    elif not boards and not detectors:
        reason = "Connect a supported detector or a board with a report feed."
    elif any(field.device_manager.gate(port) for port in boards + detectors):
        reason = "Check the device prompt in Inventory before starting."
    elif boards and source["running"] and (not record or source["session_id"] != record):
        reason = "Another session owns the board feed."
    elif record and (state["state"] == "stopping" or
                     any(ref["family"] != "board" for ref in state["session"]["sources"])):
        reason = "Finish this drive in Drive. Only passive board drives can switch here."
    elif record and settings.get("uploads", {}).get("auto_upload"):
        reason = "Turn off automatic uploads before switching."
    choices = _policy(field, settings)
    choices.update(boards=len(boards), connected=len(connected), supported=len(detectors),
                   position=bool(position.get("usable")), sure=bool(position.get("sure")),
                   drive=record, reason=reason)
    identities = []
    for port in boards + detectors:
        choice = field.device_manager.stop_selection(port)
        if choice is None:
            abort(409, "The connected inputs changed. Check the survey again.")
        identities.append((port, choice.firmware, choice.generation))
    content = [choices, identities, settings.get("alerts"), engine._log.path.name if engine._log else ""]
    check = sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    choices.update(check=check, versionReplies=sum(p in versions for p in detectors),
                   pastReports=history.get("alerts", 0))
    return choices, boards, detectors


def _save_drive(field, drive, record):
    # Drive releases inputs even on a write failure. Flush while they are
    # still attached, and refuse the switch if the recorder kept a retry batch.
    recorder = DriveRecorder.active(field.service("drive_store"), record)
    if recorder is None:
        abort(409, "Drive changed. Check the survey again.")
    recorder.checkpoint()
    if recorder._batch is not None:
        return "Drive save failed. Recording continues. Check local storage."
    # The local stop path saves without offering files to an upload queue.
    drive.cancel_all()
    if recorder.session.state != "stopped":
        try:
            drive.resume(record)
        except (OSError, RuntimeError, ValueError):
            return "Final save failed. Drive interrupted. Check recovery in Drive."
        return "Final save failed. Drive resumed. Check local storage."
    return ""


def bind(services):
    current = None
    guard = RLock()

    def engines():
        field = services.field
        engine, drive = field.service("recon"), field.service("drive")
        if not engine or not drive:
            abort(503, "Survey or drive service unavailable. Reopen Evidence.")
        return field, engine, drive

    def stopped(engine):
        return (current.released and not engine.running() and not engine._owned and
                not (engine._worker and engine._worker.is_alive()))

    def snapshot(call, message=""):
        field, engine, drive = engines()
        with guard, drive._lock, engine._lock:
            view, _, _ = _inputs(field, engine, drive, field.load_settings())
            owned = current if current and current.log is engine._log else None
            view.update(kind="surveySession", running=engine.running(), message=message,
                        limit=DISTINCT_LIMIT, record="", stopped=False)
            if owned:
                state = engine.state()
                feed = owned.feed.status() if owned.feed else {}
                lost = bool(owned.feed and feed["session_id"] != owned.record)
                with owned.guard:
                    view.update(record=owned.log.path.name, distinct=owned.total,
                                limited=owned.limited, reports=owned.received,
                                observers=len(owned.boards), links=len(owned.detectors),
                                retired=state["dropped"], observations=state["observations"],
                                logged=owned.log.saved, errors=owned.log.errors,
                                low=owned.log.dropped, issues=bool(state["errors"]),
                                feedLost=lost and engine.running(), stopped=stopped(engine))
            return view

    def selected(call, field, engine, drive, settings):
        view, boards, detectors = _inputs(field, engine, drive, settings)
        switch = call.command["id"] == "surveySession.switch"
        if view["reason"]:
            abort(409, view["reason"])
        if bool(view["drive"]) != switch:
            abort(409, "Check the active drive before switching.")
        if view["check"] != call.request["record"]:
            abort(409, "Survey inputs changed. Check the survey again.")
        return view, boards, detectors

    def subjects(call):
        field, engine, drive = engines()
        with guard, drive._lock, engine._lock:
            view, _, _ = selected(call, field, engine, drive, field.load_settings())
            inputs = f'Board inputs {view["boards"]} · detector links {view["supported"]}'
            return ("survey:" + view["check"], view["drive"] or "idle", inputs)

    def review(call):
        _, record, inputs = call.subjects
        save = "" if record == "idle" else f"Save and stop drive {record} first. "
        return (save + f"{inputs}. "
                "Continue off-page and write redacted alerts under alerts/recon. "
                "No device commands. Stop in Evidence or with STOP ALL.")

    def begin(call):
        nonlocal current
        field, engine, drive = engines()
        gate_api.asked_here(field.local_only, field.behind_proxy, "Survey inputs are selected")
        with field.starting() as ready, guard, drive._lock, engine._lock:
            if not ready:
                abort(503, "The app is closing.")
            settings = field.load_settings()
            view, boards, detectors = selected(call, field, engine, drive, settings)
            record = view["drive"]
            if record:
                failure = _save_drive(field, drive, record)
                if failure:
                    return snapshot(call, failure)
            reports = _Reports(field, boards, detectors)
            reports.begin(engine, settings)
            current = reports
            return snapshot(call, f"Drive {record} saved." if record else "")

    def stop(call):
        _, engine, _ = engines()
        with guard:
            with engine._lock:
                if (not current or current.log is not engine._log or
                        call.request["record"] != current.log.path.name or not engine.running()):
                    abort(409, "Choose the running survey.")
            engine.stop()
            if not call.access.capabilities.get("local"):
                with engine._lock:
                    return dict(kind="surveyReceipt", stopped=stopped(engine))
            return snapshot(call)

    begin.subjects = subjects
    begin.review = review
    stop.classify = lambda call: ({"STOP"}, set())
    return {"surveySession.check": snapshot, "surveySession.start": begin,
            "surveySession.switch": begin, "surveySession.stop": stop}
