"""Current workspace evidence, independent of document and command revisions."""

import logging
import re
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from threading import Lock
from time import time
from typing import Callable, Generic, TypeVar
from uuid import uuid4

from flask import copy_current_request_context, request

from src.core import diagnostics, log_files
from src.core.alerts.notices import KINDS, Notice, Tally, WatchNotices
from src.core.drive.service import free_bytes
from src.ui.web.door import SignedIn

logger = logging.getLogger(__name__)
T = TypeVar("T")
SafetyState = dict
LIFETIME = 30


@dataclass(frozen=True)
class Reading(Generic[T]):
    value: T | None
    at: float | None = field(compare=False)
    good_for: float = LIFETIME
    unknown_because: str = ""


@dataclass(frozen=True)
class ServiceFailure:
    name: str
    reason: str


@dataclass(frozen=True)
class Count:
    n: int
    complete: bool


@dataclass(frozen=True)
class Stop:
    id: str
    request: dict


@dataclass(frozen=True)
class JobLine:
    kind: str
    label: str
    must_finish: bool = False
    progress: float | None = None
    stop: Stop | None = None


@dataclass(frozen=True)
class Jobs(Reading[tuple[JobLine, ...]]):
    complete: bool = True


@dataclass(frozen=True)
class Alerts(Reading[tuple[Notice, ...]]):
    current: Tally | None = None
    previous: Tally | None = None
    lost: int = 0
    temporary: bool | None = None
    scheduled_until: str | None = None
    placement: str = "bottom"
    complete: bool = True
    temporary_until: float = 0


@dataclass(frozen=True)
class WarningLine:
    message: str


@dataclass(frozen=True)
class DriveLine:
    active: bool
    state: str = "stopped"
    id: str | None = None
    started: float | None = None
    stored: int | None = None
    position_age: float | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Status:
    instance: str
    revision: int
    at: float = field(compare=False)
    safety: Reading[SafetyState]
    transmitting: Reading[Count]
    recordings: Reading[Count]
    jobs: Jobs
    warnings: Reading[tuple[WarningLine, ...]]
    drive: Reading[DriveLine]
    alerts: Alerts
    log: Reading[tuple[str, ...]]
    uploads: Reading[dict]
    free_bytes: Reading[int]
    receivers: Reading[tuple[dict, ...]]
    faults: Reading[list[dict]]
    failures: tuple[ServiceFailure, ...]


@dataclass
class Sources:
    safety: Callable
    service: Callable = lambda name: None
    work: Callable = lambda: None
    macro: Callable = lambda: None
    log: Callable = lambda: None
    surveys: Callable = dict
    stoppable: Callable = dict
    images: Callable = tuple
    leases: Callable = lambda owner: None
    faults: Callable = lambda: None
    notices: Callable = lambda: ((), 0)
    alert_settings: Callable = dict
    load: Callable | None = None
    clock: Callable = time
    instance: str = field(default_factory=lambda: uuid4().hex)
    lock: Lock = field(default_factory=Lock)
    last: Status | None = None
    causes: dict[str, tuple[type, str]] = field(default_factory=dict, repr=False)


def _drive(drive):
    if not drive.running():
        return DriveLine(False)
    state = drive.state()
    if not state["active"]:
        return DriveLine(False)
    session = state["session"]
    return DriveLine(True, state["state"], session["id"], session["started_at"],
                     state["counts"]["stored"], state["position"].get("age_seconds"),
                     tuple(w["code"] for w in state["warnings"] if not w["acknowledged"]))


def _uploads(queue):
    state = queue.state()
    waiting = []
    for row in state["waiting_files"]:
        services = {name if name in ("wigle", "wdgwars", "wardrift") else "other": status
                    for name, status in row["services"].items()}
        waiting.append(dict(ref=sha256(row["key"].encode()).hexdigest()[:12],
                            ready=row["ready"], services=services))
    return dict(mode=state["mode"], running=state["running"], waiting=waiting)


def _boards(state):
    ports = {row["port"] for row in state["still_running"]}
    certain = state["sure"] and not state["not_known"] and not state.get("app_work")
    return Count(len(ports), certain)


