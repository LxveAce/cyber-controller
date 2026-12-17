"""Read Hunt's in-memory reports and run Bluetooth surveys through Recon."""

import re

from flask import abort, current_app

from src.core.recon.radio import MODES
from src.core.redaction import Known, redact

from ..kit.dispatch import fixed_view
from .wire_reports import _report
from .wire_wifi_survey import start_survey, survey_message, survey_port

_ADDRESS = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")


def _bluetooth(scan):
    return scan.engine == "radio" and scan.command == MODES["bluetooth"].command


def _surveys(service):
    if service is None:
        return [], None, []
    try:
        scans = service.list()
    except OSError:
        return [], None, []
    running, latest = [], {}
    for scan in scans:
        if not _bluetooth(scan):
            continue
        port = survey_port(scan)
        if scan.state == "running":
            board = survey_message(scan.scanner, port)
            running.append(dict(runId=scan.id, board=board, port=port))
        elif port not in latest:
            notes = [scan.message, scan.problem, *scan.warnings]
            latest[port] = dict(runId=scan.id, state=scan.state, port=port,
                                message=survey_message(" ".join(filter(None, notes)), port))
    return [board.port for board in service.boards()], running, list(latest.values())


def _start_reason():
    response = fixed_view(current_app, "api_ble_history_storage", "/api/ble-history/storage")
    if response.status_code == 200 and response.get_json()["status"].get("durable") is True:
        return ""
    return ("Enable disk storage for BLE history in Settings / Preferences and restart the app "
            "before starting a survey.")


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
        boards, running, latest = _surveys(current_app.extensions.get("cc_recon"))
        return {"now": now, "devices": devices, "reports": reports,
                "boards": boards, "running": running, "latest": latest, "startReason": _start_reason()}

    def start(call):
        reason = _start_reason()
        if reason:
            abort(409, description=reason)
        run_id = start_survey(services, call, "bluetooth")
        return dict(kind="bleStart", runId=run_id, port=call.request["port"])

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
        if not _bluetooth(scan) or scan.state != "running" or not service.cancel(run_id):
            abort(409, description="That BLE survey is not running.")
        services.field.audit("recon_cancel", scan=run_id)
        return {"runId": run_id, "state": "stopping"}

    stop.classify = lambda call: ({"STOP"}, set())
    return {"ble.liveReports": read, "ble.startSurvey": start, "ble.stopSurvey": stop}
