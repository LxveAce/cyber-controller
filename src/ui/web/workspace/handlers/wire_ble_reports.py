"""Read Hunt's in-memory Bluetooth data and let the operator stop a running survey."""

import re

from flask import abort, current_app

from src.core.recon.radio import MODES
from src.core.redaction import Known, redact

from .wire_reports import _report

_ADDRESS = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")


def _survey(scan):
    return (scan.engine == "radio" and scan.command == MODES["bluetooth"].command
            and scan.state == "running")


def _running(service):
    if service is None:
        return None
    try:
        return [{"runId": scan.id, "board": redact(scan.scanner, Known()).text}
                for scan in service.list() if _survey(scan)]
    except OSError:
        return None


def bind(services):
    analyzers = _report("api_analyzers", "/api/analyzers")
    observations = _report("api_ble_observations", "/api/ble-observations")

    def read(call):
        ble = analyzers(call)["ble"]
        now = current_app.extensions["cc_analyzers"].now()
        devices = []
        for row in ble["rows"]:
            if not _ADDRESS.fullmatch(row["addr"]):
                continue
            devices.append({
                "addr": row["addr"], "name": redact(row["name"], Known()).text,
                "vendor": redact(row["vendor"] or row["company_name"], Known()).text,
                "first_seen": row["first_seen"], "last_seen": row["last_seen"],
                "rssi": row["rssi"], "samples": ble["series"].get(row["addr"], []),
            })
        reports = observations(call)
        for report in reports["observations"]:
            report["label"] = redact(report["label"], Known()).text
            report["device_source"] = redact(report["device_source"], Known()).text
        running = _running(current_app.extensions.get("cc_recon"))
        return {"now": now, "devices": devices, "reports": reports, "running": running}

    def stop(call):
        service = current_app.extensions.get("cc_recon")
        if service is None:
            abort(503, description="The survey service is unavailable.")
        run_id = call.request["runId"]
        if not service.exists(run_id):
            abort(409, description="Choose a running BLE survey.")
        try:
            scan, _ = service.get(run_id)
        except (OSError, ValueError):
            abort(409, description="The BLE survey could not be read.")
        if not _survey(scan) or not service.cancel(run_id):
            abort(409, description="That BLE survey is not running.")
        services.field.audit("recon_cancel", scan=run_id)
        return {"runId": run_id, "state": "stopping"}

    stop.classify = lambda call: ({"STOP"}, set())
    return {"ble.liveReports": read, "ble.stopSurvey": stop}
