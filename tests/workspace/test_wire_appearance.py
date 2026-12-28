"""Exercise the installed commands and serve the same Flask client to the offline UI test."""

import json
import sqlite3
import sys
from contextlib import closing, contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from src.core.device_manager import DeviceManager
from src.ui.web.workspace.kit import bindings, persistence, routes
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/settings/appearance"
STATE = persistence.CONTRACT["path"]
LIGHT = {"theme": "light", "density": "compact", "revision": 0}
DARK = {"theme": "dark", "density": "touch", "revision": 0}


@contextmanager
def workspace(root):
    # A cold platform.node() lookup can run ver on Windows when WMI is busy.
    with (redirect_stderr(StringIO()),
          patch.object(persistence, "config_dir", return_value=root),
          patch("platform.node", return_value="offline"),
          patch("socket.socket.connect", side_effect=AssertionError),
          patch("socket.getaddrinfo", side_effect=AssertionError),
          patch("subprocess.Popen", side_effect=AssertionError),
          patch("serial.Serial.open", side_effect=AssertionError),
          factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        yield app, client, headers


@pytest.fixture
def desktop(tmp_path):
    with workspace(tmp_path) as opened:
        yield opened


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
def two_profiles(tmp_path):
    with profiles(tmp_path) as opened:
        yield opened


def document(client, page=PAGE):
    _, boot, _ = bootstrap(client, page)
    registry = client.get(COMMANDS).json
    assert "fixture" not in boot["capabilities"]
    return dict(documentId=boot["documentId"], registryRevision=registry["revision"],
                revision=boot["revision"])


def send(client, headers, doc, name="reload", data=None, token=None):
    if token:
        headers = headers | {"X-Workspace-Decision": token, "X-Workspace-Confirm": "true"}
    return client.post(INVOKE, headers=headers,
                       json=dict(doc, id="appearance." + name, request=data or {}))


def reviewed(client, headers, doc, name, data):
    challenge = send(client, headers, doc, name, data)
    assert challenge.status_code == 428
    return send(client, headers, doc, name, data, challenge.json["decision"])


def test_two_users_restore_their_own_display_and_layout(two_profiles):
    _, ((first, headers), (second, other)) = two_profiles
    users = [(first, headers, LIGHT, 0.41), (second, other, DARK, 0.57)]
    for client, csrf, display, ratio in users:
        doc = document(client)
        assert send(client, csrf, doc).json["result"]["revision"] == 0
        assert reviewed(client, csrf, doc, "save", display).status_code == 200
        for number, (slug, key, size) in enumerate(
            [("inventory", "details", ratio), ("packets", "dockHeight", 210)], 1
        ):
            data = dict(page=slug, setting=key, value=size, revision=number)
            result = reviewed(client, csrf, doc, "layout", data).json["result"]
            actual = client.get(STATE).json
            assert result == {"revision": actual["revision"],
                              **{k: actual["state"][k] for k in ("theme", "density", "layouts")}}
    for client, csrf, display, ratio in users:
        restored = send(client, csrf, document(client)).json["result"]
        assert restored == dict(revision=3, theme=display["theme"], density=display["density"],
                                layouts={"inventory": {"ratios": {"details": ratio}},
                                         "packets": {"dockHeight": 210}})


def test_stale_or_unauthorized_commands_never_reach_persistence(desktop):
    app, client, headers = desktop
    doc = document(client)
    calls = []
    for name in ("workspace.read_workspace", "workspace.save_workspace"):
        view = app.view_functions[name]

        def counted(endpoint=name, original=view):
            calls.append(endpoint)
            return original()

        app.view_functions[name] = counted
    assert send(client, {}, doc).status_code == 403
    assert send(client, headers, dict(doc, revision=1), "save", LIGHT).status_code == 409
    old = dict(doc, registryRevision="old")
    assert send(client, headers, old, "save", LIGHT).status_code == 409
    for data in [dict(LIGHT, theme="unknown"), dict(LIGHT, density="compact (revision -1)")]:
        assert send(client, headers, doc, "save", data).status_code == 400
    denied = dict(page="remote", setting="details", value=0.5, revision=0)
    assert send(client, headers, doc, "layout", denied).status_code == 403
    token = send(client, headers, doc, "save", LIGHT).json["decision"]
    assert send(client, headers, doc, "save", DARK, token).status_code == 403
    assert send(client, headers, doc, "save", LIGHT, token).status_code == 403
    stale = dict(page="inventory", setting="details", value=0.5, revision=1)
    assert send(client, headers, doc, "layout", stale).status_code == 409
    assert send(client, headers, doc, "save", dict(LIGHT, density="touch", revision=1)).status_code == 409
    with client.session_transaction() as session:
        session["user"] = "another"
    assert send(client, headers, doc).status_code == 403
    assert not calls


def test_reload_uses_current_access_after_document_change(desktop):
    _, client, headers = desktop
    doc = dict(document(client), revision=1, registryRevision="old")
    result = send(client, headers, doc)
    assert result.status_code == 200
    assert result.json["result"]["revision"] == 0


def test_layout_then_profile_preserves_new_layout_and_rejects_second_window(desktop):
    _, client, headers = desktop
    first, second = document(client), document(client)
    stale = send(client, headers, second, "save", DARK).json["decision"]
    size = dict(page="inventory", setting="details", value=0.32, revision=0)
    layout = reviewed(client, headers, first, "layout", size).json["result"]
    assert send(client, headers, second, "save", DARK, stale).status_code == 409
    result = reviewed(client, headers, first, "save", dict(LIGHT, revision=1)).json["result"]
    assert result == dict(LIGHT, revision=2, layouts=layout["layouts"])
    assert result["layouts"] == {"inventory": {"ratios": {"details": 0.32}}}


def test_stale_edit_replay_depth_and_unrelated_state(desktop):
    _, client, headers = desktop
    doc = document(client)
    draft = send(client, headers, doc, "save", LIGHT).json["decision"]
    state = client.get(STATE).json["state"]
    state.update(depth="Simple", mode="Pro", page="packets", selection={"pane": "protocols"},
                 layouts={"packets": {"ratios": {"fields": 0.45}}})
    initial = client.put(STATE, headers=headers, json=dict(version=1, revision=0, state=state)).json
    refused = send(client, headers, doc, "save", LIGHT, draft)
    assert refused.status_code == 409 and "Reload appearance" in refused.json["error"]
    # The page reads only a marked refusal as "not saved". Any other failure is unknown.
    assert refused.json["refused"] is True
    stale = dict(page="packets", setting="fields", value=0.78, revision=0)
    assert send(client, headers, doc, "layout", stale).status_code == 409
    assert client.get(STATE).json == initial
    fresh = dict(LIGHT, revision=1)
    token = send(client, headers, doc, "save", fresh).json["decision"]
    assert send(client, headers, doc, "save", fresh, token).status_code == 200
    assert send(client, headers, doc, "save", fresh, token).status_code == 409
    assert send(client, headers, doc, "save", dict(fresh, revision=2), token).status_code == 403
    assert client.get(STATE).json["revision"] == 2
    stored = client.get(STATE).json["state"]
    assert stored == dict(initial["state"], theme="light", density="compact")
    assert "mode" not in stored and "depth" not in stored


@pytest.mark.parametrize("extra", [
    {}, {"revision": True}, {"revision": -1}, {"revision": 2**53 - 1},
    {"density": "compact (revision 0)"}, {"revision": 0, "density": "compact (revision 0)"},
    {"revision": 0, "theme": "unknown"}, {"revision": 0, "user": "someone"},
])
def test_display_requires_a_separate_revision(desktop, extra):
    _, client, headers = desktop
    plain = dict(theme="light", density="compact")
    answer = send(client, headers, document(client), "save", plain | extra)
    # The command registry refuses requests whose fields or wire types do not match.
    valid_schema = set(extra) <= {"revision", "theme", "density"} and type(extra.get("revision")) is int
    assert answer.status_code == (400 if valid_schema else 409)
    assert "decision" not in answer.json
    assert client.get(STATE).json["revision"] == 0


@pytest.mark.parametrize("changes, status", [
    ({"page": "remote"}, 403), ({"page": "missing"}, 400), ({"setting": "depth"}, 400),
    ({"value": -1}, 400), ({"value": 1.5}, 400),
])
def test_invalid_or_restricted_layout(desktop, changes, status):
    _, client, headers = desktop
    data = dict(page="packets", setting="fields", value=0.43, revision=0)
    response = send(client, headers, document(client), "layout", data | changes)
    assert response.status_code == status
    assert "decision" not in response.json
    assert client.get(STATE).json["revision"] == 0


def test_hidden_references_are_never_overwritten(desktop):
    _, client, headers = desktop
    doc = document(client)
    state = client.get(STATE).json["state"]
    state.update(page="inventory", selection={"device": "missing"})
    with patch("src.ui.web.workspace.kit.providers.FieldDocuments._devices",
               return_value=[{"id": "missing"}]):
        result = client.put(STATE, headers=headers, json=dict(version=1, revision=0, state=state))
        assert result.status_code == 200
    assert client.get(STATE).json["state"]["selection"] == {}
    assert reviewed(client, headers, doc, "save", dict(LIGHT, density="touch", revision=1)).status_code == 403
    assert client.get(STATE).json["revision"] == 1


def test_old_requests_are_refused_without_opening_workspace_views(two_profiles):
    app, ((client, headers), _) = two_profiles
    doc = document(client, "/work/settings/preferences")
    before = client.get(STATE).json
    requests = {
        "preferences.discard": {},
        "preferences.save": {"changes": json.dumps(LIGHT)},
    }
    assert requests.keys().isdisjoint(client.get(COMMANDS).json["disabled"])
    with patch.dict(app.view_functions, {
        "workspace.read_workspace": pytest.fail,
        "workspace.save_workspace": pytest.fail,
    }):
        for revision in ("old", doc["registryRevision"]):
            for command, data in requests.items():
                event = dict(doc, registryRevision=revision, id=command, request=data)
                reply = client.post(INVOKE, headers=headers, json=event)
                assert reply.status_code == 403
                assert reply.json["refused"] is True and reply.json["code"] == "denied"
                assert reply.json["error"] == "Command unavailable."
                assert "decision" not in reply.json and "result" not in reply.json
    assert client.get(STATE).json == before


def test_only_appearance_owns_display_changes():
    installed = bindings.catalogue(routes.ROOT).bind(None)
    assert {"preferences.discard", "preferences.save"}.isdisjoint(installed)
    owners = {installed[f"appearance.{name}"].__module__.rpartition(".")[2]
              for name in ("reload", "save", "layout")}
    assert owners == {"wire_appearance"}


@pytest.mark.parametrize("invalid", [True, False])
def test_corrupt_or_filtered_settings_are_neither_exposed_nor_replaced(two_profiles, tmp_path, invalid):
    _, (profile, other) = two_profiles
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
        response = send(*profile, doc)
        assert response.status_code == (503 if invalid else 200)
        assert "invalid-import" not in response.text and "missing-device" not in response.text
        display = dict(theme="light", density="compact", revision=4)
        token = send(*profile, doc, "save", display).json["decision"]
        answer = send(*profile, doc, "save", display, token)
        assert answer.status_code == (503 if invalid else 403)
        assert db.execute("SELECT body FROM workspace WHERE user=?", (user,)).fetchone() == (
            json.dumps(state),)
    assert send(*other, document(other[0])).json["result"]["revision"] == 0


if __name__ == "__main__":
    import os

    root = Path(os.environ["CC_ISO_HOME"])
    assert root.resolve() == Path.home().resolve()
    with workspace(root) as (_, client, _):
        for line in sys.stdin:
            item = json.loads(line)
            response = client.open(**item)
            payload = response.get_data(as_text=True)
            response.close()
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=payload)), flush=True)
