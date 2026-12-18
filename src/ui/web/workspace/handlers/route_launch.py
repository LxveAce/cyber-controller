"""Check and save a local startup preference without launching a second session."""

from flask import abort

from src import app
from src.config import settings


def bind(services):
    def guide(call):
        return {"kind": "launchGuide", "text": (
            "Desktop opens a window. Browser starts the web server and opens the workspace. "
            "Server only leaves the browser closed. The standalone serial console uses an "
            "interactive terminal. The Terminal dock is part of the workspace. "
            "Save a local default below the Help topics under Launch on this computer."
        )}

    def check(call):
        with settings._WRITE_LOCK:
            mode = app.saved_launch(services.field.load_settings())
            written = settings.last_change_written()
        return {"kind": "launchModes", "mode": mode, "written": written,
                "limits": {key: app.launch_limit(key) for key in app.LAUNCH_MODES}}

    def classify(call):
        reason = app.launch_limit(call.request["mode"])
        if reason:
            abort(400, reason)
        return {"WRITES"}, set()

    def subjects(call):
        previous = app.saved_launch(services.field.load_settings())
        if call.request["previous"] != previous:
            abort(409, "The launch mode changed. Check launch modes again.")
        return ("interface.launch:" + previous,)

    def review(call):
        old = app.LAUNCH_MODES[call.request["previous"]]
        new = app.LAUNCH_MODES[call.request["mode"]]
        return (f"Change startup on this computer from {old} to {new}.\n"
                "This applies on future starts without launch options. This session stays open.")

    def save(call):
        mode = call.request["mode"]
        with settings._WRITE_LOCK:
            subjects(call)
            services.field.patch_settings({"interface": {"launch": mode}})
            return {"kind": "launchSaved", "mode": mode, "written": settings.last_change_written()}

    save.classify = classify
    save.subjects = subjects
    save.review = review
    return {"help.launch": guide, "launch.check": check, "launch.save": save}
