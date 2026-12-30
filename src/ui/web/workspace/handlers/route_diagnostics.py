"""Read saved surveys and the application's existing equipment records once."""

from flask import abort, current_app, request, session

from src.core.drive import report


_REQUIREMENTS = {
    "adapter": ("available", "missing"),
    "driver": ("installed", "missing"),
    "routing": ("expansion", "other"),
    "uart": ("free", "occupied"),
    "power": ("sufficient", "insufficient"),
}


def _classify(call):
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, "Equipment records changed. Reopen Drive.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != snapshot["revision"]:
        abort(409, "Commands changed. Reopen Drive.")
    return {"READ"}, set()


def _prerequisites(data):
    missing, unknown = [], []
    for key, (required, blocked) in _REQUIREMENTS.items():
        if data[key] == "unknown":
            unknown.append(key)
        elif data[key] == blocked:
            missing.append(key)
        elif data[key] != required:
            abort(400, "Choose a listed prerequisite or Unknown.")
    return dict(reported={key: data[key] for key in _REQUIREMENTS},
                unmet=missing, unknown=unknown, accessory_presence="unverified")


def _inventory(manager):
    devices = manager.list_devices()
    return dict(registered=len(devices), linked=sum(bool(d.connected) for d in devices),
                reserved=sum(manager.port_arbiter.is_reserved(d.port) for d in devices),
                unsupported=sum(d.driver_type == "unsupported" for d in devices),
                hardware_probed=False)


def bind(services):
    def diagnose(call):
        data = call.request
        checks = _prerequisites(data)
        a, b = data["a"], data["b"]
        if (a or b) and (not a or not b or a == b):
            abort(400, "Choose two different saved surveys or leave both blank.")
        front = services.field.service("survey") if a else None
        store = front.folders if front else None
        sessions = []
        if a and store is None:
            abort(503, "Saved surveys are unavailable.")
        try:
            if a:
                saved = {s.id: s for s in store.list() if s.state == "stopped"}
                if a not in saved or b not in saved:
                    abort(409, "A survey is unavailable. Reopen Drive.")
                sessions = [saved[a], saved[b]]
            result = report.survey_diagnostics(front, sessions, data["samples"])
        except (OSError, ValueError, RecursionError):
            abort(400, "Check the sample size and choose intact, completed surveys after recording stops.")
        return dict(kind="driveDiagnostics", **result, prerequisites=checks,
                    app_inventory=_inventory(services.field.device_manager))

    diagnose.classify = _classify
    return {"drive-report.diagnose": diagnose}
