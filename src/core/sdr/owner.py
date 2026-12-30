"""Exclusive receiver use across decoder, listening and radio jobs."""

from collections.abc import Callable
from dataclasses import dataclass
from threading import Event, Lock

from src.core import safety
from src.core.field.codec import identifier


class Busy(RuntimeError):
    pass


class Overtaken(Busy):
    """STOP ALL came before the receiver was claimed. Nothing was started."""


def refuse_overtaken(stopped, what: str) -> None:
    """Raise when *stopped*, a request's place, says STOP ALL came since. None asks nothing."""
    if stopped is not None and stopped():
        raise Overtaken(safety.STOPPED_FIRST.format(what))


@dataclass(frozen=True, eq=False)
class Claim:
    receiver_id: str
    job_id: str
    cancel: Event
    stopped: Callable[[], bool] | None = None

    def overtaken(self) -> bool:
        """Whether STOP ALL came since the request this was claimed for. A claim made for no
        request has no place in that order, so every STOP ALL ends it."""
        return self.stopped is None or self.stopped()


class ReceiverOwner:
    def __init__(self):
        self._lock = Lock()
        self._claims: dict[str, set[Claim]] = {}
        self._closed = False

    def claim(self, receiver_id: str, job_id: str, *, share=False, stopped=None,
              what="receiver") -> Claim:
        """Only the owning job may share a receiver with another of its workers. *stopped* says
        whether STOP ALL came since the request, and *what* names the work to a person."""
        identifier(receiver_id)
        identifier(job_id)
        with self._lock:
            if self._closed:
                raise Busy("Receiver access is closed.")
            # No gate is needed. STOP ALL counts its press first and takes this lock second, so
            # cancel_overtaken finds a claim that was let in here, or this ask finds the press.
            refuse_overtaken(stopped, what)
            claims = self._claims.setdefault(receiver_id, set())
            current = next(iter(claims), None)
            if current and (not share or current.job_id != job_id or current.cancel.is_set()):
                raise Busy("The receiver is in use.")
            claim = Claim(receiver_id, job_id, current.cancel if current else Event(),
                          current.stopped if current else stopped)
            claims.add(claim)
            return claim

    def release(self, claim: Claim) -> None:
        with self._lock:
            claims = self._claims.get(claim.receiver_id)
            if claims:
                claims.discard(claim)
                if not claims:
                    self._claims.pop(claim.receiver_id)

    def leases(self) -> dict[str, tuple[int, bool]]:
        with self._lock:
            return {key: (len(claims), next(iter(claims)).cancel.is_set())
                    for key, claims in self._claims.items()
                    if key.startswith(("rtlsdr:", "hackrf:", "other:"))}

    def owner_of(self, receiver_id: str) -> str | None:
        with self._lock:
            claims = self._claims.get(receiver_id)
            return next(iter(claims)).job_id if claims else None

    def cancel_overtaken(self) -> None:
        """End the claims a STOP ALL came after. One asked for since the last press is left."""
        self._cancel(every=False)

    def cancel_all(self) -> None:
        self._cancel(every=True)

    def _cancel(self, *, every: bool) -> None:
        # A stopping process can still have the device open until its worker releases it.
        with self._lock:
            for claims in self._claims.values():
                claim = next(iter(claims))
                if every or claim.overtaken():
                    claim.cancel.set()

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self.cancel_all()


def build(ctx) -> ReceiverOwner:
    return ReceiverOwner()