def _count(*parts):
    known = [part for part in parts if part.value is not None]
    if not known:
        return Reading(None, None, unknown_because=", ".join(p.unknown_because for p in parts))
    return Reading(Count(sum(p.value.n for p in known),
                         len(known) == len(parts) and all(p.value.complete for p in known)),
                   min(p.at for p in known))


def _log_tail():
    ring = diagnostics.get_ring_handler()
    if ring is None:
        return ()
    # Messages can contain device text, command arguments and exception details.
    header = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} [A-Z]+ [\w.-]+(?=:)")
    return tuple(match[0] for line in ring.records()[-50:] if (match := header.match(line)))


_ORDER = {kind: position for position, kind in enumerate(KINDS)}


def read_notices(services: Sources, read=None) -> Alerts:
    if read is None:
        def read(name, query):
            try:
                return Reading(query(), services.clock())
            except Exception:
                logger.exception("Workspace status could not read %s", name)
                return Reading(None, None, unknown_because=f"{name} read failed")

    settings = read("alert settings", services.alert_settings)
    saved = settings.value or {}
    book = read("notices", services.notices)

    def detections():
        watch = services.service("alert_watch")
        return watch.notices(saved) if watch is not None else WatchNotices()

    watch = read("alert_watch", detections)
    reason = ", ".join(part.unknown_because for part in (settings, book, watch) if part.unknown_because)
    if watch.value is None and book.value is None:
        return Alerts(None, None, unknown_because=reason, complete=False)
    events, lost = book.value or ((), 0)
    seen = watch.value or WatchNotices()
    rows = sorted((*events, *seen.rows), key=lambda row: (_ORDER[row.kind], -row.priority, -row.at))
    return Alerts(tuple(rows), min(part.at for part in (book, watch) if part.at is not None),
                  unknown_because=reason, current=seen.current, previous=seen.previous,
                  lost=lost, temporary=seen.temporary if watch.value else None,
                  scheduled_until=seen.scheduled_until, temporary_until=seen.temporary_until, complete=not reason,
                  placement="top" if saved.get("placement") == "top" else "bottom")


JOB_LABELS = {
    "handheld_logs": "the handheld log link",
    "macro": "the macro being played", "drive": "the Drive session",
    "boards": "the boards' feed to Drive", "sdr": "the SDR jobs", "listen": "Listen",
    "aircraft": "the aircraft receiver", "capture_library": "the aircraft recording",
    "lora": "LoRa listening", "lora_sender": "the LoRa message being sent",
    "hostradio": "this computer's radios", "host_ble": "this computer's Bluetooth LE scan",
    "deepscan": "the deep scan", "scanners": "the scanner nodes",
    "alert_watch": "the Drive alert watch", "recon": "the field survey",
    "finder": "the signal finder", "uploads": "the upload queue", "qm_hub": "the partner session",
    "live_capture": "the live capture", "audio": "Audio recording", "macro_recording": "Macro recording",
    "image": "OS image", "wifi": "Wi-Fi survey", "bluetooth": "Bluetooth survey",
    "scan": "Scan", "work": "Background work",
}

FIELD_JOBS = ("hostradio", "host_ble", "deepscan", "scanners", "qm_hub", "aircraft",
              "lora", "finder", "recon", "uploads", "listen", "alert_watch")


def _job(kind, must_finish=False, stop=None):
    return JobLine(kind, JOB_LABELS.get(kind, kind), must_finish, stop=stop)


def _runtime_jobs(rows, surveys, stoppable):
    # Survey ids come from the active registry. The tracker also counts those scans.
    active = iter(surveys.items())
    for row in rows:
        if row.kind == "scan":
            survey = next(active, None)
            if survey:
                key, mode = survey
                command = "wifi.stop" if mode == "wifi" else "ble.stopSurvey"
                yield _job(mode, stop=Stop(command, {"runId": key}))
                continue
        work = stoppable.get(row.target)
        stop = None
        if row.must_finish and isinstance(work, str) and re.fullmatch("[0-9a-f]{8}", work):
            stop = Stop("firmware-jobs.stop", {"port": row.target, "work": work})
        yield _job(row.kind, row.must_finish, stop)


