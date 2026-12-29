from types import SimpleNamespace

import pytest
from flask import Flask

from src.config import settings as app_settings
from src.core.uploads import keys
from src.ui.web.uploads_api import register


@pytest.fixture(autouse=True)
def _own_settings_file(data_root):
    """Keys are saved for real."""


class Queue:
    def __init__(self):
        self._ledger = SimpleNamespace(entries=lambda: {"sample.csv": {"wigle": {"state": "done"}}})
        self.calls = []

    def state(self):
        return {"available": True, "mode": "manual", "waiting": 1,
                "waiting_files": [{"key": "sample.csv", "name": "sample.csv", "ready": False,
                                   "services": {"wigle": "pending"}}],
                "services": {"wigle": {"configured": True, "key": "secret-value"},
                             "wdgwars": {"configured": False}, "wardrift": {"configured": False}}}

    def preview(self, files, services):
        return {"files": files, "services": services}

    def admit(self):
        return 0

    def enqueue(self, files, services, *, user, confirmed, asked_at):
        self.calls.append((files, services, confirmed))
        return {"queued": 1} if confirmed else {"error": "confirm_required", "queued": 0}

    def retry(self, file_key=None, *, asked_at):
        self.calls.append(file_key)
        return {"retried": file_key}

    def test(self, service, *, asked_at):
        return {"detail": "secret-value", "service": service}


def app_client(local=True):
    app = Flask(__name__)
    app.secret_key = "test"
    queue = Queue()
    keys.save("wigle", "secret-value")

    def auth(view):
        return view

    def csrf(view):
        return view

    ctx = SimpleNamespace(requires_auth=auth, requires_csrf=csrf, local_only=local,
                          behind_proxy=False, load_settings=app_settings.load_settings,
                          service=lambda name: queue if name == "uploads" else SimpleNamespace(
                              overview=lambda: {"total": 1}, refresh=lambda service: {"total": 2}))
    register(app, ctx)
    return app.test_client(), queue, app_settings.load_settings


def test_queue_needs_confirmation_and_preview():
    client, queue, _ = app_client()
    preview = client.get("/api/uploads/preview?file=sample.csv&service=wigle")
    assert preview.json == {"files": ["sample.csv"], "services": ["wigle"]}
    body = {"files": ["sample.csv"], "services": ["wigle"]}
    assert client.post("/api/uploads/queue", json=body).status_code == 409
    assert client.post("/api/uploads/queue", json={**body, "confirm": True}).json == {"queued": 1}
    assert queue.calls[-1] == (["sample.csv"], ["wigle"], True)


def test_keys_are_local_and_never_echoed():
    client, _, load = app_client()
    assert client.post("/api/uploads/keys", json={"service": "wigle", "key": "new-secret"}).json == {
        "ok": True, "service": "wigle", "configured": True}
    assert load()["uploads"]["wigle_token"] == "new-secret"
    state = client.get("/api/uploads/state").json
    assert state["waiting"] == 1
    assert state["waiting_files"][0]["name"] == "sample.csv"
    assert "secret-value" not in str(state) and "new-secret" not in str(state)
    assert client.get("/api/uploads/ledger").json["entries"]["sample.csv"]["wigle"]["state"] == "done"
    client, _, _ = app_client(local=False)
    assert client.post("/api/uploads/keys", json={"service": "wigle", "key": "new-secret"}).status_code == 403


def test_test_result_masks_key_and_invalid_service_is_refused():
    client, _, _ = app_client()
    assert "secret-value" not in client.post("/api/uploads/test", json={"service": "wigle"}).text
    assert client.post("/api/uploads/test", json={"service": "other"}).status_code == 400


def test_retry_without_result_still_answers():
    client, queue, _ = app_client()
    queue.retry = lambda file_key=None, *, asked_at: None
    assert client.post("/api/uploads/retry", json={}).json == {"ok": True}


def test_retry_one_or_all_requires_a_local_request_before_queue_access():
    client, queue, _ = app_client()
    forwarded = {"Forwarded": "for=192.0.2.1"}
    for body in ({}, {"file_key": "sample.csv"}):
        answer = client.post("/api/uploads/retry", json=body, headers=forwarded)
        assert answer.status_code == 403 and answer.json["error"] == "not_here"
    assert queue.calls == []

    for key in (None, "sample.csv"):
        body = {} if key is None else {"file_key": key}
        assert client.post("/api/uploads/retry", json=body).json == {"retried": key}
    assert queue.calls == [None, "sample.csv"]


def test_credentials_match_provider_fields_and_never_return():
    client, _, load = app_client()
    for service, field in (("wigle", "wigle_token"), ("wdgwars", "wdgwars_token"),
                           ("wardrift", "wardrift_key")):
        secret = service + "-private"
        saved = client.post("/api/uploads/keys", json={"service": service, "key": secret})
        assert saved.status_code == 200
        assert secret not in saved.text
        assert load()["uploads"][field] == secret
        assert secret not in client.get("/api/uploads/state").text
        cleared = client.delete("/api/uploads/keys/" + service)
        assert cleared.status_code == 200
        assert load()["uploads"][field] == ""


@pytest.mark.parametrize("value", ["two words", "abc", "x" * 201, "", 9, None])
def test_a_malformed_key_is_refused_and_the_old_one_stays(value):
    client, _, load = app_client()
    answer = client.post("/api/uploads/keys", json={"service": "wigle", "key": value})
    assert answer.status_code == 400 and answer.json["error"]
    assert load()["uploads"]["wigle_token"] == "secret-value"


@pytest.mark.parametrize("raised, status, words", [
    (keys.KeysBusy("The app's storage is in use. Nothing was changed. Try again."), 409, "in use"),
    (keys.KeysInDoubt(), 500, "may or may not"),
])
def test_a_key_that_was_not_changed_is_said_in_words(monkeypatch, raised, status, words):
    client, _, _ = app_client()

    def refuse(*args):
        raise raised

    monkeypatch.setattr(keys, "save", refuse)
    monkeypatch.setattr(keys, "forget", refuse)
    for answer in (client.post("/api/uploads/keys", json={"service": "wigle", "key": "abcd"}),
                   client.delete("/api/uploads/keys/wigle")):
        assert answer.status_code == status and words in answer.json["error"]


@pytest.mark.parametrize("method, path, action", [
    ("POST", "keys", "An upload key is saved"),
    ("DELETE", "keys/wigle", "An upload key is removed"),
    ("POST", "test", "An upload account is checked"),
    ("GET", "preview", "Files to upload are previewed"),
    ("POST", "queue", "Files are uploaded"),
    ("POST", "stats/refresh", "Upload statistics are refreshed"),
    ("POST", "stats/sign-in", "A Wardrift account is signed in"),
    ("POST", "stats/sign-out", "A Wardrift account is signed out"),
])
def test_share_refusal_names_the_action_and_where_to_do_it(method, path, action):
    client, queue, _ = app_client()
    response = client.open(f"/api/uploads/{path}", method=method,
                           environ_overrides={"REMOTE_ADDR": "192.0.2.1"})
    assert response.status_code == 403
    assert response.json == {
        "error": "not_here",
        "message": f"{action} only at this computer: in the app's own window, or in a browser "
                   "on it while the app is open to this computer alone.",
    }
    assert queue.calls == []
