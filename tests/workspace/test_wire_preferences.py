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
from tests.workspace.test_wire_appearance import STATE, send, workspace
from tests.workspace.test_wire_appearance import document as appearance_document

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


def test_old_requests_are_refused_without_opening_workspace_views(desktop):
    app, (profile, _) = desktop
    client, _ = profile
    doc = document(client)
    before = client.get(STATE).json
    with patch.dict(app.view_functions, {
        "workspace.read_workspace": pytest.fail,
        "workspace.save_workspace": pytest.fail,
    }):
        for revision in ("old", doc["registryRevision"]):
            for data in (None, draft()):
                reply = invoke(profile, dict(doc, registryRevision=revision), data)
                assert reply.status_code == 403
                assert reply.json["refused"] is True and reply.json["code"] == "denied"
                assert reply.json["error"] == "Command unavailable."
                assert "decision" not in reply.json and "result" not in reply.json
    assert client.get(STATE).json == before


def test_only_appearance_owns_display_changes():
    installed = bindings.catalogue(routes.ROOT).bind(None)
    assert {LOAD, SAVE}.isdisjoint(installed)
    assert {"appearance.reload", "appearance.save", "appearance.layout"} <= installed.keys()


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
        doc = appearance_document(client)
        response = send(*profile, doc)
        assert response.status_code == (503 if invalid else 200)
        assert "invalid-import" not in response.text and "missing-device" not in response.text
        display = dict(theme="light", density="compact", revision=4)
        token = send(*profile, doc, "save", display).json["decision"]
        answer = send(*profile, doc, "save", display, token)
        assert answer.status_code == (503 if invalid else 403)
        assert db.execute("SELECT body FROM workspace WHERE user=?", (user,)).fetchone() == (
            json.dumps(state),)
    assert send(*other, appearance_document(other[0])).json["result"]["revision"] == 0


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
