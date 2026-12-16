"""Read and edit the signed-in user's display settings through workspace persistence."""

import json
import re
import sqlite3
from contextlib import closing
from io import BytesIO

from flask import abort, current_app, make_response, request, session
from werkzeug.exceptions import Conflict, Forbidden

from ..kit import persistence
from ..kit.routes import PAGES


def _refuse(status):
    reason = {
        400: "Check your display or layout choice.",
        403: "Some workspace settings are unavailable. Check access before saving.",
        409: "Your workspace changed. Reload appearance before saving.",
    }
    abort(make_response({"error": reason[status]}, status))


def _appearance(snapshot):
    state = snapshot["state"]
    return dict(revision=snapshot["revision"], theme=state["theme"], density=state["density"],
                layouts=state["layouts"])


def _read(call):
    if call.user != session.get("user") or call.scope != "appearance":
        _refuse(403)
    return current_app.view_functions["workspace.read_workspace"]().get_json()


def _write(snapshot):
    body = json.dumps({key: snapshot[key] for key in ("version", "revision", "state")}).encode()
    env = {**request.environ, "REQUEST_METHOD": "PUT", "QUERY_STRING": "",
           "PATH_INFO": persistence.CONTRACT["path"], "wsgi.input": BytesIO(body),
           "CONTENT_LENGTH": str(len(body)), "CONTENT_TYPE": "application/json"}
    identity = dict(session)
    with current_app.request_context(env):
        session.update(identity)
        try:
            return current_app.view_functions["workspace.save_workspace"]().get_json()
        except (Forbidden, Conflict) as error:
            _refuse(error.code)


def _stored(services, call, *, include_state=False):
    directory = services.storage if services.storage is not None else persistence.config_dir()
    path = directory / "workspace.sqlite3"
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        query = ("SELECT revision, body FROM workspace WHERE user=?" if include_state else
                 "SELECT revision FROM workspace WHERE user=?")
        return db.execute(query, (call.user,)).fetchone()


def _check_complete(services, call, snapshot):
    # The read view filters inaccessible references. Never replace the whole row
    # with a filtered copy. The write view checks the revision again under lock.
    if snapshot["outdated"]:
        _refuse(409)
    row = _stored(services, call, include_state=True)
    if row is not None:
        if row[0] != snapshot["revision"]:
            _refuse(409)
        if persistence._validate(json.loads(row[1])) != snapshot["state"]:
            _refuse(403)


def _display(data):
    choice = re.fullmatch(r"(compact|default|touch)(?: \(revision ([0-9]{1,16})\))?",
                          data["density"])
    if not choice or data["theme"] not in ("light", "dark"):
        _refuse(400)
    # A request without a workspace revision can only initialize a new row.
    return choice[1], int(choice[2] or 0)


def _layout(data):
    page, setting, value = data["page"], data["setting"], data["value"]
    if page not in PAGES:
        _refuse(400)
    if page == "remote":
        _refuse(403)
    if setting == "dockHeight":
        if type(value) is not int or value <= 0:
            _refuse(400)
    elif setting not in persistence.CONTRACT["ratios"] or not 0 < value < 1:
        _refuse(400)
    return page, setting, value


def _classify(call):
    if call.command["id"] == "appearance.layout":
        _layout(call.request)
    else:
        _display(call.request)
    return {"WRITES"}, set()


def _workspace(user, revision):
    return (f"user:{user}", f"workspace:{revision}")


def bind(services):
    def reload(call):
        return _appearance(_read(call))

    def subjects(call):
        if call.user != session.get("user") or call.scope != "appearance":
            return ()
        # The document revision tracks connected devices, not the user's settings.
        expected = (call.request["revision"] if call.command["id"] == "appearance.layout"
                    else _display(call.request)[1])
        row = _stored(services, call)
        revision = row[0] if row else 0
        if expected != revision:
            _refuse(409)
        return _workspace(call.user, revision)

    def save(call):
        density, _ = _display(call.request)
        snapshot = editable(call)
        snapshot["state"].update(theme=call.request["theme"], density=density)
        return _appearance(_write(snapshot))

    def layout(call):
        page, setting, value = _layout(call.request)
        snapshot = editable(call)
        target = snapshot["state"]["layouts"].setdefault(page, {})
        if setting == "dockHeight":
            target["dockHeight"] = value
        else:
            target.setdefault("ratios", {})[setting] = value
        return _appearance(_write(snapshot))

    def editable(call):
        snapshot = _read(call)
        if call.subjects != _workspace(call.user, snapshot["revision"]):
            _refuse(409)
        _check_complete(services, call, snapshot)
        return snapshot

    save.classify = layout.classify = _classify
    save.subjects = layout.subjects = subjects
    return {"appearance.reload": reload, "appearance.save": save, "appearance.layout": layout}
