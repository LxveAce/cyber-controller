"""Current workspace evidence, independent of document and command revisions."""

from dataclasses import asdict, dataclass, field
from threading import Lock
from time import time
from typing import Callable, Generic, TypeVar

T = TypeVar("T")
SafetyState = dict
LIFETIME = 30


@dataclass(frozen=True)
class Reading(Generic[T]):
    value: T | None
    at: float | None
    good_for: float = LIFETIME
    unknown_because: str = ""


@dataclass(frozen=True)
class ServiceFailure:
    name: str
    reason: str


@dataclass(frozen=True)
class Status:
    revision: int
    at: float
    safety: Reading[SafetyState]
    failures: tuple[ServiceFailure, ...]


@dataclass
class Sources:
    safety: Callable
    clock: Callable = time
    lock: Lock = field(default_factory=Lock)
    last: Status | None = None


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

        safety = read("safety", services.safety)
        now = services.clock()
        # Renew unchanged evidence before expiry, without advancing on every reader's poll.
        if (previous and 0 <= now - previous.at < LIFETIME / 2
                and previous.safety.value == safety.value and previous.failures == tuple(failures)):
            return previous
        revision = previous.revision + 1 if previous else 1
        services.last = Status(revision, now, safety, tuple(failures))
        return services.last


def register(app, bp, services, requires_auth, enabled):
    sources = Sources(lambda: app.extensions["cc_safety_state"]())
    app.extensions["cc_workspace_status"] = sources

    def payload():
        return asdict(snapshot(sources))

    bp.get("/api/work/status")(requires_auth(payload))
    app.extensions["cc_status_push"] = lambda: payload() if enabled() else None
