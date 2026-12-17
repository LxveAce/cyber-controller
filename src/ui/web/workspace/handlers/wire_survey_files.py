"""Preview one saved board report without storing the file or its observations."""

from base64 import b64decode
from dataclasses import asdict

from flask import abort, current_app, request, session

from src.core.toolkit import kalcard_log, noir_survey, stackchan_log


def _classify(call):
    # A file selection belongs to the open document, even for a standalone read.
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, description="The document changed. Reopen Drive and select the file again.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != snapshot.get("revision"):
        abort(409, description="The command list changed. Reopen Drive.")
    if call.request["format"] not in {"StackChan", "Flock Noir", "KALCARD"}:
        abort(400, description="Unsupported format. Choose StackChan or Flock Noir.")
    return {"READ"}, set()


def _preview(call):
    source = call.request["format"]
    try:
        data = b64decode(call.request["content"], validate=True)
    except ValueError:
        abort(400, description="Invalid file encoding. Select the file again.")
    # Leave space for the event envelope after base64 expansion under the 64 KiB POST limit.
    if len(data) > 48_000:
        abort(400, description="Select a file of at most 48,000 bytes.")
    if source == "KALCARD":
        abort(400, description=kalcard_log.check_kalcard_log(data).reason)
    try:
        if source == "StackChan":
            preview = stackchan_log.preview_stackchan_log(data, source_label=source)
        else:
            preview = noir_survey.preview_noir_survey(data)
    except ValueError as error:
        abort(400, description=str(error))
    return {"format": source, "survey": asdict(preview)}


def bind(services):
    _preview.classify = _classify
    return {"drive-report.importSurvey": _preview}
