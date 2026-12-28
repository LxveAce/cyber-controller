"""Review completed receiver diagnostics without starting device discovery."""

import re
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

from flask import abort, session

from src.config import settings
from src.config.settings_schema import rejected_in
from src.core.sdr import calibration
from src.core.sdr.owner import Busy

from ..kit.web_context import Service
from .wire_spectrum_live import _receiver

REPORTS = Service("cc_receiver_reports", "receiver report store")
_READ = "receivers.diagnostics"
_REPLACE = _READ + ".replace"
_RESET = _READ + ".reset"
_ESTIMATE_SECONDS = 300
_CHANGED = "Receiver or report changed. Review cached reports again."


@dataclass
class Report:
    check: dict | None = None
    measurement: dict | None = None
    measured: float = 0
    needs_clock: bool = False
    revision: str = field(default_factory=lambda: uuid4().hex)

    def snapshot(self, identity):
        rtl = identity.startswith("rtlsdr:")
        current = calibration.applied_ppm(identity) if rtl else None
        measurement = self.measurement or {}
        age = int(monotonic() - self.measured) if measurement else None
        stale = age is not None and age >= _ESTIMATE_SECONDS
        estimate = measurement.get("ppm_pending")
        if not rtl:
            reason = "Clock correction requires an RTL-SDR."
        elif self.needs_clock:
            reason = "No new clock result. Measure the clock again."
        elif not measurement:
            reason = "No clock estimate cached."
        elif stale:
            reason = "Stale estimate. Measure the clock again."
        elif not measurement["ok"]:
            reason = measurement["detail"]
        elif self.check and not self.check["ok"]:
            reason = "The last self-check failed. Check the receiver again."
        elif measurement["ppm_applied"] != current:
            reason = "The correction changed. Measure the clock again."
        elif type(estimate) is not int or not -200 <= estimate <= 200:
            reason = "Invalid estimate. Measure the clock again."
        elif estimate == current:
            reason = "The current correction matches the estimate."
        else:
            reason = ""
        return dict(receiver=_receiver(identity), report=self.revision + ("-old" if stale else ""),
                    check=self.check, current=current, estimate=estimate, age=age, reason=reason,
                    readings=measurement.get("readings"),
                    run_only=not settings.last_change_written())