def snapshot(services: Sources, *, home=False) -> Status:
    with services.lock:
        previous = services.last
        failures = []
        causes = {}

        def read(name, query, *, optional=False):
            try:
                value = query()
                if value is not None:
                    return Reading(value, services.clock())
                if optional:
                    return Reading(None, None, unknown_because=f"{name} unavailable")
                failure = None
            except Exception as error:
                failure = error
            reason = "unavailable" if failure is None else "read failed"
            # A service can supply several readings, any of which may still be failing.
            if name not in causes:
                cause = (type(failure), str(failure))
                if services.causes.get(name) != cause:
                    if failure is None:
                        logger.warning("Workspace status source unavailable: %s", name)
                    else:
                        logger.error("Workspace status could not read %s", name, exc_info=failure)
                causes[name] = cause
                failures.append(ServiceFailure(name, reason))
            return Reading(None, None, unknown_because=f"{name} {reason}")

        def service(name, query, idle):
            load = home and services.load and name in ("receiver_owner", "drive_store", "uploads")

            def ask():
                instance = services.load(name) if load else services.service(name)
                if instance is None:
                    if load:
                        # Match loaded_service for a failed build, even on the read that requested it.
                        raise RuntimeError("Service unavailable")
                    return idle
                return query(instance)

            return read(name, ask, optional=idle is None and not load)

        def running(instance):
            return Count(int(instance.running()), True)

        def busy(name):
            instance = services.service(name)
            return instance is not None and instance.running()

        safety = read("safety", services.safety)
        boards = (read("boards", lambda: _boards(safety.value))
                  if safety.value is not None else safety)
        before_jobs = len(failures)
        idle = Count(0, True)
        sender = service("lora_sender", running, idle)
        drive = service("drive", _drive, DriveLine(False))
        drive_count = (Reading(Count(int(drive.value.active), True), drive.at)
                       if drive.value else drive)
        macro = read("macro", services.macro)
        macro_count = (Reading(Count(int(macro.value), True), macro.at)
                       if macro.value is not None else macro)
        audio = service("listen", lambda item: item.active_recordings(), ())
        audio_count = (Reading(Count(len(audio.value), True), audio.at)
                       if audio.value is not None else audio)
        captures = service("capture_library", running, idle)
        live = service("live_capture", running, idle)
        surveys = read("surveys", services.surveys).value or {}
        stoppable = read("board jobs", services.stoppable).value or {}
        runtime = read("runtime", lambda: tuple(_runtime_jobs(services.work(), surveys, stoppable)))
        extra = []
        for run, record in audio.value or ():
            stop = Stop("listen.finishAudio", {"runId": run, "record": record}) if record else None
            extra.append(_job("audio", stop=stop))
        for name in FIELD_JOBS:
            if read(name, lambda: busy(name)).value:
                stop = Stop("partners.stop", {}) if name == "qm_hub" else None
                extra.append(_job(name, stop=stop))
        for source, kind in ((sender, "lora_sender"), (drive_count, "drive"),
                             (macro_count, "macro_recording"), (live, "live_capture"),
                             (captures, "capture_library")):
            if source.value:
                extra.extend(_job(kind) for _ in range(source.value.n))
        images = read("OS images", lambda: tuple(_job("image") for _ in services.images()))
        rows = (runtime.value or ()) + tuple(extra) + (images.value or ())
        complete = len(failures) == before_jobs
        jobs = Jobs(rows, services.clock(), complete=complete)
        if runtime.value is None and not rows:
            jobs = Jobs(None, None, unknown_because=runtime.unknown_because, complete=False)
        storage = service("drive_store", free_bytes, None)
        receivers = service("receiver_owner", services.leases, ())
        uploads = service("uploads", _uploads, dict(waiting=[], running=False))
        faults = read("launcher log", services.faults, optional=True)
        alerts = read_notices(services, read)
        # Include recovery in this sample so the log tail does not change the next revision.
        for name in sorted(services.causes.keys() - causes.keys() - {"log"}):
            logger.info("Workspace status source recovered: %s", name)
        log = read("log", services.log)
        if "log" in services.causes and "log" not in causes:
            logger.info("Workspace status source recovered: log")
        if faults.value:
            events = tuple(f'{row["stage"]} · {row["error"]}' for row in faults.value)
            log = Reading(events + (log.value or ()), min(faults.at, log.at or faults.at))
        warnings = [WarningLine(f"{failure.name} {failure.reason}") for failure in failures]
        if drive.value:
            warnings.extend(WarningLine("Drive " + code) for code in drive.value.warnings)
        now = services.clock()
        revision = previous.revision if previous else 0
        status = Status(
            instance=services.instance, revision=revision, at=now, safety=safety,
            transmitting=_count(boards, sender),
            recordings=_count(drive_count, macro_count, audio_count, captures, live),
            jobs=jobs, warnings=Reading(tuple(warnings), now), drive=drive,
            alerts=alerts, log=log, uploads=uploads, free_bytes=storage,
            receivers=receivers, faults=faults, failures=tuple(failures),
        )
        if status != previous or services.causes != causes:
            status = replace(status, revision=revision + 1)
        services.causes = causes
        services.last = status
        return services.last


