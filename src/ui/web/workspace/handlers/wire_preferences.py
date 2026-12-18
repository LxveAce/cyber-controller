"""Read and change only the signed-in user's workspace display preferences."""

import json

from flask import abort, current_app, session
from werkzeug.exceptions import Conflict

from ..kit import persistence
from ..kit.registry import _unique_keys
from .wire_appearance import _check_complete, _stored, _write


def _changes(call):
    try:
        data = json.loads(call.request["changes"], object_pairs_hook=_unique_keys)
        if (isinstance(data, dict) and data.keys() == {"theme", "density", "revision"}
                and type(data["revision"]) is int
                and 0 <= data["revision"] < persistence.MAX_REVISION
                and data["theme"] in ("dark", "light")
                and data["density"] in ("default", "compact", "touch")):
            return data
    except (ValueError, RecursionError):
        pass
    abort(400, description="Choose a valid theme and row density.")


def _classify(call):
    _changes(call)
    return {"WRITES", "ADMIN"}, set()


def _review(call):
    draft = _changes(call)
    return (f"Set your workspace theme to {draft['theme']} and row density to "
            f"{draft['density']} at revision {draft['revision']}. "
            "Only your display preferences on this computer will change.")


def _authorize(call):
    if call.scope != "preferences" or call.user != session.get("user"):
        abort(403)


def _display(snapshot):
    return dict(kind="displayPreferences", revision=snapshot["revision"],
                theme=snapshot["state"]["theme"], density=snapshot["state"]["density"])


def _stale():
    abort(409, description="Your workspace changed. Reload preferences before saving.")


def bind(services):
    def read(call):
        _authorize(call)
        snapshot = current_app.view_functions["workspace.read_workspace"]().get_json()
        if snapshot["outdated"]:
            abort(409, description="Your saved workspace uses an older format.")
        return snapshot

    def load(call):
        return _display(read(call))

    def subjects(call):
        _authorize(call)
        row = _stored(services, call)
        revision = row[0] if row else 0
        if revision != _changes(call)["revision"]:
            _stale()
        return (f"workspace:{revision}",)

    def save(call):
        draft = _changes(call)
        snapshot = read(call)
        revision = snapshot["revision"]
        if revision != draft["revision"] or call.subjects != (f"workspace:{revision}",):
            _stale()
        try:
            # Saving a filtered snapshot would drop references the user cannot currently see.
            _check_complete(services, call, snapshot)
            snapshot["state"].update(theme=draft["theme"], density=draft["density"])
            return _display(_write(snapshot))
        except Conflict:
            _stale()

    save.classify = _classify
    save.subjects = subjects
    save.review = _review
    return {"preferences.discard": load, "preferences.save": save}
