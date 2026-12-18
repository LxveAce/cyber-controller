"""Review completed receiver diagnostics without starting device discovery."""

import re
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

from flask import abort, request, request_finished, session

from src.config import settings
from src.core.sdr import calibration
from src.core.sdr.owner import Busy

from .wire_spectrum_live import _receiver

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
        self.last_saved = None
        # The inventory view probes USB. Observe only completed local diagnostic requests.
        request_finished.connect(self.observe)

    def observe(self, sender, response, **extra):
        if (self.field is None or sender.extensions.get("cc_field") is not self.field
                or response.status_code != 200
                or request.endpoint not in {"sdr_check", "sdr_calibrate", "sdr_correction"}):
            return
        identity = request.view_args["receiver_id"]
        data = response.get_json()
        with settings._WRITE_LOCK:
            row = self.rows.setdefault(identity, Report())
            row.revision = uuid4().hex
            if request.endpoint == "sdr_check":
                detail = data["detail"].replace(identity.partition(":")[2], "[receiver]")
                row.check = dict(data, detail=detail)
            elif request.endpoint == "sdr_calibrate":
                row.measurement = data
                row.measured = monotonic()
            else:
                row.measurement = None

    def preferences(self):
        saved = settings.load_settings()["sdr"]["receivers"]
        if not isinstance(saved, dict):
            abort(409, "Receiver settings are unreadable. Check settings and review again.")
        if settings.last_change_written():
            self.last_saved = saved
        # During a read failure the settings service returns only this session's changes.
        return (self.last_saved or {}) | saved

    def choices(self):
        for identity, prefs in self.preferences().items():
            if (identity not in self.rows
                    and re.fullmatch(r"rtlsdr:[A-Za-z0-9_.-]{1,57}", identity)
                    and isinstance(prefs, dict) and type(prefs.get("ppm_applied")) is int):
                self.rows[identity] = Report()
        return {_receiver(identity): identity for identity in sorted(self.rows)}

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
        # Settings merges one level deep. A partial receivers map would lose the other clocks.
        receivers = self.preferences()
        if self.last_saved is None or not isinstance(receivers.get(identity, {}), dict):
            abort(409, "Cannot verify previous corrections. Check settings and review again.")
        if not -200 <= ppm <= 200:
            abort(409, "Clock correction exceeds 200 ppm.")
        prefs = receivers.get(identity, {}) | {"ppm_applied": ppm}
        self.field.patch_settings({"sdr": {"receivers": receivers | {identity: prefs}}})
        self.field.audit("sdr_correction")
        self.rows[identity] = Report(check=self.rows[identity].check)


def bind(services):
    reports = Reports(getattr(services, "field", None))

    def read(call):
        with settings._WRITE_LOCK:
            return reports.result(call.request["receiver"])

    def subjects(call):
        with settings._WRITE_LOCK:
            return (_receiver(reports.selected(call)),)

    def review(call):
        data = call.request
        verb = "Replace" if call.command["id"] == _REPLACE else "Reset"
        return (f"{verb} the correction for {data['receiver']} from "
                f"{data['current']} ppm to {data['ppm']} ppm. Cancel keeps the current value.")

    def change(call):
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
