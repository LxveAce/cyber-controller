"""Local-only radio session commands for Receivers."""

from flask import abort, current_app, session

from src.core.hostradio.service_status import SessionChanged


def bind(services):
    def check(call, **options):
        if "file" in session["workspace"][call.document_id][2] and options:
            abort(403, description="Saved files are read only.")
        try:
            return current_app.extensions["hostradio_session"].check(**options)
        except SessionChanged as error:
            abort(409, description=str(error))

    def status(call):
        report, _ = check(call)
        return {"radioService": report}

    def subjects(call):
        _, identities = check(call, connect=call.request["connected"])
        return identities

    def review(call):
        action = ("Connect the local helper for future Wi-Fi sweeps." if call.request["connected"]
                  else "Disconnect the helper and use the desktop for future Wi-Fi sweeps.")
        return action + " This affects this app session only. Installation and permissions stay unchanged."

    def change(call):
        with services.field.starting() as ready:
            if not ready:
                abort(503, description="The app is closing.")
            report, _ = check(call, connect=call.request["connected"], expected=call.subjects)
        return {"radioService": report}

    change.subjects = subjects
    change.review = review
    return {"receivers.service.status": status, "receivers.service.session": change}
