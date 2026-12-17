"""Acknowledge one current recorder warning through the workspace review."""

from flask import abort

from src.ui.web.drive_api import warning_recorder


def bind(services):
    def selected(call):
        record = call.request["record"]
        if record not in call.document.objects:
            abort(409, "Open the active recording to acknowledge warnings.")
        try:
            recorder, stopping = warning_recorder(services.field)
        except RuntimeError:
            abort(503, "Recording status unavailable.")
        if recorder is None or stopping or recorder.session.id != record:
            abort(409, "Recording changed. Refresh the warnings.")
        for warning in recorder.warning_snapshot()["warnings"]:
            if warning["occurrence"] == call.request["occurrence"]:
                return recorder, warning
        abort(409, "Warning changed. Refresh the warnings.")

    def subjects(call):
        recorder, warning = selected(call)
        return ("drive:" + recorder.session.id + ":" + warning["occurrence"],)

    def review(call):
        _, warning = selected(call)
        return warning["text"] + " Acknowledging this warning keeps it visible until it clears."

    def acknowledge(call):
        recorder, warning = selected(call)
        if not recorder.acknowledge_warning(warning["occurrence"]):
            abort(409, "Warning changed. Refresh the warnings.")
        return dict(kind="warningAcknowledged", record=recorder.session.id,
                    occurrence=warning["occurrence"])

    acknowledge.classify = lambda call: ({"WRITES"}, set())
    acknowledge.subjects = subjects
    acknowledge.review = review
    return {"drive.acknowledge": acknowledge}
