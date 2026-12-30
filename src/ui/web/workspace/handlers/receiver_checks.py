"""Run receive-only diagnostics with the same exclusive claims as the radio services."""

from dataclasses import dataclass, field
from threading import Condition, Thread
from time import time
from uuid import uuid4

from flask import abort, session

from src.core import tool_process
from src.core.redaction import Known, redact
from src.core.sdr import calibration, discovery
from src.core.sdr.owner import Busy, Claim, Overtaken

from .parity_hardware_changes import _stable
from .parity_receiver_diagnostics import REPORTS
from .wire_input_state import _state
from .wire_spectrum_live import _receiver

_PREFIX = "receivers.checks."
_BUSY = "A diagnostic still holds the receiver. Wait for release."
_STALE = "The receiver selection changed. Find receivers again."


@dataclass
class Check:
    document: str
    receivers: dict[str, str]
    ticket: str = field(default_factory=lambda: uuid4().hex)
    state: str = "ready"
    claim: Claim | None = None
    readings: int = 0
    latest: int | None = None
    message: str = ""
    health: dict | None = None
    clock: dict | None = None

    def snapshot(self):
        return dict(kind="receiverCheck", ticket=self.ticket, state=self.state,
                    readings=self.readings, latest=self.latest, message=self.message,
                    cancelled=bool(self.claim and self.claim.cancel.is_set()),
                    health=self.health, clock=self.clock)


def bind(services):
    changed = Condition()
    checks: dict[str, Check] = {}

    def idle(user):
        row = checks.get(user)
        if row and row.state not in ("ready", "released"):
            abort(409, _BUSY)
        return row

    def find(call):
        if "file" in session["workspace"][call.document_id][2]:
            abort(403, "Saved files are read only.")
        with changed:
            idle(call.user)
        inventory = _state("sdr_receivers", "/api/sdr/receivers")
        if inventory["dropped"] or len(inventory["rows"]) >= 500:
            abort(409, "Receiver inventory incomplete. Find receivers again.")
        seen = set()
        receivers = {}
        devices = []
        for device in inventory["rows"]:
            if device["kind"] not in ("rtlsdr", "hackrf"):
                continue
            key = _receiver(device["id"])
            if key in seen:
                abort(409, "Receiver identity is ambiguous.")
            seen.add(key)
            stable = _stable(device)
            busy = bool(device["owner"])
            devices.append(dict(key=key, index=device["index"], busy=busy, stable=stable,
                                clock=device["kind"] == "rtlsdr"))
            if stable and not busy:
                receivers[key] = device["id"]
        with changed:
            previous = idle(call.user)
            row = Check(call.document_id, receivers)
            if previous:
                row.health, row.clock = previous.health, previous.clock
            checks[call.user] = row
            return dict(row.snapshot(), devices=devices)

    def selected(call):
        row = checks.get(call.user)
        if (not row or row.document != call.document_id
                or row.ticket != call.request["ticket"]):
            abort(409, _STALE)
        return row

    def run(row, owner, check, reports, revision, stopped):
        claim = row.claim
        identity = claim.receiver_id

        def reading(total, ppm):
            with changed:
                row.readings, row.latest = total, ppm
                changed.notify_all()

        report = None
        message = ""
        completed = None
        try:
            with tool_process.for_work(claim.cancel):
                if check == "clock":
                    report = calibration.measure(identity, should_cancel=claim.cancel.is_set,
                                                 on_progress=reading)
                    report["at"] = time()
                else:
                    device = calibration.select_receiver(identity)
                    report = discovery.check(device)
                if check == "health" and report["ok"]:
                    names = tuple(key.partition(":")[2] for key in row.receivers.values())
                    report["detail"] = redact(report["detail"], Known(device_names=names)).text
                completed = report
        except Busy:
            message = "Receiver busy. Check the driver and other users."
        except ValueError:
            message = "Check the receiver identity and the installed diagnostic program."
        except OSError:
            message = "Could not read the receiver."
        finally:
            with changed:
                if stopped():
                    claim.cancel.set()
                outcome = reports.finish(claim, owner.release, revision, check, completed)
                if outcome == "unknown":
                    row.state = "unknown"
                    row.message = "Tool exit unconfirmed. Receiver release unknown."
                else:
                    row.state = "released"
                    if not claim.cancel.is_set():
                        if completed is None:
                            row.message = message or "Diagnostic interrupted. Result unknown."
                        elif outcome == "discarded":
                            row.message = "Correction changed. Review cached reports again."
                        elif check == "clock":
                            row.clock = dict(report, receiver=_receiver(identity))
                        else:
                            row.health = dict(report, receiver=_receiver(identity))
                changed.notify_all()

    def start(call):
        data = call.request
        check = data["check"]
        reports = services.get(REPORTS)
        with services.field.starting() as ready, changed:
            if not ready:
                abort(503, "The app is closing.")
            row = selected(call)
            identity = row.receivers.get(data["receiver"])
            if (row.state != "ready" or not identity or check not in ("health", "clock")
                    or check == "clock" and not identity.startswith("rtlsdr:")):
                abort(409, _STALE)
            owner = services.field.service("receiver_owner")
            if owner is None:
                abort(503, "Receiver access unavailable.")
            what = "clock measurement" if check == "clock" else "receiver check"
            try:
                row.claim = owner.claim(identity, row.ticket, stopped=call.stopped, what=what)
            except Overtaken as refused:
                abort(409, str(refused))
            except Busy:
                abort(409, "Receiver in use. Find receivers again when it is idle.")
            revision = reports.begin(row.claim, check)
            row.state = "running"
            try:
                args = (row, owner, check, reports, revision, call.stopped)
                Thread(target=run, args=args, daemon=True).start()
            except RuntimeError:
                owner.release(row.claim)
                row.state = "released"
                abort(503, "Could not start the diagnostic.")
            return row.snapshot()

    def progress(call):
        with changed:
            row = selected(call)
            after = call.request["after"]
            changed.wait_for(lambda: row.state not in ("running", "stopping")
                             or row.readings != after, timeout=15)
            return row.snapshot()

    def stop(call):
        with changed:
            row = selected(call)
            if row.state == "ready":
                # A page can close before its start request arrives.
                row.state = "released"
            elif row.state == "running":
                row.claim.cancel.set()
                row.state = "stopping"
            return row.snapshot()

    start.classify = progress.classify = lambda call: ({"READ"}, set())
    stop.classify = lambda call: ({"STOP"}, set())
    return {_PREFIX + "find": find, _PREFIX + "start": start,
            _PREFIX + "progress": progress, _PREFIX + "stop": stop}
