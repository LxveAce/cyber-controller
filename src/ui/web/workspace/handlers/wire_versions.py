"""Read the running build and the results already held by this desktop session."""

from flask import abort, current_app, request

from src.ui.web.update_runtime import UpdateAvailability

from ..kit.dispatch import fixed_view


def _read(endpoint, path):
    response = fixed_view(current_app, endpoint, path)
    if response.status_code != 200:
        abort(response.status_code)
    return response.get_json()


def _check(availability, view):
    result = view.result
    status = availability.terminal(view)
    if status is None:
        status = dict(ok=False, status="ERROR", reason=result.error_code,
                      current=availability.checker.snapshot().current)
    return dict(status, checked_at=result.checked_at, refused_by=result.refused_by)


def _status(call):
    event = request.get_json()
    if event["revision"] != call.document.revision:
        abort(409, "Reopen Updates to read the current build.")
    registry = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != registry["revision"]:
        abort(409, "The command list changed. Reopen Updates.")

    runtime = current_app.config.get("cc_runtime_cleanup")
    checker = runtime.checker if runtime else None
    completed = checker.latest_completed() if checker else None
    data = _read("api_version", "/api/version")
    state = _read("update_install_state", "/api/updates/install")
    record = data["installation"]
    if record["outcome"] == "unknown":
        record.update(recorded="[withheld]", warning="[withheld]")

    # The version view omits completion times and the last answer after an offline check.
    data["last_reliable"] = None
    if checker:
        availability = UpdateAvailability(checker)
        answered = checker.latest_answered()
        if completed != checker.latest_completed():
            abort(409, "The saved check changed. Read the status again.")
        if completed:
            data["update"] = _check(availability, completed)
        if answered and answered != completed:
            data["last_reliable"] = _check(availability, answered)

    data["install"] = {key: state[key] for key in (
        "build", "phase", "tag", "progress", "not_applied", "release_page",
    )}
    if state["last_update_not_applied"]:
        data["install"]["last_update_not_applied"] = "[withheld]"
    data["install"]["kept_version"] = (state["kept"] or {}).get("version")
    data["install"]["has_kept_copy"] = state["kept"] is not None
    if state["phase"] == "failed":
        data["install"]["said"] = "[withheld]"
    elif state["phase"] == "staged":
        data["install"]["said"] = state["said"]
    return data


def bind(services):
    return {"updates.status": _status}
