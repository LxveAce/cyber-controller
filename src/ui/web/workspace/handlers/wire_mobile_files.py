"""Read one saved mobile survey in memory and return only coverage and timing evidence."""

from base64 import b64decode
from uuid import uuid4

from flask import abort, current_app, request, session

from src.core.toolkit import phone_survey, uno_survey_csv, uno_survey_json


def _phone(data):
    survey = phone_survey.read_phone_survey(data, recording_ref=uuid4().hex)
    return dict(
        accepted=survey.rows, wifi=survey.wifi_rows, ble=survey.ble_rows,
        clock_basis=survey.clock_basis, precision_ms=survey.precision_ms,
        missing_uptime=survey.missing_uptime_rows, uptime_decreases=survey.uptime_decreases,
        time_uncertainty=list(survey.time_uncertainty), missing_positions=None,
    )


def _uno_csv(data):
    survey = uno_survey_csv.read_uno_survey_csv(data)
    times = [row.recorded_at for row in survey.rows]
    wifi = sum(row.kind == "wifi" for row in survey.rows)
    return dict(
        accepted=survey.accepted, rejected=survey.rejected, wifi=wifi, ble=survey.accepted - wifi,
        missing_positions=survey.missing_fixes, clock_basis=survey.time_basis,
        earliest=min(times).isoformat() if times else None,
        latest=max(times).isoformat() if times else None,
    )


def _uno_json(data):
    survey = uno_survey_json.read_uno_survey_json(data)
    coverage = survey.coverage
    wifi = sum(row.kind == "wifi" for row in survey.rows)
    return dict(
        accepted=coverage.saved_rows, wifi=wifi, ble=coverage.saved_rows - wifi,
        missing_positions=coverage.unknown_positions, clock_basis=survey.time_basis,
        earliest=coverage.earliest.isoformat(), latest=coverage.latest.isoformat(),
    )


_READERS = {"MakerPhone 2 CSV": _phone, "UNO Q CSV": _uno_csv, "UNO Q JSON": _uno_json}


def _classify(call):
    if call.request["format"] not in _READERS:
        abort(400, description="Choose a MakerPhone 2 or UNO Q survey format.")
    # Unlike a live status read, a selected file belongs to one document revision.
    event = request.get_json()
    document = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if document != call.document_id or event["revision"] != call.document.revision:
        abort(409, description="The document changed. Reopen Drive and select the file again.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if snapshot.get("revision") != event["registryRevision"]:
        abort(409, description="The command list changed. Reopen Drive.")
    return {"READ"}, set()


def _read(call):
    source = call.request["format"]
    try:
        data = b64decode(call.request["content"], validate=True)
    except ValueError:
        abort(400, description="Invalid file encoding. Select the file again.")
    # Base64 and the command envelope must fit in the 64 KiB workspace request.
    if len(data) > 48_000:
        abort(400, description="Choose a file of at most 48,000 bytes.")
    try:
        return {"format": source, "mobileSurvey": _READERS[source](data)}
    except ValueError as error:
        abort(400, description=str(error))


def bind(services):
    _read.classify = _classify
    return {"drive-report.readMobile": _read}
