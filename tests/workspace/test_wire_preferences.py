"""Display settings through the installed registry and isolated workspace store."""

import json
import os
import sqlite3
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from src.core.device_manager import DeviceManager
from src.ui.web.workspace.kit import bindings, routes
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_appearance import STATE, workspace

PAGE = "/work/settings/preferences"
LOAD = "preferences.discard"
SAVE = "preferences.save"


@contextmanager
def profiles(root):
    with (
        patch.object(DeviceManager, "send_text", side_effect=AssertionError) as text,
        patch.object(DeviceManager, "send_bytes", side_effect=AssertionError) as binary,
        patch.object(DeviceManager, "send_interrupt", side_effect=AssertionError) as interrupt,
        workspace(root) as (app, first, headers),
    ):
        second = app.test_client()
        with first.session_transaction() as source, second.session_transaction() as other:
            other.update(source)
            other.update(user="second", csrf="second-session")
        yield app, [(first, headers), (second, {"X-CSRF-Token": "second-session"})]
    for boundary in (text, binary, interrupt):
        boundary.assert_not_called()


@pytest.fixture
def desktop(tmp_path):
    with profiles(tmp_path) as opened:
        yield opened


def document(client):
    _, boot, _ = bootstrap(client, PAGE)
    assert "fixture" not in boot["capabilities"]
    registry = client.get(COMMANDS).json
    assert not {LOAD, SAVE}.intersection(registry["disabled"])
    return dict(documentId=boot["documentId"], registryRevision=registry["revision"],
                revision=boot["revision"])


def invoke(profile, doc, changes=None, token=None, **options):
    client, headers = profile
    if token:
        headers = headers | {"X-Workspace-Decision": token, "X-Workspace-Confirm": "true"}
    event = dict(doc, id=LOAD, request={})
    if changes is not None:
        event.update(id=SAVE, request={"changes": changes})
    return client.post(INVOKE, headers=headers, json=event, **options)


def draft(revision=0, theme="light", density="compact", **extra):
    return json.dumps(dict(revision=revision, theme=theme, density=density, **extra))


def test_installed_preferences_bind_without_services():
    book = bindings.catalogue(routes.ROOT, required={LOAD, SAVE})
    assert {LOAD, SAVE} <= book.bind(None).keys()


def test_only_display_changes_for_the_confirming_user(desktop):
    _, users = desktop
    for profile, theme, density in zip(users, ("light", "dark"), ("compact", "touch")):
        client, headers = profile
        doc = document(client)
        assert invoke(profile, doc).json["result"]["revision"] == 0
        state = client.get(STATE).json["state"]
        state["layouts"] = {"inventory": {"ratios": {"details": 0.42}}}
        initial = dict(state=state, revision=0, version=1)
        assert client.put(STATE, headers=headers, json=initial).status_code == 200
        change = draft(1, theme, density)
        review = invoke(profile, doc, change)
        assert review.status_code == 428
        assert all(value in review.json["consequences"] for value in (theme, density))
        token = review.json["decision"]
        result = invoke(profile, doc, change, token).json["result"]
        assert result == dict(kind="displayPreferences", revision=2, theme=theme, density=density)
        assert invoke(profile, doc, change, token).status_code == 409
        assert client.get(STATE).json["state"] == dict(state, theme=theme, density=density)
    for profile, density in zip(users, ("compact", "touch")):
        result = invoke(profile, document(profile[0])).json["result"]
        assert result["density"] == density and result["revision"] == 2


def test_denied_stale_and_changed_requests_never_enter_workspace_views(desktop):
    app, (profile, other) = desktop
    client, _ = profile
    doc = document(client)
    second = document(other[0])
    with patch.dict(app.view_functions, {
        "workspace.read_workspace": pytest.fail,
        "workspace.save_workspace": pytest.fail,
    }):
        assert invoke((client, {}), doc).status_code == 403
        remote = {"REMOTE_ADDR": "192.0.2.1"}
        assert invoke(profile, doc, environ_overrides=remote).status_code == 403
        assert invoke(profile, doc, draft(), environ_overrides=remote).status_code == 403
        assert invoke(profile, dict(doc, revision=doc["revision"] + 1), draft()).status_code == 409
        assert invoke(profile, dict(doc, registryRevision="old"), draft()).status_code == 409
        assert invoke(profile, doc, draft(1)).status_code == 409
        token = invoke(profile, doc, draft()).json["decision"]
        assert invoke(other, second, draft(), token).status_code == 403
        token = invoke(profile, doc, draft()).json["decision"]
        assert invoke(profile, doc, draft(theme="dark"), token).status_code == 403
        assert invoke(profile, doc, draft(), token).status_code == 403
    assert client.get(STATE).json["revision"] == 0


@pytest.mark.parametrize("invalid", [
    draft(theme="blue"), draft(density="large"), draft(True), draft(-1), draft(2**53),
    draft(user="second"), draft(safety={}), "[]", "{", draft()[:-1] + ', "theme":"dark"}',
])
def test_invalid_import_cannot_reach_review(desktop, invalid):
    _, (profile, _) = desktop
    client, _ = profile
    response = invoke(profile, document(client), invalid)
    assert response.status_code == 400 and "decision" not in response.json
    assert client.get(STATE).json["revision"] == 0


def test_stale_confirmation_keeps_the_winning_revision(desktop):
    app, (profile, _) = desktop
    client, headers = profile
    doc = document(client)
    token = invoke(profile, doc, draft()).json["decision"]
    state = client.get(STATE).json["state"]
    state["density"] = "touch"
    winner = client.put(STATE, headers=headers, json=dict(state=state, version=1, revision=0))
    assert winner.status_code == 200
    with patch.dict(app.view_functions, {"workspace.save_workspace": pytest.fail}):
        refused = invoke(profile, doc, draft(), token)
        assert refused.status_code == 409 and refused.json["refused"]
    assert client.get(STATE).json == winner.json


@pytest.mark.parametrize("invalid", [True, False])
def test_corrupt_or_filtered_settings_are_neither_exposed_nor_replaced(desktop, tmp_path, invalid):
    _, (profile, other) = desktop
    client, _ = profile
    state = client.get(STATE).json["state"]
    if invalid:
        state.update(theme="invalid-import", density=["compact"])
    else:
        state.update(page="inventory", selection={"device": "missing-device"})
    with client.session_transaction() as session:
        user = session["user"]
    with closing(sqlite3.connect(tmp_path / "workspace.sqlite3")) as db, db:
        db.execute("INSERT INTO workspace VALUES (?, 1, 4, ?)", (user, json.dumps(state)))
        db.commit()
        doc = document(client)
        response = invoke(profile, doc)
        assert response.status_code == (503 if invalid else 200)
        assert "invalid-import" not in response.text and "missing-device" not in response.text
        token = invoke(profile, doc, draft(4)).json["decision"]
        assert invoke(profile, doc, draft(4), token).status_code == (503 if invalid else 403)
        assert db.execute("SELECT body FROM workspace WHERE user=?", (user,)).fetchone() == (
            json.dumps(state),)
    assert invoke(other, document(other[0])).json["result"]["revision"] == 0


if __name__ == "__main__":
    root = Path(os.environ["CC_ISO_HOME"])
    assert root.resolve() == Path.home().resolve()
    with profiles(root) as (_, users):
        for line in sys.stdin:
            item = json.loads(line)
            client, _ = users[item.pop("profile")]
            with client.open(**item) as response:
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=response.get_data(as_text=True))
                print(json.dumps(reply), flush=True)
