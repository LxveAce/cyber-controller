"""Current workspace evidence, independent of document and command revisions."""

from dataclasses import asdict, dataclass, field, replace
from threading import Lock
from time import time
from typing import Callable, Generic, TypeVar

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
class JobLine:
    kind: str
    must_finish: bool = False
    progress: float | None = None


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
    failures: tuple[ServiceFailure, ...]


@dataclass
class Sources:
    safety: Callable
    service: Callable = lambda name: None
    work: Callable = lambda: None
    macro: Callable = lambda: None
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


def snapshot(services: Sources) -> Status:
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
            failures.append(ServiceFailure(name, reason))
            return Reading(None, None, unknown_because=f"{name} {reason}")

        def service(name, query):
            def ask():
                instance = services.service(name)
                return query(instance) if instance is not None else None

            return read(name, ask)

        def running(instance):
            return Count(int(instance.running()), True)

        safety = read("safety", services.safety)
        boards = read("boards", lambda: _boards(safety.value)) if safety.value is not None else safety
        sender = service("lora_sender", running)
        drive = service("drive", _drive)
        drive_count = (Reading(Count(int(drive.value.active), True), drive.at)
                       if drive.value else drive)
        macro = read("macro", services.macro)
        macro_count = Reading(Count(int(macro.value), True), macro.at) if macro.value is not None else macro
        audio = service("listen", lambda item: Count(item.recording_count(), True))
        captures = service("capture_library", running)
        live = service("live_capture", running)
        jobs = read("runtime", lambda: tuple(JobLine(row.kind, row.must_finish)
                                             for row in services.work()))
        warnings = [WarningLine(f"{failure.name} {failure.reason}") for failure in failures]
        if drive.value:
            warnings.extend(WarningLine("Drive " + code) for code in drive.value.warnings)
        now = services.clock()
        revision = previous.revision if previous else 0
        status = Status(revision, now, safety, _count(boards, sender),
                        _count(drive_count, macro_count, audio, captures, live),
                        jobs, Reading(tuple(warnings), now), drive, tuple(failures))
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

    sources = Sources(lambda: app.extensions["cc_safety_state"](), service,
                      lambda: app.extensions["cc_runtime_work"].snapshot(),
                      lambda: app.extensions["cc_macro_recording"]())
    app.extensions["cc_workspace_status"] = sources

    def payload():
        status = snapshot(sources)
        drive = status.drive
        if drive.value:
            drive = replace(drive, value=DriveLine(drive.value.active, drive.value.state,
                                                  warnings=drive.value.warnings))
        return asdict(replace(status, drive=drive))

    bp.get("/api/work/status")(requires_auth(payload))
    app.extensions["cc_status_push"] = lambda: payload() if enabled() else None