class Reports:
    def __init__(self, field):
        self.field = field
        self.rows: dict[str, Report] = {}

    def begin(self, claim, check):
        # Revoke pending reviews before starting. A previous clock stays visible as history.
        with settings._WRITE_LOCK:
            row = self.rows.setdefault(claim.receiver_id, Report())
            row.revision = uuid4().hex
            if check == "clock":
                row.needs_clock = True
            return row.revision

    def finish(self, claim, release, revision, check, data):
        if data and data["detail"] == "The check may still be running.":
            return "unknown"
        completed = monotonic()
        identity = claim.receiver_id
        with settings._WRITE_LOCK:
            # Release settles concurrent stops. Readers and the next check wait for publication.
            release(claim)
            row = self.rows[identity]
            if row.revision != revision:
                return "discarded"
            if not data or claim.cancel.is_set():
                if not data and not row.check and not row.measurement:
                    self.rows.pop(identity)
                return "discarded"
            if check == "health":
                serial = identity.partition(":")[2]
                detail = data["detail"].replace(serial, "[receiver]") if serial else data["detail"]
                row.check = dict(data, detail=detail)
            else:
                row.measurement = data
                row.measured = completed
                row.needs_clock = False
            row.revision = uuid4().hex
            return "completed"

    def check(self, identity):
        row = self.rows.get(identity)
        return row.check if row else None

    def measurement(self, identity):
        row = self.rows.get(identity)
        if not row or not row.measurement:
            return None
        current = row.snapshot(identity)
        if current["reason"]:
            choices = list(dict.fromkeys((0, current["current"])))
            return dict(row.measurement, ppm_pending=None, choices=choices, detail=current["reason"])
        return row.measurement

    def corrected(self, identity):
        self.rows[identity] = Report(check=self.check(identity))

    def preferences(self):
        view = settings.load_settings()
        if isinstance(view, settings.UnconfirmedSettings):
            abort(409, view.message)
        saved = view["sdr"]["receivers"]
        if rejected_in(view, "sdr.receivers") or not isinstance(saved, dict):
            abort(409, "Receiver settings are unreadable. Check settings and review again.")
        return saved

    def choices(self):
        for identity, prefs in self.preferences().items():
            if (identity not in self.rows
                    and re.fullmatch(r"rtlsdr:[A-Za-z0-9_.-]{1,57}", identity)
                    and isinstance(prefs, dict) and type(prefs.get("ppm_applied")) is int):
                self.rows[identity] = Report()
        choices = {_receiver(identity): identity for identity in sorted(self.rows)}
        if len(choices) != len(self.rows):
            abort(409, "Receiver identity is ambiguous.")
        return choices

    def result(self, key, *, changed=False):
        choices = self.choices()
        result = dict(kind="receiverDiagnostics", receivers=list(choices), changed=changed)
        if key:
            if key not in choices:
                abort(409, _CHANGED)
            identity = choices[key]
            result.update(self.rows[identity].snapshot(identity))
        return result

    def selected(self, call):
        if "file" in session["workspace"][call.document_id][2]:
            abort(403, "Saved files are read only.")
        data = call.request
        identity = self.choices().get(data["receiver"])
        if not identity or not identity.startswith("rtlsdr:"):
            abort(409, _CHANGED)
        snapshot = self.rows[identity].snapshot(identity)
        if data["report"] != snapshot["report"] or data["current"] != snapshot["current"]:
            abort(409, _CHANGED)
        if call.command["id"] == _REPLACE:
            if snapshot["reason"] or data["ppm"] != snapshot["estimate"]:
                abort(409, _CHANGED)
        elif data["ppm"] != 0 or not data["current"]:
            abort(409, _CHANGED)
        return identity

    def save(self, identity, ppm):
        receivers = self.preferences()
        if not isinstance(receivers.get(identity, {}), dict):
            abort(409, "Cannot verify previous corrections. Check settings and review again.")
        if not -200 <= ppm <= 200:
            abort(409, "Clock correction exceeds 200 ppm.")
        settings.patch_map_entry("sdr", "receivers", identity, {"ppm_applied": ppm},
                                 patch=self.field.patch_settings)
        self.field.audit("sdr_correction")
        self.corrected(identity)


def bind(services):
    def read(call):
        with settings._WRITE_LOCK:
            return services.get(REPORTS).result(call.request["receiver"])

    def subjects(call):
        with settings._WRITE_LOCK:
            return (_receiver(services.get(REPORTS).selected(call)),)

    def review(call):
        data = call.request
        verb = "Replace" if call.command["id"] == _REPLACE else "Reset"
        return (f"{verb} the correction for {data['receiver']} from "
                f"{data['current']} ppm to {data['ppm']} ppm. Cancel keeps the current value.")

    def change(call):
        reports = services.get(REPORTS)
        owner = services.field.service("receiver_owner")
        if owner is None:
            abort(503, "Receiver access unavailable.")
        with settings._WRITE_LOCK:
            identity = reports.selected(call)
            try:
                claim = owner.claim(identity, uuid4().hex)
            except Busy:
                abort(409, "Receiver in use. Review again when it is idle.")
            try:
                if call.stopped():
                    abort(409, "STOP ALL cancelled the change.")
                reports.save(identity, call.request["ppm"])
                result = reports.result(call.request["receiver"], changed=True)
                if result["current"] != call.request["ppm"]:
                    raise RuntimeError("Could not verify the applied correction.")
                return result
            finally:
                owner.release(claim)

    read.classify = lambda call: ({"READ"}, set())
    change.classify = lambda call: ({"WRITES"}, set())
    change.subjects = subjects
    change.review = review
    return {_READ: read, _REPLACE: change, _RESET: change}
