"""Channel distribution for the selected saved Wi-Fi survey."""

from types import SimpleNamespace

from flask import abort, current_app, request, session

from src.core import channel_survey

from .wire_wifi_survey import _survey


def _classify(call):
    event = request.get_json()
    selected = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if selected != call.document_id or event["revision"] != call.document.revision:
        abort(409, description="The document changed. Reopen Wi-Fi and select the survey again.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != snapshot.get("revision"):
        abort(409, description="The command list changed. Reopen Wi-Fi.")
    return {"READ"}, set()


def _summary(call):
    service = current_app.extensions.get("cc_recon")
    if service is None:
        abort(503, description="The survey service is unavailable.")
    scan = _survey(service, call.request["runId"])
    if not scan.saved or scan.state == "running":
        abort(409, description="Choose a saved survey that has ended.")
    try:
        rows, dropped = service.sightings(scan.id)
    except (OSError, ValueError):
        abort(503, description="The saved sightings could not be read.")

    aps = [row for row in rows if row.kind == "ap"]
    counts = channel_survey.survey_channels(
        SimpleNamespace(target_type=row.kind, channel=row.channel) for row in aps
    )
    return dict(kind="wifiChannelSummary", runId=scan.id, state=scan.state,
                startedAt=scan.started_at, finishedAt=scan.finished_at,
                accessPoints=len(aps), stations=sum(row.kind == "station" for row in rows),
                known=counts["total_aps"], unknown=len(aps) - counts["total_aps"],
                channels=counts["per_channel"], dropped=dropped,
                withheld=["network names", "hardware addresses"])


def bind(services):
    _summary.classify = _classify
    return {"wifi.channelSummary": _summary}
