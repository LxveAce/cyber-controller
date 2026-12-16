"""Choose from Settings / Appearance which GUI this computer opens by default."""

from flask import abort, current_app, make_response, session

from ..kit import development


def _refuse(status, reason):
    abort(make_response({"error": reason}, status))


def _gui(call):
    gui = call.request.get("gui")
    if gui not in development.GUIS:
        _refuse(400, "Choose the workspace or the existing pages.")
    return gui


def _classify(call):
    _gui(call)
    return {"WRITES"}, set()


def _current(call):
    if call.user != session.get("user") or call.scope != "appearance":
        _refuse(403, "Open Settings / Appearance to choose the default GUI.")
    policy = development.describe(current_app.config)
    if not policy.changeable:
        _refuse(409, f"{development.SWITCH} or the app's configuration decides which GUI opens. "
                     "Remove it to choose here.")
    return policy


def bind(services):
    def subjects(call):
        _gui(call)
        return (f"gui-default:{_current(call).gui}",)

    def choose(call):
        gui = _gui(call)
        _current(call)
        written = development.remember(gui, services.field.audit, user=call.user)
        return dict(development.describe(current_app.config).as_dict(), written=written)

    choose.classify = _classify
    choose.subjects = subjects
    return {"development.choose": choose}
