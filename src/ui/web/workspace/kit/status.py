"""Current workspace evidence, independent of document and command revisions."""

import re
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from threading import Lock
from time import time
from typing import Callable, Generic, TypeVar

from flask import copy_current_request_context, request

from src.core import diagnostics, log_files
from src.core.drive.service import free_bytes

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
    must_finish: bool = False
    progress: float | None = None
    stop: Stop | None = None


@dataclass(frozen=True)
class AlertLine:
    message: str
    severity: str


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
    revision: int
    at: float = field(compare=False)
    safety: Reading[SafetyState]
    transmitting: Reading[Count]
    recordings: Reading[Count]
    jobs: Reading[tuple[JobLine, ...]]
    warnings: Reading[tuple[WarningLine, ...]]
    drive: Reading[DriveLine]
    alerts: Reading[tuple[AlertLine, ...]]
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
    load: Callable | None = None
    clock: Callable = time
    lock: Lock = field(default_factory=Lock)
    last: Status | None = None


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
        return None
    # Messages can contain device text, command arguments and exception details.
    header = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} [A-Z]+ [\w.-]+(?=:)")
    return tuple(match[0] for line in ring.records()[-50:] if (match := header.match(line)))


def _alerts(watch):
    return tuple(AlertLine(row["label"], row["confidence"] + " confidence")
                 for row in reversed(watch.recent_alerts())
                 if row["state"] in ("new", "shown"))


def _runtime_job(row, surveys, stoppable):
    if row.label.startswith("scan "):
        key = row.label.removeprefix("scan ")
        mode = surveys.get(key)
        if mode:
            command = "wifi.stop" if mode == "wifi" else "ble.stopSurvey"
            return JobLine(mode + " survey", stop=Stop(command, {"runId": key}))
        return JobLine("Scan")
    if row.label == "SDR decoder":
        return JobLine(row.label)
    work = stoppable.get(row.target)
    if work and row.must_finish and re.fullmatch("[0-9a-f]{8}", work):
        return JobLine(row.kind, True, stop=Stop("firmware-jobs.stop",
                                                 {"port": row.target, "work": work}))
    return JobLine(row.kind, row.must_finish)


FIELD_JOBS = {
    "hostradio": "Host radio", "host_ble": "Bluetooth", "deepscan": "Deep scan",
    "scanners": "Scanners", "qm_hub": "Partner session", "aircraft": "Aircraft",
    "lora": "LoRa", "finder": "Finder", "recon": "Alert monitoring",
    "uploads": "Upload", "listen": "Listen", "alert_watch": "Drive alerts",
}


def snapshot(services: Sources, *, home=False) -> Status:
    with services.lock:
        previous = services.last
        failures = []

        def read(name, query):
            try:
                value = query()
                if value is not None:
                    return Reading(value, services.clock())
                reason = "unavailable"
            except Exception:
                reason = "read failed"
            if not any(failure.name == name for failure in failures):
                failures.append(ServiceFailure(name, reason))
            return Reading(None, None, unknown_because=f"{name} {reason}")

        def service(name, query):
            def ask():
                lookup = services.service
                if home and services.load and name in ("receiver_owner", "drive_store", "uploads"):
                    lookup = services.load
                instance = lookup(name)
                return query(instance) if instance is not None else None

            return read(name, ask)

        def running(instance):
            return Count(int(instance.running()), True)

        def busy(name):
            instance = services.service(name)
            return instance is not None and instance.running()

        safety = read("safety", services.safety)
        boards = (read("boards", lambda: _boards(safety.value))
                  if safety.value is not None else safety)
        sender = service("lora_sender", running)
        drive = service("drive", _drive)
        drive_count = (Reading(Count(int(drive.value.active), True), drive.at)
                       if drive.value else drive)
        macro = read("macro", services.macro)
        macro_count = (Reading(Count(int(macro.value), True), macro.at)
                       if macro.value is not None else macro)
        audio = service("listen", lambda item: item.active_recordings())
        audio_count = (Reading(Count(len(audio.value), True), audio.at)
                       if audio.value is not None else audio)
        captures = service("capture_library", running)
        live = service("live_capture", running)
        storage = service("drive_store", free_bytes)
        receivers = service("receiver_owner", services.leases)
        uploads = service("uploads", _uploads)
        faults = read("launcher log", services.faults)
        surveys = read("surveys", services.surveys).value or {}
        stoppable = read("board jobs", services.stoppable).value or {}
        jobs = read("runtime", lambda: tuple(_runtime_job(row, surveys, stoppable)
                                             for row in services.work()))
        extra = []
        for run, record in audio.value or ():
            stop = Stop("listen.finishAudio", {"runId": run, "record": record}) if record else None
            extra.append(JobLine("Audio recording", stop=stop))
        for name, label in FIELD_JOBS.items():
            if read(name, lambda: busy(name)).value:
                stop = Stop("partners.stop", {}) if name == "qm_hub" else None
                extra.append(JobLine(label, stop=stop))
        for source, label in ((sender, "LoRa send"), (drive_count, "Drive recording"),
                              (macro_count, "Macro recording"), (live, "Live capture"),
                              (captures, "Aircraft recording")):
            if source.value:
                extra.extend(JobLine(label) for _ in range(source.value.n))
        images = read("OS images", lambda: tuple(JobLine("OS image") for _ in services.images()))
        if jobs.value is not None:
            jobs = replace(jobs, value=jobs.value + tuple(extra) + (images.value or ()))
        alerts = service("alert_watch", _alerts)
        log = read("log", services.log)
        if faults.value:
            events = tuple(f'{row["stage"]} · {row["error"]}' for row in faults.value)
            log = Reading(events + (log.value or ()), min(faults.at, log.at or faults.at))
        warnings = [WarningLine(f"{failure.name} {failure.reason}") for failure in failures]
        if drive.value:
            warnings.extend(WarningLine("Drive " + code) for code in drive.value.warnings)
        now = services.clock()
        revision = previous.revision if previous else 0
        status = Status(
            revision=revision, at=now, safety=safety,
            transmitting=_count(boards, sender),
            recordings=_count(drive_count, macro_count, audio_count, captures, live),
            jobs=jobs, warnings=Reading(tuple(warnings), now), drive=drive,
            alerts=alerts, log=log, uploads=uploads, free_bytes=storage,
            receivers=receivers, faults=faults, failures=tuple(failures),
        )
        # Renew unchanged evidence before expiry, without advancing on every reader's poll.
        if status == previous and 0 <= now - previous.at < LIFETIME / 2:
            return previous
        services.last = replace(status, revision=revision + 1)
        return services.last


def register(app, bp, services, requires_auth, enabled):
    def service(name):
        if name == "drive":
            return services.field.service(name)
        return services.field.loaded_service(name)

    sources = Sources(
        safety=lambda: app.extensions["cc_safety_state"](),
        service=service, load=lambda name: services.field.service(name),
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
        if services.role() != "operator":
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
        return public

    bp.get("/api/work/status")(requires_auth(payload))
    app.extensions["cc_status_push"] = lambda: payload() if enabled() else None


def register_push(app, socketio, authenticated, closing, callbacks):
    watching = set()
    lock = Lock()

    @socketio.on("watch_workspace_status")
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
