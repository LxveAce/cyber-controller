from types import SimpleNamespace

from flask import Flask

from src.ui.web import gate_api
from src.ui.web.uploads_api import register


class Queue:
    def __init__(self):
        self.ledger = SimpleNamespace(entries=lambda: [{"file_key": "sample.csv", "state": "done"}])
        self.calls = []

    def state(self):
        return {"pending": 0}

    def preview(self, files, services):
        return {"files": files, "services": services}

    def enqueue(self, files, services, *, user, confirmed):
        self.calls.append((files, services, confirmed))
        return {"queued": 1} if confirmed else {"error": "confirm_required", "queued": 0}

    def retry(self, file_key=None):
        return {"retried": file_key}

    def test(self, service):
        return {"detail": "secret-value", "service": service}


def app_client(local=True):
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_error_handler(gate_api._Refused, lambda error: ({"error": "not_here"}, 403))
    queue = Queue()
    settings = {"uploads": {"wigle_key": "secret-value", "auto_upload": False}}

    def auth(view):
        return view

    def csrf(view):
        return view

    def patch(change):
        settings["uploads"].update(change["uploads"])

    ctx = SimpleNamespace(requires_auth=auth, requires_csrf=csrf, local_only=local,
                          behind_proxy=False, load_settings=lambda: settings,
                          patch_settings=patch,
                          service=lambda name: queue if name == "uploads" else SimpleNamespace(
                              overview=lambda: {"total": 1}, refresh=lambda service: {"total": 2}))
    register(app, ctx)
    return app.test_client(), queue, settings


def test_queue_needs_confirmation_and_preview():
    client, queue, _ = app_client()
    preview = client.get("/api/uploads/preview?file=sample.csv&service=wigle")
    assert preview.json == {"files": ["sample.csv"], "services": ["wigle"]}
    body = {"files": ["sample.csv"], "services": ["wigle"]}
    assert client.post("/api/uploads/queue", json=body).status_code == 409
    assert client.post("/api/uploads/queue", json={**body, "confirm": True}).json == {"queued": 1}
    assert queue.calls[-1] == (["sample.csv"], ["wigle"], True)


def test_keys_are_local_and_never_echoed():
    client, _, settings = app_client()
    assert client.post("/api/uploads/keys", json={"service": "wigle", "key": "new-secret"}).json == {
        "ok": True, "service": "wigle", "configured": True}
    assert settings["uploads"]["wigle_key"] == "new-secret"
    assert "new-secret" not in client.get("/api/uploads/state").text
    assert client.get("/api/uploads/ledger").json["entries"][0]["file_key"] == "sample.csv"
    client, _, _ = app_client(local=False)
    assert client.post("/api/uploads/keys", json={"service": "wigle", "key": "new-secret"}).status_code == 403


def test_test_result_masks_key_and_invalid_service_is_refused():
    client, _, _ = app_client()
    assert "secret-value" not in client.post("/api/uploads/test", json={"service": "wigle"}).text
    assert client.post("/api/uploads/test", json={"service": "other"}).status_code == 400


def test_retry_without_result_still_answers():
    client, queue, _ = app_client()
    queue.retry = lambda file_key=None: None
    assert client.post("/api/uploads/retry", json={}).json == {"ok": True}
