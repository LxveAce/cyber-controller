"""Report board work without reserving ports or starting a worker."""

import re
from dataclasses import asdict, replace

from flask import abort, current_app

from src.core.port_arbitration import canonical_port

from ..kit.dispatch import Invocation
from .wire_reports import _report


def bind(services):
    inventory = _report("inventory_health", "/api/health/inventory")

    def review(call: Invocation):
        if not call.access.capabilities.get("local"):
            abort(403)
        devices = services.document(call.user, "inventory", {}).table.rows
        report = inventory(call)
        owners = {}
        for row in report["ports"]:
            owners.setdefault(canonical_port(row["port"]), []).extend(row["owners"])

        # The desktop passes FlashEngine.is_port_busy to the communications hub.
        hub = current_app.config.get("cc_hub")
        work = current_app.extensions["cc_close_hold"].status().work
        ports = []
        for device in devices:
            if device["id"] not in call.document.objects:
                continue
            port = device["port"]
            key = canonical_port(port)
            jobs = [asdict(job) for job in work if job.target in (port, key)
                    and job.kind in {"flash", "backup", "restore", "erase", "flash-file",
                                     "board", "cyd-detect", "detect"}]
            busy = hub._busy(port) if hub and hub._busy else None
            ports.append(dict(id=device["id"], port=port, owners=owners.get(key),
                              busy=busy, jobs=jobs))
        return dict(ports=ports, observed_at=report["observed_at"], expires_s=report["expires_s"])

    def classify(call: Invocation):
        if (call.access.capabilities.get("local")
                and re.fullmatch("[0-9a-f]{8}", call.request["work"])
                and services.subjects(replace(call, request={"port": call.request["port"]}))):
            return {"STOP"}, set()
        return set(), set()

    def cancel(call: Invocation):
        # Only forward the exact target. A STOP must never confirm interrupting a write, and the
        # shared limit on requests never holds it up.
        target = dict(port=call.request["port"], work=call.request["work"])
        response = current_app.make_response(current_app.extensions["cc_cancel_work"](target))
        if response.status_code not in (200, 409):
            abort(response)
        return dict(target, status=response.status_code, receipt=response.get_json())

    cancel.classify = classify
    cancel.classification_error = "Refresh Jobs and choose the exact port and job ID on this computer."
    return {
        "firmware-jobs.refresh": review,
        "firmware-jobs.stop": cancel,
        "firmware-jobs.cancel": cancel,
    }
