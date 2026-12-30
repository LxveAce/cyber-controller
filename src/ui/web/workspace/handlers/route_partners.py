"""Workspace controls for the local partner receiver."""

from flask import abort, request

from src.core.qmnode.partners import validate


def bind(services):
    def hub():
        service = services.field.service("qm_hub")
        if service is None:
            abort(503, "The scanner hub is unavailable.")
        return service

    def read(call):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, "Reopen Scanner nodes to refresh this session.")
        return hub().partner_status()

    def classify(call):
        try:
            validate(**call.request)
        except ValueError as error:
            abort(400, str(error))
        return {"WRITES"}, set()

    def start(call):
        try:
            return hub().start_partners(**call.request, subjects=call.subjects,
                                        stopped=call.stopped)
        except ValueError as error:
            abort(409, str(error))

    def review(call):
        return (f"Start receiving {call.request['mode']} reports with the local label "
                f"'{call.request['label']}'. This resets session counts. Nothing is transmitted.")

    def stop(call):
        return hub().stop_partners()

    start.classify = classify
    start.subjects = lambda call: hub().partner_subjects()
    start.review = review
    return {"partners.status": read, "partners.start": start, "partners.stop": stop}