def register(app, bp, services, requires_auth, enabled):
    sources = Sources(
        safety=lambda: app.extensions["cc_safety_state"](),
        service=lambda name: services.field.loaded_service(name),
        load=lambda name: services.field.service(name),
        notices=lambda: services.field.notices.rows(),
        alert_settings=lambda: services.field.load_settings().get("alerts", {}),
        work=lambda: app.extensions["cc_runtime_work"].snapshot(),
        macro=lambda: app.extensions["cc_macro_recording"](),
        log=_log_tail, faults=log_files.launcher_events,
        surveys=lambda: app.extensions["cc_recon"].active_surveys(),
        stoppable=lambda: app.extensions["cc_stoppable_jobs"](),
        images=lambda: app.extensions["cc_os_work"].close_work(),
        leases=lambda owner: app.extensions["cc_receiver_leases"](owner),
    )
    app.extensions["cc_workspace_status"] = sources

    def payload():
        status = snapshot(sources)
        drive = status.drive
        if drive.value:
            drive = replace(drive, value=DriveLine(drive.value.active, drive.value.state,
                                                  warnings=drive.value.warnings))
        operator = services.role() == "operator"
        if not operator:
            restricted = Reading(None, None, unknown_because="Local operator access required.")
            jobs = status.jobs
            if jobs.value:
                jobs = replace(jobs, value=tuple(replace(row, stop=None) for row in jobs.value))
            status = replace(status, jobs=jobs, alerts=restricted, log=restricted)
        uploads = status.uploads
        if uploads.value:
            uploads = replace(uploads, value={"waiting": len(uploads.value["waiting"])})
        public = asdict(replace(status, drive=drive, uploads=uploads))
        for key in ("receivers", "faults", "free_bytes"):
            public.pop(key)
        public["operator"] = operator
        return public

    bp.get("/api/work/status")(requires_auth(payload))
    app.extensions["cc_status_push"] = lambda: payload() if enabled() else None


def register_push(app, socketio, authenticated, closing, callbacks):
    watching = set()
    lock = Lock()

    @socketio.on("watch_workspace_status", SignedIn())
    def subscribe():
        sid = request.sid

        def send():
            if not authenticated() or not socketio.server.manager.is_connected(sid, "/"):
                return False
            status = app.extensions["cc_status_push"]()
            if status is None or not authenticated():
                return False
            socketio.emit("workspace_status", status, to=sid)
            return True

        if not send():
            return
        with lock:
            if sid in watching:
                return
            watching.add(sid)

        # Recheck the session generation and workspace gate for each private delivery.
        push = callbacks.guard(copy_current_request_context(send))

        def watch(wait=closing.wait):
            try:
                while not wait(5):
                    if not push():
                        break
            finally:
                with lock:
                    watching.discard(sid)

        try:
            socketio.start_background_task(watch)
        except Exception:
            with lock:
                watching.discard(sid)
            raise
