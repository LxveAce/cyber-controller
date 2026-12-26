"""Show only access points and stations from the app's Wi-Fi surveys."""

import json
from collections import Counter

from flask import abort, current_app

from src.core import safety
from src.core.recon.model import SCAN_ID_RE
from src.core.recon.radio import MODES
from src.core.redaction import Known, redact

from ..kit.dispatch import fixed_view


def _wifi(scan):
    return scan.engine == "radio" and scan.command == MODES["wifi"].command


def survey_port(scan):
    _, separator, port = scan.scanner.rpartition(" on ")
    return port if separator else ""


def survey_message(value, port):
    masked = redact(value or "", Known())
    if port and port in masked.ports:
        mark = f"<port-{masked.ports.index(port) + 1}>"
        return masked.text.replace(mark, port)
    return masked.text


def _run(scan):
    return dict(runId=scan.id, port=survey_port(scan) or None, state=scan.state, saved=scan.saved,
                startedAt=scan.started_at, finishedAt=scan.finished_at)


def _text(value):
    return redact(value, Known()).text if value else ""


def _survey(service, run_id):
    if SCAN_ID_RE.fullmatch(run_id):
        try:
            scan = service.get(run_id)[0]
        except FileNotFoundError:
            scan = None
        except (OSError, ValueError):
            abort(503, description="The Wi-Fi survey could not be read.")
        if scan and _wifi(scan):
            return scan
    abort(404, description="Choose an existing Wi-Fi survey.")


def _rows(sightings, port, encryption):
    for seen in sightings:
        if seen.kind not in {"ap", "station"}:
            continue
        security = encryption.get(seen.address) if seen.kind == "ap" else None
        yield dict(id="/".join(seen.key), kind=seen.kind, address=seen.address,
                   ap=seen.ap or None, name=_text(seen.name) or None, channel=seen.channel,
                   rssi=seen.rssi, security=_text(security) or None, port=port,
                   first_seen=seen.first_seen, last_seen=seen.last_seen)


def _report(service, run_id):
    scan = _survey(service, run_id) if run_id else None
    scans = {item.id: _run(item) for item in service.list() if _wifi(item)}
    if scan:
        scans[run_id] = _run(scan)
    report = dict(kind="wifiSurvey", boards=[board.port for board in service.boards()],
                  runs=list(scans.values()), runId=run_id, rows=[], channels=[],
                  message="", warnings=[], dropped=0)
    if not scan:
        return report

    port = scans[run_id]["port"]
    report["message"] = survey_message(scan.message, port)
    report["warnings"] = [survey_message(note, port) for note in scan.warnings]
    if scan.problem:
        report["warnings"].append(survey_message(scan.problem, port))
    if scan.state == "interrupted":
        report["warnings"].append("The survey was interrupted. The board state is unknown.")
    try:
        sightings, report["dropped"] = service.sightings(run_id)
    except (OSError, ValueError):
        report["warnings"].append("The saved sightings could not be read.")
        return report

    encryption = {}
    if scan.state == "running":
        current = current_app.extensions["cc_analyzers"].snapshot()["wifi"]
        encryption = {row["bssid"].lower(): row["encryption"] for row in current["rows"]}
    report["rows"] = list(_rows(sightings, port, encryption))
    counts = Counter(row["channel"] for row in report["rows"]
                     if row["kind"] == "ap" and row["channel"])
    report["channels"] = [dict(channel=ch, count=n) for ch, n in sorted(counts.items())]
    return report


def start_survey(services, call, mode):
    port = call.request["port"]
    if not call.subjects or call.subjects != services.subjects(call):
        abort(409, description="The board changed after review. Choose it again.")
    device = services.field.device_manager.get_device(port)
    service = current_app.extensions.get("cc_recon")
    if service is None:
        abort(503, description="The survey service is unavailable.")
    if (not any(board.port == port for board in service.boards())
            or safety.device_danger(MODES[mode].command, device) != safety.SAFE):
        abort(409, description="Choose a connected board that supports this survey.")
    body = json.dumps({"engine": "radio", "mode": mode, "board": port}).encode()
    response = fixed_view(current_app, "recon_start", "/api/recon/scans", body=body,
                          stopped=call.stopped)
    data = response.get_json()
    if response.status_code != 202:
        abort(response.status_code, description=data.get("message") or data["error"])
    return data["scan"]["id"]


def bind(services):
    def recon():
        service = current_app.extensions.get("cc_recon")
        if service is None:
            abort(503, description="The survey service is unavailable.")
        return service

    def start(call):
        run_id = start_survey(services, call, "wifi")
        return dict(kind="wifiStart", runId=run_id, port=call.request["port"])

    def stop(call):
        service = recon()
        scan = _survey(service, call.request["runId"])
        if not service.cancel(scan.id):
            abort(409, description="The Wi-Fi survey is not running.")
        services.field.audit("recon_cancel", scan=scan.id)
        return dict(kind="wifiStop", runId=scan.id)

    def refresh(call):
        return _report(recon(), call.request["runId"])

    start.review = lambda call: f"Start a passive Wi-Fi survey on {call.request['port']}."
    stop.classify = lambda call: ({"STOP"}, set())
    refresh.classify = lambda call: ({"READ"}, set())
    return {"wifi.start": start, "wifi.stop": stop, "wifi.refresh": refresh}
