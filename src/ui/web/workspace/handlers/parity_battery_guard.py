"""Review critical power against the current local Drive recording."""

import sys
import time
from dataclasses import dataclass
from uuid import uuid4
from weakref import ref

import psutil
from flask import abort

from src.core.drive.recorder import _BATTERY, _WRITE_ERROR

_PLATFORMS = {"win32": "Windows", "darwin": "macOS", "linux": "Linux"}
_POLICIES = {
    "continue": "Checkpoint and continue recording with periodic saves.",
    "stop": "Save and stop this recording locally after a successful checkpoint.",
}


def _power(field):
    try:
        reading = field.health() or {}
    except OSError:
        reading = {}
    percent = reading.get("battery_percent")
    if type(percent) not in (int, float) or not 0 <= percent <= 100:
        percent = None
    charging = reading.get("charging")
    source = "Charging unknown"
    if type(charging) is bool:
        source = "Charging" if charging else "Not charging"
    elif "charging" not in reading and percent is not None:
        # The desktop health report may omit charging. AC alone cannot prove it.
        try:
            battery = psutil.sensors_battery()
        except (OSError, NotImplementedError, psutil.Error):
            battery = None
        if battery and battery.power_plugged is False:
            source = "Not charging"
        elif battery and battery.power_plugged is True:
            source = "External power, charging unknown"
    level = "unknown"
    if percent is not None:
        level = "critical" if percent <= 5 else "low" if percent <= 10 else "normal"
    blocked = "Start drive" if level == "critical" and charging is not True else ""
    return dict(percent=percent, charging=source, level=level, blocked=blocked)


@dataclass
class _Protection:
    recorder: ref
    run: str
    record: str
    last: dict | None = None
    outcome: str = ""
    final: str = ""
    pending: int = 0
    risk: str = ""

    def observe(self, recorder):
        counts = recorder.counters()
        self.pending = counts["pending"]
        warnings = recorder.warnings()
        problems = []
        if any(w.code == "storage" for w in warnings):
            problems.append("Storage warning. Check recording warnings before leaving Drive.")
        if counts["dropped"]:
            problems.append(f"{counts['dropped']} observations dropped.")
        if self.pending:
            problems.append(f"{self.pending} pending. Some rows may still change.")
        self.risk = " ".join(problems)
        for warning in recorder.session.warnings:
            if warning.text == _BATTERY and (not self.last or warning.since > self.last["at"]):
                self.saved(recorder, warning.since)
        if any(w.text == _WRITE_ERROR for w in warnings):
            self.outcome = "failed"
            return False
        return True

    def saved(self, recorder, at):
        self.last = dict(record=self.record, at=at, rows=recorder.session.counts["rows"])
        self.outcome = "saved"


def bind(services):
    field = services.field
    protection = None

    def drive():
        return field.service("drive") or abort(503, "Drive recording is unavailable.")

    def snapshot(call, service):
        nonlocal protection
        data = call.request
        host = _PLATFORMS.get(sys.platform, "Other")
        platform = host if data["platform"] == "host" else data["platform"]
        policy = data["policy"]
        if platform not in {*_PLATFORMS.values(), host} or policy not in _POLICIES:
            abort(400, "Choose a platform and a critical charge policy.")
        power = _power(field)
        active = service._active
        if active:
            recorder = active.recorder
            record = recorder.session.id
            if record not in call.document.objects:
                abort(409, "Open the active recording to check its power.")
            if not protection or protection.recorder() is not recorder:
                protection = _Protection(ref(recorder), uuid4().hex, record)
            protection.observe(recorder)
        current = protection if protection and protection.record in call.document.objects else None
        action = None
        if platform != host:
            reason = "Preview only. Choose this computer to apply the policy."
        elif not active or active.stopping:
            reason = "No running recording to protect."
        elif power["level"] != "critical" or power["charging"] != "Not charging":
            reason = "Apply at 5% or below while running on battery power."
        else:
            reason = ""
            action = dict(platform=host, policy=policy, record=current.record, run=current.run,
                          percent=power["percent"], charging=power["charging"])
        return dict(kind="powerReview", host=host, platform=platform, policy=policy,
                    preview=f"{platform} · {_POLICIES[policy]}", reason=reason, action=action,
                    active=bool(active), record=current.record if current else "",
                    last=current.last if current else None,
                    outcome=current.outcome if current else "",
                    final=current.final if current else "",
                    pending=current.pending if current else None,
                    risk=current.risk if current else "",
                    **power)

    def preview(call):
        service = drive()
        with service._lock:
            return snapshot(call, service)

    def subjects(call):
        if preview(call)["action"] != call.request:
            abort(409, "Power or recording changed. Preview the policy again.")
        return ("drive:" + call.request["record"],)

    def review(call):
        data = call.request
        return (f"{data['platform']} · {data['percent']}% · {data['charging']}\n"
                f"Recording {data['record']}. {_POLICIES[data['policy']]} "
                "This applies once. The computer stays on.")

    def protect(call):
        service = drive()
        # Hold the same lock as start and stop so a new run cannot inherit this decision.
        with service._lock:
            if snapshot(call, service)["action"] != call.request:
                abort(409, "Power or recording changed. Preview the policy again.")
            recorder = service._active.recorder
            previous = recorder.session
            recorder.checkpoint()
            if not protection.observe(recorder) or recorder.session is previous:
                protection.outcome = "failed"
                return snapshot(call, service)
            protection.saved(recorder, time.time())
            fresh = snapshot(call, service)
            if call.request["policy"] == "continue":
                return fresh
            if fresh["action"] != call.request:
                return dict(fresh, outcome="changed")
            # The local stop path keeps files without offering them for upload.
            service.cancel_all()
            protection.observe(recorder)
            protection.final = recorder.session.state
            if protection.final != "stopped":
                protection.outcome = "incomplete"
            return snapshot(call, service)

    preview.classify = lambda call: ({"READ"}, set())
    protect.classify = lambda call: ({"WRITES"}, set())
    protect.subjects = subjects
    protect.review = review
    return {"drive.power": preview, "drive.protect": protect}
